# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The ``fileRecordPaths`` step of the v2.6 to v2.7 migration (#2387).

A file's metadata and attributes are keyed by the path the file is listed at (``databaseId:assetId:filePath``).
In v2.6.7 the web file panel sent the file's full Amazon S3 key as the path, so for an asset stored anywhere but
at ``{assetId}/`` the web wrote its records under ``/{full key}`` while the CLI wrote them under the listed path
(``/{path below the asset's location}``). From v2.7 every route maps a request path to a key and keys the records by
that key's listed path, so a record written under the full key is read as the file ``{location}{full key}``, which
does not exist: the metadata and attributes vanish from the web and the CLI, and nothing deletes them.

This step moves each such record to the listed path of the file it was written for. A record moves only when

* the file's full key is held by the asset's location and is a live object in the bucket,
* its path is not already the file's listed path, and
* its path is not the listed path of another file that exists (a file at ``{location}{location}x`` keeps the
  record named ``/{location}x``).

The move is one transaction (put at the new key, conditional on no record there; delete of the old record, conditional
on it being unchanged), so a repeat finds nothing to move and a record at the target path is never overwritten: a clash
is reported and both records stay. File version snapshot rows (``AssetFileMetadataVersions``) are history of an
earlier version and are not moved. Reads Amazon S3 for the candidates only; no object is changed.

Standard library and botocore only; it imports no backend code (the path helpers are the pinned copies in
``asset_location_file_to_folder.py``).
"""

import json
import os
import time
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional

from botocore.exceptions import ClientError

import asset_location_file_to_folder as paths

STEP = 'fileRecordPaths'
DEFAULT_PACE_SECONDS = 0.05
ASSET_INDEX = 'DatabaseIdAssetIdIndex'
ASSET_KEY = 'databaseId:assetId'
PATH_KEY = 'databaseId:assetId:filePath'
# (label, config key of the table, name of the table's sort key)
TABLES = (('file metadata', 'asset_file_metadata_storage_table_name', 'metadataKey'),
          ('file attributes', 'file_attribute_storage_table_name', 'attributeKey'))
COUNT_NAMES = ('assets', 'assets-with-candidates', 'records-moved', 'records-clash', 'records-gone',
               'records-changed', 'errors')
_NOT_FOUND = ('404', 'NoSuchKey', 'NotFound')


def listed_path_for(location: str, file_path: str, exists: Callable[[str], bool]) -> Optional[str]:
    """The path a record stored under ``file_path`` belongs under, or None when it stays where it is.

    ``exists`` answers whether a key is a live object. The record belongs under the listed path of the file whose
    full key it names, unless it already is a listed path of a file that exists."""
    key = file_path.lstrip('/')
    if not key:
        return None
    listed = paths.relative_path_in(location, key)
    if listed is None or listed == file_path:
        return None
    if file_path.startswith('/'):
        own = paths.object_key_for_path(location, file_path)
        if own is not None and exists(own):
            return None
    return listed if exists(key) else None


def _object_exists(s3_client, bucket: str, key: str) -> bool:
    try:
        s3_client.head_object(Bucket=bucket, Key=key)
        return True
    except ClientError as e:
        if str(e.response.get('Error', {}).get('Code')) in _NOT_FOUND:
            return False
        raise


def run_file_record_paths(dynamodb_client, s3_client_for: Callable[[str], object], cfg: Dict, dry_run: bool,
                          move_record: Callable, limit: Optional[int] = None,
                          pace_seconds: float = DEFAULT_PACE_SECONDS, now: Optional[datetime] = None,
                          sleep: Callable[[float], None] = time.sleep) -> Dict:
    """Move the full-key records of every asset. Returns ``{'counts': {...}, 'report': <path>}``."""
    started = now or datetime.now(timezone.utc)
    counts = {name: 0 for name in COUNT_NAMES}
    os.makedirs(cfg['output_dir'], exist_ok=True)
    report_path = os.path.join(
        cfg['output_dir'], f"{STEP}-{'dryrun' if dry_run else 'run'}-{started.strftime('%Y%m%dT%H%M%SZ')}.jsonl")
    registrations: Dict[str, Optional[Dict]] = {}

    def registration(bucket_id: str) -> Optional[Dict]:
        if bucket_id not in registrations:
            items = paths._query_all(dynamodb_client, cfg['s3_asset_buckets_storage_table_name'], 'bucketId',
                                     bucket_id)
            registrations[bucket_id] = items[0] if items else None
        return registrations[bucket_id]

    with open(report_path, 'w') as report_file:
        def report(entry: Dict) -> None:
            report_file.write(json.dumps(entry, sort_keys=True, default=str) + '\n')

        for row in paths._paginate(dynamodb_client.scan, TableName=cfg['asset_storage_table_name'],
                                   ProjectionExpression='databaseId, assetId, bucketId, assetLocation'):
            if limit is not None and counts['assets'] >= limit:
                break
            counts['assets'] += 1
            location = paths._location_of(row)
            bucket_id = paths._s(row, 'bucketId')
            registered = registration(bucket_id) if bucket_id else None
            if not location or registered is None or not paths._s(registered, 'bucketName'):
                continue
            database_id = paths._live_database_id(paths._s(row, 'databaseId'))
            asset_id = paths._s(row, 'assetId')
            asset = f"{database_id}:{asset_id}"
            bucket = paths._s(registered, 'bucketName')
            base = {'database_id': database_id, 'asset_id': asset_id, 'bucket': bucket}
            existence: Dict[str, bool] = {}
            client = None

            def exists(key: str) -> bool:
                nonlocal client
                if key not in existence:
                    if client is None:
                        client = s3_client_for(paths._s(registered, 'bucketRegion'))
                    existence[key] = _object_exists(client, bucket, key)
                return existence[key]

            counted = False
            for label, table_key, item_key in TABLES:
                table = cfg.get(table_key)
                if not table:
                    continue
                try:
                    items = paths._query_all(dynamodb_client, table, ASSET_KEY, asset, ASSET_INDEX)
                except ClientError as e:
                    counts['errors'] += 1
                    report(dict(base, table=label, action='failed to read the records', detail=str(e)))
                    continue
                for item in items:
                    composite = paths._s(item, PATH_KEY)
                    if not composite.startswith(asset + ':'):
                        continue
                    source = composite[len(asset) + 1:]
                    try:
                        target = listed_path_for(location, source, exists)
                    except ClientError as e:
                        counts['errors'] += 1
                        report(dict(base, table=label, **{'from': source}, action='failed to read the object',
                                    detail=str(e)))
                        continue
                    if target is None:
                        continue
                    if not counted:
                        counts['assets-with-candidates'] += 1
                        counted = True

                    def changes(current: Dict, target=target) -> Dict[str, str]:
                        changed = {PATH_KEY: f"{asset}:{target}"}
                        if 'filePath' in current:
                            changed['filePath'] = target
                        return changed

                    try:
                        outcome = move_record(dynamodb_client, table, item, (item_key, PATH_KEY), changes, dry_run)
                    except ClientError as e:
                        counts['errors'] += 1
                        report(dict(base, table=label, **{'from': source, 'to': target}, action='failed',
                                    detail=str(e)))
                        continue
                    counts[{'moved': 'records-moved', 'would move': 'records-moved', 'clash': 'records-clash',
                            'gone': 'records-gone', 'changed': 'records-changed'}[outcome]] += 1
                    report(dict(base, table=label, **{'from': source, 'to': target}, action=outcome))
                    if not dry_run and outcome == 'moved' and pace_seconds:
                        sleep(pace_seconds)
    return {'counts': counts, 'report': report_path}


def summary_lines(result: Dict, dry_run: bool) -> List[str]:
    c = result['counts']
    verb = 'that would be moved' if dry_run else 'moved'
    return [f"Assets examined:                 {c['assets']}",
            f"Assets with records to move:     {c['assets-with-candidates']}",
            f"Records {verb}:{' ' * max(1, 25 - len(verb))}{c['records-moved']}",
            f"Left, a record is at the target: {c['records-clash']} (both stay; reconcile by hand)",
            f"Left, changed or gone meanwhile: {c['records-changed'] + c['records-gone']} (run the step again)",
            f"Errors:                          {c['errors']}",
            f"Report: {result['report']}"]


def exit_status(result: Dict) -> int:
    """1 when a read or write failed or a record changed under the step (a repeat settles it); a clash is a
    reported finding for the operator, not a failure."""
    c = result['counts']
    return 1 if c['errors'] or c['records-changed'] else 0
