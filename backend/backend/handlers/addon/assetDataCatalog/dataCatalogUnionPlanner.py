# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Plans one logical-table union: which assets a database query over a logical table (for example ``imu``) includes,
which it leaves out and why, and the merged table the compiler works from.

Pure apart from the ``schema_of`` callable the caller passes (one Glue read per distinct column layout). The assets
passed in are the ones the scope builder already decided the caller may read; this module never widens that list.

Rules (each has a test):

* Only the top-level columns the request names are carried into the union, so a column the request does not
  touch can never exclude an asset.
* Assets whose table has the same ``columnsHash`` have the same columns, so one Glue read serves them all. At most
  ``MAX_DISTINCT_SCHEMAS`` layouts are read; assets of the layouts beyond that are left out as ``schemaMismatch``.
* A column present in some assets is ``NULL`` in the others. When the types of a named column differ, the type the
  most assets hold wins (a tie goes to the layout read first); integer types widen to the widest integer and
  ``float`` with ``double`` to ``double``. An asset whose type cannot widen to the winner is left out as
  ``schemaMismatch``.
* Only ``extract`` tables join a union (the tables the pipeline writes, MCAP, bag and ``.db3`` topics among them).
  ``inPlace`` and ``catalog`` tables are left out (``unsupportedSource``): they read a folder that may hold a nested
  asset's files, which the per-asset query checks before it starts and a union cannot check per branch.
* With a ``timeRange`` on ``log_time_ns`` or ``publish_time_ns`` in the top-level conjunction, an asset whose table
  records a time span that does not overlap the range is left out (``outOfTimeRange``). An asset with no recorded
  span is kept.
* Counts of what was left out are returned, never the identity of an asset.
"""

from collections import Counter
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from models.addon.assetDataCatalog import (
    DataCatalogAggregateProjectionModel, DataCatalogBoolPredicateModel, DataCatalogBucketProjectionModel,
    DataCatalogColumnProjectionModel, DataCatalogNotPredicateModel, DataCatalogQueryRequestModel)

from . import dataCatalogQueryCompiler as compiler  # the caps are read at call time, so one constant sets them
from .dataCatalogGlueTypes import HiveType, parse_hive_type
from .dataCatalogQueryCompiler import (
    UNION_LITERAL_COLUMNS, ColumnInfo, DataCatalogUnionAggregateTooLarge, ResolvedTable, UnionBranch,
    split_union_branches)

MAX_DISTINCT_SCHEMAS = 64
EXTRACT_SOURCE = "extract"
TRUNCATED_ASSETS_WARNING = "truncated:assets"
EXCLUDED_SCHEMA_WARNING = "excluded:schemaMismatch"
EXCLUDED_SOURCE_WARNING = "excluded:unsupportedSource"
EXCLUDED_TIME_WARNING = "excluded:outOfTimeRange"
# The two time columns every extract table carries; the only ones a union accepts for ``timeRange``.
UNION_TIME_COLUMNS = ("log_time_ns", "publish_time_ns")

REASON_SCHEMA = "schemaMismatch"
# An asset whose table row exists but whose Glue table is gone (the catalog was deregistered or Glue lost it).
# An asset that never held the table is not "left out": it is simply not a holder, and is never counted.
REASON_NOT_REGISTERED = "tableNotRegistered"
REASON_SOURCE = "unsupportedSource"
REASON_TIME = "outOfTimeRange"
REASON_TRUNCATED = "truncated"

_INTEGER_RANK = {"tinyint": 0, "smallint": 1, "int": 2, "bigint": 3}
_FLOAT_RANK = {"float": 0, "double": 1}


@dataclass(frozen=True)
class UnionAsset:
    """One readable asset and its ``TABLE#`` row for the logical table (``glue_table`` is ``None`` when the asset has
    no such table)."""

    asset_id: str
    asset_key: str
    glue_table: Optional[str]
    source: Optional[str]
    columns_hash: Optional[str]
    # ``[first, last]`` nanoseconds of the table's rows when the catalog recorded them (inclusive), else ``None``.
    time_span: Optional[Tuple[int, int]] = None


@dataclass(frozen=True)
class UnionPlan:
    table: Optional[ResolvedTable]
    included_keys: Tuple[str, ...]
    excluded: Mapping[str, int]
    warnings: Tuple[str, ...]

    # The readable assets that hold a table of the name (the "M" of "N of M assets"): every asset the plan was given
    # except those with no such table. Assets the caller may not read never reach the plan, so are never counted.
    readable: int = 0

    @property
    def included(self) -> int:
        return len(self.included_keys)


def referenced_columns(request: DataCatalogQueryRequestModel) -> Set[str]:
    """The top-level column names a request names (select, where, groupBy, orderBy), in no order. ``files`` mode
    ignores ``select`` and needs the file identity columns."""
    names: Set[str] = set()

    def add(ref: Any) -> None:
        if ref is not None:
            names.add(ref.column)

    def walk(node: Any) -> None:
        if node is None:
            return
        if isinstance(node, DataCatalogBoolPredicateModel):
            for child in node.args:
                walk(child)
        elif isinstance(node, DataCatalogNotPredicateModel):
            walk(node.arg)
        else:
            add(getattr(node, "ref", None))

    for item in request.select or []:
        if isinstance(item, (DataCatalogColumnProjectionModel, DataCatalogAggregateProjectionModel,
                             DataCatalogBucketProjectionModel)):
            add(item.ref)
    walk(request.where)
    for ref in request.groupBy or []:
        add(ref)
    for key in request.orderBy or []:
        add(key.ref)
    if request.mode == "files":
        names.update(("relative_key", "version_id"))
    return names


def _rank(hive: HiveType) -> Optional[Tuple[str, int]]:
    if hive.kind in _INTEGER_RANK:
        return "int", _INTEGER_RANK[hive.kind]
    if hive.kind in _FLOAT_RANK:
        return "float", _FLOAT_RANK[hive.kind]
    return None


def _widen(types: Sequence[HiveType]) -> Optional[HiveType]:
    """The one type every entry of ``types`` widens to, or ``None``."""
    first = types[0]
    if all(item == first for item in types):
        return first
    ranks = [_rank(item) for item in types]
    if any(rank is None for rank in ranks) or len({rank[0] for rank in ranks}) != 1:
        return None
    return max(types, key=lambda item: _rank(item)[1])


def _can_widen_to(own: HiveType, chosen: HiveType) -> bool:
    if own == chosen:
        return True
    own_rank, chosen_rank = _rank(own), _rank(chosen)
    return (own_rank is not None and chosen_rank is not None and own_rank[0] == chosen_rank[0]
            and own_rank[1] <= chosen_rank[1])


# The widening rules, shared with the database schema route's merged columns (dataCatalogLogicalTables).
widen = _widen
can_widen_to = _can_widen_to


def _top_level(columns: Mapping[str, ColumnInfo]) -> Dict[str, ColumnInfo]:
    return {path: info for path, info in columns.items() if "." not in path}


def plan_union(request: DataCatalogQueryRequestModel, assets: Sequence[UnionAsset], *, database_id: str,
               glue_database: str, logical_name: str,
               schema_of: Callable[[UnionAsset], Optional[Mapping[str, ColumnInfo]]]) -> UnionPlan:
    """The plan for ``request`` over ``assets``. ``schema_of`` returns the allow-list of the asset's Glue table, or
    ``None`` when Glue no longer holds it."""
    excluded: Counter = Counter()
    warnings: List[str] = []

    candidates: List[UnionAsset] = []
    holders = [asset for asset in assets if asset.glue_table is not None]
    for asset in holders:
        if asset.source != EXTRACT_SOURCE:
            excluded[REASON_SOURCE] += 1
        else:
            candidates.append(asset)

    bounds = time_range_bounds(request)
    if bounds is not None and candidates:
        _column, low, high = bounds
        remaining = []
        for asset in candidates:
            span = asset.time_span
            if span is not None and (span[1] < low or span[0] >= high):
                excluded[REASON_TIME] += 1
            else:
                remaining.append(asset)
        candidates = remaining

    # One Glue read per distinct layout, the layouts with the most assets first.
    groups: Dict[str, List[UnionAsset]] = {}
    for asset in candidates:
        # A row without a columns hash (none is expected; the commit writes one) is read on its own.
        groups.setdefault(asset.columns_hash or f"asset:{asset.asset_key}", []).append(asset)
    ordered = sorted(groups.items(), key=lambda item: (-len(item[1]), item[0]))
    layouts: List[Tuple[List[UnionAsset], Dict[str, ColumnInfo]]] = []
    for index, (_hash, members) in enumerate(ordered):
        if index >= MAX_DISTINCT_SCHEMAS:
            excluded[REASON_SCHEMA] += len(members)
            continue
        columns = schema_of(members[0])
        if columns is None:
            excluded[REASON_NOT_REGISTERED] += len(members)
            continue
        layouts.append((members, dict(columns)))

    names = sorted(name for name in referenced_columns(request) if name not in UNION_LITERAL_COLUMNS)
    chosen: Dict[str, ColumnInfo] = {}
    for name in names:
        counts: Counter = Counter()
        seen: Dict[HiveType, ColumnInfo] = {}
        for members, columns in layouts:
            info = _top_level(columns).get(name)
            if info is not None:
                counts[info.hive] += len(members)
                seen.setdefault(info.hive, info)
        if not counts:
            continue  # held by no asset: the compiler answers "unknown column"
        top = max(counts.values())
        winners = [hive for hive in seen if counts[hive] == top]
        winner = winners[0]
        compatible = [hive for hive in seen if _can_widen_to(hive, winner) or _can_widen_to(winner, hive)]
        widened = _widen(compatible)
        final = widened if widened is not None else winner
        chosen[name] = seen[winner] if final == winner else ColumnInfo(name, final, False)

    branches: List[UnionBranch] = []
    for members, columns in layouts:
        top_level = _top_level(columns)
        mismatch = any(name in top_level and not _can_widen_to(top_level[name].hive, chosen[name].hive)
                       for name in chosen)
        if mismatch:
            excluded[REASON_SCHEMA] += len(members)
            continue
        present = frozenset(name for name in chosen if name in top_level)
        widened = frozenset(name for name in present if top_level[name].hive != chosen[name].hive)
        for asset in members:
            branches.append(UnionBranch(asset.asset_key, asset.asset_id, asset.glue_table, present, widened))
    branches.sort(key=lambda branch: branch.asset_key)

    if not branches:
        return UnionPlan(None, (), dict(excluded), tuple(_warnings(excluded)),
                         readable=len(holders))

    allow_list: Dict[str, ColumnInfo] = {}
    for name, info in chosen.items():
        allow_list[name] = info
        for members, columns in layouts:
            top_level = _top_level(columns)
            if name in top_level and top_level[name].hive == info.hive:
                prefix = name + "."
                allow_list.update({path: value for path, value in columns.items() if path.startswith(prefix)})
                break
    string = parse_hive_type("string")
    for literal in UNION_LITERAL_COLUMNS:
        allow_list[literal] = ColumnInfo(literal, string, False)

    source = EXTRACT_SOURCE
    time_columns = frozenset(name for name in UNION_TIME_COLUMNS if name in chosen)
    has_identity = "relative_key" in chosen and "version_id" in chosen
    table = ResolvedTable(
        logical_name, glue_database, "", source, allow_list, time_columns, has_identity,
        union=tuple(branches), union_columns=tuple(chosen), union_database_id=database_id)

    chunks = split_union_branches(table)
    if request.mode == "aggregate" and len(chunks) > 1:
        # Review Q5: per-statement groups cannot be merged into one answer, so a summary reads one statement.
        raise DataCatalogUnionAggregateTooLarge(len(chunks[0]), len(branches))
    if len(chunks) > compiler.MAX_CHUNKS_PER_QUERY:
        keep = {key for chunk in chunks[:compiler.MAX_CHUNKS_PER_QUERY] for key in chunk}
        excluded[REASON_TRUNCATED] += len(branches) - len(keep)
        branches = [branch for branch in branches if branch.asset_key in keep]
        table = ResolvedTable(
            logical_name, glue_database, "", source, allow_list, time_columns, table.has_identity,
            union=tuple(branches), union_columns=tuple(chosen), union_database_id=database_id)
        warnings.append(TRUNCATED_ASSETS_WARNING)
    warnings.extend(_warnings(excluded))
    return UnionPlan(table, tuple(branch.asset_key for branch in branches), dict(excluded), tuple(warnings),
                     readable=len(holders))


def _warnings(excluded: Mapping[str, int]) -> List[str]:
    out = []
    if excluded.get(REASON_SCHEMA):
        out.append(EXCLUDED_SCHEMA_WARNING)
    if excluded.get(REASON_SOURCE):
        out.append(EXCLUDED_SOURCE_WARNING)
    if excluded.get(REASON_TIME):
        out.append(EXCLUDED_TIME_WARNING)
    return out


def time_range_bounds(request: DataCatalogQueryRequestModel) -> Optional[Tuple[str, Any, Any]]:
    """``(column, from, to)`` of a top-level ``timeRange`` on an extractor time column in the ``where`` conjunction
    (the predicate itself, or an ``and`` of predicates), else ``None``. Only a condition every row must meet can
    prune an asset, so one under ``or`` or ``not`` is ignored."""
    node = request.where
    candidates = [node]
    while candidates:
        current = candidates.pop()
        if isinstance(current, DataCatalogBoolPredicateModel):
            if current.kind == "and":
                candidates.extend(current.args)
            continue
        if getattr(current, "kind", None) == "timeRange":
            ref = current.ref
            if ref.column in UNION_TIME_COLUMNS and not ref.field and ref.mapKey is None:
                low, high = current.from_, current.to
                if isinstance(low, int) and isinstance(high, int) and not isinstance(low, bool):
                    return ref.column, low, high
    return None
