#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The Distributed Map's results (spec 7.3): the ResultWriter ``manifest.json`` and its ``SUCCEEDED_*`` and
``FAILED_*`` files under the run's map-result prefix, read into one ``ItemResult`` per item.

A succeeded child's ``Output`` is its ``ItemResult`` (from ExtractFileTask, CollectFargateResultTask or one of the
record passes, whose ``{status, reason, relativeFileKey, versionId}`` are kept as they are, so the report counts
``skippedTooLarge`` and ``skippedClaimed`` from them). An ``Output`` that is not an ``ItemResult`` is a failed item
with ``mapResultUnreadable``; a failed child is a failed item with ``extractError``. Every read is bounded.
"""

import json
from typing import Any, Dict, List, Optional

from catalogConstants import (ITEM_STATUSES, ITEM_STATUS_FAILED, REASON_EXTRACT_ERROR,
                              REASON_MAP_RESULT_UNREADABLE)

MANIFEST_NAME = "manifest.json"
MANIFEST_BYTES_LIMIT = 1024 * 1024
RESULT_FILE_BYTES_LIMIT = 256 * 1024 * 1024
RESULT_ITEMS_LIMIT = 100000
LISTING_PAGES_LIMIT = 100


class MapResultsInvalid(Exception):
    """The ResultWriter output cannot be read as a whole (a defect, or more than the bounds allow)."""


def _read(s3: Any, bucket: str, key: str, limit: int) -> bytes:
    body = s3.get_object(Bucket=bucket, Key=key, Range=f"bytes=0-{limit}")["Body"].read()
    if len(body) > limit:
        raise MapResultsInvalid("a map result object is larger than its bound")
    return body


def _manifest_key(s3: Any, bucket: str, prefix: str) -> Optional[str]:
    arguments: Dict[str, Any] = {"Bucket": bucket, "Prefix": prefix}
    found: List[Dict[str, Any]] = []
    for _ in range(LISTING_PAGES_LIMIT):
        page = s3.list_objects_v2(**arguments)
        found.extend(o for o in page.get("Contents") or [] if o["Key"].endswith("/" + MANIFEST_NAME))
        if not page.get("IsTruncated"):
            break
        arguments["ContinuationToken"] = page["NextContinuationToken"]
    if not found:
        return None
    return max(found, key=lambda o: (o.get("LastModified") or 0, o["Key"]))["Key"]


def _item_ids(entry: Dict[str, Any]) -> Dict[str, Any]:
    try:
        selected = json.loads(entry.get("Input") or "{}")
    except ValueError:
        selected = {}
    item = selected.get("item") if isinstance(selected, dict) else None
    item = item if isinstance(item, dict) else {}
    return {"relativeFileKey": item.get("relativeFileKey"), "versionId": item.get("versionId"),
            "mode": item.get("mode")}


def _failed(entry: Dict[str, Any], reason: str) -> Dict[str, Any]:
    return dict(_item_ids(entry), status=ITEM_STATUS_FAILED, reason=reason, fileRow=None, fileIndexRow=None,
                tables=[])


def _succeeded(entry: Dict[str, Any]) -> Dict[str, Any]:
    try:
        output = json.loads(entry.get("Output") or "")
    except (ValueError, TypeError):
        return _failed(entry, REASON_MAP_RESULT_UNREADABLE)
    if (not isinstance(output, dict) or output.get("status") not in ITEM_STATUSES
            or not isinstance(output.get("relativeFileKey"), str) or not output.get("versionId")):
        return _failed(entry, REASON_MAP_RESULT_UNREADABLE)
    output.setdefault("tables", [])
    return output


def read_map_results(s3: Any, bucket: str, result_prefix: str) -> List[Dict[str, Any]]:
    """Every child's ``ItemResult``. No manifest (the run planned no item) gives ``[]``."""
    manifest_key = _manifest_key(s3, bucket, result_prefix)
    if manifest_key is None:
        return []
    try:
        manifest = json.loads(_read(s3, bucket, manifest_key, MANIFEST_BYTES_LIMIT))
    except ValueError as exc:
        raise MapResultsInvalid("the map result manifest is not JSON") from exc
    files = (manifest.get("ResultFiles") or {}) if isinstance(manifest, dict) else {}
    results: List[Dict[str, Any]] = []
    for status in ("SUCCEEDED", "FAILED"):
        for entry in files.get(status) or []:
            key = entry.get("Key") if isinstance(entry, dict) else None
            if not isinstance(key, str):
                raise MapResultsInvalid("the map result manifest names no key")
            try:
                rows = json.loads(_read(s3, bucket, key, RESULT_FILE_BYTES_LIMIT))
            except ValueError as exc:
                raise MapResultsInvalid("a map result file is not JSON") from exc
            for row in rows if isinstance(rows, list) else []:
                if not isinstance(row, dict):
                    continue
                results.append(_succeeded(row) if status == "SUCCEEDED" else _failed(row, REASON_EXTRACT_ERROR))
                if len(results) > RESULT_ITEMS_LIMIT:
                    raise MapResultsInvalid("more map results than any plan holds")
    return results
