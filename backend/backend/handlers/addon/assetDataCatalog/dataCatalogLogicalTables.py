# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The logical tables of a database for its schema route: each table name that readable catalogued assets hold as an
``extract`` table (the only kind a query across assets reads), how many readable assets hold a table of that name,
and its columns merged by name the way the query merges them.

Pure apart from the two callables the caller passes: ``read_table_rows(asset_id)`` (the asset's ``TABLE#`` rows) and
``read_glue_columns(glue_table_name)`` (the table's columns, or ``None`` when Glue no longer holds it). The asset ids
passed in are the ones the caller may read; nothing here widens that list, and no id is returned.

Bounded: the asset reads run on ``MAX_WORKERS`` threads inside ``BUDGET_SECONDS``; assets not read by then are not
counted, and the answer says so (``truncated``). At most ``MAX_LOGICAL_TABLES`` tables and ``MAX_LAYOUT_READS`` Glue
reads (one per distinct ``columnsHash``, the layouts with the most holders first).
"""

import concurrent.futures
import time
from collections import Counter
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .dataCatalogGlueTypes import HiveType, HiveTypeError, parse_hive_type
from .dataCatalogUnionPlanner import EXTRACT_SOURCE, can_widen_to, widen

TABLE_RECORD_PREFIX = "TABLE#"
FILE_INDEX = "file_index"
MAX_LOGICAL_TABLES = 64
MAX_LAYOUT_READS = 32
MAX_WORKERS = 16
BUDGET_SECONDS = 4.0
# Added to every row of a query across assets, so never offered as a column of the table.
HIDDEN_COLUMNS = ("asset_id", "database_id", "db_key", "asset_key")
# The kinds the query widens to (integers to the widest integer, float to double); any other type is shown as held.
WIDENED_KINDS = ("tinyint", "smallint", "int", "bigint", "float", "double")


@dataclass(frozen=True)
class LogicalTable:
    table: str
    columns: Tuple[Tuple[str, str], ...]   # (name, type) in merged order
    asset_count: int
    count_truncated: bool


@dataclass(frozen=True)
class LogicalTables:
    tables: Tuple[LogicalTable, ...]
    truncated: bool


def _rows_by_name(rows: Sequence[Mapping[str, Any]]) -> Dict[str, Mapping[str, Any]]:
    out = {}
    for row in rows or ():
        key = str(row.get("recordKey", ""))
        if not key.startswith(TABLE_RECORD_PREFIX):
            continue
        name = key[len(TABLE_RECORD_PREFIX):]
        if name and name != FILE_INDEX and isinstance(row.get("glueTableName"), str):
            out[name] = row
    return out


def _merge(layouts: Sequence[Tuple[int, Sequence[Tuple[str, str]]]]) -> Tuple[Tuple[str, str], ...]:
    """Columns merged by name over ``(holders, columns)`` layouts, most holders first: the majority type, widened
    where the query widens it; order of first appearance."""
    order: List[str] = []
    counts: Dict[str, Counter] = {}
    for holders, columns in layouts:
        for name, text in columns:
            if name in HIDDEN_COLUMNS:
                continue
            if name not in counts:
                order.append(name)
                counts[name] = Counter()
            counts[name][text] += holders
    merged = []
    for name in order:
        parsed: Dict[str, Optional[HiveType]] = {}
        for text in counts[name]:
            try:
                parsed[text] = parse_hive_type(text)
            except HiveTypeError:
                parsed[text] = None
        top = max(counts[name].values())
        winner = next(text for text, n in counts[name].most_common() if n == top)
        chosen = winner
        winner_type = parsed.get(winner)
        if winner_type is not None:
            compatible = [parsed[t] for t in parsed if parsed[t] is not None and (
                can_widen_to(parsed[t], winner_type) or can_widen_to(winner_type, parsed[t]))]
            wide = widen(compatible)
            if wide is not None and wide.kind in WIDENED_KINDS:
                chosen = wide.kind
        merged.append((name, chosen))
    return tuple(merged)


def logical_tables(asset_ids: Sequence[str], *, read_table_rows: Callable[[str], Sequence[Mapping[str, Any]]],
                   read_glue_columns: Callable[[str], Optional[Sequence[Tuple[str, str]]]],
                   clock: Callable[[], float] = time.monotonic, budget_seconds: float = BUDGET_SECONDS,
                   ids_truncated: bool = False) -> LogicalTables:
    """The logical tables the readable ``asset_ids`` hold. ``ids_truncated`` (the id list itself was cut by the
    readable-asset count's cap or budget) marks every count as a lower bound."""
    start = clock()
    holders: Counter = Counter()
    extract_layouts: Dict[str, Counter] = {}
    glue_of_layout: Dict[Tuple[str, str], str] = {}
    read_all = True
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS)
    try:
        futures = [executor.submit(read_table_rows, asset_id) for asset_id in dict.fromkeys(asset_ids)]
        for future in futures:
            remaining = budget_seconds - (clock() - start)
            if remaining <= 0:
                read_all = False
                break
            try:
                rows = future.result(timeout=remaining)
            except concurrent.futures.TimeoutError:
                read_all = False
                break
            for name, row in _rows_by_name(rows).items():
                holders[name] += 1
                if row.get("source") == EXTRACT_SOURCE:
                    layout = str(row.get("columnsHash") or row["glueTableName"])
                    extract_layouts.setdefault(name, Counter())[layout] += 1
                    glue_of_layout.setdefault((name, layout), row["glueTableName"])
    finally:
        executor.shutdown(wait=False, cancel_futures=True)
    truncated = ids_truncated or not read_all

    names = sorted(extract_layouts)[:MAX_LOGICAL_TABLES]
    reads_left = MAX_LAYOUT_READS
    tables: List[LogicalTable] = []
    for name in names:
        layouts: List[Tuple[int, Sequence[Tuple[str, str]]]] = []
        for layout, count in extract_layouts[name].most_common():
            if reads_left <= 0:
                break
            reads_left -= 1
            columns = read_glue_columns(glue_of_layout[(name, layout)])
            if columns:
                layouts.append((count, columns))
        if not layouts:
            continue
        tables.append(LogicalTable(name, _merge(layouts), holders[name], truncated))
    return LogicalTables(tuple(tables), truncated or len(extract_layouts) > MAX_LOGICAL_TABLES)
