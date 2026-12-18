# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Coverage diff of the Asset Data Catalog (spec 6.8, Task 44a).

``run_coverage_diff`` compares what an asset's folder holds with what the catalog-state rows say was catalogued, and
repairs the difference: a file that is new or changed gets a single-file run (or, past the burst threshold, one
whole-asset run), a catalogued file that is archived or gone loses its rows and its parts (through the prune
function), a row whose part is missing gets a repair run, and parts that no row owns and a missing ``file_index``
part are handed to the prune function. Asset sync calls it on re-registration (so an asset that did not change while
the add-on was off ends ``enabled`` with no run), and the reconcile sweep calls it for an asset whose
``coverageCheckDue`` is set or whose stored root the location index does not cover yet.

The size, ETag and last-modified time of a file only *detect* a change here. They never decide that an extraction is
reusable.

Cost and safety:

* The listing of the asset root and of each table folder is paged and bounded (``MAX_LIST_PAGES``). A listing that
  does not finish inside the bound raises; the diff never acts on a partial listing, because an unlisted key would
  read as a removed file. A call that fails after it cleared ``coverageCheckDue`` sets it again.
* At most ``MAX_REMOVALS_PER_DIFF`` removed files are changed per call and at most ``MAX_CLASSIFICATIONS`` paths are
  classified (one version listing each; a row whose object is still live, because the key is excluded from the
  listing, costs a classification but never pins the window); the rest is left to the next diff, which the call asks
  for by setting ``coverageCheckDue`` again.
* A prune call that fails or times out leaves a retry signal: ``coverageCheckDue`` is set again, and ``pruneDue`` on
  the ``ASSET`` record (set before the first row is changed, removed after ``removeFiles`` succeeded) makes the next
  diff send ``removeFiles`` even though the rows it would name are gone.
* Nothing here deletes an S3 object. Removal updates catalog-state rows and asks the prune function, which deletes
  only objects the catalog wrote.
* The asset's folder is the argument. The module reads no ``baseAssetsPrefix`` and composes no key from a prefix and
  an asset id; keys another asset's nested location holds are left out.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, NamedTuple, Optional, Set

from botocore.exceptions import ClientError

from common import assetLocations
from common.addonAssetCapabilities import DATA_CATALOG_INDEXABLE_CAPABILITY_ID
from common.bucketRegistrations import bucket_status
from common.fileAttribution import nested_locations_of_asset, read_asset_row, registrations_of_bucket_id
from customLogging.logger import safeLogger

from . import dataCatalogFileRouting, dataCatalogKeys, dataCatalogState
from .dataCatalogLaunches import (
    DATA_CATALOG_BURST_COALESCE_THRESHOLD,
    REASON_COALESCED,
    LaunchContext,
    launch_single_file,
    utc_iso,
)

logger = safeLogger(service_name="AssetDataCatalogCoverageDiff")

OUTCOME_RAN = "ran"
OUTCOME_SKIPPED = "skipped"
OUTCOME_BUCKET_NOT_CONNECTED = "bucketNotConnected"

# Pages of 1,000 keys. 500 pages is half a million keys of one folder; a larger folder is reported, not diffed.
MAX_LIST_PAGES = 500
# Pages of the asset's ``FILE#`` rows (up to 1 MB each).
MAX_ROW_PAGES = 2000
MAX_REMOVALS_PER_DIFF = 500
MAX_CLASSIFICATIONS = 1500

FILE_INDEX_TABLE = "file_index"
FILE_INDEX_PART = "part-all-00000.parquet"
_FILE_ROW_ATTRIBUTES = ("recordKey", "relativeFileKey", "versionId", "#st", "tableNames", "sourceSize",
                        "sourceETag", "sourceLastModified")


class CoverageListingTooLargeError(RuntimeError):
    """A folder holds more keys, or an asset more rows, than one diff reads (``MAX_LIST_PAGES``, ``MAX_ROW_PAGES``)."""


class SourceDiff(NamedTuple):
    changed: List[str]
    removed: List[str]


class CoverageResult(NamedTuple):
    outcome: str
    launched: int
    coalesced: bool
    removed: int
    repairs: int
    orphan_part_tables: List[str]
    restored_file_index: bool


SKIPPED = CoverageResult(OUTCOME_SKIPPED, 0, False, 0, 0, [], False)
BUCKET_NOT_CONNECTED = CoverageResult(OUTCOME_BUCKET_NOT_CONNECTED, 0, False, 0, 0, [], False)


@dataclass
class CoverageContext:
    s3_client: Any
    state_table: Any
    asset_table: Any
    bucket_table: Any
    lambda_client: Any
    prune_function_name: str
    launch_ctx: LaunchContext


# --------------------------------------------------------------------------------------------------------------
# The pure comparison
# --------------------------------------------------------------------------------------------------------------

def _epoch_seconds(value: Any) -> Optional[int]:
    """A boto3 ``datetime`` or a UTC ISO 8601 string as integer epoch seconds; None when it is neither."""
    if isinstance(value, datetime):
        stamp = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return int(stamp.timestamp())
    if isinstance(value, str) and value:
        text = value[:-1] + "+00:00" if value.endswith("Z") else value
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return None
        return int((parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)).timestamp())
    return None


def _etag(value: Any) -> str:
    return str(value or "").strip('"')


def _hints_equal(listed: dict, row: dict) -> bool:
    listed_time, row_time = _epoch_seconds(listed.get("LastModified")), _epoch_seconds(row.get("sourceLastModified"))
    try:
        sizes_equal = int(listed.get("Size")) == int(row.get("sourceSize"))
    except (TypeError, ValueError):
        return False
    return (sizes_equal and _etag(listed.get("ETag")) == _etag(row.get("sourceETag"))
            and listed_time is not None and listed_time == row_time)


def diff_source_files(listed: Iterable[dict], current_rows: Iterable[dict]) -> SourceDiff:
    """``listed`` holds ``{"Key": relative path, "Size", "ETag", "LastModified"}`` of the files the catalog should
    cover; ``current_rows`` the ``current`` ``FILE#`` rows. A file with no row, or with no row whose size, ETag and
    last-modified time (to the second) equal the listing, is changed; a path with a row and no listed file is
    removed. Both lists hold relative paths, sorted."""
    rows_by_path: Dict[str, List[dict]] = {}
    for row in current_rows:
        rows_by_path.setdefault(row.get("relativeFileKey"), []).append(row)
    listed_paths: Set[str] = set()
    changed: List[str] = []
    for item in listed:
        path = item["Key"]
        listed_paths.add(path)
        if not any(_hints_equal(item, row) for row in rows_by_path.get(path, [])):
            changed.append(path)
    removed = [path for path in rows_by_path if path not in listed_paths]
    return SourceDiff(sorted(changed), sorted(removed))


def part_source_keys(keys: Iterable[str]) -> Set[str]:
    """The source keys of the part files among ``keys`` (``part-{sourceKey}-{nnnnn}.parquet``)."""
    sources: Set[str] = set()
    for key in keys:
        name = key.rsplit("/", 1)[-1]
        if not (name.startswith("part-") and name.endswith(".parquet")):
            continue
        pieces = name[len("part-"):-len(".parquet")].rsplit("-", 1)
        if len(pieces) == 2 and pieces[0] and pieces[1].isdigit():
            sources.add(pieces[0])
    return sources


# --------------------------------------------------------------------------------------------------------------
# Reads
# --------------------------------------------------------------------------------------------------------------

def _list_keys(s3_client: Any, bucket: str, prefix: str) -> List[dict]:
    """Every object under ``prefix``: ``list_objects_v2`` pages by ``ContinuationToken`` (no paginator, so a test can
    wrap the call). Raises ``CoverageListingTooLargeError`` past ``MAX_LIST_PAGES``."""
    kwargs: Dict[str, Any] = {"Bucket": bucket, "Prefix": prefix}
    items: List[dict] = []
    for _page in range(MAX_LIST_PAGES):
        page = s3_client.list_objects_v2(**kwargs)
        items.extend(page.get("Contents") or [])
        token = page.get("NextContinuationToken")
        if not page.get("IsTruncated") or not token:
            return items
        kwargs["ContinuationToken"] = token
    raise CoverageListingTooLargeError(f"the listing under one prefix did not end within {MAX_LIST_PAGES} pages")


def _current_file_rows(state_table: Any, database_id: str, asset_id: str) -> List[dict]:
    """The asset's ``current`` ``FILE#`` rows (a key condition on the prefix, a projection of the fields the
    comparison reads)."""
    kwargs: Dict[str, Any] = {
        "KeyConditionExpression": "#p = :p AND begins_with(recordKey, :f)",
        "ExpressionAttributeNames": {"#p": "databaseId:assetId", "#st": "state"},
        "ExpressionAttributeValues": {":p": dataCatalogState.partition_key(database_id, asset_id), ":f": "FILE#"},
        "ProjectionExpression": ", ".join(_FILE_ROW_ATTRIBUTES),
        "ConsistentRead": True,
    }
    rows: List[dict] = []
    for _page in range(MAX_ROW_PAGES):
        response = state_table.query(**kwargs)
        rows.extend(row for row in response.get("Items") or [] if row.get("state") == "current")
        if "LastEvaluatedKey" not in response:
            return rows
        kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]
    raise CoverageListingTooLargeError(f"the asset's file rows did not end within {MAX_ROW_PAGES} pages")


def _set_coverage_check_due(state_table: Any, database_id: str, asset_id: str) -> None:
    try:
        state_table.update_item(
            Key=dataCatalogState.catalog_state_key(database_id, asset_id, dataCatalogState.ASSET_RECORD_KEY),
            UpdateExpression="SET coverageCheckDue = :t", ConditionExpression="attribute_exists(recordKey)",
            ExpressionAttributeValues={":t": True})
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            raise


def _set_prune_due(state_table: Any, database_id: str, asset_id: str) -> None:
    try:
        state_table.update_item(
            Key=dataCatalogState.catalog_state_key(database_id, asset_id, dataCatalogState.ASSET_RECORD_KEY),
            UpdateExpression="SET pruneDue = :t", ConditionExpression="attribute_exists(recordKey)",
            ExpressionAttributeValues={":t": True})
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            raise


def _clear_prune_due(state_table: Any, database_id: str, asset_id: str) -> None:
    try:
        state_table.update_item(
            Key=dataCatalogState.catalog_state_key(database_id, asset_id, dataCatalogState.ASSET_RECORD_KEY),
            UpdateExpression="REMOVE pruneDue", ConditionExpression="attribute_exists(recordKey)")
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            raise


def _clear_coverage_check_due(state_table: Any, database_id: str, asset_id: str) -> None:
    try:
        state_table.update_item(
            Key=dataCatalogState.catalog_state_key(database_id, asset_id, dataCatalogState.ASSET_RECORD_KEY),
            # The diff answers a dead-lettered launch too, so its diagnostic time goes with the flag.
            UpdateExpression="REMOVE coverageCheckDue, launchDeadLetteredAt",
            ConditionExpression="attribute_exists(recordKey)")
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            raise


# --------------------------------------------------------------------------------------------------------------
# The diff
# --------------------------------------------------------------------------------------------------------------

def _listed_source_files(ctx: CoverageContext, bucket: str, asset_root: str, registration: dict, nested: Any,
                         catalog_table_folders: List[str]) -> List[dict]:
    """The files of the asset's folder the catalog should cover, as ``{"Key": relative path, ...hints}``."""
    kept: List[dict] = []
    for item in _list_keys(ctx.s3_client, bucket, asset_root):
        key = item["Key"]
        if dataCatalogFileRouting.skip_reason_for_key(key, registration):
            continue
        if nested.holder(key) is not None:
            continue
        path = assetLocations.relative_path_in(asset_root, key)
        if path is None or dataCatalogKeys.has_empty_segment(path) or not dataCatalogKeys.is_canonical_relative_key(path):
            continue
        if path.startswith(dataCatalogFileRouting.CATALOG_RELATIVE_PREFIX) and not any(
                path.startswith(folder) for folder in catalog_table_folders):
            continue
        kept.append({"Key": path, "Size": item.get("Size"), "ETag": item.get("ETag"),
                     "LastModified": item.get("LastModified")})
    return kept


def _prune(ctx: CoverageContext, database_id: str, asset_id: str, payload: dict) -> None:
    """One prune call. A failure or a timeout (``PruneInvokeError``) asks for another diff and is raised."""
    try:
        dataCatalogFileRouting.invoke_prune(ctx.lambda_client, ctx.prune_function_name, payload)
    except dataCatalogFileRouting.PruneInvokeError:
        try:
            _set_coverage_check_due(ctx.state_table, database_id, asset_id)
        except Exception:  # noqa: BLE001 - the original failure is the one to raise
            logger.warning("The coverage request could not be set after a failed prune call")
        raise


def run_coverage_diff(ctx: CoverageContext, database_id: str, asset_id: str, asset_root: str) -> CoverageResult:
    """Diff one asset (see the module docstring). ``asset_root`` is the asset's stored folder key with no leading
    ``/``. Returns ``skipped`` unless the asset is live, carries the capability and its record is ``enabling`` or
    ``enabled``, and ``bucketNotConnected`` while its bucket registration is not active (nothing is listed,
    launched or removed)."""
    asset_row, archived = read_asset_row(ctx.asset_table, database_id, asset_id, False)
    record = dataCatalogState.get_asset_record(ctx.state_table, database_id, asset_id)
    if (asset_row is None or archived
            or DATA_CATALOG_INDEXABLE_CAPABILITY_ID not in (asset_row.get("assetCapabilities") or [])
            or record is None
            or record.get("state") not in (dataCatalogState.STATE_ENABLING, dataCatalogState.STATE_ENABLED)):
        return SKIPPED
    registrations = registrations_of_bucket_id(ctx.bucket_table, asset_row.get("bucketId"))
    registration = registrations[0] if registrations else None
    if registration is None or bucket_status(registration) != "active":
        return BUCKET_NOT_CONNECTED
    bucket = registration.get("bucketName")

    # Cleared before the listing, so a cause that sets it again while the diff runs is kept.
    was_due = bool(record.get("coverageCheckDue"))
    _clear_coverage_check_due(ctx.state_table, database_id, asset_id)
    try:
        return _diff(ctx, database_id, asset_id, asset_root, asset_row, record, registration, bucket)
    except CoverageListingTooLargeError:
        raise                                         # a repeat would list the same half million keys again
    except Exception:
        # A diff that did not finish must not lose the request for one (best effort: a second failure is logged).
        if was_due:
            try:
                _set_coverage_check_due(ctx.state_table, database_id, asset_id)
            except Exception:  # noqa: BLE001
                logger.warning("The coverage request could not be restored after a failed diff")
        raise


def _diff(ctx: CoverageContext, database_id: str, asset_id: str, asset_root: str, asset_row: dict, record: dict,
          registration: dict, bucket: str) -> CoverageResult:
    launch_ctx = ctx.launch_ctx
    now_iso = utc_iso(launch_ctx.now)
    nested = nested_locations_of_asset(ctx.asset_table, ctx.bucket_table, asset_row, bucket)
    table_rows = dataCatalogState.query_table_records(ctx.state_table, database_id, asset_id)
    catalog_table_folders = ["/" + str(row.get("location")) for row in table_rows
                             if row.get("source") == "catalog" and str(row.get("location") or "").endswith("/")]

    listed = _listed_source_files(ctx, bucket, asset_root, registration, nested, catalog_table_folders)
    rows = _current_file_rows(ctx.state_table, database_id, asset_id)
    difference = diff_source_files(listed, rows)

    launched, coalesced, removed, repairs = 0, False, 0, 0
    needs_next_pass = False

    # New and changed files.
    if len(difference.changed) > DATA_CATALOG_BURST_COALESCE_THRESHOLD:
        outcome = dataCatalogState.send_whole_asset_run(
            ctx.state_table, launch_ctx.sqs_client, launch_ctx.queue_url, database_id, asset_id, REASON_COALESCED,
            now_iso)
        # ``absorbed`` means a waiting run (one that has not listed the asset) will see the files; a pending run that
        # has listed it already makes this the asset's next run (``queuedNext``).
        coalesced = outcome is not None
    else:
        for path in difference.changed:
            truth = dataCatalogFileRouting.classify_key_truth(ctx.s3_client, bucket,
                                                              dataCatalogKeys.object_key(asset_root, path))
            if truth.state != dataCatalogFileRouting.LIVE:
                continue  # the file went away since the listing; its removal is the next diff's
            outcome = launch_single_file(launch_ctx, database_id, asset_id, path, truth.current_version_id or "",
                                         dataCatalogFileRouting.REASON_UPLOAD, event_time=now_iso)
            # An upload is batched into the asset's waiting whole-asset run: ``coalesced`` when this call put that
            # run on the queue, ``absorbed`` when a waiting run already covers the file. Either way it is launched.
            if outcome in ("sent", "coalesced", "absorbed"):
                launched += 1
            if outcome == "coalesced":
                coalesced = True

    # Files whose rows are current and whose object is archived or gone.
    removed_paths: List[str] = []
    classified = 0
    for path in difference.removed:
        if classified >= MAX_CLASSIFICATIONS or len(removed_paths) >= MAX_REMOVALS_PER_DIFF:
            needs_next_pass = True
            break
        classified += 1
        truth = dataCatalogFileRouting.classify_key_truth(ctx.s3_client, bucket,
                                                          dataCatalogKeys.object_key(asset_root, path))
        if truth.state == dataCatalogFileRouting.LIVE:
            continue  # excluded from the listing (a nested location, a reserved folder), not removed
        if not removed_paths and not record.get("pruneDue"):
            _set_prune_due(ctx.state_table, database_id, asset_id)   # before the first row changes
        dataCatalogFileRouting.apply_file_removal(ctx.state_table, database_id, asset_id, path,
                                                  truth.state == dataCatalogFileRouting.ARCHIVED, launch_ctx.now)
        removed_paths.append(path)
    if removed_paths or record.get("pruneDue"):
        generation = record.get("generation")
        _prune(ctx, database_id, asset_id,
               {"operation": "removeFiles", "databaseId": database_id, "assetId": asset_id,
                "relativeFileKeys": sorted(removed_paths), "tableNames": [],
                "generationSeen": int(generation) if generation is not None else None})
        _clear_prune_due(ctx.state_table, database_id, asset_id)
        removed = len(removed_paths)

    # Parts: a current row with no part, parts no current row owns, a missing file_index part.
    removed_set = set(removed_paths)
    repair_paths, orphan_tables, restore_index = _check_parts(
        ctx, database_id, asset_id, asset_root, bucket, table_rows,
        [row for row in rows if row.get("relativeFileKey") not in removed_set])
    for path, version_id in repair_paths:
        if launch_single_file(launch_ctx, database_id, asset_id, path, version_id,
                              dataCatalogFileRouting.REASON_CATALOG_EDIT, event_time=now_iso) == "sent":
            repairs += 1
    if orphan_tables:
        generation = record.get("generation")
        _prune(ctx, database_id, asset_id,
               {"operation": "removeFiles", "databaseId": database_id, "assetId": asset_id,
                "relativeFileKeys": [], "tableNames": orphan_tables,
                "generationSeen": int(generation) if generation is not None else None})
    if restore_index:
        _prune(ctx, database_id, asset_id,
               {"operation": "restoreFileIndex", "databaseId": database_id, "assetId": asset_id})
    if needs_next_pass:
        _set_coverage_check_due(ctx.state_table, database_id, asset_id)
    return CoverageResult(OUTCOME_RAN, launched, coalesced, removed, repairs, orphan_tables, restore_index)


def _check_parts(ctx: CoverageContext, database_id: str, asset_id: str, asset_root: str, bucket: str,
                 table_rows: List[dict], rows: List[dict]):
    """``(repairs, orphan tables, restore file_index)``. A repair is the ``(path, version)`` of a current row that
    lists an ``extract`` table whose current folder holds no part for it."""
    repairs: List[tuple] = []
    orphans: List[str] = []
    restore_index = False
    for table_row in table_rows:
        table = str(table_row.get("recordKey", ""))[len("TABLE#"):]
        location = table_row.get("location")
        if not table or not isinstance(location, str) or not location.endswith("/"):
            continue
        if table == FILE_INDEX_TABLE:
            listing = ctx.s3_client.list_objects_v2(Bucket=bucket, Prefix=asset_root + location + FILE_INDEX_PART,
                                                    MaxKeys=1)
            if not (listing.get("Contents") or []):
                restore_index = True
            continue
        if table_row.get("source") != "extract":
            continue
        parts = part_source_keys(item["Key"] for item in _list_keys(ctx.s3_client, bucket, asset_root + location))
        fed = [row for row in rows if table in (row.get("tableNames") or [])]
        owned: Set[str] = set()
        for row in fed:
            source = dataCatalogKeys.source_key(row["relativeFileKey"])
            owned.add(source)
            if source not in parts:
                repairs.append((row["relativeFileKey"], row["versionId"]))
        if parts - owned:
            orphans.append(table)
    return sorted(repairs), sorted(orphans), restore_index
