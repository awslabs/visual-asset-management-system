# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Catalog launch message, execute event and response classification (pure; no client, no logger).

The Asset Data Catalog's launcher (``catalogLauncher.py``) takes one SQS message per catalog run and makes
one marked system-pipeline cross-call of executeWorkflowV2 (``common/workflows/systemPipelines.py``, #1135):
``SYSTEM_USER`` plus the ``vamsSystemPipeline`` source, and a top-level ``systemExecution`` object naming the
``System-AssetDataCatalog`` trigger value, a small launch context and the concurrency slot request. The body
is an ordinary ``manual`` request whose ``executionGroupId`` is ``ana-{sha1(runId)[:16]}``.

This module holds everything about that exchange that needs no AWS call: the v1 message model, the event
builders, the answer classification and the defer and slot-wait schedules. The workflow, pipeline and
template ids, the conflict policy and the slot count come from the launcher's environment, never from a
message.
"""

import hashlib
import json
import random
from typing import Any, Dict, List, Optional, Tuple

from aws_lambda_powertools.utilities.parser import BaseModel, validator
from pydantic import Field, StrictInt, StrictStr, conint

from common.bucketRegistrations import BUCKET_NOT_CONNECTED_MESSAGE
from common.validators import id_pattern, validate_asset_id
from common.workflows import executionLocks as el
from common.workflows import systemPipelines as sp

# The system trigger value every catalog run is recorded under. Not passed through the environment.
ASSET_DATA_CATALOG_SYSTEM_TRIGGER = "System-AssetDataCatalog"
SYSTEM_LAUNCH_SCHEMA_VERSION = 1
# The launch reasons, in a fixed order. A literal tuple: the pipeline's tests read it with
# ast.literal_eval.
LAUNCH_REASONS = ("upload", "coalesced", "schemaChange", "catalogEdit", "capabilityEnabled", "reprocess",
                  "reconcile")

RESPONSE_LAUNCHED, RESPONSE_CONFLICT, RESPONSE_REJECTED, RESPONSE_WAIT, RESPONSE_RETRY = (
    "launched", "conflict", "rejected", "wait", "retry")

# Defers of a whole-asset launch that met a held lock: 30, 60, then 120 s (each jittered to between half and all of
# it), at most MAX_DEFERS times (about 17 minutes in all), then the DLQ (it was 30 s doubling to 480 s,
# five times).
MAX_DEFERS = 10
# Waits for a free slot or for the asset's run in flight: the same jittered 30, 60, then 120 s. Past MAX_SLOT_WAITS
# (at most 6 hours, the catalog's claim lifetime) the launch goes to the DLQ with reason ``slotWaitLimit`` (was 30 s
# doubling to 900 s, 2000 times, then a batch item failure).
MAX_SLOT_WAITS = 180
DLQ_REASON_INVALID_MESSAGE = "invalidMessage"
DLQ_REASON_DEFER_LIMIT = "deferLimit"
DLQ_REASON_SLOT_WAIT_LIMIT = "slotWaitLimit"
DLQ_REASON_RECEIVE_LIMIT = "receiveLimit"
DLQ_REASON_RECURSION_REFUSED = "recursionRefused"
CONFLICT_POLICY_DROP = "drop"
CONFLICT_POLICY_DEFER = "defer"

# A mirror of models.common.ERROR_CODE_EXECUTION_LOCK_CONFLICT (so this module imports no models.* name),
# tied to it by a test.
ERROR_CODE_EXECUTION_LOCK_CONFLICT = "EXECUTION_LOCK_CONFLICT"

_DELAY_FIRST_SECONDS = 30
_DELAY_MAX_SECONDS = 120

# The 400 answers executeWorkflow gives only BEFORE start_execution, so no run exists for them and no retry
# changes them: the zip service's list (handlers/assets/zipDownloadService.py) plus the two fixed early
# refusals a catalog launch can meet, pinned to executeWorkflow.py by
# tests/handlers/addon/assetDataCatalog/test_catalog_launch_answers.py. The two validation envelopes arrive
# as {"message": {"executionValidationErrors": [...]}} (a dict under `message`), never at the top of the
# body. Every other 4xx text (some are built at run time, and the exception mapping can also give a 400
# after a run started) is retried, never dropped.
PRE_START_REFUSAL_MESSAGES = frozenset({
    sp.SYSTEM_EXECUTION_INVALID_MESSAGE,
    "Workflow is archived and cannot be executed.",
    "Workflow is disabled and cannot be executed.",
    "Workflow has no deployed state machine.",
    "Workflow has no pipelines to execute.",
    "A referenced pipeline could not be found.",
    ("A referenced pipeline uses the DeadlineCloud execution type, which is not enabled for this "
     "deployment."),
    "The output asset bucket is invalid.",
    ("Workflow's deployed state machine is out of sync with its record. Update the workflow "
     "to redeploy its state machine before executing it."),
    el.LOCK_CONFLICT_MESSAGE,
    *el.LOCK_CONFLICT_MESSAGE_BY_SCOPE.values(),
})
PRE_START_REFUSAL_ENVELOPES = ("executionValidationErrors", "templateResolutionErrors")

_LOCK_CONFLICT_MESSAGES = frozenset({el.LOCK_CONFLICT_MESSAGE, *el.LOCK_CONFLICT_MESSAGE_BY_SCOPE.values()})


class InvalidLaunchMessage(ValueError):
    """The SQS body is not a valid v1 catalog launch message."""


# An S3 object key and a version id are at most 1,024 bytes; the message holds neither longer.
_MAX_KEY_LENGTH = 1024
# A strict (no bool, no string) integer of at least 0.
_NonNegativeInt = conint(strict=True, ge=0)


class CatalogLaunchMessageModel(BaseModel, extra='forbid'):
    """Message v1. Strict: an unknown key, a coerced number (``true``, ``"1"``) or an out-of-range text is
    invalid and goes to the DLQ. It has no ``triggerType`` field and no workflow, pipeline, template
    or conflict field: those come only from the launcher's environment, so a message that names one is
    refused, never ignored."""
    schemaVersion: StrictInt
    databaseId: StrictStr = Field(..., regex=id_pattern)
    assetId: StrictStr  # the asset id rule of the API (validate_asset_id), not the database id pattern
    relativeFileKey: StrictStr = Field(..., min_length=1, max_length=_MAX_KEY_LENGTH)  # "/" is the whole asset
    versionId: StrictStr = Field("", max_length=_MAX_KEY_LENGTH)
    runId: StrictStr = Field(..., regex=r"^[-_a-zA-Z0-9]{1,64}\Z")
    chunk: _NonNegativeInt = 0
    deferCount: _NonNegativeInt = 0
    slotWaits: _NonNegativeInt = 0
    reason: StrictStr

    @validator("schemaVersion")
    def _version_is_one(cls, value):
        if value != SYSTEM_LAUNCH_SCHEMA_VERSION:
            raise ValueError("unsupported schemaVersion")
        return value

    @validator("assetId")
    def _asset_id_is_valid(cls, value):
        # Asset ids follow the API's asset rule (up to 255 characters; spaces, dots, commas and apostrophes
        # allowed; bucket sync names new assets under it), which is broader than the database id pattern.
        valid, _message = validate_asset_id("assetId", value)
        if not valid:
            raise ValueError("assetId is invalid")
        return value

    @validator("relativeFileKey")
    def _key_starts_with_slash(cls, value):
        if not value.startswith("/"):
            raise ValueError("relativeFileKey must start with /")
        if len(value.encode("utf-8")) > _MAX_KEY_LENGTH:
            raise ValueError("relativeFileKey is longer than an S3 key can be")
        return value

    @validator("versionId")
    def _version_fits(cls, value):
        if len(value.encode("utf-8")) > _MAX_KEY_LENGTH:
            raise ValueError("versionId is longer than an S3 version id can be")
        return value

    @validator("reason")
    def _reason_is_known(cls, value):
        if value not in LAUNCH_REASONS:
            raise ValueError("unknown reason")
        return value


def parse_launch_message(body: str) -> CatalogLaunchMessageModel:
    """The v1 message in an SQS body; anything else raises InvalidLaunchMessage."""
    try:
        data = json.loads(body)
    except (TypeError, ValueError) as error:
        raise InvalidLaunchMessage("launch message is not JSON") from error
    if not isinstance(data, dict):
        raise InvalidLaunchMessage("launch message is not a JSON object")
    try:
        return CatalogLaunchMessageModel(**data)
    except Exception as error:  # a pydantic ValidationError; only its type is kept, never its text
        raise InvalidLaunchMessage(f"launch message is invalid ({type(error).__name__})") from error


def compose_execution_group_id(run_id: str) -> str:
    """``ana-`` plus 16 hex characters of the run id's SHA-1: always within the execution group id rule."""
    return "ana-" + hashlib.sha1(run_id.encode("utf-8")).hexdigest()[:16]  # nosec B324 - an id, not a secret


def slot_request(count: int, candidates: Optional[List[int]] = None) -> Dict[str, Any]:
    """The ``concurrencySlots`` object. ``candidates`` are the slot indexes the launcher read as free (throughput
    item 4); at most 16 distinct indexes below ``count`` are sent. Without them, above the candidate limit execute
    tries only the first 16 slots, so 16 distinct random candidates are sent and every slot can be claimed."""
    if candidates:
        chosen = sorted({int(i) for i in candidates if 0 <= int(i) < count})[:sp.MAX_CONCURRENCY_SLOT_CANDIDATES]
        if chosen:
            return {"count": count, "candidates": chosen}
    if count <= sp.MAX_CONCURRENCY_SLOT_CANDIDATES:
        return {"count": count}
    return {"count": count,
            "candidates": sorted(random.sample(range(count), sp.MAX_CONCURRENCY_SLOT_CANDIDATES))}  # nosec B311


def _execute_body(message: CatalogLaunchMessageModel, pipeline_id: str, template_id: str) -> Dict[str, Any]:
    return {
        "inputFiles": [{"databaseId": message.databaseId, "assetId": message.assetId,
                        "relativeFileKey": message.relativeFileKey, "versionId": message.versionId}],
        "outputAssetId": message.assetId,
        "outputDatabaseId": message.databaseId,
        "triggerType": "manual",
        "executionGroupId": compose_execution_group_id(message.runId),
        "pipelineExecutionParameters": {pipeline_id: {"templateId": template_id}},
    }


def build_execute_event(message: CatalogLaunchMessageModel, *, workflow_database_id: str, workflow_id: str,
                        pipeline_id: str, template_id: str, slot_count: int,
                        slot_candidates: Optional[List[int]] = None) -> Dict[str, Any]:
    """The executeWorkflowV2 cross-call: a marked system-pipeline launch. The body carries no
    conflict field, reuse hint or template tags."""
    return {
        "requestContext": {"http": {"method": "POST",
                                    "path": f"/workflows/{workflow_database_id}/{workflow_id}/execute"}},
        "pathParameters": {"workflowDatabaseId": workflow_database_id, "workflowId": workflow_id},
        "queryStringParameters": {},
        "body": json.dumps(_execute_body(message, pipeline_id, template_id)),
        "lambdaCrossCall": {"userName": sp.SYSTEM_PIPELINE_USER_NAME,
                            "source": sp.SYSTEM_PIPELINE_SOURCE_MARKER},
        sp.SYSTEM_EXECUTION_EVENT_KEY: {
            "triggerType": ASSET_DATA_CATALOG_SYSTEM_TRIGGER,
            "context": {"v": 1, "reason": message.reason, "runId": message.runId, "chunk": message.chunk},
            sp.SYSTEM_EXECUTION_SLOTS_KEY: slot_request(slot_count, slot_candidates),
        },
    }


def _decode_body(payload: Any) -> Dict[str, Any]:
    """The answer's body as a dict: a dict as given, a JSON object in a string, anything else {}."""
    body = payload.get("body") if isinstance(payload, dict) else None
    if isinstance(body, dict):
        return body
    if isinstance(body, str):
        try:
            decoded = json.loads(body)
        except (ValueError, RecursionError):
            return {}
        return decoded if isinstance(decoded, dict) else {}
    return {}


# Error codes of the workflow execution queue (common/workflows/executionQueue.py QUEUE_FULL_ERROR_CODE and
# QUEUE_BUSY_ERROR_CODE); the catalog module does not import that module, so the strings are named here.
WORKFLOW_QUEUE_WAIT_CODES = frozenset({"WORKFLOW_EXECUTION_QUEUE_FULL", "WORKFLOW_EXECUTION_QUEUE_BUSY"})


def classify_execute_response(payload: Any) -> str:
    """One of the five RESPONSE_* values for an executeWorkflowV2 answer. It never raises, whatever the shape.

    "rejected" is read only from an answer given before a run starts, so nothing that can follow a started
    run is dropped. A 409 whose message is BUCKET_NOT_CONNECTED_MESSAGE is rejected (no retry connects a
    bucket; the reconcile sweep catalogs the asset after a reconnect); every other 409 is retry. An unknown
    shape, status or text is retry."""
    status = payload.get("statusCode") if isinstance(payload, dict) else None
    if isinstance(status, bool) or not isinstance(status, int):
        return RESPONSE_RETRY
    body = _decode_body(payload)
    message = body.get("message")
    # `message` is text for most answers and a dict for the two validation envelopes; only text is compared
    # with the known texts, so a dict (unhashable) or a list is never looked up in a set.
    text = message if isinstance(message, str) else ""
    envelope = isinstance(message, dict) and any(key in message for key in PRE_START_REFUSAL_ENVELOPES)
    if status == 200:
        return RESPONSE_LAUNCHED
    if status == 400:
        if body.get("code") == ERROR_CODE_EXECUTION_LOCK_CONFLICT or text in _LOCK_CONFLICT_MESSAGES:
            return RESPONSE_CONFLICT
        if text in PRE_START_REFUSAL_MESSAGES or envelope:
            return RESPONSE_REJECTED
        return RESPONSE_RETRY
    if status == 409 and text == BUCKET_NOT_CONNECTED_MESSAGE:
        return RESPONSE_REJECTED
    if status == 429 and text == el.SYSTEM_SLOTS_BUSY_MESSAGE:
        return RESPONSE_WAIT
    # The workflow execution queue's own answers (its lane is full: 429; it is busy with contention: 503) are a
    # wait as well, so a backlog against a full queue spends the jittered wait budget, not the receive budget.
    # They are matched on the answer's code, which every one of them carries.
    code = body.get("code")
    if status in (429, 503) and isinstance(code, str) and code in WORKFLOW_QUEUE_WAIT_CODES:
        return RESPONSE_WAIT
    return RESPONSE_RETRY


def backoff_delay(attempt: int) -> int:
    """The delay before attempt ``attempt + 1`` of a wait or a defer: 30 s doubling to at most 120 s, then a random
    point between half of it and all of it (jitter), so launches that waited together do not return together."""
    ceiling = min(_DELAY_MAX_SECONDS, _DELAY_FIRST_SECONDS * 2 ** min(max(0, attempt), 4))
    return int(random.uniform(ceiling / 2, ceiling))  # nosec B311 - spreading retries, not a secret


def next_defer(message: CatalogLaunchMessageModel) -> Optional[Tuple[int, CatalogLaunchMessageModel]]:
    """The jittered delay (``backoff_delay``) and the message with ``deferCount + 1``, or None past MAX_DEFERS."""
    if message.deferCount >= MAX_DEFERS:
        return None
    return backoff_delay(message.deferCount), message.copy(update={"deferCount": message.deferCount + 1})


def next_slot_wait(message: CatalogLaunchMessageModel) -> Optional[Tuple[int, CatalogLaunchMessageModel]]:
    """The jittered delay (``backoff_delay``) and the message with ``slotWaits + 1``, or None past MAX_SLOT_WAITS.
    It reads no queue depth, so the launcher's role needs no sqs:GetQueueAttributes."""
    if message.slotWaits >= MAX_SLOT_WAITS:
        return None
    return backoff_delay(message.slotWaits), message.copy(update={"slotWaits": message.slotWaits + 1})


def build_abort_event(workflow_execution_id: str) -> Dict[str, Any]:
    """The SYSTEM_USER abort of one execution, for the execution service function (the ``service`` route
    set). Never carries ``groupId``, so a group abort is not reached through it."""
    return {
        "requestContext": {"http": {"method": "DELETE",
                                    "path": f"/workflows/executions/{workflow_execution_id}"}},
        "pathParameters": {"executionId": workflow_execution_id},
        "queryStringParameters": {},
        "lambdaCrossCall": {"userName": sp.SYSTEM_PIPELINE_USER_NAME},
    }


def build_execution_details_event(workflow_execution_id: str) -> Dict[str, Any]:
    """The SYSTEM_USER details read of one execution, for the execution details function (the ``details``
    route set). The read runs lazy status reconciliation."""
    return {
        "requestContext": {"http": {"method": "GET",
                                    "path": f"/workflows/executions/{workflow_execution_id}/details"}},
        "pathParameters": {"executionId": workflow_execution_id},
        "queryStringParameters": {},
        "lambdaCrossCall": {"userName": sp.SYSTEM_PIPELINE_USER_NAME},
    }
