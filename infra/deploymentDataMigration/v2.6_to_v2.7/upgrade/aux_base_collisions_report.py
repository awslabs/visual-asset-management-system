# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The ``auxBaseCollisionsReport`` step of the v2.6 to v2.7 migration (issue #2355).

A report-only step: it changes nothing. It has no ``--execute`` behaviour, writes no table row and no Amazon S3
object, and a repeat run gives the same report.

The auxiliary bucket keeps the preview and viewer data of every asset bucket under ``{databaseId}/{file key}/``,
with no bucket in the key. Two assets of one database in different buckets whose locations produce overlapping
auxiliary bases (``{location without a trailing /}/``, one a prefix of the other) share that data: each reads the
other's previews and viewer data, and each deletes the other's on a file delete, archive, move or asset delete.
From v2.7.0 the API refuses to create such a pair; this step lists the pairs that already exist (assets created on
v2.6.x, or while the location index was not ready).

It reads the S3 asset buckets table and the asset table with paged ``Scan`` calls (the asset table twice: the
first pass reads only the database, asset and bucket ids to find the databases that span more than one bucket
name, the second reads the locations of those databases' assets only, so memory is bounded by them). Each such
database's bases are sorted and walked with a stack of enclosing bases, so the work is O(n log n) in the assets
of the database plus the pairs found. Archived assets (the ``<databaseId>#deleted`` partition) are included: their
auxiliary data is cleared when they are deleted for good.

One JSON line per colliding pair goes to ``auxBaseCollisionsReport-report-<UTC time>.jsonl`` (the databaseId,
both asset ids, bucket names, locations and whether each is archived). The report is for the operator's terminal
and files only. To resolve a pair, archive one asset or move it to a location the other does not overlap, then
regenerate its previews; see the README.

Standard library and botocore only; it imports no backend code.
"""

import json
import os
from datetime import datetime, timezone
from typing import Callable, Dict, Iterator, List, Optional, Set, Tuple

STEP = 'auxBaseCollisionsReport'
ARCHIVED_SUFFIX = '#deleted'
DEFAULT_MAX_PAIRS = 1000

KIND_COLLISION = 'auxBaseCollision'
KINDS = (KIND_COLLISION,)


def _s(item: Dict, name: str) -> str:
    value = item.get(name) or {}
    return value.get('S', '') if isinstance(value, dict) else ''


def _scan(dynamodb_client, table: str, projection: str, names: Optional[Dict[str, str]] = None) -> Iterator[Dict]:
    kwargs = {'TableName': table, 'ProjectionExpression': projection}
    if names:
        kwargs['ExpressionAttributeNames'] = names
    while True:
        response = dynamodb_client.scan(**kwargs)
        for item in response.get('Items', []):
            yield item
        if 'LastEvaluatedKey' not in response:
            return
        kwargs['ExclusiveStartKey'] = response['LastEvaluatedKey']


def normalize_location(key: Optional[str]) -> str:
    """The location key in its stored S3 form: no leading ``/``; empty for no location."""
    return (key or "").lstrip("/")


def aux_base(location: Optional[str]) -> str:
    """The auxiliary base of a location within its database: the normalized key as stored, with one ``/`` added
    when it has none at the end; empty for the bucket root."""
    key = normalize_location(location)
    if not key:
        return ""
    return key if key.endswith("/") else f"{key}/"


def aux_bases_overlap(first: Optional[str], second: Optional[str]) -> bool:
    """Whether two locations of one database produce overlapping auxiliary bases (one base starts with the
    other). Equal to ``common.assetLocations.aux_bases_overlap`` (checked by a parity test)."""
    a, b = aux_base(first), aux_base(second)
    return a.startswith(b) or b.startswith(a)


def report_path(output_dir: str, started: datetime) -> str:
    return os.path.join(output_dir, f"{STEP}-report-{started.strftime('%Y%m%dT%H%M%SZ')}.jsonl")


class Report:
    def __init__(self, path: str, log: Callable[[str], None]):
        self.path = path
        self.log = log
        self.counts: Dict[str, int] = {kind: 0 for kind in KINDS}
        self.errors = 0
        self._file = open(path, 'w', encoding='utf-8')

    def add(self, kind: str, **fields) -> None:
        self.counts[kind] += 1
        self._file.write(json.dumps({'kind': kind, **fields}, sort_keys=True) + '\n')

    def error(self, message: str, **fields) -> None:
        self.errors += 1
        self.log(message)
        self._file.write(json.dumps({'kind': 'error', 'message': message, **fields}, sort_keys=True) + '\n')

    def close(self) -> None:
        self._file.close()


Row = Tuple[str, str, str, str, bool]  # (base, location, bucketName, assetId, archived)


def colliding_pairs(rows: List[Row]) -> Iterator[Tuple[Row, Row]]:
    """Every pair of rows of one database in different buckets whose bases overlap. The rows are sorted by base
    and walked with a stack of enclosing bases: the stack is always a chain of bases each a prefix of the next,
    so every row still on it when a row arrives overlaps that row."""
    stack: List[Row] = []
    for row in sorted(rows):
        while stack and not row[0].startswith(stack[-1][0]):
            stack.pop()
        for enclosing in stack:
            if enclosing[2] != row[2]:
                yield enclosing, row
        stack.append(row)


def run_report(dynamodb_client, tables: Dict[str, str], output_dir: str, max_pairs: int = DEFAULT_MAX_PAIRS,
               log: Callable[[str], None] = print, now: Optional[datetime] = None) -> Dict:
    """Build the report. `tables` names ``buckets`` and ``assets``."""
    started = now or datetime.now(timezone.utc)
    os.makedirs(output_dir, exist_ok=True)
    report = Report(report_path(output_dir, started), log)
    try:
        bucket_names: Dict[str, str] = {}
        for row in _scan(dynamodb_client, tables['buckets'], 'bucketId, bucketName'):
            bucket_names[_s(row, 'bucketId')] = _s(row, 'bucketName')

        # Pass 1: the bucket names each database's assets (live and archived) sit in
        names_by_database: Dict[str, Set[str]] = {}
        for row in _scan(dynamodb_client, tables['assets'], 'databaseId, assetId, bucketId'):
            database_id = _s(row, 'databaseId').replace(ARCHIVED_SUFFIX, '')
            bucket_id = _s(row, 'bucketId')
            names_by_database.setdefault(database_id, set()).add(bucket_names.get(bucket_id) or f"bucketId:{bucket_id}")
        spanning = {database for database, names in names_by_database.items() if len(names) > 1}
        del names_by_database

        # Pass 2: the locations of the assets of those databases only
        rows_by_database: Dict[str, List[Row]] = {}
        if spanning:
            for row in _scan(dynamodb_client, tables['assets'], 'databaseId, assetId, bucketId, assetLocation'):
                raw_database = _s(row, 'databaseId')
                database_id = raw_database.replace(ARCHIVED_SUFFIX, '')
                if database_id not in spanning:
                    continue
                location = (((row.get('assetLocation') or {}).get('M') or {}).get('Key') or {}).get('S', '')
                base = aux_base(location)
                if not base:
                    continue
                bucket_id = _s(row, 'bucketId')
                rows_by_database.setdefault(database_id, []).append(
                    (base, normalize_location(location), bucket_names.get(bucket_id) or f"bucketId:{bucket_id}",
                     _s(row, 'assetId'), raw_database.endswith(ARCHIVED_SUFFIX)))

        for database_id in sorted(rows_by_database):
            for first, second in colliding_pairs(rows_by_database[database_id]):
                if report.counts[KIND_COLLISION] >= max_pairs:
                    report.error(f"The report stopped after {max_pairs} pairs; raise "
                                 "aux_base_collisions_report_max_pairs to see the rest.")
                    return {'counts': dict(report.counts), 'errors': report.errors, 'report': report.path}
                report.add(KIND_COLLISION, databaseId=database_id,
                           first={'assetId': first[3], 'bucketName': first[2], 'location': first[1],
                                  'archived': first[4]},
                           second={'assetId': second[3], 'bucketName': second[2], 'location': second[1],
                                   'archived': second[4]})
    finally:
        report.close()
    return {'counts': dict(report.counts), 'errors': report.errors, 'report': report.path}


def summary_lines(result: Dict) -> List[str]:
    counts = result['counts']
    lines = [f"{kind}: {counts[kind]}" for kind in KINDS]
    lines.append(f"errors: {result['errors']}")
    lines.append(f"report: {result['report']}")
    return lines


def exit_status(result: Dict) -> int:
    """0 unless a read failed or the report was cut short; a finding is not a failure."""
    return 1 if result['errors'] else 0
