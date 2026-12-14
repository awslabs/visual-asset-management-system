"""Trust guard: refuses a role trust document that could be assumed from outside the target account.

The guard runs at plan time on every role and (in the AWS commands) before and after every write. It
returns a list of problems; an empty list means the document passes. A problem names the rule and
the offending value, never more of the document than that.

Refused: a `*` principal, `NotPrincipal`, an empty principal, any `*` or `?` in a principal or condition value, a
Service principal that is not a service principal name of the target partition (`<service>.amazonaws.com`, and in
`aws-cn` also `<service>.amazonaws.com.cn`; an ARN, an account id, another domain or another partition's suffix is
refused), an AWS principal that is not an IAM role ARN of the target account and partition (the account root, a bare
account id, an IAM user and an assumed-role session are refused), a trust action other than sts:AssumeRole,
sts:AssumeRoleWithWebIdentity, sts:TagSession and sts:SetSourceIdentity, an Effect other than Allow, a federated
principal other than the target partition's Cognito identity host, a Cognito federated principal without an exact
audience condition under plain `StringEquals`, a Cognito audience that is neither the placeholder nor a known pool
of this deployment, a foreign `aws:SourceAccount` or `aws:PrincipalAccount`, any organisation condition, a principal
kind other than Service, AWS and Federated, an empty trust document, an ARN outside the target account or partition,
and a condition value that is not a literal (no `${`, no CDK token). The one allowed wildcard is the resource part of
an own-account `aws:SourceArn` under a `StringLike` or `ArnLike` operator.
"""

from __future__ import annotations

import re
from typing import Any

# CDK writes the web identity host per partition (the service principal of Cognito identity in that partition).
COGNITO_HOST_BY_PARTITION = {
    "aws": "cognito-identity.amazonaws.com",
    "aws-us-gov": "cognito-identity-us-gov.amazonaws.com",
    "aws-eusc": "cognito-identity.amazonaws.com",
    "aws-cn": "cognito-identity.amazonaws.com.cn",
}
COGNITO_FEDERATED_HOSTS = tuple(sorted(set(COGNITO_HOST_BY_PARTITION.values())))
COGNITO_AUDIENCE_KEYS = tuple(f"{host}:aud" for host in COGNITO_FEDERATED_HOSTS)
# The suffix of a service principal name per partition (the `principal` column of infra/lib/helper/const.ts). A partition
# that is not listed has no service principal the guard accepts.
SERVICE_PRINCIPAL_SUFFIXES = {
    "aws": (".amazonaws.com",),
    "aws-us-gov": (".amazonaws.com",),
    "aws-eusc": (".amazonaws.com",),
    "aws-cn": (".amazonaws.com", ".amazonaws.com.cn"),
}
# One to four lower-case DNS labels before the suffix: `lambda`, `states.us-east-1`, `streams.dynamodb`.
_SERVICE_LABEL = r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?"
_SERVICE_NAME = re.compile(rf"{_SERVICE_LABEL}(?:\.{_SERVICE_LABEL}){{0,3}}")
MAX_SERVICE_PRINCIPAL = 128
# Never matches a real identity pool (an all-zero UUID is not a valid pool id): the pool does not exist
# before the first deploy, and `finalize` replaces the placeholder with the real id.
PLACEHOLDER_POOL_ID = "00000000-0000-0000-0000-000000000000"
SOURCE_ARN_KEYS = ("aws:sourcearn",)
ACCOUNT_KEYS = ("aws:sourceaccount", "aws:principalaccount")
ORG_KEYS = ("aws:principalorgid", "aws:principalorgpaths", "aws:sourceorgid", "aws:sourceorgpaths")
PRINCIPAL_KINDS = ("Service", "AWS", "Federated")
# The actions a trust statement may grant: assuming the role and what travels with the assumption.
TRUST_ACTIONS = frozenset(
    action.lower()
    for action in ("sts:AssumeRole", "sts:AssumeRoleWithWebIdentity", "sts:TagSession", "sts:SetSourceIdentity")
)
PLACEHOLDER_RE = re.compile(r"\A[a-z0-9-]+:" + PLACEHOLDER_POOL_ID + r"\Z")

_ARN_HEAD = re.compile(r"^arn:([\w-]+):([\w-]+):([\w-]*):(\d*):")


def placeholder_audience(region: str) -> str:
    return f"{region}:{PLACEHOLDER_POOL_ID}"


def _values(value: Any) -> list:
    return value if isinstance(value, list) else [value]


def _is_like(operator: str) -> bool:
    return operator.split(":")[-1] in ("StringLike", "ArnLike")


def _is_string_equals(operator: str) -> bool:
    """Plain `StringEquals` only: with a `ForAllValues:` or `ForAnyValue:` set prefix the operator is true for a request
    that has no value for the key, so it pins nothing."""
    return operator == "StringEquals"


def service_principal_ok(value: str, partition: str) -> bool:
    """True for a service principal name of the partition: lower-case DNS labels and the partition's suffix, nothing else."""
    if len(value) > MAX_SERVICE_PRINCIPAL:
        return False
    for suffix in SERVICE_PRINCIPAL_SUFFIXES.get(partition, ()):
        if value.endswith(suffix) and _SERVICE_NAME.fullmatch(value[: -len(suffix)]):
            return True
    return False


def cognito_host(partition: str) -> str | None:
    """The Cognito identity host of the partition (the federated principal and the prefix of its `aud` key)."""
    return COGNITO_HOST_BY_PARTITION.get(partition)


def trust_problems(doc: Any, account: str, partition: str, known_audiences: tuple = ()) -> list[str]:
    """All problems found in a trust document (a dict with a Statement list, or a bare list).

    `known_audiences` are identity pool ids of this account that the caller has looked up (`finalize`, `audit`);
    any other literal Cognito audience than the placeholder is refused.
    """
    problems: list[str] = []
    statements = doc.get("Statement", []) if isinstance(doc, dict) else doc
    if isinstance(statements, dict):
        statements = [statements]
    if not isinstance(statements, list):
        return ["trust document has no statement list"]
    if not statements:
        return ["trust document has no statement: a role without a trust cannot be created"]
    for index, statement in enumerate(statements):
        if not isinstance(statement, dict):
            problems.append(f"statement {index}: not an object")
            continue
        problems.extend(_statement_problems(index, statement, account, partition, known_audiences))
    return problems


def _statement_problems(index: int, statement: dict, account: str, partition: str, known_audiences: tuple = ()) -> list[str]:
    out: list[str] = []
    tag = f"statement {index}"
    if statement.get("Effect") != "Allow":
        out.append(f"{tag}: Effect must be Allow")
    actions = statement.get("Action")
    for action in actions if isinstance(actions, list) else [actions]:
        if not isinstance(action, str) or action.lower() not in TRUST_ACTIONS:
            out.append(f"{tag}: trust action {action!r} is refused; only sts:AssumeRole, sts:AssumeRoleWithWebIdentity, sts:TagSession and sts:SetSourceIdentity are allowed")
    principal = statement.get("Principal")
    if principal == "*":
        out.append(f"{tag}: wildcard principal")
    if "NotPrincipal" in statement:
        out.append(f"{tag}: NotPrincipal is refused")
    federated: list[str] = []
    host = cognito_host(partition)
    if isinstance(principal, dict):
        if not principal:
            out.append(f"{tag}: principal has no entry")
        for kind, raw in sorted(principal.items()):
            if kind not in PRINCIPAL_KINDS:
                out.append(f"{tag}: principal kind {kind} is refused")
                continue
            if _values(raw) == []:
                out.append(f"{tag}: {kind} principal has no value")
            for value in _values(raw):
                if not isinstance(value, str) or "${" in value:
                    out.append(f"{tag}: non-literal {kind} principal")
                elif "*" in value or "?" in value:
                    out.append(f"{tag}: wildcard {kind} principal {value!r}")
                elif kind == "Service" and not service_principal_ok(value, partition):
                    out.append(f"{tag}: Service principal is not a service principal name of partition {partition}: {value!r}")
                elif kind == "AWS" and not _aws_principal_in_account(value, account, partition):
                    out.append(f"{tag}: AWS principal is not an IAM role of account {account} in partition {partition}: {value!r}")
                elif kind == "Federated":
                    if value != host:
                        out.append(f"{tag}: unexpected federated principal {value!r} for partition {partition}")
                    else:
                        federated.append(value)
    elif principal is not None and principal != "*":
        out.append(f"{tag}: principal is not an object")
    elif principal is None and "NotPrincipal" not in statement:
        out.append(f"{tag}: statement has no Principal")

    condition = statement.get("Condition") or {}
    if not isinstance(condition, dict):
        out.append(f"{tag}: Condition is not an object")
        condition = {}
    audience_ok = False
    for operator, pairs in sorted(condition.items()):
        if not isinstance(pairs, dict):
            out.append(f"{tag}: condition operator {operator} is not an object")
            continue
        for key, raw in sorted(pairs.items()):
            for value in _values(raw):
                found = _condition_value_problems(tag, operator, key, value, account, partition)
                # IAM compares condition key names without regard to case, so the value of every spelling of an audience
                # key is checked; only the exact spelling CDK writes counts as the audience condition the statement needs.
                if key.lower() in COGNITO_AUDIENCE_KEYS and isinstance(value, str) and not found:
                    if not (PLACEHOLDER_RE.match(value) or value in known_audiences):
                        found = [f"{tag}: Cognito audience {value!r} is neither the placeholder nor a known identity pool of this account"]
                out.extend(found)
                if host is not None and key == f"{host}:aud" and not found and _is_string_equals(operator):
                    audience_ok = True
    if _has_wildcard_source_arn(condition) and not _pins_source_account(condition, account):
        out.append(f"{tag}: aws:SourceArn with a wildcard needs aws:SourceAccount equal to {account} under StringEquals in the same statement")
    if federated and not audience_ok:
        out.append(f"{tag}: Cognito federated principal without an exact audience condition under StringEquals")
    return out


def _has_wildcard_source_arn(condition: dict) -> bool:
    for operator, pairs in condition.items():
        if isinstance(pairs, dict) and _is_like(operator):
            for key, raw in pairs.items():
                if key.lower() in SOURCE_ARN_KEYS and any(isinstance(v, str) and ("*" in v or "?" in v) for v in _values(raw)):
                    return True
    return False


def _pins_source_account(condition: dict, account: str) -> bool:
    for operator, pairs in condition.items():
        if isinstance(pairs, dict) and _is_string_equals(operator):
            for key, raw in pairs.items():
                if key.lower() == "aws:sourceaccount" and _values(raw) == [account]:
                    return True
    return False


def _aws_principal_in_account(value: str, account: str, partition: str) -> bool:
    """True only for an IAM role ARN of this account and partition.

    The account root, a bare account id, an IAM user, an assumed-role session and an ARN of another partition are
    all refused: the first two let any principal of the account that holds sts permission assume the role.
    """
    return re.fullmatch(rf"arn:{re.escape(partition)}:iam::{re.escape(account)}:role/[\w+=,.@/-]+", value, re.ASCII) is not None


def _condition_value_problems(tag: str, operator: str, key: str, value: Any, account: str, partition: str) -> list[str]:
    if isinstance(value, bool) or isinstance(value, int):
        return []
    if not isinstance(value, str):
        return [f"{tag}: non-literal condition value {operator} {key}"]
    problems: list[str] = []
    lowered = key.lower()
    if "${" in value:
        problems.append(f"{tag}: non-literal condition value {operator} {key}")
    if lowered in ORG_KEYS:
        problems.append(f"{tag}: organisation condition {key} is refused")
    head = _ARN_HEAD.match(value)
    if value.startswith("arn:"):
        if not head:
            problems.append(f"{tag}: malformed ARN in {key}={value!r}")
        else:
            arn_partition, _service, _region, arn_account = head.groups()
            if arn_account != account:
                problems.append(f"{tag}: ARN outside account {account} in {key}={value!r}")
            if arn_partition != partition:
                problems.append(f"{tag}: ARN partition {arn_partition} differs from {partition} in {key}={value!r}")
    if "*" in value or "?" in value:
        allowed = (
            head is not None
            and head.group(4) == account
            and head.group(1) == partition
            and _is_like(operator)
            and lowered in SOURCE_ARN_KEYS
            and "*" not in value[: head.end()]
            and "?" not in value[: head.end()]
        )
        if not allowed:
            problems.append(f"{tag}: wildcard condition value {operator} {key}={value!r}")
    if lowered in ACCOUNT_KEYS and value != account:
        problems.append(f"{tag}: foreign account {key}={value!r}")
    return problems


def check_trust(doc: Any, account: str, partition: str, known_audiences: tuple = ()) -> None:
    """Raise TrustGuardError listing every problem, or return None."""
    from .errors import TrustGuardError

    problems = trust_problems(doc, account, partition, known_audiences)
    if problems:
        raise TrustGuardError("trust guard refused: " + "; ".join(problems))
