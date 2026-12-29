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
    provenance keys); a version without ``vams-changesource`` was written straight to Amazon S3, or by VAMS
    before v2.6.0, which stamped no change source: ``direct``.
-   a delete marker: a marker carries no metadata. Before this fix VAMS recorded the markers of its file and asset
    archives, but not the marker a move or rename leaves at the source (of the file and of each preview file
    that moves with it), the markers of the preview files an archive archives with their file, or the marker of
    a preview companion of another extension a workflow output replaced. The step attributes a move or rename source
    marker when the data names it deterministically: a version of another key of the same asset whose change
    source is ``fileMove`` or ``fileRename`` names this asset, this file's path and a version of this file as
    its copy source (``vams-changeassetidfrom``, ``vams-changedatabaseidfrom``, ``vams-changeassetfilepathfrom``,
    ``vams-changeassetfileversionfrom``), and the marker is the entry right after that version in the file's
    history. Such a marker gets that change source and the copying user. Every other marker, the preview files
    a move carried included (their copies are not stamped with the move), is recorded as ``direct``.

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
# Mirrors common.s3PathPatterns.RESERVED_S3_PREFIX_FOLDERS: a key whose first path segment below the
# registration's base prefix is one of these is VAMS system data, which bucket sync never records. The same
# name deeper in an asset's folders is asset data.
RESERVED_S3_PREFIX_FOLDERS = frozenset({
    'pipeline', 'pipelines', 'preview', 'previews', 'temp-upload', 'temp-uploads', 'workspace', 'workspaces'})
# The file version history table's index of one asset's rows (storageBuilder-nestedStack.ts).
HISTORY_BY_ASSET_INDEX = 'DatabaseIdAssetIdIndex'
# Mirrors common.s3MetadataKeys: the change sources whose copy leaves a delete marker at the source.
MOVE_CHANGE_SOURCES = frozenset({'fileMove', 'fileRename'})
# How a row this step wrote was found, in the row's resolvedBy (bucket sync writes fastPath, import, ...).
RESOLVED_BY_BACKFILL = 'upgradeBackfill'

PAGE_SIZE = 100
_GONE_CODES = ('404', 'NoSuchKey', 'NoSuchVersion', 'NotFound', '405', 'MethodNotAllowed')
_SERIALIZER = TypeSerializer()
_EPOCH = datetime.min.replace(tzinfo=timezone.utc)

COUNTERS = ('assets-scanned', 'assets-without-registration', 'versions', 'delete-markers', 'already-recorded',
            'would-write', 'written', 'moves-attributed', 'held-by-another-asset', 'ambiguous-owner', 'gone',
            'errors')
_ASSET_COUNTERS = COUNTERS[2:]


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


def is_system_key(key: str, prefix: str = '') -> bool:
    """Mirrors common.s3PathPatterns.is_system_key: the first segment below ``prefix`` (the whole key when it
    does not start with the prefix) names a reserved folder."""
    key = key.lstrip('/')
    base = (prefix or '').strip('/')
    if base and key.startswith(base + '/'):
        key = key[len(base) + 1:]
    return key.split('/', 1)[0] in RESERVED_S3_PREFIX_FOLDERS


_MOVE_FIELDS = ('changeSource', 'changeUserId', 'changeAssetIdFrom', 'changeDatabaseIdFrom',
                'changeAssetFilePathFrom', 'changeAssetFileVersionFrom')


def recorded_versions(dynamodb_client, table: str, database_id: str, asset_id: str) -> Dict[Tuple[str, str], Dict]:
    """Every history row of one asset by (filePath, versionId), with the change fields a move's copy names."""
    rows = file_to_folder._paginate(
        dynamodb_client.query, TableName=table, IndexName=HISTORY_BY_ASSET_INDEX,
        KeyConditionExpression='#k = :v', ExpressionAttributeNames={'#k': 'databaseId:assetId'},
        ExpressionAttributeValues={':v': {'S': f"{database_id}:{asset_id}"}})
    return {(_plain(row.get('filePath')), _plain(row.get('versionId'))): {f: _plain(row.get(f)) for f in _MOVE_FIELDS}
            for row in rows}


def move_source(fields: Dict, database_id: str, asset_id: str) -> Optional[Tuple[str, str, str, str]]:
    """``(source path, source version id, change source, user)`` when a version's change fields say a move or rename
    of a file of this asset copied it, else None."""
    if (fields.get('changeSource') in MOVE_CHANGE_SOURCES and fields.get('changeAssetIdFrom') == asset_id
            and fields.get('changeDatabaseIdFrom') == database_id and fields.get('changeAssetFilePathFrom')
            and fields.get('changeAssetFileVersionFrom')):
        return (fields['changeAssetFilePathFrom'], fields['changeAssetFileVersionFrom'], fields['changeSource'],
                fields.get('changeUserId') or '')
    return None


def marker_after(entries: List[Dict], version_id: str) -> Optional[str]:
    """The version id of the delete marker that is the entry right after version ``version_id`` in one key's
    history (``exact_versions``), oldest first, or None when that entry is not a marker or the version is not
    there. Amazon S3 lists a key's versions and its markers each newest first, so each list keeps that order (two
    entries can share a time) and the two are merged by time; a version and a marker with one time put the
    version first, as a move writes them."""
    versions = [e for e in entries if not e['Marker']][::-1]
    markers = [e for e in entries if e['Marker']][::-1]
    ordered = []
    while versions or markers:
        if markers and (not versions or (markers[0].get('LastModified') or _EPOCH)
                        < (versions[0].get('LastModified') or _EPOCH)):
            ordered.append(markers.pop(0))
        else:
            ordered.append(versions.pop(0))
    for index, entry in enumerate(ordered):
        if not entry['Marker'] and entry.get('VersionId') == version_id:
            following = ordered[index + 1] if index + 1 < len(ordered) else None
            return following.get('VersionId') if following and following['Marker'] else None
    return None


#######################
# Rows
#######################

def change_fields(metadata: Optional[Dict]) -> Dict[str, str]:
    """The change fields a version's own metadata names (common.s3MetadataKeys.change_fields_from_metadata); a
    relocated version (``fileRelocate``) also gets ``relocatedBy``, as assetLocationFileToFolder writes it for a
    copy whose source had no row. An encoded value (a non-ASCII user ID, asset ID or file path) is read as text."""
    metadata = {key: file_to_folder.decode_metadata_value(value) for key, value in (metadata or {}).items()}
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
        's3LastModified': (last_modified.isoformat() if hasattr(last_modified, 'isoformat')
                           else str(last_modified or '')),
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
    """Record the versions and markers of one asset that have no history row. Returns its report line.

    One listing of the asset's location: each row-less version is read and recorded as it is listed, and the
    row-less markers are kept until every version is known, so a move or rename that left a marker can be found
    from the copy's row or metadata (``move_source``). A key whose history cannot be read for that keeps its
    markers unrecorded (``errors``) rather than recording them as direct."""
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
    table = cfg['asset_file_version_history_storage_table_name']
    found = {name: 0 for name in _ASSET_COUNTERS}
    recorded = recorded_versions(dynamodb_client, table, live_database_id, asset_id)
    # (source object key, source version id) -> (change source, user) of each move or rename copy of this asset
    moves: Dict[Tuple[str, str], Tuple[str, str]] = {}

    def note_move(fields: Dict, copy_key: str) -> None:
        source = move_source(fields, live_database_id, asset_id)
        if source:
            source_key = file_to_folder.object_key_for(location, source[0])
            if source_key and source_key != copy_key:
                moves[(source_key, source[1])] = (source[2], source[3])

    for (path, _vid), fields in recorded.items():
        note_move(fields, file_to_folder.object_key_for(location, path) or '')

    def record(file_path: str, entry: Dict, fields: Dict, head: Optional[Dict] = None) -> None:
        if dry_run:
            found['would-write'] += 1
        elif put_row(dynamodb_client, table, history_row(live_database_id, asset_id, file_path, entry, fields, head)):
            found['written'] += 1
        else:
            found['already-recorded'] += 1

    base_prefix = registrations.get(file_to_folder._s(row, 'bucketId'), ('', ''))[1]
    pending_markers = []  # (key, file path, entry) of each row-less marker
    for entry in file_to_folder.list_versions(s3_client, bucket, location):
        key = entry.get('Key', '')
        if key.endswith('/') or not file_to_folder.contains(location, key) or is_system_key(key, base_prefix):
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
        if entry['Marker']:
            pending_markers.append((key, file_path, entry))
            continue
        # Always by version id: 'null' names the version written before the bucket had versioning, which a
        # read without an id would miss once a later version or a delete marker is current (#2151)
        head_kwargs = {'Bucket': bucket, 'Key': key, 'VersionId': version_id}
        try:
            try:
                head = s3_client.head_object(**head_kwargs)
            except ClientError as e:
                if file_to_folder._error_code(e) in _GONE_CODES:
                    found['gone'] += 1
                    continue
                raise
            fields = change_fields(head.get('Metadata'))
            note_move(fields, key)
            record(file_path, entry, fields, head)
        except ClientError as e:
            found['errors'] += 1
            logger.error(f"{STEP}: {live_database_id}/{asset_id} {key} version {version_id}: "
                         f"{file_to_folder._error_code(e)}")

    # The marker right after each copied source version, for the keys that have a row-less marker
    attributed: Dict[Tuple[str, str], Tuple[str, str]] = {}
    unreadable_keys = set()
    marker_keys = {key for key, _path, _entry in pending_markers}
    for source_key in sorted({k for k, _v in moves if k in marker_keys}):
        try:
            history = file_to_folder.exact_versions(s3_client, bucket, source_key)
        except ClientError as e:
            unreadable_keys.add(source_key)
            logger.error(f"{STEP}: {live_database_id}/{asset_id} {source_key}: its history could not be read to "
                         f"attribute a move ({file_to_folder._error_code(e)}); its markers are left unrecorded")
            continue
        for (key, source_version), move in moves.items():
            if key == source_key:
                marker_version = marker_after(history, source_version)
                if marker_version:
                    attributed[(key, marker_version)] = move

    for key, file_path, entry in pending_markers:
        if key in unreadable_keys:
            found['errors'] += 1
            continue
        move = attributed.get((key, entry.get('VersionId') or 'null'))
        fields = ({'changeSource': move[0], **({'changeUserId': move[1]} if move[1] else {})} if move
                  else {'changeSource': CHANGE_SOURCE_DIRECT})
        try:
            record(file_path, entry, fields)
            if move:
                found['moves-attributed'] += 1
        except ClientError as e:
            found['errors'] += 1
            logger.error(f"{STEP}: {live_database_id}/{asset_id} {key} marker {entry.get('VersionId')}: "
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


# Keys run_backfill adds to the counts it returns, beside COUNTERS: the assets an earlier run of a resumed scan had
# already scanned, and whether this run stopped at --limit before the scan's end.
RESUMED_ASSETS = 'resumed-after-assets'
STOPPED_AT_LIMIT = 'stopped-at-limit'


def _write_checkpoint(path: str, asset_table: str, start_key: Optional[Dict], counts: Dict[str, int],
                      report_path: str, report_offset: int, last_line: Optional[str],
                      stopped_at_limit: bool = False) -> None:
    """Save the scan position: the key of the last asset processed (None once the scan is done), the counts so far,
    the report, the report's size once that asset's line is in it and that line, through a temporary file, so a
    stopped write never leaves half a checkpoint."""
    temp = path + '.tmp'
    with open(temp, 'w', encoding='utf-8') as f:
        json.dump({'assetTable': asset_table, 'startKey': start_key,
                   'counts': {k: counts[k] for k in COUNTERS}, 'report': report_path,
                   'reportOffset': report_offset, 'lastLine': last_line,
                   'stoppedAtLimit': stopped_at_limit}, f)
    os.replace(temp, path)


def _settle_report(report_path: str, report_offset: int, last_line: str) -> None:
    """Make a resumed run's report agree with its checkpoint. The checkpoint is saved before the asset's report line
    is written, so a run that stopped between the two, or while writing the line, left the report short of the
    saved size: the partial line is cut and the saved line written. Lines past the saved size belong to no saved
    asset and are cut."""
    data = last_line.encode('utf-8')
    size = os.path.getsize(report_path) if os.path.exists(report_path) else 0
    if size == report_offset:
        return
    if size > report_offset:
        logger.warning(f"{STEP}: {report_path} runs past the position the checkpoint saved; the lines after it are "
                       "cut")
        os.truncate(report_path, report_offset)
        return
    start = report_offset - len(data)
    if size < start:
        logger.warning(f"{STEP}: {report_path} is shorter than the position the checkpoint saved; earlier lines are "
                       "missing from it")
        start = size
    if size > start:
        os.truncate(report_path, start)
    with open(report_path, 'ab') as f:
        f.write(data)
    logger.info(f"{STEP}: the last run stopped before the report line of the last asset it saved was written; "
                "that line is written now")


def run_backfill(dynamodb_client, s3_client, cfg: Dict, dry_run: bool, resume: bool = False,
                 limit: Optional[int] = None) -> Dict[str, int]:
    """Scan the asset table page by page and record each asset's missing rows.

    The scan position is saved after each asset, before its report line is written: the asset's key, the counts
    so far, the report, and the report's size with that line and the line itself. ``resume`` continues after the
    last asset saved, first writing its line again if the run stopped before that line was in the report, appends
    to that run's report and keeps its counts, so each asset is reported once and the counts are the whole scan's.
    An asset the run stopped in the middle of is processed again; the rows it had written by then are counted as
    already recorded. ``limit`` caps the assets this run scans; a run that stops there before the
    scan's end says so (``STOPPED_AT_LIMIT``) and keeps its position for ``--resume``. ``RESUMED_ASSETS`` is the
    number of assets the run it resumed had scanned."""
    os.makedirs(cfg['output_dir'], exist_ok=True)
    checkpoint_path, report_path = _files(cfg['output_dir'], dry_run)
    counts = {name: 0 for name in COUNTERS}
    start_key = None
    resumed_assets = 0
    last_line = None
    if resume and os.path.exists(checkpoint_path):
        with open(checkpoint_path, 'r', encoding='utf-8') as f:
            saved = json.load(f)
        if saved.get('assetTable') == cfg['asset_storage_table_name'] and saved.get('startKey'):
            start_key = saved['startKey']
            counts.update({k: int(v) for k, v in (saved.get('counts') or {}).items() if k in counts})
            report_path = saved.get('report') or report_path
            resumed_assets = counts['assets-scanned']
            last_line = saved.get('lastLine')
            if last_line and saved.get('reportOffset') is not None:
                _settle_report(report_path, int(saved['reportOffset']), last_line)
            logger.info(f"{STEP}: resuming after {resumed_assets} assets, from the position saved in "
                        f"{checkpoint_path}")
        else:
            logger.info(f"{STEP}: the run saved in {checkpoint_path} finished or is another table's; starting over")
    registrations, locations = read_context(dynamodb_client, cfg)
    kwargs = {'TableName': cfg['asset_storage_table_name'], 'Limit': PAGE_SIZE,
              'ProjectionExpression': 'databaseId, assetId, bucketId, assetLocation'}
    if start_key:
        kwargs['ExclusiveStartKey'] = start_key
    scanned_this_run = 0
    stopped = False
    report_offset = os.path.getsize(report_path) if os.path.exists(report_path) else 0
    with open(report_path, 'ab') as report:
        while not stopped:
            page = dynamodb_client.scan(**kwargs)
            for row in page.get('Items', []):
                if limit is not None and scanned_this_run >= limit:
                    stopped = True
                    break
                scanned_this_run += 1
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
                # The checkpoint first, then the line: a run that stops between the two left the report short of
                # the saved size, which --resume completes; the other order would report the asset twice
                last_line = json.dumps(line) + '\n'
                data = last_line.encode('utf-8')
                report_offset += len(data)
                start_key = {'databaseId': row['databaseId'], 'assetId': row['assetId']}
                _write_checkpoint(checkpoint_path, cfg['asset_storage_table_name'], start_key, counts, report_path,
                                  report_offset, last_line)
                report.write(data)
                report.flush()
            if stopped:
                break
            next_key = page.get('LastEvaluatedKey')
            if not next_key:
                _write_checkpoint(checkpoint_path, cfg['asset_storage_table_name'], None, counts, report_path,
                                  report_offset, last_line)
                break
            kwargs['ExclusiveStartKey'] = next_key
    if stopped:
        _write_checkpoint(checkpoint_path, cfg['asset_storage_table_name'], start_key, counts, report_path,
                          report_offset, last_line, stopped_at_limit=True)
        logger.warning(f"{STEP}: stopped at --limit {limit} after {scanned_this_run} assets this run; the scan is not "
                       f"finished. Run it again with --resume to continue after the last asset processed.")
    logger.info(f"{STEP}: report {report_path}")
    return {**counts, RESUMED_ASSETS: resumed_assets, STOPPED_AT_LIMIT: int(stopped)}


def summary_lines(counts: Dict[str, int], dry_run: bool) -> List[str]:
    lines = []
    if counts.get(STOPPED_AT_LIMIT):
        lines.append("STOPPED AT --limit: the scan is not finished; run the step again with --resume to continue")
    if counts.get(RESUMED_ASSETS):
        lines.append(f"Resumed after {counts[RESUMED_ASSETS]} assets an earlier run scanned; the counts below are "
                     "the whole scan's, that run included")
    lines += [f"Assets scanned: {counts['assets-scanned']} (without a registration or location: "
              f"{counts['assets-without-registration']})",
             f"Versions: {counts['versions']}   Delete markers: {counts['delete-markers']}",
             f"Already recorded: {counts['already-recorded']}",
             f"Delete markers attributed to a move or rename: {counts['moves-attributed']}",
             (f"Would write: {counts['would-write']}" if dry_run else f"Written: {counts['written']}"),
             f"Held by another asset: {counts['held-by-another-asset']}   Shared location (not recorded): "
             f"{counts['ambiguous-owner']}   Gone while read: {counts['gone']}",
             f"Errors: {counts['errors']}"]
    return lines


def outcome(counts: Dict[str, int]) -> str:
    """The run summary's outcome for the step: completed, failed, stopped at --limit (with what to run next), or
    failed and stopped at --limit, which says both."""
    failed = f"failed (exit {exit_status(counts)})" if exit_status(counts) else None
    if not counts.get(STOPPED_AT_LIMIT):
        return failed or "completed"
    stopped = (f"stopped at --limit after {counts['assets-scanned'] - counts.get(RESUMED_ASSETS, 0)} assets; "
               "run it again with --resume to continue")
    # A resumed run does not read the assets before its position again: the errors are retried by a run of the
    # whole scan once it has finished
    return f"{failed}; {stopped}, then once more to retry the errors" if failed else stopped


def exit_status(counts: Dict[str, int]) -> int:
    return 1 if counts['errors'] else 0
