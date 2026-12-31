# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Asset bucket registrations added at run time: register, read, change, validate and delete.

Deployed only when ``app.assetBuckets.runtimeRegistration.enabled`` is true (the routes carry the
``RUNTIMEBUCKETS`` switch). Routes (``common/apiRoutes.py`` ``BUCKET_ROUTES``):

  * ``POST /buckets/register``             register a bucket and prefix of this account (starts ``pending``),
                                            or bring back a removed or deleted registration of the same location
  * ``GET /buckets/{bucketId}``            one registration and its latest validation
  * ``PUT /buckets/{bucketId}``            enable, disable or change a run-time registration
  * ``DELETE /buckets/{bucketId}``         remove one that was never active, disconnect one that was
  * ``POST /buckets/{bucketId}/validate``  request a validation run (202)
  * ``GET /buckets/{bucketId}/accessPolicy`` the bucket policy, key-policy statements, EventBridge step and
                                            CORS rule the registration needs (``common/bucketAccessPolicy.py``);
                                            a ``bucket`` PUT, like the other setup routes

The listing stays ``GET /buckets`` (``handlers/databases/databaseService.py``).

Authorization: Tier 1 is the route. Tier 2 is the ``bucket`` object of the registration
(``common.bucketRegistrations.bucket_authorization_object``): a caller who may not read a registration
gets the same ``404 Bucket not found`` as for one that does not exist; one who may read it but not act
on it gets 403. Registering is a ``bucket`` POST on the requested location (source ``runtime``); bringing
a removed registration back also needs GET and PUT on every stored row of the location; and the
fallback database is authorized when it is saved (``database`` GET and an asset create there). A row of
the deployment configuration is read-only to every write route. A location stored as more than one row
(``duplicateOfBucketId``, #1899) is one registration: the write routes act on every row of it, whichever
id names it, in one transaction, and need the action on every row's ``bucket`` object. Every refusal is a fixed text; no S3,
policy or row content is echoed.
"""

import json
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import boto3
from boto3.dynamodb.conditions import Attr, Key
from botocore.config import Config
from botocore.exceptions import ClientError
from aws_lambda_powertools.utilities.parser import ValidationError, parse
from aws_lambda_powertools.utilities.typing import LambdaContext

from common.apiRoutes import API_BUCKETS_REGISTER, API_BUCKET_ACCESS_POLICY, API_BUCKET_BY_ID, API_BUCKET_VALIDATE
from common.bucketAccessPolicy import AccessPolicyError, deployment_from_environment, deployment_web_origin, \
    generate_access_policy
from common.auth.apiEvent import normalize_event
from common.bucketRegistrations import (
    ASSET_LAYOUT_DATABASE_ASSET_ID,
    PROBE_ENDPOINT_BUCKET,
    PROBE_ENDPOINT_BUCKET_REGISTER,
    PROBE_ENDPOINT_BUCKET_UPDATE,
    REGISTRATION_ADOPTION_FIELDS,
    REGISTRATION_DUPLICATE_OF_FIELD,
    REGISTRATION_RETIRED_FIELD,
    REGISTRATION_SOURCE_FIELD,
    REGISTRATION_STATUS_FIELD,
    RESERVED_DATABASE_ID_MESSAGE,
    SOURCE_RUNTIME,
    SOURCE_STATIC,
    STATE_ACTIVE,
    STATE_DISABLED,
    STATE_DISCONNECTED,
    STATE_PENDING,
    TRANSITION_FROM_NONE,
    bucket_authorization_object,
    transition_time,
    with_recorded_removal,
    with_transition,
    advisory_permission_batch,
    bucket_listing_fields,
    bucket_row_permissions,
    database_reader,
    database_id_reserved_on,
    ever_active,
    generated_fallback_database_id,
    is_retired,
    layout_of,
    location_prefix,
    prefixes_overlap,
    primary_bucket_id,
    registration_source,
    registration_state,
    runtime_registration_pair,
    validation_settings_hash,
)
from common.dynamodb import database_authorization_object, query_all_items
from common.eventLogSummary import event_log_summary
from common.pagingToken import bind_request
from common.runtimeBucketEvents import (
    CHECK_FAIL,
    RULES_FUNCTION_RESOURCE_KEY,
    VALIDATION_FAILED,
    VALIDATION_FUNCTION_RESOURCE_KEY,
    VALIDATION_PASSED,
    VALIDATION_RUNNING,
    is_vams_owned_bucket,
    request_rules_reconcile,
    request_validation,
    vams_owned_bucket_names,
)
from customLogging.auditLogging import audited_handler, log_action
from customLogging.logger import safeLogger
from handlers.auth import request_to_claims
from handlers.authz import CasbinEnforcer
from models.buckets import (
    BUCKET_ID_PATTERN,
    BucketAccessPolicyModel,
    BucketDetailModel,
    BucketValidationModel,
    DeleteBucketResponseModel,
    RegisterBucketRequestModel,
    RegisterBucketResponseModel,
    UpdateBucketRequestModel,
    UpdateBucketResponseModel,
    ValidateBucketResponseModel,
)
from models.common import (
    APIGatewayProxyResponseV2,
    VAMSGeneralErrorResponse,
    authorization_error,
    general_error,
    internal_error,
    success,
    validation_error,
    validation_error_message,
)

retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})
dynamodb = boto3.resource('dynamodb', config=retry_config)
logger = safeLogger(service_name="BucketService")

try:
    from common.resourceNames import ResourceKeys, get_resource_name, get_table_name
    s3_asset_buckets_table_name = get_table_name(ResourceKeys.S3_ASSET_BUCKETS_STORAGE_TABLE)
    database_table_name = get_table_name(ResourceKeys.DATABASE_STORAGE_TABLE)
except Exception:
    logger.exception("Failed resolving resource names")
    raise

buckets_table = dynamodb.Table(s3_asset_buckets_table_name)
database_table = dynamodb.Table(database_table_name)
# The asynchronous invoke of the rules reconcile after a status change (an Event invoke; the reconcile
# rebuilds every pattern from the table, so a retried request is harmless).
lambda_client = boto3.client('lambda', config=retry_config)

BUCKET_NAME_INDEX = "bucketNameGSI"
SORT_KEY = "bucketName:baseAssetsPrefix"

# The deployment the routes serve: its Region (Lambda's own), account and partition (set by the CDK
# builder), the other Regions a run-time bucket may be in, and the most run-time registrations.
DEPLOYMENT_REGION = os.environ.get("AWS_REGION", "")
DEPLOYMENT_ACCOUNT_ID = os.environ.get("DEPLOYMENT_ACCOUNT_ID", "")
DEPLOYMENT_PARTITION = os.environ.get("DEPLOYMENT_PARTITION", "aws")
RUNTIME_BUCKET_REGIONS = tuple(region.strip() for region in os.environ.get("RUNTIME_BUCKET_REGIONS", "").split(",")
                               if region.strip())
try:
    RUNTIME_BUCKET_MAX_COUNT = int(os.environ.get("RUNTIME_BUCKET_MAX_COUNT", "25"))
except ValueError:
    RUNTIME_BUCKET_MAX_COUNT = 25

# How long a passed validation enables a registration, and how long a requested run blocks another.
VALIDATION_VALID_FOR = timedelta(hours=24)
VALIDATION_RUN_WINDOW = timedelta(minutes=15)
# The one check a run that Lambda did not accept carries (a fixed reason, like every check's).
VALIDATION_NOT_STARTED_CHECK = {"check": "start", "result": CHECK_FAIL,
                                "reason": "The validation could not be started; try again"}

# The fixed answers. None of them names another registration, a policy or bucket content.
MSG_NOT_FOUND = "Bucket not found"
MSG_STATIC = "This bucket and prefix are defined in the deployment configuration and cannot be changed here"
MSG_CANNOT_REGISTER = "This bucket and prefix cannot be registered"
MSG_ALREADY_REGISTERED = "This bucket and prefix are already registered"
MSG_OVERLAP = "This prefix overlaps another registration of this bucket"
MSG_CONCURRENT = "Another registration of this location was made at the same time; try again"
MSG_CHANGED = "This registration changed while the request ran; try again"
MSG_REGION = "bucketRegion is not a Region this deployment allows for buckets registered at run time"
MSG_REGION_STORED = "bucketRegion must be the Region this registration was stored with"
MSG_LAYOUT_STORED = ("The layout of this registration is {layout}; it changes only with the layout "
                     "conversion tool")
MSG_LIMIT = "The most buckets that can be registered at run time are registered; delete one first"
MSG_KMS = "bucketKmsKeyArn must be a KMS key of this account in the bucket's Region"
MSG_VAMS_BUCKET = "This bucket holds other VAMS data and cannot be registered"
MSG_OTHER_ACCOUNT = ("This bucket is configured as owned by another account; only buckets of this "
                     "deployment's account can be registered at run time")
MSG_DATABASE = "defaultSyncDatabaseId not found or not available"
MSG_AUTO_CREATE_DATABASES = "autoCreateDatabases needs the {databaseId}/{assetId} layout"
# autoCreateDatabases makes bucket sync create a database for each new first-level folder, so turning it on
# needs the right to create any database (400, as the layout refusal; no database is named).
MSG_AUTO_CREATE_DATABASES_DENIED = "autoCreateDatabases needs permission to create databases"
# A fallback database the caller may read that is on another bucket: bucket sync never puts this
# registration's files there (it creates `generated_fallback_database_id` on the registration instead).
# A fallback id that names no database the caller may read is the base of the database bucket sync creates,
# `<id>-<8 hex characters>`, which must still be a database id (at most 63 characters).
FALLBACK_NEW_DATABASE_BASE_MAX = 63 - len("-12345678")
MSG_FALLBACK_NEW_NAME_TOO_LONG = (f"defaultSyncDatabaseId names a new database, which bucket sync creates as "
                                  f"<defaultSyncDatabaseId>-<8 hex characters>; use at most "
                                  f"{FALLBACK_NEW_DATABASE_BASE_MAX} characters")
MSG_FALLBACK_OTHER_BUCKET = ("A fallback database must use this bucket registration. Bucket sync would create a "
                             "new database {generated} on it instead. Name a database on this registration, or "
                             "a name for the new database.")
MSG_IMMUTABLE = "bucketName, baseAssetsPrefix, bucketRegion and assetLayout cannot be changed"
MSG_NOT_VALIDATED = ("Validate this registration and pass every check for its current settings (within "
                     "24 hours) before enabling it")
MSG_TRANSITION = "This registration cannot change from {current} to {target}"
MSG_DISCONNECTED = ("This registration is disconnected; register its bucket and prefix again to bring "
                    "it back")
MSG_DELETE_ACTIVE = "Disable this registration before deleting it"
MSG_VALIDATION_RUNNING = "A validation of this registration is already running"
# Enable while a requested run of the location has not finished (within VALIDATION_RUN_WINDOW of its start).
MSG_ENABLE_VALIDATION_RUNNING = ("A validation of this registration is running; wait for it to finish, then "
                                 "enable it if every check passed")
MSG_TOO_MANY_ROWS = "This location has too many registration rows to change in one request"

# The most rows one TransactWriteItems call writes (the DynamoDB limit).
TRANSACT_MAX_ROWS = 100

NEXT_STEPS = [
    "Allow this deployment's roles on the bucket and prefix: apply accessPolicy (also GET "
    "/buckets/{bucketId}/accessPolicy) to the bucket policy and, for a customer managed key, the key policy.",
    "Turn on Amazon EventBridge notifications on the bucket and allow the web origin in its CORS rules "
    "(accessPolicy.eventBridge and accessPolicy.cors).",
    "Run POST /buckets/{bucketId}/validate and fix every failed check.",
    "Enable the registration with PUT /buckets/{bucketId} and status active.",
]


class BucketRefusal(VAMSGeneralErrorResponse):
    """A refusal answered with its fixed message and status code."""


# The deployment's web origin for the generated CORS rule (a deploy-time value; None without a web app).
_web_origin = deployment_web_origin


#######################
# Helpers
#######################

def _request_rules_reconcile(reason: str) -> bool:
    """Ask the rules reconcile function to rebuild the run-time ingest's event patterns after a status
    change. Not fatal when it fails (logged, and the audit record of the change says so): the hourly run of
    the reconcile catches up. The function name is resolved like the copy engine's
    (common.resourceNames; the RUNTIME_BUCKET_RULES_FUNCTION_NAME environment variable overrides it)."""
    try:
        function_name = get_resource_name(RULES_FUNCTION_RESOURCE_KEY)
    except Exception as error:
        logger.warning(f"The rules reconcile function name could not be resolved ({type(error).__name__}); "
                       "the hourly run updates the event patterns")
        function_name = ""
    return request_rules_reconcile(lambda_client, function_name, reason, logger)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _user_id(claims_and_roles: Dict[str, Any]) -> str:
    return claims_and_roles["tokens"][0]


def _state_label(row: Optional[Dict[str, Any]]) -> str:
    """`<source>:<state>` of a row for its history (`none` when there is no row)."""
    if not row:
        return TRANSITION_FROM_NONE
    return f"{registration_source(row)}:{registration_state(row)}"


def _with_transition(row: Dict[str, Any], to_label: str, user_id: str, at: str) -> List[Dict[str, str]]:
    """The row's history with one change added in front, trimmed by the rule every writer keeps
    (`with_transition`). `at` is the change's `transition_time`."""
    entry = {"at": at, "from": _state_label(row), "to": to_label, "by": user_id}
    return with_transition(row.get("transitions"), entry)


# A revive records its history from the row with the removal an earlier version left unrecorded.
_with_recorded_removal = with_recorded_removal


def _allowed_regions() -> Tuple[str, ...]:
    return tuple(region for region in (DEPLOYMENT_REGION,) + RUNTIME_BUCKET_REGIONS if region)


def _reserved_bucket_names() -> List[str]:
    """The buckets VAMS keeps other data in (auxiliary previews, pipeline artefacts, access logs, the web
    app and its access logs; common.runtimeBucketEvents.vams_owned_bucket_names). A name that cannot be
    resolved is logged and not checked here; the validation's `location` check fails on it instead."""
    return vams_owned_bucket_names(logger)[0]


def _kms_key_allowed(key_arn: str, bucket_region: str) -> bool:
    """A KMS key ARN of the deployment partition and account, in the bucket's Region."""
    parts = key_arn.split(":")
    return (len(parts) == 6 and parts[1] == DEPLOYMENT_PARTITION and parts[3] == bucket_region
            and bool(DEPLOYMENT_ACCOUNT_ID) and parts[4] == DEPLOYMENT_ACCOUNT_ID)


def _bucket_rows(bucket_name: str) -> List[Dict[str, Any]]:
    """Every row of one bucket, in every state (bucketNameGSI, paged to the end)."""
    return query_all_items(buckets_table, IndexName=BUCKET_NAME_INDEX,
                           KeyConditionExpression=Key("bucketName").eq(bucket_name))


def _rows_of_id(bucket_id: str) -> List[Dict[str, Any]]:
    """The rows stored under one bucketId (one in practice)."""
    return query_all_items(buckets_table, KeyConditionExpression=Key("bucketId").eq(bucket_id))


def _group_of(row: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Every row of the row's location (bucket name and canonical prefix): the row and the rows that
    duplicate it or that it duplicates. A run-time registration has one; a revived static one may
    have more (#1899)."""
    prefix = location_prefix(row.get("baseAssetsPrefix"))
    group = [candidate for candidate in _bucket_rows(str(row.get("bucketName") or ""))
             if location_prefix(candidate.get("baseAssetsPrefix")) == prefix]
    if not any(candidate.get("bucketId") == row.get("bucketId") for candidate in group):
        group.append(row)
    return group


def _consistent_rows() -> List[Dict[str, Any]]:
    """Every row of the table, read with a strongly consistent scan paged to the end.

    The registration routes' checks against concurrent writers read this, not bucketNameGSI: a global
    secondary index answers eventually consistent reads only, so a row another request wrote a moment
    ago can be missing from it, while a consistent read of the table sees every write that completed
    before it. The table holds one row per registration (and per #1899 duplicate), a few hundred at
    most, and the scan runs only when a registration is made."""
    rows: List[Dict[str, Any]] = []
    scan_kwargs: Dict[str, Any] = {"ConsistentRead": True}
    while True:
        response = buckets_table.scan(**scan_kwargs)
        rows.extend(response.get("Items", []))
        if "LastEvaluatedKey" not in response:
            return rows
        scan_kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]


def _runtime_location_count(rows: List[Dict[str, Any]]) -> int:
    """The run-time registrations that are not deleted, counted by location (bucket name and canonical
    prefix): the rows that duplicate another row of their location are one registration with it."""
    return len({runtime_registration_pair(row) for row in rows
                if registration_source(row) == SOURCE_RUNTIME and not is_retired(row)
                and not row.get(REGISTRATION_DUPLICATE_OF_FIELD)})


def _live_overlap(rows: List[Dict[str, Any]], bucket_name: str, prefix: str, own_ids) -> bool:
    """Whether a live row of the bucket that this request did not write covers a prefix overlapping
    `prefix`."""
    return any(other.get("bucketName") == bucket_name and other.get("bucketId") not in own_ids
               and not is_retired(other)
               and prefixes_overlap(location_prefix(other.get("baseAssetsPrefix")), prefix)
               for other in rows)


def _readable(enforcer: CasbinEnforcer, row: Dict[str, Any]) -> bool:
    return enforcer.enforce(bucket_authorization_object(row), "GET")


def _may_create_databases(enforcer: CasbinEnforcer) -> bool:
    """Tier 2 `database` POST on an object that stands for any new database: no id, so only a create grant
    that no database constraint narrows allows it. Bucket sync creates the databases a registration needs
    with ids it does not know when the registration is saved."""
    return enforcer.enforce(database_authorization_object(None, ""), "POST")


def _authorize_auto_create_databases(enforcer: CasbinEnforcer) -> None:
    """Turning `autoCreateDatabases` on (register, revive or update) makes bucket sync create a database for
    each new first-level folder, so it needs the right to create any database."""
    if not _may_create_databases(enforcer):
        raise BucketRefusal(MSG_AUTO_CREATE_DATABASES_DENIED)


def _authorize_fallback_database(enforcer: CasbinEnforcer, database_id: str,
                                 registration: Dict[str, Any]) -> None:
    """A stored reference the system later acts on is authorized when it is saved. Bucket sync puts a file
    that names no database in the fallback database only when that database is on the registration
    (`defaultBucketId`); otherwise it creates `generated_fallback_database_id(...)` on the registration and
    uses that. So `defaultSyncDatabaseId` is one of three:

    1. a database the caller may read that is on this registration (only on update or revive): the caller
       may create an asset in it, as bucket sync does;
    2. an id that names no database the caller may read (it does not exist, or the caller may not read
       it; both get the same answers): the base name of the database bucket sync creates, so the caller
       needs the right to create any database (`_may_create_databases`); refused as a missing database;
       the name bucket sync builds from it must be a database id, so it is at most
       FALLBACK_NEW_DATABASE_BASE_MAX characters (a fixed answer that does not depend on whether it exists);
    3. a database the caller may read that is on another bucket: refused with the rule and the name of the
       database bucket sync would create instead.

    A reserved folder name is refused on a `{databaseId}/{assetId}` layout in cases 1 and 2."""
    database = database_table.get_item(Key={"databaseId": database_id}).get("Item")
    # Decided before existence is revealed: a missing id stands in for the object.
    readable = enforcer.enforce(database_authorization_object(database, database_id), "GET") and bool(database)
    if readable:
        if str(database.get("defaultBucketId") or "") != primary_bucket_id(registration):
            generated = generated_fallback_database_id(database_id, str(registration.get("bucketName") or ""),
                                                       location_prefix(registration.get("baseAssetsPrefix")))
            raise BucketRefusal(MSG_FALLBACK_OTHER_BUCKET.format(generated=generated))
        asset = {"object__type": "asset", "databaseId": database_id, "assetName": "", "tags": []}
        if not enforcer.enforce(asset, "PUT"):
            raise BucketRefusal(MSG_DATABASE)
    elif len(database_id) > FALLBACK_NEW_DATABASE_BASE_MAX:
        raise BucketRefusal(MSG_FALLBACK_NEW_NAME_TOO_LONG)
    elif not _may_create_databases(enforcer):
        raise BucketRefusal(MSG_DATABASE)
    if database_id_reserved_on(registration, database_id):
        raise BucketRefusal(RESERVED_DATABASE_ID_MESSAGE)


def _validation_answer(row: Dict[str, Any]) -> Optional[BucketValidationModel]:
    validation = row.get("validation")
    if not isinstance(validation, dict) or not validation.get("runId"):
        return None
    return BucketValidationModel(
        runId=str(validation.get("runId")),
        state=str(validation.get("state") or ""),
        startedAt=validation.get("startedAt"),
        finishedAt=validation.get("finishedAt"),
        current=validation.get("settingsHash") == validation_settings_hash(row),
        checks=[check for check in (validation.get("checks") or []) if isinstance(check, dict)],
    )


def _detail(row: Dict[str, Any], enforcer: CasbinEnforcer, claims_and_roles: Dict[str, Any],
            probe_endpoint: str) -> BucketDetailModel:
    """A registration answer: the listing fields, the latest validation and the caller's allowed actions
    on it (these routes exist only with run-time registration on). The allowed actions are advisory
    decisions the caller did not attempt, so their refusals are written as one probe-marked summary record
    of `probe_endpoint`, not as ordinary denials; the route's own decisions stay ordinary."""
    advisory = advisory_permission_batch(claims_and_roles, enforcer, probe_endpoint)
    try:
        permissions = bucket_row_permissions(advisory, row, True)
        # The fallback database id only when the caller may read that database (one more advisory decision).
        fields = bucket_listing_fields(row, database_reader(advisory), DEPLOYMENT_ACCOUNT_ID)
    finally:
        if advisory is not None:
            advisory.flush()
    return BucketDetailModel(**fields, validation=_validation_answer(row), permissions=permissions)


def _validation_running(row: Dict[str, Any]) -> bool:
    """Whether the row's latest requested run is still running: state running and started less than
    VALIDATION_RUN_WINDOW ago (an older one, or one without a readable start, counts as stopped)."""
    validation = row.get("validation")
    if not isinstance(validation, dict) or validation.get("state") != VALIDATION_RUNNING:
        return False
    try:
        started = datetime.fromisoformat(str(validation.get("startedAt")))
    except ValueError:
        return False
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - started < VALIDATION_RUN_WINDOW


def _validation_enables(row: Dict[str, Any]) -> bool:
    """Whether the row's latest validation passed for its current settings within the last 24 hours."""
    validation = row.get("validation")
    if not isinstance(validation, dict) or validation.get("state") != VALIDATION_PASSED:
        return False
    if validation.get("settingsHash") != validation_settings_hash(row):
        return False
    try:
        finished = datetime.fromisoformat(str(validation.get("finishedAt")))
    except ValueError:
        return False
    if finished.tzinfo is None:
        finished = finished.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - finished <= VALIDATION_VALID_FOR


def _runtime_condition(row: Dict[str, Any]):
    """The condition a write to a run-time row carries: still run-time, in the state it was read in."""
    condition = (Attr(REGISTRATION_SOURCE_FIELD).eq(SOURCE_RUNTIME)
                 & Attr(REGISTRATION_RETIRED_FIELD).not_exists())
    status = row.get(REGISTRATION_STATUS_FIELD)
    if status is None:
        return condition & Attr(REGISTRATION_STATUS_FIELD).not_exists()
    return condition & Attr(REGISTRATION_STATUS_FIELD).eq(status)


def _member_condition(member: Dict[str, Any]) -> Tuple[str, Dict[str, str], Dict[str, Any]]:
    """`_runtime_condition` as the expression text, names and values a TransactWriteItems entry carries
    (placeholders of their own, so they never collide with the entry's update placeholders)."""
    names = {"#cSource": REGISTRATION_SOURCE_FIELD, "#cRetired": REGISTRATION_RETIRED_FIELD,
             "#cStatus": REGISTRATION_STATUS_FIELD}
    values: Dict[str, Any] = {":cRuntime": SOURCE_RUNTIME}
    expression = "#cSource = :cRuntime AND attribute_not_exists(#cRetired)"
    status = member.get(REGISTRATION_STATUS_FIELD)
    if status is None:
        expression += " AND attribute_not_exists(#cStatus)"
    else:
        expression += " AND #cStatus = :cStatus"
        values[":cStatus"] = status
    return expression, names, values


def _location_group(row: Dict[str, Any], enforcer: CasbinEnforcer, action: str) -> List[Dict[str, Any]]:
    """The rows a `{bucketId}` route changes: every row of the named row's location (a revived static
    location keeps its #1899 duplicate rows), the named row as the route read it first. Whichever id
    names the location, the route acts on all of it, so its rows never drift into different states.

    409 when the rows are not in one state (something changed them while the request ran) or are more
    than one transaction writes; 403 when the caller may not read or act on every row."""
    group = [row] + [member for member in _group_of(row) if member.get("bucketId") != row.get("bucketId")]
    if len(group) > TRANSACT_MAX_ROWS:
        raise BucketRefusal(MSG_TOO_MANY_ROWS, status_code=409)
    label = _state_label(row)
    for member in group[1:]:
        if _state_label(member) != label:
            raise BucketRefusal(MSG_CHANGED, status_code=409)
        if not _readable(enforcer, member) or not enforcer.enforce(bucket_authorization_object(member), action):
            raise BucketRefusal("Not Authorized", status_code=403)
    return group


def _transact(items: List[Dict[str, Any]]) -> None:
    """One TransactWriteItems call; a cancelled one (a row changed since it was read) answers 409."""
    try:
        buckets_table.meta.client.transact_write_items(TransactItems=items)
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") in ("TransactionCanceledException",
                                                           "ConditionalCheckFailedException"):
            raise BucketRefusal(MSG_CHANGED, status_code=409)
        raise


def _member_key(member: Dict[str, Any]) -> Dict[str, Any]:
    return {"bucketId": member["bucketId"], SORT_KEY: member[SORT_KEY]}


def _read_row(row: Dict[str, Any]) -> Dict[str, Any]:
    """The row as stored now (a strongly consistent read), or the given row when it is gone."""
    return buckets_table.get_item(Key=_member_key(row), ConsistentRead=True).get("Item") or row


def _parse_body(event: Dict[str, Any]) -> Dict[str, Any]:
    body = event.get('body')
    if not body:
        raise BucketRefusal("Request body is required")
    if isinstance(body, str):
        try:
            body = json.loads(body)
        except json.JSONDecodeError:
            raise BucketRefusal("Invalid JSON in request body")
    if not isinstance(body, dict):
        raise BucketRefusal("Request body cannot be parsed")
    return body


def _registration_for_route(event: Dict[str, Any], enforcer: CasbinEnforcer, action: str) -> Dict[str, Any]:
    """The run-time registration a `{bucketId}` route acts on, authorized for `action`.

    404 for an id that does not exist and for one the caller may not read; 403 when the caller may read
    it but not act on it; 400 for a row of the deployment configuration."""
    bucket_id = str((event.get('pathParameters') or {}).get('bucketId') or "")
    if not re.match(BUCKET_ID_PATTERN, bucket_id):
        raise BucketRefusal(MSG_NOT_FOUND, status_code=404)
    rows = _rows_of_id(bucket_id)
    row = rows[0] if rows else None
    if row is None or not _readable(enforcer, row):
        raise BucketRefusal(MSG_NOT_FOUND, status_code=404)
    if action != "GET" and not enforcer.enforce(bucket_authorization_object(row), action):
        raise BucketRefusal("Not Authorized", status_code=403)
    if action != "GET" and registration_source(row) != SOURCE_RUNTIME:
        raise BucketRefusal(MSG_STATIC)
    return row


#######################
# Routes
#######################

def get_bucket(event, enforcer, claims_and_roles):
    row = _registration_for_route(event, enforcer, "GET")
    log_action(event, "bucketGet", entity_type="bucket", entity_id=row["bucketId"])
    return success(body=_detail(row, enforcer, claims_and_roles, PROBE_ENDPOINT_BUCKET).dict())


def _access_policy(row: Dict[str, Any]) -> BucketAccessPolicyModel:
    """The generated access of a registration. `AccessPolicyError` (a deployment value that cannot go into a
    policy) propagates; nothing of the value is logged."""
    deployment = deployment_from_environment(web_origin=_web_origin())
    return BucketAccessPolicyModel(**generate_access_policy(row, deployment))


def get_bucket_access_policy(event, enforcer):
    # A setup artefact for the bucket's administrator: `bucket` PUT on the registration (a role that may only
    # read registrations does not get the policy text); 404 for a missing or unreadable one, 400 for a row of
    # the deployment configuration (its access comes from the deployment).
    row = _registration_for_route(event, enforcer, "PUT")
    try:
        answer = _access_policy(row)
    except AccessPolicyError as error:
        logger.error(f"The access policy of a registration could not be generated: {error}")
        return internal_error(event=event)
    log_action(event, "bucketAccessPolicyGet", entity_type="bucket", entity_id=row["bucketId"])
    return success(body=answer.dict())


def _register_access_policy(row: Dict[str, Any]) -> Optional[BucketAccessPolicyModel]:
    """The register answer's `accessPolicy` (the answer carries the access to set up). The caller holds `bucket` POST on
    this location, so it gets the setup artefact of what it registered without a second check (a PUT check
    would write a denial record for a registrant who was refused nothing). None when it cannot be generated;
    nextSteps names the route."""
    try:
        return _access_policy(row)
    except Exception as error:
        logger.error(f"The access policy of a new registration could not be generated ({type(error).__name__})")
        return None


def register_bucket(event, enforcer, claims_and_roles):
    request = parse(_parse_body(event), model=RegisterBucketRequestModel)
    user_id = _user_id(claims_and_roles)

    if request.bucketRegion not in _allowed_regions():
        raise BucketRefusal(MSG_REGION)
    if is_vams_owned_bucket(request.bucketName, _reserved_bucket_names()):
        raise BucketRefusal(MSG_VAMS_BUCKET)
    if request.bucketKmsKeyArn and not _kms_key_allowed(request.bucketKmsKeyArn, request.bucketRegion):
        raise BucketRefusal(MSG_KMS)

    # Tier 2 on the requested location.
    requested = {"bucketId": "", "bucketName": request.bucketName, "bucketRegion": request.bucketRegion,
                 REGISTRATION_SOURCE_FIELD: SOURCE_RUNTIME}
    if not enforcer.enforce(bucket_authorization_object(requested), "POST"):
        return authorization_error()

    prefix = location_prefix(request.baseAssetsPrefix)
    stored = _bucket_rows(request.bucketName)
    exact = [row for row in stored if location_prefix(row.get("baseAssetsPrefix")) == prefix]
    overlapping = [row for row in stored if row not in exact
                   and prefixes_overlap(location_prefix(row.get("baseAssetsPrefix")), prefix)]

    for row in overlapping:
        if not _readable(enforcer, row):
            raise BucketRefusal(MSG_CANNOT_REGISTER)
        if registration_source(row) == SOURCE_STATIC and not is_retired(row):
            raise BucketRefusal(MSG_STATIC)
        raise BucketRefusal(MSG_OVERLAP)
    for row in exact:
        # A stored row of the location the caller may not read answers as if the location could not
        # be registered at all, whether it is live or removed.
        if not _readable(enforcer, row):
            raise BucketRefusal(MSG_CANNOT_REGISTER)
        if is_retired(row):
            continue
        if registration_source(row) == SOURCE_STATIC:
            raise BucketRefusal(MSG_STATIC)
        raise BucketRefusal(MSG_ALREADY_REGISTERED, status_code=409)
    # Run-time registration is same-account only: a run-time row names the deployment account, so a bucket
    # whose stored rows name another owner (a configured cross-account bucket) would be called with the
    # wrong ExpectedBucketOwner and could never pass validation. The answer names no account; a row the
    # caller may not read answers as if the location could not be registered at all.
    for row in stored:
        owner = str(row.get("bucketAccountId") or "").strip()
        if owner and owner != DEPLOYMENT_ACCOUNT_ID:
            if not _readable(enforcer, row):
                raise BucketRefusal(MSG_CANNOT_REGISTER)
            raise BucketRefusal(MSG_OTHER_ACCOUNT)
    # A revive rewrites the stored rows (their source, state and settings) and keeps their ids, databases
    # and assets, so the caller must be allowed to change each row as it is stored, not only to register
    # the requested location.
    for row in exact:
        if not enforcer.enforce(bucket_authorization_object(row), "PUT"):
            return authorization_error()

    if _runtime_location_count(_consistent_rows()) >= RUNTIME_BUCKET_MAX_COUNT:
        raise BucketRefusal(MSG_LIMIT)

    at = transition_time()
    if exact:
        rows = _revive(request, exact, enforcer, user_id, at)
        revived = True
    else:
        rows = [_create(request, prefix, enforcer, user_id, at)]
        revived = False

    primary = next((row for row in rows if not row.get("duplicateOfBucketId")), rows[0])
    # A pending registration is listed in the event patterns, so its validation probe's event arrives.
    reconciled = _request_rules_reconcile("register")
    log_action(event, "bucketRegister", entity_type="bucket", entity_id=primary["bucketId"],
               changes={"bucketName": request.bucketName, "baseAssetsPrefix": prefix,
                        "bucketRegion": request.bucketRegion,
                        "defaultSyncDatabaseId": request.defaultSyncDatabaseId,
                        "assetLayout": layout_of(primary), "revived": revived},
               previous={"state": _state_label(exact[0])} if exact else None,
               details={"rulesReconcileRequested": reconciled})
    answer = RegisterBucketResponseModel(
        message="Bucket registration brought back as pending" if revived else "Bucket registered as pending",
        revived=revived, bucket=_detail(primary, enforcer, claims_and_roles, PROBE_ENDPOINT_BUCKET_REGISTER),
        nextSteps=NEXT_STEPS,
        accessPolicy=_register_access_policy(primary))
    return success(status_code=200 if revived else 201, body=answer.dict())


def _create(request: RegisterBucketRequestModel, prefix: str, enforcer, user_id: str, at: str) -> Dict[str, Any]:
    layout = request.assetLayout or ASSET_LAYOUT_DATABASE_ASSET_ID
    row = {
        "bucketId": str(uuid.uuid4()),
        SORT_KEY: f"{request.bucketName}:{prefix}",
        "bucketName": request.bucketName,
        "baseAssetsPrefix": prefix,
        REGISTRATION_SOURCE_FIELD: SOURCE_RUNTIME,
        REGISTRATION_STATUS_FIELD: STATE_PENDING,
        "bucketRegion": request.bucketRegion,
        "bucketAccountId": DEPLOYMENT_ACCOUNT_ID,
        "defaultSyncDatabaseId": request.defaultSyncDatabaseId,
        "assetLayout": layout,
        "layoutExplicit": request.assetLayout is not None,
        "autoCreateAssets": request.autoCreateAssets,
        "autoCreateDatabases": request.autoCreateDatabases,
        "tagSyncedObjects": request.tagSyncedObjects,
        "isDefault": False,
        "createdAt": at,
        "createdBy": user_id,
        "registeredAt": at,
        "registeredBy": user_id,
    }
    if request.bucketKmsKeyArn:
        row["bucketKmsKeyArn"] = request.bucketKmsKeyArn
    if request.description:
        row["description"] = request.description
    if request.autoCreateDatabases and layout != ASSET_LAYOUT_DATABASE_ASSET_ID:
        raise BucketRefusal(MSG_AUTO_CREATE_DATABASES)
    if request.autoCreateDatabases:
        _authorize_auto_create_databases(enforcer)
    _authorize_fallback_database(enforcer, request.defaultSyncDatabaseId, row)
    row["transitions"] = _with_transition({}, f"{SOURCE_RUNTIME}:{STATE_PENDING}", user_id, at)

    buckets_table.put_item(Item=row, ConditionExpression=Attr("bucketId").not_exists())

    # Two requests (or a request and a deployment) for one location, or for the last registration the
    # limit allows, at the same time: each reads the table again with a consistent read after its write,
    # so of two concurrent writers at least the later reader sees the other's row and undoes its own
    # (both may, which answers both with a refusal and leaves nothing behind).
    rows = _consistent_rows()
    if _live_overlap(rows, request.bucketName, prefix, {row["bucketId"]}):
        _undo_create(row)
        raise BucketRefusal(MSG_CONCURRENT, status_code=409)
    if _runtime_location_count(rows) > RUNTIME_BUCKET_MAX_COUNT:
        _undo_create(row)
        raise BucketRefusal(MSG_LIMIT)
    return row


def _undo_create(row: Dict[str, Any]) -> None:
    """Delete a row this request created, on the condition that it is still the pending row written."""
    try:
        buckets_table.delete_item(
            Key={"bucketId": row["bucketId"], SORT_KEY: row[SORT_KEY]},
            ConditionExpression=_runtime_condition(row) & Attr("activatedAt").not_exists())
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            raise


def _revive(request: RegisterBucketRequestModel, group: List[Dict[str, Any]], enforcer, user_id: str,
            at: str) -> List[Dict[str, Any]]:
    """Bring back a removed static registration or a deleted run-time one of the exact location: every
    row of the location keeps its bucketId, layout and duplicate link, and becomes a pending run-time
    registration. Every row is written in one transaction, each on the condition that it is still in the
    state it was read in, so a revive changes all the rows of the location or none. Then the location is
    read again: when another live registration of an overlapping prefix exists (one a deployment or
    another request wrote meanwhile), the revive is undone and answered 409."""
    stored_layout = layout_of(group[0])
    if request.assetLayout is not None and request.assetLayout != stored_layout:
        raise BucketRefusal(MSG_LAYOUT_STORED.format(layout=stored_layout))
    stored_region = next((row.get("bucketRegion") for row in group if row.get("bucketRegion")), None)
    if stored_region and stored_region != request.bucketRegion:
        raise BucketRefusal(MSG_REGION_STORED)
    if request.autoCreateDatabases and stored_layout != ASSET_LAYOUT_DATABASE_ASSET_ID:
        raise BucketRefusal(MSG_AUTO_CREATE_DATABASES)
    if request.autoCreateDatabases:
        _authorize_auto_create_databases(enforcer)
    _authorize_fallback_database(enforcer, request.defaultSyncDatabaseId, group[0])
    if len(group) > TRANSACT_MAX_ROWS:
        raise BucketRefusal(MSG_TOO_MANY_ROWS, status_code=409)

    updates = [_revive_update(request, row, user_id, at) for row in group]
    try:
        buckets_table.meta.client.transact_write_items(TransactItems=[{"Update": update} for update in updates])
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") in ("TransactionCanceledException",
                                                           "ConditionalCheckFailedException"):
            raise BucketRefusal(MSG_CONCURRENT, status_code=409)
        raise

    # A deployment or another request may have written a live row of this location (or of a prefix that
    # overlaps it), or the last registration the limit allows, after the rows were read: the table is
    # read again with a consistent read (as in `_create`), and the revive then puts every row back as it
    # was read.
    prefix = location_prefix(request.baseAssetsPrefix)
    ids = {row["bucketId"] for row in group}
    rows = _consistent_rows()
    if _live_overlap(rows, request.bucketName, prefix, ids):
        _undo_revive(group, at, user_id)
        raise BucketRefusal(MSG_CONCURRENT, status_code=409)
    if _runtime_location_count(rows) > RUNTIME_BUCKET_MAX_COUNT:
        _undo_revive(group, at, user_id)
        raise BucketRefusal(MSG_LIMIT)
    return [row for row in rows if row.get("bucketId") in ids] or group


def _revive_update(request: RegisterBucketRequestModel, row: Dict[str, Any], user_id: str,
                   at: str) -> Dict[str, Any]:
    """The TransactWriteItems `Update` that revives one row of the location, conditional on its read state
    (`retired` true and the source it was read with)."""
    was_source = registration_source(row)
    values = {
        ":runtime": SOURCE_RUNTIME,
        ":pending": STATE_PENDING,
        ":region": request.bucketRegion,
        ":account": DEPLOYMENT_ACCOUNT_ID,
        ":database": request.defaultSyncDatabaseId,
        ":autoAssets": request.autoCreateAssets,
        ":autoDatabases": request.autoCreateDatabases,
        ":tag": request.tagSyncedObjects,
        ":false": False,
        ":true": True,
        ":at": at,
        ":by": user_id,
        ":from": was_source,
        # The history keeps when the row left: `retiredAt` is removed below.
        ":transitions": _with_transition(_with_recorded_removal(row), f"{SOURCE_RUNTIME}:{STATE_PENDING}",
                                         user_id, at),
    }
    sets = ["#source = :runtime", "#status = :pending", "bucketRegion = :region",
            "bucketAccountId = :account", "defaultSyncDatabaseId = :database",
            "autoCreateAssets = :autoAssets", "autoCreateDatabases = :autoDatabases",
            "tagSyncedObjects = :tag", "isDefault = :false", "registeredAt = :at", "registeredBy = :by",
            "revivedFrom = :from", "transitions = :transitions"]
    # The adoption attributes describe a deployment that took the location into its configuration; the
    # revived row is a run-time registration again, so a later adoption's rollback snapshot must not carry
    # them back.
    removes = ["#retired", "retiredAt", "retiredBy", "validation", "isAccelerated",
               *REGISTRATION_ADOPTION_FIELDS]
    if was_source == SOURCE_STATIC:
        # The static queue belongs to the configuration's bucket sync, which left with the pair.
        removes.append("syncCreatedQueueUrl")
    if request.bucketKmsKeyArn:
        sets.append("bucketKmsKeyArn = :kms")
        values[":kms"] = request.bucketKmsKeyArn
    else:
        removes.append("bucketKmsKeyArn")
    if request.description:
        sets.append("description = :description")
        values[":description"] = request.description
    else:
        removes.append("description")
    if was_source == SOURCE_RUNTIME:
        condition = "#retired = :true AND #source = :runtime"
    else:
        values[":static"] = SOURCE_STATIC
        condition = "#retired = :true AND (attribute_not_exists(#source) OR #source = :static)"
    return {
        "TableName": buckets_table.name,
        "Key": {"bucketId": row["bucketId"], SORT_KEY: row[SORT_KEY]},
        "UpdateExpression": "SET " + ", ".join(sets) + " REMOVE " + ", ".join(removes),
        "ConditionExpression": condition,
        "ExpressionAttributeNames": {"#source": REGISTRATION_SOURCE_FIELD, "#status": REGISTRATION_STATUS_FIELD,
                                     "#retired": REGISTRATION_RETIRED_FIELD},
        "ExpressionAttributeValues": values,
    }


def _undo_revive(group: List[Dict[str, Any]], at: str, user_id: str) -> None:
    """Put every row of a revived location back as it was read, in one transaction, each on the condition
    that it is still this request's revive (pending, registered at `at` by `user_id`). A row something
    else changed since is left as it is."""
    puts = [{"Put": {
        "TableName": buckets_table.name,
        "Item": row,
        "ConditionExpression": "#source = :runtime AND #status = :pending AND registeredAt = :at "
                               "AND registeredBy = :by",
        "ExpressionAttributeNames": {"#source": REGISTRATION_SOURCE_FIELD, "#status": REGISTRATION_STATUS_FIELD},
        "ExpressionAttributeValues": {":runtime": SOURCE_RUNTIME, ":pending": STATE_PENDING, ":at": at,
                                      ":by": user_id},
    }} for row in group]
    try:
        buckets_table.meta.client.transact_write_items(TransactItems=puts)
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") not in ("TransactionCanceledException",
                                                               "ConditionalCheckFailedException"):
            raise
        logger.warning("A revived registration changed before its revive could be undone; left as it is")


def update_bucket(event, enforcer, claims_and_roles):
    request = parse(_parse_body(event), model=UpdateBucketRequestModel)
    row = _registration_for_route(event, enforcer, "PUT")
    if is_retired(row):
        raise BucketRefusal(MSG_DISCONNECTED, status_code=409)
    group = _location_group(row, enforcer, "PUT")
    user_id = _user_id(claims_and_roles)

    immutable = {
        "bucketName": (request.bucketName, row.get("bucketName")),
        "baseAssetsPrefix": (None if request.baseAssetsPrefix is None else location_prefix(request.baseAssetsPrefix),
                             location_prefix(row.get("baseAssetsPrefix"))),
        "bucketRegion": (request.bucketRegion, row.get("bucketRegion")),
        "assetLayout": (request.assetLayout, layout_of(row)),
    }
    if any(sent is not None and sent != stored for sent, stored in immutable.values()):
        raise BucketRefusal(MSG_IMMUTABLE)

    current = registration_state(row)
    changes: Dict[str, Any] = {}
    previous: Dict[str, Any] = {}
    removes: List[str] = []

    for field in ("autoCreateAssets", "tagSyncedObjects", "description"):
        value = getattr(request, field)
        if value is not None and value != row.get(field):
            changes[field] = value
            previous[field] = row.get(field)
    if request.autoCreateDatabases is not None and request.autoCreateDatabases != row.get("autoCreateDatabases"):
        if request.autoCreateDatabases and layout_of(row) != ASSET_LAYOUT_DATABASE_ASSET_ID:
            raise BucketRefusal(MSG_AUTO_CREATE_DATABASES)
        if request.autoCreateDatabases:
            _authorize_auto_create_databases(enforcer)
        changes["autoCreateDatabases"] = request.autoCreateDatabases
        previous["autoCreateDatabases"] = row.get("autoCreateDatabases")
    if request.defaultSyncDatabaseId is not None and request.defaultSyncDatabaseId != row.get("defaultSyncDatabaseId"):
        _authorize_fallback_database(enforcer, request.defaultSyncDatabaseId, row)
        changes["defaultSyncDatabaseId"] = request.defaultSyncDatabaseId
        previous["defaultSyncDatabaseId"] = row.get("defaultSyncDatabaseId")

    target = current
    if request.bucketKmsKeyArn is not None and request.bucketKmsKeyArn != (row.get("bucketKmsKeyArn") or ""):
        if request.bucketKmsKeyArn and not _kms_key_allowed(request.bucketKmsKeyArn, str(row.get("bucketRegion"))):
            raise BucketRefusal(MSG_KMS)
        previous["bucketKmsKeyArn"] = row.get("bucketKmsKeyArn")
        if request.bucketKmsKeyArn:
            changes["bucketKmsKeyArn"] = request.bucketKmsKeyArn
        else:
            removes.append("bucketKmsKeyArn")
            changes["bucketKmsKeyArn"] = None
        # The checks ran against the old key, so the registration waits for a new validation.
        target = STATE_PENDING
        if request.status == STATE_ACTIVE:
            raise BucketRefusal(MSG_NOT_VALIDATED, status_code=409)

    if request.status is not None and request.status != current and target == current:
        allowed = {(STATE_PENDING, STATE_ACTIVE), (STATE_DISABLED, STATE_ACTIVE), (STATE_ACTIVE, STATE_DISABLED)}
        if (current, request.status) not in allowed:
            raise BucketRefusal(MSG_TRANSITION.format(current=current, target=request.status), status_code=409)
        # Every row of the location must have passed: an asset may name any of them. A run that has not
        # finished yet answers its own refusal, so the caller waits instead of starting another run.
        if request.status == STATE_ACTIVE and any(_validation_running(member) for member in group):
            raise BucketRefusal(MSG_ENABLE_VALIDATION_RUNNING, status_code=409)
        if request.status == STATE_ACTIVE and not all(_validation_enables(member) for member in group):
            raise BucketRefusal(MSG_NOT_VALIDATED, status_code=409)
        target = request.status

    at = transition_time()
    sets = {field: value for field, value in changes.items() if value is not None}
    if target != current:
        sets[REGISTRATION_STATUS_FIELD] = target
        previous[REGISTRATION_STATUS_FIELD] = current
        changes[REGISTRATION_STATUS_FIELD] = target
    if not sets and not removes:
        return success(body=UpdateBucketResponseModel(
            message="No change", bucket=_detail(row, enforcer, claims_and_roles, PROBE_ENDPOINT_BUCKET_UPDATE)).dict())
    sets["modifiedAt"] = at
    sets["modifiedBy"] = user_id

    # The same change on every row of the location, in one transaction, each row on the condition that
    # it is still in the state it was read in.
    _transact([{"Update": _update_entry(member, sets, removes, target != current, target, user_id, at)}
               for member in group])
    updated = _read_row(row)
    details = {"bucketIds": sorted(member["bucketId"] for member in group)} if len(group) > 1 else {}
    if target != current:
        details["rulesReconcileRequested"] = _request_rules_reconcile("update")
    log_action(event, "bucketUpdate", entity_type="bucket", entity_id=row["bucketId"],
               changes=changes, previous=previous, details=details or None)
    return success(body=UpdateBucketResponseModel(message="Bucket registration updated",
                                                  bucket=_detail(updated, enforcer, claims_and_roles,
                                                                 PROBE_ENDPOINT_BUCKET_UPDATE)).dict())


def _update_entry(member: Dict[str, Any], sets: Dict[str, Any], removes: List[str], transition: bool,
                  target: str, user_id: str, at: str) -> Dict[str, Any]:
    """The TransactWriteItems `Update` of one row of the location: `sets` and `removes`, the row's own
    history entry and first activation time when the status changes."""
    member_sets = dict(sets)
    if transition:
        member_sets["transitions"] = _with_transition(member, f"{SOURCE_RUNTIME}:{target}", user_id, at)
        if target == STATE_ACTIVE and not member.get("activatedAt"):
            member_sets["activatedAt"] = at
    condition, names, values = _member_condition(member)
    if transition and target == STATE_ACTIVE:
        # The passed run the enable relies on must still be the row's latest run: a validation started
        # after the rows were read replaces it (`running`), and the transaction is then cancelled (409).
        condition += " AND #cValidation.#cRunId = :cRunId AND #cValidation.#cRunState = :cPassed"
        names.update({"#cValidation": "validation", "#cRunId": "runId", "#cRunState": "state"})
        values.update({":cRunId": (member.get("validation") or {}).get("runId"), ":cPassed": VALIDATION_PASSED})
    fields = list(member_sets) + removes
    names.update({f"#u{index}": field for index, field in enumerate(fields)})
    expression = "SET " + ", ".join(f"#u{index} = :u{index}" for index in range(len(member_sets)))
    if removes:
        expression += " REMOVE " + ", ".join(f"#u{len(member_sets) + index}" for index in range(len(removes)))
    values.update({f":u{index}": value for index, value in enumerate(member_sets.values())})
    return {"TableName": buckets_table.name, "Key": _member_key(member), "UpdateExpression": expression,
            "ConditionExpression": condition, "ExpressionAttributeNames": names,
            "ExpressionAttributeValues": values}


def delete_bucket(event, enforcer, claims_and_roles):
    row = _registration_for_route(event, enforcer, "DELETE")
    if is_retired(row):
        raise BucketRefusal(MSG_DISCONNECTED, status_code=409)
    # The location's rows are in one state (`_location_group`), so "disable first" holds for all of them.
    group = _location_group(row, enforcer, "DELETE")
    current = registration_state(row)
    if current == STATE_ACTIVE:
        raise BucketRefusal(MSG_DELETE_ACTIVE, status_code=409)
    user_id = _user_id(claims_and_roles)
    at = transition_time()

    entries = []
    if not any(ever_active(member) for member in group):
        # Nothing ever named this registration (a database or asset can only use an active one), so
        # its rows go.
        for member in group:
            condition, names, values = _member_condition(member)
            names["#cActivated"] = "activatedAt"
            entries.append({"Delete": {
                "TableName": buckets_table.name, "Key": _member_key(member),
                "ConditionExpression": condition + " AND attribute_not_exists(#cActivated)",
                "ExpressionAttributeNames": names, "ExpressionAttributeValues": values}})
        action = "removed"
    else:
        # Its databases and assets still name it: keep the rows, disconnected; S3 is not touched.
        for member in group:
            condition, names, values = _member_condition(member)
            values.update({":true": True, ":at": at, ":by": user_id,
                           ":transitions": _with_transition(member, f"{SOURCE_RUNTIME}:{STATE_DISCONNECTED}",
                                                            user_id, at)})
            entries.append({"Update": {
                "TableName": buckets_table.name, "Key": _member_key(member),
                "UpdateExpression": "SET #cRetired = :true, retiredAt = :at, retiredBy = :by, "
                                    "transitions = :transitions",
                "ConditionExpression": condition, "ExpressionAttributeNames": names,
                "ExpressionAttributeValues": values}})
        action = "disconnected"
    _transact(entries)

    reconciled = _request_rules_reconcile("delete")
    details = {"rulesReconcileRequested": reconciled}
    if len(group) > 1:
        details["bucketIds"] = sorted(member["bucketId"] for member in group)
    log_action(event, "bucketDelete", entity_type="bucket", entity_id=row["bucketId"],
               changes={"action": action}, previous={REGISTRATION_STATUS_FIELD: current},
               details=details)
    message = ("Bucket registration removed" if action == "removed"
               else "Bucket registration disconnected; its databases and assets keep it")
    return success(body=DeleteBucketResponseModel(message=message, bucketId=row["bucketId"],
                                                  action=action).dict())


def _validation_function_name() -> str:
    """The validation function's name (common.resourceNames; the BUCKET_VALIDATION_FUNCTION_NAME
    environment variable the deployment sets overrides it), or '' when it cannot be resolved."""
    try:
        return str(get_resource_name(VALIDATION_FUNCTION_RESOURCE_KEY) or "")
    except Exception as error:
        logger.warning(f"The validation function name could not be resolved ({type(error).__name__})")
        return ""


def _runtime_members(row: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [member for member in _group_of(row)
            if registration_source(member) == SOURCE_RUNTIME and not is_retired(member)]


def _mark_run_not_started(members: List[Dict[str, Any]], run_id: str) -> None:
    """A run Lambda did not accept: `failed`, with one fixed reason, on every row whose current run it
    still is (a newer run is left alone)."""
    finished = _now()
    for member in members:
        try:
            buckets_table.update_item(
                Key={"bucketId": member["bucketId"], SORT_KEY: member[SORT_KEY]},
                UpdateExpression="SET #v.#state = :state, #v.#finishedAt = :finished, #v.#checks = :checks",
                ConditionExpression="#v.#runId = :runId",
                ExpressionAttributeNames={"#v": "validation", "#state": "state", "#finishedAt": "finishedAt",
                                          "#checks": "checks", "#runId": "runId"},
                ExpressionAttributeValues={":state": VALIDATION_FAILED, ":finished": finished,
                                           ":checks": [VALIDATION_NOT_STARTED_CHECK], ":runId": run_id},
            )
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                logger.warning(f"A run that did not start could not be marked failed ({type(error).__name__})")


def request_validation_run(row: Dict[str, Any], run_id: str, user_id: str, at: str,
                           members: Optional[List[Dict[str, Any]]] = None) -> bool:
    """Record a requested validation run on every run-time row of the location (`validation.state`
    `running`, the settings it checks) in one transaction, each row on the condition that it is still in
    the state it was read in, then start the validation function for it (an asynchronous invoke).
    `members` are the rows the route read (`_location_group`); without them the location is read here.
    Returns whether the run started; one that did not is marked `failed` with a fixed reason."""
    members = members if members is not None else _runtime_members(row)
    entries = []
    for member in members:
        condition, names, values = _member_condition(member)
        values[":validation"] = {
            "runId": run_id, "state": VALIDATION_RUNNING, "startedAt": at, "requestedBy": user_id,
            "settingsHash": validation_settings_hash(member), "checks": []}
        entries.append({"Update": {
            "TableName": buckets_table.name, "Key": _member_key(member),
            "UpdateExpression": "SET validation = :validation", "ConditionExpression": condition,
            "ExpressionAttributeNames": names, "ExpressionAttributeValues": values}})
    _transact(entries)
    started = request_validation(lambda_client, _validation_function_name(), row["bucketId"], run_id, logger)
    if not started:
        _mark_run_not_started(members, run_id)
    return started


def validate_bucket(event, enforcer, claims_and_roles):
    row = _registration_for_route(event, enforcer, "PUT")
    if is_retired(row):
        raise BucketRefusal(MSG_DISCONNECTED, status_code=409)
    group = _location_group(row, enforcer, "PUT")
    if _validation_running(row):
        raise BucketRefusal(MSG_VALIDATION_RUNNING, status_code=409)
    run_id = str(uuid.uuid4())
    started = request_validation_run(row, run_id, _user_id(claims_and_roles), _now(), members=group)
    log_action(event, "bucketValidate", entity_type="bucket", entity_id=row["bucketId"],
               details={"runId": run_id, "started": started})
    # 202 either way: the run's result (here `failed`, with the reason the run did not start) is read with
    # GET /buckets/{bucketId}.
    return success(status_code=202, body=ValidateBucketResponseModel(
        message="Validation requested" if started else "Validation could not start; try again",
        bucketId=row["bucketId"], runId=run_id).dict())


#######################
# Lambda Handler
#######################

@audited_handler
def lambda_handler(event, context: LambdaContext) -> APIGatewayProxyResponseV2:
    """Lambda handler for the asset bucket registration routes."""
    normalize_event(event)
    logger.info(f"Event: {event_log_summary(event)}")

    try:
        method = event['requestContext']['http']['method']
        path = event['requestContext']['http']['path']

        claims_and_roles = request_to_claims(event)
        bind_request(event, claims_and_roles)

        # Tier 1: the route. Pre-set to deny; an empty token list denies.
        enforcer = None
        if len(claims_and_roles.get("tokens") or []) > 0:
            candidate = CasbinEnforcer(claims_and_roles)
            if candidate.enforceAPI(event):
                enforcer = candidate
        if enforcer is None:
            return authorization_error()

        if API_BUCKETS_REGISTER.matches(path):
            if method == 'POST':
                return register_bucket(event, enforcer, claims_and_roles)
        elif API_BUCKET_VALIDATE.matches(path):
            if method == 'POST':
                return validate_bucket(event, enforcer, claims_and_roles)
        elif API_BUCKET_ACCESS_POLICY.matches(path):
            if method == 'GET':
                return get_bucket_access_policy(event, enforcer)
        elif API_BUCKET_BY_ID.matches(path):
            if method == 'GET':
                return get_bucket(event, enforcer, claims_and_roles)
            if method == 'PUT':
                return update_bucket(event, enforcer, claims_and_roles)
            if method == 'DELETE':
                return delete_bucket(event, enforcer, claims_and_roles)
        else:
            logger.warning(f"Unsupported route: {method}")
            return validation_error(status_code=404, body={'message': 'Route not found'}, event=event)
        return validation_error(status_code=405, body={'message': 'Method not allowed'}, event=event)

    except ValidationError as v:
        logger.exception(f"Validation error: {v}")
        return validation_error(body={'message': validation_error_message(v)}, event=event)
    except BucketRefusal as refusal:
        if refusal.status_code == 403:
            return authorization_error()
        return general_error(status_code=refusal.status_code, body={'message': refusal.user_message}, event=event)
    except VAMSGeneralErrorResponse as v:
        return general_error(status_code=v.status_code, body={'message': v.user_message}, event=event)
    except Exception:
        logger.exception("Internal error in the bucket service")
        return internal_error(event=event)
