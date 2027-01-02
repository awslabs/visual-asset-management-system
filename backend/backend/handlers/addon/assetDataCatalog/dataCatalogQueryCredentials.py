# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Session-scoped credentials for the Athena query start (``query.scopedCredentials: enforce``).

Athena reads Amazon S3 with the credentials of the caller of ``StartQueryExecution``. The query function's role may
read every asset bucket's base prefix, so a defect in the compiler or the scope would let Athena read objects of an
asset the caller may not read, and the page filter would be the last line. With this module the function assumes its
OWN role again with an inline session policy built for the one statement it is about to start: the workgroup, the
Glue tables the statement names, the S3 prefixes those tables read, the results location and (with a customer
managed key) the key. A session policy can only narrow, so the session's grant is the intersection with the role's.

What it does not do: it does not protect against code running inside the function, which still holds the role's own
credentials (documented limit).

Fail closed. Any error building the policy or assuming the role raises ``ScopedCredentialsUnavailable``; the caller
answers a generic 503, takes no slot and writes no record. Nothing ever falls back to the role's own credentials.

The S3 grant is chosen per query kind; the ceiling of every rung is the role's static grant:
  * asset query: always exact, never a wildcard asset segment: the asset's own ``<root>.vams-catalog/`` folder (extract
    and catalog tables, ``file_index``), plus the table's own Glue Location for an ``inPlace`` table (CSV, Parquet
    or JSON Lines read in place from the asset's data folder). There is no coarse rung: one that does not fit fails
    closed.
  * database query (``file_index``, or a logical-table union) over at most ``EXACT_DATABASE_ASSETS`` assets: the exact
    rung names each asset's own prefix (``<root>.vams-catalog/`` or ``<root>.vams-catalog/tables/<table>/``) and, for a union,
    each branch's Glue table.
  * the fallback rungs, in order, when the exact one does not fit (or the scope has more assets): the per-bucket
    wildcard with the branch tables still named (``tables``), then the per-bucket wildcard with ``a_*_<table>``
    (``coarse``). The wildcard is ``<bucket>/*/.vams-catalog/*`` (``file_index``) or ``<bucket>/*/.vams-catalog/tables/<table>/*``
    (a union): it covers that folder of every asset in the scope's buckets, including assets the caller may not
    read. What keeps a query to its assets on those rungs is the compiler's scope list (and, on ``tables``, the
    Glue table names).
A rung is used only when its text is at most ``MAX_SESSION_POLICY_CHARS``; STS also refuses a policy whose packed
(compressed) size is too large, which cannot be computed here, and that refusal moves to the next rung
(``SessionPolicyTooLarge``). When no rung fits, the start fails closed (never a wider grant than the last rung).

Grant text never holds an IAM wildcard or variable it did not put there: a root, a Location or a table name with
``*``, ``?`` or ``$`` is refused (``S3Grant``, ``s3_location``, ``check_policy_name``), and only the coarse rungs add
``*`` themselves.
"""

import json
import time
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from botocore.exceptions import BotoCoreError, ClientError

MODE_ENFORCE = "enforce"
MODE_OFF = "off"
# The inline session policy limit of AssumeRole is 2,048 characters of policy text (and a packed size AWS reports
# as a percentage); the policies here are built compact and kept under this.
MAX_SESSION_POLICY_CHARS = 2048
# A chained session (a role assuming a role) lasts at most one hour; at least 15 minutes.
MIN_SESSION_SECONDS = 900
MAX_CHAINED_SESSION_SECONDS = 3600
SESSION_MARGIN_SECONDS = 300
# At most this many exact prefixes before the ladder moves to the coarse rung (spike S4 measures the packed size).
EXACT_PREFIX_LIMIT = 16
# A database query reads its assets' rows for the exact rung only up to this many assets. With the fixed statements
# inline (about 1,250 to 1,500 characters, the customer managed key adding about 160) and per asset about 170
# characters for file_index (its object ARN and s3:prefix) or 300 for a union (plus its Glue table ARN), 3 or 4
# file_index assets or 1 or 2 union branches fit in MAX_SESSION_POLICY_CHARS
# (test_the_exact_rung_capacity_is_the_text_arithmetic); above this bound the exact rung cannot fit, so no row is read.
EXACT_DATABASE_ASSETS = 4

# The session policy's actions, one tuple per statement, so a spike result (spike S4) changes one constant and the
# tests that pin the policy shape follow it. A session policy only narrows: an action the role does not hold has no
# effect, and an action left out here is refused to the session even when the role holds it.
SESSION_ATHENA_ACTIONS = ("athena:StartQueryExecution", "athena:GetQueryExecution")
SESSION_GLUE_ACTIONS = ("glue:GetDatabase", "glue:GetTable", "glue:GetPartition", "glue:GetPartitions")
SESSION_DATA_OBJECT_ACTIONS = ("s3:GetObject", "s3:GetObjectVersion")
SESSION_DATA_BUCKET_ACTIONS = ("s3:ListBucket",)
# Not under the s3:prefix condition: a GetBucketLocation request carries no prefix, so a condition would deny it.
SESSION_DATA_BUCKET_LOCATION_ACTIONS = ("s3:GetBucketLocation",)
SESSION_RESULTS_OBJECT_ACTIONS = ("s3:GetObject", "s3:PutObject", "s3:AbortMultipartUpload",
                                  "s3:ListMultipartUploadParts")
SESSION_RESULTS_BUCKET_ACTIONS = ("s3:ListBucket", "s3:GetBucketLocation", "s3:ListBucketMultipartUploads")
SESSION_KMS_ACTIONS = ("kms:Decrypt", "kms:GenerateDataKey*")


def mode_enforces(value: Optional[str]) -> bool:
    """Any setting but ``off`` (a missing or misspelled one included) enforces scoped sessions: fail closed."""
    return (value or MODE_ENFORCE).strip() != MODE_OFF


class ScopedCredentialsUnavailable(Exception):
    """The scoped session could not be built or assumed: the start answers 503 and writes nothing."""


class SessionPolicyTooLarge(ScopedCredentialsUnavailable):
    """STS refused the session policy for its packed size: the caller may try the next, smaller rung."""


# The STS error codes of a session policy over the packed-size limit.
PACKED_POLICY_TOO_LARGE_CODES = frozenset({"PackedPolicyTooLarge", "PackedPolicyTooLargeException"})


@dataclass(frozen=True)
class S3Grant:
    bucket: str
    prefix: str  # the object key prefix, no leading slash; may hold '*' only in the coarse rungs
    coarse: bool = False  # set only by ``coarse_catalog_grants``, the one place a '*' is written

    def __post_init__(self):
        if not self.bucket or any(c in self.bucket for c in "/*?$") or self.prefix.startswith("/"):
            raise ScopedCredentialsUnavailable("bad S3 grant")
        if any(c in self.prefix for c in "?$") or ("*" in self.prefix and not self.coarse):
            raise ScopedCredentialsUnavailable("bad S3 grant")


# Characters that act as a wildcard or a policy variable in an IAM Resource ARN.
POLICY_SPECIAL_CHARACTERS = "*?$"


def check_policy_name(text: str, *, allow_star: bool = False) -> str:
    """``text`` unchanged, or ``ScopedCredentialsUnavailable`` when it holds a wildcard or policy variable character
    (``*`` only where ``allow_star``)."""
    special = "?$" if allow_star else POLICY_SPECIAL_CHARACTERS
    if not isinstance(text, str) or not text or any(c in text for c in special):
        raise ScopedCredentialsUnavailable("a name in the policy holds a wildcard")
    return text


def session_seconds(max_query_runtime_seconds: int) -> int:
    """Long enough for the query to run out its runtime cap, within the chained-session limit."""
    wanted = int(max_query_runtime_seconds) + SESSION_MARGIN_SECONDS
    return max(MIN_SESSION_SECONDS, min(MAX_CHAINED_SESSION_SECONDS, wanted))


def s3_location(uri: str) -> Optional[S3Grant]:
    """``s3://bucket/key/`` as a grant on the folder, or ``None`` for anything else."""
    if not isinstance(uri, str) or not uri.startswith("s3://"):
        return None
    bucket, _, key = uri[len("s3://"):].partition("/")
    if not bucket or any(c in uri for c in POLICY_SPECIAL_CHARACTERS):
        return None
    if key and not key.endswith("/"):
        key += "/"
    return S3Grant(bucket, key)


def _arn(partition: str, service: str, region: str, account: str, resource: str) -> str:
    return f"arn:{partition}:{service}:{region}:{account}:{resource}"


def build_session_policy(*, partition: str, region: str, account: str, workgroup: str, glue_database: str,
                         glue_tables: Sequence[str], s3: Sequence[S3Grant], results: S3Grant,
                         kms_key_arn: Optional[str]) -> str:
    """The compact JSON text of the inline session policy. ``glue_tables`` are table names (a name may end in
    ``*`` for the union's coarse rung). Raises ``ScopedCredentialsUnavailable`` when it does not fit."""
    if not s3 or not glue_tables:
        raise ScopedCredentialsUnavailable("nothing to grant")
    glue = [_arn(partition, "glue", region, account, "catalog"),
            _arn(partition, "glue", region, account, f"database/{glue_database}")]
    check_policy_name(glue_database)
    glue += [_arn(partition, "glue", region, account,
                  f"table/{glue_database}/{check_policy_name(name, allow_star=True)}")
             for name in dict.fromkeys(glue_tables)]
    objects = [f"arn:{partition}:s3:::{g.bucket}/{g.prefix}*" for g in dict.fromkeys(s3)]
    buckets: Dict[str, List[str]] = {}
    for grant in dict.fromkeys(s3):
        buckets.setdefault(grant.bucket, []).append(f"{grant.prefix}*")
    statements: List[Dict[str, Any]] = [
        {"Effect": "Allow", "Action": list(SESSION_ATHENA_ACTIONS),
         "Resource": _arn(partition, "athena", region, account, f"workgroup/{workgroup}")},
        {"Effect": "Allow", "Action": list(SESSION_GLUE_ACTIONS), "Resource": glue},
        {"Effect": "Allow", "Action": list(SESSION_DATA_OBJECT_ACTIONS), "Resource": objects},
    ]
    for bucket, prefixes in buckets.items():
        statements.append({"Effect": "Allow", "Action": list(SESSION_DATA_BUCKET_ACTIONS),
                           "Resource": f"arn:{partition}:s3:::{bucket}",
                           "Condition": {"StringLike": {"s3:prefix": prefixes}}})
    statements.append({"Effect": "Allow", "Action": list(SESSION_DATA_BUCKET_LOCATION_ACTIONS),
                       "Resource": [f"arn:{partition}:s3:::{bucket}" for bucket in buckets]})
    statements.append({"Effect": "Allow", "Action": list(SESSION_RESULTS_OBJECT_ACTIONS),
                       "Resource": f"arn:{partition}:s3:::{results.bucket}/{results.prefix}*"})
    statements.append({"Effect": "Allow", "Action": list(SESSION_RESULTS_BUCKET_ACTIONS),
                       "Resource": f"arn:{partition}:s3:::{results.bucket}"})
    if kms_key_arn:
        statements.append({"Effect": "Allow", "Action": list(SESSION_KMS_ACTIONS), "Resource": kms_key_arn})
    text = json.dumps({"Version": "2012-10-17", "Statement": statements}, separators=(",", ":"))
    if len(text) > MAX_SESSION_POLICY_CHARS:
        raise ScopedCredentialsUnavailable("the session policy is too large")
    return text


RUNG_EXACT = "exact"
RUNG_TABLES = "tables"
RUNG_COARSE = "coarse"


def ladder_policies(*, exact: Sequence[S3Grant], coarse: Sequence[S3Grant], exact_tables: Sequence[str],
                    coarse_tables: Sequence[str], **fixed: Any) -> List[Tuple[str, str]]:
    """Every rung whose text fits, narrowest first, as ``(policy text, rung)``: ``exact`` (``exact`` prefixes and
    ``exact_tables``; only with at most ``EXACT_PREFIX_LIMIT`` prefixes), ``tables`` (``coarse`` prefixes with
    ``exact_tables``) and ``coarse`` (``coarse`` prefixes and ``coarse_tables``). A rung equal to a narrower one is
    left out. Raises ``ScopedCredentialsUnavailable`` when none fits."""
    candidates = []
    if exact and len(set(exact)) <= EXACT_PREFIX_LIMIT:
        candidates.append((RUNG_EXACT, exact, exact_tables))
    candidates.append((RUNG_TABLES, coarse, exact_tables))
    candidates.append((RUNG_COARSE, coarse, coarse_tables))
    policies: List[Tuple[str, str]] = []
    seen = set()
    for rung, s3, tables in candidates:
        if not s3 or not tables:
            continue
        try:
            text = build_session_policy(glue_tables=tables, s3=s3, **fixed)
        except ScopedCredentialsUnavailable:
            continue
        if text not in seen:
            seen.add(text)
            policies.append((text, rung))
    if not policies:
        raise ScopedCredentialsUnavailable("the session policy is too large")
    return policies


def ladder_policy(*, exact: Sequence[S3Grant], coarse: Sequence[S3Grant], exact_tables: Sequence[str],
                  coarse_tables: Sequence[str], **fixed: Any) -> Tuple[str, str]:
    """The narrowest rung that fits (see ``ladder_policies``): the policy text and the rung, for the log."""
    return ladder_policies(exact=exact, coarse=coarse, exact_tables=exact_tables, coarse_tables=coarse_tables,
                           **fixed)[0]


def assume_scoped(sts_client: Any, *, role_arn: str, policy: str, query_id: str,
                  duration_seconds: int) -> Dict[str, str]:
    """The session credentials, or ``ScopedCredentialsUnavailable``. The session name carries the query id, never a
    user id."""
    if not role_arn:
        raise ScopedCredentialsUnavailable("no role")
    try:
        answer = sts_client.assume_role(RoleArn=role_arn, RoleSessionName=f"dcq-{query_id}"[:64], Policy=policy,
                                        DurationSeconds=int(duration_seconds))
    except ClientError as error:
        code = error.response.get("Error", {}).get("Code", "ClientError")
        if code in PACKED_POLICY_TOO_LARGE_CODES:
            raise SessionPolicyTooLarge(code) from error
        raise ScopedCredentialsUnavailable(code) from error
    except BotoCoreError as error:
        raise ScopedCredentialsUnavailable(type(error).__name__) from error
    credentials = answer.get("Credentials") or {}
    if not all(isinstance(credentials.get(key), str) for key in ("AccessKeyId", "SecretAccessKey", "SessionToken")):
        raise ScopedCredentialsUnavailable("no credentials")
    return {"aws_access_key_id": credentials["AccessKeyId"], "aws_secret_access_key": credentials["SecretAccessKey"],
            "aws_session_token": credentials["SessionToken"]}


def asset_catalog_grant(bucket: str, root: str, table: Optional[str] = None) -> S3Grant:
    """One asset's own prefix: ``<root>.vams-catalog/`` (``file_index``) or ``<root>.vams-catalog/tables/<table>/`` (a union
    branch). ``root`` is the asset's stored root; a root or table name holding ``*``, ``?`` or ``$`` is refused."""
    if not isinstance(root, str) or not root:
        raise ScopedCredentialsUnavailable("no asset root")
    root = root if root.endswith("/") else root + "/"
    suffix = ".vams-catalog/" if table is None else f".vams-catalog/tables/{check_policy_name(table)}/"
    return S3Grant(bucket, root + suffix)


def coarse_catalog_grants(buckets: Iterable[str], table: Optional[str] = None) -> List[S3Grant]:
    """``<bucket>/*/.vams-catalog/*`` (``file_index``) or ``<bucket>/*/.vams-catalog/tables/<table>/*`` (a union), per bucket."""
    suffix = "*/.vams-catalog/" if table is None else f"*/.vams-catalog/tables/{table}/"
    return [S3Grant(bucket, suffix, coarse=True) for bucket in sorted(set(buckets))]


METRIC_NAMESPACE = "VAMS/AssetDataCatalog"


def emit_rung_metric(rung: str, deployment: Optional[str] = None) -> None:
    """One embedded-metric line counting a scoped query session by the rung it used (dimensions Deployment and
    Rung), so an operator can see the share of queries that ran on a per-bucket wildcard rung. Best-effort:
    never raises."""
    import sys
    try:
        from common.vamsObjectTags import metric_deployment
        sys.stdout.write(json.dumps({
            "_aws": {"Timestamp": int(time.time() * 1000), "CloudWatchMetrics": [{
                "Namespace": METRIC_NAMESPACE, "Dimensions": [["Deployment", "Rung"]],
                "Metrics": [{"Name": "ScopedQuerySessions", "Unit": "Count"}]}]},
            "Deployment": deployment if deployment is not None else metric_deployment(),
            "Rung": str(rung)[:32], "ScopedQuerySessions": 1}) + "\n")
    except Exception:  # nosec B110 - a metric line is best-effort
        pass
