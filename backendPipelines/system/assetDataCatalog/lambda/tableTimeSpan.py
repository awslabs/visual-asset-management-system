# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The recorded time span of a catalog table, written by the commit on its ``TABLE#`` row (``timeColumn``,
``timeFirstNs``, ``timeLastNs``). A query across assets reads it to leave out an asset whose table holds no row in a
time range. Pure: standard library only.

A span is ``(column, first ns, last ns)``. It is a superset of the times the table's rows hold, or unknown
(``None``): a file whose part was written without a span (a reused part, an older run), a mix of time columns or an
append over a row that records none makes the whole table's span unknown, so the query never leaves out a table
that may hold rows in its range. A removed file can leave the span wider than the rows, never narrower.
"""

from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

Span = Tuple[str, int, int]
_UNKNOWN = object()


def merge_time_span(first: Optional[Span], second: Optional[Span]) -> Optional[Span]:
    """The span covering both, or ``None`` when either is unknown or they are over different columns."""
    if first is None or second is None or first[0] != second[0]:
        return None
    return first[0], min(first[1], second[1]), max(first[2], second[2])


def spans_by_table(kept: List[Dict[str, Any]]) -> Dict[str, Optional[Span]]:
    """The span of each table the kept items gave rows to (a table no item gave a row to is absent)."""
    spans: Dict[str, Any] = {}
    for item in kept:
        for entry in item.get("tables") or []:
            name = entry["table"]
            if int(entry.get("rows") or 0) == 0 and "timeColumn" not in entry:
                continue  # a file that gave the table no row does not widen or void its span
            current = spans.get(name)
            if current is _UNKNOWN:
                continue
            if "timeColumn" not in entry:
                spans[name] = _UNKNOWN
                continue
            span = (entry["timeColumn"], int(entry["timeMin"]), int(entry["timeMax"]))
            spans[name] = span if current is None else (merge_time_span(current, span) or _UNKNOWN)
    return {name: (None if value is _UNKNOWN else value) for name, value in spans.items()}


def committed_span(committed: Optional[Dict[str, Any]]) -> Optional[Span]:
    if not committed:
        return None
    column, low, high = committed.get("timeColumn"), committed.get("timeFirstNs"), committed.get("timeLastNs")
    if not isinstance(column, str) or any(isinstance(v, bool) or not isinstance(v, (int, Decimal))
                                          for v in (low, high)):
        return None
    return column, int(low), int(high)


def appended_span(committed: Optional[Dict[str, Any]], spans: Dict[str, Optional[Span]], name: str
                  ) -> Optional[Span]:
    """An append keeps the committed span when this run added no row to the table, else covers both."""
    if name not in spans:
        return committed_span(committed)
    return merge_time_span(committed_span(committed), spans[name])
