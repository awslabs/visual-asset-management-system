#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The plan of a catalog run (ResolveSchemaTask): which files need work and how.

Pure apart from the reads ``reuse_lookup`` makes (HEAD and list calls the caller supplies). Every key is built with
``dataCatalogKeys``: this module slices the asset root off a listed key and never strips slashes, so ``//x.csv`` is
never read as ``/x.csv``.

A plan item has one of five modes. ``skip`` is counted and not mapped; ``reuse`` copies the parts of a catalogued
source version; ``extract`` decodes the file into its table; ``inPlaceCheck`` validates a file of an ``inPlace``
or ``catalog`` table against its declared columns and writes nothing; ``indexOnly`` writes the ``file_index`` row.
"""

import copy
import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import catalogFailures
import dataCatalogKeys
from catalogConstants import REASON_IN_PLACE_NOT_EXCLUSIVE
from catalogInference import ListedFile, match_table
from dataCatalogKeys import has_empty_segment, is_canonical_relative_key
from folderExclusivity import check_exclusive
from schemaEvolution import ADDITIVE, classify_column_change

PLAN_MODES = ("skip", "reuse", "extract", "inPlaceCheck", "indexOnly")
MODE_SKIP, MODE_REUSE, MODE_EXTRACT, MODE_IN_PLACE_CHECK, MODE_INDEX_ONLY = PLAN_MODES

CATALOG_PREFIX = "/.vams-catalog/"
PREVIEW_MARKER = ".previewFile."
# The folder names VAMS keeps for its own data (backend common/s3PathPatterns.RESERVED_S3_PREFIX_FOLDERS; a drift
# test compares the two). A key with one of them as a path segment is system data and never a file of the asset.
RESERVED_SEGMENTS = frozenset({"pipeline", "pipelines", "preview", "previews", "temp-upload", "temp-uploads",
                               "workspace", "workspaces"})
REASON_REPROCESS = "reprocess"
REASON_CATALOG_EDIT = "catalogEdit"
FILE_RECORD_PREFIX = "FILE#"
STATE_CURRENT = "current"
# A file row the commit records for a file version whose extraction failed (the extractor and the commit step write it). The plan keeps
# planning such a file, but after every file not yet attempted, so failing files cannot hold the head of every run.
STATE_FAILED = "failed"
# The failed-file markers (``FAILED#{sha1(path)}#{version}``) the commit writes, read into the plan beside the
# ``FILE#`` rows; their lifecycle (stale, final) is ``catalogFailures``'. A final, fresh marker leaves the file out
# until it changes, the schema, the extractor code or the limits change, the marker expires, or a reprocess forces
# it; any other failure is planned again, after every file not yet tried.
FAILED_RECORD_PREFIX = "FAILED#"
FAILED_ATTEMPTS_MAX = catalogFailures.FAILED_ATTEMPTS_MAX
REASON_PREVIOUSLY_FAILED = "previouslyFailed"
REASON_PART_NAME_COLLISION = "partNameCollision"
WRITING_MODES = ("extract", "reuse")
ROUTE_LAMBDA = "lambda"
ROUTE_FARGATE = "fargate"
CONTAINER_FORMATS = ("mcap", "bag", "db3")
STRONG_IDENTITIES = ("SHA256:", "SHA1:")


@dataclass(frozen=True)
class PlanFile:
    """One object version the run considers. ``etag`` and ``last_modified`` are change hints, never identity."""

    relative_key: str
    version_id: str
    size: int
    last_modified: Any = None
    etag: str = ""

    def as_listed(self) -> ListedFile:
        return ListedFile(self.relative_key, self.version_id, self.size, self.last_modified)


@dataclass
class ListedKeys:
    relative_keys: List[str] = field(default_factory=list)
    empty_segment: List[str] = field(default_factory=list)
    nested: int = 0


@dataclass
class ExclusivityResult:
    document: Dict[str, Any]
    tables_to_deregister: List[Dict[str, str]]


@dataclass
class ColumnClassification:
    column_changes: Dict[str, str]
    additive_only: bool


@dataclass
class Plan:
    items: List[Dict[str, Any]]
    counts: Dict[str, int]
    hint_refresh: Dict[str, Dict[str, Any]]
    tables_to_deregister: List[Dict[str, str]]
    column_changes: Dict[str, str]
    # Files the plan could not process (a data condition of the file's own key), reported with ``unreadableFile``.
    skipped: List[Dict[str, str]] = field(default_factory=list)


# ---------------------------------------------------------------------------------------------------------------
# Listing
# ---------------------------------------------------------------------------------------------------------------

def has_dot_segment(relative_key: str) -> bool:
    """True when a ``/``-separated segment of the path is ``.`` or ``..``. S3 accepts such keys (an external
    producer can write one); a catalog key never holds one."""
    return any(segment in (".", "..") for segment in relative_key.split("/"))


def is_uncatalogable_path(relative_key: str) -> bool:
    """A path the catalog cannot key: an empty segment (``//``) or a ``.`` or ``..`` segment. Such a path is left out
    of a run and recorded as a skip; it never ends a run. There is one skip reason for a path that
    cannot be keyed, ``emptySegment``, and that reason is used for both."""
    return has_empty_segment(relative_key) or has_dot_segment(relative_key)


def listed_relative_keys(asset_root: str, s3_keys: Iterable[str], exclude_locations: Sequence[str]) -> ListedKeys:
    """Turn listed S3 keys into the run's files. For each key, in order: a key that starts with an
    ``exclude_locations`` entry belongs to a nested asset and is counted in ``nested``; the path is
    ``canonical_relative_key(asset_root, key)`` (the root sliced off, one leading ``/``, nothing stripped); a path
    with an empty segment goes to ``empty_segment`` (listing order) and is left out; every other path is in
    ``relative_keys``. Raises ``ValueError`` for a key outside the root."""
    result = ListedKeys()
    for key in s3_keys:
        if any(key.startswith(location) for location in exclude_locations):
            result.nested += 1
            continue
        path = dataCatalogKeys.canonical_relative_key(asset_root, key)
        if is_uncatalogable_path(path):
            result.empty_segment.append(path)
            continue
        result.relative_keys.append(path)
    return result


def is_system_or_marker(relative_key: str) -> bool:
    """True for a key that is not a file of the asset: a folder marker, the init marker, a ``.previewFile.``
    object or a key with a reserved folder name as a path segment."""
    if relative_key.endswith("/") or relative_key.endswith("/init"):
        return True
    if PREVIEW_MARKER in relative_key:
        return True
    return any(segment in RESERVED_SEGMENTS for segment in relative_key.split("/"))


def candidate_keys(relative_keys: Iterable[str]) -> List[str]:
    """The keys the run considers: outside ``.vams-catalog/``, and not a marker, a preview or system data."""
    return [key for key in relative_keys
            if not key.startswith(CATALOG_PREFIX) and not is_system_or_marker(key) and not is_uncatalogable_path(key)
            and is_canonical_relative_key(key)]


def exclusivity_keys(relative_keys: Iterable[str]) -> List[str]:
    """The keys folder exclusivity is judged on: every key under the root outside ``.vams-catalog/``, folder markers
    dropped and nothing else excluded (a ``.previewFile.`` object counts)."""
    return [key for key in relative_keys if not key.startswith(CATALOG_PREFIX) and not key.endswith("/")]


# ---------------------------------------------------------------------------------------------------------------
# Documents
# ---------------------------------------------------------------------------------------------------------------

def columns_hash(table: Dict[str, Any]) -> str:
    """The hash of a table's columns in declaration order (name, type and nullability). Written to
    ``TABLE#.columnsHash`` at commit."""
    payload = json.dumps([{"name": c["name"], "type": c["type"], "nullable": c.get("nullable", True)}
                          for c in table["columns"]], separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def apply_exclusivity(document: Dict[str, Any], schema_source: str, all_keys: Sequence[str]) -> ExclusivityResult:
    """Re-check every ``inPlace`` table's folder exclusivity. A table whose folder is not exclusive is
    left out of a ``user`` document and listed in ``tables_to_deregister``; in an ``inferred`` document it becomes
    an ``extract`` table. The input document is not changed."""
    planning = copy.deepcopy(document)
    deregister: List[Dict[str, str]] = []
    kept: List[Dict[str, Any]] = []
    for table in planning.get("tables", []):
        if table.get("source") == "inPlace":
            prefix = "/" + table["location"]
            below = [key for key in all_keys if key.startswith(prefix)]
            if check_exclusive(table, below) is not None:
                if schema_source == "user":
                    deregister.append({"table": table["name"], "reason": REASON_IN_PLACE_NOT_EXCLUSIVE})
                    continue
                table["source"] = "extract"
        kept.append(table)
    planning["tables"] = kept
    return ExclusivityResult(planning, deregister)


def classify_columns(previous_document: Optional[Dict[str, Any]], document: Dict[str, Any]) -> ColumnClassification:
    """Classify the column change of each ``extract`` table present in both documents whose ``columns_hash``
    differs. ``additive_only`` is true when every change is additive and the previous document with those tables'
    columns replaced by the current ones has the current ``schemaHash``: nothing else about the schema changed, so
    existing parts stay valid (Parquet columns resolve by name)."""
    if previous_document is None:
        return ColumnClassification({}, False)
    previous_by_name = {t["name"]: t for t in previous_document.get("tables", [])}
    changes: Dict[str, str] = {}
    for table in document.get("tables", []):
        old = previous_by_name.get(table["name"])
        if old is None or table.get("source") != "extract" or old.get("source") != "extract":
            continue
        if columns_hash(old) != columns_hash(table):
            changes[table["name"]] = classify_column_change(old, table)
    if not changes or any(value != ADDITIVE for value in changes.values()):
        return ColumnClassification(changes, False)
    current_by_name = {t["name"]: t for t in document.get("tables", [])}
    carried = copy.deepcopy(previous_document)
    for table in carried.get("tables", []):
        if table["name"] in changes:
            table["columns"] = copy.deepcopy(current_by_name[table["name"]]["columns"])
    return ColumnClassification(changes, dataCatalogKeys.schema_hash(carried) == dataCatalogKeys.schema_hash(document))


# ---------------------------------------------------------------------------------------------------------------
# The plan
# ---------------------------------------------------------------------------------------------------------------

def _iso(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def table_names_for(document: Dict[str, Any], table: Dict[str, Any]) -> List[str]:
    """The tables a file belongs to: its owner (the first table whose ``match`` fits) and, for a container format,
    the topic tables that share the owner's location, format and ``match``."""
    names = [table["name"]]
    if table.get("format") in CONTAINER_FORMATS:
        names.extend(other["name"] for other in document.get("tables", [])
                     if other is not table and other.get("format") == table.get("format")
                     and other.get("location") == table.get("location") and other.get("match") == table.get("match"))
    return names


def _is_current(row: Dict[str, Any]) -> bool:
    return row.get("state", STATE_CURRENT) == STATE_CURRENT


def _hint_attributes(file: PlanFile) -> Dict[str, Any]:
    return {"sourceSize": file.size, "sourceLastModified": _iso(file.last_modified), "sourceETag": file.etag}


def _reuse_from(file: PlanFile, document: Dict[str, Any], schema_hash: str, rows: List[Dict[str, Any]],
                reuse_lookup: Any, context: Dict[str, str]) -> Optional[Dict[str, Any]]:
    """The source a file's parts can be copied from, or ``None``: the catalogued version the pinned version's
    ``vams-change*from`` keys name, or an archived row for the key. The source row's ``schemaHash`` must equal the
    current one, its parts must be readable and its content identity must equal the file's."""
    candidates: List[Tuple[Dict[str, str], Dict[str, Any]]] = []
    stamp = reuse_lookup.source_stamp(file.relative_key, file.version_id)
    if stamp:
        row = reuse_lookup.source_row(stamp["databaseId"], stamp["assetId"], stamp["relativeFileKey"],
                                      stamp["versionId"])
        if row:
            candidates.append((stamp, row))
    for row in rows:
        if row.get("state") == "archived":
            candidates.append(({"databaseId": context["databaseId"], "assetId": context["assetId"],
                                "relativeFileKey": file.relative_key, "versionId": row.get("versionId", "")}, row))
    for source, row in candidates:
        if row.get("schemaHash") != schema_hash:
            continue
        identity = reuse_lookup.content_identity(file.relative_key, file.version_id)
        if not identity or row.get("contentIdentity") != identity:
            continue
        if source["assetId"] != context.get("assetId") or source["databaseId"] != context.get("databaseId"):
            # The source is named by S3 user metadata, which whoever can write the object can set, so another
            # asset's parts are copied only from the same database and only on a cryptographic identity (a CRC
            # can be forged by someone who knows the source's value).
            if source["databaseId"] != context.get("databaseId") or not identity.startswith(STRONG_IDENTITIES):
                continue
        locations = reuse_lookup.part_locations(row, source)
        if locations:
            return {"databaseId": source["databaseId"], "assetId": source["assetId"],
                    "relativeFileKey": source["relativeFileKey"], "versionId": source["versionId"],
                    "locations": locations}
    return None


DATA_ERRORS = (ValueError, KeyError, TypeError, AttributeError, IndexError, OverflowError, RecursionError,
               UnicodeError)
REASON_UNREADABLE = "unreadableFile"
SKIP_ENTRIES_MAX = 1000


def _printable(text: Any) -> str:
    """The text of a key that could not be planned, made safe to serialise (lone surrogates and the like)."""
    try:
        return str(text).encode("utf-8", "replace").decode("utf-8")
    except Exception:  # noqa: BLE001 - nothing about a key may raise out of the plan
        return ""


@dataclass(frozen=True)
class FailureContext:
    """What a marker is compared with: the time, this image's extractor version and the deployment's limits."""

    now: int
    extractor_version: str
    limits_fingerprint: str


def current_failure_context() -> FailureContext:
    import time
    return FailureContext(int(time.time()), catalogFailures.extractor_version(),
                          catalogFailures.limits_fingerprint())


def _previously_failed(file: PlanFile, rows: List[Dict[str, Any]], schema_hash: str, reuse_lookup: Any,
                       failures: FailureContext) -> bool:
    """A fresh, final marker at this version, or at another version with the same strong content identity (a
    SHA-256 or SHA-1 checksum: a CRC can be forged by appending bytes), under this schema."""
    current_versions = [r.get("versionId") for r in rows if _is_current(r)
                        and str(r.get("recordKey", "")).startswith(FILE_RECORD_PREFIX)]
    failed = [r for r in rows if r.get("state") == STATE_FAILED and r.get("schemaHash") == schema_hash
              and str(r.get("recordKey", "")).startswith(FAILED_RECORD_PREFIX)
              and not catalogFailures.is_stale(r, failures.now, failures.extractor_version,
                                               failures.limits_fingerprint, current_versions)
              and catalogFailures.is_final(r)]
    if any(r.get("versionId") == file.version_id for r in failed):
        return True
    others = [r for r in failed if str(r.get("contentIdentity") or "").startswith(STRONG_IDENTITIES)]
    if not others:
        return False
    identity = reuse_lookup.content_identity(file.relative_key, file.version_id)
    return bool(identity) and any(r.get("contentIdentity") == identity for r in others)


def _plan_file(file: PlanFile, document: Dict[str, Any], schema_hash: str, file_rows: Dict[str, List[Dict[str, Any]]],
               reason: str, repair_key: Optional[str], reuse_lookup: Any, additive_carry_from: Optional[str],
               context: Dict[str, str], failures: Optional[FailureContext] = None
               ) -> Tuple[str, Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """``("skip", None, hint_refresh_or_None)``, ``("failed", None, None)`` (a final failure, unchanged) or
    ``("item", item, None)`` for one file."""
    key = file.relative_key
    rows = file_rows.get(key, [])
    forced = reason == REASON_REPROCESS or (reason == REASON_CATALOG_EDIT and key == repair_key)
    if not forced and match_table(document, key) is not None and \
            _previously_failed(file, rows, schema_hash, reuse_lookup, failures or current_failure_context()):
        return "failed", None, None
    if not forced:
        same = [r for r in rows if _is_current(r) and r.get("versionId") == file.version_id]
        if any(r.get("schemaHash") == schema_hash for r in same):
            return "skip", None, None
        carried = [r for r in same if additive_carry_from and r.get("schemaHash") == additive_carry_from]
        if carried:
            return "skip", None, {"recordKey": carried[0]["recordKey"], "schemaHash": schema_hash}
        others = [r for r in rows if _is_current(r) and r.get("versionId") != file.version_id
                  and r.get("schemaHash") == schema_hash and r.get("contentIdentity")]
        if others:
            identity = reuse_lookup.content_identity(key, file.version_id)
            match = next((r for r in others if identity and r.get("contentIdentity") == identity), None)
            if match is not None:
                return "skip", None, dict(_hint_attributes(file), recordKey=match["recordKey"])
    table = match_table(document, key)
    item: Dict[str, Any] = {"relativeFileKey": key, "versionId": file.version_id, "size": file.size,
                            "lastModified": _iso(file.last_modified), "sourceKey": dataCatalogKeys.source_key(key),
                            "tableNames": []}
    if table is None:
        item["mode"] = MODE_INDEX_ONLY
    elif table.get("source") == "extract":
        item["tableNames"] = table_names_for(document, table)
        reuse = None if forced else _reuse_from(file, document, schema_hash, rows, reuse_lookup, context)
        if reuse:
            item["mode"], item["reuseFrom"] = MODE_REUSE, reuse
        else:
            item["mode"] = MODE_EXTRACT
    else:
        item["mode"] = MODE_IN_PLACE_CHECK
        item["tableNames"] = [table["name"]]
    return "item", item, None


def _failed_before(item: Dict[str, Any], file_rows: Dict[str, List[Dict[str, Any]]]) -> bool:
    """Whether this file version's extraction failed in an earlier run (a ``failed`` row at its version)."""
    return any(row.get("state") == STATE_FAILED and row.get("versionId") == item.get("versionId")
               for row in file_rows.get(item.get("relativeFileKey", ""), []))


def cap_run_items(items: Sequence[Dict[str, Any]], file_rows: Dict[str, List[Dict[str, Any]]], lambda_max: int,
                  fargate_max: int, fargate_size_limit: Optional[int]) -> Tuple[List[Dict[str, Any]],
                                                                                  List[Dict[str, Any]]]:
    """``(run_items, later)``: the items this run plans and the items left for a later run, both in plan order
    within their group.

    An item is Fargate-routed when the extractor is on (``fargate_size_limit`` is the Lambda size limit in bytes)
    and it extracts a file larger than the limit; at most ``fargate_max`` of those run, placed first so they start
    in the Map's first wave. At most ``lambda_max`` other items run. Within each group, files whose extraction
    failed at the same version in an earlier run come after every other file, so they cannot starve the rest. Each
    run item carries ``plannedRoute`` (``fargate`` or ``lambda``), the cap it was counted against."""
    def fargate_routed(item: Dict[str, Any]) -> bool:
        return (fargate_size_limit is not None and item.get("mode") == MODE_EXTRACT
                and int(item.get("size") or 0) > fargate_size_limit)

    def ordered(group: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return [i for i in group if not _failed_before(i, file_rows)] + [i for i in group if _failed_before(i, file_rows)]

    large = ordered([i for i in items if fargate_routed(i)])
    small = ordered([i for i in items if not fargate_routed(i)])
    chosen = large[:max(0, fargate_max)] + small[:max(1, lambda_max)]
    kept = {id(i) for i in chosen}
    later = [i for i in items if id(i) not in kept]
    # The route each run item was counted under. claimAndRoute may skip an item but never sends a ``lambda`` item
    # to Fargate: the caps bound the run only if the routes match what they counted.
    fargate_count = min(len(large), max(0, fargate_max))
    return ([dict(i, plannedRoute=ROUTE_FARGATE) for i in chosen[:fargate_count]]
            + [dict(i, plannedRoute=ROUTE_LAMBDA) for i in chosen[fargate_count:]]), later


def bounded_skips(entries: List[Dict[str, str]]) -> List[Dict[str, Any]]:
    """At most ``SKIP_ENTRIES_MAX`` entries, then one ``{moreSkipped, reason}`` entry per reason for the rest."""
    kept: List[Dict[str, Any]] = list(entries[:SKIP_ENTRIES_MAX])
    more: Dict[str, int] = {}
    for entry in entries[SKIP_ENTRIES_MAX:]:
        more[entry["reason"]] = more.get(entry["reason"], 0) + 1
    kept.extend({"moreSkipped": count, "reason": reason} for reason, count in sorted(more.items()))
    return kept


def _without_source_key_collisions(items: List[Dict[str, Any]], file_rows: Dict[str, List[Dict[str, Any]]],
                                   plan_skips: List[Dict[str, str]]) -> List[Dict[str, Any]]:
    """Leave out every writing item whose source key (12 hex of its path hash, the part-name stem) is already the
    source key of another file of the asset: a catalogued file (a ``current`` row) or an earlier item of this plan.
    Two such files would write the same part names, and the second would replace the first."""
    owner: Dict[str, str] = {}
    for relative_key, rows in sorted(file_rows.items()):
        if relative_key and any(_is_current(r) for r in rows if str(r.get("recordKey", "")).startswith(FILE_RECORD_PREFIX)
                                or "recordKey" not in r):
            try:
                owner.setdefault(dataCatalogKeys.source_key(relative_key), relative_key)
            except ValueError:
                continue
    kept = []
    for item in items:
        if item.get("mode") not in WRITING_MODES:
            kept.append(item)
            continue
        holder = owner.setdefault(item["sourceKey"], item["relativeFileKey"])
        if holder != item["relativeFileKey"]:
            plan_skips.append({"relativeFileKey": item["relativeFileKey"], "reason": REASON_PART_NAME_COLLISION})
            continue
        kept.append(item)
    return kept


def build_plan(files: Sequence[PlanFile], document: Dict[str, Any], schema_hash: str,
               file_rows: Dict[str, List[Dict[str, Any]]], reason: str, repair_key: Optional[str],
               reuse_lookup: Any, additive_carry_from: Optional[str] = None,
               context: Optional[Dict[str, str]] = None,
               tables_to_deregister: Optional[List[Dict[str, str]]] = None,
               column_changes: Optional[Dict[str, str]] = None,
               failures: Optional[FailureContext] = None) -> Plan:
    """One plan item per file that needs work, and the counts of the rest.

    ``file_rows`` maps a ``relativeFileKey`` to its ``FILE#`` rows. A ``current`` row for the same key and version
    and ``schemaHash`` makes the file a skip; so does a row of another version with an equal ``contentIdentity`` and
    ``schemaHash`` (the key is then in ``hint_refresh`` with the new version's hints). With ``additive_carry_from``
    (the previous ``schemaHash``, passed only when the change was additive) a current row of the same version under
    that hash is a skip too, and the key joins ``hint_refresh`` with the new ``schemaHash``. ``reason`` ``reprocess``
    forces every file, ``catalogEdit`` the file ``repair_key`` names; a forced file is neither skipped nor reused.
    ``reuse_lookup`` supplies ``content_identity``, ``source_stamp``, ``source_row`` and ``part_locations``; it is
    called only for a file that needs the answer."""
    context = context or {"databaseId": "", "assetId": ""}
    failure_context = failures or current_failure_context()
    items: List[Dict[str, Any]] = []
    hint_refresh: Dict[str, Dict[str, Any]] = {}
    skipped = 0
    previously_failed = 0
    plan_skips: List[Dict[str, str]] = []
    for file in sorted(files, key=lambda f: f.relative_key):
        try:
            outcome = _plan_file(file, document, schema_hash, file_rows, reason, repair_key, reuse_lookup,
                                 additive_carry_from, context, failure_context)
        except DATA_ERRORS:
            # A condition of this file's own key or rows is never allowed to end the run: the file is left out
            # and reported, as inference does for a file it cannot read.
            plan_skips.append({"relativeFileKey": _printable(file.relative_key), "reason": REASON_UNREADABLE})
            continue
        kind, payload, refresh = outcome
        if kind == "failed":
            previously_failed += 1
            plan_skips.append({"relativeFileKey": file.relative_key, "reason": REASON_PREVIOUSLY_FAILED})
            continue
        if kind == "skip":
            skipped += 1
            if refresh:
                hint_refresh[file.relative_key] = refresh
        else:
            items.append(payload)
    items = _without_source_key_collisions(items, file_rows, plan_skips)
    counts = {"considered": len(files), "skippedAlreadyCatalogued": skipped, "skippedPreviouslyFailed": previously_failed}
    return Plan(items, counts, hint_refresh, list(tables_to_deregister or []), dict(column_changes or {}),
                bounded_skips(plan_skips))
