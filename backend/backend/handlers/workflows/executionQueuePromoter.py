# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Promoter and sweeper of the workflow execution queue. Deployed only when the queue is switched on.

Three triggers reach `lambda_handler`:

- a Step Functions "Execution Status Change" event for a terminal status: the run's slot is released
  (this covers a run stopped outside VAMS), then queued runs are promoted;
- the one-minute schedule: the sweeper (below), then promotion;
- a direct invoke with ``{"action": "promote"}``.

Promotion: for each lane, while the lane has a free slot, read the first queued row, check the run's main
row, claim a slot with the promote transaction and call StartExecution with the stored input (name =
execution id, so a repeated call is idempotent). The ARN is written back with a guard on
``abortRequested``: an abort that lost the race for the queued row sets that flag, and the promoter then
stops the run it just started.

Sweeper, per lane: end queued runs older than ``maxQueueWaitHours`` (TIMED_OUT), release slots whose run
has ended or never recorded, start again a run that was claimed but never started, and rebuild the
counter from the rows.

The module names no capability or pipeline.
"""

import os
import time
from datetime import datetime, timezone

import boto3
from boto3.dynamodb.conditions import Key
from botocore.config import Config
from botocore.exceptions import ClientError

from common.constants import SYSTEM_USER_ID
from common.resourceNames import get_table_name, ResourceKeys
from common.workflows import executionLocks as el
from common.workflows import executionOutputs as eo
from common.workflows import executionQueue as eq
from common.workflows import executionRecords as er
from customLogging.auditLogging import audited_handler, log_action
from customLogging.logger import safeLogger

logger = safeLogger(service_name="ExecutionQueuePromoter")

retry_config = Config(retries={"max_attempts": 5, "mode": "adaptive"})
dynamodb = boto3.resource("dynamodb", config=retry_config)
sfn = boto3.client("stepfunctions", config=retry_config)
events_client = boto3.client("events", config=retry_config)
orchestration_bus_arn = os.environ.get("ORCHESTRATION_BUS_ARN", "")
orchestration_event_source_prefix = os.environ.get("ORCHESTRATION_EVENT_SOURCE_PREFIX", "")

SFN_STATUS_CHANGE_SOURCE = "aws.states"
SFN_STATUS_CHANGE_DETAIL_TYPE = "Step Functions Execution Status Change"

# A slot row with no ARN yet, older than this, belongs to a promoter that died after the claim.
REDRIVE_AFTER_SECONDS = 300
# A queued row whose main row is still missing after this long belongs to a launch that died.
ORPHAN_AFTER_SECONDS = 300
# A slot row is not looked at by the sweeper until it is this old, so a fresh launch is never judged.
SWEEP_MIN_AGE_SECONDS = 120
# StartExecution errors no retry can fix: the run is failed, its slot and locks released.
PERMANENT_START_ERRORS = frozenset({
    "StateMachineDoesNotExist", "InvalidArn", "InvalidExecutionInput", "InvalidName", "StateMachineDeleting"})
PROMOTE_BUDGET_SECONDS = 50
MAX_PROMOTIONS_PER_INVOCATION = 400
# Passes per lane and invocation: after each pass the promoter clears the wake and re-reads the counter.
MAX_PROMOTE_ROUNDS = 3
# The sweeper describes at most this many running slots per lane and minute (oldest first): with the cap at 0
# (unlimited) a lane can hold a slot row per run, and one sweep must not grow with the number of runs. The
# status-change rule frees most slots; the sweep only catches the ones whose event was lost.
MAX_SWEEP_DESCRIBES_PER_LANE = 200
PIPELINE_EXECUTIONS_INDEX = "PipelineExecByWorkflowExecGSI"

_tables = {}


def _table(name):
    if name not in _tables:
        resolvers = {
            "queue": ResourceKeys.WORKFLOW_EXECUTION_QUEUE_STORAGE_TABLE,
            "main": ResourceKeys.WORKFLOW_EXECUTIONS_STORAGE_TABLE_V2,
            "locks": ResourceKeys.WORKFLOW_EXECUTION_LOCKS_STORAGE_TABLE,
            "inputs": ResourceKeys.WORKFLOW_EXECUTION_INPUTS_STORAGE_TABLE,
            "workflows": ResourceKeys.WORKFLOW_STORAGE_TABLE_V2,
            "pipelines": ResourceKeys.PIPELINE_EXECUTIONS_STORAGE_TABLE,
        }
        _tables[name] = get_table_name(resolvers[name])
    return _tables[name]


def _queue():
    return dynamodb.Table(_table("queue"))


def _main():
    return dynamodb.Table(_table("main"))


def _epoch(iso):
    try:
        return int(datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp())
    except (TypeError, ValueError):
        return 0


def _main_row(execution_id, workflow_database_id="", workflow_id=""):
    """The run's main row by its full key when the ids are known, else by the partition key alone."""
    if workflow_database_id and workflow_id:
        return _main().get_item(
            Key={"workflowExecutionId": execution_id,
                 "workflowDatabaseId:workflowId": er.workflow_composite_key(workflow_database_id, workflow_id)},
            ConsistentRead=True).get("Item")
    items = _main().query(KeyConditionExpression=Key("workflowExecutionId").eq(execution_id), Limit=1,
                          ConsistentRead=True).get("Items", [])
    return items[0] if items else None


def _release_locks(execution_id, main_item):
    try:
        el.release_locks_for_execution(
            dynamodb, locks_table_name=_table("locks"), workflow_table_name=_table("workflows"),
            inputs_table_name=_table("inputs"), workflow_execution_id=execution_id,
            workflow_database_id=(main_item or {}).get("workflowDatabaseId", ""),
            workflow_id=(main_item or {}).get("workflowId", ""))
    except Exception as error:
        logger.warning(f"Could not release the locks of execution {execution_id}: {error}")


_current_event = {}


def _end_pipeline_rows(execution_id, status, stop_date):
    """Mark the run's unfinished pipeline rows with the run's end, as the abort route does (terminal-guarded,
    so a row another writer finished keeps its own state). Best-effort."""
    try:
        table = dynamodb.Table(_table("pipelines"))
        kwargs = {"IndexName": PIPELINE_EXECUTIONS_INDEX,
                  "KeyConditionExpression": Key("workflowExecutionId").eq(execution_id)}
        while True:
            page = table.query(**kwargs)
            for row in page.get("Items", []):
                if row.get("executionStatus", "") in er.TERMINAL_EXECUTION_STATUSES:
                    continue
                eo.set_pipeline_status(dynamodb, _table("pipelines"), row.get("pipelineExecutionId", ""),
                                       execution_id, status, stop_date=stop_date)
            if "LastEvaluatedKey" not in page:
                break
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    except Exception as error:
        logger.warning(f"Could not mark the pipeline rows of execution {execution_id}: {error}")


def _announce_end(main_item, status, stop_date):
    """The workflow.execution.completed event abort and the terminal steps publish. Best-effort."""
    eo.emit_workflow_execution_completed(
        events_client, orchestration_bus_arn, orchestration_event_source_prefix,
        main_item.get("workflowExecutionId", ""), main_item.get("workflowDatabaseId", ""),
        main_item.get("workflowId", ""), status, started_at=main_item.get("executionStartDate", ""),
        completed_at=stop_date, execution_group_id=main_item.get("executionGroupId", ""))


def _finish_run(main_item, status, reason, lane=None, release_slot=False):
    """End a run the promoter or the sweeper ends: the guarded terminal write, the pipeline rows, the run's
    locks (and its slot when it held one), then the completion event, in the order abort uses."""
    execution_id = main_item["workflowExecutionId"]
    ended = _end_run(main_item, status, reason)
    stop_date = er.iso_now()
    _end_pipeline_rows(execution_id, status, stop_date)
    if release_slot:
        eq.release_slot(_queue(), execution_id, lane)
    _release_locks(execution_id, main_item)
    if ended:
        _announce_end(main_item, status, stop_date)
    return ended


def _end_run(main_item, status, reason):
    """Write a terminal status on a run that never started (guarded: only while it has not ended), and record
    the end in the audit log as the error handler does for a run it ends."""
    now = er.iso_now()
    try:
        _main().update_item(
            Key={"workflowExecutionId": main_item["workflowExecutionId"],
                 "workflowDatabaseId:workflowId": main_item["workflowDatabaseId:workflowId"]},
            UpdateExpression="SET executionStatus = :s, executionStopDate = :d, executionError = :e",
            ConditionExpression="NOT (executionStatus IN (:t1, :t2, :t3, :t4, :t5))",
            ExpressionAttributeValues={
                ":s": status, ":d": now, ":e": reason, ":t1": "SUCCEEDED", ":t2": "FAILED",
                ":t3": "ABORTED", ":t4": "TIMED_OUT", ":t5": er.EXECUTION_STATUS_SKIPPED})
        user = main_item.get("triggeredByUserId")
        log_action(_current_event, "workflowExecutionEnd",
                   outcome="success" if status == "ABORTED" else "failed",
                   reason=None if status == "ABORTED" else "internal",
                   workflowId=main_item.get("workflowId") or None,
                   executionId=main_item.get("workflowExecutionId") or None,
                   on_behalf_of=user if user and user != SYSTEM_USER_ID else None,
                   details={"workflowDatabaseId": main_item.get("workflowDatabaseId"), "status": status})
        return True
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return False
        raise


# --- promotion ----------------------------------------------------------------------------------------

def _start_first_pipeline(execution_id, pipeline_execution_id):
    """Pipeline row 1 waited as NEW while the run was queued: it is RUNNING from the run's start. Conditioned
    on NEW, so a row the run already moved on keeps its state. Best-effort."""
    if not pipeline_execution_id:
        return
    try:
        dynamodb.Table(_table("pipelines")).update_item(
            Key={"pipelineExecutionId": pipeline_execution_id, "workflowExecutionId": execution_id},
            UpdateExpression="SET executionStatus = :r, executionStartDate = :d",
            ConditionExpression="executionStatus = :new",
            ExpressionAttributeValues={":r": "RUNNING", ":d": er.iso_now(), ":new": "NEW"})
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            logger.warning(f"Could not start the first pipeline row of execution {execution_id}: {error}")


# A throttled or failing StartExecution is tried again twice inline before the run is left to the sweeper, so a
# short Step Functions throttle does not park every promoted slot for REDRIVE_AFTER_SECONDS.
START_RETRY_CODES = frozenset({"ThrottlingException", "TooManyRequestsException", "ServiceUnavailable",
                               "InternalServerError", "InternalFailure"})
START_RETRY_DELAYS = (0.5, 1.5)


def _start_execution_with_retry(state_machine_arn, execution_id, body):
    for delay in START_RETRY_DELAYS:
        try:
            return sfn.start_execution(stateMachineArn=state_machine_arn, name=execution_id, input=body)
        except ClientError as error:
            if error.response.get("Error", {}).get("Code", "") not in START_RETRY_CODES:
                raise
            time.sleep(delay)
    return sfn.start_execution(stateMachineArn=state_machine_arn, name=execution_id, input=body)


def _start(lane, row, execution_id):
    """StartExecution for a claimed run, then record the ARN. Returns a short outcome string."""
    delay = float(os.environ.get(eq.ENV_PROMOTION_DELAY_SECONDS, "0") or 0)
    if delay > 0:
        time.sleep(delay)
    workflow_database_id = row.get("workflowDatabaseId", "")
    workflow_id = row.get("workflowId", "")
    main_item = _main_row(execution_id, workflow_database_id, workflow_id)
    if not main_item:
        eq.release_slot(_queue(), execution_id, lane)
        return "no-main-row"
    body = row.get("sfnInput")
    if not isinstance(body, str) or not body:
        logger.error(f"Execution {execution_id} has no stored input; ending it")
        _finish_run(main_item, "FAILED", "The workflow execution could not be started.", lane, release_slot=True)
        return "failed"
    try:
        response = _start_execution_with_retry(row["stateMachineArn"], execution_id, body)
    except ClientError as error:
        code = error.response.get("Error", {}).get("Code", "")
        if code == "ExecutionAlreadyExists":
            # An earlier start went through and its ARN was never recorded: take the ARN from the state machine
            # ARN (version and alias stripped) and carry on as a start, so the run is not started over and over.
            response = {"executionArn": eq.execution_arn_for(row.get("stateMachineArn", ""), execution_id)}
            if not response["executionArn"]:
                logger.warning(f"Execution {execution_id} exists but its ARN cannot be derived")
                return "retry-later"
        elif code in PERMANENT_START_ERRORS:
            logger.error(f"Execution {execution_id} could not be started ({code}); ending it")
            _finish_run(main_item, "FAILED", "The workflow execution could not be started.", lane,
                        release_slot=True)
            return "failed"
        else:
            logger.warning(f"StartExecution of {execution_id} failed ({code}); the sweeper starts it again")
            return "retry-later"
    arn = response["executionArn"]
    eq.record_execution_arn(_queue(), lane, execution_id, arn)
    try:
        _main().update_item(
            Key={"workflowExecutionId": execution_id,
                 "workflowDatabaseId:workflowId": main_item["workflowDatabaseId:workflowId"]},
            UpdateExpression="SET workflow_execution_arn = :a, executionStatus = :r, runStartDate = :n",
            ConditionExpression="attribute_not_exists(abortRequested) AND executionStatus = :q",
            ExpressionAttributeValues={":a": arn, ":r": "RUNNING", ":n": er.iso_now(),
                                       ":q": eq.EXECUTION_STATUS_QUEUED})
        _start_first_pipeline(execution_id, row.get("firstPipelineExecutionId", ""))
        return "started"
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            raise
    current = _main_row(execution_id, workflow_database_id, workflow_id) or {}
    if not current.get("abortRequested") and current.get("executionStatus") != eq.EXECUTION_STATUS_QUEUED:
        # Not an abort: the run moved on by itself (an earlier start recorded it, or it already ended). The
        # slot stays until the run's end releases it or the sweeper sees it ended.
        return "already-recorded"
    # An abort landed between the claim and the ARN: stop what was just started.
    logger.info(f"Execution {execution_id} was aborted while it was being started; stopping it")
    try:
        sfn.stop_execution(executionArn=arn, error="VAMSAbortedWhileQueued",
                           cause="The execution was aborted before it started.")
    except ClientError as error:
        logger.warning(f"Could not stop execution {arn}: {error}")
    _finish_run(main_item, "ABORTED", "", lane, release_slot=True)
    return "aborted"


FULL = "full"
CHANGED = "changed"
UNCHANGED = "unchanged"
SLOT_ROW_FIELDS = ("stateMachineArn", "sfnInput", "workflowDatabaseId", "workflowId", "firstPipelineExecutionId")


def _consider(lane, cfg, row, counts):
    """Promote one queued row. FULL when the lane has no free slot, CHANGED when the row was promoted or
    removed, UNCHANGED when it was left as it was (a young row whose launch has not written its record yet)."""
    execution_id = row["executionId"]
    main_item = _main_row(execution_id, row.get("workflowDatabaseId", ""), row.get("workflowId", ""))
    if not main_item:
        if int(time.time()) - _epoch(row.get("enqueuedAt", "")) <= ORPHAN_AFTER_SECONDS:
            return UNCHANGED
        logger.warning(f"Queued run {execution_id} has no record; dropping it")
        if eq.abort_queued(_queue(), lane, row["sortKey"]):
            # The launch died after taking its locks; the ids on the queued row find them.
            _release_locks(execution_id, {"workflowDatabaseId": row.get("workflowDatabaseId", ""),
                                          "workflowId": row.get("workflowId", "")})
        return CHANGED
    if main_item.get("executionStatus") != eq.EXECUTION_STATUS_QUEUED or main_item.get("abortRequested"):
        # Ended or aborted by another path: its queued row is stale.
        if eq.abort_queued(_queue(), lane, row["sortKey"]):
            _release_locks(execution_id, main_item)
        return CHANGED
    outcome = eq.promote(_queue(), lane, cfg.cap_for(lane), row["sortKey"], execution_id,
                         eq.slot_ttl_seconds(max(int(row.get("expiresAt", 0)) - int(time.time()), 3600)),
                         extra={k: row[k] for k in SLOT_ROW_FIELDS if k in row})
    if outcome == eq.LANE_FULL:
        return FULL
    if outcome == eq.PROMOTED:
        counts["Promoted"] += 1
        _start(lane, row, execution_id)
    return CHANGED


def promote_lane(lane, cfg, deadline):
    counts = {"Promoted": 0}
    for _ in range(MAX_PROMOTIONS_PER_INVOCATION):
        if time.monotonic() > deadline:
            break
        cap = cfg.cap_for(lane)
        counter = eq.get_counter(_queue(), lane)
        if counter["queued"] <= 0 or (cap is not None and counter["inFlight"] >= cap):
            break
        batch = eq.list_queued(_queue(), lane, limit=10)
        if not batch:
            break
        progressed = False
        for row in batch:
            outcome = _consider(lane, cfg, row, counts)
            if outcome == FULL:
                return counts
            progressed = progressed or outcome == CHANGED
        if not progressed:
            # Every row of the batch is waiting for its launch to finish: nothing to do until the next trigger.
            break
    return counts


# --- sweeper ------------------------------------------------------------------------------------------

def _expire_stale_queued(lane, cfg):
    now = int(time.time())
    expired = 0
    for row in eq.list_queued(_queue(), lane, attributes=eq.SWEEP_QUEUED_ATTRIBUTES):
        if now - _epoch(row.get("enqueuedAt", "")) <= cfg.max_wait_seconds:
            continue
        main_item = _main_row(row["executionId"], row.get("workflowDatabaseId", ""), row.get("workflowId", ""))
        if eq.abort_queued(_queue(), lane, row["sortKey"]):
            expired += 1
            if main_item:
                _finish_run(main_item, "TIMED_OUT",
                            f"The run waited in the queue longer than {cfg.max_wait_hours} hours.")
            else:
                _release_locks(row["executionId"], {"workflowDatabaseId": row.get("workflowDatabaseId", ""),
                                                    "workflowId": row.get("workflowId", "")})
    return expired


def _describe_status(arn):
    """(status, error code) of an execution. A missing execution is reported as status 'GONE'."""
    try:
        return (sfn.describe_execution(executionArn=arn) or {}).get("status", ""), ""
    except ClientError as error:
        code = error.response.get("Error", {}).get("Code", "") or "ClientError"
        return ("GONE" if code == "ExecutionDoesNotExist" else ""), code
    except Exception as error:
        return "", type(error).__name__


def _reclaimed(lane, execution_id, reason):
    logger.warning(f"SlotReclaimed lane={lane} executionId={execution_id} reason={reason}")


def _reclaim_slots(lane, now=None):
    """Free the slots whose run has ended. A run's end is read from its main row first (no Step Functions call,
    so it works when DescribeExecution fails), else from Step Functions by the execution ARN of the main row, of
    the slot row, or derived from the slot's state machine ARN with any version or alias dropped. The describes
    are bounded per tick; the window moves each minute so no row is left out of reach."""
    now = int(now if now is not None else time.time())
    reclaimed = 0
    rows = sorted(eq.list_running(_queue(), lane, attributes=eq.SWEEP_RUNNING_ATTRIBUTES), key=lambda r: int(r.get("acquiredAt", now)))
    rows = [r for r in rows if now - int(r.get("acquiredAt", now)) >= SWEEP_MIN_AGE_SECONDS]
    to_describe = []
    for row in rows:
        execution_id = row["sortKey"][len(eq.RUN_PREFIX):]
        age = now - int(row.get("acquiredAt", now))
        main_item = _main_row(execution_id, row.get("workflowDatabaseId", ""), row.get("workflowId", ""))
        if not main_item:
            if age > ORPHAN_AFTER_SECONDS and eq.release_slot(_queue(), execution_id, lane):
                reclaimed += 1
                _reclaimed(lane, execution_id, "no-main-record")
            continue
        status = main_item.get("executionStatus", "")
        if status in er.TERMINAL_EXECUTION_STATUSES:
            if eq.release_slot(_queue(), execution_id, lane):
                reclaimed += 1
                _reclaimed(lane, execution_id, f"main-record-{status}")
            continue
        arn = (main_item.get("workflow_execution_arn") or row.get("executionArn") or "")
        if not arn and status != eq.EXECUTION_STATUS_QUEUED:
            arn = eq.execution_arn_for(row.get("stateMachineArn", ""), execution_id)
        if not arn:
            if status == eq.EXECUTION_STATUS_QUEUED and age > REDRIVE_AFTER_SECONDS and "stateMachineArn" in row:
                # The sweep read a projection; a redrive needs the whole row (it still holds its input).
                full_row = eq.get_run_row(_queue(), lane, execution_id)
                if full_row:
                    _start(lane, full_row, execution_id)
            continue
        to_describe.append((execution_id, main_item, arn))
    if len(to_describe) > MAX_SWEEP_DESCRIBES_PER_LANE:
        start = (now // 60 * MAX_SWEEP_DESCRIBES_PER_LANE) % len(to_describe)
        to_describe = (to_describe[start:] + to_describe[:start])[:MAX_SWEEP_DESCRIBES_PER_LANE]
    for execution_id, main_item, arn in to_describe:
        status, error_code = _describe_status(arn)
        if error_code and status != "GONE":
            logger.warning(f"SlotDescribeFailed lane={lane} executionId={execution_id} error={error_code}")
            continue
        if status == "GONE" or status in el.SFN_ENDED_STATUSES:
            if eq.release_slot(_queue(), execution_id, lane):
                reclaimed += 1
                _reclaimed(lane, execution_id, f"execution-{status}")
                _release_locks(execution_id, main_item)
    return reclaimed


def sweep(cfg):
    results = {}
    for lane in eq.LANES:
        expired = _expire_stale_queued(lane, cfg)
        reclaimed = _reclaim_slots(lane)
        eq.reconcile_counter(_queue(), lane)
        results[lane] = {"expired": expired, "reclaimed": reclaimed}
    return results


def _publish(lane, counts, reclaimed=0):
    summary = eq.status_summary(_queue(), lane)
    eq.emit_metrics(lane, {
        "QueueDepth": summary["queued"], "OldestQueuedAgeSeconds": summary["oldestQueuedAgeSeconds"],
        "InFlight": summary["inFlight"], "Promoted": counts.get("Promoted", 0), "SlotsReclaimed": reclaimed})


def is_status_change(event):
    return (isinstance(event, dict) and event.get("source") == SFN_STATUS_CHANGE_SOURCE
            and event.get("detail-type") == SFN_STATUS_CHANGE_DETAIL_TYPE
            and isinstance(event.get("detail"), dict))


@audited_handler
def lambda_handler(event, context):
    global _current_event
    _current_event = event if isinstance(event, dict) else {}
    cfg = eq.config_from_env()
    if not cfg.enabled:
        return {"handled": False, "reason": "queue disabled"}
    deadline = time.monotonic() + PROMOTE_BUDGET_SECONDS
    released = 0
    sweep_results = {}
    if is_status_change(event):
        detail = event["detail"]
        execution_id = detail.get("name", "") or eq.execution_id_from_arn(detail.get("executionArn", ""))
        if detail.get("status") in el.SFN_ENDED_STATUSES and execution_id:
            if eq.release_slot(_queue(), execution_id):
                released = 1
                # A run stopped outside VAMS never reached the end-state step that releases its locks; a
                # successful run's locks are released when its outputs are finalized, so leave those.
                if detail.get("status") != "SUCCEEDED":
                    main_item = _main_row(execution_id)
                    if main_item:
                        _release_locks(execution_id, main_item)
    elif isinstance(event, dict) and event.get("action") != "promote":
        sweep_results = sweep(cfg)
    holder = getattr(context, "aws_request_id", None) or f"local-{os.getpid()}-{time.monotonic()}"
    leased = []
    for lane in eq.LANES:
        reclaimed = (sweep_results.get(lane) or {}).get("reclaimed", 0)
        for _round in range(MAX_PROMOTE_ROUNDS):
            got_lease = eq.acquire_promoter_lease(_queue(), lane, holder)
            if got_lease:
                if lane not in leased:
                    leased.append(lane)
                try:
                    counts = promote_lane(lane, cfg, deadline)
                    _publish(lane, counts, reclaimed)
                    reclaimed = 0
                finally:
                    eq.release_promoter_lease(_queue(), lane, holder)
            else:
                logger.info(f"PromoterLease lane={lane} outcome=held-by-another")
                if reclaimed:
                    _publish(lane, {}, reclaimed)
                    reclaimed = 0
            # Clear the lane's wake, then look again: a slot freed while this pass ran (its release's wake was
            # coalesced into this one, or found the lease held) is seen here, so no freed slot waits for the
            # next event. Without the lease another promoter holds it and does the same after its release.
            eq.clear_wake(_queue(), lane)
            if not got_lease or time.monotonic() > deadline:
                break
            if not eq.has_promotable_work(_queue(), lane, cfg.cap_for(lane)):
                break
    return {"handled": True, "released": released, "sweep": sweep_results, "promotedLanes": leased}
