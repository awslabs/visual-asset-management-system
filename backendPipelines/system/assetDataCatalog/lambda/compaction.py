#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Rebuild carry-over, version purge and per-source-file compaction.

Part names are ``part-{sourceKey}-{nnnnn}.parquet`` (``catalogLayout.part_name``); the source key is read from the
name only through ``part_source_key``, which accepts exactly that form. Every deletion names a ``VersionId`` through
``catalogWrites.delete_version``. Copies run on ``COPY_CONCURRENCY`` threads (``max_workers`` lowers it; a test
that stubs the client with a botocore Stubber passes 1, because the Stubber is ordered and not thread-safe); the
first failure is raised after the pool ends.
"""

import os
import re
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

import pyarrow.parquet as pq
from botocore.exceptions import ClientError

import catalogLayout
from catalogExtract import PART_MAX_BYTES
from catalogInference import PARQUET_THRIFT_CONTAINER_LIMIT, PARQUET_THRIFT_STRING_LIMIT
from catalogWrites import WriteRecord, copy_stamped_object, delete_version, put_stamped_object
from s3MetadataEncoding import decode_metadata

COMPACT_BELOW_BYTES = 16777216
COPY_CONCURRENCY = 32
LISTING_PAGES_LIMIT = 10000
_PART = re.compile(r"^part-([0-9a-f]{12}|all)-([0-9]{5})\.parquet$")


def part_source_key(key: str) -> Optional[str]:
    match = _PART.match(key.rsplit("/", 1)[-1])
    return match.group(1) if match else None


def part_number(key: str) -> Optional[int]:
    match = _PART.match(key.rsplit("/", 1)[-1])
    return int(match.group(2)) if match else None


def list_versions(s3: Any, bucket: str, folder: str) -> List[Dict[str, Any]]:
    """Every version and delete marker under ``folder`` (``ListObjectVersions``), each with ``IsDeleteMarker``."""
    found: List[Dict[str, Any]] = []
    arguments: Dict[str, Any] = {"Bucket": bucket, "Prefix": folder}
    for _ in range(LISTING_PAGES_LIMIT):
        page = s3.list_object_versions(**arguments)
        found.extend(dict(v, IsDeleteMarker=False) for v in page.get("Versions") or [])
        found.extend(dict(m, IsDeleteMarker=True) for m in page.get("DeleteMarkers") or [])
        if not page.get("IsTruncated"):
            return found
        arguments["KeyMarker"] = page.get("NextKeyMarker")
        if page.get("NextVersionIdMarker"):
            arguments["VersionIdMarker"] = page["NextVersionIdMarker"]
        else:
            arguments.pop("VersionIdMarker", None)
    raise RuntimeError("the folder holds more versions than the listing bound")


def _run_all(tasks: List[Any], max_workers: int) -> List[Any]:
    if not tasks:
        return []
    with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(tasks)))) as pool:
        futures = [pool.submit(task) for task in tasks]
    return [future.result() for future in futures]


def rebuild_table(s3: Any, bucket: str, current_location: Optional[str], new_location: str,
                  keep_source_keys: Iterable[str], metadata: Dict[str, str],
                  max_workers: int = COPY_CONCURRENCY, *, root: str) -> List[WriteRecord]:
    """Copy the current Location's latest parts whose source key is in ``keep_source_keys`` into ``new_location``
    (stamped, pinned to the listed version; ``root`` is the run's asset root). The records carry ``unchangedCopy: True`` and the listed ``Size``."""
    if not current_location or current_location == new_location:
        return []
    keep = set(keep_source_keys)
    latest = [v for v in list_versions(s3, bucket, current_location)
              if v.get("IsLatest") and not v["IsDeleteMarker"] and "/" not in v["Key"][len(current_location):]]
    tasks = []
    for version in sorted(latest, key=lambda v: v["Key"]):
        source_key = part_source_key(version["Key"])
        if source_key is None or source_key not in keep:
            continue
        name = version["Key"][len(current_location):]

        def copy(version=version, name=name):
            return copy_stamped_object(s3, bucket, version["Key"], version.get("VersionId"), new_location + name,
                                       metadata, source_size=int(version.get("Size", 0)), unchanged_copy=True,
                                       root=root)
        tasks.append(copy)
    return _run_all(tasks, max_workers)


EXECUTION_STAMP_KEY = "vams-changeworkflowexecutionid"
WORKFLOW_STAMP_KEY = "vams-changeworkflowid"


@dataclass
class PurgeResult:
    deleted: int = 0
    foreign: List[str] = field(default_factory=list)


def _own_version(s3: Any, bucket: str, key: str, version_id: str, execution_id: str) -> bool:
    try:
        head = s3.head_object(Bucket=bucket, Key=key, VersionId=version_id)
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NoSuchVersion", "NotFound"):
            return False
        raise
    metadata = decode_metadata({str(k).lower(): v for k, v in (head.get("Metadata") or {}).items()})
    return (metadata.get(EXECUTION_STAMP_KEY) == execution_id
            and metadata.get(WORKFLOW_STAMP_KEY) == "system-asset-data-catalog")


def purge_unwritten_versions(s3: Any, bucket: str, folder: str, written: Iterable[WriteRecord],
                             execution_id: str, *, root: str) -> PurgeResult:
    """Delete, by ``VersionId``, the versions under this run's ``folder`` that this execution wrote and the write
    list does not hold (an earlier version of a retried part, a merged-away input, the parts of a skipped item),
    and the delete markers on part names. Any other object (a name that is not a catalog part, or a version another
    writer stamped) is never deleted: it is returned in ``foreign`` for the caller to refuse the commit."""
    if not execution_id:
        raise ValueError("a purge names the execution whose objects it may delete")
    keep: Set[Tuple[str, str]] = {(record["key"], record["versionId"]) for record in written}
    result = PurgeResult()
    for version in list_versions(s3, bucket, folder):
        key, version_id = version["Key"], version.get("VersionId")
        if (key, version_id) in keep:
            continue
        part = "/" not in key[len(folder):] and part_source_key(key) is not None
        if part and (version["IsDeleteMarker"] or _own_version(s3, bucket, key, version_id, execution_id)):
            delete_version(s3, bucket, key, version_id, root=root)
            result.deleted += 1
        else:
            result.foreign.append(key)
    return result


def _exists(s3: Any, bucket: str, key: str, version_id: str) -> bool:
    try:
        s3.head_object(Bucket=bucket, Key=key, VersionId=version_id)
        return True
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NoSuchVersion", "NotFound"):
            return False
        raise


def _merge(s3: Any, bucket: str, inputs: List[WriteRecord], dest_key: str, metadata: Dict[str, str], root: str
           ) -> WriteRecord:
    workdir = tempfile.mkdtemp(prefix="catalog-compact-")
    try:
        out_path = os.path.join(workdir, "merged.parquet")
        writer = None
        try:
            for index, record in enumerate(inputs):
                path = os.path.join(workdir, f"in-{index}.parquet")
                body = s3.get_object(Bucket=bucket, Key=record["key"], VersionId=record["versionId"])["Body"]
                with open(path, "wb") as handle:
                    while True:
                        chunk = body.read(8 * 1024 * 1024)
                        if not chunk:
                            break
                        handle.write(chunk)
                parquet_file = pq.ParquetFile(path, thrift_string_size_limit=PARQUET_THRIFT_STRING_LIMIT,
                                              thrift_container_size_limit=PARQUET_THRIFT_CONTAINER_LIMIT)
                if writer is None:
                    writer = pq.ParquetWriter(out_path, parquet_file.schema_arrow, compression="snappy")
                for group in range(parquet_file.num_row_groups):
                    writer.write_table(parquet_file.read_row_group(group))
                os.unlink(path)
        finally:
            if writer is not None:
                writer.close()
        with open(out_path, "rb") as handle:
            return put_stamped_object(s3, bucket, dest_key, handle, metadata, size=os.path.getsize(out_path),
                                      root=root)
    finally:
        for name in os.listdir(workdir):
            os.unlink(os.path.join(workdir, name))
        os.rmdir(workdir)


def _batches(parts: List[WriteRecord], budget: int) -> List[List[WriteRecord]]:
    """Consecutive groups whose total size stays within ``budget``; a group of one is not a merge."""
    groups: List[List[WriteRecord]] = []
    current: List[WriteRecord] = []
    size = 0
    for part in parts:
        if current and size + int(part["bytes"]) > budget:
            groups.append(current)
            current, size = [], 0
        current.append(part)
        size += int(part["bytes"])
    if current:
        groups.append(current)
    return [group for group in groups if len(group) > 1]


def compact_source_parts(s3: Any, bucket: str, folder: str, written: List[WriteRecord], metadata: Dict[str, str],
                         below: int = COMPACT_BELOW_BYTES, part_max: int = PART_MAX_BYTES, *, root: str) -> List[WriteRecord]:
    """Merge, per source key, this run's parts in ``folder`` that are each below ``below`` bytes into one part named
    with the next free index of that source key (more than one when their total passes ``part_max``), delete the
    merged inputs by ``VersionId``, and return ``written`` with the inputs replaced by the merged parts. Parts of
    two source keys are never merged. A repeat (inputs already deleted) finds the merged part instead."""
    in_folder = [r for r in written if r["key"].startswith(folder) and part_source_key(r["key"]) is not None
                 and "/" not in r["key"][len(folder):]]
    by_source: Dict[str, List[WriteRecord]] = {}
    for record in in_folder:
        by_source.setdefault(part_source_key(record["key"]), []).append(record)
    replaced: Set[Tuple[str, str]] = set()
    added: List[WriteRecord] = []
    for source_key, records in sorted(by_source.items()):
        records.sort(key=lambda r: r["key"])
        small = [r for r in records if int(r["bytes"]) < below]
        next_number = max(part_number(r["key"]) for r in records) + 1
        for group in _batches(small, part_max):
            dest_key = folder + catalogLayout.part_name(source_key, next_number)
            next_number += 1
            if all(_exists(s3, bucket, r["key"], r["versionId"]) for r in group):
                merged = _merge(s3, bucket, group, dest_key, metadata, root)
                for record in group:
                    delete_version(s3, bucket, record["key"], record["versionId"], root=root)
            else:
                # A repeat: an earlier attempt merged the group (and, for an appended table, may have copied the
                # merged part and deleted it from the staging folder; the append's HEAD-first repeat then finds
                # the copy by this name and never reads the staging key).
                try:
                    head = s3.head_object(Bucket=bucket, Key=dest_key)
                except ClientError as error:
                    if error.response.get("Error", {}).get("Code") not in ("404", "NoSuchKey", "NotFound"):
                        raise
                    head = {"VersionId": "", "ContentLength": sum(int(r["bytes"]) for r in group)}
                merged = {"key": dest_key, "versionId": head.get("VersionId") or "",
                          "bytes": int(head.get("ContentLength", 0)), "unchangedCopy": False}
            replaced.update((r["key"], r["versionId"]) for r in group)
            added.append(merged)
    return [r for r in written if (r["key"], r["versionId"]) not in replaced] + added
