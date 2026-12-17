# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Release the files of a Miris upload run, or refuse them.

The Miris upload pipeline's container calls this function (a ``lambdaCrossCall`` from its AWS Batch
job role; there is no API route) with the files it is about to package and send to Miris: the root
USD file and every file of its dependency tree, each at the S3 version the run read. It runs before
the container reads the Miris Integration Key or calls Miris.

The files pass the checks the core download routes apply before they hand out file content:

- the asset is in the live table, is distributable and, while the deployment's quarantine block is
  on, is not quarantined (``require_distributable_asset`` with ``check_quarantine_block``);
- each key resolves inside the asset's own location, is not another nested asset's file, is not a
  folder, exists at the version read, and passes the extension and content-type blocklist
  (``check_file_eligibility`` with ``validateUnallowedFileExtensionAndContentType``).

The run is checked against the workflow execution VAMS recorded when it started
(``workflowExecutionId``): the execution must exist and not have ended, the request's asset must be
one of its inputs, and a user the cross-call names (``userName``, ``onBehalfOf``) must be the
execution's ``triggeredByUserId`` (``SYSTEM_USER`` when it names none); a request with a top-level key
other than ``lambdaCrossCall`` and ``body`` (such as a forwarded request's audit marker,
``vamsAuditInternalCall``, a ``requestContext`` or ``headers``) is refused. The recorded user is written
into the request's own event before its audit context opens, so the audit records name that user and
carry the request's record keys.

One refused file refuses the whole run: the upload is a single package, and a partial one would
stream an incomplete asset. A check that cannot run (a table or S3 read that fails, other than a
missing file or version) raises instead of refusing, so the invocation reports a FunctionError and the
container exits as for any release it cannot read, not as for a refused file. When every file passes, one ``fileDownload`` record per file is written
to the file-download audit log (``log_file_download_bulk``, the core bulk download's record, with
``downloadType`` ``mirisUpload``) before the answer, as the core download records a URL when it is
issued. Nothing is recorded for a refused run.
"""

import json
from concurrent.futures import ThreadPoolExecutor

import boto3
from aws_lambda_powertools.utilities.parser import ValidationError, parse
from boto3.dynamodb.conditions import Key
from botocore.config import Config

from common.compliance.quarantineGuard import check_quarantine_block
from common.constants import SYSTEM_USER_ID
from common.downloadEligibility import (
    MSG_FILE_CHECK_FAILED,
    MSG_KEY_OUTSIDE_ASSET,
    asset_relative_key,
    check_file_eligibility,
    require_distributable_asset,
)
from common.dynamodb import get_asset_record, query_has_match
from common.fileAttribution import nested_locations_of_asset
from common.workflows.executionRecords import TERMINAL_EXECUTION_STATUSES
from common.resourceNames import ResourceKeys, get_table_name
from common.s3 import region_routing_s3_client, validateUnallowedFileExtensionAndContentType
from customLogging.auditLogging import audit_request, log_file_download_bulk
from customLogging.logger import safeLogger
from models.addon.miris import MirisUploadReleaseRequestModel
from models.common import BucketNotConnectedError, VAMSGeneralErrorResponse

from .streamMetadata import asset_bucket_name

retry_config = Config(retries={"max_attempts": 5, "mode": "adaptive"})
dynamodb = boto3.resource("dynamodb", config=retry_config)
s3 = region_routing_s3_client()
logger = safeLogger(service_name="MirisUploadFileRelease")

# The downloadType of the file-download audit records this function writes.
DOWNLOAD_TYPE = "mirisUpload"
# Concurrent HeadObject calls; within the Region-routing client's connection pool.
MAX_PARALLEL_S3_WORKERS = 16
# Refused files named in one answer; the count covers the rest.
MAX_REPORTED_REFUSALS = 10

MSG_CROSS_CALL_ONLY = "This function serves only the Miris upload pipeline."
MSG_BUCKET_MISMATCH = "The files are not in the asset's bucket."
MSG_RUN_NOT_RECORDED = "The run is not a workflow execution in progress."
MSG_ASSET_NOT_RUN_INPUT = "The asset is not an input of the run."
MSG_USER_MISMATCH = "The run's user is not the user its execution records."
# The top-level keys of the request the upload job sends.
RELEASE_REQUEST_KEYS = frozenset({"lambdaCrossCall", "body"})


class ReleaseCheckFailed(Exception):
    """A check of the release could not run, so no answer about the files is given."""

try:
    asset_storage_table_name = get_table_name(ResourceKeys.ASSET_STORAGE_TABLE)
    s3_asset_buckets_table_name = get_table_name(ResourceKeys.S3_ASSET_BUCKETS_STORAGE_TABLE)
    executions_table_name = get_table_name(ResourceKeys.WORKFLOW_EXECUTIONS_STORAGE_TABLE_V2)
    execution_inputs_table_name = get_table_name(ResourceKeys.WORKFLOW_EXECUTION_INPUTS_STORAGE_TABLE)
except Exception as e:
    logger.exception("Failed loading environment variables and resource names")
    raise e

asset_table = dynamodb.Table(asset_storage_table_name)
buckets_table = dynamodb.Table(s3_asset_buckets_table_name)
executions_table = dynamodb.Table(executions_table_name)
execution_inputs_table = dynamodb.Table(execution_inputs_table_name)


def refused(message, files=(), count=None):
    """The answer for a refused run. `files` are (key, reason) pairs, the first MAX_REPORTED_REFUSALS kept."""
    files = list(files)
    return {
        "released": False,
        "message": message,
        "refusedCount": len(files) if count is None else count,
        "refused": [{"key": key, "reason": reason} for key, reason in files[:MAX_REPORTED_REFUSALS]],
    }


def _message(error):
    """A refusal's message as raised, without the prefix str() of a VAMSGeneralErrorResponse carries."""
    return getattr(error, "user_message", None) or str(error)


def _parse_body(event):
    body = event.get("body")
    if isinstance(body, str):
        body = json.loads(body)
    if not isinstance(body, dict):
        raise ValueError("body is not an object")
    return body


def recorded_run_user(request, cross_call):
    """The user the run's workflow execution records, which the audit records name.

    Raises VAMSGeneralErrorResponse when the execution is not recorded or has ended, the request's
    asset is not one of its inputs, or the cross-call names another user than it records, as its
    `userName` or as its `onBehalfOf` (which the audit record's actor names when present). A
    cross-call that names no `userName` is the recorded user's. A failed table read raises as it
    is, so the run fails as a release that cannot be checked."""
    rows = executions_table.query(
        KeyConditionExpression=Key("workflowExecutionId").eq(request.workflowExecutionId),
        Limit=1,
    ).get("Items") or []
    execution = rows[0] if rows else None
    if not execution or (execution.get("executionStatus") or "") in TERMINAL_EXECUTION_STATUSES:
        raise VAMSGeneralErrorResponse(MSG_RUN_NOT_RECORDED)
    if not query_has_match(
            execution_inputs_table,
            KeyConditionExpression=(
                Key("workflowExecutionId").eq(request.workflowExecutionId)
                & Key("databaseId:assetId:inputAssetFileKey").begins_with(
                    f"{request.databaseId}:{request.assetId}:")),
    ):
        raise VAMSGeneralErrorResponse(MSG_ASSET_NOT_RUN_INPUT)
    recorded = execution.get("triggeredByUserId") or SYSTEM_USER_ID
    claimed_user = cross_call.get("userName")
    if claimed_user and claimed_user != recorded:
        raise VAMSGeneralErrorResponse(MSG_USER_MISMATCH)
    if "onBehalfOf" in cross_call and cross_call["onBehalfOf"] != recorded:
        raise VAMSGeneralErrorResponse(MSG_USER_MISMATCH)
    return recorded


def check_files(request, asset):
    """([(key, version id) released], [(key, refusal reason)]) for the request's files.

    Raises VAMSGeneralErrorResponse when the asset, its location or its bucket refuses the whole run.
    """
    location = require_distributable_asset(
        asset, check_quarantine_block, request.databaseId, request.assetId)
    base_key = location.get("Key") or ""
    bucket = asset_bucket_name(buckets_table, asset)
    if not bucket or bucket != request.bucket:
        raise VAMSGeneralErrorResponse(MSG_BUCKET_MISMATCH)
    nested = nested_locations_of_asset(asset_table, buckets_table, asset, bucket, base_key,
                                       asset_table_name=asset_storage_table_name)

    def check_one(file):
        try:
            final_key, version_id = check_file_eligibility(
                request.databaseId, request.assetId, s3, bucket, base_key, file.key,
                version_id=file.versionId or None,
                is_allowed=validateUnallowedFileExtensionAndContentType,
                nested=nested,
            )
        except VAMSGeneralErrorResponse as e:
            return file.key, None, _message(e)
        # The run names full keys; a key the location does not hold resolves to another key.
        if final_key != file.key:
            return file.key, None, MSG_KEY_OUTSIDE_ASSET
        return file.key, (asset_relative_key(final_key, base_key), version_id), None

    with ThreadPoolExecutor(max_workers=MAX_PARALLEL_S3_WORKERS) as pool:
        results = list(pool.map(check_one, request.files))
    # The core check answers this for an S3 error other than a missing file or version.
    unchecked = sum(1 for _, _, reason in results if reason == MSG_FILE_CHECK_FAILED)
    if unchecked:
        raise ReleaseCheckFailed(f"{unchecked} of {len(results)} files could not be checked")
    released = [entry for _, entry, reason in results if reason is None]
    refusals = [(key, reason) for key, _, reason in results if reason is not None]
    return released, refusals


def lambda_handler(event, context):
    """Release the run's files when every one passes; the answer is ``{"released": true, ...}``."""
    if not isinstance(event, dict) or "lambdaCrossCall" not in event:
        return refused(MSG_CROSS_CALL_ONLY)
    try:
        request = parse(_parse_body(event), model=MirisUploadReleaseRequestModel)
    except (ValidationError, ValueError) as e:
        logger.warning(f"The release request does not parse: {type(e).__name__}")
        # Raised, not refused: a request the pipeline cannot form (such as a tree over the file limit)
        # fails the run as a release that cannot be checked, never as a refused file.
        raise

    # The upload job sends only `lambdaCrossCall` and `body`. Any other top-level key (a forwarded
    # request's marker, a request context, headers, a method or path) sets the user, request or source
    # the audit records name, which this function takes from the execution and the invocation alone.
    if set(event) - RELEASE_REQUEST_KEYS:
        logger.info(f"Refused the upload of asset {request.assetId}: the request carries keys other "
                    f"than the release request's")
        return refused(MSG_USER_MISMATCH, count=len(request.files))

    if not isinstance(event["lambdaCrossCall"], dict):
        event["lambdaCrossCall"] = {}
    cross_call = event["lambdaCrossCall"]
    try:
        run_user = recorded_run_user(request, cross_call)
    except VAMSGeneralErrorResponse as e:
        logger.info(f"Refused the upload of asset {request.assetId}: {e}")
        return refused(_message(e), count=len(request.files))
    except Exception as e:
        # Raised, not refused: the run fails as a release that cannot be read, never as a blocked file.
        logger.exception(f"Error reading the workflow execution of the upload of asset {request.assetId}: {e}")
        raise

    # The request's audit context resolves the records' user and actor once, when it opens, from
    # this event: the user the execution records is written into it first, so the records name it.
    cross_call["userName"] = run_user
    with audit_request(event, context):
        return release_files(event, request)


def release_files(event, request):
    """Check the request's files and record their release; the run's user is already checked."""
    try:
        asset = get_asset_record(asset_table, request.databaseId, request.assetId)
        released, refusals = check_files(request, asset)
    except (VAMSGeneralErrorResponse, BucketNotConnectedError) as e:
        logger.info(f"Refused the upload of asset {request.assetId}: {e}")
        return refused(_message(e), count=len(request.files))
    except Exception as e:
        # Raised, not refused: the run fails as a release that cannot be read, never as a blocked file.
        logger.exception(f"Error checking the upload files of asset {request.assetId}: {e}")
        raise

    if refusals:
        logger.info(f"Refused the upload of asset {request.assetId}: {len(refusals)} of "
                    f"{len(request.files)} files did not pass the download checks")
        return refused("A file the upload holds did not pass the download checks.", refusals)

    # The request's own event: the audit context was opened for it, so the records carry its keys.
    log_file_download_bulk(
        event,
        request.databaseId,
        request.assetId,
        [{"filePath": path, "versionId": version_id} for path, version_id in released],
        {"downloadType": DOWNLOAD_TYPE},
    )
    logger.info(f"Released {len(released)} files of asset {request.assetId} for the Miris upload")
    return {"released": True, "fileCount": len(released)}
