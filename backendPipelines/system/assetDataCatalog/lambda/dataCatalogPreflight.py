# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Pre-flight for an existing ``.vams-catalog/`` folder. Pure: standard library only, no AWS SDK import and
no schema parser, so the catalog pipeline vendors this file byte for byte (``backendPipelines/system/
assetDataCatalog/lambda/dataCatalogPreflight.py``) and a parity test keeps the two equal. Each caller passes its
S3 client and a validator for the bytes of ``schema.json``: the pipeline one over its own schema parser, the
backend one over the Pydantic model.

A ``.vams-catalog/`` folder is a data catalog folder when ``schema.json`` is valid, whoever wrote it. The check passes
when the folder holds no object, or when ``schema.json`` is valid and every other object is under
``.vams-catalog/tables/``. ``.vams-catalog/ros2/`` (the outputs of the ROS 2 batch jobs, which the catalog never reads) is
allowed beside them either way, so a job run does not stop the next catalog build.

The listing uses the ``/`` delimiter, so it counts the direct children of ``.vams-catalog/`` and never walks
``.vams-catalog/tables/``, which may hold any number of table files. Anything that is not ``schema.json``, the folder
marker or the ``tables/`` folder is foreign, wherever it sorts, and the first foreign child refuses the folder, so
no length of table listing can hide one. The listing then goes on for at most ``CONFLICT_COUNT_PAGES`` pages to count
the foreign children, for the failure text. The failure text carries that count and never an object name: a name is
caller-controlled text, so it is neither stored nor returned. ``PREFLIGHT_KEY_LIMIT`` bounds only the probe for
objects under ``tables/``.
"""

import itertools
import re
from dataclasses import dataclass
from typing import Callable, Optional, Tuple

PREFLIGHT_PAGE_SIZE = 1000
PREFLIGHT_KEY_LIMIT = 10000
# After the first foreign child: the pages read to count more of them.
CONFLICT_COUNT_PAGES = 5
CATALOG_FOLDER_CONFLICT_REASON = "catalogFolderConflict"

CATALOG_FOLDER = ".vams-catalog/"
SCHEMA_NAME = "schema.json"
TABLES_FOLDER = "tables/"
# The ROS 2 batch jobs' output folder (``.vams-catalog/ros2/<run>/``): the add-on's own, never read as a table.
ROS2_FOLDER = "ros2/"
# The one file the catalog writes under tables/ besides its schema's own tables: the file index part of a run,
# ``tables/file_index/{runKey}/part-all-00000.parquet`` (``fileIndex.FILE_INDEX_PART``, a 12 hex digit run key).
# It is the catalog's own leftover, never a user's content, so it does not make a conflict when schema.json is
# gone (a rebuild over a folder that holds only this proceeds).
OWN_FILE_INDEX_PART = re.compile(r"^file_index/[0-9a-f]{12}/part-all-00000\.parquet\Z")

# One byte more than the largest valid schema file (262,144 bytes), so an oversized file reaches the validator
# as an oversized file and is refused.
SCHEMA_READ_LIMIT = 262145


@dataclass(frozen=True)
class PreflightResult:
    ok: bool
    reason: Optional[str] = None
    # Which fixed condition refused the folder: ``schema.json`` (not valid) or ``tables/`` (files and no valid schema).
    # ``None`` for foreign children, which are counted and never named.
    key: Optional[str] = None
    # How many foreign children of ``.vams-catalog/`` the listing counted (``count_is_lower_bound``: the count stopped at
    # CONFLICT_COUNT_PAGES). No object name is kept.
    count: int = 0
    count_is_lower_bound: bool = False


_OK = PreflightResult(True, None)


def _conflict(sentinel: Optional[str] = None, count: int = 0, lower_bound: bool = False) -> PreflightResult:
    return PreflightResult(False, CATALOG_FOLDER_CONFLICT_REASON, sentinel, count, lower_bound)


def describe_conflict(result: PreflightResult) -> Optional[str]:
    """The failure text for a refused folder, or ``None`` when the result carries no cause (the caller uses its generic
    text). It states a count and never an object name."""
    if result.key == SCHEMA_NAME:
        return ("The asset's .vams-catalog/schema.json is not a valid schema. Fix or remove .vams-catalog/schema.json; the next run "
                "or a reprocess recovers the asset.")
    if result.key == TABLES_FOLDER:
        return ("The asset's .vams-catalog/tables/ folder holds files, but the asset has no valid .vams-catalog/schema.json. Add a "
                "valid .vams-catalog/schema.json or remove the files; the next run or a reprocess recovers the asset.")
    if result.count < 1:
        return None
    if result.count == 1 and not result.count_is_lower_bound:
        return ("1 object in the asset's .vams-catalog/ folder is not a catalog file. Remove it; the next run or a "
                "reprocess recovers the asset.")
    amount = f"At least {result.count}" if result.count_is_lower_bound else str(result.count)
    return (f"{amount} objects in the asset's .vams-catalog/ folder are not catalog files. Remove them; the next run or a "
            "reprocess recovers the asset.")


def _schema_is_valid(s3, bucket: str, key: str, schema_is_valid: Callable[[bytes], bool]) -> bool:
    try:
        response = s3.get_object(Bucket=bucket, Key=key, Range=f"bytes=0-{SCHEMA_READ_LIMIT - 1}")
    except Exception as exc:  # noqa: BLE001 - a vanished or empty object is a refusal; other errors propagate
        code = getattr(exc, "response", {}).get("Error", {}).get("Code")
        if code in ("NoSuchKey", "404", "NotFound", "InvalidRange"):
            return False
        raise
    try:
        return bool(schema_is_valid(response["Body"].read()))
    except Exception:  # noqa: BLE001 - a validator that fails is a refusal
        return False


def _pages(s3, bucket: str, prefix: str, delimiter: Optional[str]):
    """Pages of ``ListObjectsV2`` for a prefix, ``PREFLIGHT_PAGE_SIZE`` keys at a time."""
    token = None
    while True:
        arguments = {"Bucket": bucket, "Prefix": prefix, "MaxKeys": PREFLIGHT_PAGE_SIZE}
        if delimiter:
            arguments["Delimiter"] = delimiter
        if token:
            arguments["ContinuationToken"] = token
        page = s3.list_objects_v2(**arguments)
        yield page
        token = page.get("NextContinuationToken")
        if not page.get("IsTruncated") or not token:
            return


def _tables_folder_holds_foreign_objects(s3, bucket: str, prefix: str) -> Optional[bool]:
    """True when ``.vams-catalog/tables/`` holds an object that is neither a folder marker nor the catalog's own file
    index part, False when it holds none, and ``None`` when ``PREFLIGHT_KEY_LIMIT`` keys were all of those (not
    known)."""
    examined = 0
    for page in _pages(s3, bucket, prefix, None):
        for item in page.get("Contents", []):
            examined += 1
            key = item["Key"]
            if not key.endswith("/") and not OWN_FILE_INDEX_PART.match(key[len(prefix):]):
                return True
        if examined >= PREFLIGHT_KEY_LIMIT:
            return None
    return False


def _collect_foreign(pages, first_page, prefix: str, first: str) -> PreflightResult:
    """After ``first`` (a foreign child), read the rest of ``first_page`` and at most ``CONFLICT_COUNT_PAGES`` more
    pages to count the foreign children. Nothing but the count is kept."""
    count = 1
    seen_first = False
    pages_read = 0
    lower_bound = False
    for page in itertools.chain([first_page], pages):
        pages_read += 1
        children = [(item["Key"][len(prefix):], False) for item in page.get("Contents", [])]
        children += [(item["Prefix"][len(prefix):], True) for item in page.get("CommonPrefixes", [])]
        for relative, is_folder in children:
            if relative == "" or relative == SCHEMA_NAME or (is_folder and relative in (TABLES_FOLDER, ROS2_FOLDER)):
                continue
            if not seen_first and relative == first:
                seen_first = True
                continue
            count += 1
        if pages_read > CONFLICT_COUNT_PAGES:
            lower_bound = bool(page.get("IsTruncated"))
            break
    return _conflict(None, count, lower_bound)


def run_preflight(s3, bucket: str, asset_root: str,
                  schema_is_valid: Callable[[bytes], bool]) -> PreflightResult:
    """List the children of ``{asset_root}.vams-catalog/`` and return ``ok`` or reason ``catalogFolderConflict`` (with the
    count of the offending children for the failure text)."""
    prefix = asset_root + CATALOG_FOLDER
    schema_present = False
    tables_present = False
    pages = _pages(s3, bucket, prefix, "/")
    for page in pages:
        for item in page.get("Contents", []):
            relative = item["Key"][len(prefix):]
            if relative == "":
                continue  # the folder marker
            if relative == SCHEMA_NAME:
                schema_present = True
            else:
                return _collect_foreign(pages, page, prefix, relative)
        for item in page.get("CommonPrefixes", []):
            child = item["Prefix"][len(prefix):]
            if child == TABLES_FOLDER:
                tables_present = True
            elif child != ROS2_FOLDER:
                return _collect_foreign(pages, page, prefix, child)
    if schema_present:
        return _OK if _schema_is_valid(s3, bucket, prefix + SCHEMA_NAME, schema_is_valid) else _conflict(SCHEMA_NAME)
    if not tables_present:
        return _OK
    # Table files without a schema.json are foreign; a tables/ folder of markers and the catalog's own file index
    # part only is an empty folder.
    holds = _tables_folder_holds_foreign_objects(s3, bucket, prefix + TABLES_FOLDER)
    return _OK if holds is False else _conflict(TABLES_FOLDER)
