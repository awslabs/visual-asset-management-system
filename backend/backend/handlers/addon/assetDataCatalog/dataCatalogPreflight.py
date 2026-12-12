# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Pre-flight for an existing ``catalog/`` folder (spec 5.5), the backend copy of the check.

A ``catalog/`` folder is a data catalog catalog when ``catalog/schema.json`` parses as v1, whoever wrote it. The
pre-flight lists ``catalog/`` (``ListObjectsV2``, 1,000 keys a page, at most 10,000 keys) and passes when the folder
holds nothing, or when ``schema.json`` is valid and every other object is under ``catalog/tables/``.

It reads the bucket and writes nothing. The one reason it returns is ``catalogFolderConflict``; the caller maps it
to its own answer (A3: 400 ``DATA_CATALOG_CATALOG_FOLDER_CONFLICT``).
"""

from dataclasses import dataclass
from typing import Any, Callable, Optional

REASON_CATALOG_FOLDER_CONFLICT = "catalogFolderConflict"
SCHEMA_FILE = "schema.json"
TABLES_FOLDER = "tables/"
LIST_PAGE_SIZE = 1000
MAX_LISTED_KEYS = 10000
# The largest schema.json the model accepts, plus one byte, so a larger object is read as invalid without
# reading it in full.
SCHEMA_READ_LIMIT_BYTES = 262144 + 1


@dataclass(frozen=True)
class PreflightResult:
    ok: bool
    reason: Optional[str] = None


_PASS = PreflightResult(True, None)
_CONFLICT = PreflightResult(False, REASON_CATALOG_FOLDER_CONFLICT)


def _is_missing_key(error: Exception) -> bool:
    code = getattr(error, "response", {}).get("Error", {}).get("Code")
    return code in ("NoSuchKey", "404", "NotFound")


def run_preflight(s3: Any, bucket: str, asset_root: str, schema_is_valid: Callable[[bytes], bool], *,
                  holder: Optional[Callable[[str], Optional[str]]] = None) -> PreflightResult:
    """Check the ``catalog/`` folder of the asset rooted at ``asset_root`` (a folder key, ending in ``/``).

    ``holder`` is ``NestedLocations.holder``: a key another asset nested in this asset's location holds is that
    asset's, so it is left out of the listing. A folder marker (``catalog/``) is not an object. When the listing
    reaches ``MAX_LISTED_KEYS`` the keys read decide, since a folder that large is a conflict only if one of them
    already is."""
    prefix = f"{asset_root}catalog/"
    schema_key = prefix + SCHEMA_FILE
    tables_prefix = prefix + TABLES_FOLDER
    seen = 0
    saw_schema = False
    saw_other = False
    kwargs = {"Bucket": bucket, "Prefix": prefix, "MaxKeys": LIST_PAGE_SIZE}
    while seen < MAX_LISTED_KEYS:
        response = s3.list_objects_v2(**kwargs)
        for item in response.get("Contents", []) or []:
            key = item["Key"]
            seen += 1
            if key == prefix:
                continue
            if holder is not None and holder(key) is not None:
                continue
            if key == schema_key:
                saw_schema = True
            elif not key.startswith(tables_prefix):
                return _CONFLICT
            else:
                saw_other = True
        token = response.get("NextContinuationToken")
        if not response.get("IsTruncated") or not token:
            break
        kwargs["ContinuationToken"] = token
    if not saw_schema:
        # Only objects under catalog/tables/ and no schema.json: the folder is not a catalog.
        return _CONFLICT if saw_other else _PASS
    try:
        body = s3.get_object(Bucket=bucket, Key=schema_key, Range=f"bytes=0-{SCHEMA_READ_LIMIT_BYTES - 1}")["Body"].read()
    except Exception as error:  # a missing object is a schema that is not valid; any other failure is raised
        if _is_missing_key(error):
            return _CONFLICT
        raise
    return _PASS if schema_is_valid(body) else _CONFLICT
