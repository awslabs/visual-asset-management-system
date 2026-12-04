# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The ``bucketsAndAssetLifecycleReport`` step of the v2.6 to v2.7 migration (issues #1769, #1685, #1986, #2152, #1385).

A report-only step: it lists records that need an administrator's decision after the upgrade and changes
nothing. It has no ``--execute`` behaviour, writes no table row and no Amazon S3 object, and a repeat run gives
the same report. It reads the S3 asset buckets, database, asset and pipeline tables (one paged ``Scan`` each,
sharing the asset scan), and, for the checks that need it, Amazon S3 (``HeadObject``, ``ListObjectsV2`` with
``MaxKeys=1``) and AWS Lambda (``GetFunction``).

Findings, one JSON line each in ``bucketsAndAssetLifecycleReport-report-<UTC time>.jsonl``:

1. ``disconnectedRegistration``: a bucket registration whose entry left the configuration (stored ``retired``),
   with its bucket, prefix, the databases that name it and its live and archived assets. Reconnect the bucket
   (same bucket and prefix) or archive or delete its assets.
2. ``pipelineFunction``: a Lambda function VAMS created for a pipeline (``executionConfig.lambda.isProvided``
   false), whether the pipeline is archived, whether the function still exists and whether it carries the
   ``VAMS:pipelineId`` tag (functions created before 2.7.0 do not). Delete a function by hand when its pipeline is
   gone for good.
3. ``emptyRootFileAsset``: an asset bucket sync created for a file placed directly under a registration's base
   prefix: its folder holds nothing but a marker while an object named like the folder (without the final slash)
   exists.
4. ``nonPrintableAssetId``: an asset ID with a control character, which bucket sync refuses from 2.7.0.
5. ``orphanFolder`` (only with ``report_orphan_folders``): a first-level folder under an active registration that
   holds only a folder marker and that no asset row (live or archived) names, left by a failed asset create. One
   listing per registration, bounded by ``max_keys``.

Standard library and botocore only; it imports no backend code.
"""

import json
import os
from datetime import datetime, timezone
from typing import Callable, Dict, Iterator, List, Optional, Set

from botocore.exceptions import ClientError

STEP = 'bucketsAndAssetLifecycleReport'
ARCHIVED_SUFFIX = '#deleted'
DEFAULT_MAX_KEYS = 100000
DEFAULT_MAX_HEADS = 100000

KIND_DISCONNECTED = 'disconnectedRegistration'
KIND_PIPELINE_FUNCTION = 'pipelineFunction'
KIND_EMPTY_ROOT_FILE = 'emptyRootFileAsset'
KIND_NON_PRINTABLE = 'nonPrintableAssetId'
KIND_ORPHAN_FOLDER = 'orphanFolder'
KINDS = (KIND_DISCONNECTED, KIND_PIPELINE_FUNCTION, KIND_EMPTY_ROOT_FILE, KIND_NON_PRINTABLE, KIND_ORPHAN_FOLDER)


def _s(item: Dict, name: str) -> str:
    value = item.get(name) or {}
    return value.get('S', '') if isinstance(value, dict) else ''


def _bool(item: Dict, name: str) -> Optional[bool]:
    value = item.get(name) or {}
    return value.get('BOOL') if isinstance(value, dict) and 'BOOL' in value else None


def _scan(dynamodb_client, table: str, projection: Optional[str] = None,
          names: Optional[Dict[str, str]] = None) -> Iterator[Dict]:
    kwargs = {'TableName': table}
    if projection:
        kwargs['ProjectionExpression'] = projection
    if names:
        kwargs['ExpressionAttributeNames'] = names
    while True:
        response = dynamodb_client.scan(**kwargs)
        for item in response.get('Items', []):
            yield item
        if 'LastEvaluatedKey' not in response:
            return
        kwargs['ExclusiveStartKey'] = response['LastEvaluatedKey']


def s3_client_factory(session, default_region: Optional[str] = None) -> Callable[[str], object]:
    """A function returning an S3 client for a bucket Region ('' for the deployment's), from a boto3 session."""
    def client_for(bucket_region: str):
        return session.client('s3', region_name=bucket_region or default_region or None)
    return client_for


def report_path(output_dir: str, started: datetime) -> str:
    return os.path.join(output_dir, f"{STEP}-report-{started.strftime('%Y%m%dT%H%M%SZ')}.jsonl")


def normalize_prefix(prefix: str) -> str:
    """The prefix of a registration as the keys carry it: '' for the bucket root, else one trailing '/'."""
    prefix = (prefix or '').strip('/')
    return prefix + '/' if prefix else ''


def printable(value: str) -> bool:
    return value.isprintable()


def _marker_only(s3_client, bucket: str, folder_key: str) -> bool:
    """Whether the folder holds nothing but its own marker object (or nothing): at most the marker is listed."""
    response = s3_client.list_objects_v2(Bucket=bucket, Prefix=folder_key, MaxKeys=2)
    keys = [o['Key'] for o in response.get('Contents', [])]
    return all(key == folder_key for key in keys)


def _object_exists(s3_client, bucket: str, key: str) -> bool:
    try:
        s3_client.head_object(Bucket=bucket, Key=key)
        return True
    except ClientError as error:
        code = str(error.response.get('Error', {}).get('Code', ''))
        if code in ('404', 'NoSuchKey', 'NotFound'):
            return False
        raise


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


def run_report(dynamodb_client, s3_client_for: Callable[[str], object], lambda_client, tables: Dict[str, str],
               output_dir: str, report_orphan_folders: bool = False, max_keys: int = DEFAULT_MAX_KEYS,
               max_heads: int = DEFAULT_MAX_HEADS, log: Callable[[str], None] = print,
               now: Optional[datetime] = None) -> Dict:
    """Build the report. `tables` names ``buckets``, ``databases``, ``assets`` and ``pipelines``;
    `s3_client_for(region)` returns an S3 client for a bucket Region ('' for the deployment's)."""
    started = now or datetime.now(timezone.utc)
    os.makedirs(output_dir, exist_ok=True)
    report = Report(report_path(output_dir, started), log)
    try:
        registrations: Dict[str, Dict] = {}
        for row in _scan(dynamodb_client, tables['buckets']):
            registrations[_s(row, 'bucketId')] = {
                'bucketId': _s(row, 'bucketId'), 'bucketName': _s(row, 'bucketName'),
                'prefix': normalize_prefix(_s(row, 'baseAssetsPrefix')), 'region': _s(row, 'bucketRegion'),
                'disconnected': _bool(row, 'retired') is True,
                'runtime': _s(row, 'source') == 'runtime',
                'duplicate': bool(_s(row, 'duplicateOfBucketId')),
                # A row without a layout is {assetId}; only that layout puts an asset folder first under the prefix
                'assetFolders': '{databaseId}' not in _s(row, 'assetLayout'),
            }

        databases_on: Dict[str, List[str]] = {}
        for row in _scan(dynamodb_client, tables['databases'], 'databaseId, defaultBucketId'):
            bucket_id = _s(row, 'defaultBucketId')
            if bucket_id:
                databases_on.setdefault(bucket_id, []).append(_s(row, 'databaseId'))

        live: Dict[str, int] = {}
        archived: Dict[str, int] = {}
        asset_ids_by_bucket: Dict[str, Set[str]] = {}
        heads_left = max_heads
        truncated_heads = False
        for row in _scan(dynamodb_client, tables['assets'],
                         'databaseId, assetId, bucketId, assetLocation'):
            database_id, asset_id, bucket_id = _s(row, 'databaseId'), _s(row, 'assetId'), _s(row, 'bucketId')
            is_archived = database_id.endswith(ARCHIVED_SUFFIX)
            (archived if is_archived else live)[bucket_id] = (archived if is_archived else live).get(bucket_id, 0) + 1
            asset_ids_by_bucket.setdefault(bucket_id, set()).add(asset_id)
            if not printable(asset_id):
                report.add(KIND_NON_PRINTABLE, databaseId=database_id, assetId=ascii(asset_id), bucketId=bucket_id)
            registration = registrations.get(bucket_id)
            location = ((row.get('assetLocation') or {}).get('M') or {}).get('Key', {}).get('S', '')
            if is_archived or not registration or registration['disconnected'] or not location.endswith('/'):
                continue
            if heads_left <= 0:
                truncated_heads = True
                continue
            heads_left -= 1
            try:
                client = s3_client_for(registration['region'])
                if (_object_exists(client, registration['bucketName'], location.rstrip('/'))
                        and _marker_only(client, registration['bucketName'], location)):
                    report.add(KIND_EMPTY_ROOT_FILE, databaseId=database_id, assetId=ascii(asset_id),
                               bucketId=bucket_id, bucketName=registration['bucketName'], location=location)
            except ClientError as error:
                report.error(f"Could not check the location of asset {database_id}/{ascii(asset_id)}: "
                             f"{error.response.get('Error', {}).get('Code', 'error')}",
                             databaseId=database_id, assetId=ascii(asset_id))
        if truncated_heads:
            report.error(f"The empty root-file check stopped after {max_heads} assets; raise max_heads to check "
                         "the rest.")

        for bucket_id, registration in sorted(registrations.items()):
            if registration['disconnected']:
                report.add(KIND_DISCONNECTED, bucketId=bucket_id, bucketName=registration['bucketName'],
                           prefix=registration['prefix'], databases=sorted(databases_on.get(bucket_id, [])),
                           liveAssets=live.get(bucket_id, 0), archivedAssets=archived.get(bucket_id, 0))

        for row in _scan(dynamodb_client, tables['pipelines']):
            config = ((row.get('executionConfig') or {}).get('M') or {})
            lam = (config.get('lambda') or {}).get('M') or {}
            if (lam.get('isProvided') or {}).get('BOOL') is not False:
                continue
            function = (lam.get('resourceId') or {}).get('S', '')
            if not function:
                continue
            pipeline_id = _s(row, 'pipelineId')
            database_id = _s(row, 'databaseId')
            is_archived = database_id.endswith(ARCHIVED_SUFFIX) or _s(row, 'status') == 'archived'
            exists, tagged = False, False
            try:
                tags = lambda_client.get_function(FunctionName=function).get('Tags') or {}
                exists, tagged = True, 'VAMS:pipelineId' in tags
            except ClientError as error:
                if error.response.get('Error', {}).get('Code') != 'ResourceNotFoundException':
                    report.error(f"Could not read the function {function}: "
                                 f"{error.response.get('Error', {}).get('Code', 'error')}", function=function)
                    continue
            report.add(KIND_PIPELINE_FUNCTION, pipelineId=pipeline_id, databaseId=database_id, function=function,
                       archived=is_archived, exists=exists, tagged=tagged)

        if report_orphan_folders:
            for bucket_id, registration in sorted(registrations.items()):
                if (registration['disconnected'] or registration['runtime'] or registration['duplicate']
                        or not registration['assetFolders']):
                    continue
                _orphan_folders(report, s3_client_for(registration['region']), registration,
                                asset_ids_by_bucket, max_keys)
    finally:
        report.close()
    return {'counts': dict(report.counts), 'errors': report.errors, 'report': report.path}


def _orphan_folders(report: Report, s3_client, registration: Dict, asset_ids_by_bucket: Dict[str, Set[str]],
                    max_keys: int) -> None:
    """First-level folders under the registration's prefix that hold only a marker and that no asset names."""
    prefix = registration['prefix']
    bucket = registration['bucketName']
    named: Set[str] = set()
    for bucket_id, ids in asset_ids_by_bucket.items():
        named |= ids
    seen = 0
    folders: Dict[str, int] = {}
    token = None
    while seen < max_keys:
        kwargs = {'Bucket': bucket, 'Prefix': prefix, 'MaxKeys': min(1000, max_keys - seen)}
        if token:
            kwargs['ContinuationToken'] = token
        try:
            response = s3_client.list_objects_v2(**kwargs)
        except ClientError as error:
            report.error(f"Could not list {bucket}/{prefix}: {error.response.get('Error', {}).get('Code', 'error')}",
                         bucketId=registration['bucketId'])
            return
        for obj in response.get('Contents', []):
            seen += 1
            rest = obj['Key'][len(prefix):]
            folder = rest.split('/', 1)[0] if '/' in rest else None
            if folder:
                folders[folder] = folders.get(folder, 0) + (0 if rest == folder + '/' else 1)
        if not response.get('IsTruncated'):
            break
        token = response.get('NextContinuationToken')
    else:
        report.error(f"The listing of {bucket}/{prefix} stopped after {max_keys} keys; raise max_keys to see the "
                     "rest.", bucketId=registration['bucketId'])
    for folder, objects in sorted(folders.items()):
        if objects == 0 and folder not in named:
            report.add(KIND_ORPHAN_FOLDER, bucketId=registration['bucketId'], bucketName=bucket,
                       folder=f"{prefix}{folder}/")


def summary_lines(result: Dict) -> List[str]:
    counts = result['counts']
    lines = [f"{kind}: {counts[kind]}" for kind in KINDS]
    lines.append(f"errors: {result['errors']}")
    lines.append(f"report: {result['report']}")
    return lines


def exit_status(result: Dict) -> int:
    """0 unless a read failed; a finding is not a failure."""
    return 1 if result['errors'] else 0
