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

Before any executeWorkflow call the launcher reads two things itself:

- the asset's catalog-state ``ASSET`` record (``dataCatalogState.launch_gate``): a copy of a whole-asset launch whose
  run already started is dropped; a launch for an asset with another run active, or the asset's next run while its
  pending run is in flight, waits (at most one catalog run per asset holds a slot, so a busy asset cannot take the
  slots while others wait); the asset's next run is promoted to the pending run once the pending run is over.
- the workflow's concurrency slot rows (one consistent BatchGetItem on the execution locks table): with no slot free
  the launch waits without calling executeWorkflow; otherwise the free slots are sent as the candidates.

The answer decides what happens to the message (``catalogLaunch.classify_execute_response``):

- launched: done.
- conflict (a held lock): the policy of the message's span. ``drop`` ends it; ``defer`` sends it to the
  launch queue again with a jittered delay of 30, 60, then 120 s, at most MAX_DEFERS times, then to the
  dead-letter queue with reason ``deferLimit``.
- rejected (an answer given before any run starts, or a disconnected bucket): dropped. No retry clears it;
  the reconcile sweep catalogs the asset after an administrator reconnects the bucket.
- wait (every concurrency slot held, read here or answered): sent again with the same jittered delay and the
  original deleted, so waiting never counts toward the queue's receive limit; past MAX_SLOT_WAITS it goes to the
  dead-letter queue with reason ``slotWaitLimit``.
- retry (a throttle, a 5xx, a 403 or 404, an unknown answer, an invocation fault): a batch item failure, so
  SQS redelivers it and, after five receives, dead-letters it. An alarm on the DLQ (`assetDataCatalogLauncherDLQ`) reports it.

A launch the launcher gives up on (each DLQ reason above, and the last receive of a retried one) releases the asset's
waiting marker for that run and sets ``coverageCheckDue`` (``dataCatalogState.release_dead_lettered_launch``), so
later changes start a new run and the reconcile sweep's next pass launches whatever the lost run would have
catalogued.

An invalid message goes to the dead-letter queue with reason ``invalidMessage`` and is never invoked. The
execute Invoke is not idempotent, so the client delivers one attempt (``invoke_config``); only a connection
that failed before delivery is repeated (``common/workflows/executeWorkflowInvoke.py``).

Each record is audited as ``assetDataCatalogLaunch`` with ``details.result``. Logs carry ids and counts only.
"""

import json
import os
import random
import time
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
from common.workflows import executionLocks as el
from common.workflows import launchThrottle as lt
from customLogging.auditLogging import audited_handler, current_audit_context, log_action
from customLogging.logger import safeLogger
from models.common import APIGatewayProxyResponseV2, internal_error, success

from . import catalogLaunch as cl
from . import dataCatalogState as dcs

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
# The queue's maxReceiveCount (catalogLauncher-construct.ts QUEUE_MAX_RECEIVE_COUNT): the receive after which SQS
# moves a failed message to the DLQ.
QUEUE_MAX_RECEIVE_COUNT = 5
# BatchGetItem reads at most 100 keys; a larger slot count is sampled.
_MAX_SLOT_READS = 100
# A held slot row older than this may belong to a lost holder, which only executeWorkflow can take over (it reads the
# holder's record): such a slot is offered as a candidate when no slot reads as free.
SLOT_STRANDED_CHECK_SECONDS = 900

def _int_env(name: str) -> int:
    """A whole number from the environment; an absent or malformed value is 0 (unlimited)."""
    try:
        return max(0, int(os.environ.get(name, "") or 0))
    except ValueError:
        return 0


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
    state_table = dynamodb.Table(get_table_name(ResourceKeys.ASSET_DATA_CATALOG_STATE_STORAGE_TABLE))
    locks_table_name = get_table_name(ResourceKeys.WORKFLOW_EXECUTION_LOCKS_STORAGE_TABLE)
    # The workflow's launch limits (runs per minute; 0 or absent is unlimited), from the same deploy setting the
    # registration stores as the workflow's systemConfig.launchRate.
    launch_rate = lt.parse_launch_rate({lt.LAUNCH_RATE_KEY: {
        lt.PER_ASSET_FIELD: _int_env("LAUNCHER_LAUNCH_RATE_PER_ASSET"),
        lt.PER_WORKFLOW_FIELD: _int_env("LAUNCHER_LAUNCH_RATE_PER_WORKFLOW")}})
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


def _now_iso() -> str:
    return dcs.iso_at(time.time())


def _release(message: cl.CatalogLaunchMessageModel, mark_coverage: bool = True) -> None:
    """The launch will start no run: free the asset's waiting marker of this run, and with ``mark_coverage`` mark the
    asset for the sweep. A failure here is logged and does not change the message's fate (the sweep's resend and
    coverage checks are the backstop)."""
    try:
        dcs.release_launch_marker(state_table, message.databaseId, message.assetId, message.runId, _now_iso(),
                                  mark_coverage=mark_coverage)
    except Exception as error:  # noqa: BLE001
        logger.warning(f"Releasing the marker of a dead-lettered launch failed ({type(error).__name__})")


def _dead_letter(message: cl.CatalogLaunchMessageModel, body: str, reason: str) -> str:
    _send_to_dlq(body, reason)
    _release(message)
    return RESULT_DEAD_LETTERED


def _wait(message: cl.CatalogLaunchMessageModel, body: str) -> str:
    """Send the launch again after the jittered back-off, or past MAX_SLOT_WAITS to the DLQ."""
    waited = cl.next_slot_wait(message)
    if waited is None:
        return _dead_letter(message, body, cl.DLQ_REASON_SLOT_WAIT_LIMIT)
    delay, again = waited
    _send_again(again, delay)
    return RESULT_WAITED


def _slot_candidates() -> List[int]:
    """The slot indexes read as free (at most 16, in random order), or, when none is free, those whose row is older
    than SLOT_STRANDED_CHECK_SECONDS (executeWorkflow decides whether its holder is lost). Empty: every slot is held,
    and the launch waits without calling executeWorkflow. One consistent BatchGetItem; keys it
    left unprocessed are read as free, so a throttled read never stops launches."""
    indexes = list(range(slot_count)) if slot_count <= _MAX_SLOT_READS else random.sample(  # nosec B311
        range(slot_count), _MAX_SLOT_READS)
    keys = {el.system_slot_key(workflow_database_id, workflow_id, index): index for index in indexes}
    response = dynamodb.batch_get_item(RequestItems={locks_table_name: {
        "Keys": [{el.LOCK_KEY_ATTRIBUTE: key} for key in keys], "ConsistentRead": True}})
    rows = {item.get(el.LOCK_KEY_ATTRIBUTE): item for item in (response.get("Responses") or {}).get(
        locks_table_name, [])}
    unprocessed = {entry.get(el.LOCK_KEY_ATTRIBUTE) for entry in (
        (response.get("UnprocessedKeys") or {}).get(locks_table_name) or {}).get("Keys", [])}
    now = int(time.time())
    free = [index for key, index in keys.items() if key in unprocessed or el.slot_is_free(rows.get(key), now)]
    if not free:
        free = [index for key, index in keys.items()
                if (el.slot_acquired_epoch(rows.get(key)) or 0) <= now - SLOT_STRANDED_CHECK_SECONDS]
    random.shuffle(free)  # nosec B311
    return free[:cl.sp.MAX_CONCURRENCY_SLOT_CANDIDATES]


_limiter = None


def _launch_limiter() -> lt.LaunchRateLimiter:
    global _limiter
    if _limiter is None:
        _limiter = lt.LaunchRateLimiter(dynamodb.Table(locks_table_name))
    return _limiter


def _within_launch_rate(message: cl.CatalogLaunchMessageModel) -> bool:
    """Whether this launch fits the workflow's per-minute limits (``common/workflows/launchThrottle``). A
    launch over a limit waits like one with no free slot; one whose counter cannot be read goes ahead (a
    limit is never a reason to lose a launch)."""
    if not launch_rate.limited:
        return True
    try:
        decision = _launch_limiter().acquire(
            f"{workflow_database_id}:{workflow_id}", f"{message.databaseId}:{message.assetId}", launch_rate)
    except Exception as error:  # noqa: BLE001
        logger.warning(f"Could not check the launch rate ({type(error).__name__}); launching")
        return True
    if not decision.allowed:
        logger.info(f"Catalog launch run {message.runId} is over the {decision.scope} launch rate; it waits")
    return decision.allowed


def _asset_gate(message: cl.CatalogLaunchMessageModel) -> str:
    """``dataCatalogState.launch_gate`` on a consistent read of the asset's record; a next run that is due is
    promoted here (one more read and try when the record changed under it)."""
    whole_asset = message.relativeFileKey == "/"
    for _attempt in range(2):
        record = dcs.get_asset_record(state_table, message.databaseId, message.assetId)
        gate = dcs.launch_gate(record, message.runId, whole_asset, time.time())
        if gate != dcs.GATE_PROMOTE:
            return gate
        if dcs.promote_next_whole_asset_run(state_table, record, message.databaseId, message.assetId,
                                            message.runId, _now_iso()):
            return dcs.GATE_LAUNCH
    return dcs.GATE_ASSET_BUSY


def _act_on(response_class: str, message: cl.CatalogLaunchMessageModel, body: str) -> str:
    if response_class == cl.RESPONSE_LAUNCHED:
        return RESULT_LAUNCHED
    if response_class == cl.RESPONSE_REJECTED:
        # No retry starts this run (a disconnected bucket, a pre-start refusal): its marker must not absorb later
        # changes. The coverage mark lets the sweep catalogue the asset once the cause is fixed.
        _release(message)
        return RESULT_REJECTED
    if response_class == cl.RESPONSE_CONFLICT:
        if _policy_for(message) != cl.CONFLICT_POLICY_DEFER:
            _release(message, mark_coverage=False)
            return RESULT_DROPPED
        deferred = cl.next_defer(message)
        if deferred is None:
            return _dead_letter(message, body, cl.DLQ_REASON_DEFER_LIMIT)
        delay, again = deferred
        _send_again(again, delay)
        return RESULT_DEFERRED
    if response_class == cl.RESPONSE_WAIT:
        return _wait(message, body)
    return RESULT_RETRIED


def _launch(message: cl.CatalogLaunchMessageModel, body: str) -> str:
    if not _asset_has_required_capabilities(message):
        # The asset is gone, archived or no longer catalogued: its marker must not absorb a later re-enable.
        _release(message, mark_coverage=False)
        return RESULT_DROPPED
    gate = _asset_gate(message)
    if gate == dcs.GATE_DUPLICATE:
        logger.info(f"Catalog launch run {message.runId}: the run has started already; this copy is dropped")
        return RESULT_DROPPED
    if gate == dcs.GATE_ASSET_BUSY:
        return _wait(message, body)
    candidates = _slot_candidates()
    if not candidates:
        return _wait(message, body)
    # The rate limit is taken last, so a launch that waits for a slot spends none of the minute's budget.
    if not _within_launch_rate(message):
        return _wait(message, body)
    event = cl.build_execute_event(
        message, workflow_database_id=workflow_database_id, workflow_id=workflow_id,
        pipeline_id=pipeline_id, template_id=template_id, slot_count=slot_count, slot_candidates=candidates)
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


def _release_on_last_receive(record: Dict[str, Any], message: cl.CatalogLaunchMessageModel) -> None:
    """On the receive after which SQS dead-letters a failed message, release the run's marker first (``_release``)."""
    try:
        received = int((record.get("attributes") or {}).get("ApproximateReceiveCount") or 0)
    except (TypeError, ValueError):
        received = 0
    if received >= QUEUE_MAX_RECEIVE_COUNT:
        _release(message)


def _is_recursion_refusal(error: Exception) -> bool:
    """Lambda's recursive-loop refusal of an Invoke (the modeled exception, or a ClientError with its code)."""
    if type(error).__name__ == "RecursiveInvocationException":
        return True
    response = getattr(error, "response", None)
    return isinstance(response, dict) and (response.get("Error") or {}).get("Code") == "RecursiveInvocationException"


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
        if _is_recursion_refusal(error):
            # Lambda refused the call as a recursive loop: the message carries the chain that caused it, so a
            # redelivery is refused again (five receives, 16 minutes apart). End it now: the DLQ keeps the body, the
            # marker is released and ``coverageCheckDue`` is set, so the reconcile sweep, which starts a new chain,
            # launches whatever the run would have catalogued.
            logger.warning(f"Catalog launch for run {message.runId} was refused as a recursive invocation; "
                           "dead-lettered for the sweep")
            outcome = _dead_letter(message, body, cl.DLQ_REASON_RECURSION_REFUSED)
            _record_audit(message, outcome)
            return outcome
        logger.warning(f"Catalog launch for run {message.runId} chunk {message.chunk} failed "
                       f"({type(error).__name__}); leaving it to redelivery")
        _release_on_last_receive(record, message)
        _record_audit(message, RESULT_RETRIED)
        raise
    if outcome == RESULT_RETRIED:
        _release_on_last_receive(record, message)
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
