#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Keeps the per-file usage rows in step with the file operations (#3103).

A file's usage row (`pk = A#<db>#<asset>`, `sk = F#<path>`) follows the file:

  * move / rename: the row is re-keyed to the new path, every attribute unchanged (counters, last
    download, viewer fields), and the old row becomes a redirect marker (`movedTo` = the new sort key,
    `movedAt`, and a TTL of `REDIRECT_TTL_SECONDS`) in the same transaction. A count still queued for the
    old path (a download before the move whose event the aggregator applies after it) is applied to the
    new path: the aggregator's file-row update is conditional on the row not carrying `movedTo` and, when
    that fails, applies the same increment to the target, following a chain of moves up to
    `MAX_REDIRECT_HOPS`. Moving back replaces the marker with the row; a file written again at the old path
    clears the marker (the bucket sync's `revive` message). `GET .../metrics/files` and `includeMetrics`
    never show a marker; the reconcile tool treats a live one as expected and an expired one as an orphan.
    Asset and database totals do not change.
  * copy: nothing here. The copy is a new file and starts at zero; the source keeps its counters.
  * archive: the row is kept and flagged `archived`, so `GET .../metrics/files` leaves it out;
    unarchive sets the flag false and the counters are back unchanged.
  * permanent delete: the row is removed. Asset and database totals are history and do not change.
  * a file written again at an archived path (upload, copy, move, revert, bucket sync): the bucket sync
    queues a `revive` message for every created object and the aggregator clears the flag of the row at
    that exact path (`apply_revive`), so the live file shows again. Same `archAt` guard as above.

One file operation is done in the request. A folder-wide operation (archive, unarchive or permanent
delete of a prefix) does the first rows in the request (`INLINE_ROWS`, `INLINE_SECONDS`) and hands the
rest to the usage metrics queue as a cursor message the aggregator applies page by page
(`apply_prefix_page`), so any number of rows completes. A pass is idempotent: a delete finds nothing
the second time, and archive and unarchive write the time of the file operation (`archAt`) and only
overwrite an older one, so a late message never undoes a newer archive or unarchive. A delete message
has no such guard: a file recreated at a deleted path before the message runs would lose its first
counts (the queue delay is seconds). A row stored under a hashed sort key (a path over 1,000 bytes) has
no path to match a prefix and is handled only by exact path.

Every function is called by a file handler AFTER the storage operation succeeded and never raises: a
failed metrics step is logged without content (counts and the exception type only) and leaves a row
the reconcile tool (`tools/usageMetricsMigration`) reports and repairs. A file operation never fails
because of a usage row.
"""

import json
import time
from datetime import datetime, timezone
from typing import Iterable, List, Optional, Tuple

from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from common.usageMetrics import (
    EXPIRES_AT_ATTRIBUTE,
    MOVED_AT_ATTRIBUTE,
    MOVED_TO_ATTRIBUTE,
    REDIRECT_TTL_SECONDS,
    _get_client_and_queue,
    file_key,
    is_redirect_row,
    usage_metrics_enabled,
)
from common.s3MetadataKeys import normalize_history_file_path
from common.usageMetricsRead import metrics_table
from customLogging.logger import safeLogger
from models.usageMetrics import (
    FILE_OP_ARCHIVE,
    FILE_OP_DELETE,
    FILE_OP_REVIVE,
    FILE_OP_UNARCHIVE,
    MESSAGE_VERSION,
    format_event_time,
)

logger = safeLogger()

# The row attributes of the archive state: the flag the per-file metrics list reads, and the time of
# the newest archive or unarchive applied to the row.
ARCHIVED_ATTRIBUTE = "archived"
ARCHIVED_AT_ATTRIBUTE = "archAt"

# What one request does of a folder-wide operation before it hands the rest to the queue.
INLINE_ROWS = 500
INLINE_SECONDS = 3.0
# Rows one query page reads (and one batch of deletes or flags writes).
PAGE_ROWS = 100
# Most rows one request flags for the exact paths of a single operation.
MAX_PATH_FLAGS_PER_REQUEST = 2000
PATH_FLAG_BUDGET_SECONDS = 8.0

RESULT_DONE = "done"
RESULT_QUEUED = "queued"
RESULT_LEFT = "left"


def _unique_paths(paths: Iterable[str]) -> List[str]:
    seen = set()
    result = []
    for path in paths or []:
        if isinstance(path, str) and path and not path.endswith("/") and path not in seen:
            seen.add(path)
            result.append(path)
    return result


def _now() -> str:
    return format_event_time(datetime.now(timezone.utc))


def _flag_row(table, pk: str, sk: str, archived: bool, at: str, only_if_archived: bool = False) -> bool:
    """Set the archive flag and its time on an existing row, unless a newer archive or unarchive already
    wrote its time. With `only_if_archived` the row must currently be flagged (a file written at a path
    clears a flag and leaves a row that was never flagged alone). Returns True when the row changed."""
    condition = (f"attribute_exists(pk) AND attribute_not_exists({MOVED_TO_ATTRIBUTE}) AND "
                 f"(attribute_not_exists({ARCHIVED_AT_ATTRIBUTE}) OR {ARCHIVED_AT_ATTRIBUTE} <= :t)")
    if only_if_archived:
        condition += f" AND {ARCHIVED_ATTRIBUTE} = :true"
    values = {":a": archived, ":t": at}
    if only_if_archived:
        values[":true"] = True
    try:
        table.update_item(
            Key={"pk": pk, "sk": sk},
            UpdateExpression=f"SET {ARCHIVED_ATTRIBUTE} = :a, {ARCHIVED_AT_ATTRIBUTE} = :t",
            ConditionExpression=condition,
            ExpressionAttributeValues=values)
        return True
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            raise
        return False


def _equal_to_item(item: dict):
    """A condition expression and its names and values: the row exists and every attribute still has the
    value in `item`."""
    names, values, clauses = {}, {}, ["attribute_exists(pk)"]
    for index, (attribute, value) in enumerate(item.items()):
        if attribute in ("pk", "sk"):
            continue
        names[f"#n{index}"] = attribute
        values[f":v{index}"] = value
        clauses.append(f"#n{index} = :v{index}")
    return " AND ".join(clauses), names, values


def _marker_item(old_key: dict, new_sk: str) -> dict:
    """The redirect marker left at the old path of a moved file: no counters, the new sort key (same
    partition), the move time and the DynamoDB TTL time."""
    return {"pk": old_key["pk"], "sk": old_key["sk"], MOVED_TO_ATTRIBUTE: new_sk, MOVED_AT_ATTRIBUTE: _now(),
            EXPIRES_AT_ATTRIBUTE: int(time.time()) + REDIRECT_TTL_SECONDS}


def _move_row_once(table, old_key: dict, new_key: dict) -> bool:
    """One attempt to move a row: read it, then write the copy at the new key and, in the SAME transaction,
    replace the old row with a redirect marker (`movedTo`, `movedAt`, TTL) whose put is conditional on
    every attribute still having the value read. A counter event applied between the read and the write
    fails the condition (TransactionCanceled) and the caller reads again, so no counter is lost. The
    marker makes the aggregator apply a count still queued for the old path to the new path. A file with
    no row gets the marker alone (a count queued before the move would otherwise create a row at the old
    path). Returns True when a row was moved, False when there was none (or the old key is itself a
    marker: the file is not at that path)."""
    item = table.get_item(Key=old_key, ConsistentRead=True).get("Item")
    marker = _marker_item(old_key, new_key["sk"])
    if is_redirect_row(item):
        return False
    if not item:
        table.put_item(Item=marker, ConditionExpression="attribute_not_exists(pk)")
        return False
    condition, names, values = _equal_to_item(item)
    moved = dict(item)
    moved["pk"], moved["sk"] = new_key["pk"], new_key["sk"]
    leave = {"TableName": table.name, "Item": marker, "ConditionExpression": condition}
    if names:
        leave["ExpressionAttributeNames"] = names
        leave["ExpressionAttributeValues"] = values
    table.meta.client.transact_write_items(TransactItems=[
        {"Put": {"TableName": table.name, "Item": moved}},
        {"Put": leave},
    ])
    return True


MOVE_ATTEMPTS = 4
_RETRY_CODES = ("TransactionCanceledException", "ConditionalCheckFailedException")


def rekey_file_rows(database_id: str, asset_id: str, moves: Iterable[Tuple[str, str]]) -> int:
    """Move each file's usage row from its old path to its new one, attributes unchanged, and leave a
    redirect marker (`movedTo`, a TTL of `REDIRECT_TTL_SECONDS`) at the old path. A row already at the new
    path is an orphan (or an old marker: a file moved back) and is replaced. Each move is one DynamoDB
    transaction (put the copy, replace the old row with the marker only if it is unchanged since it was
    read), repeated up to `MOVE_ATTEMPTS` times when a counter event changed the row in between. A
    count queued for the old path when the move is applied is followed to the new path by the aggregator
    (`movedTo`), and `metrics/files` and `includeMetrics` never show a marker. Returns the number of rows
    moved; never raises."""
    moved = 0
    try:
        table = metrics_table()
    except Exception as error:
        logger.warning(f"Usage metrics rows not moved ({type(error).__name__})")
        return 0
    for source, destination in moves or []:
        try:
            old_pk, old_sk = file_key(database_id, asset_id, source)
            new_pk, new_sk = file_key(database_id, asset_id, destination)
            if old_sk == new_sk:
                continue
            for _ in range(MOVE_ATTEMPTS):
                try:
                    if _move_row_once(table, {"pk": old_pk, "sk": old_sk}, {"pk": new_pk, "sk": new_sk}):
                        moved += 1
                    break
                except ClientError as error:
                    if error.response.get("Error", {}).get("Code") not in _RETRY_CODES:
                        raise
        except Exception as error:
            logger.warning(f"A usage metrics row was not moved ({type(error).__name__})")
    return moved


def delete_file_rows(database_id: str, asset_id: str, file_paths: Iterable[str]) -> int:
    """Remove the usage rows of permanently deleted files, by exact path. Returns the number of paths
    submitted; never raises."""
    paths = _unique_paths(file_paths)
    if not paths:
        return 0
    try:
        table = metrics_table()
        with table.batch_writer() as batch:
            for path in paths:
                pk, sk = file_key(database_id, asset_id, path)
                batch.delete_item(Key={"pk": pk, "sk": sk})
        return len(paths)
    except Exception as error:
        logger.warning(f"Usage metrics rows of deleted files not removed ({type(error).__name__}, "
                       f"{len(paths)} file(s))")
        return 0


def set_archived(database_id: str, asset_id: str, file_paths: Iterable[str], archived: bool) -> int:
    """Flag (or unflag) the usage rows of archived (or unarchived) files, by exact path. A file with no
    row gets none. Bounded by `MAX_PATH_FLAGS_PER_REQUEST` and `PATH_FLAG_BUDGET_SECONDS`; a folder
    operation uses `sweep_prefix` instead. Returns the number of rows changed; never raises."""
    paths = _unique_paths(file_paths)[:MAX_PATH_FLAGS_PER_REQUEST]
    if not paths:
        return 0
    try:
        table = metrics_table()
    except Exception as error:
        logger.warning(f"Usage metrics rows not flagged ({type(error).__name__})")
        return 0
    at = _now()
    deadline = time.monotonic() + PATH_FLAG_BUDGET_SECONDS
    changed = 0
    for path in paths:
        if time.monotonic() > deadline:
            logger.warning("Usage metrics archive flags stopped at the time budget")
            break
        try:
            pk, sk = file_key(database_id, asset_id, path)
            changed += 1 if _flag_row(table, pk, sk, archived, at) else 0
        except Exception as error:
            logger.warning(f"A usage metrics row was not flagged ({type(error).__name__})")
    return changed


def apply_revive(database_id: str, asset_id: str, path: str, at: str) -> bool:
    """A file was written at `path` at time `at`. Clears the archive flag of the row there (a row never
    flagged is left alone, and a newer archive or unarchive wins by the `archAt` guard, so a late message
    cannot undo a later archive). If the path holds a redirect marker of an earlier move, the marker is
    cleared (only when it is not newer than the write), so counts of the new file stay at this path. The
    marker is found from the failed flag update (`ReturnValuesOnConditionCheckFailure`), so the usual case
    costs one call. Raises on a failed write (the aggregator redelivers the message)."""
    pk, sk = file_key(database_id, asset_id, path)
    table = metrics_table()
    condition = (f"attribute_exists(pk) AND attribute_not_exists({MOVED_TO_ATTRIBUTE}) AND "
                 f"(attribute_not_exists({ARCHIVED_AT_ATTRIBUTE}) OR {ARCHIVED_AT_ATTRIBUTE} <= :t) "
                 f"AND {ARCHIVED_ATTRIBUTE} = :true")
    try:
        table.meta.client.update_item(
            TableName=table.name, Key={"pk": pk, "sk": sk},
            UpdateExpression=f"SET {ARCHIVED_ATTRIBUTE} = :a, {ARCHIVED_AT_ATTRIBUTE} = :t",
            ConditionExpression=condition,
            ExpressionAttributeValues={":a": False, ":t": at, ":true": True},
            ReturnValuesOnConditionCheckFailure="ALL_OLD")
        return True
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            raise
        old = _plain_item(error.response.get("Item"))
    if is_redirect_row(old):
        try:
            # The aggregator role has no DeleteItem (least privilege): clear the marker attributes with a
            # conditional UpdateItem instead. The row stays as an empty file row that new counts fill.
            table.update_item(Key={"pk": pk, "sk": sk},
                              UpdateExpression=f"REMOVE {MOVED_TO_ATTRIBUTE}, {MOVED_AT_ATTRIBUTE}, "
                                               f"{EXPIRES_AT_ATTRIBUTE}",
                              ConditionExpression=f"attribute_exists({MOVED_TO_ATTRIBUTE}) AND "
                                                  f"{MOVED_AT_ATTRIBUTE} <= :t",
                              ExpressionAttributeValues={":t": at})
            return True
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise
    return False


_DYNAMODB_TYPES = ("S", "N", "B", "BOOL", "NULL", "M", "L", "SS", "NS", "BS")


def _plain_item(item) -> dict:
    """The attributes of an item in an error response, which carries DynamoDB JSON (`{"S": ...}`) unless
    a client already converted it, as plain values; {} when there is no item."""
    if not isinstance(item, dict):
        return {}
    plain = {}
    for name, typed in item.items():
        if isinstance(typed, dict) and len(typed) == 1 and next(iter(typed)) in _DYNAMODB_TYPES:
            plain[name] = next(iter(typed.values()))
        else:
            plain[name] = typed
    return plain


def revive_file_row(database_id: str, asset_id: str, path: str, at: Optional[str] = None) -> bool:
    """A file was created at `path` (any write path: the bucket sync calls this for every created object):
    queue the clearing of the archive flag its row may still carry from an earlier archive of the same
    path, so the live file shows again in `GET .../metrics/files`. One queue message per created object, sent
    at once (the bucket sync uses `buffer_revive` and `flush_revives` instead, which batch the sends);
    nothing is read or written here. No-op with the switch off. True when queued. Never raises."""
    try:
        if not usage_metrics_enabled() or not path or path.endswith("/"):
            return False
        return send_file_op(FILE_OP_REVIVE, database_id, asset_id, normalize_history_file_path(path), at or _now(), None)
    except Exception as error:
        logger.warning(f"A usage metrics revive was not queued ({type(error).__name__})")
        return False


# Revives collected during one invocation of the bucket sync (see `buffer_revive`): (database id, asset id,
# normalized path) -> newest event time. Flushed in batches of 10 by `flush_revives`.
_REVIVE_BUFFER: dict = {}
SEND_BATCH_SIZE = 10
# The sync is not a user request, but a flush still ends: no further batch starts after this many seconds
# and the first unreachable queue stops it (a revive lost this way leaves a row flagged archived, which the
# reconcile tool reports).
REVIVE_FLUSH_BUDGET_SECONDS = 10.0


def buffer_revive(database_id: str, asset_id: str, path: str, at: Optional[str] = None) -> bool:
    """Collect the revive of a file created at `path` for `flush_revives` (the bucket sync calls this for
    every created object and flushes once at the end of the invocation, so 10,000 created files cost 1,000
    `SendMessageBatch` calls, not 10,000 `SendMessage` calls). A path created twice in one invocation is
    one message with the newest time. No-op with the switch off. True when collected. Never raises."""
    try:
        if not usage_metrics_enabled() or not path or path.endswith("/"):
            return False
        key = (database_id, asset_id, normalize_history_file_path(path))
        when = at or _now()
        if _REVIVE_BUFFER.get(key, "") < when:
            _REVIVE_BUFFER[key] = when
        return True
    except Exception as error:
        logger.warning(f"A usage metrics revive was not collected ({type(error).__name__})")
        return False


def flush_revives() -> int:
    """Send the collected revives with `SendMessageBatch` (10 per call) and empty the buffer. Stops at the
    first batch the queue cannot be reached for or after `REVIVE_FLUSH_BUDGET_SECONDS`; entries a call
    reports as failed are counted in the log (no content). Returns the number of messages the queue took.
    Never raises."""
    pending = list(_REVIVE_BUFFER.items())
    _REVIVE_BUFFER.clear()
    if not pending:
        return 0
    sent = 0
    try:
        client, queue_url = _get_client_and_queue()
        started = time.monotonic()
        for start in range(0, len(pending), SEND_BATCH_SIZE):
            if time.monotonic() - started > REVIVE_FLUSH_BUDGET_SECONDS:
                logger.warning(f"Usage metrics revives stopped at the time budget ({len(pending) - start} left)")
                break
            chunk = pending[start:start + SEND_BATCH_SIZE]
            entries = [{"Id": str(index),
                        "MessageBody": file_op_body(FILE_OP_REVIVE, db, asset, path, when, None)}
                       for index, ((db, asset, path), when) in enumerate(chunk)]
            try:
                response = client.send_message_batch(QueueUrl=queue_url, Entries=entries)
            except Exception as error:
                logger.warning(f"Usage metrics revives not queued ({type(error).__name__}, {len(pending) - start} left)")
                break
            refused = {item.get("Id") for item in (response.get("Failed", []) or [])}
            sent += len(entries) - len(refused)
            if refused:
                # The refused entries of this call are sent once more (a throttled batch usually takes them
                # the second time); what is refused again is only counted in the log.
                again = [entry for entry in entries if entry["Id"] in refused]
                try:
                    retry = client.send_message_batch(QueueUrl=queue_url, Entries=again)
                    still = len(retry.get("Failed", []) or [])
                except Exception as error:
                    logger.warning(f"Usage metrics revive retry not queued ({type(error).__name__})")
                    still = len(again)
                sent += len(again) - still
                if still:
                    logger.warning(f"Usage metrics revives: the queue refused {still} of {len(entries)} after a retry")
    except Exception as error:
        logger.warning(f"Usage metrics revives not queued ({type(error).__name__})")
    return sent


def reset_database_row(database_id: str) -> bool:
    """Remove the database's usage row. Called when a database is created with the id of a soft-deleted one:
    creating it purges the old `<id>#deleted` record (the only permanent removal of a database), so the new
    database starts at zero instead of showing the old one's totals. The asset rows of the old database's
    archived assets stay with those assets. Returns True when the delete was sent; never raises."""
    try:
        table = metrics_table()
        table.delete_item(Key={"pk": f"D#{database_id}", "sk": "#D"})
        return True
    except Exception as error:
        logger.warning(f"Usage metrics database row not reset ({type(error).__name__})")
        return False


# ---------------------------------------------------------------------------
# Folder-wide operations
# ---------------------------------------------------------------------------

def folder_prefix(path: str) -> str:
    """A folder path in the form the rows are keyed by: one leading `/`, a trailing `/`."""
    path = path or ""
    if not path.startswith("/"):
        path = "/" + path
    return path if path.endswith("/") else path + "/"


def apply_prefix_page(op: str, database_id: str, asset_id: str, prefix: str, at: str,
                      cursor: Optional[str] = None, max_rows: Optional[int] = None,
                      deadline: Optional[float] = None) -> Optional[str]:
    """Apply `op` (archive, unarchive or delete) to the file rows under `prefix`, after `cursor` (the sort
    key of the last row done), page by page, until the rows end or `max_rows` rows are done or the
    monotonic `deadline` passes. Returns the cursor to resume after, or None when no row is left.
    Raises on a failed read or write (the caller decides: the aggregator redelivers the message)."""
    table = metrics_table()
    pk = f"A#{database_id}#{asset_id}"
    query = {
        "KeyConditionExpression": Key("pk").eq(pk) & Key("sk").begins_with("F#" + prefix),
        "ProjectionExpression": "pk, sk",
        "Limit": PAGE_ROWS,
    }
    if cursor:
        query["ExclusiveStartKey"] = {"pk": pk, "sk": cursor}
    done = 0
    while True:
        response = table.query(**query)
        rows = response.get("Items", [])
        if op == FILE_OP_DELETE:
            if rows:
                with table.batch_writer() as batch:
                    for row in rows:
                        batch.delete_item(Key={"pk": row["pk"], "sk": row["sk"]})
        else:
            for row in rows:
                _flag_row(table, row["pk"], row["sk"], op == FILE_OP_ARCHIVE, at)
        done += len(rows)
        if "LastEvaluatedKey" not in response:
            return None
        last = response["LastEvaluatedKey"]
        query["ExclusiveStartKey"] = {"pk": last["pk"], "sk": last["sk"]}
        if (max_rows is not None and done >= max_rows) or (deadline is not None and time.monotonic() > deadline):
            return last["sk"]


def file_op_body(op: str, database_id: str, asset_id: str, prefix: str, at: str, cursor: Optional[str]) -> str:
    body = {"version": MESSAGE_VERSION,
            "fileOp": {"op": op, "databaseId": database_id, "assetId": asset_id, "prefix": prefix, "at": at}}
    if cursor:
        body["fileOp"]["cursor"] = cursor
    return json.dumps(body, separators=(",", ":"), ensure_ascii=False)


def send_file_op(op: str, database_id: str, asset_id: str, prefix: str, at: str, cursor: Optional[str]) -> bool:
    """Queue the rest of a folder-wide operation. True when the queue took the message."""
    try:
        client, queue_url = _get_client_and_queue()
        client.send_message(QueueUrl=queue_url, MessageBody=file_op_body(op, database_id, asset_id, prefix, at, cursor))
        return True
    except Exception as error:
        logger.warning(f"A usage metrics folder operation was not queued ({type(error).__name__})")
        return False


def sweep_prefix(op: str, database_id: str, asset_id: str, folder: str) -> str:
    """The usage rows of every file under `folder` follow a folder-wide archive, unarchive or permanent
    delete: the first rows now, the rest through the queue. Returns `done`, `queued`, or `left` (rows
    remain and could not be queued: the switch is off, the send failed or the step failed). Never raises."""
    try:
        prefix = folder_prefix(folder)
        at = _now()
        cursor = apply_prefix_page(op, database_id, asset_id, prefix, at, None, INLINE_ROWS,
                                   time.monotonic() + INLINE_SECONDS)
        if cursor is None:
            return RESULT_DONE
        if usage_metrics_enabled() and send_file_op(op, database_id, asset_id, prefix, at, cursor):
            return RESULT_QUEUED
        logger.warning("Usage metrics rows of a folder were left for the reconcile tool")
        return RESULT_LEFT
    except Exception as error:
        logger.warning(f"Usage metrics rows of a folder were not updated ({type(error).__name__})")
        return RESULT_LEFT
