#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The trust boundary between the extractors and the commit.

The extract and Fargate roles parse hostile bytes and hold no DynamoDB access; their ``ItemResult`` reaches the commit,
which does, through the Map payload. So the commit never writes a value it took from a result unchecked: every result
is validated here against the run's own plan item, and the records the commit writes are REBUILT from the validated
fields. A record key, a table name or a Glue table input is never taken from a result:

* the ``FILE#`` key is ``dataCatalogKeys.file_record_key`` of the plan item's path and version;
* every table a result names must be one of the plan item's tables, and every part key must be a part of that table
  in this run's folder (``{assetRoot}.vams-catalog/tables/{table}/{runKey}/part-{sourceKey}-{nnnnn}.parquet``);
* the ``file_index`` row's identity columns must be this asset's and this file's, its other columns typed and bounded;
* an unknown attribute anywhere fails the item.

A result that fails is replaced by a failed item (``mapResultUnreadable``) with no rows and no parts, so nothing it
carried is written, and the file is planned again by a later run. ``validate_committed_rows`` re-checks the rows the
commit itself wrote to its intent object before a retry replays them.
"""

import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

import dataCatalogKeys
from catalogConstants import ITEM_STATUS_FAILED, ITEM_STATUS_OK, ITEM_STATUSES, REASON_MAP_RESULT_UNREADABLE
from fileIndex import FILE_INDEX_COLUMNS

RESULT_KEYS = frozenset({"status", "relativeFileKey", "versionId", "mode", "fileRow", "fileIndexRow", "tables",
                         "reason", "freshInvocation"})
FILE_ROW_KEYS = frozenset({"recordKey", "relativeFileKey", "versionId", "sourceKey", "schemaHash", "contentIdentity",
                           "tableNames", "rowCounts", "sourceSize", "sourceLastModified", "sourceETag"})
TABLE_ENTRY_KEYS = frozenset({"table", "rows", "parts", "timeColumn", "timeMin", "timeMax"})
TIME_SPAN_KEYS = ("timeColumn", "timeMin", "timeMax")
_TIME_COLUMN = re.compile(r"^[a-z_][a-z0-9_]{0,127}\Z")
PART_KEYS = frozenset({"key", "versionId", "bytes", "unchangedCopy"})
HINT_KEYS = frozenset({"recordKey", "schemaHash", "sourceSize", "sourceLastModified", "sourceETag"})
INDEX_TYPES = dict(FILE_INDEX_COLUMNS)
MODES = frozenset({"extract", "reuse", "inPlaceCheck", "indexOnly"})

MAX_INT = 2 ** 63 - 1
TEXT_MAX = 4096
LIST_MAX = 4096
# ``topic_stats`` is a JSON document (catalogTopicStats.DOCUMENT_BYTES_LIMIT).
TOPIC_STATS_MAX = 48 * 1024
PARTS_MAX = 10000
_REASON = re.compile(r"^[A-Za-z]{1,64}$")
_VERSION = re.compile(r"^[A-Za-z0-9._\-]{1,1024}$")
_IDENTITY = re.compile(r"^[A-Z0-9]{1,16}:[A-Za-z0-9+/=]{1,256}$")
_ETAG = re.compile(r"^[A-Za-z0-9\-]{0,128}$")
_HASH = re.compile(r"^[0-9a-f]{64}$")
_TABLE = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
_TIME = re.compile(r"^[0-9T:\-+.Z ]{1,64}$")


class ResultInvalid(ValueError):
    """A result breaks a rule. The message names the rule, never a value."""


def _int(value: Any, rule: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_INT:
        raise ResultInvalid(rule)
    return value


def _text(value: Any, rule: str, limit: int = TEXT_MAX) -> str:
    if not isinstance(value, str) or len(value) > limit or "\x00" in value:
        raise ResultInvalid(rule)
    return value


def _optional(value: Any, check, rule: str):
    return None if value is None else check(value, rule)


def _time(value: Any, rule: str) -> str:
    if not isinstance(value, str) or not _TIME.fullmatch(value):
        raise ResultInvalid(rule)
    return value


def _file_row(row: Any, key: str, version: str, schema_hash: str, tables: List[str]) -> Dict[str, Any]:
    if not isinstance(row, dict) or set(row) - FILE_ROW_KEYS:
        raise ResultInvalid("fileRow attributes")
    expected_key = dataCatalogKeys.file_record_key(key, version)
    if row.get("recordKey", expected_key) != expected_key or row.get("relativeFileKey", key) != key \
            or row.get("versionId", version) != version:
        raise ResultInvalid("fileRow identity")
    if row.get("sourceKey", dataCatalogKeys.source_key(key)) != dataCatalogKeys.source_key(key):
        raise ResultInvalid("fileRow sourceKey")
    if row.get("schemaHash") != schema_hash:
        raise ResultInvalid("fileRow schemaHash")
    identity = row.get("contentIdentity")
    if identity is not None and (not isinstance(identity, str) or not _IDENTITY.fullmatch(identity)):
        raise ResultInvalid("fileRow contentIdentity")
    names = row.get("tableNames") or []
    if not isinstance(names, list) or any(name not in tables for name in names) or len(set(names)) != len(names):
        raise ResultInvalid("fileRow tableNames")
    counts = row.get("rowCounts") or {}
    if not isinstance(counts, dict) or any(name not in names for name in counts):
        raise ResultInvalid("fileRow rowCounts")
    etag = row.get("sourceETag")
    if etag is not None and (not isinstance(etag, str) or not _ETAG.fullmatch(etag)):
        raise ResultInvalid("fileRow sourceETag")
    return {"recordKey": expected_key, "relativeFileKey": key, "versionId": version,
            "sourceKey": dataCatalogKeys.source_key(key), "schemaHash": schema_hash, "contentIdentity": identity,
            "tableNames": list(names), "rowCounts": {name: _int(value, "fileRow rowCounts") for name, value in
                                                    counts.items()},
            "sourceSize": _int(row.get("sourceSize", 0), "fileRow sourceSize"),
            "sourceLastModified": _optional(row.get("sourceLastModified"), _time, "fileRow sourceLastModified"),
            "sourceETag": etag}


def _index_value(name: str, kind: str, value: Any) -> Any:
    if value is None:
        return None
    rule = "fileIndexRow " + name
    if kind == "string":
        return _text(value, rule, TOPIC_STATS_MAX if name == "topic_stats" else TEXT_MAX)
    if kind == "bigint":
        if isinstance(value, bool) or not isinstance(value, int) or abs(value) > MAX_INT:
            raise ResultInvalid(rule)
        return value
    if kind == "timestamp":
        return _time(value, rule)
    if kind == "array<string>":
        if not isinstance(value, list) or len(value) > LIST_MAX:
            raise ResultInvalid(rule)
        return [_text(item, rule, 1024) for item in value]
    raise ResultInvalid(rule)


def _index_row(row: Any, key: str, version: str, context: Dict[str, str], tables: List[str]) -> Dict[str, Any]:
    if not isinstance(row, dict) or set(row) - set(INDEX_TYPES):
        raise ResultInvalid("fileIndexRow attributes")
    if (row.get("database_id") != context["databaseId"] or row.get("asset_id") != context["assetId"]
            or row.get("relative_key") != key or row.get("version_id") not in (version, None)):
        raise ResultInvalid("fileIndexRow identity")
    if row.get("schema_hash") not in (context["schemaHash"], None):
        raise ResultInvalid("fileIndexRow schema_hash")
    if any(name not in tables for name in row.get("table_names") or []):
        raise ResultInvalid("fileIndexRow table_names")
    return {name: _index_value(name, INDEX_TYPES[name], row.get(name)) for name in row}


def _tables(entries: Any, key: str, tables: List[str], asset_root: str, run_key: str) -> List[Dict[str, Any]]:
    if not isinstance(entries, list) or len(entries) > len(tables):
        raise ResultInvalid("tables")
    source_key = dataCatalogKeys.source_key(key)
    out, seen = [], set()
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) - TABLE_ENTRY_KEYS:
            raise ResultInvalid("tables attributes")
        name = entry.get("table")
        if name not in tables or name in seen or not isinstance(name, str) or not _TABLE.fullmatch(name):
            raise ResultInvalid("tables table")
        seen.add(name)
        part = re.compile("^" + re.escape(f"{asset_root}.vams-catalog/tables/{name}/{run_key}/part-{source_key}-")
                          + r"[0-9]{5}\.parquet$")
        parts = entry.get("parts") or []
        if not isinstance(parts, list) or len(parts) > PARTS_MAX:
            raise ResultInvalid("tables parts")
        clean = []
        for record in parts:
            if not isinstance(record, dict) or set(record) - PART_KEYS:
                raise ResultInvalid("part attributes")
            if not isinstance(record.get("key"), str) or not part.fullmatch(record["key"]):
                raise ResultInvalid("part key")
            if not isinstance(record.get("versionId"), str) or not _VERSION.fullmatch(record["versionId"]):
                raise ResultInvalid("part versionId")
            if record.get("unchangedCopy", False) is not False:
                raise ResultInvalid("part unchangedCopy")
            clean.append({"key": record["key"], "versionId": record["versionId"],
                          "bytes": _int(record.get("bytes", 0), "part bytes"), "unchangedCopy": False})
        clean_entry = {"table": name, "rows": _int(entry.get("rows", 0), "tables rows"), "parts": clean}
        clean_entry.update(_time_span(entry))
        out.append(clean_entry)
    return out


def _time_span(entry: Dict[str, Any]) -> Dict[str, Any]:
    """The optional time span of a table entry: all three keys or none, a column name and two integers in order."""
    present = [key for key in TIME_SPAN_KEYS if key in entry]
    if not present:
        return {}
    if len(present) != len(TIME_SPAN_KEYS):
        raise ResultInvalid("tables time span")
    column = entry["timeColumn"]
    if not isinstance(column, str) or not _TIME_COLUMN.fullmatch(column):
        raise ResultInvalid("tables time column")
    low = _int_signed(entry["timeMin"], "tables timeMin")
    high = _int_signed(entry["timeMax"], "tables timeMax")
    if low > high:
        raise ResultInvalid("tables time span")
    return {"timeColumn": column, "timeMin": low, "timeMax": high}


def _int_signed(value: Any, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not -MAX_INT - 1 <= value <= MAX_INT:
        raise ResultInvalid(what)
    return value


def validate_result(result: Any, plan_item: Optional[Dict[str, Any]], context: Dict[str, str]) -> Dict[str, Any]:
    """The checked copy of one ``ItemResult``. ``plan_item`` is the run's plan entry of the same path and version;
    ``context`` holds ``databaseId``, ``assetId``, ``assetRoot``, ``runKey`` and ``schemaHash``. Raises
    ``ResultInvalid``."""
    if not isinstance(result, dict) or set(result) - RESULT_KEYS:
        raise ResultInvalid("result attributes")
    if plan_item is None:
        raise ResultInvalid("result not planned")
    key, version = plan_item["relativeFileKey"], plan_item["versionId"]
    if result.get("relativeFileKey") != key or result.get("versionId") != version:
        raise ResultInvalid("result identity")
    status = result.get("status")
    if status not in ITEM_STATUSES:
        raise ResultInvalid("result status")
    mode = result.get("mode")
    if mode is not None and (mode not in MODES or mode != plan_item.get("mode")):
        raise ResultInvalid("result mode")
    reason = result.get("reason")
    if reason is not None and (not isinstance(reason, str) or not _REASON.fullmatch(reason)):
        raise ResultInvalid("result reason")
    fresh = result.get("freshInvocation")
    if fresh is not None and not isinstance(fresh, bool):
        raise ResultInvalid("result freshInvocation")
    tables = [name for name in plan_item.get("tableNames") or [] if isinstance(name, str) and _TABLE.fullmatch(name)]
    clean: Dict[str, Any] = {"status": status, "relativeFileKey": key, "versionId": version,
                             "mode": mode or plan_item.get("mode"), "fileRow": None, "fileIndexRow": None,
                             "tables": [], "tableNames": tables}
    if reason is not None:
        clean["reason"] = reason
    if fresh is not None:
        clean["freshInvocation"] = fresh
    if result.get("fileRow") is not None:
        clean["fileRow"] = _file_row(result["fileRow"], key, version, context["schemaHash"], tables)
    if result.get("fileIndexRow") is not None:
        clean["fileIndexRow"] = _index_row(result["fileIndexRow"], key, version, context, tables)
    if status == ITEM_STATUS_OK:
        clean["tables"] = _tables(result.get("tables") or [], key, tables, context["assetRoot"], context["runKey"])
    elif result.get("tables"):
        raise ResultInvalid("tables on an item that is not ok")
    return clean


def validate_results(results: Iterable[Dict[str, Any]], plan_items: Iterable[Dict[str, Any]],
                     context: Dict[str, str]) -> Tuple[List[Dict[str, Any]], int]:
    """``(items, rejected)``: every result checked against the plan; one that fails becomes a failed item with
    ``mapResultUnreadable`` and nothing else (no row, no part), and two results for one planned file keep the first."""
    by_key = {(item.get("relativeFileKey"), item.get("versionId")): item for item in plan_items
              if isinstance(item, dict)}
    out: List[Dict[str, Any]] = []
    seen = set()
    rejected = 0
    for result in results:
        # A key or a version that is not a string (a list or a dict is unhashable) names no planned file: the result
        # is rejected as one item and never reaches a lookup.
        ids = (result.get("relativeFileKey"), result.get("versionId")) if isinstance(result, dict) else (None, None)
        if not all(isinstance(part, str) for part in ids):
            ids = (None, None)
        plan_item = by_key.get(ids)
        try:
            if ids in seen:
                raise ResultInvalid("result repeated")
            out.append(validate_result(result, plan_item, context))
        except (ResultInvalid, ValueError, TypeError, KeyError):
            rejected += 1
            if plan_item is not None and ids not in seen:
                out.append({"status": ITEM_STATUS_FAILED, "relativeFileKey": plan_item["relativeFileKey"],
                            "versionId": plan_item["versionId"], "mode": plan_item.get("mode"),
                            "reason": REASON_MAP_RESULT_UNREADABLE, "fileRow": None, "fileIndexRow": None,
                            "tables": [], "tableNames": []})
        seen.add(ids)
    return out, rejected


def validate_hint_refresh(entries: Iterable[Any]) -> List[Dict[str, Any]]:
    """The hint refresh entries (written by the schema step) restricted to ``FILE#`` keys and the hint attributes."""
    clean = []
    for entry in entries:
        if (isinstance(entry, dict) and isinstance(entry.get("recordKey"), str)
                and entry["recordKey"].startswith("FILE#") and not set(entry) - HINT_KEYS):
            clean.append(dict(entry))
    return clean


# ---------------------------------------------------------------------------------------------------------------
# The intent object (written by the commit before its guard, replayed by a retry)
# ---------------------------------------------------------------------------------------------------------------

_FILE_KEY = re.compile(r"^FILE#[0-9a-f]{40}#[A-Za-z0-9._\-]{1,1024}$")
_FAILED_KEY = re.compile(r"^FAILED#[0-9a-f]{40}#[A-Za-z0-9._\-]{1,1024}$")
_CLAIM_KEY = re.compile(r"^CLAIM#[0-9a-f]{40}#[A-Za-z0-9._\-]{1,1024}#[0-9a-f]{64}$")
_REPROCESS_KEY = re.compile(r"^REPROCESS#[0-9a-f]{40}$")


def validate_committed_rows(rows: Dict[str, Any], asset_key: str, location_prefix: str, run_id: str,
                            execution_id: str) -> None:
    """Raise ``ResultInvalid`` unless every row the intent replays is a row of this asset and run: ``FILE#``,
    ``FAILED#``, ``CLAIM#``, ``REPROCESS#`` and ``TABLE#`` keys of their own shapes, a ``TABLE#`` row's Glue name
    built from this asset's key and its table name, and its ``glueTableInput`` Location under this asset's root."""
    import glueRegistration  # the Glue name function lives there
    if rows.get("run_id") != run_id or rows.get("execution_id") != execution_id:
        raise ResultInvalid("intent run")
    for row in rows.get("file_rows") or []:
        if not _FILE_KEY.fullmatch(str(row.get("recordKey", ""))) or row.get("recordKey") != \
                dataCatalogKeys.file_record_key(row.get("relativeFileKey", ""), row.get("versionId", "")):
            raise ResultInvalid("intent FILE# row")
    for record_key in rows.get("superseded_file_keys") or []:
        if not _FILE_KEY.fullmatch(str(record_key)):
            raise ResultInvalid("intent superseded key")
    for row in rows.get("failed_rows") or []:
        if not _FAILED_KEY.fullmatch(str(row.get("recordKey", ""))):
            raise ResultInvalid("intent FAILED# row")
    for record_key in rows.get("failed_delete_keys") or []:
        if not _FAILED_KEY.fullmatch(str(record_key)):
            raise ResultInvalid("intent FAILED# key")
    for record_key in rows.get("claim_keys") or []:
        if not _CLAIM_KEY.fullmatch(str(record_key)):
            raise ResultInvalid("intent CLAIM# key")
    for record_key in rows.get("reprocess_record_keys") or []:
        if not _REPROCESS_KEY.fullmatch(str(record_key)):
            raise ResultInvalid("intent REPROCESS# key")
    for name in rows.get("deregistered_tables") or []:
        if not isinstance(name, str) or not _TABLE.fullmatch(name):
            raise ResultInvalid("intent deregistered table")
    for entry in rows.get("hint_refresh") or []:
        if not isinstance(entry, dict) or set(entry) - HINT_KEYS or not _FILE_KEY.fullmatch(
                str(entry.get("recordKey", ""))):
            raise ResultInvalid("intent hint refresh")
    for row in rows.get("table_rows") or []:
        name = str(row.get("recordKey", ""))[len("TABLE#"):]
        if not str(row.get("recordKey", "")).startswith("TABLE#"):
            raise ResultInvalid("intent TABLE# row")
        if name == "file_index":
            if row.get("glueTableName") != "file_index" or "glueTableInput" in row:
                raise ResultInvalid("intent file_index row")
            continue
        check_table_input(row.get("glueTableInput"), asset_key, name, location_prefix, optional=True)
        if row.get("glueTableName") != glueRegistration.glue_table_name(asset_key, name):
            raise ResultInvalid("intent TABLE# glue name")


def validate_table_names(names: Any) -> None:
    """Raise ``ResultInvalid`` unless ``names`` is a list of logical table names (the intent's ``deleteTables``)."""
    if not isinstance(names, list) or any(not isinstance(name, str) or not _TABLE.fullmatch(name) for name in names):
        raise ResultInvalid("intent table names")


# What the guard may have replaced on the ASSET record, and the type each value must have for an undo to write it back.
UNDO_VALUE_TYPES = {"state": str, "lastCatalogExecutionId": str, "lastCatalogGeneration": int,
                    "lastCatalogCompletedAt": str, "dateModified": str, "schemaHash": str, "schemaSource": str,
                    "schemaVersionId": str, "failureReason": str, "failureDetail": str,
                    "failedFilesUncounted": dict,
                    "coverageCheckDue": bool, "pendingWholeAssetRunId": str, "pendingWholeAssetReason": str,
                    "pendingSince": str, "plannedAt": str, "pendingReprocessRunId": str,
                    "pendingReprocessSince": str, "pendingLaunchSentAt": str, "nextWholeAssetRunId": str,
                    "nextWholeAssetReason": str, "nextSince": str, "nextLaunchSentAt": str}
_UNDO_STATES = ("enabling", "enabled")
_TABLE_ROW_KEYS = {"recordKey", "glueTableName", "source", "location", "columnsHash", "partCount",
                   "glueTableInput", "supersededLocations", "timeColumn", "timeFirstNs", "timeLastNs"}


def validate_undo_before(before: Any, asset_key: str, location_prefix: str, execution_id: str) -> None:
    """Raise ``ResultInvalid`` unless the ``before`` snapshot of an intent holds only what the guard replaced: ASSET
    attributes of the known names and types (``state`` one of the two registered states), this run's own open-run
    entry, and ``TABLE#`` rows of this asset's own shape (key, Glue name, relative location, input)."""
    import glueRegistration
    from catalogConstants import CATALOG_ERROR_CODES
    if not isinstance(before, dict):
        raise ResultInvalid("undo snapshot")
    values, absent = before.get("set") or {}, before.get("absent") or []
    if not isinstance(values, dict) or not isinstance(absent, list):
        raise ResultInvalid("undo snapshot shape")
    for name, value in values.items():
        expected = UNDO_VALUE_TYPES.get(name)
        if expected is None or isinstance(value, bool) != (expected is bool) or not isinstance(value, expected):
            raise ResultInvalid("undo attribute")
        if name == "state" and value not in _UNDO_STATES:
            raise ResultInvalid("undo state")
        if name == "failureReason" and value not in CATALOG_ERROR_CODES:
            raise ResultInvalid("undo failure reason")
        if isinstance(value, str) and len(value) > 1024:
            raise ResultInvalid("undo value size")
    if any(name not in UNDO_VALUE_TYPES for name in absent):
        raise ResultInvalid("undo absent attribute")
    entry = before.get("openRun")
    if not isinstance(entry, dict) or entry.get("executionId") != execution_id or len(entry) > 12 or any(
            not isinstance(v, (str, int)) or isinstance(v, bool) for v in entry.values()):
        raise ResultInvalid("undo open run")
    tables = before.get("tables") or {}
    if not isinstance(tables, dict):
        raise ResultInvalid("undo tables")
    for name, row in tables.items():
        if not isinstance(name, str) or not _TABLE.fullmatch(name) or not isinstance(row, dict) \
                or set(row) - _TABLE_ROW_KEYS or row.get("recordKey") != f"TABLE#{name}":
            raise ResultInvalid("undo TABLE# row")
        location = row.get("location")
        if not isinstance(location, str) or ".." in location or location.startswith("/") or len(location) > 1024:
            raise ResultInvalid("undo TABLE# location")
        if name == "file_index":
            if row.get("glueTableName") != "file_index" or "glueTableInput" in row:
                raise ResultInvalid("undo file_index row")
        else:
            if row.get("glueTableName") != glueRegistration.glue_table_name(asset_key, name):
                raise ResultInvalid("undo TABLE# glue name")
            check_table_input(row.get("glueTableInput"), asset_key, name, location_prefix, optional=True)
        for field in ("columnsHash", "source"):
            if field in row and not isinstance(row[field], str):
                raise ResultInvalid("undo TABLE# field")
        if "partCount" in row and (not isinstance(row["partCount"], int) or isinstance(row["partCount"], bool)):
            raise ResultInvalid("undo TABLE# partCount")
        for old in row.get("supersededLocations") or []:
            if not isinstance(old, dict) or set(old) - {"location", "supersededAt"} \
                    or not isinstance(old.get("location"), str):
                raise ResultInvalid("undo superseded location")


def check_table_input(table_input: Any, asset_key: str, name: str, location_prefix: str,
                      optional: bool = False) -> None:
    """Raise ``ResultInvalid`` unless ``table_input`` names this asset's table ``name`` and a Location under the
    asset's root (``location_prefix`` is ``s3://{bucket}/{assetRoot}.vams-catalog/`` or the root itself)."""
    import glueRegistration
    if table_input is None and optional:
        return
    if not isinstance(table_input, dict) or table_input.get("Name") != glueRegistration.glue_table_name(asset_key,
                                                                                                         name):
        raise ResultInvalid("table input name")
    location = (table_input.get("StorageDescriptor") or {}).get("Location")
    if not isinstance(location, str) or not location.startswith(location_prefix) or "/../" in location:
        raise ResultInvalid("table input location")
    if set(table_input) - set(glueRegistration.TABLE_INPUT_KEYS):
        raise ResultInvalid("table input attributes")
