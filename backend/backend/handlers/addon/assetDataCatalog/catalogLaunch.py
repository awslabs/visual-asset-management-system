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
from typing import Any, Dict, Optional, Tuple

from aws_lambda_powertools.utilities.parser import BaseModel, validator
from pydantic import Field

from common.bucketRegistrations import BUCKET_NOT_CONNECTED_MESSAGE
from common.workflows import executionLocks as el
from common.workflows import systemPipelines as sp

# The system trigger value every catalog run is recorded under (L-3). Not passed through the environment.
ASSET_DATA_CATALOG_SYSTEM_TRIGGER = "System-AssetDataCatalog"
SYSTEM_LAUNCH_SCHEMA_VERSION = 1
# The launch reasons, in the order of the spec's table. A literal tuple: the pipeline's tests read it with
# ast.literal_eval.
LAUNCH_REASONS = ("upload", "coalesced", "schemaChange", "catalogEdit", "capabilityEnabled", "reprocess",
                  "reconcile")

RESPONSE_LAUNCHED, RESPONSE_CONFLICT, RESPONSE_REJECTED, RESPONSE_WAIT, RESPONSE_RETRY = (
    "launched", "conflict", "rejected", "wait", "retry")

# Defers of a whole-asset launch that met a held lock: 30, 60, 120, 240 and 480 s, then the DLQ.
MAX_DEFERS = 5
# Waits for a free slot. Past it the message is reported as a failure and reaches the DLQ.
MAX_SLOT_WAITS = 2000
DLQ_REASON_INVALID_MESSAGE = "invalidMessage"
DLQ_REASON_DEFER_LIMIT = "deferLimit"
CONFLICT_POLICY_DROP = "drop"
CONFLICT_POLICY_DEFER = "defer"

# A mirror of models.common.ERROR_CODE_EXECUTION_LOCK_CONFLICT (so this module imports no models.* name),
# tied to it by a test.
ERROR_CODE_EXECUTION_LOCK_CONFLICT = "EXECUTION_LOCK_CONFLICT"

_DELAY_FIRST_SECONDS = 30
_DELAY_MAX_SECONDS = 900

# The 4xx answers executeWorkflow gives only BEFORE start_execution, so no run exists for them: the same
# list as the zip service's (handlers/assets/zipDownloadService.py), pinned to executeWorkflow.py by
# tests/handlers/addon/assetDataCatalog/test_catalog_launch_answers.py. Every other 4xx text can also come
# out of the handler's exception mapping after a run started, so it is retried, never dropped.
PRE_START_REFUSAL_MESSAGES = frozenset({
    sp.SYSTEM_EXECUTION_INVALID_MESSAGE,
    "Workflow is archived and cannot be executed.",
    "Workflow is disabled and cannot be executed.",
    "Workflow has no deployed state machine.",
    "Workflow has no pipelines to execute.",
    "A referenced pipeline could not be found.",
    ("Workflow's deployed state machine is out of sync with its record. Update the workflow "
     "to redeploy its state machine before executing it."),
    el.LOCK_CONFLICT_MESSAGE,
    *el.LOCK_CONFLICT_MESSAGE_BY_SCOPE.values(),
})
PRE_START_REFUSAL_ENVELOPES = ("executionValidationErrors", "templateResolutionErrors")

_LOCK_CONFLICT_MESSAGES = frozenset({el.LOCK_CONFLICT_MESSAGE, *el.LOCK_CONFLICT_MESSAGE_BY_SCOPE.values()})


class InvalidLaunchMessage(ValueError):
    """The SQS body is not a valid v1 catalog launch message."""


class CatalogLaunchMessageModel(BaseModel, extra='ignore'):
    """Message v1. It has no ``triggerType`` field (RC-26) and no workflow, pipeline, template or conflict
    field: those come only from the launcher's environment."""
    schemaVersion: int
    databaseId: str
    assetId: str
    relativeFileKey: str  # starts with "/"; "/" is the whole asset
    versionId: str = ""
    runId: str = Field(..., regex=r"^[-_a-zA-Z0-9]{1,64}$")
    chunk: int = Field(0, ge=0)
    deferCount: int = Field(0, ge=0)
    slotWaits: int = Field(0, ge=0)
    reason: str

    @validator("schemaVersion")
    def _version_is_one(cls, value):
        if value != SYSTEM_LAUNCH_SCHEMA_VERSION:
            raise ValueError("unsupported schemaVersion")
        return value

    @validator("relativeFileKey")
    def _key_starts_with_slash(cls, value):
        if not value.startswith("/"):
            raise ValueError("relativeFileKey must start with /")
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


def slot_request(count: int) -> Dict[str, Any]:
    """The ``concurrencySlots`` object. Above the candidate limit execute tries only the first 16 slots when
    none are named, so 16 distinct random candidates are sent and every slot can be claimed."""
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
                        pipeline_id: str, template_id: str, slot_count: int) -> Dict[str, Any]:
    """The executeWorkflowV2 cross-call: a marked system-pipeline launch (L-6, RC-28). The body carries no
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
            sp.SYSTEM_EXECUTION_SLOTS_KEY: slot_request(slot_count),
        },
    }


def _decode_body(payload: Dict[str, Any]) -> Dict[str, Any]:
    body = payload.get("body")
    if isinstance(body, dict):
        return body
    if isinstance(body, str):
        try:
            decoded = json.loads(body)
        except ValueError:
            return {}
        return decoded if isinstance(decoded, dict) else {}
    return {}


def classify_execute_response(payload: Dict[str, Any]) -> str:
    """One of the five RESPONSE_* values for an executeWorkflowV2 answer.

    "rejected" is read only from an answer given before a run starts, so nothing that can follow a started
    run is dropped. A 409 whose message is BUCKET_NOT_CONNECTED_MESSAGE is rejected (no retry connects a
    bucket; the reconcile sweep catalogs the asset after a reconnect); every other 409 is retry."""
    status = payload.get("statusCode") if isinstance(payload, dict) else None
    body = _decode_body(payload) if isinstance(payload, dict) else {}
    message = body.get("message")
    if status == 200:
        return RESPONSE_LAUNCHED
    if status == 400:
        if body.get("code") == ERROR_CODE_EXECUTION_LOCK_CONFLICT or message in _LOCK_CONFLICT_MESSAGES:
            return RESPONSE_CONFLICT
        if message in PRE_START_REFUSAL_MESSAGES or any(key in body for key in PRE_START_REFUSAL_ENVELOPES):
            return RESPONSE_REJECTED
        return RESPONSE_RETRY
    if status == 409 and message == BUCKET_NOT_CONNECTED_MESSAGE:
        return RESPONSE_REJECTED
    if status == 429 and message == el.SYSTEM_SLOTS_BUSY_MESSAGE:
        return RESPONSE_WAIT
    return RESPONSE_RETRY


def next_defer(message: CatalogLaunchMessageModel) -> Optional[Tuple[int, CatalogLaunchMessageModel]]:
    """The delay (30 s doubling, at most 900 s) and the message with ``deferCount + 1``, or None past
    MAX_DEFERS."""
    if message.deferCount >= MAX_DEFERS:
        return None
    delay = min(_DELAY_MAX_SECONDS, _DELAY_FIRST_SECONDS * 2 ** message.deferCount)
    return delay, message.copy(update={"deferCount": message.deferCount + 1})


def next_slot_wait(message: CatalogLaunchMessageModel) -> Optional[Tuple[int, CatalogLaunchMessageModel]]:
    """The delay (30 s doubling to 900 s) and the message with ``slotWaits + 1``, or None past
    MAX_SLOT_WAITS. It reads no queue depth, so the launcher's role needs no sqs:GetQueueAttributes."""
    if message.slotWaits >= MAX_SLOT_WAITS:
        return None
    delay = min(_DELAY_MAX_SECONDS, _DELAY_FIRST_SECONDS * 2 ** min(message.slotWaits, 5))
    return delay, message.copy(update={"slotWaits": message.slotWaits + 1})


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
