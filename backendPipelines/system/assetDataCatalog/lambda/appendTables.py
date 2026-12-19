#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Rebuild or append.

A touched pipeline-owned table is rebuilt into the run's folder when the run replaces or removes any of its parts,
changes its columns incompatibly, adds at least as many parts as the table holds, or builds it for the first time;
otherwise the run appends: each new part is copied into the table's current Location with ``If-None-Match: *`` and
the catalog stamp, so a current object is never overwritten. A 412 on a key whose stamp names this execution is a
completed retry; any other 412 switches the table to a rebuild. A repeat (``repeat=True``: a commit retry or a
guard retry) HEADs each destination first and never reads a staging object, which an earlier attempt may have
deleted. The staging objects are deleted by ``VersionId`` once every copy of the table succeeded.
Where conditional ``CopyObject`` is not confirmed (``conditional_copy_supported`` False) every table is rebuilt.
"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from botocore.exceptions import ClientError

import catalogState
from catalogWrites import WriteRecord, copy_stamped_object, delete_version
from s3MetadataEncoding import decode_metadata

REBUILD = "rebuild"
APPEND = "append"
EXECUTION_STAMP_KEY = "vams-changeworkflowexecutionid"
APPEND_CONCURRENCY = 32


@dataclass
class AppendResult:
    copied: List[WriteRecord] = field(default_factory=list)
    switched_to_rebuild: bool = False


def decide_table_path(table_record: Optional[Dict[str, Any]], change: Dict[str, Any],
                      conditional_copy_supported: bool) -> str:
    """``rebuild`` or ``append``. ``change`` holds ``replaced``, ``removed`` and ``new`` part counts, ``existing``
    (the parts the current Location holds; the record's ``partCount`` when absent) and ``column_change``."""
    if not conditional_copy_supported:
        return REBUILD
    if not table_record or not table_record.get("location"):
        return REBUILD
    if int(change.get("replaced") or 0) > 0 or int(change.get("removed") or 0) > 0:
        return REBUILD
    if change.get("column_change") == "incompatible":
        return REBUILD
    new = int(change.get("new") or 0)
    existing = change.get("existing")
    existing = int(table_record.get("partCount") or 0) if existing is None else int(existing)
    if new > 0 and new >= existing:
        return REBUILD
    return APPEND


def add_append_pending(state_table: Any, database_id: str, asset_id: str, run_id: str) -> None:
    """Add ``run_id`` to ``ASSET.appendPendingRunIds`` (a string set) before the run's first append copy. Adding a
    member already present is a no-op, so a retry is safe."""
    state_table.update_item(
        Key=catalogState.asset_record_key(database_id, asset_id),
        UpdateExpression="ADD appendPendingRunIds :run",
        ConditionExpression="attribute_exists(#r)",
        ExpressionAttributeNames={"#r": catalogState.SORT_ATTRIBUTE},
        ExpressionAttributeValues={":run": {run_id}})


def _code(error: ClientError) -> str:
    return error.response.get("Error", {}).get("Code", "")


def _head(s3: Any, bucket: str, key: str) -> Optional[Dict[str, Any]]:
    try:
        return s3.head_object(Bucket=bucket, Key=key)
    except ClientError as error:
        if _code(error) in ("404", "NoSuchKey", "NotFound"):
            return None
        raise


def _own(head: Dict[str, Any], execution_id: str) -> bool:
    metadata = decode_metadata({str(k).lower(): v for k, v in (head.get("Metadata") or {}).items()})
    return metadata.get(EXECUTION_STAMP_KEY) == execution_id


def _record(key: str, head: Dict[str, Any]) -> WriteRecord:
    return {"key": key, "versionId": head.get("VersionId") or "", "bytes": int(head.get("ContentLength", 0)),
            "unchangedCopy": False}


def append_table(s3: Any, bucket: str, staging_parts: List[WriteRecord], current_location: str,
                 stamp: Dict[str, str], execution_id: str, repeat: bool, conditional_copy_supported: bool,
                 max_workers: int = APPEND_CONCURRENCY, *, root: str) -> AppendResult:
    """Copy ``staging_parts`` (this run's parts in its unregistered folder) into ``current_location``; ``root`` is the
    run's asset root."""
    if not conditional_copy_supported:
        raise ValueError("append needs conditional CopyObject")

    def one(part: WriteRecord):
        dest = current_location + part["key"].rsplit("/", 1)[-1]
        if repeat:
            head = _head(s3, bucket, dest)
            if head is not None:
                return ("done", _record(dest, head)) if _own(head, execution_id) else ("foreign", None)
        try:
            return "done", copy_stamped_object(s3, bucket, part["key"], part["versionId"], dest, stamp,
                                               if_none_match=True, source_size=part["bytes"], root=root)
        except ClientError as error:
            # 412 PreconditionFailed: an object is at the key. 409 ConditionalRequestConflict: another write to the
            # key is in flight. They mean different things, but the HEAD below resolves both: this execution's
            # stamp is a completed copy, anything else (or nothing yet) switches the table to a rebuild.
            if _code(error) not in ("PreconditionFailed", "412", "ConditionalRequestConflict"):
                raise
        head = _head(s3, bucket, dest)
        if head is not None and _own(head, execution_id):
            return "done", _record(dest, head)
        return "foreign", None

    parts = sorted(staging_parts, key=lambda p: p["key"])
    if parts:
        with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(parts)))) as pool:
            futures = [pool.submit(one, part) for part in parts]
        outcomes = [future.result() for future in futures]
    else:
        outcomes = []
    result = AppendResult(copied=[record for kind, record in outcomes if kind == "done"],
                          switched_to_rebuild=any(kind == "foreign" for kind, _ in outcomes))
    if not result.switched_to_rebuild and not repeat:
        for part in parts:
            delete_version(s3, bucket, part["key"], part["versionId"], root=root)
    elif not result.switched_to_rebuild:
        # A repeat may find staging versions an earlier attempt deleted: delete only those still present.
        for part in parts:
            try:
                delete_version(s3, bucket, part["key"], part["versionId"], root=root)
            except ClientError as error:
                if _code(error) not in ("404", "NoSuchKey", "NoSuchVersion"):
                    raise
    return result
