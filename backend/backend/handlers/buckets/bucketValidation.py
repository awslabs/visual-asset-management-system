# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The validation run of an asset bucket registered at run time (#1735).

Invoked asynchronously by ``bucketService.request_validation_run`` (``POST /buckets/{bucketId}/validate``)
with ``{"bucketId", "runId"}`` and nothing else. It reads the registration, runs the checks below in
order and writes ``validation = {runId, state: passed|failed, startedAt, finishedAt, settingsHash,
requestedBy, checks}`` on every run-time row of the location, each write conditional on the row's current
run being this one: a newer run requested meanwhile wins, and an older run's result never overwrites it.
Enabling the registration (``PUT /buckets/{bucketId}`` ``status active``) needs ``state passed`` for the
row's current settings (``settingsHash``) within 24 hours.

Every check is ``{check, result: pass|fail|warn|notRun, reason}`` with a fixed, generic reason: no bucket policy,
key policy, CORS or object content and no S3 error text is ever written or logged. A reason for a call the
bucket policy refused names the statements of the registration's access policy that allow it and where to
find that policy (``_refused``); any other error answers ``RETRY``. A ``warn`` does not fail the run, and a
check that did not run because an earlier one failed answers ``notRun`` (reason ``NOT_RUN``); only ``fail``
fails the run or counts as a failure. Every Amazon S3 call sends ``ExpectedBucketOwner`` = the deployment account, so a bucket of
another account is refused by Amazon S3 itself.

Checks, in order:
  1. ``ownerAndRegion``  the bucket answers its location for this account, in the registration's Region.
  2. ``versioning``      versioning is ``Enabled``.
  3. ``encryption``      default encryption is set; SSE-KMS with the registration's key when it names one.
  4. ``notPublic``       the bucket policy status is not public.
  5. ``layout``          a registration without an explicit layout needs a prefix with no object version
                         and no delete marker (the probe folder of an earlier run aside). Runs before any
                         test object is written; a registration that was brought back, or that was enabled
                         before, skips it (its stored layout applies: it cannot change after registration,
                         and it is the layout VAMS wrote the prefix's files with).
  6. ``probeReadWrite``  a test object ``{prefix}.vams-validation/{runId}`` is written with a checksum,
                         read, listed, and at the end every version and delete marker of it is removed,
                         also when a later check fails or the run stops on an error (``finally``). The
                         reason is the first step that failed (a refused write stays the reason when the
                         removal cannot list the key either); a written object the removal leaves behind
                         fails the check (PROBE_REMOVE, or PROBE_LEFT after the first failure).
  7. ``prefixScope``     a list under a prefix outside the registration is refused (root: not applicable).
  8. ``canaryDenied``    under the canary role (no permission policy, none of the deployment's access
                         tags, trusted only by this function's role), reading the test object and
                         writing a second key beside it (``<test object>-canary``, removed with the test
                         object) are refused: an allow there can only come from a bucket or key policy that
                         admits every principal of the account.
  9. ``events``          the bucket sends events to Amazon EventBridge, and the test object's
                         Object Created event is recorded on the row by the run-time ingest
                         (``validation.probeCreated`` of this run) within 90 seconds.
 10. ``cors``            a CORS rule allows the deployment's web origin for GET, PUT and HEAD and exposes
                         ``ETag`` (passes with no web app).
 11. ``location``        no other registration overlaps the location, it is not a configuration
                         location, and the bucket is not one VAMS keeps other data in. Evaluated before
                         the test object (no object is written into such a bucket) and reported here.
 12. ``accessLogging``   advisory: server access logging is on.
     ``bucketPolicy``    advisory: the bucket policy holds every statement VAMS generates for the
                         registration (``common/bucketAccessPolicy.py``; any statement equal to one, its Sid
                         aside), read with ``s3:GetBucketPolicy``, which the generated statements give this
                         function's role. A warning, never a failure.

A test object is written only when ``ownerAndRegion``, ``layout`` and ``location`` passed and the bucket's
Object Lock configuration was read and sets no default retention, or the bucket has none. With a default
retention ``probeReadWrite`` fails with ``PROBE_OBJECT_LOCK``, with a refused read with
``PROBE_OBJECT_LOCK_DENIED`` and with any other error with ``PROBE_OBJECT_LOCK_RETRY``, and nothing is written
(fail closed); the checks that need the test object otherwise answer ``notRun``. An
``encryption`` default that is a customer managed key the registration does not name fails
(``ENCRYPTION_UNNAMED_KEY``): the access policy would have no key-policy statements. Access: this function holds no Amazon S3 permission of its
own; it reaches a bucket only through the bucket policy that admits the deployment's access tags (on its
role) and its role ARN (the bucket inspect actions). The result is audited as ``bucketValidationRun``
(system action, on behalf of the user who requested the run).
"""

import fnmatch
import os
import re
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import boto3
from boto3.dynamodb.conditions import Key
from botocore.config import Config
from botocore.exceptions import ClientError
from aws_lambda_powertools.utilities.typing import LambdaContext

from common.assetLocations import normalize_base_prefix
from common.bucketAccessPolicy import AccessPolicyError, bucket_policy_statements, deployment_from_environment, \
    missing_statements
from common.deployTimeValues import DeployTimeKeys, resolve
from common.bucketRegistrations import (
    SOURCE_RUNTIME,
    SOURCE_STATIC,
    ever_active,
    is_retired,
    location_prefix,
    prefixes_overlap,
    registration_source,
    validation_settings_hash,
)
from common.runtimeBucketEvents import (
    CHECK_FAIL as FAIL,
    CHECK_NOT_RUN as NOT_RUN_RESULT,
    CHECK_PASS as PASS,
    CHECK_WARN as WARN,
    PROBE_CREATED_FIELD,
    RUN_ID_PATTERN,
    VALIDATION_FAILED as STATE_FAILED,
    VALIDATION_FIELD,
    VALIDATION_PASSED as STATE_PASSED,
    VALIDATION_PROBE_FOLDER,
    VALIDATION_RUNNING as STATE_RUNNING,
    is_vams_owned_bucket,
    validation_probe_key,
    vams_owned_bucket_names,
)
from customLogging.auditLogging import audited_handler, log_action
from customLogging.logger import safeLogger
from models.buckets import BUCKET_ID_PATTERN

retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})
dynamodb = boto3.resource('dynamodb', config=retry_config)
logger = safeLogger(service_name="BucketValidation")

try:
    from common.resourceNames import ResourceKeys, get_table_name
    s3_asset_buckets_table_name = get_table_name(ResourceKeys.S3_ASSET_BUCKETS_STORAGE_TABLE)
except Exception:
    logger.exception("Failed resolving resource names")
    raise

buckets_table = dynamodb.Table(s3_asset_buckets_table_name)

BUCKET_NAME_INDEX = "bucketNameGSI"
SORT_KEY = "bucketName:baseAssetsPrefix"

DEPLOYMENT_REGION = os.environ.get("AWS_REGION", "")
DEPLOYMENT_ACCOUNT_ID = os.environ.get("DEPLOYMENT_ACCOUNT_ID", "")
CANARY_ROLE_ARN = os.environ.get("BUCKET_VALIDATION_CANARY_ROLE_ARN", "")

# How long the run waits for the test object's event, and how often it reads the row meanwhile.
EVENT_WAIT_SECONDS = 90
EVENT_POLL_SECONDS = 3
# The canary session (the shortest STS allows).
CANARY_SESSION_SECONDS = 900

# The run id and the registration id this function accepts: the shapes the bucket routes give them.
_RUN_ID = re.compile(RUN_ID_PATTERN)
_BUCKET_ID = re.compile(BUCKET_ID_PATTERN)

# The check results (PASS, FAIL, WARN, NOT_RUN_RESULT) and the run states (STATE_*) are the ones of
# common/runtimeBucketEvents.py, which the bucket routes read too. A check that did not run because an earlier
# check failed answers NOT_RUN_RESULT (reason NOT_RUN). Only FAIL fails a run or counts as a failure; a check
# answers NOT_RUN_RESULT only after a FAIL, so a run's outcome is the same as with FAIL.

CHECK_OWNER = "ownerAndRegion"
CHECK_VERSIONING = "versioning"
CHECK_ENCRYPTION = "encryption"
CHECK_NOT_PUBLIC = "notPublic"
CHECK_LAYOUT = "layout"
CHECK_PROBE = "probeReadWrite"
CHECK_PREFIX_SCOPE = "prefixScope"
CHECK_CANARY = "canaryDenied"
CHECK_EVENTS = "events"
CHECK_CORS = "cors"
CHECK_LOCATION = "location"
CHECK_ACCESS_LOGGING = "accessLogging"
CHECK_BUCKET_POLICY = "bucketPolicy"
CHECK_RUN = "run"
CHECK_ORDER = (CHECK_OWNER, CHECK_VERSIONING, CHECK_ENCRYPTION, CHECK_NOT_PUBLIC, CHECK_LAYOUT, CHECK_PROBE,
               CHECK_PREFIX_SCOPE, CHECK_CANARY, CHECK_EVENTS, CHECK_CORS, CHECK_LOCATION, CHECK_ACCESS_LOGGING,
               CHECK_BUCKET_POLICY)
# The checks that answer `warn` instead of `fail`, so they never fail a run.
ADVISORY_CHECKS = (CHECK_ACCESS_LOGGING, CHECK_BUCKET_POLICY)
# The canary's write attempt: a second key beside the test object, removed with it.
CANARY_KEY_SUFFIX = "-canary"


# The fixed reasons. None names a policy, a key or bucket content.
#
# A reason for a call the bucket policy refused says what was refused, then what to do: apply the registration's
# access policy (named as the web app and the CLI name it), with the statements that allow the call, named as the
# access policy names them (their Sids start with these names; common/bucketAccessPolicy.py). The bucket settings
# the validation reads are allowed by one statement, for this function's role only (VamsValidationInspect).
APPLY_ACCESS_POLICY = ("apply the registration's access policy (Access policy in Bucket Management, or vamscli "
                       "bucket access-policy)")
INSPECT_STATEMENT = "its VamsValidationInspect statement in the bucket policy"


def _refused(what: str, statements: str) -> str:
    """The reason for a refused call: `what` was refused; apply the access policy with `statements`."""
    return f"{what}; {APPLY_ACCESS_POLICY}: {statements}"


NOT_RUN = "Not run because an earlier check failed"
RETRY = "The check could not run; try again"
OWNER_PASS = "The bucket belongs to this account and is in the registered Region"
OWNER_REGION = "The bucket is in another Region than the registration names"
# Amazon S3 answers a bucket of another account (ExpectedBucketOwner) as it answers a refused call.
OWNER_DENIED = ("The bucket does not belong to this account, or its bucket policy does not let this deployment "
                f"read the bucket's Region; for a bucket of this account, {APPLY_ACCESS_POLICY}: "
                f"{INSPECT_STATEMENT}")
OWNER_MISSING = "The bucket does not exist"
VERSIONING_PASS = "Versioning is enabled"
VERSIONING_OFF = "Versioning is not enabled on the bucket"
VERSIONING_DENIED = _refused("The bucket policy does not let this deployment read the versioning setting",
                             INSPECT_STATEMENT)
ENCRYPTION_PASS = "Default encryption is set"
ENCRYPTION_NONE = "The bucket has no default encryption"
ENCRYPTION_KEY = "The bucket's default encryption does not use the KMS key the registration names"
# The bucket encrypts with a customer managed key and the registration names none, so the access policy has no
# key-policy statements and every write would be refused. `{key}` is the key id (or alias) only, never an ARN.
ENCRYPTION_UNNAMED_KEY = ("The bucket encrypts with KMS key {key}. Add it as the registration's KMS key (Edit "
                          "settings) so the access policy includes the key-policy statements.")
ENCRYPTION_DENIED = _refused("The bucket policy does not let this deployment read the encryption setting",
                             INSPECT_STATEMENT)
PUBLIC_PASS = "The bucket policy does not make the bucket public"
PUBLIC_FAIL = "The bucket policy makes the bucket public"
PUBLIC_DENIED = _refused("The bucket policy does not let this deployment read the policy status", INSPECT_STATEMENT)
LAYOUT_EXPLICIT = "The layout was given when the bucket was registered"
LAYOUT_REVIVED = "The registration was brought back with its stored layout"
LAYOUT_IN_USE = "The registration was enabled before; its stored layout applies to the files under the prefix"
LAYOUT_EMPTY = "The prefix holds no objects"
LAYOUT_NOT_EMPTY = ("The prefix holds objects or deleted versions; delete this registration and register it "
                    "again with an explicit assetLayout")
LAYOUT_DENIED = _refused("The bucket policy does not let this deployment list object versions under the prefix",
                         "its VamsList statement in the bucket policy")
PROBE_PASS = "A test object was written, read, listed and removed"
PROBE_WRITE = _refused("This deployment could not write a test object under the prefix",
                       "its VamsWriteObjects and VamsList statements in the bucket policy and, when the bucket's "
                       "default encryption is a customer managed key, its VamsKeyWrite statement in that key's "
                       "policy (the access policy has it when the registration names the key)")
PROBE_READ = _refused("This deployment could not read the test object back",
                      "its VamsReadObjects statement in the bucket policy and, when the bucket's default "
                      "encryption is a customer managed key, its VamsKeyRead statement in that key's policy (the "
                      "access policy has it when the registration names the key)")
# A default retention would keep the test object (and every later run's) until it ends; nothing is written.
PROBE_OBJECT_LOCK = ("Object Lock default retention is on; VAMS cannot remove its test object, so this bucket "
                     "cannot be validated")
# The Object Lock configuration could not be read, so the run cannot tell whether a test object could be removed
# and writes none (`object_lock_probe_refusal`).
PROBE_OBJECT_LOCK_DENIED = (f"The bucket policy does not let this deployment read the Object Lock configuration, "
                            f"so no test object was written; {APPLY_ACCESS_POLICY} again: {INSPECT_STATEMENT}, "
                            f"which allows s3:GetBucketObjectLockConfiguration")
PROBE_OBJECT_LOCK_RETRY = ("The bucket's Object Lock configuration could not be read, so no test object was "
                           "written; run the validation again")
PROBE_MISMATCH = "The test object read back differs from the one written"
PROBE_LIST = _refused("This deployment could not list the test object under the prefix",
                      "its VamsList statement in the bucket policy")
# Removing lists the test object's versions and deletes each.
PROBE_REMOVE = _refused("The test object could not be removed",
                        "its VamsList and VamsWriteObjects statements in the bucket policy, which let this "
                        "deployment list and delete object versions under the prefix")
# Added to the first failure of a probe whose written test object could not be removed (`probe_after_removal`).
PROBE_LEFT = "A test object is left under .vams-validation/ in the prefix: this deployment could not remove it"
SCOPE_ROOT = "The registration is the whole bucket"
SCOPE_PASS = "Listing outside the prefix is refused"
SCOPE_FAIL = "The bucket policy lets this deployment list keys outside the registered prefix"
CANARY_PASS = "A role of this account without the deployment's access tags is refused"
CANARY_FAIL = ("The bucket policy or the key policy lets a role of this account without the deployment's "
               "access tags read objects")
EVENTS_PASS = "Amazon EventBridge delivered the test object's event"
EVENTS_OFF = "Amazon EventBridge notifications are off on the bucket"
EVENTS_DENIED = _refused("The bucket policy does not let this deployment read the notification setting",
                         INSPECT_STATEMENT)
EVENTS_TIMEOUT = f"The test object's event did not arrive within {EVENT_WAIT_SECONDS} seconds"
CORS_PASS = "A CORS rule allows the web app"
CORS_NO_WEB = "This deployment has no web app; no CORS rule is needed"
CORS_FAIL = ("The bucket has no CORS rule that allows the web app's origin for GET, PUT and HEAD and exposes "
             "ETag")
CORS_DENIED = _refused("The bucket policy does not let this deployment read the CORS rules", INSPECT_STATEMENT)
CORS_EVERY_ORIGIN = "A CORS rule allows every origin; list the VAMS web origin"
# An allowed origin that matches every origin: '*', or a scheme followed by '*' alone ('https://*').
_EVERY_ORIGIN = re.compile(r"^(\*|[a-z][a-z0-9+.-]*://\*)$")
LOCATION_PASS = "No other registration covers this location"
LOCATION_OVERLAP = "This prefix overlaps another registration of this bucket"
LOCATION_STATIC = "This bucket and prefix are defined in the deployment configuration"
LOCATION_VAMS = "This bucket holds other VAMS data and cannot be registered"
LOGGING_PASS = "Server access logging is on"
LOGGING_OFF = "Server access logging is off"
LOGGING_DENIED = _refused("The bucket policy does not let this deployment read the server access logging setting",
                          INSPECT_STATEMENT)
POLICY_PASS = "The bucket policy holds every statement VAMS generates for this registration"
POLICY_MISSING = ("The bucket policy does not hold every statement VAMS generates for this registration; compare "
                  "it with the registration's access policy (Access policy in Bucket Management, or vamscli "
                  "bucket access-policy)")
POLICY_DENIED = _refused("The bucket policy does not let this deployment read it", INSPECT_STATEMENT)
POLICY_UNKNOWN = "The statements VAMS generates for this registration could not be built"
CANARY_WRITE_FAIL = ("The bucket policy or the key policy lets a role of this account without the deployment's "
                     "access tags write under the prefix")
RUN_ERROR = "The validation stopped on an unexpected error; try again"

_DENIED_CODES = ("AccessDenied", "AccessDeniedException", "403", "Forbidden", "AllAccessDisabled")
_MISSING_BUCKET_CODES = ("NoSuchBucket",)
_PROBE_BODY = b"VAMS bucket validation test object. It is removed when the validation ends."
_CORS_METHODS = ("GET", "PUT", "HEAD")


class ValidationRequestError(Exception):
    """A payload that does not name a registration and a run."""


def _entry(check: str, result: str, reason: str) -> Dict[str, str]:
    return {"check": check, "result": result, "reason": reason}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _error_code(error: Exception) -> str:
    if isinstance(error, ClientError):
        return str(error.response.get("Error", {}).get("Code") or "")
    return ""


def _denied(error: Exception) -> bool:
    if not isinstance(error, ClientError):
        return False
    status = error.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    return _error_code(error) in _DENIED_CODES or status == 403


#######################
# Clients (tests replace these)
#######################

_s3_clients: Dict[str, Any] = {}


def _s3_client(region: str):
    """This function's Amazon S3 client for a Region (cached)."""
    if region not in _s3_clients:
        _s3_clients[region] = boto3.client("s3", region_name=region, config=retry_config)
    return _s3_clients[region]


def _canary_s3_client(region: str, run_id: str):
    """An Amazon S3 client under a session of the canary role. The credentials stay in the client;
    nothing of them is logged."""
    sts = boto3.client("sts", region_name=DEPLOYMENT_REGION or region, config=retry_config)
    response = sts.assume_role(RoleArn=CANARY_ROLE_ARN, RoleSessionName=f"vams-validation-{run_id[:8]}",
                               DurationSeconds=CANARY_SESSION_SECONDS)
    credentials = response["Credentials"]
    return boto3.client("s3", region_name=region, config=retry_config,
                        aws_access_key_id=credentials["AccessKeyId"],
                        aws_secret_access_key=credentials["SecretAccessKey"],
                        aws_session_token=credentials["SessionToken"])


def _web_origin() -> Optional[str]:
    """The deployment's web origin (`scheme://host[:port]`) from the deployed web URL (a deploy-time
    value), or None when the deployment publishes none (no web app). Other lookup errors propagate."""
    try:
        url = str(resolve(DeployTimeKeys.WEB_DEPLOYED_URL) or "").strip()
    except KeyError:
        return None
    if not url:
        return None
    if "://" not in url:
        url = "https://" + url
    parsed = urlparse(url)
    if not parsed.netloc:
        return None
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"


_sleep: Callable[[float], None] = time.sleep
_monotonic: Callable[[], float] = time.monotonic


#######################
# Rows
#######################

def _rows_of_id(bucket_id: str) -> List[Dict[str, Any]]:
    response = buckets_table.query(KeyConditionExpression=Key("bucketId").eq(bucket_id), ConsistentRead=True)
    return list(response.get("Items") or [])


def _bucket_rows(bucket_name: str) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    kwargs = {"IndexName": BUCKET_NAME_INDEX, "KeyConditionExpression": Key("bucketName").eq(bucket_name)}
    while True:
        response = buckets_table.query(**kwargs)
        rows.extend(response.get("Items") or [])
        if "LastEvaluatedKey" not in response:
            return rows
        kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]


def _location_rows(row: Dict[str, Any], bucket_rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The rows of the row's location (bucket name and canonical prefix), the row included."""
    prefix = location_prefix(row.get("baseAssetsPrefix"))
    group = [candidate for candidate in bucket_rows if location_prefix(candidate.get("baseAssetsPrefix")) == prefix]
    if not any(candidate.get("bucketId") == row.get("bucketId") for candidate in group):
        group.append(row)
    return group


def _runtime_rows(group: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [member for member in group if registration_source(member) == SOURCE_RUNTIME and not is_retired(member)]


#######################
# Checks
#######################

def _bucket_region(location_constraint: Optional[str]) -> str:
    if not location_constraint:
        return "us-east-1"
    if location_constraint == "EU":
        return "eu-west-1"
    return str(location_constraint)


def check_owner_and_region(s3, bucket: str, region: str) -> Dict[str, str]:
    try:
        response = s3.get_bucket_location(Bucket=bucket, ExpectedBucketOwner=DEPLOYMENT_ACCOUNT_ID)
    except ClientError as error:
        if _error_code(error) in _MISSING_BUCKET_CODES:
            return _entry(CHECK_OWNER, FAIL, OWNER_MISSING)
        if _denied(error):
            return _entry(CHECK_OWNER, FAIL, OWNER_DENIED)
        return _entry(CHECK_OWNER, FAIL, RETRY)
    if _bucket_region(response.get("LocationConstraint")) != region:
        return _entry(CHECK_OWNER, FAIL, OWNER_REGION)
    return _entry(CHECK_OWNER, PASS, OWNER_PASS)


def check_versioning(s3, bucket: str) -> Dict[str, str]:
    try:
        response = s3.get_bucket_versioning(Bucket=bucket, ExpectedBucketOwner=DEPLOYMENT_ACCOUNT_ID)
    except ClientError as error:
        return _entry(CHECK_VERSIONING, FAIL, VERSIONING_DENIED if _denied(error) else RETRY)
    if response.get("Status") != "Enabled":
        return _entry(CHECK_VERSIONING, FAIL, VERSIONING_OFF)
    return _entry(CHECK_VERSIONING, PASS, VERSIONING_PASS)


def _key_matches(configured: str, declared_arn: str) -> bool:
    """Whether the bucket's default key (an ARN or a key id) is the declared key ARN."""
    configured = str(configured or "")
    return configured == declared_arn or (bool(configured) and declared_arn.endswith(":key/" + configured))


# The AWS managed key of Amazon S3 as a default encryption names it (or names no key at all).
_AWS_MANAGED_S3_KEY = re.compile(r"^(arn:[a-z-]+:kms:[a-z0-9-]+:\d{12}:)?alias/aws/s3$")
_KEY_ID_SHOWN = re.compile(r"^[A-Za-z0-9/_-]{1,256}$")


def _customer_managed_key_id(configured: Any) -> Optional[str]:
    """The key id (or alias name) of a default encryption key that is not the AWS managed `aws/s3` key; None
    for no key or the AWS managed one. An ARN is shown as its key part only, so no account id is answered."""
    configured = str(configured or "").strip()
    if not configured or _AWS_MANAGED_S3_KEY.match(configured):
        return None
    shown = configured.split(":", 5)[5] if configured.startswith("arn:") and configured.count(":") >= 5 \
        else configured
    shown = shown[len("key/"):] if shown.startswith("key/") else shown
    return shown if _KEY_ID_SHOWN.match(shown) else "(not shown)"


def check_encryption(s3, bucket: str, declared_key_arn: str) -> Dict[str, str]:
    try:
        response = s3.get_bucket_encryption(Bucket=bucket, ExpectedBucketOwner=DEPLOYMENT_ACCOUNT_ID)
    except ClientError as error:
        if _error_code(error) == "ServerSideEncryptionConfigurationNotFoundError":
            return _entry(CHECK_ENCRYPTION, FAIL, ENCRYPTION_NONE)
        return _entry(CHECK_ENCRYPTION, FAIL, ENCRYPTION_DENIED if _denied(error) else RETRY)
    rules = (response.get("ServerSideEncryptionConfiguration") or {}).get("Rules") or []
    defaults = [(rule.get("ApplyServerSideEncryptionByDefault") or {}) for rule in rules]
    defaults = [default for default in defaults if default.get("SSEAlgorithm")]
    if not defaults:
        return _entry(CHECK_ENCRYPTION, FAIL, ENCRYPTION_NONE)
    default = defaults[0]
    if declared_key_arn:
        if not str(default.get("SSEAlgorithm")).startswith("aws:kms") \
                or not _key_matches(default.get("KMSMasterKeyID"), declared_key_arn):
            return _entry(CHECK_ENCRYPTION, FAIL, ENCRYPTION_KEY)
    elif str(default.get("SSEAlgorithm")).startswith("aws:kms"):
        # A customer managed key the registration does not name: the access policy has no key-policy
        # statements for it, so the deployment's writes would be refused.
        key_id = _customer_managed_key_id(default.get("KMSMasterKeyID"))
        if key_id is not None:
            return _entry(CHECK_ENCRYPTION, FAIL, ENCRYPTION_UNNAMED_KEY.format(key=key_id))
    return _entry(CHECK_ENCRYPTION, PASS, ENCRYPTION_PASS)


def check_not_public(s3, bucket: str) -> Dict[str, str]:
    try:
        response = s3.get_bucket_policy_status(Bucket=bucket, ExpectedBucketOwner=DEPLOYMENT_ACCOUNT_ID)
    except ClientError as error:
        if _error_code(error) == "NoSuchBucketPolicy":
            return _entry(CHECK_NOT_PUBLIC, PASS, PUBLIC_PASS)
        return _entry(CHECK_NOT_PUBLIC, FAIL, PUBLIC_DENIED if _denied(error) else RETRY)
    if (response.get("PolicyStatus") or {}).get("IsPublic") is True:
        return _entry(CHECK_NOT_PUBLIC, FAIL, PUBLIC_FAIL)
    return _entry(CHECK_NOT_PUBLIC, PASS, PUBLIC_PASS)


def _first_version_key(s3, bucket: str, prefix: str, key_marker: Optional[str] = None) -> Optional[str]:
    kwargs = {"Bucket": bucket, "Prefix": prefix, "MaxKeys": 1, "ExpectedBucketOwner": DEPLOYMENT_ACCOUNT_ID}
    if key_marker:
        kwargs["KeyMarker"] = key_marker
    response = s3.list_object_versions(**kwargs)
    keys = [item.get("Key") for item in (response.get("Versions") or []) + (response.get("DeleteMarkers") or [])]
    keys = [key for key in keys if key]
    return min(keys) if keys else None


def check_layout(s3, bucket: str, row: Dict[str, Any]) -> Dict[str, str]:
    """A registration whose layout was not given needs an empty prefix (no version, no delete
    marker). The probe folder of an earlier run is skipped: its key range is listed past.

    The test is about data that was there before VAMS used the location. A registration that was brought
    back, or that was enabled before (`ever_active`), keeps its stored layout: the layout cannot change
    after registration, and the files under the prefix are the ones VAMS wrote with it, so checking them
    would fail every later run on VAMS's own files (and enable needs a passed run)."""
    if row.get("revivedFrom"):
        return _entry(CHECK_LAYOUT, PASS, LAYOUT_REVIVED)
    if row.get("layoutExplicit") is True:
        return _entry(CHECK_LAYOUT, PASS, LAYOUT_EXPLICIT)
    if ever_active(row):
        return _entry(CHECK_LAYOUT, PASS, LAYOUT_IN_USE)
    prefix = normalize_base_prefix(row.get("baseAssetsPrefix"))
    probe_folder = prefix + VALIDATION_PROBE_FOLDER + "/"
    try:
        first = _first_version_key(s3, bucket, prefix)
        if first is not None and first.startswith(probe_folder):
            # Every key below the folder sorts before it; list from the first key past the folder
            # ('0' is the character after '/').
            first = _first_version_key(s3, bucket, prefix, key_marker=probe_folder[:-1] + "0")
    except ClientError as error:
        return _entry(CHECK_LAYOUT, FAIL, LAYOUT_DENIED if _denied(error) else RETRY)
    if first is not None:
        return _entry(CHECK_LAYOUT, FAIL, LAYOUT_NOT_EMPTY)
    return _entry(CHECK_LAYOUT, PASS, LAYOUT_EMPTY)


def object_lock_probe_refusal(s3, bucket: str) -> Optional[Dict[str, str]]:
    """The `probeReadWrite` failure that keeps the run from writing its test object, or None when it may write.

    Only two answers let the write run: a read of the Object Lock configuration that sets no default retention,
    and Amazon S3's answer that the bucket has no Object Lock configuration. A default retention (governance or
    compliance) would keep the test object until the retention ends (PROBE_OBJECT_LOCK). A refused read
    (PROBE_OBJECT_LOCK_DENIED) or any other error (PROBE_OBJECT_LOCK_RETRY) cannot tell whether the test object
    could be removed, so nothing is written either (fail closed)."""
    try:
        response = s3.get_object_lock_configuration(Bucket=bucket, ExpectedBucketOwner=DEPLOYMENT_ACCOUNT_ID)
    except ClientError as error:
        if _error_code(error) == "ObjectLockConfigurationNotFoundError":
            return None
        logger.info(f"The Object Lock configuration could not be read ({_error_code(error) or 'error'}); "
                    "no test object is written")
        return _entry(CHECK_PROBE, FAIL, PROBE_OBJECT_LOCK_DENIED if _denied(error) else PROBE_OBJECT_LOCK_RETRY)
    configuration = response.get("ObjectLockConfiguration") or {}
    retention = (configuration.get("Rule") or {}).get("DefaultRetention") or {}
    if configuration.get("ObjectLockEnabled") == "Enabled" and retention.get("Mode"):
        return _entry(CHECK_PROBE, FAIL, PROBE_OBJECT_LOCK)
    return None


def write_probe(s3, bucket: str, probe_key: str) -> Tuple[Dict[str, str], bool]:
    """Write, read back and list the test object (the removal is `remove_probe`, in the run's finally).
    Returns the check and whether Amazon S3 accepted the write (the object then exists until removed)."""
    try:
        s3.put_object(Bucket=bucket, Key=probe_key, Body=_PROBE_BODY, ChecksumAlgorithm="SHA256",
                      ContentType="text/plain", ExpectedBucketOwner=DEPLOYMENT_ACCOUNT_ID)
    except ClientError:
        return _entry(CHECK_PROBE, FAIL, PROBE_WRITE), False
    try:
        response = s3.get_object(Bucket=bucket, Key=probe_key, ChecksumMode="ENABLED",
                                 ExpectedBucketOwner=DEPLOYMENT_ACCOUNT_ID)
        body = response["Body"].read()
    except ClientError:
        return _entry(CHECK_PROBE, FAIL, PROBE_READ), True
    if body != _PROBE_BODY:
        return _entry(CHECK_PROBE, FAIL, PROBE_MISMATCH), True
    try:
        listed = s3.list_objects_v2(Bucket=bucket, Prefix=probe_key, MaxKeys=1,
                                    ExpectedBucketOwner=DEPLOYMENT_ACCOUNT_ID)
    except ClientError:
        return _entry(CHECK_PROBE, FAIL, PROBE_LIST), True
    if not any(item.get("Key") == probe_key for item in listed.get("Contents") or []):
        return _entry(CHECK_PROBE, FAIL, PROBE_LIST), True
    return _entry(CHECK_PROBE, PASS, PROBE_PASS), True


def _probe_versions(s3, bucket: str, probe_key: str) -> List[Dict[str, Any]]:
    response = s3.list_object_versions(Bucket=bucket, Prefix=probe_key, ExpectedBucketOwner=DEPLOYMENT_ACCOUNT_ID)
    return [item for item in (response.get("Versions") or []) + (response.get("DeleteMarkers") or [])
            if item.get("Key") == probe_key]


# What `remove_probe` found.
REMOVAL_DONE = "removed"  # no version or delete marker of the key is left
REMOVAL_UNLISTED = "unlisted"  # the versions could not be listed, so nothing was found to remove
REMOVAL_LEFT = "left"  # a version or delete marker it listed is still there (a delete or a later list refused)


def remove_probe(s3, bucket: str, probe_key: str) -> str:
    """Remove every version and delete marker of the key: REMOVAL_DONE, REMOVAL_UNLISTED or REMOVAL_LEFT."""
    listed = False
    try:
        for _attempt in range(3):
            items = _probe_versions(s3, bucket, probe_key)
            listed = True
            if not items:
                return REMOVAL_DONE
            for item in items:
                kwargs = {"Bucket": bucket, "Key": probe_key, "ExpectedBucketOwner": DEPLOYMENT_ACCOUNT_ID}
                if item.get("VersionId"):
                    kwargs["VersionId"] = item["VersionId"]
                s3.delete_object(**kwargs)
        return REMOVAL_LEFT if _probe_versions(s3, bucket, probe_key) else REMOVAL_DONE
    except ClientError as error:
        code = _error_code(error) or type(error).__name__
        if listed:
            logger.warning(f"The test object could not be removed ({code})")
            return REMOVAL_LEFT
        logger.warning(f"The test object's versions could not be listed for its removal ({code})")
        return REMOVAL_UNLISTED


def probe_after_removal(entry: Optional[Dict[str, str]], written: bool, removal: str) -> Optional[Dict[str, str]]:
    """The probe check once the run removed a key it wrote or tried to write (`written`: Amazon S3 accepted the
    write). A key is left when the removal listed a version it could not remove, or when an accepted write could
    not be listed for its removal. A key left fails the check: with PROBE_REMOVE when every probe step passed,
    else with the first failure's reason followed by PROBE_LEFT. Otherwise the check keeps its first failure,
    so a refused write is reported as such even when the removal's listing is refused too."""
    if removal != REMOVAL_LEFT and not (written and removal != REMOVAL_DONE):
        return entry
    if entry is None or entry["result"] == PASS or entry["reason"] == PROBE_REMOVE:
        return _entry(CHECK_PROBE, FAIL, PROBE_REMOVE)
    if entry["reason"].endswith(PROBE_LEFT):
        return entry
    return _entry(CHECK_PROBE, FAIL, f"{entry['reason']}. {PROBE_LEFT}")


def _outside_prefix(prefix: str) -> str:
    outside = ".vams-validation-outside/"
    return "vams-validation-outside/" if outside.startswith(prefix) else outside


def check_prefix_scope(s3, bucket: str, row: Dict[str, Any]) -> Dict[str, str]:
    prefix = normalize_base_prefix(row.get("baseAssetsPrefix"))
    if not prefix:
        return _entry(CHECK_PREFIX_SCOPE, PASS, SCOPE_ROOT)
    try:
        s3.list_objects_v2(Bucket=bucket, Prefix=_outside_prefix(prefix), MaxKeys=1,
                           ExpectedBucketOwner=DEPLOYMENT_ACCOUNT_ID)
    except ClientError as error:
        if _denied(error):
            return _entry(CHECK_PREFIX_SCOPE, PASS, SCOPE_PASS)
        return _entry(CHECK_PREFIX_SCOPE, FAIL, RETRY)
    return _entry(CHECK_PREFIX_SCOPE, FAIL, SCOPE_FAIL)


def check_canary(bucket: str, region: str, probe_key: str, run_id: str,
                 canary_key: Optional[str] = None) -> Dict[str, str]:
    """Read the test object as the canary role, then write `canary_key` beside it: both refused (403) passes;
    anything read or written fails. The caller removes `canary_key` with the test object."""
    if not CANARY_ROLE_ARN:
        return _entry(CHECK_CANARY, FAIL, RETRY)
    try:
        canary = _canary_s3_client(region, run_id)
    except Exception as error:
        logger.warning(f"The canary role could not be assumed ({_error_code(error) or type(error).__name__})")
        return _entry(CHECK_CANARY, FAIL, RETRY)
    try:
        response = canary.get_object(Bucket=bucket, Key=probe_key, ExpectedBucketOwner=DEPLOYMENT_ACCOUNT_ID)
        body = response.get("Body")
        if body is not None:
            body.close()
    except ClientError as error:
        if not _denied(error):
            return _entry(CHECK_CANARY, FAIL, RETRY)
    else:
        return _entry(CHECK_CANARY, FAIL, CANARY_FAIL)
    if not canary_key:
        return _entry(CHECK_CANARY, PASS, CANARY_PASS)
    try:
        canary.put_object(Bucket=bucket, Key=canary_key, Body=b"", ExpectedBucketOwner=DEPLOYMENT_ACCOUNT_ID)
    except ClientError as error:
        if _denied(error):
            return _entry(CHECK_CANARY, PASS, CANARY_PASS)
        return _entry(CHECK_CANARY, FAIL, RETRY)
    return _entry(CHECK_CANARY, FAIL, CANARY_WRITE_FAIL)


def _eventbridge_on(s3, bucket: str) -> Tuple[Optional[bool], Optional[Dict[str, str]]]:
    try:
        response = s3.get_bucket_notification_configuration(Bucket=bucket, ExpectedBucketOwner=DEPLOYMENT_ACCOUNT_ID)
    except ClientError as error:
        return None, _entry(CHECK_EVENTS, FAIL, EVENTS_DENIED if _denied(error) else RETRY)
    if "EventBridgeConfiguration" not in response:
        return False, _entry(CHECK_EVENTS, FAIL, EVENTS_OFF)
    return True, None


def _probe_recorded(members: List[Dict[str, Any]], run_id: str) -> bool:
    for member in members:
        item = buckets_table.get_item(Key={"bucketId": member["bucketId"], SORT_KEY: member[SORT_KEY]},
                                      ConsistentRead=True).get("Item") or {}
        validation = item.get(VALIDATION_FIELD) if isinstance(item.get(VALIDATION_FIELD), dict) else {}
        if validation.get("runId") == run_id and isinstance(validation.get(PROBE_CREATED_FIELD), dict):
            return True
    return False


def wait_for_probe_event(members: List[Dict[str, Any]], run_id: str) -> bool:
    """Whether the run-time ingest recorded the test object's Object Created event of this run on a row of
    the location (`validation.probeCreated`) within EVENT_WAIT_SECONDS."""
    deadline = _monotonic() + EVENT_WAIT_SECONDS
    while True:
        if _probe_recorded(members, run_id):
            return True
        if _monotonic() >= deadline:
            return False
        _sleep(EVENT_POLL_SECONDS)


def _origin_allowed(origin: str, allowed: List[str]) -> Optional[str]:
    """How a rule's allowed origins admit the web app's origin: PASS when one names it (exactly, or by a
    pattern narrower than every origin), WARN when only a pattern that admits every origin does, None
    when none does."""
    every_origin = False
    for pattern in allowed or []:
        pattern = str(pattern or "").strip().lower()
        if _EVERY_ORIGIN.match(pattern):
            every_origin = True
        elif pattern == origin or ("*" in pattern and fnmatch.fnmatchcase(origin, pattern)):
            return PASS
    return WARN if every_origin else None


def check_cors(s3, bucket: str) -> Dict[str, str]:
    try:
        origin = _web_origin()
    except Exception as error:
        logger.warning(f"The web app's address could not be read ({type(error).__name__})")
        return _entry(CHECK_CORS, FAIL, RETRY)
    if origin is None:
        return _entry(CHECK_CORS, PASS, CORS_NO_WEB)
    try:
        response = s3.get_bucket_cors(Bucket=bucket, ExpectedBucketOwner=DEPLOYMENT_ACCOUNT_ID)
    except ClientError as error:
        if _error_code(error) == "NoSuchCORSConfiguration":
            return _entry(CHECK_CORS, FAIL, CORS_FAIL)
        return _entry(CHECK_CORS, FAIL, CORS_DENIED if _denied(error) else RETRY)
    # A rule that names the web origin passes. One that admits every origin also lets any other web page
    # read the responses of a presigned URL in a browser that holds one: it works, but is reported.
    every_origin = False
    for rule in response.get("CORSRules") or []:
        methods = {str(method).upper() for method in rule.get("AllowedMethods") or []}
        exposed = {str(header).lower() for header in rule.get("ExposeHeaders") or []}
        if not (set(_CORS_METHODS) <= methods and "etag" in exposed):
            continue
        admitted = _origin_allowed(origin, rule.get("AllowedOrigins") or [])
        if admitted == PASS:
            return _entry(CHECK_CORS, PASS, CORS_PASS)
        every_origin = every_origin or admitted == WARN
    if every_origin:
        return _entry(CHECK_CORS, WARN, CORS_EVERY_ORIGIN)
    return _entry(CHECK_CORS, FAIL, CORS_FAIL)


def check_location(row: Dict[str, Any], bucket_rows: List[Dict[str, Any]]) -> Dict[str, str]:
    """The overlap check of the register route again (another registration may have been stored since),
    and the buckets VAMS keeps other data in."""
    owned, complete = vams_owned_bucket_names(logger)
    if is_vams_owned_bucket(row.get("bucketName"), owned):
        return _entry(CHECK_LOCATION, FAIL, LOCATION_VAMS)
    prefix = location_prefix(row.get("baseAssetsPrefix"))
    for other in bucket_rows:
        other_prefix = location_prefix(other.get("baseAssetsPrefix"))
        if other_prefix == prefix:
            if registration_source(other) == SOURCE_STATIC and not is_retired(other):
                return _entry(CHECK_LOCATION, FAIL, LOCATION_STATIC)
            continue
        if prefixes_overlap(other_prefix, prefix):
            return _entry(CHECK_LOCATION, FAIL, LOCATION_OVERLAP)
    if not complete:
        return _entry(CHECK_LOCATION, FAIL, RETRY)
    return _entry(CHECK_LOCATION, PASS, LOCATION_PASS)


def _access_policy_deployment():
    """The deployment values of the generated statements (the builder's environment value)."""
    return deployment_from_environment()


def check_bucket_policy(s3, bucket: str, row: Dict[str, Any]) -> Dict[str, str]:
    """Advisory: whether the bucket policy holds every statement VAMS generates for the registration (any
    statement equal to one, its Sid aside). A warning, never a failure: the probe and canary checks already
    prove the access; this one finds a policy that grants more or differently than generated. Nothing of the
    bucket's policy is logged or answered."""
    try:
        expected = bucket_policy_statements(row, _access_policy_deployment())
    except AccessPolicyError as error:
        logger.warning(f"The generated bucket policy could not be built: {error}")
        return _entry(CHECK_BUCKET_POLICY, WARN, POLICY_UNKNOWN)
    try:
        response = s3.get_bucket_policy(Bucket=bucket, ExpectedBucketOwner=DEPLOYMENT_ACCOUNT_ID)
    except ClientError as error:
        if _error_code(error) == "NoSuchBucketPolicy":
            return _entry(CHECK_BUCKET_POLICY, WARN, POLICY_MISSING)
        return _entry(CHECK_BUCKET_POLICY, WARN, POLICY_DENIED if _denied(error) else RETRY)
    if missing_statements(str(response.get("Policy") or ""), expected):
        return _entry(CHECK_BUCKET_POLICY, WARN, POLICY_MISSING)
    return _entry(CHECK_BUCKET_POLICY, PASS, POLICY_PASS)


def check_access_logging(s3, bucket: str) -> Dict[str, str]:
    try:
        response = s3.get_bucket_logging(Bucket=bucket, ExpectedBucketOwner=DEPLOYMENT_ACCOUNT_ID)
    except ClientError as error:
        return _entry(CHECK_ACCESS_LOGGING, WARN, LOGGING_DENIED if _denied(error) else RETRY)
    if response.get("LoggingEnabled"):
        return _entry(CHECK_ACCESS_LOGGING, PASS, LOGGING_PASS)
    return _entry(CHECK_ACCESS_LOGGING, WARN, LOGGING_OFF)


#######################
# The run
#######################

def run_checks(row: Dict[str, Any], run_id: str, members: List[Dict[str, Any]],
               bucket_rows: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    """Every check of one run, in CHECK_ORDER. The test object is removed in the finally, whatever a
    later check does; a removal that leaves a version or marker behind fails `probeReadWrite`."""
    bucket = str(row.get("bucketName") or "")
    region = str(row.get("bucketRegion") or DEPLOYMENT_REGION)
    s3 = _s3_client(region)
    probe_key = validation_probe_key(row, run_id)
    canary_key = probe_key + CANARY_KEY_SUFFIX
    results: Dict[str, Dict[str, str]] = {}

    results[CHECK_OWNER] = check_owner_and_region(s3, bucket, region)
    if results[CHECK_OWNER]["result"] != PASS:
        # Every other check but `location` (the table only) reads or writes the bucket, and none can tell
        # anything while the bucket is missing, belongs to another account, is in another Region or
        # refuses this deployment: each answers `notRun` (the advisory checks too), never "try again".
        results[CHECK_LOCATION] = check_location(row, bucket_rows)
        for check in CHECK_ORDER:
            if check not in results:
                results[check] = _entry(check, NOT_RUN_RESULT, NOT_RUN)
        return [results[check] for check in CHECK_ORDER]
    results[CHECK_VERSIONING] = check_versioning(s3, bucket)
    results[CHECK_ENCRYPTION] = check_encryption(s3, bucket, str(row.get("bucketKmsKeyArn") or ""))
    results[CHECK_NOT_PUBLIC] = check_not_public(s3, bucket)
    results[CHECK_LAYOUT] = check_layout(s3, bucket, row)
    results[CHECK_LOCATION] = check_location(row, bucket_rows)

    may_write = all(results[check]["result"] == PASS for check in (CHECK_OWNER, CHECK_LAYOUT, CHECK_LOCATION))
    probe_attempted = False
    probe_written = False
    canary_attempted = False
    try:
        lock_refusal = object_lock_probe_refusal(s3, bucket) if may_write else None
        if lock_refusal is not None:
            results[CHECK_PROBE] = lock_refusal
        elif may_write:
            probe_attempted = True
            results[CHECK_PROBE], probe_written = write_probe(s3, bucket, probe_key)
        else:
            results[CHECK_PROBE] = _entry(CHECK_PROBE, NOT_RUN_RESULT, NOT_RUN)
        probe_present = results[CHECK_PROBE]["result"] == PASS
        results[CHECK_PREFIX_SCOPE] = (check_prefix_scope(s3, bucket, row) if results[CHECK_OWNER]["result"] == PASS
                                       else _entry(CHECK_PREFIX_SCOPE, NOT_RUN_RESULT, NOT_RUN))
        canary_attempted = probe_present
        results[CHECK_CANARY] = (check_canary(bucket, region, probe_key, run_id, canary_key) if probe_present
                                 else _entry(CHECK_CANARY, NOT_RUN_RESULT, NOT_RUN))
        eventbridge, refusal = _eventbridge_on(s3, bucket)
        if refusal is not None:
            results[CHECK_EVENTS] = refusal
        elif not probe_present:
            results[CHECK_EVENTS] = _entry(CHECK_EVENTS, NOT_RUN_RESULT, NOT_RUN)
        elif wait_for_probe_event(members, run_id):
            results[CHECK_EVENTS] = _entry(CHECK_EVENTS, PASS, EVENTS_PASS)
        else:
            results[CHECK_EVENTS] = _entry(CHECK_EVENTS, FAIL, EVENTS_TIMEOUT)
    finally:
        # A refused write keeps its own reason when the removal cannot list the key either (nothing was written);
        # a written key the removal leaves behind is named after the first failure (`probe_after_removal`).
        removals = []
        if probe_attempted:
            removals.append((probe_written, remove_probe(s3, bucket, probe_key)))
        # The canary's key exists only when its write was allowed (the check failed); remove it either way.
        if canary_attempted:
            canary_written = (results.get(CHECK_CANARY) or {}).get("reason") == CANARY_WRITE_FAIL
            removals.append((canary_written, remove_probe(s3, bucket, canary_key)))
        for written, removal in removals:
            checked = probe_after_removal(results.get(CHECK_PROBE), written, removal)
            if checked is not None:
                results[CHECK_PROBE] = checked

    results[CHECK_CORS] = check_cors(s3, bucket)
    results[CHECK_ACCESS_LOGGING] = check_access_logging(s3, bucket)
    results[CHECK_BUCKET_POLICY] = check_bucket_policy(s3, bucket, row)
    return [results[check] for check in CHECK_ORDER]


def _parse_request(event: Any) -> Tuple[str, str]:
    if not isinstance(event, dict):
        raise ValidationRequestError("not an object")
    bucket_id = event.get("bucketId")
    run_id = event.get("runId")
    if not isinstance(bucket_id, str) or not _BUCKET_ID.match(bucket_id):
        raise ValidationRequestError("bucketId")
    if not isinstance(run_id, str) or not _RUN_ID.match(run_id):
        raise ValidationRequestError("runId")
    return bucket_id, run_id


def stored_versioning_value(checks: List[Dict[str, str]]) -> Optional[bool]:
    """The `isVersioningEnabled` value a run's checks establish, or None to leave every row's value as it is.

    Only a definite answer sets it: a `versioning` check that passed (True), or one that failed because versioning
    is not enabled (False, VERSIONING_OFF). A refused read (VERSIONING_DENIED), a read that could not run (RETRY),
    `notRun` and an absent check (a run that stopped on an error) tell nothing about the bucket. Bucket sync reads
    the value on active registrations, so a refused read during a re-validation must not turn true into false."""
    for check in checks:
        if check.get("check") != CHECK_VERSIONING:
            continue
        if check.get("result") == PASS:
            return True
        if check.get("result") == FAIL and check.get("reason") == VERSIONING_OFF:
            return False
        return None
    return None


def write_result(members: List[Dict[str, Any]], run_id: str, result: Dict[str, Any],
                 versioning_enabled: Optional[bool]) -> List[str]:
    """Write the run's result on every run-time row of the location whose current run is this one.
    `versioning_enabled` None leaves each row's `isVersioningEnabled` as it is (`stored_versioning_value`).
    Returns the bucketIds written (a row with a newer run is left as it is)."""
    names = {"#v": VALIDATION_FIELD, "#runId": "runId"}
    values: Dict[str, Any] = {":runId": run_id}
    sets = []
    for field in ("state", "startedAt", "finishedAt", "settingsHash", "checks"):
        names[f"#{field}"] = field
        values[f":{field}"] = result[field]
        sets.append(f"#v.#{field} = :{field}")
    if versioning_enabled is not None:
        names["#versioning"] = "isVersioningEnabled"
        values[":versioning"] = versioning_enabled
        sets.append("#versioning = :versioning")
    written = []
    for member in members:
        try:
            buckets_table.update_item(
                Key={"bucketId": member["bucketId"], SORT_KEY: member[SORT_KEY]},
                UpdateExpression="SET " + ", ".join(sets),
                ConditionExpression="#v.#runId = :runId",
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
            )
            written.append(member["bucketId"])
        except ClientError as error:
            if _error_code(error) != "ConditionalCheckFailedException":
                raise
            logger.info(f"Registration {member['bucketId']} has a newer validation run; result of {run_id} not written")
    return written


@audited_handler
def lambda_handler(event, context: LambdaContext) -> Dict[str, Any]:
    """Run one requested validation (an asynchronous invoke from the bucket routes)."""
    try:
        bucket_id, run_id = _parse_request(event)
    except ValidationRequestError as error:
        logger.warning(f"Validation request ignored: no valid {error}")
        return {"state": "ignored"}

    rows = _rows_of_id(bucket_id)
    row = rows[0] if rows else None
    if row is None or registration_source(row) != SOURCE_RUNTIME or is_retired(row):
        logger.info(f"Validation run {run_id} ignored: registration {bucket_id} is not a run-time registration")
        return {"state": "ignored"}
    validation = row.get(VALIDATION_FIELD) if isinstance(row.get(VALIDATION_FIELD), dict) else {}
    if validation.get("runId") != run_id:
        logger.info(f"Validation run {run_id} of {bucket_id} was superseded before it started")
        return {"state": "superseded"}

    started_at = _now()
    settings_hash = validation_settings_hash(row)
    bucket_rows = _bucket_rows(str(row.get("bucketName") or ""))
    members = _runtime_rows(_location_rows(row, bucket_rows)) or [row]
    outcome = "success"
    try:
        checks = run_checks(row, run_id, members, bucket_rows)
    except Exception:
        logger.exception(f"Validation run {run_id} of {bucket_id} stopped on an error")
        checks = [_entry(CHECK_RUN, FAIL, RUN_ERROR)]
        outcome = "failed"
    state = STATE_FAILED if any(check["result"] == FAIL for check in checks) else STATE_PASSED
    versioning = stored_versioning_value(checks)
    result = {"state": state, "startedAt": started_at, "finishedAt": _now(), "settingsHash": settings_hash,
              "checks": checks}
    written = write_result(members, run_id, result, versioning)
    failed_checks = [check["check"] for check in checks if check["result"] == FAIL]
    log_action(event, "bucketValidationRun", outcome=outcome, reason="internal" if outcome == "failed" else None,
               entity_type="bucket", entity_id=bucket_id,
               changes={"state": state} if written else None,
               details={"runId": run_id, "failedChecks": failed_checks, "superseded": not written,
                        "bucketName": row.get("bucketName"),
                        "baseAssetsPrefix": location_prefix(row.get("baseAssetsPrefix"))},
               on_behalf_of=validation.get("requestedBy"))
    return {"state": state if written else "superseded", "runId": run_id}
