# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The ``workflowStateMachineLogging`` step of the v2.6 to v2.7 migration (issue #345).

From v2.7 no VAMS state machine writes execution data (state input and output) to CloudWatch Logs: each logs
every state transition and nothing else. CloudFormation updates the state machines the stacks define. The
workflow state machines VAMS builds at run time, one per saved workflow, are not in any stack, so a workflow
created or last saved by v2.6 still logs execution data until it is saved again. This step brings them up to
date without waiting for a save.

A workflow starts its executions on a published *version* of its state machine, and a version is an immutable
snapshot that includes the logging configuration. Turning the setting off on the state machine alone would
therefore change nothing for the next execution. For each workflow the step:

1. describes the state machine (its current revision) and the version the workflow record names;
2. when either still includes execution data, calls ``UpdateStateMachine`` with the logging configuration only
   (the level and the log destination stay as they are; ``includeExecutionData`` becomes false), publishing a
   new version in the same request, or ``PublishStateMachineVersion`` when the revision is already right;
3. points the workflow record's ``workflowVersionArn`` at the new version, conditional on the record still
   naming the version the step read, so a workflow saved in the meantime (which publishes its own version with
   the new setting) is never overwritten.

The definition, the role and the tracing setting are not sent, so they are unchanged. Executions already
running keep the version they started on. A dry run (the default) reads and reports only. A second real run
finds nothing to change. A workflow whose state machine no longer exists is reported (``missing``), not an
error. A failure is reported with the service's code and message; when Step Functions cannot assume the state
machine's role (a role an IAM role-name change deleted), the line also names the role and the repair: save the
workflow again. Log events already written keep their content until the log group's retention expires.

Every workflow is one line of ``workflowStateMachineLogging-<dry-run|execute>-report-<UTC time>.jsonl``.
Standard library and botocore only; it imports no backend code.
"""

import json
import os
import random
import time
from datetime import datetime, timezone
from typing import Callable, Dict, Iterator, List, Optional

from botocore.exceptions import ClientError

STEP = 'workflowStateMachineLogging'

# At most this many state machines are changed per run (a dry run reports every one that would change); re-run
# to resume: a machine already changed is reported as alreadyOff and does not count against the next run.
MAX_MACHINES_PER_RUN = 1000

OUTCOME_ALREADY_OFF = 'alreadyOff'
OUTCOME_WOULD_UPDATE = 'wouldUpdate'
OUTCOME_UPDATED = 'updated'
OUTCOME_MISSING = 'missing'
OUTCOME_DEFERRED = 'deferred'
OUTCOME_FAILED = 'failed'
OUTCOMES = (OUTCOME_ALREADY_OFF, OUTCOME_WOULD_UPDATE, OUTCOME_UPDATED, OUTCOME_MISSING, OUTCOME_DEFERRED,
            OUTCOME_FAILED)

# Step Functions refuses an update with this text when it cannot assume the state machine's role, as for a
# workflow whose role was deleted by an update that changed the IAM role names (the v2.6.7 notes ask for every
# workflow to be saved again after such an update).
_ROLE_NOT_ASSUMABLE_TEXT = 'assume the provided role'
REASON_ROLE_NOT_ASSUMABLE = 'stateMachineRoleNotAssumable'
REMEDY_ROLE_NOT_ASSUMABLE = ('save the workflow again with its pipeline list (vamscli workflow update -d <databaseId> '
                             '-w <workflowId> --pipeline <pipelineDatabaseId>:<pipelineId>), which rebuilds its state '
                             'machine with the current workflow role and with execution data off')

_RETRYABLE_CODES = ('ThrottlingException', 'TooManyRequestsException', 'ConflictException',
                    'ServiceUnavailable', 'InternalServerError')
_MAX_ATTEMPTS = 6


def _s(item: Dict, name: str) -> str:
    value = item.get(name) or {}
    return value.get('S', '') if isinstance(value, dict) else ''


def list_workflows(dynamodb_client, table: str) -> Iterator[Dict]:
    """Every workflow row that names a state machine (one paged ``Scan``)."""
    kwargs = {
        'TableName': table,
        'ProjectionExpression': 'databaseId, workflowId, workflow_arn, workflowVersionArn',
    }
    while True:
        response = dynamodb_client.scan(**kwargs)
        for item in response.get('Items', []):
            if _s(item, 'workflow_arn'):
                yield item
        if 'LastEvaluatedKey' not in response:
            return
        kwargs['ExclusiveStartKey'] = response['LastEvaluatedKey']


def report_path(output_dir: str, dry_run: bool, started: datetime) -> str:
    """One report per run, named by its mode and start time (UTC), so a later run keeps earlier lines."""
    mode = 'dry-run' if dry_run else 'execute'
    return os.path.join(output_dir, f"{STEP}-{mode}-report-{started.strftime('%Y%m%dT%H%M%SZ')}.jsonl")


def _code(error: ClientError) -> str:
    return error.response.get('Error', {}).get('Code', '')


def _message(error: ClientError) -> str:
    return error.response.get('Error', {}).get('Message', '')


def failure_fields(error: ClientError, revision: Optional[Dict]) -> Dict:
    """The report fields of a failed workflow: the service's code and message, and for a state machine whose
    role Step Functions cannot assume, that cause, the role and the repair."""
    message = _message(error)
    fields = {'error': _code(error) or str(error)}
    if message and message != fields['error']:
        fields['errorMessage'] = message
    if _code(error) == 'AccessDeniedException' and _ROLE_NOT_ASSUMABLE_TEXT in message.lower():
        fields['reason'] = REASON_ROLE_NOT_ASSUMABLE
        fields['roleArn'] = (revision or {}).get('roleArn')
        fields['remedy'] = REMEDY_ROLE_NOT_ASSUMABLE
    return fields


def _with_backoff(operation: Callable, sleep: Callable[[float], None] = time.sleep):
    """Run a Step Functions call, backing off with jitter on throttling and on a publish that overlaps another."""
    for attempt in range(_MAX_ATTEMPTS):
        try:
            return operation()
        except ClientError as e:
            if _code(e) not in _RETRYABLE_CODES or attempt == _MAX_ATTEMPTS - 1:
                raise
            sleep(min(30.0, (2 ** attempt) * 0.5) * (0.5 + random.random() / 2))


def _describe(sfn_client, arn: str) -> Optional[Dict]:
    """The state machine or version description, or None when it no longer exists."""
    try:
        return _with_backoff(lambda: sfn_client.describe_state_machine(stateMachineArn=arn))
    except ClientError as e:
        if _code(e) in ('StateMachineDoesNotExist', 'ResourceNotFound'):
            return None
        raise


def includes_execution_data(description: Optional[Dict]) -> bool:
    """Whether the description's logging configuration writes execution data."""
    return bool(((description or {}).get('loggingConfiguration') or {}).get('includeExecutionData'))


def logging_without_data(description: Dict) -> Dict:
    """The description's logging configuration with execution data off: level and destinations unchanged."""
    configuration = dict(description.get('loggingConfiguration') or {})
    configuration['includeExecutionData'] = False
    return configuration


def point_record_at_version(dynamodb_client, table: str, item: Dict, new_version_arn: str) -> bool:
    """Name the new version on the workflow record while the record still names the version this run read.
    Returns False when the record changed meanwhile (a save published its own version)."""
    old = _s(item, 'workflowVersionArn')
    try:
        dynamodb_client.update_item(
            TableName=table,
            Key={'databaseId': item['databaseId'], 'workflowId': item['workflowId']},
            UpdateExpression='SET workflowVersionArn = :new',
            ConditionExpression='workflowVersionArn = :old',
            ExpressionAttributeValues={':new': {'S': new_version_arn}, ':old': {'S': old}},
        )
        return True
    except ClientError as e:
        if _code(e) == 'ConditionalCheckFailedException':
            return False
        raise


def update_workflow(sfn_client, dynamodb_client, table: str, item: Dict, revision: Dict, revision_has_data: bool,
                    sleep: Callable[[float], None] = time.sleep) -> Dict:
    """Turn execution data off on one workflow's state machine and version. Returns the report fields."""
    arn = _s(item, 'workflow_arn')
    old_version = _s(item, 'workflowVersionArn')
    publish = bool(old_version)
    new_version = ''
    if revision_has_data:
        response = _with_backoff(lambda: sfn_client.update_state_machine(
            stateMachineArn=arn, loggingConfiguration=logging_without_data(revision), publish=publish), sleep)
        new_version = (response or {}).get('stateMachineVersionArn', '')
    elif publish:
        response = _with_backoff(lambda: sfn_client.publish_state_machine_version(stateMachineArn=arn), sleep)
        new_version = (response or {}).get('stateMachineVersionArn', '')
    fields = {'newVersionArn': new_version or None}
    if new_version and old_version:
        fields['recordUpdated'] = point_record_at_version(dynamodb_client, table, item, new_version)
    return fields


def run_workflow_state_machine_logging(sfn_client, dynamodb_client, workflow_table: str, dry_run: bool,
                                       output_dir: str, log: Optional[Callable[[str], None]] = None,
                                       now: Optional[datetime] = None, limit: Optional[int] = None,
                                       sleep: Callable[[float], None] = time.sleep) -> Dict:
    """Run the step. Returns the counts and the report path; changes nothing under ``dry_run``."""
    log = log or (lambda message: None)
    started = now or datetime.now(timezone.utc)
    mode = 'dry-run' if dry_run else 'execute'
    cap = min(limit, MAX_MACHINES_PER_RUN) if limit else MAX_MACHINES_PER_RUN
    counts = {key: 0 for key in ('workflows',) + OUTCOMES}
    lines: List[Dict] = []
    changed = 0

    for item in list_workflows(dynamodb_client, workflow_table):
        counts['workflows'] += 1
        line = {'step': STEP, 'mode': mode, 'databaseId': _s(item, 'databaseId'),
                'workflowId': _s(item, 'workflowId'), 'stateMachineArn': _s(item, 'workflow_arn')}
        revision = None
        try:
            revision = _describe(sfn_client, _s(item, 'workflow_arn'))
            if revision is None:
                line['outcome'] = OUTCOME_MISSING
            else:
                version_arn = _s(item, 'workflowVersionArn')
                version = _describe(sfn_client, version_arn) if version_arn else None
                revision_has_data = includes_execution_data(revision)
                version_has_data = includes_execution_data(version)
                line['revisionIncludedData'] = revision_has_data
                line['versionIncludedData'] = version_has_data if version_arn else None
                if not revision_has_data and not version_has_data:
                    line['outcome'] = OUTCOME_ALREADY_OFF
                elif dry_run:
                    line['outcome'] = OUTCOME_WOULD_UPDATE
                elif changed >= cap:
                    line['outcome'] = OUTCOME_DEFERRED
                else:
                    changed += 1
                    line.update(update_workflow(sfn_client, dynamodb_client, workflow_table, item, revision,
                                                revision_has_data, sleep))
                    line['outcome'] = OUTCOME_UPDATED
        except ClientError as e:
            line['outcome'] = OUTCOME_FAILED
            line.update(failure_fields(e, revision))
        counts[line['outcome']] += 1
        lines.append(line)
        log(f"  {line['databaseId']}:{line['workflowId']}: {line['outcome']}{_failure_suffix(line)}")

    os.makedirs(output_dir, exist_ok=True)
    path = report_path(output_dir, dry_run, started)
    # Appended, so two runs started in the same second keep each other's lines.
    with open(path, 'a', encoding='utf-8') as report:
        for line in lines:
            report.write(json.dumps(line, sort_keys=True) + '\n')
    return {'counts': counts, 'report': path}


def _failure_suffix(line: Dict) -> str:
    """The console detail of a failed workflow: the error, its message and, when known, the cause and repair."""
    if line['outcome'] != OUTCOME_FAILED:
        return ''
    detail = line['error'] + (f": {line['errorMessage']}" if line.get('errorMessage') else '')
    if line.get('reason') == REASON_ROLE_NOT_ASSUMABLE:
        role = line.get('roleArn') or 'its role'
        detail = detail.rstrip('.') + (f". Step Functions cannot assume the state machine's role {role}, which may no longer exist; "
                   f"{REMEDY_ROLE_NOT_ASSUMABLE}")
    return f" ({detail})"


def summary_lines(result: Dict, dry_run: bool) -> List[str]:
    """The step's closing summary, one count per line."""
    counts = result['counts']
    change = (('would change', OUTCOME_WOULD_UPDATE) if dry_run else ('changed', OUTCOME_UPDATED))
    rows = [
        ('Workflows with a state machine', counts['workflows']),
        (f'  {change[0]} ({change[1]})', counts[change[1]]),
        (f'  already off ({OUTCOME_ALREADY_OFF})', counts[OUTCOME_ALREADY_OFF]),
        (f'  state machine no longer exists ({OUTCOME_MISSING})', counts[OUTCOME_MISSING]),
        (f'  left for the next run, over the {MAX_MACHINES_PER_RUN} limit ({OUTCOME_DEFERRED})',
         counts[OUTCOME_DEFERRED]),
        (f'  failed ({OUTCOME_FAILED})', counts[OUTCOME_FAILED]),
    ]
    width = max(len(label) for label, _ in rows)
    return [f"{label}:{' ' * (width - len(label))} {value}" for label, value in rows] + [
        f"Report: {result['report']}"]


def exit_status(result: Dict) -> int:
    """Non-zero when a workflow failed or some were left for another run; a missing state machine is not an error."""
    counts = result['counts']
    return 1 if counts[OUTCOME_FAILED] or counts[OUTCOME_DEFERRED] else 0
