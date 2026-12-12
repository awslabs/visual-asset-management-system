# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Schema evolution of a catalog table (spec 5.4, D-04). Pure: standard library only.

Additive columns and lossless widening update the Glue table in place (Parquet and JSON columns resolve by name,
so older files return null for a new column). Any other change is ``incompatible``: a pipeline-owned table is
re-extracted into a new run folder, a user-authored or ``inPlace`` table is deregistered.
"""

from typing import Any, Dict, List, Optional

UNCHANGED = "unchanged"
ADDITIVE = "additive"
INCOMPATIBLE = "incompatible"

# The only lossless widenings (spec 5.4): ``int`` to ``bigint`` and ``float`` to ``double``.
LOSSLESS_WIDENINGS = {("int", "bigint"): "bigint", ("float", "double"): "double"}


def widen(first: str, second: str) -> Optional[str]:
    """The type both ``first`` and ``second`` widen to without loss, or ``None``."""
    if first == second:
        return first
    return LOSSLESS_WIDENINGS.get((first, second)) or LOSSLESS_WIDENINGS.get((second, first))


def _pairs(table: Dict[str, Any]) -> List[tuple]:
    return [(column["name"].lower(), column["type"]) for column in table.get("columns", [])]


def classify_column_change(old: Dict[str, Any], new: Dict[str, Any]) -> str:
    """``unchanged``, ``additive`` or ``incompatible`` for a table's previous and current entries (each holds
    ``format`` and ``columns``). Descriptions, ``nullable`` and ``role`` never count. A column reorder of a
    ``csv`` table is ``incompatible`` because CSV columns are positional."""
    if old.get("format") != new.get("format"):
        return INCOMPATIBLE
    old_columns, new_columns = _pairs(old), _pairs(new)
    if old_columns == new_columns:
        return UNCHANGED
    new_types = dict(new_columns)
    if len(new_types) != len(new_columns):
        return INCOMPATIBLE
    changed = len(new_columns) != len(old_columns)
    for name, old_type in old_columns:
        if name not in new_types:
            return INCOMPATIBLE
        new_type = new_types[name]
        if new_type != old_type:
            if widen(old_type, new_type) != new_type:
                return INCOMPATIBLE
            changed = True
    if old.get("format") == "csv":
        if [name for name, _ in new_columns[:len(old_columns)]] != [name for name, _ in old_columns]:
            return INCOMPATIBLE
    elif [name for name, _ in new_columns if name in dict(old_columns)] != [name for name, _ in old_columns]:
        # A reorder of columns a name-resolving format reads by name changes nothing, but it is reported as a
        # change so the registration is refreshed.
        changed = True
    return ADDITIVE if changed else UNCHANGED
