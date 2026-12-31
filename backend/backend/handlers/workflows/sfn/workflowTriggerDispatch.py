# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""File-upload workflow trigger dispatcher.

Delivery path: an asset file upload publishes an `asset.file.uploaded` event to the VAMS
orchestration EventBridge bus; a standing rule (deployment event-source prefix + that detail-type)
targets this dispatcher's own durable SQS buffer (the WorkflowTriggerDispatchQueue created + consumed
by buildWorkflowTriggerDispatchFunction); this lambda consumes that buffer. SQS fronts the lambda so a
single upload action fanning out to many files gets batching / retry / throttled concurrency.

For each uploaded file the dispatcher resolves its asset (databaseId/assetId + asset-relative key),
enumerates the fileUpload trigger rows (WorkflowTriggersTable TriggersByBaseTypeGSI), matches each row's
inputFileFilters + database scope (common.workflows.triggerMatching), skips a trigger whose workflow row
is archived, disabled, or absent, and invokes the asset-less executeWorkflowV2 handler once per remaining
trigger as SYSTEM_USER with triggerType=fileUpload. Each launch is best-effort + isolated: one failing
workflow does not stop the others or fail the batch. A launch whose connection failed before the call was
delivered (a pooled connection the network closed while the dispatcher was idle) is sent again at once,
at most twice (`common/workflows/executeWorkflowInvoke.py`), so the upload's workflow is not dropped.
"""

import json
import os
import random
import re
from datetime import datetime, timezone

import boto3
from boto3.dynamodb.conditions import Key
from botocore.config import Config
from botocore.exceptions import ClientError, ConnectionError as BotocoreConnectionError, HTTPClientError
from aws_lambda_powertools.utilities.typing import LambdaContext

from common.resourceNames import get_table_name, ResourceKeys
from common.s3MetadataKeys import (
    VAMS_CHANGE_SOURCE_METADATA_KEY,
    VAMS_CHANGE_WORKFLOW_ID_METADATA_KEY,
)
from common.batchItemFailures import batch_item_identifier, with_batch_item_failures
from common.fileAttribution import RegistrationUnavailableError, attribute_object, binding_of, read_asset_row
from common.indexerEvents import UnreadableMessages, stamped_bucket_id
from common.s3PathPatterns import RESERVED_S3_PREFIX_FOLDERS, EXCLUDED_FILE_PATH_PATTERNS
from common.workflows import triggerMatching as tm
from common.workflows import executionLocks as el
from common.workflows import executeWorkflowInvoke as ewi
from common.workflows import dispatchMetrics as dm
from common.workflows import launchThrottle as lt
from common.workflows import uploadSessionTrigger as ust
from common import uploadSessions as us
from common import uploadSessionEvents as use
from common.s3 import region_routing_s3_client
from customLogging.logger import safeLogger
from customLogging.auditLogging import audited_handler
from models.common import APIGatewayProxyResponseV2, success
from common.constants import SYSTEM_USER_ID

retry_config = Config(retries={"max_attempts": 5, "mode": "adaptive"})

# The executeWorkflowV2 Invoke is synchronous and NOT idempotent: each delivered request launches an
# execution. A botocore retry would also repeat a read timeout, which follows a delivered call, and launch
# a duplicate run, so this client delivers one Invoke per attempt and waits out the callee's full
# 15-minute runtime; `executeWorkflowInvoke.invoke_execute_workflow` repeats only a connection that failed
# before delivery. The retrying config stays on the read-only clients.
invoke_config = Config(retries={"total_max_attempts": 1}, read_timeout=900, connect_timeout=60)

dynamodb = boto3.resource("dynamodb", config=retry_config)
s3_client = region_routing_s3_client()
lambda_client = boto3.client("lambda", config=invoke_config)
logger = safeLogger(service_name="WorkflowTriggerDispatch")
# The Consumer dimension of the count of the bodies this function cannot read.
UNREADABLE_CONSUMER = "workflowTriggerDispatch"
sqs_client = boto3.client("sqs", config=retry_config)

TRIGGER_TYPE_FILE_UPLOAD = "fileUpload"

try:
    workflow_triggers_table_name = get_table_name(ResourceKeys.WORKFLOW_TRIGGERS_STORAGE_TABLE)
    asset_storage_table_name = get_table_name(ResourceKeys.ASSET_STORAGE_TABLE)
    s3_asset_buckets_table_name = get_table_name(ResourceKeys.S3_ASSET_BUCKETS_STORAGE_TABLE)
    workflow_storage_table_v2_name = get_table_name(ResourceKeys.WORKFLOW_STORAGE_TABLE_V2)
    # Pipeline handlers are excluded from SSM resolution; this dispatcher is a non-pipeline handler,
    # so the executeWorkflowV2 target function name is a direct env var set by the CDK builder.
    execute_workflow_v2_function = os.environ["EXECUTE_WORKFLOW_V2_LAMBDA_FUNCTION_NAME"]
except Exception as e:
    logger.exception("Failed loading environment variables or resolving resource names")
    raise e

workflow_triggers_table = dynamodb.Table(workflow_triggers_table_name)
asset_storage_table = dynamodb.Table(asset_storage_table_name)
s3_asset_buckets_table = dynamodb.Table(s3_asset_buckets_table_name)
workflow_storage_table_v2 = dynamodb.Table(workflow_storage_table_v2_name)

# Per-invocation memo of each workflow's stored row. One SQS batch can carry many objects destined for
# the same workflow, so the record is read once per workflow rather than per object. Holds {} for a
# workflow with no row and None for a row that could not be read.
_workflow_row_cache = {}

# Per-invocation counts of the dispatcher's decisions, published as one embedded-metric line at the end of
# each invocation (common/workflows/dispatchMetrics.py). Cleared with the row memo.
_counters = dm.DispatchCounters()

# A deferred launch is re-sent to this queue (and, past its last defer, to the dead-letter queue). Both URLs
# are set by the CDK builder; without them a launch over a rate limit cannot wait, and is launched.
_dispatch_queue_url = os.environ.get("WORKFLOW_TRIGGER_DISPATCH_QUEUE_URL", "")
_dispatch_dlq_url = os.environ.get("WORKFLOW_TRIGGER_DISPATCH_DLQ_URL", "")
DEFERRED_LAUNCH_KEY = "vamsDeferredLaunch"
DEFERRED_LAUNCH_VERSION = 1

_launch_rate_limiter = None


def _limiter():
    """The launch rate limiter, built on first use: a workflow with no `launchRate` never needs the
    counter table, so a deployment (or a test) without it is untouched."""
    global _launch_rate_limiter
    if _launch_rate_limiter is None:
        table_name = get_table_name(ResourceKeys.WORKFLOW_EXECUTION_LOCKS_STORAGE_TABLE)
        _launch_rate_limiter = lt.LaunchRateLimiter(dynamodb.Table(table_name))
    return _launch_rate_limiter

# The standing rule publishes under "<prefix>.trigger.fileUpload" from this account. An EventBridge
# envelope in the buffer that names another source or account is not one the rule delivered and is
# dropped. shortcut: the check is skipped when the prefix env var is unset (a unit-test or local run);
# the CDK builder always sets it.
_event_source_prefix = os.environ.get("ORCHESTRATION_EVENT_SOURCE_PREFIX", "")
_own_account_id = ""


def _is_trusted_envelope(envelope, log=True):
    """True when an EventBridge envelope came from this deployment's file-upload rule. A refused one is
    logged unless `log` is false."""
    if not _event_source_prefix:
        return True
    source = envelope.get("source")
    if not isinstance(source, str) or not source.startswith(_event_source_prefix + "."):
        if log:
            logger.warning("Ignoring an event whose source is not this deployment's trigger source")
        return False
    if _own_account_id and envelope.get("account") != _own_account_id:
        if log:
            logger.warning("Ignoring an event whose account is not this account")
        return False
    return True


def _is_refused_envelope(record):
    """Whether an SQS record's body is an EventBridge envelope `_is_trusted_envelope` refuses (and has
    logged): such a message is not counted again as unreadable."""
    body = record.get("body") if isinstance(record, dict) else None
    try:
        body = json.loads(body) if isinstance(body, str) else body
    except (TypeError, ValueError):
        return False
    return isinstance(body, dict) and "detail" in body and not _is_trusted_envelope(body, log=False)

_excluded_prefixes = RESERVED_S3_PREFIX_FOLDERS
_excluded_patterns = EXCLUDED_FILE_PATH_PATTERNS

# AWS error codes of a read a later attempt can complete: throttling, capacity and service-side faults.
RETRYABLE_READ_ERROR_CODES = frozenset({
    "ProvisionedThroughputExceededException", "ThrottlingException", "Throttling", "RequestLimitExceeded",
    "TooManyRequestsException", "InternalServerError", "InternalFailure", "ServiceUnavailable",
    "ServiceUnavailableException",
})


class AttributionReadUnavailableError(Exception):
    """A read a file's attribution depends on (the location index, the asset id lookup, an asset row)
    failed in a way a later attempt can complete; the message is retried."""


def is_retryable_read_error(error):
    """Whether a failed AWS read is worth retrying: a throttle or service-side fault (one of
    RETRYABLE_READ_ERROR_CODES, or HTTP 429 or 5xx), or a connection or timeout error."""
    if isinstance(error, (BotocoreConnectionError, HTTPClientError)):
        return True
    if not isinstance(error, ClientError):
        return False
    status = (error.response.get("ResponseMetadata") or {}).get("HTTPStatusCode") or 0
    code = (error.response.get("Error") or {}).get("Code", "")
    return code in RETRYABLE_READ_ERROR_CODES or status == 429 or status >= 500


def _should_skip_key(s3_key):
    """Skip folder markers, VAMS-reserved prefixes, and excluded patterns."""
    if not s3_key or s3_key.endswith("/"):
        return True
    if any(pattern in s3_key for pattern in _excluded_patterns):
        return True
    for part in s3_key.split("/"):
        if part in _excluded_prefixes:
            return True
    return False


def _list_fileupload_triggers(base_type=TRIGGER_TYPE_FILE_UPLOAD):
    """All trigger rows of one base type (fileUpload unless named) via TriggersByBaseTypeGSI. Paginated to
    exhaustion.

    The index partitions on `triggerBaseType`, which always holds the BARE type, because a workflow may
    carry several fileUpload triggers whose sort keys are suffixed ("fileUpload#7f3a91"). Keying the
    lookup on the sort key instead would put each additional trigger in its own partition, and an
    exact-match query would never find it — the trigger would sit in the table and silently never fire."""
    rows = []
    kwargs = {
        "IndexName": "TriggersByBaseTypeGSI",
        "KeyConditionExpression": Key("triggerBaseType").eq(base_type),
    }
    resp = workflow_triggers_table.query(**kwargs)
    while True:
        rows.extend(resp.get("Items", []))
        if "LastEvaluatedKey" not in resp:
            break
        kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]
        resp = workflow_triggers_table.query(**kwargs)
    return rows


def _head_object_metadata(bucket_name, s3_key, version_id=""):
    """The S3 user metadata of one object version, or of the current version when version_id is
    empty."""
    head_kwargs = {"Bucket": bucket_name, "Key": s3_key}
    if version_id:
        head_kwargs["VersionId"] = version_id
    return s3_client.head_object(**head_kwargs).get("Metadata", {}) or {}


def _resolve_asset_relative_key(bucket_name, s3_key, version_id="", binding=None, registration_bucket_id=""):
    """Resolve (databaseId, assetId, assetRelativeKey, changeSource, changeWorkflowId, assetCapabilities)
    for an uploaded S3 object, or None when no asset holds it. `assetCapabilities` is the owning asset
    row's capability ids (None when not a list); a trigger's `excludeAssetCapabilities` is matched
    against it.

    The asset is the one whose stored location contains the key in this bucket
    (`common.fileAttribution`): the event's `vamsBinding` from bucket sync, accepted only when its
    registration is in this bucket and the asset's location holds the key; then the location index;
    and before the index is ready, the pinned version's stamp and the first folder, under the same
    bucket and boundary checks. The stamp's ids are client-settable on a direct write and survive an
    S3 copy, so they never bind a key outside the named asset's location. The provenance of the write
    (who wrote it, which workflow) is always read from the pinned version. `registration_bucket_id` is
    the detail's `ASSET_BUCKET_ID`; an owner in another registration is not used."""
    try:
        metadata = _head_object_metadata(bucket_name, s3_key, version_id)
    except Exception as e:
        logger.info(f"Could not head uploaded object (skipping): {e}")
        return None
    attribution = attribute_object(
        bucket_name, s3_key,
        asset_table=asset_storage_table,
        buckets_table=s3_asset_buckets_table,
        binding=binding,
        read_stamp=lambda: metadata,
        asset_table_name=asset_storage_table_name,
        registration_bucket_id=registration_bucket_id,
    )
    if not attribution.attributed:
        logger.info(f"Uploaded object {s3_key} is not in any asset's location in bucket {bucket_name} "
                    f"({attribution.status}); no fileUpload trigger is dispatched")
        return None
    # The provenance of the write travels with the binding: who wrote this object decides whether a
    # workflow may re-fire on it. It comes from the pinned version's head_object above.
    change_source = metadata.get(VAMS_CHANGE_SOURCE_METADATA_KEY, "") or ""
    change_workflow_id = metadata.get(VAMS_CHANGE_WORKFLOW_ID_METADATA_KEY, "") or ""
    # The owning asset's capability ids, from the row attribution already read (no extra read). None when
    # the row is absent or the attribute is not a list, which the matcher reads as "not excluded".
    capabilities = (attribution.asset_row or {}).get("assetCapabilities")
    capabilities = [c for c in capabilities if isinstance(c, str)] if isinstance(capabilities, list) else None
    return (attribution.database_id, attribution.asset_id, attribution.relative_path,
            change_source, change_workflow_id, capabilities)


def _workflow_row(workflow_database_id, workflow_id):
    """That workflow's stored row, memoized per invocation: the item dict, {} when no row exists, or
    None when the read failed.

    Read from the workflow record rather than mirrored onto the trigger row: a mirrored copy would go
    stale the moment the workflow changed without the trigger being re-saved."""
    cache_key = (workflow_database_id, workflow_id)
    if cache_key in _workflow_row_cache:
        return _workflow_row_cache[cache_key]
    row = None
    try:
        row = workflow_storage_table_v2.get_item(
            Key={"databaseId": workflow_database_id, "workflowId": workflow_id}).get("Item") or {}
    except Exception as e:
        logger.info(f"Could not read workflow row {workflow_database_id}:{workflow_id} "
                    f"(using defaults): {e}")
    _workflow_row_cache[cache_key] = row
    return row


def _workflow_system_config(workflow_database_id, workflow_id):
    """That workflow's stored `systemConfig`. An unreadable or absent row yields {}, so each reader
    falls back to its own conservative default."""
    return (_workflow_row(workflow_database_id, workflow_id) or {}).get("systemConfig") or {}


def _workflow_is_dispatchable(workflow_database_id, workflow_id):
    """Whether a trigger's workflow can be launched at all: its row exists, is not archived, and is not
    disabled. Any of those launches would end in the execute handler's 404/400 after a full synchronous
    invoke, so the row already read for systemConfig decides before the invoke. A row that could not be
    read keeps the launch -- the execute handler is the authority when the dispatcher cannot tell."""
    row = _workflow_row(workflow_database_id, workflow_id)
    if row is None:
        return True
    if not row:
        return False
    return not row.get("archived") and row.get("enabled", True) is not False


def _workflow_allows_trigger_chaining(workflow_database_id, workflow_id):
    """That workflow's `systemConfig.allowWorkflowTriggerChaining`. Only consulted for a
    workflow-written file (see triggerMatching.match_fileupload_triggers), so an ordinary user upload
    performs no extra reads. Missing key / unreadable row -> False, which keeps chaining opt-in and
    matches the pre-chaining behavior."""
    return bool(_workflow_system_config(workflow_database_id, workflow_id)
                .get("allowWorkflowTriggerChaining", False))


def _workflow_input_file_arity(workflow_database_id, workflow_id):
    """That workflow's `systemConfig.inputFileArity`. An arity-"none" workflow takes no input files, so
    its trigger must fire with an empty selection rather than the uploaded file its own launch
    validation would then reject. Missing key / unreadable row -> '', which the body builder treats as
    "takes the uploaded file" (the behavior for every other arity)."""
    return _workflow_system_config(workflow_database_id, workflow_id).get("inputFileArity") or ""


def _lock_conflict_message(inner):
    """The execute handler's lock-conflict message when `inner` is that 400, else ''. The body is the
    fixed text naming only the scope, so it is safe to log."""
    if inner.get("statusCode") != 400:
        return ""
    try:
        message = json.loads(inner.get("body") or "{}").get("message")
    except (TypeError, ValueError, AttributeError):
        return ""
    known = set(el.LOCK_CONFLICT_MESSAGE_BY_SCOPE.values()) | {el.LOCK_CONFLICT_MESSAGE}
    return message if isinstance(message, str) and message in known else ""


def _invoke_execute(workflow_database_id, workflow_id, body, defer_count=0, outcome=None, extra=None,
                    defer_on_lock=False):
    """Invoke executeWorkflowV2 as SYSTEM_USER for one fired trigger. Returns True on a 200 launch.
    Best-effort: logs and returns False on any error (one workflow must not break the others); a
    connection that failed before delivery is sent again first (at most twice).

    A launch refused by the workflow's concurrency restriction (a run already holds the asset, file or
    file version) is the restriction working, not a failure, so it is logged at INFO with the reason.

    An upload session launch passes `extra` (its session and claim, merged into a deferred descriptor),
    `defer_on_lock` (a lock refusal is sent back to the queue for a bounded number of delayed retries instead
    of dropped: no later upload will fire the trigger again) and `outcome`, a dict that receives
    `deferred: True` when the launch now sits in the queue. `outcome` also receives `unknown: True` when the
    call may have started the execution (a timeout or error before an answer, no answer body, a 5xx), so the
    caller keeps the claim, and `deadLettered: True` when a permanent refusal (a 4xx but 429) was moved to the
    dead-letter queue with its reason (session launches only)."""
    trigger_label = _trigger_label(body)
    try:
        invoke_event = {
            "requestContext": {
                "http": {"method": "POST",
                         "path": f"/workflows/{workflow_database_id}/{workflow_id}/execute"},
            },
            "pathParameters": {"workflowDatabaseId": workflow_database_id, "workflowId": workflow_id},
            "queryStringParameters": {},
            "body": json.dumps(body),
            "lambdaCrossCall": {"userName": SYSTEM_USER_ID},
        }
        # A connection that failed before delivery is tried again at once (common/workflows/
        # executeWorkflowInvoke.py, shared with the system-pipeline launchers); its last failure, like any other,
        # is logged below and the launch reported failed.
        response = ewi.invoke_execute_workflow(
            lambda_client, execute_workflow_v2_function, json.dumps(invoke_event).encode("utf-8"), logger)
        payload = response.get("Payload")
        if not payload:
            _counters.add(dm.LAUNCHES_FAILED)
            if outcome is not None:
                outcome["unknown"] = True
            return False
        inner = json.loads(payload.read().decode("utf-8"))
        status_code = inner.get("statusCode", 500)
        if status_code == 200:
            logger.info(f"{trigger_label} trigger launched workflow {workflow_database_id}:{workflow_id}")
            _counters.add(dm.LAUNCHES_STARTED)
            return True
        if status_code == 429 and _is_queue_full(inner):
            # The workflow execution queue is full: the launch is sent back to the dispatch queue with a
            # delay, as a launch over its rate limit is, so an upload burst is not lost.
            if _defer_launch(workflow_database_id, workflow_id, body, defer_count, QUEUE_FULL_DEFER_REASON,
                             dm.LAUNCHES_QUEUE_FULL_DEFERRED, extra=extra) and outcome is not None:
                outcome["deferred"] = True
            return False
        conflict = _lock_conflict_message(inner)
        if conflict and defer_on_lock:
            logger.info(f"Launch of workflow {workflow_database_id}:{workflow_id} refused: {conflict}; "
                        "it is retried later")
            if _defer_launch(workflow_database_id, workflow_id, body, defer_count, LOCK_DEFER_LIMIT_REASON,
                             dm.LAUNCHES_LOCK_DEFERRED, extra=extra) and outcome is not None:
                outcome["deferred"] = True
            return False
        if conflict:
            logger.info(
                f"{trigger_label} trigger for workflow {workflow_database_id}:{workflow_id} skipped: "
                f"{conflict}")
            _counters.add(dm.LAUNCHES_LOCK_REFUSED)
            return False
        # A 409 is a launch refused because the workflow's state machine could not be brought up to
        # date (or no longer exists). executeWorkflow records a redeploy refusal as a SKIPPED
        # execution carrying the reason when it can, so it shows in the executions lists; the next
        # upload retries the redeploy.
        refusal = _refusal_text(inner)
        logger.warning(
            f"{trigger_label} trigger for workflow {workflow_database_id}:{workflow_id} returned "
            f"status {status_code}" + (" (a skipped execution is recorded when possible)"
                                       if status_code == 409 else "")
            + (f": {refusal}" if refusal else ""))
        if outcome is not None:
            if 400 <= status_code < 500 and status_code != 429 and defer_on_lock:
                # A refusal that no retry changes (disabled workflow, invalid input, no permission): the
                # execute handler started nothing. It goes to the dead-letter queue with a readable reason
                # instead of being retried until the message itself is dead-lettered unexplained.
                if _dead_letter_refusal(workflow_database_id, workflow_id, body, defer_count, inner, extra):
                    outcome["deadLettered"] = True
                    return False
            elif status_code >= 500:
                outcome["unknown"] = True
        _counters.add(dm.LAUNCHES_FAILED)
        return False
    except Exception as e:
        logger.exception(f"Error launching {trigger_label} trigger workflow {workflow_id}: {e}")
        _counters.add(dm.LAUNCHES_FAILED)
        if outcome is not None:
            # A timeout or a connection that broke after delivery may follow an execution that started.
            outcome["unknown"] = True
        return False


_REFUSAL_TEXT_LIMIT = 512
_REFUSAL_URL = re.compile(r"https?://\S+")
_REFUSAL_QUOTED_ID = re.compile(r"'[^'\s]*[:/][^'\s]*'")


def _trigger_label(body):
    """The trigger type a launch body carries (fileUpload when it names none), for the launch log lines."""
    trigger_type = body.get("triggerType") if isinstance(body, dict) else None
    return trigger_type if isinstance(trigger_type, str) and trigger_type.isalnum() else TRIGGER_TYPE_FILE_UPLOAD


def _flatten_refusal(value, parts, depth=0):
    """Collect the readable strings of a refusal body value (a string, a list, or a dict of those)."""
    if depth > 3 or len(parts) >= 20:
        return
    if isinstance(value, str):
        if value.strip():
            parts.append(value.strip())
    elif isinstance(value, (list, tuple)):
        for item in value:
            _flatten_refusal(item, parts, depth + 1)
    elif isinstance(value, dict):
        for item in value.values():
            _flatten_refusal(item, parts, depth + 1)


def _refusal_text(inner):
    """The execute handler's refusal message, bounded, or '' when it has none. It reads the fields the API
    returns to a user (`message`, then `error`, then `errors`), whether each is a string or a structured
    value (a validation refusal carries a dict of error lists). URLs and quoted `a:b` or `a/b` identifiers
    are masked so a log line or descriptor carries no key or id."""
    try:
        body = json.loads(inner.get("body") or "{}")
    except (TypeError, ValueError, AttributeError):
        return ""
    if not isinstance(body, dict):
        return ""
    parts = []
    for field in ("message", "error", "errors"):
        _flatten_refusal(body.get(field), parts)
        if parts:
            break
    text = "; ".join(parts)
    text = _REFUSAL_URL.sub("<url>", text)
    text = _REFUSAL_QUOTED_ID.sub("'<id>'", text)
    return text[:_REFUSAL_TEXT_LIMIT]


def _dead_letter_refusal(workflow_database_id, workflow_id, body, defer_count, inner, extra):
    """Move a launch the execute handler refused for good to the dead-letter queue. The reason `launchRefused`
    is the message attribute; the handler's own message and status are in the descriptor (`refusalMessage`,
    `refusalStatus`), so an operator reads why without a log search. Returns whether it was sent."""
    try:
        if not _dispatch_dlq_url:
            raise RuntimeError("no dead-letter queue URL")
        details = dict(extra or {})
        details["refusalStatus"] = int(inner.get("statusCode", 0))
        details["refusalMessage"] = _refusal_text(inner)
        _send_deferred_launch(_dispatch_dlq_url, workflow_database_id, workflow_id, body, defer_count,
                              reason=LAUNCH_REFUSED_REASON, extra=details)
        _counters.add(dm.LAUNCHES_REFUSED_DEAD_LETTERED)
        logger.warning(f"Launch of workflow {workflow_database_id}:{workflow_id} was refused "
                       f"(status {details['refusalStatus']}"
                       + (f": {details['refusalMessage']}" if details["refusalMessage"] else "")
                       + ") and moved to the dead-letter queue")
        return True
    except Exception as e:
        logger.error(f"Could not dead-letter a refused launch of workflow {workflow_database_id}:{workflow_id}: {e}")
        return False


def _dispatch_uploaded_file(bucket_name, s3_key, trigger_rows, version_id="", binding=None):
    """Match + launch every fileUpload trigger that fires for one uploaded object. Returns the number
    of workflows launched. version_id pins the run to the object version that was uploaded (empty on
    an unversioned bucket, where the run reads the current object); binding is the record's
    `vamsBinding`, absent on an event published before bucket sync carried it."""
    if _should_skip_key(s3_key):
        return 0
    resolved = _resolve_asset_relative_key(bucket_name, s3_key, version_id, binding)
    if not resolved:
        return 0
    return _launch_matching_triggers(trigger_rows, resolved, version_id)


def _send_deferred_launch(queue_url, workflow_database_id, workflow_id, body, defer_count, delay_seconds=0,
                          reason="", extra=None):
    """Send one launch descriptor to the dispatch queue (delayed) or its dead-letter queue (with a reason).
    `extra` is merged into the descriptor (an upload session launch names its session and claim there)."""
    descriptor = {
        "version": DEFERRED_LAUNCH_VERSION,
        "workflowDatabaseId": workflow_database_id,
        "workflowId": workflow_id,
        "body": body,
        "deferCount": defer_count,
        "sentAt": datetime.now(timezone.utc).isoformat(),
    }
    if reason:
        descriptor["reason"] = reason
    if extra:
        descriptor.update(extra)
    kwargs = {"QueueUrl": queue_url, "MessageBody": json.dumps({DEFERRED_LAUNCH_KEY: descriptor})}
    if delay_seconds:
        kwargs["DelaySeconds"] = int(delay_seconds)
    if reason:
        kwargs["MessageAttributes"] = {"reason": {"DataType": "String", "StringValue": reason}}
    sqs_client.send_message(**kwargs)


# The dead-letter reason of an upload session launch the workflow's concurrency restriction refused through every
# deferral. A redrive brings it back with a full budget, as it does for a rate-limited launch.
LOCK_DEFER_LIMIT_REASON = "lockConflictDeferLimit"
# The dead-letter reason of an upload session launch the execute handler refused for good (a 4xx that is not a lock
# conflict or a full queue). The descriptor carries the handler's message and status.
LAUNCH_REFUSED_REASON = "launchRefused"
QUEUE_FULL_MESSAGE = "The workflow execution queue is full. Try again later."
QUEUE_FULL_DEFER_REASON = "The workflow execution queue stayed full through every deferral."


def _is_queue_full(inner):
    """Whether an execute answer is the execution queue's 429 (a system-slot wait is a 429 too)."""
    try:
        return json.loads(inner.get("body") or "{}").get("message") == QUEUE_FULL_MESSAGE
    except (TypeError, ValueError, AttributeError):
        return False


def _defer_launch(workflow_database_id, workflow_id, body, defer_count, dead_letter_reason, counter, extra=None):
    """Send a launch back to the dispatch queue with a delay, or to the dead-letter queue once it has been
    deferred MAX_RATE_DEFERS times. Best-effort: a failure is logged and the launch counted failed. Returns
    whether the launch now sits in a queue (the delayed one or the dead-letter queue)."""
    workflow_key = f"{workflow_database_id}:{workflow_id}"
    try:
        if defer_count >= lt.MAX_RATE_DEFERS:
            if not _dispatch_dlq_url:
                raise RuntimeError("no dead-letter queue URL")
            _send_deferred_launch(_dispatch_dlq_url, workflow_database_id, workflow_id, body, defer_count,
                                  reason=dead_letter_reason, extra=extra)
            _counters.add(dm.LAUNCHES_RATE_DEAD_LETTERED)
            logger.warning(f"Launch of workflow {workflow_key} moved to the dead-letter queue after "
                           f"{defer_count} deferrals")
            return True
        if not _dispatch_queue_url:
            raise RuntimeError("no dispatch queue URL")
        delay = lt.defer_delay_seconds(defer_count, random.random)
        _send_deferred_launch(_dispatch_queue_url, workflow_database_id, workflow_id, body, defer_count + 1,
                              delay_seconds=delay, extra=extra)
        _counters.add(counter)
        logger.info(f"Launch of workflow {workflow_key} deferred {delay} s (deferral {defer_count + 1} of "
                    f"{lt.MAX_RATE_DEFERS})")
        return True
    except Exception as e:
        logger.error(f"Could not defer the launch of workflow {workflow_key}: {e}")
        _counters.add(dm.LAUNCHES_FAILED)
        return False


def _admit_launch(workflow_database_id, workflow_id, body, defer_count=0, extra=None):
    """Whether this launch may go ahead now. True when the workflow has no `launchRate` (no counter is
    touched), when it is within its limits, and when the limit cannot be read or the launch cannot be
    deferred (a launch is never dropped to enforce a limit). False when the launch was deferred or moved to
    the dead-letter queue, which then owns it."""
    rate = lt.parse_launch_rate(_workflow_system_config(workflow_database_id, workflow_id))
    if not rate.limited:
        return True
    workflow_key = f"{workflow_database_id}:{workflow_id}"
    asset_key = f"{body.get('outputDatabaseId', '')}:{body.get('outputAssetId', '')}"
    try:
        decision = _limiter().acquire(workflow_key, asset_key, rate)
    except Exception as e:
        logger.warning(f"Could not check the launch rate of workflow {workflow_key} (launching): {e}")
        return True
    if decision.allowed:
        return True
    try:
        if defer_count >= lt.MAX_RATE_DEFERS:
            if not _dispatch_dlq_url:
                raise RuntimeError("no dead-letter queue URL")
            _send_deferred_launch(_dispatch_dlq_url, workflow_database_id, workflow_id, body, defer_count,
                                  reason=lt.RATE_DEFER_LIMIT_REASON, extra=extra)
            _counters.add(dm.LAUNCHES_RATE_DEAD_LETTERED)
            logger.warning(f"Launch of workflow {workflow_key} stayed over its {decision.scope} rate limit "
                           f"through {defer_count} deferrals; moved to the dead-letter queue")
            return False
        if not _dispatch_queue_url:
            raise RuntimeError("no dispatch queue URL")
        delay = lt.defer_delay_seconds(defer_count, random.random)
        _send_deferred_launch(_dispatch_queue_url, workflow_database_id, workflow_id, body, defer_count + 1,
                              delay_seconds=delay, extra=extra)
        _counters.add(dm.LAUNCHES_RATE_DEFERRED)
        logger.info(f"Launch of workflow {workflow_key} deferred {delay} s by its {decision.scope} rate limit "
                    f"(deferral {defer_count + 1} of {lt.MAX_RATE_DEFERS})")
        return False
    except Exception as e:
        logger.error(f"Could not defer a rate-limited launch of workflow {workflow_key} (launching): {e}")
        return True


def _replay_is_excluded(workflow_rows, body):
    """Whether every enabled fileUpload trigger of the workflow excludes the launch's asset as the asset is
    now. The descriptor does not say which trigger sent it, so one trigger that does not exclude the asset
    keeps the launch. The asset row is read only when every such trigger names a capability exclusion; a
    workflow with no exclusion reads nothing. A row that cannot be read keeps the launch (fail open)."""
    if not workflow_rows or any(
            not (row.get("triggerConfig") or {}).get("excludeAssetCapabilities") for row in workflow_rows):
        return False
    database_id, asset_id = body.get("outputDatabaseId"), body.get("outputAssetId")
    if not isinstance(database_id, str) or not isinstance(asset_id, str) or not database_id or not asset_id:
        return False
    try:
        row, _archived = read_asset_row(asset_storage_table, database_id, asset_id, False)
    except Exception as e:
        logger.info(f"Could not read asset {database_id}:{asset_id} to re-check a deferred launch's "
                    f"capability exclusion (launching): {e}")
        return False
    capabilities = (row or {}).get("assetCapabilities")
    if not isinstance(capabilities, list):
        return False
    capabilities = [c for c in capabilities if isinstance(c, str)]
    return all(tm.trigger_excludes_asset(trigger_row, capabilities) for trigger_row in workflow_rows)


def _replay_deferred_launch(descriptor, trigger_rows, session_rows=None):
    """Run one deferred launch descriptor taken from the dispatch queue. Returns 1 when the workflow was
    launched, else 0. The descriptor is checked before use: a message that is not a well-formed launch of a
    workflow that still has an enabled fileUpload trigger (or, for an upload session launch, an enabled
    uploadSession trigger) launches nothing."""
    if _is_session_descriptor(descriptor):
        return _replay_session_launch(descriptor, session_rows or [])
    if not isinstance(descriptor, dict) or descriptor.get("version") != DEFERRED_LAUNCH_VERSION:
        logger.warning("Ignoring a deferred launch with an unknown shape")
        return 0
    workflow_database_id = descriptor.get("workflowDatabaseId")
    workflow_id = descriptor.get("workflowId")
    body = descriptor.get("body")
    defer_count = descriptor.get("deferCount")
    if (not isinstance(workflow_database_id, str) or not isinstance(workflow_id, str)
            or not isinstance(body, dict) or body.get("triggerType") != TRIGGER_TYPE_FILE_UPLOAD
            or isinstance(defer_count, bool) or not isinstance(defer_count, int) or defer_count < 0):
        logger.warning("Ignoring a deferred launch with an unknown shape")
        return 0
    workflow_rows = [
        row for row in trigger_rows
        if row.get("workflowDatabaseId") == workflow_database_id and row.get("workflowId") == workflow_id
        and row.get("enabled") is not False]
    still_triggered = bool(workflow_rows)
    if not still_triggered or not _workflow_is_dispatchable(workflow_database_id, workflow_id):
        logger.info(f"Dropping a deferred launch of workflow {workflow_database_id}:{workflow_id}: it no "
                    "longer has an enabled trigger, or the workflow is archived, disabled or missing")
        _counters.add(dm.LAUNCHES_NOT_DISPATCHABLE)
        return 0
    # The asset may have gained a capability the trigger excludes while the launch waited; an excluded
    # replay ends as an excluded first attempt does: counted, nothing launched, no skip record.
    if _replay_is_excluded(workflow_rows, body):
        logger.info(f"Dropping a deferred launch of workflow {workflow_database_id}:{workflow_id}: the asset "
                    "now holds a capability the trigger excludes")
        _counters.add(dm.LAUNCHES_EXCLUDED_BY_CAPABILITY)
        return 0
    # A launch that ran out of deferrals sits in the dead-letter queue with its reason. A redrive brings it
    # back here with the count it had; it starts again with a full budget, so one redrive launches the
    # backlog subject only to the caps (a backlog larger than the caps allow over the whole budget, about
    # an hour, goes to the dead-letter queue again and a further redrive continues it).
    if descriptor.get("reason") in (lt.RATE_DEFER_LIMIT_REASON, LOCK_DEFER_LIMIT_REASON):
        defer_count = 0
    if not _admit_launch(workflow_database_id, workflow_id, body, defer_count):
        return 0
    return 1 if _invoke_execute(workflow_database_id, workflow_id, body, defer_count) else 0


def _launch_matching_triggers(trigger_rows, resolved, version_id=""):
    """Launch every fileUpload trigger that fires for one resolved upload. Returns the number of
    workflows launched."""
    database_id, asset_id, relative_key, change_source, change_workflow_id = resolved[:5]
    # A sixth element is the asset's capability ids; a resolution without it excludes nothing.
    asset_capabilities = resolved[5] if len(resolved) > 5 else None
    matches = tm.match_fileupload_triggers(
        trigger_rows, database_id, asset_id, relative_key, version_id,
        change_source=change_source, change_workflow_id=change_workflow_id,
        chaining_allowed_for=_workflow_allows_trigger_chaining,
        input_file_arity_for=_workflow_input_file_arity,
        asset_capabilities=asset_capabilities,
        on_excluded=lambda _database_id, _workflow_id: _counters.add(dm.LAUNCHES_EXCLUDED_BY_CAPABILITY))
    launched = 0
    for workflow_database_id, workflow_id, body in matches:
        if not _workflow_is_dispatchable(workflow_database_id, workflow_id):
            logger.info(f"Skipping trigger for workflow {workflow_database_id}:{workflow_id}: the "
                        "workflow is archived, disabled, or has no record")
            _counters.add(dm.LAUNCHES_NOT_DISPATCHABLE)
            continue
        if not _admit_launch(workflow_database_id, workflow_id, body):
            continue
        if _invoke_execute(workflow_database_id, workflow_id, body):
            launched += 1
    return launched


def _object_version_id(object_info):
    """The uploaded object's S3 VersionId from an S3-notification/EventBridge object block. Empty on
    an unversioned bucket (and for the literal "null" version id S3 reports there)."""
    version_id = object_info.get("versionId") or object_info.get("version-id") or ""
    return "" if version_id == "null" else version_id


def _deferred_descriptor(record):
    """The launch descriptor of an SQS record that carries a deferred launch, else None."""
    body = record.get("body") if isinstance(record, dict) else None
    if isinstance(body, str):
        if DEFERRED_LAUNCH_KEY not in body:
            return None
        try:
            body = json.loads(body)
        except json.JSONDecodeError:
            return None
    if isinstance(body, dict) and DEFERRED_LAUNCH_KEY in body:
        return body[DEFERRED_LAUNCH_KEY]
    return None


def _uploaded_objects_by_message(event):
    """Yield (SQS record or None, [(bucket_name, s3_key, versionId, vamsBinding, stamped bucketId)]) per
    message: one per SQS record for an SQS-buffered event, one with no record for a direct EventBridge
    invocation."""
    if "Records" in event:
        for record in event["Records"]:
            yield record, list(_iter_stamped_uploaded_objects({"Records": [record]}))
    else:
        yield None, list(_iter_stamped_uploaded_objects(event))


def _iter_uploaded_objects(event):
    """Yield (bucket_name, s3_key, versionId, vamsBinding or None) for each uploaded object in the
    event (`_iter_stamped_uploaded_objects` without the stamp)."""
    for bucket_name, s3_key, version_id, binding, _ in _iter_stamped_uploaded_objects(event):
        yield bucket_name, s3_key, version_id, binding


def _iter_stamped_uploaded_objects(event):
    """Yield (bucket_name, s3_key, versionId, vamsBinding or None, stamped bucketId or '') for each
    uploaded object in the event. The stamped bucketId is the `ASSET_BUCKET_ID` bucket sync puts on the
    detail (the registration that forwarded the record), '' on an event from an earlier release. Handles
    the two shapes the orchestration-bus -> SQS buffer delivers: an EventBridge S3 detail
    (detail.bucket.name + detail.object.key) and a legacy S3-notification Records array, each possibly
    wrapped in SQS Records / an EventBridge envelope."""
    def _from_records(records, stamp=""):
        for rec in records or []:
            s3_info = rec.get("s3", {})
            object_info = s3_info.get("object", {}) or {}
            b = (s3_info.get("bucket", {}) or {}).get("name")
            k = object_info.get("key")
            if b and k:
                yield b, k, _object_version_id(object_info), binding_of(rec), stamped_bucket_id(rec) or stamp

    def _from_detail(detail):
        stamp = stamped_bucket_id(detail)
        bucket = ((detail.get("bucket") or {}).get("name")
                  or detail.get("ASSET_BUCKET_NAME") or "")
        object_info = detail.get("object") or {}
        key = object_info.get("key") or detail.get("key") or ""
        if bucket and key:
            yield bucket, key, _object_version_id(object_info), binding_of(detail), stamp
        # A detail may itself carry an S3-notification Records array.
        yield from _from_records(detail.get("Records", []), stamp)

    def _from_message(message):
        # message is a dict: an EventBridge event (has 'detail'), an SNS Notification envelope
        # (Type=Notification + Message), or an S3-notification (Records). The source and account
        # check applies to EventBridge envelopes only.
        if "detail" in message:
            if _is_trusted_envelope(message):
                yield from _from_detail(message.get("detail") or {})
            return
        if message.get("Type") == "Notification" and message.get("Message"):
            inner = message["Message"]
            if isinstance(inner, str):
                try:
                    inner = json.loads(inner)
                except json.JSONDecodeError:
                    return
            if isinstance(inner, dict):
                yield from _from_message(inner)
            return
        yield from _from_records(message.get("Records", []), stamped_bucket_id(message))

    # SQS-buffered delivery: event.Records[] each carry a JSON body.
    if "Records" in event:
        for record in event["Records"]:
            body = record.get("body", record)
            if isinstance(body, str):
                try:
                    body = json.loads(body)
                except json.JSONDecodeError:
                    # Noted as unreadable by the handler (no object).
                    continue
            yield from _from_message(body if isinstance(body, dict) else {})
    elif "detail" in event:
        # Direct EventBridge invocation (no SQS buffer).
        if _is_trusted_envelope(event):
            yield from _from_detail(event.get("detail") or {})



# ---------------------------------------------------------------------------
# Upload session triggers (#2933)
# ---------------------------------------------------------------------------

_uploads_table_handle = None
_files_table_handle = None


def _uploads_table():
    """The asset uploads table (session heads and their launch claims), resolved on first use: a deployment
    with upload sessions off has no session events and never reads it."""
    global _uploads_table_handle
    if _uploads_table_handle is None:
        _uploads_table_handle = dynamodb.Table(get_table_name(ResourceKeys.ASSET_UPLOADS_STORAGE_TABLE))
    return _uploads_table_handle


def _files_table():
    """The upload session files table, resolved on first use (it exists only with upload sessions on)."""
    global _files_table_handle
    if _files_table_handle is None:
        _files_table_handle = dynamodb.Table(get_table_name(ResourceKeys.UPLOAD_SESSION_FILES_STORAGE_TABLE))
    return _files_table_handle


def _session_event_detail(message):
    """The detail of an upload session completion event in an SQS record or a direct EventBridge event, else
    None. An envelope from another source or account is not one the rule delivered and is dropped."""
    body = message.get("body") if isinstance(message, dict) and "detail-type" not in message else message
    if isinstance(body, str):
        if use.DETAIL_TYPE_COMPLETED not in body:
            return None
        try:
            body = json.loads(body)
        except json.JSONDecodeError:
            return None
    if not isinstance(body, dict) or body.get("detail-type") != use.DETAIL_TYPE_COMPLETED:
        return None
    if not _is_trusted_envelope(body):
        return None
    detail = body.get("detail")
    return detail if isinstance(detail, dict) else None


def _is_session_descriptor(descriptor):
    body = descriptor.get("body") if isinstance(descriptor, dict) else None
    return isinstance(body, dict) and body.get("triggerType") == ust.TRIGGER_TYPE_UPLOAD_SESSION


def _launch_session_chunk(workflow_database_id, workflow_id, body, session, defer_count=0):
    """Launch one chunk of an upload session through the path every trigger launch takes (the launch rate, then
    the execute handler, whose run cap and fair queue apply), behind a claim made first. Returns
    "launched", "duplicate" (an earlier delivery holds the claim), "deferred" (the launch sits in the queue
    for a later try: over its rate, the queue full, or a lock conflict) or "failed" (nothing launched; the
    caller retries the message). The claim is released on every outcome but a launch, so a retry or a
    deferred replay can take it."""
    session_id, asset_id, key = session["sessionId"], session["assetId"], session["claimKey"]
    extra = {"sessionLaunch": session}
    if not _admit_launch(workflow_database_id, workflow_id, body, defer_count, extra):
        return "deferred"
    uploads = _uploads_table()
    if not ust.claim_launch(uploads, session_id, asset_id, key):
        logger.info(f"Upload session launch {key} of workflow {workflow_database_id}:{workflow_id} was already "
                    "claimed; skipped")
        _counters.add(dm.UPLOAD_SESSION_LAUNCHES_DUPLICATE)
        return "duplicate"
    # A claim taken over after its writer stopped (or whose confirmation was lost) may stand for a launch that
    # did start: an execution already in this launch's group means it did, and nothing more is started.
    group_id = body.get("executionGroupId") or ""
    if group_id and _execution_exists(group_id):
        logger.info(f"Upload session launch {key} of workflow {workflow_database_id}:{workflow_id} already has an "
                    "execution; not started again")
        _confirm_session_launch(uploads, session_id, asset_id, key)
        _counters.add(dm.UPLOAD_SESSION_LAUNCHES_DUPLICATE)
        return "duplicate"
    outcome = {}
    launched = _invoke_execute(workflow_database_id, workflow_id, body, defer_count, outcome=outcome,
                               extra=extra, defer_on_lock=True)
    if launched:
        _confirm_session_launch(uploads, session_id, asset_id, key)
        return "launched"
    if outcome.get("unknown"):
        # The call may have started the execution (a timeout after the workflow service accepted it). Read
        # back whether it did; when that cannot be told yet the claim stays, so a redelivered event does not
        # launch a second time. The claim goes stale after CLAIM_STALE_SECONDS and the next delivery
        # reads back again before it launches.
        started = False
        try:
            started = bool(group_id) and _execution_exists(group_id)
        except Exception as e:
            logger.warning(f"Could not read back the execution of an upload session launch: {e}")
        if started:
            _confirm_session_launch(uploads, session_id, asset_id, key)
            return "launched"
        logger.warning(f"Upload session launch {key} of workflow {workflow_database_id}:{workflow_id} has an "
                       "unknown outcome; its claim is kept")
        _counters.add(dm.UPLOAD_SESSION_LAUNCHES_UNKNOWN)
        return "failed"
    # Nothing started: a refusal answer, a lock conflict or a full queue.
    try:
        ust.release_launch(uploads, session_id, asset_id, key)
    except Exception as e:
        logger.warning(f"Could not release the claim of an upload session launch (it goes stale): {e}")
    if outcome.get("deadLettered"):
        return "deadLettered"
    return "deferred" if outcome.get("deferred") else "failed"


def _confirm_session_launch(uploads, session_id, asset_id, key):
    try:
        ust.confirm_launch(uploads, session_id, asset_id, key)
    except Exception as e:
        logger.warning(f"Could not confirm an upload session launch (the claim goes stale): {e}")


_executions_table_handle = None


def _execution_exists(group_id):
    """Whether an execution of the given group exists (the executions table's group index; the group id of an
    upload session launch names one launch)."""
    global _executions_table_handle
    if _executions_table_handle is None:
        _executions_table_handle = dynamodb.Table(get_table_name(ResourceKeys.WORKFLOW_EXECUTIONS_STORAGE_TABLE_V2))
    return ust.execution_in_group(_executions_table_handle, group_id)


def _read_session_asset(database_id, asset_id):
    row, archived = read_asset_row(asset_storage_table, database_id, asset_id, False)
    return None if archived else row


def _dispatch_upload_session(detail, session_rows):
    """Launch every uploadSession trigger that fires for one completed session. Returns (launched, retry):
    the launches started now, and whether a launch failed outright so the message is retried (launches
    already claimed are not repeated)."""
    session_id, database_id, asset_id = detail.get("sessionId"), detail.get("databaseId"), detail.get("assetId")
    status = detail.get("status")
    if (not isinstance(session_id, str) or not us.SESSION_ID_REGEX.match(session_id)
            or not isinstance(database_id, str) or not database_id
            or not isinstance(asset_id, str) or not asset_id or not isinstance(status, str)):
        logger.warning("Ignoring an upload session event with an unknown shape")
        return 0, False
    _counters.add(dm.UPLOAD_SESSIONS_SEEN)
    counts = detail.get("counts") if isinstance(detail.get("counts"), dict) else {}
    candidates = [row for row in session_rows if row.get("workflowId")
                  and ust.session_prefilter(row, database_id, status, counts)]
    if not candidates:
        return 0, False
    asset_row = _read_session_asset(database_id, asset_id)
    if not asset_row:
        logger.info("Upload session trigger skipped: the session's asset is gone or archived")
        return 0, False
    capabilities = asset_row.get("assetCapabilities")
    capabilities = [c for c in capabilities if isinstance(c, str)] if isinstance(capabilities, list) else None
    eligible = []
    for row in candidates:
        workflow_database_id, workflow_id = row.get("workflowDatabaseId", ""), row.get("workflowId", "")
        if not _workflow_is_dispatchable(workflow_database_id, workflow_id):
            logger.info(f"Skipping upload session trigger for workflow {workflow_database_id}:{workflow_id}: "
                        "the workflow is archived, disabled, or has no record")
            _counters.add(dm.LAUNCHES_NOT_DISPATCHABLE)
        elif tm.trigger_excludes_asset(row, capabilities):
            logger.info(f"Skipping upload session trigger for workflow {workflow_database_id}:{workflow_id}: "
                        "the asset holds a capability the trigger excludes")
            _counters.add(dm.LAUNCHES_EXCLUDED_BY_CAPABILITY)
        elif ust.asset_name_matches(row, asset_row.get("assetName", "")):
            eligible.append(row)
    if not eligible:
        return 0, False
    if not ust.ensure_claim_map(_uploads_table(), session_id, asset_id):
        logger.info("Upload session trigger skipped: the session record is gone")
        return 0, False
    # The stored key is the client's spelling (with or without the leading "/"); the launch and the filters take the
    # asset-relative path the file landed at.
    files = ust.canonical_files(ust.read_landed_files(_files_table(), session_id),
                                (asset_row.get("assetLocation") or {}).get("Key"))
    launched, retry = 0, False
    for row in eligible:
        workflow_database_id, workflow_id = row.get("workflowDatabaseId", ""), row.get("workflowId", "")
        selected = ust.select_files(row, files)
        if selected is None:
            continue
        chunks, overflow = ust.plan_launches(selected, _workflow_input_file_arity(workflow_database_id, workflow_id))
        if overflow:
            _counters.add(dm.UPLOAD_SESSION_FILES_NOT_LAUNCHED, overflow)
            logger.error(f"Upload session {session_id}: {overflow} file(s) lie beyond the "
                         f"{ust.MAX_LAUNCHES_PER_SESSION_TRIGGER} launches one trigger starts for a session; "
                         f"workflow {workflow_database_id}:{workflow_id} is not launched with them")
            try:
                ust.record_overflow(_uploads_table(), session_id, asset_id, ust.overflow_key(row), overflow,
                                    workflow_database_id, workflow_id)
            except Exception as e:
                logger.warning(f"Could not record the files left beyond the launch bound: {e}")
        for index, chunk in enumerate(chunks):
            body = ust.build_execute_body(row, database_id, asset_id, chunk, session_id, index)
            session = {"sessionId": session_id, "assetId": asset_id, "claimKey": ust.claim_key(row, index)}
            result = _launch_session_chunk(workflow_database_id, workflow_id, body, session)
            if result == "launched":
                launched += 1
            elif result == "failed":
                retry = True
    return launched, retry


def _replay_session_launch(descriptor, session_rows):
    """Run one deferred upload session launch. Returns 1 when launched, else 0; raises when the launch failed
    outright, so the message is retried. The descriptor is checked before use, and the launch is dropped when
    its workflow no longer has an enabled uploadSession trigger or is no longer dispatchable."""
    workflow_database_id, workflow_id = descriptor.get("workflowDatabaseId"), descriptor.get("workflowId")
    body, defer_count = descriptor.get("body"), descriptor.get("deferCount")
    session = descriptor.get("sessionLaunch")
    if (descriptor.get("version") != DEFERRED_LAUNCH_VERSION
            or not isinstance(workflow_database_id, str) or not isinstance(workflow_id, str)
            or not isinstance(body, dict) or not isinstance(session, dict)
            or isinstance(defer_count, bool) or not isinstance(defer_count, int) or defer_count < 0
            or not isinstance(session.get("sessionId"), str) or not us.SESSION_ID_REGEX.match(session["sessionId"])
            or not isinstance(session.get("assetId"), str) or not session["assetId"]
            or not isinstance(session.get("claimKey"), str) or not session["claimKey"]):
        logger.warning("Ignoring a deferred upload session launch with an unknown shape")
        return 0
    session = {key: session[key] for key in ("sessionId", "assetId", "claimKey")}
    workflow_rows = [
        row for row in session_rows
        if row.get("workflowDatabaseId") == workflow_database_id and row.get("workflowId") == workflow_id
        and row.get("enabled") is not False]
    if not workflow_rows or not _workflow_is_dispatchable(workflow_database_id, workflow_id):
        logger.info(f"Dropping a deferred upload session launch of workflow {workflow_database_id}:{workflow_id}: "
                    "it no longer has an enabled trigger, or the workflow is archived, disabled or missing")
        _counters.add(dm.LAUNCHES_NOT_DISPATCHABLE)
        return 0
    if _replay_is_excluded(workflow_rows, body):
        logger.info(f"Dropping a deferred upload session launch of workflow {workflow_database_id}:{workflow_id}: "
                    "the asset now holds a capability the trigger excludes")
        _counters.add(dm.LAUNCHES_EXCLUDED_BY_CAPABILITY)
        return 0
    if descriptor.get("reason") in (lt.RATE_DEFER_LIMIT_REASON, LOCK_DEFER_LIMIT_REASON, LAUNCH_REFUSED_REASON):
        defer_count = 0
    result = _launch_session_chunk(workflow_database_id, workflow_id, body, session, defer_count)
    if result == "failed":
        raise RuntimeError("the upload session launch failed; the message is retried")
    return 1 if result == "launched" else 0


@audited_handler
def lambda_handler(event, context: LambdaContext) -> APIGatewayProxyResponseV2:
    """Dispatch fileUpload workflow triggers for each uploaded object in the (SQS-buffered
    EventBridge) event. Best-effort per file: per-file/per-workflow failures are logged and do not
    fail the batch. A message whose files depend on a bucket registration that could not be read, or
    whose attribution met a retryable read error (`is_retryable_read_error`), is reported as a batch
    item failure and retried, with none of its workflows launched. A failure that
    prevents dispatching the batch at all (trigger enumeration, or an error outside the per-file loop)
    raises so the SQS event source retries the batch and it eventually reaches the DLQ rather than
    being silently deleted."""
    import urllib.parse

    # A warm container keeps module state between invocations, so the workflow-row memo is cleared per
    # invocation -- a workflow whose configuration, enabled flag, or archived state changed since the
    # last event must not be judged on a stale row.
    _workflow_row_cache.clear()
    _counters.reset()

    global _own_account_id
    function_arn = getattr(context, "invoked_function_arn", "")
    arn_parts = function_arn.split(":") if isinstance(function_arn, str) else []
    _own_account_id = arn_parts[4] if len(arn_parts) > 4 else ""

    try:
        trigger_rows = _list_fileupload_triggers()
    except Exception as e:
        logger.exception(f"Could not enumerate fileUpload triggers; failing the batch: {e}")
        raise

    # Upload session completion events, and deferred launches of an upload session trigger, are handled by
    # the uploadSession trigger rows; the rows are read only when the event carries one of them.
    records = event.get("Records", []) if isinstance(event, dict) else []
    session_messages = []
    if isinstance(event, dict) and "Records" not in event and "detail-type" in event:
        detail = _session_event_detail(event)
        if detail is not None:
            session_messages.append((None, detail))
    for record in records:
        detail = _session_event_detail(record)
        if detail is not None:
            session_messages.append((record, detail))
    deferred_session_launch = any(_is_session_descriptor(_deferred_descriptor(record)) for record in records)
    session_rows = []
    if session_messages or deferred_session_launch:
        try:
            session_rows = _list_fileupload_triggers(ust.TRIGGER_TYPE_UPLOAD_SESSION)
        except Exception as e:
            logger.exception(f"Could not enumerate uploadSession triggers; failing the batch: {e}")
            raise

    if not trigger_rows and not session_messages and not deferred_session_launch:
        logger.info("No fileUpload triggers configured; nothing to dispatch")
        return success(body={"message": "No fileUpload triggers configured", "workflowsLaunched": 0})

    unreadable = UnreadableMessages(UNREADABLE_CONSUMER, logger)
    try:
        total_launched = 0
        files_seen = 0
        failures = []
        # Deferred launches (a rate-limited launch sent back to this queue) carry their own descriptor and
        # no uploaded object; they run first, each isolated, and a failure retries just that message.
        deferred_seen = 0
        for record in records:
            descriptor = _deferred_descriptor(record)
            if descriptor is None:
                continue
            deferred_seen += 1
            try:
                total_launched += _replay_deferred_launch(descriptor, trigger_rows, session_rows)
            except Exception as e:
                identifier = batch_item_identifier(record)
                logger.exception(f"Error running a deferred launch (message {identifier or 'unidentified'}): {e}")
                if not identifier:
                    raise
                failures.append({"itemIdentifier": identifier})
        # An upload session that ended COMPLETED fires its uploadSession triggers once, behind a claim per launch;
        # a failure retries just that message, and the launches it already claimed are not repeated.
        for message_record, detail in session_messages:
            try:
                launched, retry = _dispatch_upload_session(detail, session_rows)
                total_launched += launched
                if retry:
                    raise RuntimeError("an upload session launch failed; the message is retried")
            except Exception as e:
                identifier = batch_item_identifier(message_record) if message_record else ""
                logger.exception(f"Error dispatching an upload session event (message {identifier or 'unidentified'}): {e}")
                if not identifier:
                    raise
                failures.append({"itemIdentifier": identifier})
                _counters.add(dm.MESSAGES_RETRIED)
        for message_record, objects in _uploaded_objects_by_message(event):
            if not objects and message_record is not None and not _is_refused_envelope(message_record):
                # A body this function cannot read: logged once with its shape and counted.
                unreadable.note("SQS body", message_record.get("body") if isinstance(message_record, dict)
                                else message_record)
            # Every file of a message is resolved before any of its workflows launch, so a message
            # retried because one registration could not be read launches nothing twice.
            pending = []
            try:
                for bucket_name, raw_key, version_id, binding, registration_bucket_id in objects:
                    files_seen += 1
                    _counters.add(dm.FILES_SEEN)
                    s3_key = urllib.parse.unquote_plus(raw_key)
                    if _should_skip_key(s3_key):
                        continue
                    # Per-file isolation: an unexpected failure resolving one file must not drop
                    # trigger dispatch for the rest of the batch (best-effort contract).
                    try:
                        resolved = _resolve_asset_relative_key(bucket_name, s3_key, version_id, binding,
                                                               registration_bucket_id)
                    except RegistrationUnavailableError:
                        raise
                    except Exception as e:
                        if is_retryable_read_error(e):
                            raise AttributionReadUnavailableError(f"{s3_key}: {e}") from e
                        logger.exception(f"Error resolving {s3_key} for fileUpload triggers (continuing): {e}")
                        continue
                    if resolved:
                        _counters.add(dm.FILES_RESOLVED)
                        pending.append((s3_key, version_id, resolved))
            except (RegistrationUnavailableError, AttributionReadUnavailableError) as e:
                identifier = batch_item_identifier(message_record) if message_record else ""
                if not identifier:
                    raise
                unread = ("a bucket registration" if isinstance(e, RegistrationUnavailableError)
                          else "what a file's attribution depends on")
                logger.warning(f"fileUpload dispatch could not read {unread} ({e}); message {identifier} is retried")
                failures.append({"itemIdentifier": identifier})
                _counters.add(dm.MESSAGES_RETRIED)
                continue
            for s3_key, version_id, resolved in pending:
                try:
                    total_launched += _launch_matching_triggers(trigger_rows, resolved, version_id)
                except Exception as e:
                    logger.exception(f"Error dispatching triggers for {s3_key} (continuing): {e}")
                    _counters.add(dm.FILES_DISPATCH_FAILED)

        if files_seen == 0 and not deferred_seen and not session_messages:
            # An event carrying no recognizable object means the producer-side envelope no longer
            # matches what this dispatcher enumerates; triggers silently stop firing otherwise.
            logger.warning("fileUpload dispatch found no recognizable uploaded object in the event")
        logger.info(f"fileUpload dispatch: {files_seen} file(s), {total_launched} workflow(s) launched "
                    f"({_counters.summary()})")
        unreadable.report()
        return with_batch_item_failures(
            success(body={"message": "File-upload triggers dispatched",
                          "filesProcessed": files_seen, "workflowsLaunched": total_launched}),
            event, failures)
    except Exception as e:
        logger.exception(f"Internal error in workflow trigger dispatch; failing the batch: {e}")
        unreadable.report()
        raise
    finally:
        # Written whether the batch completed or raised, so a failing invocation still reports what it
        # decided before it failed.
        dm.emit_dispatch_metrics(_counters)
