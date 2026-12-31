# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The uploadSession workflow trigger (#2933): matching, launch planning and the claim that keeps a launch single.

A resumable upload session ends with one ``uploadSession.completed`` event on the orchestration bus
(``common/uploadSessionEvents.py``). The trigger dispatcher reads it, finds the enabled ``uploadSession``
trigger rows and, for each row that fires, launches the workflow with the files that landed and the versions
they landed as. This module holds the parts that need no AWS client except the one table handle the claim
helpers receive:

- which statuses fire (``COMPLETED`` only: a session that ended with errors or failed has not delivered
  what the author asked to be processed, and ``COMPLETED_WITH_ERRORS`` never fires);
- the session-level filters of a trigger row (outcome, count and byte limits, asset name pattern, file match
  mode, per-file path and name filters), applied before and after the landed files are read;
- the plan of launches: the files split into execute requests no larger than ``MAX_INPUT_FILES_PER_LAUNCH``
  (an input arity of ``one`` takes one file per execution, ``none`` takes none), at most
  ``MAX_LAUNCHES_PER_SESSION_TRIGGER`` of them for one trigger and session, the files beyond that counted;
- the claim of each launch (``triggerLaunches`` on the session head): a conditional write made BEFORE the
  launch, so a repeated event or a redelivered message cannot start a launch twice, confirmed after the
  launch and released when it did not happen, so a retry can start it. A claim whose writer died before it
  confirmed goes stale after ``CLAIM_STALE_SECONDS`` and is taken over.

Nothing here names a pipeline or a workflow: the rows decide.
"""

import fnmatch
import hashlib
from typing import Any, Dict, List, Optional, Tuple

from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from common import uploadSessions as us
from common.assetLocations import relative_path_in
from common.workflows import executionValidation as ev
from common.workflows.triggerMatching import ARITY_NONE, GLOBAL_DATABASE, _default_template_params
from models.executions import MAX_INPUT_FILES_PER_EXECUTION

TRIGGER_TYPE_UPLOAD_SESSION = "uploadSession"

# Only a session that ended COMPLETED fires. COMPLETED_WITH_ERRORS and FAILED never do, and a session that was
# cancelled or expired publishes no completion event.
FIRING_STATUSES = (us.SESSION_COMPLETED,)

OUTCOME_ANY = "any"
OUTCOME_COMPLETED = "completed"
OUTCOME_COMPLETED_WITH_SKIPS = "completedWithSkips"
MATCH_ANY = "any"
MATCH_ALL = "all"

# The files one execute request carries (the execute handler's own bound).
MAX_INPUT_FILES_PER_LAUNCH = MAX_INPUT_FILES_PER_EXECUTION
# The executions one trigger starts for one session. A session of 100,000 files in chunks of 1,000 is 100
# launches; an arity-one workflow starts one run per file. The files beyond the bound are counted in
# the plan and recorded on the session head by the dispatcher, never dropped silently.
MAX_LAUNCHES_PER_SESSION_TRIGGER = 100

# A claim whose writer never confirmed it is taken over after this long (the dispatcher's own timeout is 15 min).
CLAIM_STALE_SECONDS = 20 * 60
CLAIMS_ATTRIBUTE = us.TRIGGER_LAUNCHES_ATTRIBUTE
OVERFLOW_SUFFIX = us.TRIGGER_OVERFLOW_SUFFIX

# The execution group of ONE launch: `us-<session id>-<claim key>` (the ID rule, 59 characters, under the 64
# the execute request allows). One group per launch lets the dispatcher read back whether a launch whose call
# timed out started an execution, by the executions table's group index.
EXECUTION_GROUP_PREFIX = "us-"


def execution_group_id(session_id: str, key: str) -> str:
    return f"{EXECUTION_GROUP_PREFIX}{session_id}-{key}"


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------

def _number(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def trigger_config(row: dict) -> dict:
    return row.get("triggerConfig") or {}


def session_prefilter(row: dict, database_id: str, status: str, counts: Dict[str, Any]) -> bool:
    """Whether a trigger row can fire for a session on what the event itself says: enabled, database scope,
    a firing status, at least one landed file, the outcome filter and the file-count limits. No read is
    needed. The byte limit, the asset name and the file filters need more and come later."""
    if row.get("enabled") is False or status not in FIRING_STATUSES:
        return False
    trigger_database_id = row.get("workflowDatabaseId", "")
    if trigger_database_id != GLOBAL_DATABASE and trigger_database_id != database_id:
        return False
    landed = _number((counts or {}).get(us.FILE_DONE)) or 0
    if landed <= 0:
        return False
    config = trigger_config(row)
    skipped = _number((counts or {}).get(us.FILE_SKIPPED)) or 0
    outcome = config.get("outcome") or OUTCOME_ANY
    if outcome == OUTCOME_COMPLETED and skipped:
        return False
    if outcome == OUTCOME_COMPLETED_WITH_SKIPS and not skipped:
        return False
    low, high = _number(config.get("minFiles")), _number(config.get("maxFiles"))
    if low is not None and landed < low:
        return False
    if high is not None and landed > high:
        return False
    return True


def asset_name_matches(row: dict, asset_name: str) -> bool:
    """The trigger's asset name pattern (`*` and `?` wildcards, case-insensitive) against the asset's name.
    No pattern matches every asset."""
    pattern = (trigger_config(row).get("assetNamePattern") or "").strip().lower()
    if not pattern:
        return True
    return fnmatch.fnmatchcase((asset_name or "").lower(), pattern)


def select_files(row: dict, files: List[dict]) -> Optional[List[dict]]:
    """The landed files a trigger row launches with, or None when it does not fire.

    ``files`` are the session's DONE file items. The byte limits bound their sum. The file filters (the
    fileUpload ``inputFileFilters`` semantics: an empty allow list admits every file, exclude wins) decide
    which files pass: with match mode ``any`` the trigger fires when at least one file passes and launches
    with the files that pass; with ``all`` it fires only when every landed file passes and launches with all
    of them."""
    config = trigger_config(row)
    total = sum(max(_number(item.get("sizeBytes")) or 0, 0) for item in files)
    low, high = _number(config.get("minTotalBytes")), _number(config.get("maxTotalBytes"))
    if low is not None and total < low:
        return None
    if high is not None and total > high:
        return None
    candidates = [{"relativeFileKey": item.get("relativeKey", ""), "item": item} for item in files
                  if item.get("relativeKey")]
    passing = ev.apply_input_file_filters(candidates, config.get("inputFileFilters") or {})
    if (config.get("fileMatchMode") or MATCH_ANY) == MATCH_ALL:
        if len(passing) != len(files) or not passing:
            return None
    elif not passing:
        return None
    return [entry["item"] for entry in passing]


# ---------------------------------------------------------------------------
# Launch plan
# ---------------------------------------------------------------------------

def files_per_launch(input_file_arity: str) -> int:
    """How many landed files one execute request carries for a workflow of this input arity."""
    if input_file_arity == ARITY_NONE:
        return 0
    if input_file_arity == "multi":
        return MAX_INPUT_FILES_PER_LAUNCH
    # "one" and an arity that could not be read: a single input file, which every arity but "none" accepts.
    return 1


def plan_launches(files: List[dict], input_file_arity: str) -> Tuple[List[List[dict]], int]:
    """(chunks, overflow): the files of each launch, in order, and how many files lie beyond the bound.

    An arity-none workflow takes no input files, so one launch with an empty list is planned whatever the
    session held: the trigger fired on the session and the run writes back to its asset."""
    per_launch = files_per_launch(input_file_arity)
    if per_launch == 0:
        return [[]], 0
    chunks = [files[start:start + per_launch] for start in range(0, len(files), per_launch)]
    kept = chunks[:MAX_LAUNCHES_PER_SESSION_TRIGGER]
    overflow = sum(len(chunk) for chunk in chunks[MAX_LAUNCHES_PER_SESSION_TRIGGER:])
    return kept, overflow


def build_execute_body(row: dict, database_id: str, asset_id: str, chunk: List[dict], session_id: str,
                       chunk_index: int = 0) -> dict:
    """The execute request body for one launch. Each file carries the version it landed as (``finalVersionId``,
    empty on an unversioned bucket, where the run reads the current object). The execution group names the launch
    (session, trigger and chunk), so a launch can be looked up."""
    return {
        "inputFiles": [{
            "databaseId": database_id,
            "assetId": asset_id,
            "relativeFileKey": item.get("relativeKey", ""),
            "versionId": item.get("finalVersionId") or "",
        } for item in chunk],
        "outputAssetId": asset_id,
        "outputDatabaseId": database_id,
        "pipelineExecutionParameters": _default_template_params(row),
        "executionGroupId": execution_group_id(session_id, claim_key(row, chunk_index)),
        "triggerType": TRIGGER_TYPE_UPLOAD_SESSION,
    }


def trigger_key(row: dict) -> str:
    """A short stable name of one trigger row (its workflow and sort key), safe as a map key."""
    text = f"{row.get('workflowDatabaseId', '')}:{row.get('workflowId', '')}:{row.get('triggerType', '')}"
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def claim_key(row: dict, chunk_index: int) -> str:
    return f"{trigger_key(row)}-{chunk_index}"


def overflow_key(row: dict) -> str:
    return f"{trigger_key(row)}{OVERFLOW_SUFFIX}"


def execution_in_group(executions_table, group_id: str) -> bool:
    """Whether any execution carries this group id (one consistent-enough read of the group index, which
    holds an item from the moment the execution row is written, queued runs included)."""
    response = executions_table.query(
        IndexName="WorkflowExecutionsByGroupGSI",
        KeyConditionExpression=Key("executionGroupId").eq(group_id), Limit=1)
    return bool(response.get("Items"))


# ---------------------------------------------------------------------------
# Landed files
# ---------------------------------------------------------------------------

FILE_PROJECTION = "fileId, relativeKey, finalKey, sizeBytes, finalVersionId, #state"


def canonical_relative_key(item: dict, asset_location: Optional[str] = None) -> str:
    """The asset-relative path of a landed file in the form the execute handler and the trigger filters take:
    a leading ``/``. Registration accepts a path with or without it (and a full key the location holds), and the
    move writes the same object either way, so the stored ``relativeKey`` is the client's spelling. The final key
    is what landed: its path in the asset's location is used when the location is known, and a stored key without
    the slash gets one otherwise."""
    stored = item.get("relativeKey") or ""
    if stored.startswith("/"):
        return stored
    final_key = item.get("finalKey") or ""
    if asset_location and final_key:
        path = relative_path_in(asset_location, final_key)
        if path:
            return path
    return "/" + stored if stored else ""


def canonical_files(files: List[dict], asset_location: Optional[str] = None) -> List[dict]:
    """The landed files with every ``relativeKey`` in the canonical form (copies; the items are not changed)."""
    return [{**item, "relativeKey": canonical_relative_key(item, asset_location)} for item in files]


def read_landed_files(files_table, session_id: str, limit: int = 0) -> List[dict]:
    """The session's DONE file items in file id order (a consistent, paged read), so a launch lists exactly
    the files that landed. ``limit`` > 0 stops the read once that many are held (not used by the dispatcher,
    which needs every file to apply the byte limits and the match mode)."""
    files: List[dict] = []
    start = None
    while True:
        items, start = us.query_files_page(files_table, session_id, start, 1000, state=us.FILE_DONE,
                                           projection=FILE_PROJECTION, consistent=True)
        files.extend(items)
        if start is None or (limit and len(files) >= limit):
            return files


# ---------------------------------------------------------------------------
# Claims on the session head
# ---------------------------------------------------------------------------

def _code(error: ClientError) -> str:
    return error.response.get("Error", {}).get("Code", "")


def ensure_claim_map(uploads_table, session_id: str, asset_id: str) -> bool:
    """Make sure the head carries the (possibly empty) claim map the claims are written into. False when the
    head does not exist, so nothing can be claimed for a session that is gone."""
    try:
        uploads_table.update_item(
            Key={"uploadId": session_id, "assetId": asset_id},
            UpdateExpression="SET #c = if_not_exists(#c, :empty)",
            ConditionExpression="attribute_exists(uploadId)",
            ExpressionAttributeNames={"#c": CLAIMS_ATTRIBUTE}, ExpressionAttributeValues={":empty": {}})
        return True
    except ClientError as error:
        if _code(error) == "ConditionalCheckFailedException":
            return False
        raise


def claim_launch(uploads_table, session_id: str, asset_id: str, key: str, now: Optional[int] = None) -> bool:
    """Claim the right to start one launch: true for exactly one caller while no confirmed claim exists and no
    fresh unconfirmed one does."""
    current = us.now_epoch() if now is None else now
    try:
        uploads_table.update_item(
            Key={"uploadId": session_id, "assetId": asset_id},
            UpdateExpression="SET #c.#k = :claim",
            ConditionExpression="attribute_exists(#c) AND (attribute_not_exists(#c.#k) OR "
                                "(attribute_not_exists(#c.#k.launchedAt) AND #c.#k.claimedAt < :stale))",
            ExpressionAttributeNames={"#c": CLAIMS_ATTRIBUTE, "#k": key},
            ExpressionAttributeValues={":claim": {"claimedAt": current}, ":stale": current - CLAIM_STALE_SECONDS})
        return True
    except ClientError as error:
        if _code(error) == "ConditionalCheckFailedException":
            return False
        raise


def confirm_launch(uploads_table, session_id: str, asset_id: str, key: str) -> None:
    """Record that the launch started. Best effort for the caller: a failure leaves an unconfirmed claim, which goes
    stale and may then launch once more, the one window of duplicate launches (a writer that died after the
    execute handler accepted the launch)."""
    uploads_table.update_item(
        Key={"uploadId": session_id, "assetId": asset_id},
        UpdateExpression="SET #c.#k.launchedAt = :now",
        ConditionExpression="attribute_exists(#c.#k)",
        ExpressionAttributeNames={"#c": CLAIMS_ATTRIBUTE, "#k": key}, ExpressionAttributeValues={":now": us.iso()})


def release_launch(uploads_table, session_id: str, asset_id: str, key: str) -> None:
    """Undo the claim of a launch that did not start, so a retry or a deferred replay can claim it."""
    uploads_table.update_item(
        Key={"uploadId": session_id, "assetId": asset_id},
        UpdateExpression="REMOVE #c.#k", ConditionExpression="attribute_exists(#c)",
        ExpressionAttributeNames={"#c": CLAIMS_ATTRIBUTE, "#k": key})


def record_overflow(uploads_table, session_id: str, asset_id: str, key: str, files: int,
                    workflow_database_id: str = "", workflow_id: str = "") -> None:
    """Record, once, how many files of a trigger lay beyond the launch bound and for which workflow, so the gap is
    shown on the session view (to a reader who may read that workflow), counted in a metric and logged. A repeated
    event keeps the first record."""
    try:
        uploads_table.update_item(
            Key={"uploadId": session_id, "assetId": asset_id},
            UpdateExpression="SET #c.#k = :record",
            ConditionExpression="attribute_exists(#c) AND attribute_not_exists(#c.#k)",
            ExpressionAttributeNames={"#c": CLAIMS_ATTRIBUTE, "#k": key},
            ExpressionAttributeValues={":record": {"filesNotLaunched": int(files), "recordedAt": us.iso(),
                                                   "workflowDatabaseId": workflow_database_id,
                                                   "workflowId": workflow_id}})
    except ClientError as error:
        if _code(error) != "ConditionalCheckFailedException":
            raise
