#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""CatalogGateTask: the checks every catalog run passes before it does any work.

Pipelines never receive asset record fields, so the gate reads the asset row, the asset's bucket registration and
the ``ASSET`` catalog-state record itself. The checks run in a fixed order; the first one that
fails ends the run with a recorded failure (a ``failed`` outcome the state machine routes to the report step), and
one check ends it without a failure (a bucket registration that is no longer active: the run records a skip and
the reconcile sweep launches the asset again after a reconnect).

Nothing here is written before the checks that precede it pass. The one write ahead of the end is the creation of an
absent ``ASSET`` record as ``enabling`` (a direct execute before the reconciler ran). The last step appends this run
to ``openRuns``; that append fails with ``OpenRunsFull``, which is raised and not recorded.

The reason codes echo no key, no value and no table name: a cause is a fixed sentence. The one exception is the
folder-conflict detail (``failureDetail``), which names at most five paths of the asset's own ``.vams-catalog/`` folder,
cut and stripped of control characters, and is stored beside the reason.
"""

import os
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

import catalogClients
import catalogLayout
import catalogState
import dataCatalogKeys
import dataCatalogPreflight
import executionLogKeys
from catalogConstants import (
    ARCHIVED_DATABASE_SUFFIX, CAUSE_NESTED_IN_CATALOG, ASSET_LOCATION_INDEX, CROSS_REGION_CAUSE,
    ERROR_ASSET_BUCKET_CROSS_REGION, ERROR_ASSET_BUCKET_NOT_VERSIONED,
    ERROR_ASSET_LOCATION_NOT_SUPPORTED, ERROR_ASSET_LOCATION_SHARED, ERROR_ASSET_NOT_SET_FOR_DATA_CATALOG,
    ERROR_BUCKET_KEY_NOT_CONFIGURED, ERROR_CATALOG_FOLDER_CONFLICT, ERROR_TEMPLATE_VALUE_INVALID,
    HIDDEN_ROOT_SEGMENTS_SUPPORTED, LOCATION_BUCKET_ATTRIBUTE, LOCATION_KEY_ATTRIBUTE, NOT_SET_CAUSE,
    SKIP_ALREADY_CATALOGUED, SKIP_BUCKET_NOT_CONNECTED, STATE_DEREGISTERED, STATE_DEREGISTERING,
)
from catalogOutcome import recorded_failure, recorded_skip
from catalogSchema import CatalogSchemaInvalid, parse_catalog_schema
from catalogTemplate import TemplateValueInvalid, read_template_values
from customLogging.logger import safeLogger

logger = safeLogger(service="CatalogGate")

ASSET_TABLE_NAME = os.environ["ASSET_STORAGE_TABLE_NAME"]
BUCKETS_TABLE_NAME = os.environ["S3_ASSET_BUCKETS_STORAGE_TABLE_NAME"]
STATE_TABLE_NAME = os.environ["ASSET_DATA_CATALOG_STATE_STORAGE_TABLE_NAME"]

s3 = catalogClients.client("s3")
asset_table = catalogClients.table(ASSET_TABLE_NAME)
buckets_table = catalogClients.table(BUCKETS_TABLE_NAME)
state_table = catalogClients.table(STATE_TABLE_NAME)

KMS_ALGORITHMS = ("aws:kms", "aws:kms:dsse")
CAPABILITY_ATTRIBUTE = "assetCapabilities"

CAUSE_NOT_VERSIONED = ("This asset's bucket does not have S3 versioning enabled, which Data Catalog requires. "
                     "Contact your administrator.")
CAUSE_TEMPLATE_VALUE = "The Data Catalog system template holds an invalid value. Contact your administrator."
CAUSE_PREFLIGHT = "The asset has a .vams-catalog/ folder without a valid .vams-catalog/schema.json."


def folder_conflict_cause(preflight) -> str:
    """The failure text of a refused ``.vams-catalog/`` folder: it states how many objects block the folder (never their
    names) and says what to do."""
    return dataCatalogPreflight.describe_conflict(preflight) or CAUSE_PREFLIGHT


CAUSE_BUCKET_KEY = "The asset's bucket is not configured for Data Catalog. Contact your administrator."
CAUSE_ID_NOT_SUPPORTED = "This asset's id cannot be used by Data Catalog."
CAUSE_NO_FOLDER_LOCATION = "The asset has no folder location."
CAUSE_ROOT_CHANGED = "The asset's location changed after this run was launched."
CAUSE_SHARED_LOCATION = "Another asset is stored at this asset's location, which Data Catalog does not support."
CAUSE_LOCATION_UNSUPPORTED = "This asset's storage location is not supported by Data Catalog."


class BucketNotResolved(Exception):
    """Neither the registration row nor the asset row names the asset's bucket."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _fail(state: Dict[str, Any], error: str, cause: str) -> Dict[str, Any]:
    logger.info("Catalog gate refused the run", error=error)
    return dict(state, outcome=recorded_failure(error, cause))


def _bucket_record(bucket_id: str) -> Optional[Dict[str, Any]]:
    """The registration row of ``bucket_id`` (the first row of its partition), or None."""
    if not bucket_id:
        return None
    items = buckets_table.query(KeyConditionExpression=Key("bucketId").eq(bucket_id)).get("Items") or []
    return items[0] if items else None


def _error_code(error: ClientError) -> str:
    return error.response.get("Error", {}).get("Code", "")


def _bucket_is_versioned(bucket: str) -> bool:
    return s3.get_bucket_versioning(Bucket=bucket).get("Status") == "Enabled"


def _bucket_algorithm(bucket: str) -> str:
    """The default encryption algorithm of ``bucket``, or ``""`` when it has no default encryption configuration."""
    try:
        response = s3.get_bucket_encryption(Bucket=bucket)
    except ClientError as error:
        if _error_code(error) == "ServerSideEncryptionConfigurationNotFoundError":
            return ""
        raise
    rules = (response.get("ServerSideEncryptionConfiguration") or {}).get("Rules") or []
    default = (rules[0].get("ApplyServerSideEncryptionByDefault") or {}) if rules else {}
    return default.get("SSEAlgorithm", "")


def _key_configured(bucket_row: Optional[Dict[str, Any]]) -> bool:
    """Whether the deployment holds a key for the bucket: its registration row carries ``bucketKmsKeyArn`` (the
    populator writes ``kmsKeyArn || registrationKmsKeyArn`` there). The row is the one the gate already read, so
    no map travels in an environment value or in the state machine definition."""
    return bool((bucket_row or {}).get("bucketKmsKeyArn"))


def _schema_is_valid(raw: bytes) -> bool:
    try:
        parse_catalog_schema(raw)
        return True
    except CatalogSchemaInvalid:
        return False


def _shares_location(asset_row: Dict[str, Any], database_id: str, asset_id: str) -> bool:
    """True when another live asset is stored at this asset's location: a Query of the location index returns a row
    other than this asset outside an archived database. Runs only when the row carries its location attributes."""
    bucket, key = asset_row.get(LOCATION_BUCKET_ATTRIBUTE), asset_row.get(LOCATION_KEY_ATTRIBUTE)
    if not bucket or not key:
        return False
    arguments: Dict[str, Any] = {
        "IndexName": ASSET_LOCATION_INDEX,
        "KeyConditionExpression": Key(LOCATION_BUCKET_ATTRIBUTE).eq(bucket) & Key(LOCATION_KEY_ATTRIBUTE).eq(key),
    }
    while True:
        page = asset_table.query(**arguments)
        for item in page.get("Items") or []:
            same_asset = item.get("databaseId") == database_id and item.get("assetId") == asset_id
            if not same_asset and not str(item.get("databaseId", "")).endswith(ARCHIVED_DATABASE_SUFFIX):
                return True
        if not page.get("LastEvaluatedKey"):
            return False
        arguments["ExclusiveStartKey"] = page["LastEvaluatedKey"]


# The launch reasons whose single-file run only catalogs the named version: a run for a version already catalogued
# has nothing to do (the extra launch a permanent delete of an older version sends).
SKIPPABLE_FILE_REASONS = ("upload", "coalesced")


def _version_already_catalogued(state: Dict[str, Any], reason: str, record: Dict[str, Any]) -> bool:
    """Whether a single-file launch names a version that has a ``current`` ``FILE#`` row written under the schema
    the asset holds now. A reprocess, a catalog edit or a schema change never skips, and neither does a launch
    without a version, a whole-asset launch or a version with no row (a failed or removed one)."""
    key, version = state.get("relativeFileKey") or "/", state.get("inputVersionId") or ""
    schema_hash = record.get("schemaHash")
    if reason not in SKIPPABLE_FILE_REASONS or key == "/" or not version or not schema_hash:
        return False
    try:
        record_key = dataCatalogKeys.file_record_key(key, version)
    except (ValueError, dataCatalogKeys.NonCanonicalKeyError):
        return False
    row = state_table.get_item(
        Key={catalogState.PARTITION_ATTRIBUTE: catalogState.partition_key(state["databaseId"], state["assetId"]),
             catalogState.SORT_ATTRIBUTE: record_key}, ConsistentRead=True).get("Item")
    return bool(row) and row.get("state", "current") == "current" and row.get("schemaHash") == schema_hash


def lambda_handler(state, context=None):
    executionLogKeys.bind_execution_ids(logger, state)
    # Identifiers only: the state carries externalSfnTaskToken, so it is never rendered whole.
    logger.info("Catalog gate", assetId=state.get("assetId", ""), databaseId=state.get("databaseId", ""),
                stateKeys=sorted(state))
    database_id, asset_id = state["databaseId"], state["assetId"]
    # A legacy id may hold "#", which the catalog's keys never carry: refuse before any read or write.
    if "#" in database_id or "#" in asset_id:
        return _fail(state, ERROR_ASSET_NOT_SET_FOR_DATA_CATALOG, CAUSE_ID_NOT_SUPPORTED)

    asset_row = asset_table.get_item(Key={"databaseId": database_id, "assetId": asset_id},
                                     ConsistentRead=True).get("Item")
    bucket_row = _bucket_record(state.get("bucketId", "") or (asset_row or {}).get("bucketId", ""))

    # A registration that is no longer active ends the run before any S3 call, without a failure.
    if not catalogLayout.registration_is_active(bucket_row):
        logger.info("The asset's bucket registration is not active; nothing to do")
        return dict(state, outcome=recorded_skip(SKIP_BUCKET_NOT_CONNECTED))
    bucket = (bucket_row or {}).get("bucketName") or (asset_row or {}).get(LOCATION_BUCKET_ATTRIBUTE)
    if not bucket:
        raise BucketNotResolved("the asset's bucket is not resolved")

    # A registration in another Region than this deployment is refused before any call to the bucket (the launch
    # already refuses it from the run manifest; this keeps a run that reaches the gate any other way, such as a
    # run-time registration, from a failure at its first write). The row's Region is a registration value; an
    # empty one means the deployment Region.
    deployment_region = os.environ.get("AWS_REGION", "")
    bucket_region = str((bucket_row or {}).get("bucketRegion") or "")
    if bucket_region and deployment_region and bucket_region != deployment_region:
        return _fail(state, ERROR_ASSET_BUCKET_CROSS_REGION, CROSS_REGION_CAUSE)

    if not _bucket_is_versioned(bucket):
        return _fail(state, ERROR_ASSET_BUCKET_NOT_VERSIONED, CAUSE_NOT_VERSIONED)

    try:
        values = read_template_values(s3, state.get("inputConfigurationS3Location", ""),
                                      state.get("systemExecutionContext"))
    except TemplateValueInvalid as invalid:
        logger.info("A template value is not valid", detail=invalid.detail)
        return _fail(state, ERROR_TEMPLATE_VALUE_INVALID, CAUSE_TEMPLATE_VALUE)

    capabilities = (asset_row or {}).get(CAPABILITY_ATTRIBUTE) or []
    if asset_row is None or dataCatalogKeys.DATA_CATALOG_INDEXABLE_CAPABILITY_ID not in capabilities:
        return _fail(state, ERROR_ASSET_NOT_SET_FOR_DATA_CATALOG, NOT_SET_CAUSE)

    record = catalogState.get_asset_record(state_table, database_id, asset_id)
    if record is None:
        catalogState.create_enabling_record(state_table, database_id, asset_id, _now_iso())
        record = catalogState.get_asset_record(state_table, database_id, asset_id)
    if record is None or record.get("state") in (STATE_DEREGISTERING, STATE_DEREGISTERED):
        return _fail(state, ERROR_ASSET_NOT_SET_FOR_DATA_CATALOG, NOT_SET_CAUSE)

    try:
        root: Optional[str] = catalogLayout.asset_root(asset_row)
    except ValueError:
        root = None

    # The encryption configuration is read before any object, so a KMS bucket with no key in the map is known first.
    key_unconfigured = _bucket_algorithm(bucket) in KMS_ALGORITHMS and not _key_configured(bucket_row)

    if root is not None:
        if catalogLayout.nested_location_in_catalog_folder(root, state.get("excludeLocations")):
            return _fail(state, ERROR_CATALOG_FOLDER_CONFLICT, CAUSE_NESTED_IN_CATALOG)
        try:
            preflight = dataCatalogPreflight.run_preflight(s3, bucket, root, _schema_is_valid)
        except ClientError as error:
            # On a KMS bucket the deployment holds no key for, the pre-flight's read is denied: that is the refusal
            # the bucket-key row reports, not an error of the run.
            if _error_code(error) == "AccessDenied" and key_unconfigured:
                preflight = None
            else:
                raise
        if preflight is not None and not preflight.ok:
            return _fail(state, ERROR_CATALOG_FOLDER_CONFLICT, folder_conflict_cause(preflight))

    if key_unconfigured:
        return _fail(state, ERROR_BUCKET_KEY_NOT_CONFIGURED, CAUSE_BUCKET_KEY)

    if root is None:
        return _fail(state, ERROR_ASSET_LOCATION_NOT_SUPPORTED, CAUSE_NO_FOLDER_LOCATION)
    if root != state.get("assetRootS3Key"):
        return _fail(state, ERROR_ASSET_LOCATION_NOT_SUPPORTED, CAUSE_ROOT_CHANGED)
    if _shares_location(asset_row, database_id, asset_id):
        return _fail(state, ERROR_ASSET_LOCATION_SHARED, CAUSE_SHARED_LOCATION)
    if ((not HIDDEN_ROOT_SEGMENTS_SUPPORTED and catalogLayout.has_hidden_segment(root))
            or catalogLayout.has_unsupported_location_character(root)):
        return _fail(state, ERROR_ASSET_LOCATION_NOT_SUPPORTED, CAUSE_LOCATION_UNSUPPORTED)

    if _version_already_catalogued(state, values.reason, record):
        logger.info("The launched version is already catalogued; nothing to do")
        return dict(state, outcome=recorded_skip(SKIP_ALREADY_CATALOGUED))

    workflow_execution_id = state.get("workflowExecutionId", "") or ""
    run_key = dataCatalogKeys.run_key(workflow_execution_id)
    started_at = int(time.time())
    entry = {"runId": values.run_id, "runKey": run_key, "executionId": workflow_execution_id,
             "startedAt": started_at}
    generation = catalogState.append_open_run(state_table, database_id, asset_id, entry)
    run = {"runId": values.run_id, "runKey": run_key, "reason": values.reason, "generationAtStart": generation,
           "assetRoot": root, "bucketName": bucket, "startedAt": started_at,
           "executionId": workflow_execution_id}
    return dict(state, run=run)
