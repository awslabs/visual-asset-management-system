# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Pre-flight for an existing ``catalog/`` folder (spec 5.5). Pure: standard library only, no AWS SDK import and
no schema parser, so the catalog pipeline vendors this file byte for byte (``backendPipelines/system/
assetDataCatalog/lambda/dataCatalogPreflight.py``) and a parity test keeps the two equal. Each caller passes its
S3 client and a validator for the bytes of ``schema.json``: the pipeline one over its own schema parser, the
backend one over the Pydantic model.

A ``catalog/`` folder is a data catalog folder when ``schema.json`` is valid, whoever wrote it. The check passes when
the folder holds no object, or when ``schema.json`` is valid and every other object is under ``catalog/tables/``.
"""

from dataclasses import dataclass
from typing import Callable, Optional

PREFLIGHT_PAGE_SIZE = 1000
PREFLIGHT_KEY_LIMIT = 10000
CATALOG_FOLDER_CONFLICT_REASON = "catalogFolderConflict"

CATALOG_FOLDER = "catalog/"
SCHEMA_NAME = "schema.json"
TABLES_FOLDER = "tables/"

# One byte more than the largest valid schema file (262,144 bytes), so an oversized file reaches the validator
# as an oversized file and is refused.
SCHEMA_READ_LIMIT = 262145


@dataclass(frozen=True)
class PreflightResult:
    ok: bool
    reason: Optional[str] = None


_OK = PreflightResult(True, None)
_CONFLICT = PreflightResult(False, CATALOG_FOLDER_CONFLICT_REASON)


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


def run_preflight(s3, bucket: str, asset_root: str,
                  schema_is_valid: Callable[[bytes], bool]) -> PreflightResult:
    """List ``{asset_root}catalog/`` (``MaxKeys`` 1,000, at most 10,000 keys examined; later keys are seen by
    the next run's pre-flight) and return ``ok`` or reason ``catalogFolderConflict``."""
    prefix = asset_root + CATALOG_FOLDER
    schema_key = prefix + SCHEMA_NAME
    examined = 0
    schema_present = False
    other_objects = False
    token = None
    while examined < PREFLIGHT_KEY_LIMIT:
        arguments = {"Bucket": bucket, "Prefix": prefix, "MaxKeys": PREFLIGHT_PAGE_SIZE}
        if token:
            arguments["ContinuationToken"] = token
        page = s3.list_objects_v2(**arguments)
        for item in page.get("Contents", []):
            examined += 1
            relative = item["Key"][len(prefix):]
            if relative == "" or relative.endswith("/"):
                continue  # a folder marker
            if relative == SCHEMA_NAME:
                schema_present = True
            elif relative.startswith(TABLES_FOLDER):
                other_objects = True
            else:
                return _CONFLICT
        if not page.get("IsTruncated"):
            break
        token = page.get("NextContinuationToken")
        if not token:
            break
    if not schema_present:
        return _CONFLICT if other_objects else _OK
    return _OK if _schema_is_valid(s3, bucket, schema_key, schema_is_valid) else _CONFLICT
