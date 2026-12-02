# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The ``bucketRegistrationLayouts`` step of the v2.6 to v2.7 migration (issue #1979).

From v2.7 each asset bucket registration (a row of the S3 asset buckets table) stores the folder layout of its
new assets, ``assetLayout``: ``{assetId}`` (an asset's folder is ``{baseAssetsPrefix}{assetId}/``, the only
layout before v2.7) or ``{databaseId}/{assetId}``. The stored layout wins: the v2.7 deployment writes the
configured layout only on a row it creates, and stamps ``{assetId}`` on a row that has none only when the row
belongs to a registration its configuration lists. A retired row and a run-time row (``source`` ``runtime``)
are not written and can stay without the attribute. Every reader treats a row without it as ``{assetId}``.

This step is the operator's check of that guarantee, not a required action. It reports every registration with
its stored layout and, in a real run, stamps ``{assetId}`` on each row that has none, with one ``UpdateItem``
conditional on the attribute still being absent, so a layout written in the meantime (by the deployment) is
never replaced. It writes nothing else, reads only the S3 asset buckets table (one paged ``Scan``) and moves no
file. A dry run and a real run report the same layouts; a second real run finds nothing to stamp.

Every row is one line of ``bucketRegistrationLayouts-<dry-run|execute>-report-<UTC time>.jsonl``. Standard
library and botocore only; it imports no backend code.
"""

import json
import os
from datetime import datetime, timezone
from typing import Callable, Dict, Iterator, List, Optional

from botocore.exceptions import ClientError

STEP = 'bucketRegistrationLayouts'
LAYOUT_FIELD = 'assetLayout'
LAYOUT_ASSET_ID = '{assetId}'
LAYOUT_DATABASE_ASSET_ID = '{databaseId}/{assetId}'
LAYOUTS = (LAYOUT_ASSET_ID, LAYOUT_DATABASE_ASSET_ID)
SORT_KEY = 'bucketName:baseAssetsPrefix'

OUTCOME_STORED = 'stored'
OUTCOME_WOULD_STAMP = 'wouldStamp'
OUTCOME_STAMPED = 'stamped'
OUTCOME_ALREADY_STAMPED = 'alreadyStamped'
OUTCOME_UNKNOWN_LAYOUT = 'unknownLayout'
OUTCOME_FAILED = 'failed'
OUTCOMES = (OUTCOME_STORED, OUTCOME_WOULD_STAMP, OUTCOME_STAMPED, OUTCOME_ALREADY_STAMPED, OUTCOME_UNKNOWN_LAYOUT,
            OUTCOME_FAILED)


def _s(item: Dict, name: str) -> str:
    value = item.get(name) or {}
    return value.get('S', '') if isinstance(value, dict) else ''


def _bool(item: Dict, name: str) -> Optional[bool]:
    value = item.get(name) or {}
    return value.get('BOOL') if isinstance(value, dict) and 'BOOL' in value else None


def list_registrations(dynamodb_client, table: str) -> Iterator[Dict]:
    """Every row of the S3 asset buckets table (one ``Scan``, paged on the presence of LastEvaluatedKey)."""
    kwargs = {'TableName': table}
    while True:
        response = dynamodb_client.scan(**kwargs)
        for item in response.get('Items', []):
            yield item
        if 'LastEvaluatedKey' not in response:
            return
        kwargs['ExclusiveStartKey'] = response['LastEvaluatedKey']


def report_path(output_dir: str, dry_run: bool, started: datetime) -> str:
    """One report per run, named by its mode and start time (UTC), so a later run keeps earlier lines."""
    mode = 'dry-run' if dry_run else 'execute'
    return os.path.join(output_dir, f"{STEP}-{mode}-report-{started.strftime('%Y%m%dT%H%M%SZ')}.jsonl")


def stamp_layout(dynamodb_client, table: str, item: Dict) -> str:
    """Write ``{assetId}`` on a row that stores no layout, only while it still stores none."""
    try:
        dynamodb_client.update_item(
            TableName=table,
            Key={'bucketId': item['bucketId'], SORT_KEY: item[SORT_KEY]},
            UpdateExpression='SET #l = :l',
            ConditionExpression='attribute_exists(bucketId) AND attribute_not_exists(#l)',
            ExpressionAttributeNames={'#l': LAYOUT_FIELD},
            ExpressionAttributeValues={':l': {'S': LAYOUT_ASSET_ID}},
        )
        return OUTCOME_STAMPED
    except ClientError as e:
        if e.response.get('Error', {}).get('Code', '') == 'ConditionalCheckFailedException':
            return OUTCOME_ALREADY_STAMPED
        raise


def run_bucket_registration_layouts(dynamodb_client, buckets_table: str, dry_run: bool, output_dir: str,
                                    log: Optional[Callable[[str], None]] = None,
                                    now: Optional[datetime] = None) -> Dict:
    """Run the step. Returns the counts and the report path; writes nothing under ``dry_run``."""
    log = log or (lambda message: None)
    started = now or datetime.now(timezone.utc)
    mode = 'dry-run' if dry_run else 'execute'
    counts = {key: 0 for key in ('registrations',) + OUTCOMES}
    layouts = {layout: 0 for layout in LAYOUTS}
    lines: List[Dict] = []

    for item in list_registrations(dynamodb_client, buckets_table):
        if not _s(item, 'bucketId'):
            continue
        counts['registrations'] += 1
        stored = _s(item, LAYOUT_FIELD)
        line = {
            'step': STEP, 'mode': mode, 'bucketId': _s(item, 'bucketId'), 'bucketName': _s(item, 'bucketName'),
            'baseAssetsPrefix': _s(item, 'baseAssetsPrefix'), 'storedLayout': stored or None,
            'source': _s(item, 'source') or 'static', 'retired': _bool(item, 'retired') is True,
        }
        if stored in LAYOUTS:
            outcome, layout = OUTCOME_STORED, stored
        elif stored:
            # Not a value this release writes: reported for the operator, read as {assetId}, never changed.
            outcome, layout = OUTCOME_UNKNOWN_LAYOUT, LAYOUT_ASSET_ID
        elif dry_run:
            outcome, layout = OUTCOME_WOULD_STAMP, LAYOUT_ASSET_ID
        else:
            layout = LAYOUT_ASSET_ID
            try:
                outcome = stamp_layout(dynamodb_client, buckets_table, item)
            except ClientError as e:
                outcome = OUTCOME_FAILED
                line['error'] = e.response.get('Error', {}).get('Code', '') or str(e)
        line['layout'] = layout
        line['outcome'] = outcome
        counts[outcome] += 1
        layouts[layout] += 1
        lines.append(line)
        log(f"  {line['bucketName']} prefix {line['baseAssetsPrefix'] or '/'} ({line['bucketId']}): {layout}, "
            f"{outcome}")

    os.makedirs(output_dir, exist_ok=True)
    path = report_path(output_dir, dry_run, started)
    # Appended, so two runs started in the same second keep each other's lines.
    with open(path, 'a', encoding='utf-8') as report:
        for line in lines:
            report.write(json.dumps(line, sort_keys=True) + '\n')
    return {'counts': counts, 'layouts': layouts, 'report': path}


def summary_lines(result: Dict, dry_run: bool) -> List[str]:
    """The step's closing summary, one count per line."""
    counts = result['counts']
    stamped = (('  would be stamped {assetId}', OUTCOME_WOULD_STAMP) if dry_run
               else ('  stamped {assetId}', OUTCOME_STAMPED))
    rows = [
        ('Registrations', counts['registrations']),
        ('  layout {assetId}', result['layouts'][LAYOUT_ASSET_ID]),
        ('  layout {databaseId}/{assetId}', result['layouts'][LAYOUT_DATABASE_ASSET_ID]),
        (f'  layout already stored ({OUTCOME_STORED})', counts[OUTCOME_STORED]),
        (f'{stamped[0]} ({stamped[1]})', counts[stamped[1]]),
        (f'  stamped by the deployment meanwhile ({OUTCOME_ALREADY_STAMPED})', counts[OUTCOME_ALREADY_STAMPED]),
        (f'  unknown stored value, read as {{assetId}} ({OUTCOME_UNKNOWN_LAYOUT})', counts[OUTCOME_UNKNOWN_LAYOUT]),
        (f'  write failed ({OUTCOME_FAILED})', counts[OUTCOME_FAILED]),
    ]
    width = max(len(label) for label, _ in rows)
    return [f"{label}:{' ' * (width - len(label))} {value}" for label, value in rows] + [
        f"Report: {result['report']}"]


def exit_status(result: Dict) -> int:
    """Non-zero only when a write failed; an unknown stored value is reported for the operator to review."""
    return 1 if result['counts'][OUTCOME_FAILED] else 0
