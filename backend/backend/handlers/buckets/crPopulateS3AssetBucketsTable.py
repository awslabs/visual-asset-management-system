# Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Deploy-time custom resource: write the asset bucket registrations of the configuration into the S3
asset buckets table (the cr.Provider onEvent handler of `populateS3AssetBucketsTable.ts`).

It runs on every deployment (a synth timestamp property) and:

- matches each configured bucket and prefix to its stored rows (bucket name and canonical prefix), so a
  registration keeps its `bucketId`; a new one gets a new id;
- adopts a registration added at run time whose location the configuration now names: the run-time rows
  of that location join the configured pair, keep their `bucketId`s and become configuration rows
  (`source` static, `adoptedAt`, a `transitions` entry, the system audit action
  `bucketAdoptedByDeployment`), so their databases and assets stay connected; a rollback of that
  deployment puts them back as they were at run time (`revert_adoptions`, `bucketAdoptionRolledBack`);
- refuses a configured prefix that overlaps a stored registration the configuration does not include, a
  new default-layout registration on a prefix that holds objects, and, with
  `app.assetBuckets.runtimeRegistration.enabled` false, a deployment while a run-time registration is
  active (none of these on a rollback or a Delete);
- merges the owned fields into each configured row (stored layout wins) and retires, never deletes, the
  rows whose registration left the configuration; the creation of a row, its removal, and the return of a
  retired row the configuration names again, are recorded in the row's `transitions` (`by` deployment).

A Delete leaves the table as it is. The run-time registrations themselves are written by
`handlers/buckets/bucketService.py`.
"""

import hashlib
import json
import os
import uuid
from datetime import datetime, timezone

import boto3
from boto3.dynamodb.conditions import Attr
from botocore.config import Config
from botocore.exceptions import ClientError

from common.bucketRegistrations import (
    MAX_TRANSITIONS,
    STATE_ACTIVE,
    STATE_DISCONNECTED,
    TRANSITION_BY_DEPLOYMENT,
    TRANSITION_FROM_NONE,
    canonical_prefix,
    is_retired,
    location_prefix,
    prefixes_overlap,
    registration_source,
    registration_state,
    runtime_registration_pair,
    with_recorded_removal,
)
from common.runtimeBucketEvents import ENV_RULES_FUNCTION_NAME, request_rules_reconcile
from customLogging.auditLogging import audited_handler, log_action
from customLogging.logger import safeLogger

logger = safeLogger(service_name="PopulateS3AssetBucketsTable")

# Initialize clients (Rule 6 retries; the CloudFormation status read below departs deliberately)
retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})
dynamodb = boto3.resource('dynamodb', config=retry_config)
s3_clients_by_region = {}

SORT_KEY = 'bucketName:baseAssetsPrefix'
# A registration that left the configuration. Its row is kept, never deleted, so the assets and
# databases that name its bucketId still resolve; lookups by bucket name and prefix and the default
# bucket choice leave it out (backend common/bucketRegistrations.py).
RETIRED_FIELD = 'retired'
RETIRED_AT_FIELD = 'retiredAt'
# A second row for one bucket name and prefix, written by an earlier release when only the prefix's
# spelling changed. It names the row that answers lookups by name and prefix (the primary).
DUPLICATE_OF_FIELD = 'duplicateOfBucketId'
# CloudFormation limits a custom resource response to 4,096 bytes for the whole body: Status, Reason,
# the stack, request, physical and logical resource ids, and Data. The report fields of Data share one
# budget, in the order the response lists them, so the body stays under the limit with every field full
# and the longest stack and resource ids; the rest of the body takes well under 1,096 bytes.
REPORT_DATA_MAX_BYTES = 3000
# The CloudFormation failure reason is the exception text, so a refusal that names many registrations
# is capped; the log names every one.
REFUSAL_MAX_CHARS = 3000
# Where a row came from: 'static' for a row this function writes from the configuration, 'runtime'
# for a registration added at run time. A runtime row is never matched, rewritten or retired here.
SOURCE_FIELD = 'source'
SOURCE_STATIC = 'static'
SOURCE_RUNTIME = 'runtime'
# The attributes a deployment owns on a row it writes from the configuration. Each is set from the
# configuration, or removed when the configuration does not give it; any other attribute of the row
# is left as it is.
OWNED_FIELDS = (
    'bucketName', 'baseAssetsPrefix', 'isVersioningEnabled', 'isDefault', 'bucketRegion',
    'bucketAccountId', 'isAccelerated', 'tagSyncedObjects', 'syncCreatedQueueUrl', DUPLICATE_OF_FIELD,
    SOURCE_FIELD, 'defaultSyncDatabaseId', 'bucketKmsKeyArn', RETIRED_FIELD, RETIRED_AT_FIELD,
    'autoCreateAssets', 'autoCreateDatabases',
)
# The folder layout of a registration's new assets. Written only when absent (stored wins): a row this
# function creates gets the configured layout (or the default), and a row that exists keeps its own; a
# row without one is from an earlier version, whose layout is the asset id alone, and is stamped with
# it. Only the operator tool for changing a layout rewrites it. LAYOUT_EXPLICIT_FIELD records, on a row
# created here, whether the layout came from the configuration rather than the default.
LAYOUT_FIELD = 'assetLayout'
LAYOUT_EXPLICIT_FIELD = 'layoutExplicit'
LAYOUT_ASSET_ID = '{assetId}'
LAYOUT_DATABASE_ASSET_ID = '{databaseId}/{assetId}'
# A run-time registration's own attributes that an adoption removes (it is a configuration row then) and
# the ones it sets. `transitions` keeps the newest first, at most MAX_TRANSITIONS.
STATUS_FIELD = 'status'
VALIDATION_FIELD = 'validation'
RETIRED_BY_FIELD = 'retiredBy'
ADOPTED_AT_FIELD = 'adoptedAt'
TRANSITIONS_FIELD = 'transitions'
ADOPTED_BY = TRANSITION_BY_DEPLOYMENT
ADOPTED_TO = SOURCE_STATIC + ':' + STATE_ACTIVE
# The `transitions` entries of a configuration row that leaves the configuration (`retire_row`) and of a
# disconnected one the configuration names again, so the history the API answers keeps both through a
# later revive at run time, which removes `retiredAt`.
RETIRED_TO = SOURCE_STATIC + ':' + STATE_DISCONNECTED
CONFIGURED_AGAIN_TO = SOURCE_STATIC + ':' + STATE_ACTIVE
# The entry of a configuration row this deployment creates (`creation_transitions`), so its history starts
# with the deployment that added it. A row an earlier version created has none and is not given one.
CREATED_TO = SOURCE_STATIC + ':' + STATE_ACTIVE
# What an adoption records so that a rollback of the deployment that made it can put the registration back
# as it was at run time: the identity of that deployment (`deployment_identity`) and, for every attribute
# the adoption writes or removes, the value the run-time row had (`values`) or that it had none (`absent`).
ADOPTED_BY_DEPLOYMENT_FIELD = 'adoptedByDeployment'
ADOPTION_UNDO_FIELD = 'adoptionUndo'
ADOPTION_UNDO_FIELDS = OWNED_FIELDS + (STATUS_FIELD, VALIDATION_FIELD, RETIRED_BY_FIELD, ADOPTED_AT_FIELD)
# app.assetBuckets.runtimeRegistration.enabled, set on this function by the construct.
RUNTIME_REGISTRATION_ENV = 'RUNTIME_BUCKET_REGISTRATION_ENABLED'

def s3_client_for_region(region):
    """An S3 client for the bucket's Region. A bucket in another Region answers GetBucketVersioning
    only on that Region's endpoint, so the client is built per Region and cached."""
    client = s3_clients_by_region.get(region)
    if client is None:
        client = boto3.client('s3', region_name=region, config=retry_config)
        s3_clients_by_region[region] = client
    return client

def generate_guid():
    """Generate a UUID (GUID)"""
    return str(uuid.uuid4())

# canonical_prefix (common.bucketRegistrations): a registration prefix with exactly one trailing '/', and
# '/' for the bucket root. 'assets', 'assets/' and 'assets//' are one registration; a leading '/' is kept
# as written, so the configuration's rows are matched as they always were. A run-time row stores its
# prefix as location_prefix spells it (no leading '/'), and adoption compares that form.

def registration_pair(item):
    """(bucket name, canonical prefix) of a stored row, read from its attributes, or from its sort key
    for a row that lacks them. A bucket name has no ':', so the sort key splits at the first one."""
    bucket_name = item.get('bucketName')
    prefix = item.get('baseAssetsPrefix')
    if bucket_name is None or prefix is None:
        stored_name, _, stored_prefix = str(item.get(SORT_KEY) or '').partition(':')
        bucket_name = bucket_name if bucket_name is not None else stored_name
        prefix = prefix if prefix is not None else stored_prefix
    return bucket_name, canonical_prefix(prefix)

def is_runtime(item):
    """Whether a row is a registration added at run time rather than from the configuration."""
    return item.get(SOURCE_FIELD) == SOURCE_RUNTIME

def get_existing_entries(table_name):
    """The stored rows: the configuration's rows grouped by registration pair (bucket name, canonical
    prefix), and the runtime rows, which are kept apart so they are never matched or retired. The
    scan is paged to the end, so a table larger than one page does not re-mint the ids of later rows."""
    table = dynamodb.Table(table_name)
    groups = {}
    runtime_rows = []
    scan_kwargs = {}
    while True:
        response = table.scan(**scan_kwargs)
        for item in response.get('Items') or []:
            if not item.get('bucketId'):
                continue
            if is_runtime(item):
                runtime_rows.append(item)
                continue
            groups.setdefault(registration_pair(item), []).append(item)
        if 'LastEvaluatedKey' not in response:
            break
        scan_kwargs['ExclusiveStartKey'] = response['LastEvaluatedKey']
    return groups, runtime_rows

# prefixes_overlap (common.bucketRegistrations): whether two canonical prefixes of one bucket can hold the
# same object: equal, one inside the other, or either is the bucket root.

def activated_pairs(configured_pairs, existing_groups):
    """The configured pairs this deployment makes active: a pair with no stored row, or one whose
    stored rows are all retired (a registration configured again)."""
    return [pair for pair in configured_pairs
            if pair not in existing_groups or all(row.get(RETIRED_FIELD) is True for row in existing_groups[pair])]

# The stack statuses in which an Update of this resource is CloudFormation rolling a failed update
# back: it then sends the previous properties to this function.
ROLLBACK_IN_PROGRESS_STATUSES = ('UPDATE_ROLLBACK_IN_PROGRESS', 'ROLLBACK_IN_PROGRESS', 'IMPORT_ROLLBACK_IN_PROGRESS')
# A status read that fails runs the forward overlap check, so it is retried more than the default: a
# throttled DescribeStacks during a rollback would otherwise refuse a re-activation the rollback needs.
CLOUDFORMATION_CLIENT_CONFIG = Config(retries={'mode': 'standard', 'max_attempts': 10})

def described_stack(cloudformation, stack_id):
    """The DescribeStacks entry of one stack, by its id."""
    stacks = cloudformation.describe_stacks(StackName=stack_id).get('Stacks') or []
    if not stacks:
        raise Exception('DescribeStacks returned no stack for ' + str(stack_id))
    return stacks[0]

def is_rollback(event):
    """Whether an Update is CloudFormation rolling a failed update back, read from the status of the
    stack that holds this resource (the event's StackId) and, when that stack is nested, of its parent:
    a nested stack is rolled back as part of its parent's rollback. When a status cannot be read the
    answer is False, so the overlap check runs as on a forward deployment."""
    if event.get('RequestType') != 'Update':
        return False
    stack_id = event.get('StackId')
    if not stack_id:
        logger.warning("The event names no stack, so a rollback cannot be recognised; the overlap check runs")
        return False
    try:
        cloudformation = boto3.client('cloudformation', config=CLOUDFORMATION_CLIENT_CONFIG)
        stack = described_stack(cloudformation, stack_id)
        statuses = [(stack_id, stack.get('StackStatus'))]
        parent_id = stack.get('ParentId')
        if stack.get('StackStatus') not in ROLLBACK_IN_PROGRESS_STATUSES and parent_id:
            statuses.append((parent_id, described_stack(cloudformation, parent_id).get('StackStatus')))
    except Exception as e:
        logger.warning("Could not read the stack status (" + str(e) + "); the overlap check runs as on a "
                       "forward deployment")
        return False
    for checked_id, status in statuses:
        logger.info("Stack " + str(checked_id) + " status: " + str(status))
        if status in ROLLBACK_IN_PROGRESS_STATUSES:
            return True
    return False

def stored_overlap_error(configured_pairs, existing_groups, runtime_rows):
    """The failure message for the first registration this deployment makes active (activated_pairs: a
    configured pair with no stored row, or with only retired rows) whose prefix equals or nests with the
    prefix of a stored row of the same bucket that the configuration does not include (a retired row, a
    row this deployment retires, or a runtime row), or None. Assets of that row keep its bucketId and
    their locations under its prefix, so a second registration over the same objects would leave a file
    with two owners.

    A configured pair that already has an active row is not refused (stored_overlap_warnings reports it):
    its overlap is already stored, for example by a release that kept a removed registration active, and
    refusing it would fail that deployment's upgrade and every later deployment. It would also fail the
    rollback: CloudFormation rolls a failed update back by sending the previous properties to this
    (already updated) function, and those name the same stored pairs. A pair with only retired rows is
    not exempt, because re-activating it creates the overlap now. The caller skips this check on a
    rollback (is_rollback): a rollback can re-activate a pair the failed update retired, and refusing it
    would leave the stack unable to roll back."""
    unmatched = unconfigured_rows(configured_pairs, existing_groups, runtime_rows)
    for bucket_name, prefix in sorted(activated_pairs(configured_pairs, existing_groups)):
        for row in overlapping_rows(bucket_name, prefix, unmatched):
            other_prefix = registration_pair(row)[1]
            if is_runtime(row):
                state, way_out = 'added at run time', ''
            elif row.get(RETIRED_FIELD) is True:
                state, way_out = 'retired', ', or configure ' + other_prefix + ' again in place of this entry'
            else:
                state, way_out = 'no longer configured', ', or keep ' + other_prefix + ' in the configuration in place of this entry'
            return (
                "Configuration Error: bucket " + str(bucket_name) + " cannot be registered under the prefix " +
                prefix + ": it overlaps the prefix " + other_prefix + " of the stored registration " +
                str(row.get('bucketId')) + " (" + state + "), and two registrations of one bucket cannot hold "
                "the same objects. Choose a prefix that does not overlap " + other_prefix + way_out +
                ". See 'Overlapping bucket registrations' in the external bucket setup guide."
            )
    return None

def unconfigured_rows(configured_pairs, existing_groups, runtime_rows):
    """The stored rows the configuration does not include: rows of pairs it does not name (retired, or
    retired by this deployment) and every runtime row."""
    unmatched = [row for pair, rows in existing_groups.items() if pair not in configured_pairs
                 for row in rows]
    return unmatched + list(runtime_rows)

def overlapping_rows(bucket_name, prefix, rows):
    """The rows of bucket_name whose canonical prefix equals or nests with prefix, by bucketId. A run-time
    row is compared by location (`location_prefix` of both), because it stores its prefix without the
    leading '/' a configured prefix may carry: a configured '/assets/team1/' overlaps a run-time
    'assets/'."""
    found = []
    for row in sorted(rows, key=lambda r: str(r.get('bucketId'))):
        if registration_pair(row)[0] != bucket_name:
            continue
        if is_runtime(row):
            overlaps = prefixes_overlap(location_prefix(prefix), runtime_registration_pair(row)[1])
        else:
            overlaps = prefixes_overlap(prefix, registration_pair(row)[1])
        if overlaps:
            found.append(row)
    return found

def adopt_runtime_rows(configured_pairs, existing_groups, runtime_rows):
    """Move the run-time rows of each configured location into that pair's group (addendum case 1, T11).

    A run-time row is compared by location (`location_prefix`: '/assets/', 'assets' and 'assets/' are one
    location). Every run-time row of the location moves, in any state (pending, active, disabled or
    deleted), duplicates included, so the overlap check, the non-empty check and the writes treat it as a
    stored row of the pair. Returns (groups, the run-time rows that stay run-time, {bucketId: the row as
    read} of the moved rows). When two configured pairs spell one location, the first in sorted order
    takes the rows."""
    by_location = {}
    for bucket_name, prefix in sorted(configured_pairs, key=lambda pair: (str(pair[0]), pair[1])):
        by_location.setdefault((str(bucket_name or ''), location_prefix(prefix)), (bucket_name, prefix))
    groups = {pair: list(rows) for pair, rows in existing_groups.items()}
    kept, moved = [], {}
    for item in runtime_rows:
        pair = by_location.get(runtime_registration_pair(item))
        if pair is None:
            kept.append(item)
            continue
        groups.setdefault(pair, []).append(item)
        moved[item['bucketId']] = item
    return groups, kept, moved

def runtime_registration_enabled():
    """Whether app.assetBuckets.runtimeRegistration.enabled is true in this deployment."""
    return os.environ.get(RUNTIME_REGISTRATION_ENV, '').strip().lower() == 'true'

def request_rules_reconcile_after_deploy(adopted):
    """With run-time registration on, ask the rules reconcile function once, at the end of every Create and
    Update, to rebuild the run-time ingest's event patterns. Two reasons: an adopted registration leaves the
    patterns in the same deploy (spec 3.5 item 6), and a deploy that changes a rule's definition makes
    CloudFormation write the rule with its template pattern (the sentinel), which drops the bucket names the
    reconcile wrote; the request puts them back. The custom resource depends on the deployment Region's
    rules, so it runs after CloudFormation wrote them. The function name comes from this function's
    environment (the reconcile function is in the same stack, and the resource-name parameters are
    published after it). Not fatal: the hourly run of the reconcile catches up."""
    if not runtime_registration_enabled():
        return False
    try:
        client = boto3.client('lambda', config=retry_config)
    except Exception as e:
        logger.warning("The rules reconcile could not be requested (" + type(e).__name__ + "); the hourly run "
                       "updates the event patterns")
        return False
    return request_rules_reconcile(client, os.environ.get(ENV_RULES_FUNCTION_NAME, ''),
                                   'adoption' if adopted else 'deploy', logger)

def switch_off_refusal(runtime_rows):
    """The failure message for a deployment that turns run-time registration off while run-time
    registrations are active, or None. Adopted rows were moved out of runtime_rows, so a registration
    the configuration now names does not count. Read only: nothing is written before it."""
    active = sorted(str(row.get('bucketId')) for row in runtime_rows if registration_state(row) == STATE_ACTIVE)
    if not active:
        return None
    logger.error("Active run-time bucket registrations: " + ", ".join(active))
    return (
        "Configuration Error: " + str(len(active)) + " run-time bucket registration" +
        (" is" if len(active) == 1 else "s are") + " active and app.assetBuckets.runtimeRegistration.enabled "
        "is false. Disable or delete the run-time registrations first (with the setting still true), or keep "
        "app.assetBuckets.runtimeRegistration.enabled true, and deploy again. To keep a bucket and prefix, add "
        "it to the configuration instead; the deployment then adopts its registration."
    )

def state_label(row):
    """`<source>:<state>` of a row, as the registration routes record it in `transitions`."""
    return registration_source(row) + ':' + registration_state(row)

def deployment_transitions(row, at, to_label):
    """The read row's history with a change this deployment makes added in front (`by` deployment), at most
    MAX_TRANSITIONS entries."""
    previous = row.get(TRANSITIONS_FIELD) if isinstance(row.get(TRANSITIONS_FIELD), list) else []
    entry = {'at': at, 'from': state_label(row), 'to': to_label, 'by': TRANSITION_BY_DEPLOYMENT}
    return [entry] + list(previous)[:MAX_TRANSITIONS - 1]

def creation_transitions(created_at):
    """The history of a configuration row this deployment creates: one entry, from no row to an active
    configuration row, by the deployment. Written with `if_not_exists`, so it never replaces a history."""
    return [{'at': created_at, 'from': TRANSITION_FROM_NONE, 'to': CREATED_TO, 'by': TRANSITION_BY_DEPLOYMENT}]

def adoption_transitions(row, adopted_at):
    """The read row's history with the adoption added in front, at most MAX_TRANSITIONS entries."""
    return deployment_transitions(row, adopted_at, ADOPTED_TO)

def deployment_identity(properties):
    """The identity of one deployment of this custom resource: a hash of its resource properties. They
    carry a timestamp written at every synth, so each deployment has its own. A rollback Update carries
    the failed deployment's properties as OldResourceProperties, so it computes the same identity."""
    return hashlib.sha256(json.dumps(properties or {}, sort_keys=True, default=str).encode('utf-8')).hexdigest()

def adoption_undo(read_row):
    """What an adoption replaces on the run-time row it adopts, from the row as read."""
    return {'values': {field: read_row[field] for field in ADOPTION_UNDO_FIELDS if field in read_row},
            'absent': [field for field in ADOPTION_UNDO_FIELDS if field not in read_row]}

def revert_adoptions(table_name, failed_identity, configured_pairs, reverted_at):
    """On a rollback: put back as it was at run time every row the failed deployment adopted, with its
    bucketId, so a deployment that failed on an unrelated resource does not disconnect it. Each write is
    conditional on the row still being as the adoption wrote it (still a configuration row of that
    deployment, not retired, the same adoptedAt). A row whose location the configuration being restored
    names is left alone (that configuration owns it). Returns the reverted rows as read."""
    table = dynamodb.Table(table_name)
    configured_locations = {(str(bucket_name or ''), location_prefix(prefix)) for bucket_name, prefix in configured_pairs}
    rows, scan_kwargs = [], {'FilterExpression': Attr(ADOPTED_BY_DEPLOYMENT_FIELD).eq(failed_identity)}
    while True:
        response = table.scan(**scan_kwargs)
        rows.extend(response.get('Items') or [])
        if 'LastEvaluatedKey' not in response:
            break
        scan_kwargs['ExclusiveStartKey'] = response['LastEvaluatedKey']
    reverted = []
    for row in rows:
        undo = row.get(ADOPTION_UNDO_FIELD)
        if not isinstance(undo, dict) or runtime_registration_pair(row) in configured_locations:
            continue
        values = dict(undo.get('values') or {})
        absent = [field for field in undo.get('absent') or [] if field not in values]
        restored = {**row, **values}
        for field in absent:
            restored.pop(field, None)
        history = row.get(TRANSITIONS_FIELD) if isinstance(row.get(TRANSITIONS_FIELD), list) else []
        values[TRANSITIONS_FIELD] = [{'at': reverted_at, 'from': ADOPTED_TO, 'to': state_label(restored),
                                      'by': ADOPTED_BY}] + list(history)[:MAX_TRANSITIONS - 1]
        names = {'#c0': ADOPTED_BY_DEPLOYMENT_FIELD, '#c1': ADOPTED_AT_FIELD, '#c2': SOURCE_FIELD,
                 '#c3': RETIRED_FIELD}
        placeholders = {':c0': failed_identity, ':c1': row.get(ADOPTED_AT_FIELD), ':c2': SOURCE_STATIC}
        sets, removes = [], []
        for index, (field, value) in enumerate(sorted(values.items())):
            names['#s' + str(index)] = field
            placeholders[':s' + str(index)] = value
            sets.append('#s' + str(index) + ' = :s' + str(index))
        for index, field in enumerate(absent + [ADOPTED_BY_DEPLOYMENT_FIELD, ADOPTION_UNDO_FIELD]):
            names['#r' + str(index)] = field
            removes.append('#r' + str(index))
        try:
            table.update_item(
                Key={'bucketId': row['bucketId'], SORT_KEY: row[SORT_KEY]},
                UpdateExpression='SET ' + ', '.join(sets) + ' REMOVE ' + ', '.join(removes),
                ConditionExpression='#c0 = :c0 AND #c1 = :c1 AND #c2 = :c2 AND attribute_not_exists(#c3)',
                ExpressionAttributeNames=names, ExpressionAttributeValues=placeholders)
        except ClientError as e:
            if e.response.get('Error', {}).get('Code') != 'ConditionalCheckFailedException':
                raise
            logger.warning("Adopted registration " + str(row['bucketId']) + " changed after its adoption; "
                           "the rollback leaves it as it is")
            continue
        reverted.append(row)
        logger.info("Rolled back the adoption of registration " + str(row['bucketId']) + " (" +
                    str(row.get('bucketName')) + " prefix " + runtime_registration_pair(row)[1] + "): it is " +
                    state_label(restored) + " again")
    return reverted

def adoption_differences(read_row, fields):
    """The settings the configuration replaces on an adopted row that the operator should notice."""
    notes = []
    if read_row.get('defaultSyncDatabaseId') != fields.get('defaultSyncDatabaseId'):
        notes.append("fallback database " + str(read_row.get('defaultSyncDatabaseId') or 'none') +
                     " replaced by " + str(fields.get('defaultSyncDatabaseId') or 'none'))
    if read_row.get('bucketKmsKeyArn') != fields.get('bucketKmsKeyArn'):
        notes.append("bucket KMS key replaced by the configured one" if fields.get('bucketKmsKeyArn')
                     else "bucket KMS key removed (the configuration names none)")
    return notes

def stored_overlap_warnings(configured_pairs, existing_groups, runtime_rows, rollback=False):
    """One line per configured pair that is not refused for an overlap (one with an active stored row,
    or every pair on a rollback) and overlaps a stored row of the same bucket that the configuration
    does not include. Such an overlap is reported, not refused (stored_overlap_error)."""
    unmatched = unconfigured_rows(configured_pairs, existing_groups, runtime_rows)
    checked = set() if rollback else set(activated_pairs(configured_pairs, existing_groups))
    lines = []
    for bucket_name, prefix in sorted(pair for pair in configured_pairs if pair not in checked):
        for row in overlapping_rows(bucket_name, prefix, unmatched):
            lines.append(str(bucket_name) + " prefix " + prefix + " overlaps stored registration " +
                         str(row.get('bucketId')) + " (prefix " + registration_pair(row)[1] + ")")
    return lines

def write_owned_fields(table, key, item, write_if_absent=None, extra_sets=None, extra_removes=(),
                       condition=None):
    """Write a configured row: SET every owned field the item carries and REMOVE every owned field it
    does not, leaving any other attribute of a stored row in place (merge, not replace). Creates the
    row when it does not exist. write_if_absent ({field: value}) SETs each field only where the row has
    none (if_not_exists), so a stored value wins. extra_sets ({field: value}) and extra_removes (fields)
    are further attributes the write sets and removes, and condition a ConditionExpression on the row
    (the adoption of a run-time row writes only while the row exists)."""
    names, values, sets, removes = {}, {}, [], []
    for index, field in enumerate(OWNED_FIELDS):
        name = '#f' + str(index)
        names[name] = field
        if field in item:
            values[':v' + str(index)] = item[field]
            sets.append(name + ' = :v' + str(index))
        else:
            removes.append(name)
    for index, (field, value) in enumerate(sorted((write_if_absent or {}).items())):
        name, placeholder = '#a' + str(index), ':a' + str(index)
        names[name] = field
        values[placeholder] = value
        sets.append(name + ' = if_not_exists(' + name + ', ' + placeholder + ')')
    for index, (field, value) in enumerate(sorted((extra_sets or {}).items())):
        name, placeholder = '#s' + str(index), ':s' + str(index)
        names[name] = field
        values[placeholder] = value
        sets.append(name + ' = ' + placeholder)
    for index, field in enumerate(extra_removes):
        name = '#r' + str(index)
        names[name] = field
        removes.append(name)
    expression = 'SET ' + ', '.join(sets)
    if removes:
        expression += ' REMOVE ' + ', '.join(removes)
    kwargs = {}
    if condition:
        kwargs['ConditionExpression'] = condition
    table.update_item(Key=key, UpdateExpression=expression, ExpressionAttributeNames=names,
                      ExpressionAttributeValues=values, **kwargs)

def adopt_row(table, key, fields, write_if_absent, read_row, adopted_at, identity):
    """Write a configured row over the run-time row it adopts: the owned fields as for any stored row,
    `status`, `validation` and `retiredBy` removed (`retired` and `retiredAt` are owned, so removed too),
    `adoptedAt` and the `transitions` entry set, and what a rollback of this deployment (`identity`) needs
    to put the run-time row back (`revert_adoptions`). Conditional on the row still existing; False when a
    route removed it while the deployment ran."""
    try:
        write_owned_fields(
            table, key, fields, write_if_absent,
            extra_sets={ADOPTED_AT_FIELD: adopted_at,
                        TRANSITIONS_FIELD: adoption_transitions(read_row, adopted_at),
                        ADOPTED_BY_DEPLOYMENT_FIELD: identity,
                        ADOPTION_UNDO_FIELD: adoption_undo(read_row)},
            extra_removes=(STATUS_FIELD, VALIDATION_FIELD, RETIRED_BY_FIELD),
            condition='attribute_exists(bucketId)')
    except ClientError as e:
        if e.response.get('Error', {}).get('Code') == 'ConditionalCheckFailedException':
            return False
        raise
    return True

def referenced_bucket_ids(bucket_ids, asset_table_name, asset_bucket_index):
    """The ids among bucket_ids that at least one asset row names: one Query of one item per id on
    the asset table's bucketId index, never a scan. None when the answer cannot be read."""
    if not asset_table_name or not asset_bucket_index:
        return None
    from boto3.dynamodb.conditions import Key
    asset_table = dynamodb.Table(asset_table_name)
    referenced = set()
    try:
        for bucket_id in bucket_ids:
            response = asset_table.query(
                IndexName=asset_bucket_index,
                KeyConditionExpression=Key('bucketId').eq(bucket_id),
                Limit=1,
            )
            if response.get('Items'):
                referenced.add(bucket_id)
    except ClientError as e:
        logger.warning("Could not read which duplicate registrations assets reference: " + str(e))
        return None
    return referenced

def choose_primary(rows, sort_key, asset_table_name, asset_bucket_index):
    """The row of a duplicate group that answers lookups by bucket name and prefix, and whether the
    choice is unresolved (several rows are referenced by assets and none was chosen before).

    1. A row already chosen by an earlier deployment: the one row the others name in
       duplicateOfBucketId, when it is in the group.
    2. The one row assets reference (one Query per row on the asset table's bucketId index).
    3. Otherwise the row whose sort key the current configuration spells, then the lowest bucketId.
    """
    ids = {row['bucketId'] for row in rows}
    named = {row.get(DUPLICATE_OF_FIELD) for row in rows if row.get(DUPLICATE_OF_FIELD)}
    previous = [row for row in rows if row['bucketId'] in named and not row.get(DUPLICATE_OF_FIELD)]
    if len(previous) == 1 and named <= ids:
        return previous[0], False
    ordered = sorted(rows, key=lambda row: (0 if row.get(SORT_KEY) == sort_key else 1, row['bucketId']))
    referenced = referenced_bucket_ids([row['bucketId'] for row in ordered], asset_table_name,
                                       asset_bucket_index)
    if referenced is not None:
        candidates = [row for row in ordered if row['bucketId'] in referenced]
        if len(candidates) == 1:
            return candidates[0], False
        if len(candidates) > 1:
            return candidates[0], True
        return ordered[0], False
    return ordered[0], True

def retire_row(table, row, retired_at):
    """Mark a row whose registration left the configuration. The row is kept: an asset or a database
    that names its bucketId still resolves. The update is conditional on the row still existing, so a
    row removed by hand is not written back. The removal is recorded in `transitions` (`static:active` to
    `static:disconnected`, by the deployment, at `retiredAt`), as the routes and the adoption record theirs,
    so the history keeps it when the row is brought back at run time (the revive removes `retiredAt`). An
    adopted row also loses what a rollback of the deployment that adopted it would need
    (`adoptedByDeployment`, `adoptionUndo`): that deployment finished, and the snapshot describes a run-time
    row the configuration has since dropped. `adoptedAt` stays, as the history of the configuration row."""
    try:
        table.update_item(
            Key={'bucketId': row['bucketId'], SORT_KEY: row[SORT_KEY]},
            UpdateExpression='SET #retired = :true, #isDefault = :false, #retiredAt = :at, '
                             '#transitions = :transitions REMOVE #adoptedBy, #adoptionUndo',
            ConditionExpression='attribute_exists(bucketId)',
            ExpressionAttributeNames={'#retired': RETIRED_FIELD, '#isDefault': 'isDefault',
                                      '#retiredAt': RETIRED_AT_FIELD,
                                      '#transitions': TRANSITIONS_FIELD,
                                      '#adoptedBy': ADOPTED_BY_DEPLOYMENT_FIELD,
                                      '#adoptionUndo': ADOPTION_UNDO_FIELD},
            ExpressionAttributeValues={':true': True, ':false': False, ':at': retired_at,
                                       ':transitions': deployment_transitions(row, retired_at, RETIRED_TO)},
        )
    except ClientError as e:
        if e.response.get('Error', {}).get('Code') != 'ConditionalCheckFailedException':
            raise

def check_bucket_versioning(bucket_name, bucket_region):
    """Check whether a bucket has versioning enabled.

    A failure to READ the setting is raised rather than recorded as "not enabled". The two answers are
    not interchangeable: VAMS stores this flag and uses it to decide whether an asset's file version
    history can be kept, so a bucket that IS versioned but whose status could not be read is registered
    as unversioned and stays that way - every later deployment re-reads it and gets the same wrong
    answer for as long as the grant is missing. The external-bucket documentation also states that a
    bucket VAMS cannot inspect fails the deployment, so raising is the behaviour the operator was told
    to expect.

    A genuinely unversioned bucket answers with no Status field and is still reported as False.
    """
    try:
        response = s3_client_for_region(bucket_region).get_bucket_versioning(Bucket=bucket_name)
        # Status is 'Enabled' when versioning is on, 'Suspended' when it was turned off, and absent
        # when it was never enabled.
        is_versioning_enabled = response.get('Status') == 'Enabled'
        logger.info(f"Bucket {bucket_name} versioning status: {is_versioning_enabled}")
        return is_versioning_enabled
    except ClientError as e:
        code = e.response.get('Error', {}).get('Code', '')
        http_status = e.response.get('ResponseMetadata', {}).get('HTTPStatusCode')
        if code in ('AccessDenied', 'AccessDeniedException', 'AllAccessDisabled') or http_status == 403:
            logger.error(
                "Access denied reading the versioning configuration of bucket " + str(bucket_name) +
                ". VAMS cannot determine whether this bucket is versioned, and registering it as "
                "unversioned would silently disable file version history for its assets. Grant "
                "s3:GetBucketVersioning on the bucket to this deployment, or remove the bucket from "
                "app.assetBuckets.externalAssetBuckets."
            )
            raise
        # Anything else - a missing bucket, a region redirect, a throttle - is also a fault the
        # operator needs to see rather than a versioning answer.
        logger.error("Error checking versioning for bucket " + str(bucket_name) + ": " + str(e))
        raise

def verify_transfer_acceleration(bucket_name, bucket_region):
    """Fail the deployment when a bucket flagged for S3 Transfer Acceleration does not have it
    enabled. VAMS never enables acceleration on a bucket it does not own, and presigned URLs for the
    accelerate host fail against a bucket without it, so the mismatch is raised here, naming the
    bucket, its Region and the fix, rather than surfacing later as failed uploads and downloads.
    Every failure is raised as an Exception carrying that text, because the CloudFormation failure
    reason is the exception message and the operator reads it there, not in the log."""
    try:
        response = s3_client_for_region(bucket_region).get_bucket_accelerate_configuration(Bucket=bucket_name)
    except ClientError as e:
        code = e.response.get('Error', {}).get('Code', 'ClientError')
        if code == 'NoSuchBucket':
            fix = (
                "The bucket does not exist in that Region. Create it (with Transfer Acceleration enabled), "
                "correct the bucket ARN or bucketRegion of the entry, or set useS3TransferAcceleration to "
                "false for it."
            )
        elif code in ('AccessDenied', 'AccessDeniedException', 'AllAccessDisabled'):
            fix = (
                "Allow s3:GetAccelerateConfiguration on the bucket in its bucket policy for this deployment's "
                "account (the s3:* grant of the external bucket setup includes it), or set "
                "useS3TransferAcceleration to false for the entry."
            )
        else:
            fix = (
                "Check that the bucket is reachable from this deployment in its Region, or set "
                "useS3TransferAcceleration to false for the entry."
            )
        message = (
            "Could not read the S3 Transfer Acceleration configuration of bucket " + str(bucket_name) +
            " in Region " + str(bucket_region) + " (" + str(code) + "). " + fix
        )
        logger.error(message + " Original error: " + str(e))
        raise Exception(message) from e
    status = response.get('Status')
    if status != 'Enabled':
        message = (
            "S3 Transfer Acceleration is requested for bucket " + str(bucket_name) + " (Region " +
            str(bucket_region) + ") but its status is " + str(status or 'not configured') +
            ". Enable Transfer Acceleration on the bucket (S3 console > Properties > Transfer acceleration) "
            "and deploy again, or set useS3TransferAcceleration to false for it. VAMS does not change the "
            "configuration of a bucket it does not own."
        )
        logger.error(message)
        raise Exception(message)
    logger.info(f"Bucket {bucket_name} Transfer Acceleration status: Enabled")

def object_key_prefix(prefix):
    """A registration prefix as object keys spell it: no leading '/', one trailing '/', and '' for the
    bucket root."""
    trimmed = (prefix or '').strip('/')
    return trimmed + '/' if trimmed else ''

def stored_layout(rows):
    """The layout stored on a registration's rows (the row that answers lookups first), or the asset id
    alone for rows from an earlier version, which carry none."""
    for row in rows:
        if row.get(LAYOUT_FIELD):
            return row[LAYOUT_FIELD]
    return LAYOUT_ASSET_ID

def prefix_holds_objects(bucket_name, key_prefix, bucket_region, expected_owner):
    """Whether any object version or delete marker is stored under key_prefix: one ListObjectVersions
    call with MaxKeys 1 and ExpectedBucketOwner. A noncurrent version or a delete marker counts, so a
    prefix that holds only archived files is not empty. A root registration lists without a Prefix."""
    kwargs = {'Bucket': bucket_name, 'MaxKeys': 1}
    if key_prefix:
        kwargs['Prefix'] = key_prefix
    if expected_owner:
        kwargs['ExpectedBucketOwner'] = expected_owner
    response = s3_client_for_region(bucket_region).list_object_versions(**kwargs)
    return bool(response.get('Versions') or response.get('DeleteMarkers'))

def non_empty_prefix_refusal(new_registrations, deployment_account_id):
    """The failure message for the new registrations (no stored row for their bucket name and prefix)
    that take the default layout although their prefix already holds objects, or that cannot be listed,
    or None. Every one is checked before anything is written, so one message names them all and no row
    is written in that run. A prefix that cannot be listed fails too: that it holds nothing cannot be
    shown."""
    refused, unreadable, seen = [], [], set()
    for bucket in new_registrations:
        bucket_name = bucket.get('bucketName')
        prefix = canonical_prefix(bucket.get('prefix'))
        if (bucket_name, prefix) in seen:
            continue
        seen.add((bucket_name, prefix))
        created = bucket.get('createdBucket') is True
        try:
            if prefix_holds_objects(bucket_name, object_key_prefix(prefix), bucket.get('bucketRegion'),
                                    bucket.get('bucketAccountId') or deployment_account_id):
                refused.append((bucket_name, prefix, created))
            else:
                logger.info("Bucket " + str(bucket_name) + " prefix " + prefix + " holds no objects; the new "
                            "registration takes the default layout " + LAYOUT_DATABASE_ASSET_ID)
        except Exception as e:
            code = e.response.get('Error', {}).get('Code', 'ClientError') if isinstance(e, ClientError) \
                else type(e).__name__
            logger.error("Could not list bucket " + str(bucket_name) + " prefix " + prefix + ": " + str(e))
            unreadable.append((bucket_name, prefix, code, created))
    lines = []
    for bucket_name, prefix, created in refused:
        # Where the layout is set: app.assetBuckets for the bucket the deployment creates, the bucket's
        # own entry in app.assetBuckets.externalAssetBuckets for an external one.
        where = ("Set app.assetBuckets.assetLayout to \"{assetId}\" or \"{databaseId}/{assetId}\""
                 if created else
                 "Set assetLayout to \"{assetId}\" or \"{databaseId}/{assetId}\" on this bucket's entry in "
                 "app.assetBuckets.externalAssetBuckets")
        lines.append(
            "Asset bucket registration " + str(bucket_name) + " prefix " + prefix + " already holds objects, "
            "and no assetLayout is set for it. The default layout for a new registration is "
            "{databaseId}/{assetId}. " + where + " and deploy again."
        )
    for bucket_name, prefix, code, created in unreadable:
        where = ("Allow s3:ListBucketVersions on the bucket to this deployment's custom resource role, or "
                 "set app.assetBuckets.assetLayout, and deploy again."
                 if created else
                 "Allow s3:ListBucketVersions on the bucket to this deployment's custom resource role (in the "
                 "bucket policy too when it is scoped below s3:*, and with bucketAccountId set on the entry for "
                 "a bucket in another account), or set assetLayout on this bucket's entry in "
                 "app.assetBuckets.externalAssetBuckets, and deploy again.")
        lines.append(
            "Could not list asset bucket " + str(bucket_name) + " prefix " + prefix + " (" + str(code) + ") to "
            "check that it holds no objects before registering it with the default layout. " + where
        )
    if not lines:
        return None
    message = ' '.join(lines)
    if len(message) > REFUSAL_MAX_CHARS:
        message = message[:REFUSAL_MAX_CHARS] + " ... (" + str(len(refused) + len(unreadable)) + \
            " registrations in all; the function's log names each one)"
    return message

def serialized_size(data):
    """The bytes `data` takes in the response body, which the provider framework writes with
    `JSON.stringify`: no spaces, characters outside ASCII as UTF-8."""
    return len(json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))


def left_out_note(count, shown):
    """The note that ends a shortened report field. It holds no field separator (', ' or '; '), so a
    reader that splits the field into entries finds the note as its last part."""
    if shown:
        return f"and {count} more (the function log names each)"
    return f"{count} entries (the function log names each)"


def bounded_report_data(message, fields):
    """The response Data: `message`, then each report field of `fields` (name, entries, separator, the
    value when there are no entries) with as many whole entries as fit in REPORT_DATA_MAX_BYTES, filled
    in the order given. A field that leaves entries out says how many, and the log names every entry
    of it. Each field holds at least its count before any field is filled, so a field late in the order
    still says how many entries it has."""
    data = {'Message': message}
    for name, entries, _separator, empty in fields:
        data[name] = left_out_note(len(entries), shown=False) if entries else empty
    for name, entries, separator, _empty in fields:
        for count in range(1, len(entries) + 1):
            left = len(entries) - count
            candidate = separator.join(entries[:count])
            if left:
                candidate += separator + left_out_note(left, shown=True)
            previous = data[name]
            data[name] = candidate
            if serialized_size(data) > REPORT_DATA_MAX_BYTES:
                data[name] = previous
                break
    for name, entries, separator, _empty in fields:
        if entries and data[name] != separator.join(entries):
            logger.info(f"{name} ({len(entries)}, shortened in the response): " + separator.join(entries))
    return data


@audited_handler
def lambda_handler(event, context):
    """cr.Provider onEvent handler: write the configured registrations (Create, Update); a Delete leaves
    the table as it is."""
    # The request type and logical id only: the properties carry the deployment's bucket list.
    request_type = event.get('RequestType')
    logical_id = event.get('LogicalResourceId')
    logger.info(f"Custom resource request: {request_type} {logical_id}")
    
    try:
        # Extract parameters from the event
        resource_properties = event.get('ResourceProperties', {})
        buckets = json.loads(resource_properties.get('buckets', '[]'))
        table_name = resource_properties.get('tableName')
        asset_table_name = resource_properties.get('assetTableName')
        asset_bucket_index = resource_properties.get('assetTableBucketIdIndex')
        deployment_account_id = resource_properties.get('deploymentAccountId')
        request_type = event.get('RequestType')

        # A Delete (stack delete, or the cleanup after a failed Create) leaves the table as it is. It reads
        # no bucket and writes no row, so a bucket whose versioning setting cannot be read (a revoked
        # grant, a bucket that is gone) never blocks the deletion of the stack.
        if request_type == 'Delete':
            logger.info("Delete: the table is left as it is")
            return {
                'PhysicalResourceId': event.get('PhysicalResourceId') or 'S3AssetBucketsTablePopulator',
                'Data': {
                    'Message': 'Delete: nothing to do',
                    'RetiredRegistrations': '',
                    'AdoptedRegistrations': '',
                    'DuplicateRegistrations': '',
                    'StoredOverlaps': '',
                    'LayoutWarnings': 'none',
                }
            }

        rolling_back = is_rollback(event)
        # A rollback first puts back as they were at run time the registrations the failed deployment
        # adopted (that deployment's identity comes from the properties it ran with), so the configuration
        # being restored, which does not name them, does not retire them below.
        reverted = []
        if rolling_back:
            reverted = revert_adoptions(
                table_name, deployment_identity(event.get('OldResourceProperties')),
                {(b.get('bucketName'), canonical_prefix(b.get('prefix'))) for b in buckets},
                datetime.now(timezone.utc).isoformat())
            for row in reverted:
                log_action(event, "bucketAdoptionRolledBack", entity_type="bucket", entity_id=row['bucketId'],
                           changes={SOURCE_FIELD: SOURCE_RUNTIME},
                           previous={SOURCE_FIELD: SOURCE_STATIC, ADOPTED_AT_FIELD: row.get(ADOPTED_AT_FIELD)},
                           details={'bucketName': row.get('bucketName'),
                                    'baseAssetsPrefix': runtime_registration_pair(row)[1]})

        # A registration is matched on its bucket name and canonical prefix, read from the stored
        # rows, so a prefix whose spelling changed ('assets' to 'assets/') keeps its bucketId.
        logger.info(f"Scanning table {table_name} for existing entries...")
        existing_groups, runtime_rows = get_existing_entries(table_name)
        logger.info(f"Existing registrations: {sum(len(rows) for rows in existing_groups.values())} rows "
                    f"for {len(existing_groups)} bucket name and prefix pairs, and {len(runtime_rows)} "
                    "rows added at run time")

        # A registration the configuration makes active may not overlap a stored registration of the
        # same bucket that the configuration does not include. Checked before any row is written, on
        # Create and Update only, so a Delete (and the cleanup after a rollback) is never blocked, and
        # not on a rollback, which restores the configuration of the last successful deployment.
        if rolling_back:
            logger.info("Rolling back to the previous configuration; overlaps are reported, not refused")

        # A run-time registration whose location the configuration names is adopted: its rows join the
        # configured pair before the checks, so they see it as a stored row of the pair. Not on a
        # rollback, which restores the previous configuration as it was written (and has put back the
        # failed deployment's adoptions above).
        adopted = {}
        if request_type in ('Create', 'Update') and not rolling_back:
            existing_groups, runtime_rows, adopted = adopt_runtime_rows(
                {(b.get('bucketName'), canonical_prefix(b.get('prefix'))) for b in buckets},
                existing_groups, runtime_rows)
            for bucket_id, read_row in sorted(adopted.items()):
                logger.info("Adopting run-time registration " + bucket_id + " (" + str(read_row.get('bucketName')) +
                            " prefix " + str(read_row.get('baseAssetsPrefix')) + ", " + state_label(read_row) +
                            "): the configuration names its location")

        if request_type in ('Create', 'Update') and not rolling_back:
            overlap = stored_overlap_error(
                {(b.get('bucketName'), canonical_prefix(b.get('prefix'))) for b in buckets},
                existing_groups, runtime_rows)
            if overlap:
                logger.error(overlap)
                raise Exception(overlap)

        # With run-time registration turned off, a run-time registration that is still active would stop
        # answering without its routes to disable it. Checked before any row is written.
        if request_type in ('Create', 'Update') and not rolling_back and not runtime_registration_enabled():
            refusal = switch_off_refusal(runtime_rows)
            if refusal:
                logger.error(refusal)
                raise Exception(refusal)
        stored_overlaps = stored_overlap_warnings(
            {(b.get('bucketName'), canonical_prefix(b.get('prefix'))) for b in buckets},
            existing_groups, runtime_rows, rollback=rolling_back) if request_type in ('Create', 'Update') else []
        for line in stored_overlaps:
            logger.warning("Stored overlapping registrations: " + line + ". Review the assets of the stored "
                           "registration; see 'Overlapping bucket registrations' in the external bucket setup guide.")

        # A registration this deployment creates with the default layout ({databaseId}/{assetId}) may not
        # land on a prefix that already holds objects, whose folders were written for another layout. A
        # registration with a stored row (active, retired, a duplicate) keeps its stored layout and is not
        # checked, nor is one whose entry sets assetLayout. Checked before any row is written, on Create
        # and Update only, and not on a rollback, which restores the previous configuration.
        if request_type in ('Create', 'Update') and not rolling_back:
            refusal = non_empty_prefix_refusal(
                [b for b in buckets
                 if (b.get('bucketName'), canonical_prefix(b.get('prefix'))) not in existing_groups
                 and not b.get('layoutExplicit')],
                deployment_account_id)
            if refusal:
                logger.error(refusal)
                raise Exception(refusal)

        # Process each bucket
        table = dynamodb.Table(table_name)
        configured_pairs = set()
        duplicate_reports = []
        layout_warnings = []
        adoption_reports = []
        adopted_at = datetime.now(timezone.utc).isoformat()
        # A creation is recorded to the second, as a removal is (`retired_at`), so a row created and removed
        # within one second keeps its creation first.
        created_at = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        for bucket in buckets:
            bucket_name = bucket.get('bucketName')
            prefix = canonical_prefix(bucket.get('prefix'))
            pair = (bucket_name, prefix)
            sort_key = f"{bucket_name}:{prefix}"
            if pair in configured_pairs:
                raise Exception(
                    "Two entries of the configuration register bucket " + str(bucket_name) +
                    " under the prefix " + prefix + ". Remove one of them from "
                    "app.assetBuckets.externalAssetBuckets and deploy again."
                )
            configured_pairs.add(pair)

            # The rows already stored for this registration. Each keeps its own key (the sort key is
            # part of the primary key, so a rewritten sort key would be a second item).
            group = existing_groups.get(pair, [])
            duplicate_of = None
            primary_row = None
            if not group:
                bucket_id = generate_guid()
                rows_to_write = [{'bucketId': bucket_id, SORT_KEY: sort_key}]
                logger.info(f"Generating new bucketId for {sort_key}: {bucket_id}")
            elif len(group) == 1:
                primary_row = group[0]
                bucket_id = group[0]['bucketId']
                rows_to_write = [{'bucketId': bucket_id, SORT_KEY: group[0][SORT_KEY]}]
                logger.info(f"Found existing entry for {sort_key} with bucketId: {bucket_id}")
            else:
                # Rows an earlier release wrote twice for one registration. None is merged or
                # deleted: the primary answers lookups by name and prefix and carries isDefault, the
                # others name it, and every row keeps resolving for the assets that name it.
                primary, unresolved = choose_primary(group, sort_key, asset_table_name, asset_bucket_index)
                primary_row = primary
                bucket_id = primary['bucketId']
                duplicate_of = bucket_id
                rows_to_write = [{'bucketId': row['bucketId'], SORT_KEY: row[SORT_KEY]}
                                 for row in [primary] + [r for r in group if r is not primary]]
                others = sorted(row['bucketId'] for row in group if row is not primary)
                report = (f"{bucket_name} prefix {prefix}: {len(group)} registrations; {bucket_id} "
                          f"answers lookups, {', '.join(others)} kept as duplicates")
                duplicate_reports.append(report)
                if unresolved:
                    logger.error(
                        "Bucket " + str(bucket_name) + " prefix " + prefix + " has " + str(len(group)) +
                        " registrations, and assets reference more than one of them (or the references "
                        "could not be read). All are kept; " + bucket_id + " answers lookups by name and "
                        "prefix. Review the assets of " + ", ".join(others) + "."
                    )
                else:
                    logger.warning("Duplicate registrations: " + report)

            logger.info(f"Processing bucket: {bucket_name} with prefix: {prefix}")

            # The layout: a new row gets the configured one (the default when the entry sets none); a
            # stored row keeps its own, and one from an earlier version is stamped with the asset id
            # alone. A layout the entry sets that differs from the stored one is reported, and kept out.
            configured_layout = bucket.get('assetLayout') or LAYOUT_DATABASE_ASSET_ID
            layout_explicit = bool(bucket.get('layoutExplicit'))
            if primary_row is None:
                write_if_absent = {LAYOUT_FIELD: configured_layout, LAYOUT_EXPLICIT_FIELD: layout_explicit,
                                   TRANSITIONS_FIELD: creation_transitions(created_at)}
                logger.info(f"New registration {sort_key} gets the layout {configured_layout}")
            else:
                write_if_absent = {LAYOUT_FIELD: LAYOUT_ASSET_ID}
                current_layout = stored_layout([primary_row] + [r for r in group if r is not primary_row])
                if current_layout != configured_layout:
                    note = (str(bucket_name) + " prefix " + prefix + ": stored layout " + current_layout +
                            " kept, configured " + configured_layout)
                    if layout_explicit:
                        layout_warnings.append(note)
                        logger.warning("Layout differs from the configuration: " + note + ". A stored layout "
                                       "changes only through the layout conversion tool; set assetLayout to " +
                                       current_layout + " on this entry to document the stored value.")
                    else:
                        logger.info("Layout from the default differs from the stored one: " + note)

            # The bucket's Region and owning account, resolved at synth time per bucket record.
            # Handlers build their S3 clients and sign presigned URLs for bucketRegion.
            bucket_region = bucket.get('bucketRegion')
            bucket_account_id = bucket.get('bucketAccountId')

            # Check if bucket has versioning enabled
            is_versioning_enabled = check_bucket_versioning(bucket_name, bucket_region)

            # Whether this bucket record is the VAMS default (houses all pipeline template + run
            # I/O data). Resolved at synth time per bucket record; exactly one record is default.
            is_default = bool(bucket.get('isDefault'))

            # Whether S3 Transfer Acceleration is requested for this bucket. Verified before the row
            # is written, so a bucket without it never gets a row that makes URLs use the accelerate host.
            is_accelerated = bool(bucket.get('isAccelerated'))
            # The check runs on Create and Update only. On Delete (and the cleanup after a rollback) a
            # suspended acceleration or a revoked grant must never block removing the stack.
            if is_accelerated and event.get('RequestType') in ('Create', 'Update'):
                verify_transfer_acceleration(bucket_name, bucket_region)

            # Create or update the record in DynamoDB. Only the owned fields are written, so an
            # attribute something else stored on the row stays; a row that was retired and is
            # configured again loses the retired flag here, because the item does not carry it.
            def owned_fields(row_bucket_id, primary_id, duplicate_of_id):
                item = {
                    'bucketName': bucket_name,
                    'baseAssetsPrefix': prefix,
                    'isVersioningEnabled': is_versioning_enabled,
                    'isDefault': is_default and row_bucket_id == primary_id,
                    'bucketRegion': bucket_region,
                }
                if duplicate_of_id and row_bucket_id != duplicate_of_id:
                    item[DUPLICATE_OF_FIELD] = duplicate_of_id
                if bucket_account_id:
                    item['bucketAccountId'] = bucket_account_id
                # Written only when true, so a row of a bucket without acceleration keeps today's shape
                # (a missing attribute means false) and toggling the flag off removes it on the next deploy.
                if is_accelerated:
                    item['isAccelerated'] = True
                # Whether bucket sync tags the file versions it syncs from this registration (VAMS:databaseId,
                # VAMS:assetId). Always written; a row from an earlier release without it means true.
                item['tagSyncedObjects'] = bucket.get('tagSyncedObjects') is not False
                # The registration's bucket-sync created-events queue, to which createAsset sends an import
                # request for the files already at a bucketExistingKey.
                if bucket.get('syncCreatedQueueUrl'):
                    item['syncCreatedQueueUrl'] = bucket['syncCreatedQueueUrl']
                item[SOURCE_FIELD] = SOURCE_STATIC
                # The registration's fallback database for bucket sync, and the bucket's customer
                # managed key when one is configured, so code that serves a registration reads them
                # from the row.
                if bucket.get('defaultSyncDatabaseId'):
                    item['defaultSyncDatabaseId'] = bucket['defaultSyncDatabaseId']
                if bucket.get('bucketKmsKeyArn'):
                    item['bucketKmsKeyArn'] = bucket['bucketKmsKeyArn']
                # Bucket sync's direct-write settings follow the configuration on every deployment (they
                # move no data). Missing means true and false.
                item['autoCreateAssets'] = bucket.get('autoCreateAssets') is not False
                item['autoCreateDatabases'] = bucket.get('autoCreateDatabases') is True
                return item

            # Create or update the record in DynamoDB. Only the owned fields are written, so an
            # attribute something else stored on the row stays; a row that was retired and is
            # configured again loses the retired flag here, because the item does not carry it. A
            # run-time row of the location is adopted: written only while it exists, and recorded.
            # A disconnected configuration row the configuration names again (a later deployment, or the
            # rollback of one that removed it) records its return in `transitions`, after the removal
            # `retire_row` recorded, so the latest entry matches its state. A row an earlier version removed
            # has no removal entry: it is added from `retiredAt` first (`with_recorded_removal`), because
            # this write removes `retiredAt`.
            gone = []
            stored_rows = {row['bucketId']: row for row in group}
            for row_key in rows_to_write:
                key = {'bucketId': row_key['bucketId'], SORT_KEY: row_key[SORT_KEY]}
                fields = owned_fields(row_key['bucketId'], bucket_id, duplicate_of)
                read_row = adopted.get(row_key['bucketId'])
                if read_row is None:
                    stored_row = stored_rows.get(row_key['bucketId'])
                    returning = stored_row is not None and is_retired(stored_row)
                    write_owned_fields(table, key, fields, write_if_absent, extra_sets={
                        TRANSITIONS_FIELD: deployment_transitions(with_recorded_removal(stored_row), adopted_at,
                                                                  CONFIGURED_AGAIN_TO)
                    } if returning else None)
                    continue
                if not adopt_row(table, key, fields, write_if_absent, read_row, adopted_at,
                                 deployment_identity(resource_properties)):
                    logger.warning("Run-time registration " + row_key['bucketId'] + " was removed while the "
                                   "deployment ran; it is not adopted")
                    gone.append(row_key['bucketId'])
                    continue
                notes = adoption_differences(read_row, fields)
                report = (row_key['bucketId'] + " (" + str(bucket_name) + " prefix " + prefix + ", was " +
                          state_label(read_row) + "".join(", " + note for note in notes) + ")")
                adoption_reports.append(report)
                if notes:
                    logger.warning("Adopted registration " + report + ": the configuration's settings apply")
                log_action(event, "bucketAdoptedByDeployment", entity_type="bucket", entity_id=row_key['bucketId'],
                           changes={SOURCE_FIELD: SOURCE_STATIC, ADOPTED_AT_FIELD: adopted_at,
                                    'defaultSyncDatabaseId': fields.get('defaultSyncDatabaseId'),
                                    'isDefault': fields.get('isDefault')},
                           previous={SOURCE_FIELD: SOURCE_RUNTIME, 'state': registration_state(read_row),
                                     'defaultSyncDatabaseId': read_row.get('defaultSyncDatabaseId')},
                           details={'bucketName': bucket_name, 'baseAssetsPrefix': prefix,
                                    'duplicateOfBucketId': fields.get(DUPLICATE_OF_FIELD)})

            # Every row of the location was a run-time row that a route removed meanwhile (a pending
            # registration deleted before it was ever active): the pair is new, as if nothing was stored.
            if gone and len(gone) == len(rows_to_write):
                if not layout_explicit:
                    refusal = non_empty_prefix_refusal([bucket], deployment_account_id)
                    if refusal:
                        logger.error(refusal)
                        raise Exception(refusal)
                bucket_id = generate_guid()
                logger.info(f"Generating new bucketId for {sort_key}: {bucket_id}")
                write_owned_fields(table, {'bucketId': bucket_id, SORT_KEY: sort_key},
                                   owned_fields(bucket_id, bucket_id, None),
                                   {LAYOUT_FIELD: configured_layout, LAYOUT_EXPLICIT_FIELD: layout_explicit,
                                    TRANSITIONS_FIELD: creation_transitions(created_at)})
            logger.info(f"Successfully added/updated record for bucket: {bucket_name} (region: {bucket_region}, versioning: {is_versioning_enabled}, default: {is_default})")

        # Rows whose registration left the configuration are retired, never deleted. Only on Create
        # and Update: a Delete leaves the table as it is. An empty bucket list is never a reason to
        # retire every row (the configuration always registers the default bucket).
        retired = []
        if request_type in ('Create', 'Update') and configured_pairs:
            retired_at = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
            for pair, rows in existing_groups.items():
                if pair in configured_pairs:
                    continue
                for row in rows:
                    if row.get(RETIRED_FIELD) is True:
                        continue
                    retire_row(table, row, retired_at)
                    retired.append(row['bucketId'])
                    logger.info(f"Retired bucketId {row['bucketId']} ({pair[0]} prefix {pair[1]}): the "
                                "registration is no longer configured; its row is kept")

        request_rules_reconcile_after_deploy(adopted or reverted)

        # The report fields share one budget (REPORT_DATA_MAX_BYTES); a shortened field says how many
        # entries it left out, and the log names every one.
        return {
            'PhysicalResourceId': 'S3AssetBucketsTablePopulator',
            'Data': bounded_report_data(f"Successfully processed {len(buckets)} buckets", [
                ('RetiredRegistrations', sorted(retired), ', ', ''),
                # The run-time registrations the configuration took over, each with its previous state and
                # the settings the configuration replaced.
                ('AdoptedRegistrations', adoption_reports, '; ', ''),
                # On a rollback, the run-time registrations the failed deployment had adopted and that are
                # run-time registrations again.
                ('RevertedAdoptions', sorted(row['bucketId'] for row in reverted), ', ', ''),
                ('DuplicateRegistrations', duplicate_reports, '; ', ''),
                ('StoredOverlaps', stored_overlaps, '; ', ''),
                # Published as the AssetBucketLayoutWarnings stack output, which cdk deploy prints.
                ('LayoutWarnings', layout_warnings, '; ', 'none'),
            ]),
        }
    except Exception as e:
        logger.error(f"Error: {str(e)}")
        raise
        