# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Folder exclusivity of an ``inPlace`` table (spec 5.4). Pure: standard library only.

Athena reads every object at or below a Location, recursively (S0a, 2026-12-11: probe P8). An ``inPlace`` Location
therefore holds only files of that table. Names below a Location that start with ``_`` or ``.`` are hidden by
Athena (probe P9), so they never count as data, but the rule still refuses them: a folder with such a name is
not a folder that holds only the table's data.
"""

import fnmatch
from typing import Any, Dict, Iterable, Optional

NOT_EXCLUSIVE_REASON = "inPlaceLocationNotExclusive"
PREVIEW_MARKER = ".previewFile."

FORMAT_EXTENSIONS = {"parquet": (".parquet",), "csv": (".csv",), "jsonl": (".jsonl", ".ndjson")}


def check_exclusive(table: Dict[str, Any], keys_at_or_below: Iterable[str]) -> Optional[str]:
    """``None`` when every key is a data file of ``table``, else ``"inPlaceLocationNotExclusive"``.

    ``keys_at_or_below`` are the canonical asset-relative keys (one leading ``/``) of every object at or below
    ``table["location"]``, folder markers left out. A key is refused when it is not canonical, is outside the
    location, holds a ``.previewFile.`` name, has a ``_``- or ``.``-leading segment below the location, has an
    extension other than the table's format, or matches none of the table's ``match`` globs (a file of another
    table). The globs use ``fnmatchcase`` on the key without its first ``/``, as ``match_table`` does."""
    location = table["location"]
    extensions = FORMAT_EXTENSIONS.get(table.get("format"), ())
    globs = table.get("match") or []
    for key in keys_at_or_below:
        if not isinstance(key, str) or not key.startswith("/"):
            return NOT_EXCLUSIVE_REASON
        relative = key[1:]
        if not relative.startswith(location) or relative == location:
            return NOT_EXCLUSIVE_REASON
        below = relative[len(location):]
        segments = below.split("/")
        if any(segment == "" or segment.startswith(("_", ".")) for segment in segments):
            return NOT_EXCLUSIVE_REASON
        if PREVIEW_MARKER in below:
            return NOT_EXCLUSIVE_REASON
        if not segments[-1].lower().endswith(extensions):
            return NOT_EXCLUSIVE_REASON
        if not any(fnmatch.fnmatchcase(relative, pattern) for pattern in globs):
            return NOT_EXCLUSIVE_REASON
    return None
