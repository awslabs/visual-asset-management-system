# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""
v2.6 to v2.7 upgrade step fileVersionHistoryBackfill (#2151): write the file version history rows that existing
asset files and delete markers lack.

The file version history (AssetFileVersionHistoryStorageTable) holds one row per version of an asset file, which
names the version's change source (upload, workflowExecution, fileArchive, direct, ...). Bucket sync writes it for
each version it sees; a version written before the table existed, while no asset held its key, or when that
best-effort write failed has none. The 2.7 file routes give such a version the change source its own metadata
names, or direct, but only this step records it.

For every asset row, live and archived, the step lists every version and delete marker its stored location
holds (the keys of another asset whose location is deeper are that asset's; folder markers and VAMS system
folders are left out) and, for each one without a row:

-   a version: one HeadObject of that version, then a row from its own metadata (``vams-changesource`` and the
    provenance keys); a version without ``vams-changesource`` was written straight to Amazon S3: ``direct``.
-   a delete marker: a ``direct`` row (a marker carries no metadata; VAMS has written the row of the markers it
    makes since the history table exists).

A row is written with a conditional PutItem (``attribute_not_exists``), so a row that exists, or one bucket sync
writes while the step runs, is never replaced, and a repeat writes nothing. A dry run (the default) writes
nothing and reports what a real run would write. No Amazon S3 object is changed. One JSON line per asset goes to
``fileVersionHistoryBackfill-<dry-run|execute>-report-<UTC time>.jsonl``; the scan position is saved after every
page and ``--resume`` continues from it.

It runs on the operator's machine without the backend; the names it shares with the backend are pinned to it
by infra/test/platform/migrationTooling.test.ts.
"""

import json
import logging
import os
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

from boto3.dynamodb.types import TypeSerializer
from botocore.exceptions import ClientError

import asset_location_file_to_folder as file_to_folder

logger = logging.getLogger(__name__)

STEP = 'fileVersionHistoryBackfill'

# Mirrors common.s3MetadataKeys: the change-source key, its value for a write made outside VAMS, the relocation
# value and the provenance keys with the history columns they fill (CHANGE_PROVENANCE_COLUMNS).
CHANGE_SOURCE_METADATA_KEY = 'vams-changesource'
CHANGE_SOURCE_DIRECT = 'direct'
CHANGE_SOURCE_FILE_RELOCATE = 'fileRelocate'
PROVENANCE_COLUMNS = (
    ('vams-changeuserid', 'changeUserId'),
    ('vams-changeworkflowid', 'changeWorkflowId'),
    ('vams-changeworkflowexecutionid', 'changeWorkflowExecutionId'),
    ('vams-changeassetidfrom', 'changeAssetIdFrom'),
    ('vams-changedatabaseidfrom', 'changeDatabaseIdFrom'),
    ('vams-changeassetfilepathfrom', 'changeAssetFilePathFrom'),
    ('vams-changeassetfileversionfrom', 'changeAssetFileVersionFrom'),
)
# Mirrors common.s3PathPatterns.RESERVED_S3_PREFIX_FOLDERS: a key with one of these path segments is VAMS
# system data, which bucket sync never records.
RESERVED_S3_PREFIX_FOLDERS = frozenset({
    'pipeline', 'pipelines', 'preview', 'previews', 'temp-upload', 'temp-uploads', 'workspace', 'workspaces'})
# The file version history table's index of one asset's rows (storageBuilder-nestedStack.ts).
HISTORY_BY_ASSET_INDEX = 'DatabaseIdAssetIdIndex'
# How a row this step wrote was found, in the row's resolvedBy (bucket sync writes fastPath, import, ...).
RESOLVED_BY_BACKFILL = 'upgradeBackfill'

PAGE_SIZE = 100
_GONE_CODES = ('404', 'NoSuchKey', 'NoSuchVersion', 'NotFound', '405', 'MethodNotAllowed')
_SERIALIZER = TypeSerializer()

COUNTERS = ('assets-scanned', 'assets-without-registration', 'versions', 'delete-markers', 'already-recorded',
            'would-write', 'written', 'held-by-another-asset', 'ambiguous-owner', 'gone', 'errors')


#######################
# Reads
#######################

def _plain(wire: Dict) -> str:
    return wire.get('S', '') if isinstance(wire, dict) else ''


def read_context(dynamodb_client, cfg: Dict) -> Tuple[Dict[str, Tuple[str, str]],
                                                     Dict[str, file_to_folder.BucketLocations]]:
    """The bucket registrations (bucketId -> (bucket name, base prefix)) and every stored location per bucket name,
    live and archived rows, so a key is matched to the deepest location that holds it."""
    registrations = {}
    for item in file_to_folder._paginate(dynamodb_client.scan, TableName=cfg['s3_asset_buckets_storage_table_name'],
                                         ProjectionExpression='bucketId, bucketName, baseAssetsPrefix'):
        if _plain(item.get('bucketId')) and _plain(item.get('bucketName')):
            registrations[_plain(item['bucketId'])] = (_plain(item['bucketName']),
                                                       _plain(item.get('baseAssetsPrefix')))
    locations: Dict[str, file_to_folder.BucketLocations] = {}
    for row in file_to_folder._paginate(dynamodb_client.scan, TableName=cfg['asset_storage_table_name'],
                                        ProjectionExpression='databaseId, assetId, bucketId, assetLocation'):
        bucket = registrations.get(file_to_folder._s(row, 'bucketId'), ('', ''))[0]
        location = file_to_folder._location_of(row)
        if bucket and location:
            locations.setdefault(bucket, file_to_folder.BucketLocations()).add(
                location, file_to_folder._s(row, 'databaseId'), file_to_folder._s(row, 'assetId'))
    return registrations, locations


def owner_of(locations: Optional[file_to_folder.BucketLocations], key: str) -> Tuple[str, Optional[Tuple[str, str]]]:
    """``('found', (databaseId, assetId))`` for the asset whose stored location is the deepest that holds ``key``
    (a live asset before an archived one at that location), ``('ambiguous', None)`` when two live or two
    archived assets share it, ``('none', None)`` when no location holds it."""
    if locations is None:
        return 'none', None
    holding = [(loc, holder) for loc, holder in locations.related(key) if file_to_folder.contains(loc, key)]
    if not holding:
        return 'none', None
    deepest = max(len(loc) for loc, _ in holding)
    holders = list(dict.fromkeys(holder for loc, holder in holding if len(loc) == deepest))
    live = [h for h in holders if not h[0].endswith(file_to_folder.ARCHIVED_SUFFIX)]
    chosen = live if live else holders
    return ('found', chosen[0]) if len(chosen) == 1 else ('ambiguous', None)


def is_system_key(key: str) -> bool:
    return any(part in RESERVED_S3_PREFIX_FOLDERS for part in key.split('/'))


def recorded_versions(dynamodb_client, table: str, database_id: str, asset_id: str) -> set:
    """(filePath, versionId) of every history row of one asset."""
    rows = file_to_folder._paginate(
        dynamodb_client.query, TableName=table, IndexName=HISTORY_BY_ASSET_INDEX,
        KeyConditionExpression='#k = :v', ExpressionAttributeNames={'#k': 'databaseId:assetId'},
        ExpressionAttributeValues={':v': {'S': f"{database_id}:{asset_id}"}})
    return {(_plain(row.get('filePath')), _plain(row.get('versionId'))) for row in rows}


#######################
# Rows
#######################

def change_fields(metadata: Optional[Dict]) -> Dict[str, str]:
    """The change fields a version's own metadata names (common.s3MetadataKeys.change_fields_from_metadata); a
    relocated version (``fileRelocate``) also gets ``relocatedBy``, as assetLocationFileToFolder writes it for a
    copy whose source had no row."""
    metadata = metadata or {}
    source = metadata.get(CHANGE_SOURCE_METADATA_KEY) or CHANGE_SOURCE_DIRECT
    fields = {'changeSource': source}
    if source != CHANGE_SOURCE_DIRECT:
        for meta_key, column in PROVENANCE_COLUMNS:
            if metadata.get(meta_key):
                fields[column] = metadata[meta_key]
    if source == CHANGE_SOURCE_FILE_RELOCATE:
        fields['relocatedBy'] = CHANGE_SOURCE_FILE_RELOCATE
    return fields


def history_row(database_id: str, asset_id: str, file_path: str, entry: Dict,
                fields: Dict[str, str], head: Optional[Dict] = None) -> Dict:
    """One file version history row, in the shape bucket sync writes (sqsBucketSync.build_history_record)."""
    last_modified = entry.get('LastModified')
    row = {
        'databaseId:assetId:filePath': f"{database_id}:{asset_id}:{file_path}",
        'versionId': entry.get('VersionId') or 'null',
        'databaseId:assetId': f"{database_id}:{asset_id}",
        'databaseId': database_id,
        'assetId': asset_id,
        'filePath': file_path,
        'recordCreated': datetime.now(timezone.utc).replace(tzinfo=None).isoformat() + 'Z',
        's3LastModified': last_modified.isoformat() if hasattr(last_modified, 'isoformat') else str(last_modified or ''),
        'resolvedBy': RESOLVED_BY_BACKFILL,
        **fields,
    }
    if head is not None:
        if head.get('ETag'):
            row['etag'] = str(head['ETag']).strip('"')
        if head.get('ContentLength') is not None:
            row['size'] = int(head['ContentLength'])
    return row


def put_row(dynamodb_client, table: str, row: Dict) -> bool:
    """Write a row only when none has its key. Returns False when one does."""
    try:
        dynamodb_client.put_item(TableName=table, Item={k: _SERIALIZER.serialize(v) for k, v in row.items()},
                                 ConditionExpression='attribute_not_exists(versionId)')
        return True
    except ClientError as e:
        if file_to_folder._error_code(e) == 'ConditionalCheckFailedException':
            return False
        raise


#######################
# One asset
#######################

def backfill_asset(dynamodb_client, s3_client, cfg: Dict, row: Dict,
                   registrations: Dict[str, Tuple[str, str]],
                   locations: Dict[str, file_to_folder.BucketLocations],
                   dry_run: bool, counts: Dict[str, int]) -> Dict:
    """Record the versions and markers of one asset that have no history row. Returns its report line."""
    database_id = file_to_folder._s(row, 'databaseId')
    asset_id = file_to_folder._s(row, 'assetId')
    live_database_id = file_to_folder._live_database_id(database_id)
    line = {'databaseId': live_database_id, 'assetId': asset_id, 'archived': database_id != live_database_id}
    bucket = registrations.get(file_to_folder._s(row, 'bucketId'), ('', ''))[0]
    location = file_to_folder._location_of(row)
    if not bucket or not location:
        counts['assets-without-registration'] += 1
        line['outcome'] = 'no-registration-or-location'
        return line
    line.update({'bucket': bucket, 'location': location})
    found = {name: 0 for name in ('versions', 'delete-markers', 'already-recorded', 'would-write', 'written',
                                  'held-by-another-asset', 'ambiguous-owner', 'gone', 'errors')}
    recorded = recorded_versions(dynamodb_client, cfg['asset_file_version_history_storage_table_name'],
                                 live_database_id, asset_id)
    for entry in file_to_folder.list_versions(s3_client, bucket, location):
        key = entry.get('Key', '')
        if key.endswith('/') or not file_to_folder.contains(location, key) or is_system_key(key):
            continue
        status, holder = owner_of(locations.get(bucket), key)
        if status == 'ambiguous':
            found['ambiguous-owner'] += 1
            continue
        if holder != (database_id, asset_id):
            found['held-by-another-asset'] += 1
            continue
        found['delete-markers' if entry['Marker'] else 'versions'] += 1
        file_path = file_to_folder.relative_path_in(location, key)
        if not file_path:
            continue
        file_path = file_path if file_path.startswith('/') else '/' + file_path
        version_id = entry.get('VersionId') or 'null'
        if (file_path, version_id) in recorded:
            found['already-recorded'] += 1
            continue
        try:
            head = None
            if entry['Marker']:
                fields = {'changeSource': CHANGE_SOURCE_DIRECT}
            else:
                head_kwargs = {'Bucket': bucket, 'Key': key}
                if version_id != 'null':
                    head_kwargs['VersionId'] = version_id
                try:
                    head = s3_client.head_object(**head_kwargs)
                except ClientError as e:
                    if file_to_folder._error_code(e) in _GONE_CODES:
                        found['gone'] += 1
                        continue
                    raise
                fields = change_fields(head.get('Metadata'))
            if dry_run:
                found['would-write'] += 1
                continue
            if put_row(dynamodb_client, cfg['asset_file_version_history_storage_table_name'],
                       history_row(live_database_id, asset_id, file_path, entry, fields, head)):
                found['written'] += 1
            else:
                found['already-recorded'] += 1
        except ClientError as e:
            found['errors'] += 1
            logger.error(f"{STEP}: {live_database_id}/{asset_id} {key} version {version_id}: "
                         f"{file_to_folder._error_code(e)}")
    for name, value in found.items():
        counts[name] += value
    line.update({name: value for name, value in found.items() if value})
    line['outcome'] = 'errors' if found['errors'] else ('done' if not dry_run else 'planned')
    return line


#######################
# The step
#######################

def _files(output_dir: str, dry_run: bool) -> Tuple[str, str]:
    mode = 'dry-run' if dry_run else 'execute'
    return (os.path.join(output_dir, f"{STEP}-{mode}-checkpoint.json"),
            os.path.join(output_dir, f"{STEP}-{mode}-report-"
                                     f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.jsonl"))


def run_backfill(dynamodb_client, s3_client, cfg: Dict, dry_run: bool, resume: bool = False,
                 limit: Optional[int] = None) -> Dict[str, int]:
    """Scan the asset table page by page and record each asset's missing rows. Saves the scan position after each
    page; ``resume`` continues from it and appends to that run's report."""
    checkpoint_path, report_path = _files(cfg['output_dir'], dry_run)
    counts = {name: 0 for name in COUNTERS}
    start_key = None
    if resume and os.path.exists(checkpoint_path):
        with open(checkpoint_path, 'r', encoding='utf-8') as f:
            saved = json.load(f)
        if saved.get('assetTable') == cfg['asset_storage_table_name'] and saved.get('startKey'):
            start_key = saved['startKey']
            counts.update({k: int(v) for k, v in (saved.get('counts') or {}).items() if k in counts})
            report_path = saved.get('report') or report_path
            logger.info(f"{STEP}: resuming from the position saved in {checkpoint_path}")
        else:
            logger.info(f"{STEP}: the run saved in {checkpoint_path} finished or is another table's; starting over")
    registrations, locations = read_context(dynamodb_client, cfg)
    kwargs = {'TableName': cfg['asset_storage_table_name'], 'Limit': PAGE_SIZE,
              'ProjectionExpression': 'databaseId, assetId, bucketId, assetLocation'}
    if start_key:
        kwargs['ExclusiveStartKey'] = start_key
    with open(report_path, 'a', encoding='utf-8') as report:
        while True:
            page = dynamodb_client.scan(**kwargs)
            for row in page.get('Items', []):
                if limit is not None and counts['assets-scanned'] >= limit:
                    return counts
                counts['assets-scanned'] += 1
                try:
                    line = backfill_asset(dynamodb_client, s3_client, cfg, row, registrations, locations, dry_run,
                                          counts)
                except ClientError as e:
                    # An asset whose location or rows cannot be read is reported; the next one goes on
                    counts['errors'] += 1
                    line = {'databaseId': file_to_folder._live_database_id(file_to_folder._s(row, 'databaseId')),
                            'assetId': file_to_folder._s(row, 'assetId'), 'outcome': 'errors',
                            'error': file_to_folder._error_code(e)}
                    logger.error(f"{STEP}: {line['databaseId']}/{line['assetId']} could not be read: {line['error']}")
                report.write(json.dumps(line) + '\n')
            report.flush()
            start_key = page.get('LastEvaluatedKey')
            with open(checkpoint_path, 'w', encoding='utf-8') as f:
                json.dump({'assetTable': cfg['asset_storage_table_name'], 'startKey': start_key,
                           'counts': counts, 'report': report_path}, f)
            if not start_key:
                break
            kwargs['ExclusiveStartKey'] = start_key
    logger.info(f"{STEP}: report {report_path}")
    return counts


def summary_lines(counts: Dict[str, int], dry_run: bool) -> List[str]:
    lines = [f"Assets scanned: {counts['assets-scanned']} (without a registration or location: "
             f"{counts['assets-without-registration']})",
             f"Versions: {counts['versions']}   Delete markers: {counts['delete-markers']}",
             f"Already recorded: {counts['already-recorded']}",
             (f"Would write: {counts['would-write']}" if dry_run else f"Written: {counts['written']}"),
             f"Held by another asset: {counts['held-by-another-asset']}   Shared location (not recorded): "
             f"{counts['ambiguous-owner']}   Gone while read: {counts['gone']}",
             f"Errors: {counts['errors']}"]
    return lines


def exit_status(counts: Dict[str, int]) -> int:
    return 1 if counts['errors'] else 0
