#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Keeps the per-file usage rows in step with the file operations (#3103).

A file's usage row (`pk = A#<db>#<asset>`, `sk = F#<path>`) follows the file:

  * move / rename: the row is re-keyed to the new path, every attribute unchanged (counters, last
    download, viewer fields); the old row is removed. Asset and database totals do not change.
  * copy: nothing here. The copy is a new file and starts at zero; the source keeps its counters.
  * archive: the row is kept and flagged `archived`, so `GET .../metrics/files` leaves it out;
    unarchive removes the flag and the counters are back unchanged.
  * permanent delete: the row is removed. Asset and database totals are history and do not change.

Every function is called by a file handler AFTER the storage operation succeeded and never raises: a
failed metrics step is logged without content (counts and the exception type only) and leaves a row
the reconcile tool (`tools/usageMetricsMigration`) reports and repairs. A file operation never fails
because of a usage row.
"""

import time
from typing import Iterable, List, Tuple

from botocore.exceptions import ClientError

from common.usageMetrics import file_key
from common.usageMetricsRead import metrics_table
from customLogging.logger import safeLogger

logger = safeLogger()

# The row attribute that hides a file from the per-file metrics list while the file is archived.
ARCHIVED_ATTRIBUTE = "archived"

# Most rows one request flags on archive, and the time it may spend on them. A prefix archive over more
# files than this leaves the rest unflagged (they still show in the per-file metrics list until the
# reconcile tool flags them); the file operation itself is complete.
MAX_ARCHIVE_FLAGS_PER_REQUEST = 2000
ARCHIVE_FLAG_BUDGET_SECONDS = 8.0


def _unique_paths(paths: Iterable[str]) -> List[str]:
    seen = set()
    result = []
    for path in paths or []:
        if isinstance(path, str) and path and not path.endswith("/") and path not in seen:
            seen.add(path)
            result.append(path)
    return result


def rekey_file_rows(database_id: str, asset_id: str, moves: Iterable[Tuple[str, str]]) -> int:
    """Move each file's usage row from its old path to its new one, attributes unchanged. A file with
    no row is skipped. A row already at the new path is an orphan (the destination did not exist) and
    is replaced. Returns the number of rows moved; never raises."""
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
            item = table.get_item(Key={"pk": old_pk, "sk": old_sk}).get("Item")
            if not item:
                continue
            item = dict(item)
            item["pk"], item["sk"] = new_pk, new_sk
            table.put_item(Item=item)
            table.delete_item(Key={"pk": old_pk, "sk": old_sk})
            moved += 1
        except Exception as error:
            logger.warning(f"A usage metrics row was not moved ({type(error).__name__})")
    return moved


def delete_file_rows(database_id: str, asset_id: str, file_paths: Iterable[str]) -> int:
    """Remove the usage rows of permanently deleted files. Returns the number of paths submitted;
    never raises."""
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
    """Flag (or unflag) the usage rows of archived (or unarchived) files. A file with no row gets none.
    Bounded by `MAX_ARCHIVE_FLAGS_PER_REQUEST` and `ARCHIVE_FLAG_BUDGET_SECONDS`. Returns the number of
    rows changed; never raises."""
    paths = _unique_paths(file_paths)[:MAX_ARCHIVE_FLAGS_PER_REQUEST]
    if not paths:
        return 0
    try:
        table = metrics_table()
    except Exception as error:
        logger.warning(f"Usage metrics rows not flagged ({type(error).__name__})")
        return 0
    deadline = time.monotonic() + ARCHIVE_FLAG_BUDGET_SECONDS
    changed = 0
    for path in paths:
        if time.monotonic() > deadline:
            logger.warning("Usage metrics archive flags stopped at the time budget")
            break
        try:
            pk, sk = file_key(database_id, asset_id, path)
            expression = f"SET {ARCHIVED_ATTRIBUTE} = :t" if archived else f"REMOVE {ARCHIVED_ATTRIBUTE}"
            kwargs = {"ExpressionAttributeValues": {":t": True}} if archived else {}
            table.update_item(Key={"pk": pk, "sk": sk}, UpdateExpression=expression,
                              ConditionExpression="attribute_exists(pk)", **kwargs)
            changed += 1
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                logger.warning(f"A usage metrics row was not flagged ({type(error).__name__})")
        except Exception as error:
            logger.warning(f"A usage metrics row was not flagged ({type(error).__name__})")
    return changed
