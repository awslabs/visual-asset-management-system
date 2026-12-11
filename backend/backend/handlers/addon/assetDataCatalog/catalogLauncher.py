# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Catalog launcher: one execution of the system catalog workflow per launch message.

This is the Asset Data Catalog add-on's system-pipeline launcher (the holder the core "Trust boundary" line
of backend/CLAUDE.md points to). The file subscriber, the asset reconciler, the reconcile sweep and the
reprocess route enqueue one v1 message per catalog run (``catalogLaunch.CatalogLaunchMessageModel``); each
becomes one synchronous executeWorkflowV2 cross-call, marked as a system-pipeline launch under the
``System-AssetDataCatalog`` trigger value. The workflow, pipeline and template ids, the conflict policy per
span, the required asset capabilities and the slot count come only from this function's environment.

The answer decides what happens to the message (``catalogLaunch.classify_execute_response``):

- launched: done.
- conflict (a held lock): the policy of the message's span. ``drop`` ends it; ``defer`` sends it to the
  launch queue again with a delay of 30 s doubling (30, 60, 120, 240, 480), at most MAX_DEFERS times, then
  to the dead-letter queue with reason ``deferLimit``.
- rejected (an answer given before any run starts, or a disconnected bucket): dropped. No retry clears it;
  the reconcile sweep catalogs the asset after an administrator reconnects the bucket.
- wait (every concurrency slot held): sent again with a delay of 30 s doubling to 900 s and the original
  deleted, so waiting never counts toward the queue's receive limit; past MAX_SLOT_WAITS a batch item
  failure moves it to the dead-letter queue.
- retry (a throttle, a 5xx, a 403 or 404, an unknown answer, an invocation fault): a batch item failure, so
  SQS redelivers it and, after three receives, dead-letters it. An alarm on the DLQ (`assetDataCatalogLauncherDLQ`) reports it.

An invalid message goes to the dead-letter queue with reason ``invalidMessage`` and is never invoked. The
execute Invoke is not idempotent, so the client delivers one attempt (``invoke_config``); only a connection
that failed before delivery is repeated (``common/workflows/executeWorkflowInvoke.py``).

Each record is audited as ``assetDataCatalogLaunch`` with ``details.result``. Logs carry ids and counts only.
"""

import json
import os
from typing import Any, Dict, List, Optional

import boto3
from aws_lambda_powertools.utilities.typing import LambdaContext
from botocore.config import Config

from common.batchItemFailures import (
    all_batch_item_failures,
    batch_item_identifier,
    with_batch_item_failures,
)
from common.resourceNames import ResourceKeys, get_table_name
from common.workflows import executeWorkflowInvoke as ewi
from customLogging.auditLogging import audited_handler, current_audit_context, log_action
from customLogging.logger import safeLogger
from models.common import APIGatewayProxyResponseV2, internal_error, success

from . import catalogLaunch as cl

retry_config = Config(retries={"max_attempts": 5, "mode": "adaptive"})
# The executeWorkflowV2 Invoke is synchronous and NOT idempotent: botocore's retries would also repeat a
# read timeout, which follows a delivered call, and launch a duplicate execution. This client delivers one
# Invoke per attempt and waits out the callee's full 15-minute runtime. The retrying config stays on the
# SQS and DynamoDB clients.
invoke_config = Config(retries={"total_max_attempts": 1}, read_timeout=900, connect_timeout=60)

dynamodb = boto3.resource("dynamodb", config=retry_config)
lambda_client = boto3.client("lambda", config=invoke_config)
sqs_client = boto3.client("sqs", config=retry_config)
logger = safeLogger(service_name="CatalogLauncher")

AUDIT_ACTION = "assetDataCatalogLaunch"
RESULT_LAUNCHED = "launched"
RESULT_DEFERRED = "deferred"
RESULT_WAITED = "waited"
RESULT_DROPPED = "dropped"
RESULT_REJECTED = "rejected"
RESULT_DEAD_LETTERED = "deadLettered"
RESULT_RETRIED = "retried"
_FAILED_RESULTS = frozenset({RESULT_DEAD_LETTERED, RESULT_RETRIED})

try:
    execute_workflow_v2_function = os.environ["EXECUTE_WORKFLOW_V2_LAMBDA_FUNCTION_NAME"]
    workflow_id = os.environ["LAUNCHER_WORKFLOW_ID"]
    workflow_database_id = os.environ["LAUNCHER_WORKFLOW_DATABASE_ID"]
    pipeline_id = os.environ["LAUNCHER_PIPELINE_ID"]
    template_id = os.environ["LAUNCHER_TEMPLATE_ID"]
    conflict_policy_file_version = os.environ["LAUNCHER_CONFLICT_POLICY_FILE_VERSION"]
    conflict_policy_whole_asset = os.environ["LAUNCHER_CONFLICT_POLICY_WHOLE_ASSET"]
    required_asset_capabilities = [c for c in os.environ["LAUNCHER_REQUIRED_ASSET_CAPABILITIES"].split(",") if c]
    slot_count = int(os.environ["LAUNCHER_SLOT_COUNT"])
    launch_queue_url = os.environ["LAUNCHER_QUEUE_URL"]
    dlq_url = os.environ["LAUNCHER_DLQ_URL"]
    if {conflict_policy_file_version, conflict_policy_whole_asset} - {cl.CONFLICT_POLICY_DROP,
                                                                     cl.CONFLICT_POLICY_DEFER}:
        raise ValueError("a launcher conflict policy must be drop or defer")
    # Only a launcher that requires a capability reads the asset table.
    asset_table = (dynamodb.Table(get_table_name(ResourceKeys.ASSET_STORAGE_TABLE))
                   if required_asset_capabilities else None)
except Exception:
    logger.exception("Failed loading environment variables or resolving resource names")
    raise


def _send_to_dlq(body: str, reason: str) -> None:
    sqs_client.send_message(QueueUrl=dlq_url, MessageBody=body,
                            MessageAttributes={"reason": {"DataType": "String", "StringValue": reason}})


def _asset_has_required_capabilities(message: cl.CatalogLaunchMessageModel) -> bool:
    """Whether the live asset row exists and carries every required capability.

    The read is strongly consistent: a launch is sent right after the row that adds the capability or the
    asset is written, and an eventually consistent miss would drop the message for good. After a consistent
    read a missing row means the asset is gone (an archived asset lives under ``{databaseId}#deleted``, so it
    has no row here), and a row whose ``status`` is ``archived`` is treated the same; both end the message. A
    failed read raises, so the message is redelivered. The pipeline's own fail-fast stays authoritative."""
    if not required_asset_capabilities:
        return True
    item = asset_table.get_item(
        Key={"databaseId": message.databaseId, "assetId": message.assetId}, ConsistentRead=True).get("Item")
    if not item or item.get("status") == "archived":
        return False
    return set(required_asset_capabilities) <= set(item.get("assetCapabilities") or [])


def _policy_for(message: cl.CatalogLaunchMessageModel) -> str:
    whole_asset = message.relativeFileKey == "/"
    return conflict_policy_whole_asset if whole_asset else conflict_policy_file_version


def _send_again(message: cl.CatalogLaunchMessageModel, delay: int) -> None:
    sqs_client.send_message(QueueUrl=launch_queue_url, MessageBody=json.dumps(message.dict()),
                            DelaySeconds=delay)


def _act_on(response_class: str, message: cl.CatalogLaunchMessageModel, body: str) -> str:
    if response_class == cl.RESPONSE_LAUNCHED:
        return RESULT_LAUNCHED
    if response_class == cl.RESPONSE_REJECTED:
        return RESULT_REJECTED
    if response_class == cl.RESPONSE_CONFLICT:
        if _policy_for(message) != cl.CONFLICT_POLICY_DEFER:
            return RESULT_DROPPED
        deferred = cl.next_defer(message)
        if deferred is None:
            _send_to_dlq(body, cl.DLQ_REASON_DEFER_LIMIT)
            return RESULT_DEAD_LETTERED
        delay, again = deferred
        _send_again(again, delay)
        return RESULT_DEFERRED
    if response_class == cl.RESPONSE_WAIT:
        waited = cl.next_slot_wait(message)
        if waited is None:
            return RESULT_RETRIED  # a batch item failure: after the queue's receives it reaches the DLQ
        delay, again = waited
        _send_again(again, delay)
        return RESULT_WAITED
    return RESULT_RETRIED


def _launch(message: cl.CatalogLaunchMessageModel, body: str) -> str:
    if not _asset_has_required_capabilities(message):
        return RESULT_DROPPED
    event = cl.build_execute_event(
        message, workflow_database_id=workflow_database_id, workflow_id=workflow_id,
        pipeline_id=pipeline_id, template_id=template_id, slot_count=slot_count)
    response = ewi.invoke_execute_workflow(
        lambda_client, execute_workflow_v2_function, json.dumps(event).encode("utf-8"), logger)
    if response.get("FunctionError"):
        logger.warning("executeWorkflow invocation faulted")
        return RESULT_RETRIED
    payload = json.loads(response["Payload"].read().decode("utf-8"))
    response_class = cl.classify_execute_response(payload)
    if response_class == cl.RESPONSE_RETRY:
        logger.warning(f"executeWorkflow answered {payload.get('statusCode')}; leaving it to redelivery")
    return _act_on(response_class, message, body)


def _record_audit(message: Optional[cl.CatalogLaunchMessageModel], result: str) -> None:
    ctx = current_audit_context()
    if ctx is None:
        return
    failed = result in _FAILED_RESULTS
    details = {"result": result}
    if message is not None:
        details["reason"] = message.reason
    log_action(ctx.event, AUDIT_ACTION, outcome="failed" if failed else "success",
               reason="internal" if failed else None,
               database_id=message.databaseId if message else None,
               asset_id=message.assetId if message else None,
               file_path=message.relativeFileKey if message else None, details=details)


def _process(record: Dict[str, Any]) -> str:
    """The result of one record; raises only for a record that must be reported as a batch item failure."""
    body = record.get("body")
    try:
        message = cl.parse_launch_message(body)
    except cl.InvalidLaunchMessage as error:
        logger.warning(f"Invalid catalog launch message: {error}")
        _send_to_dlq(body if isinstance(body, str) else json.dumps(body), cl.DLQ_REASON_INVALID_MESSAGE)
        _record_audit(None, RESULT_DEAD_LETTERED)
        return RESULT_DEAD_LETTERED
    try:
        outcome = _launch(message, body)
    except Exception as error:
        logger.warning(f"Catalog launch for run {message.runId} chunk {message.chunk} failed "
                       f"({type(error).__name__}); leaving it to redelivery")
        _record_audit(message, RESULT_RETRIED)
        raise
    logger.info(f"Catalog launch run {message.runId} chunk {message.chunk} reason {message.reason}: {outcome}")
    _record_audit(message, outcome)
    return outcome


@audited_handler
def lambda_handler(event, context: LambdaContext) -> APIGatewayProxyResponseV2:
    try:
        records: Optional[List[Dict[str, Any]]] = event.get("Records") if isinstance(event, dict) else None
        if records is None:
            return success(body={"message": "No records"})
        counts: Dict[str, int] = {}
        failures: List[Dict[str, str]] = []
        for record in records:
            try:
                result = _process(record)
                counts[result] = counts.get(result, 0) + 1
                if result == RESULT_RETRIED:
                    raise RuntimeError("retry")
            except Exception:
                identifier = batch_item_identifier(record)
                if identifier:
                    failures.append({"itemIdentifier": identifier})
        return with_batch_item_failures(
            success(body={"message": "Catalog launches processed", "results": counts}), event, failures)
    except Exception as error:
        logger.exception(f"Internal error in the catalog launcher: {type(error).__name__}")
        return with_batch_item_failures(internal_error(), event, all_batch_item_failures(event))
