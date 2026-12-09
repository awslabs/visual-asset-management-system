# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The ``archiveRouteConstraints`` step of the v2.6 to v2.7 migration.

From v2.7 the ``database-user`` role template grants archiving an asset and its files with a constraint
of its own, ``<role>-api-routes-delete-archive``: DELETE where the route path starts with ``/database/``,
contains ``/assets/`` and ends with ``/archiveAsset`` or ``/archiveFile``. Before v2.7 the template put
the archive grant in ``<role>-api-routes-delete`` as two ``route__path`` ``contains`` criteria,
``archiveAsset`` and ``archiveFile``. A role imported from the template keeps that form after the upgrade,
and a template import only adds constraints, so re-importing the template leaves it in place.

The step finds every stored ``api`` constraint item that holds one of those two criteria and rewrites
the ones whose shape it can decide:

* the item belongs to a role (``groupId``), its ``criteriaAnd`` is empty, the two words sit in its
  ``criteriaOr`` as plain ``contains`` criteria, and every permission entry it holds is a role's DELETE
  allow. That is the shape every v2.5 and v2.6 import of the template stored.
* For each such role it first writes the anchored constraint the v2.7 template carries, with the suffix
  of each word the role's items named, under an id derived from the role name (one conditional
  ``PutItem``). A role that already holds the template's anchored constraint covering those words (for
  example from re-importing the v2.7 template) gets none. When an earlier run wrote that constraint for
  the role and it lacks a word the role's items now name, the step adds the word's suffix to it instead
  (one ``UpdateItem``, conditional on the criteria and permissions it read). A role that holds an anchored
  archive constraint with criteria beyond the template's, and not the template's own, or whose
  constraint from an earlier run has been edited since, is reported instead and left as it is, so no
  role ends up with less archive access than the template gives.
* Only then does it remove the two criteria from each of the role's items (one conditional ``UpdateItem``
  each, on the ``criteriaOr`` it read), keeping every other criterion, and replaces the item's description
  when it is still one a v2.5, v2.6 or pre-release v2.7 template stored. An item left with no criterion
  grants nothing, and is deleted (one conditional ``DeleteItem``). When the anchored write fails, or finds
  the anchored item changed since the read, the role's items are left as they are.

Everything else is reported and left as it is: a user-level grant, the words in ``criteriaAnd`` or in a
list value, an item that also grants another action or a deny or grants users as well as the role, the
words next to a ``criteriaAnd``, and any other ``api`` allow criterion on ``route__path`` that does not
match whole route segments: a ``contains`` or ``ends_with`` value that does not begin with ``/``, and, on
an item that allows DELETE, a ``contains`` value of a single segment with no closing ``/`` (such as
``/comments``). An item whose criteria or permissions cannot be read is reported too, and so is an item
in the anchored form whose ``ends_with`` value is neither a string nor a list of strings; a list of strings
counts as each of its members, as the authorizer reads it.

Every decision is one line of ``archiveRouteConstraints-<dry-run|execute>-report-<UTC time>.jsonl``,
written as it is made: the output directory and the report are created before the first read, so a run
that stops on an error keeps the lines it decided. A repeat writes nothing: the rewritten items no longer
hold the two criteria, and the anchored constraint is written only when absent. Standard library and
botocore only; it imports no backend code.
"""

import json
import os
import uuid
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional, Tuple

from botocore.exceptions import ClientError

from bucket_read_constraints import (
    API_OBJECT_TYPE,
    SYSTEM_USER,
    UnreadableConstraint,
    _json_list,
    _s,
    list_constraint_items,
)

STEP = 'archiveRouteConstraints'
ROUTE_FIELD = 'route__path'
DELETE = 'DELETE'
ROLE_NAME_VARIABLE = '{{ROLE_NAME}}'
# The pre-v2.7 template criteria the step rewrites, and the route suffix each one stands for.
ARCHIVE_WORDS = ('archiveAsset', 'archiveFile')
WORD_SUFFIX = {word: f'/{word}' for word in ARCHIVE_WORDS}
# The anchored constraint of the v2.7 database-user template, with ROLE_NAME still unset; criteriaOr is
# written with the suffixes of the words the role's items named.
ANCHORED_AND = [
    {'field': ROUTE_FIELD, 'operator': 'starts_with', 'value': '/database/'},
    {'field': ROUTE_FIELD, 'operator': 'contains', 'value': '/assets/'},
]
TEMPLATE_ANCHORED_CONSTRAINT = {
    'name': '{{ROLE_NAME}}-api-routes-delete-archive',
    'description': ('Allow archiving (soft delete) an asset and its files for {{ROLE_NAME}}: DELETE on '
                    '/database/{databaseId}/assets/{assetId}/archiveAsset and /archiveFile. The suffix criteria '
                    "match the route's own last segment, so the rule names only these two routes."),
    'objectType': API_OBJECT_TYPE,
}
# The written constraint's description for the routes its criteriaOr covers; both is the template's own.
ANCHORED_DESCRIPTIONS = {
    ('archiveAsset', 'archiveFile'): TEMPLATE_ANCHORED_CONSTRAINT['description'],
    ('archiveAsset',): ('Allow archiving (soft delete) an asset for {{ROLE_NAME}}: DELETE on '
                        '/database/{databaseId}/assets/{assetId}/archiveAsset. The suffix criterion matches the '
                        "route's own last segment, so the rule names only this route."),
    ('archiveFile',): ('Allow archiving (soft delete) an asset\'s files for {{ROLE_NAME}}: DELETE on '
                       '/database/{databaseId}/assets/{assetId}/archiveFile. The suffix criterion matches the '
                       "route's own last segment, so the rule names only this route."),
}
# <role>-api-routes-delete's description in each release before v2.7, and the one the step writes in its
# place: the same sentence without the archive grant, which the anchored constraint now carries.
_ARCHIVE_NOTE = ' Archiving an asset or a file is granted by {{ROLE_NAME}}-api-routes-delete-archive.'
_V25_DELETE = 'Allow DELETE API access for archive operations only for {{ROLE_NAME}}'
_V26_DELETE = 'Allow DELETE API access for archive operations and workflow-execution abort for {{ROLE_NAME}}'
_V27_PRERELEASE_DELETE = ('Allow DELETE API access for archive operations, database metadata removal, and '
                          'workflow-execution abort for {{ROLE_NAME}}')
DELETE_DESCRIPTIONS = {
    _V25_DELETE: ('Allow DELETE API access for subscriptions, asset links and comments for {{ROLE_NAME}}.'
                  + _ARCHIVE_NOTE),
    _V26_DELETE: ('Allow DELETE API access for subscriptions, asset links, comments and workflow-execution abort '
                  'for {{ROLE_NAME}}.' + _ARCHIVE_NOTE),
    _V27_PRERELEASE_DELETE: ('Allow DELETE API access for database metadata removal, subscriptions, asset links, '
                             'comments and workflow-execution abort for {{ROLE_NAME}}.' + _ARCHIVE_NOTE),
}
UNANCHORED_OPERATORS = ('contains', 'ends_with')
MATCH_ALL = '.*'

# Fixed namespace of the ids this step writes: the same role always gets the same constraint id.
_ID_NAMESPACE = uuid.UUID('6f1c3d7e-2b8a-4e59-9d41-a7c0e5b3f912')

OUTCOME_WOULD_ADD = 'wouldAddAnchored'
OUTCOME_ADDED = 'addedAnchored'
OUTCOME_ALREADY_ANCHORED = 'alreadyAnchored'
OUTCOME_WOULD_EXTEND = 'wouldExtendAnchored'
OUTCOME_EXTENDED = 'extendedAnchored'
OUTCOME_WOULD_NARROW = 'wouldNarrow'
OUTCOME_NARROWED = 'narrowed'
OUTCOME_WOULD_REMOVE = 'wouldRemove'
OUTCOME_REMOVED = 'removed'
OUTCOME_CHANGED = 'changedSinceRead'
OUTCOME_NOT_CHANGED = 'notChangedAnchoredFailed'
OUTCOME_FAILED = 'failed'
OUTCOME_REVIEW = 'reviewByHand'
OUTCOME_UNREADABLE = 'unreadable'
COUNTED_OUTCOMES = (OUTCOME_WOULD_ADD, OUTCOME_ADDED, OUTCOME_ALREADY_ANCHORED, OUTCOME_WOULD_EXTEND,
                    OUTCOME_EXTENDED, OUTCOME_WOULD_NARROW, OUTCOME_NARROWED, OUTCOME_WOULD_REMOVE, OUTCOME_REMOVED,
                    OUTCOME_CHANGED, OUTCOME_NOT_CHANGED, OUTCOME_FAILED, OUTCOME_REVIEW, OUTCOME_UNREADABLE)


def anchored_constraint_id(role: str) -> str:
    """The base constraint id the step writes for ``role``; the stored item adds ``#group#<role>``."""
    return str(uuid.uuid5(_ID_NAMESPACE, f'{STEP}:{role}'))


def _base_id(item: Dict) -> str:
    return _s(item, 'constraintId').split('#group#')[0].split('#user#')[0]


def _is_archive_word(criterion) -> bool:
    """A pre-v2.7 template archive criterion: route__path contains one of the two words, as a string."""
    return (isinstance(criterion, dict) and criterion.get('field') == ROUTE_FIELD
            and criterion.get('operator') == 'contains' and criterion.get('value') in ARCHIVE_WORDS)


def _names_archive_word(criterion) -> bool:
    """Any route__path criterion whose value (or one of its values) contains one of the two words."""
    if not isinstance(criterion, dict) or criterion.get('field') != ROUTE_FIELD:
        return False
    raw = criterion.get('value')
    values = raw if isinstance(raw, list) else [raw]
    return any(word in str(value) for value in values for word in ARCHIVE_WORDS)


def _unanchored(criterion, allows_delete: bool = False) -> bool:
    """A route__path criterion that does not match whole route segments: a contains or ends_with value that
    does not begin with '/', or, when the item allows DELETE, a contains value of one segment that does not
    end with '/' (such as '/comments'). A value spanning two segments ('/download/zip') or closed by '/'
    ('/assets/') counts as segment-bounded."""
    if not isinstance(criterion, dict) or criterion.get('field') != ROUTE_FIELD:
        return False
    operator = criterion.get('operator')
    if operator not in UNANCHORED_OPERATORS:
        return False
    raw = criterion.get('value')
    values = raw if isinstance(raw, list) else [raw]
    for value in values:
        text = str(value)
        if text == MATCH_ALL:
            continue  # '.*' matches every path on purpose (the seeded admin and read-only roles)
        if not text.startswith('/'):
            return True
        if allows_delete and operator == 'contains' and '/' not in text[1:]:
            return True
    return False


def _entries(item: Dict) -> Tuple[list, list]:
    groups = _json_list(item, 'groupPermissions')
    users = _json_list(item, 'userPermissions')
    if not all(isinstance(entry, dict) for entry in groups + users):
        raise UnreadableConstraint('a permission entry is not an object')
    return groups, users


def _is_delete_allow(entry: Dict) -> bool:
    return entry.get('permission') == DELETE and (entry.get('permissionType') or 'allow') == 'allow'


def _anchored_words(criteria_and: list, criteria_or: list) -> Tuple[List[str], bool]:
    """The archive words an item's criteria grant in the anchored form (empty when not that form), and
    whether its criteriaAnd is exactly the template's two criteria. Any further criteriaAnd narrows the
    grant, so such an item does not cover what the template's constraint gives. An ends_with list value is the
    OR of its members, as the authorizer reads it; any other value that is not text makes the item unreadable."""
    if not all(any(isinstance(c, dict) and all(c.get(k) == v for k, v in wanted.items()) for c in criteria_and)
               for wanted in ANCHORED_AND):
        return [], False
    suffixes = set()
    for c in criteria_or:
        if isinstance(c, dict) and c.get('field') == ROUTE_FIELD and c.get('operator') == 'ends_with':
            raw = c.get('value')
            values = raw if isinstance(raw, list) else [raw]
            if not all(isinstance(value, str) for value in values):
                raise UnreadableConstraint('an ends_with route criterion value is not a string or a list of strings')
            suffixes.update(values)
    words = [word for word in ARCHIVE_WORDS if WORD_SUFFIX[word] in suffixes]
    return words, len(criteria_and) == len(ANCHORED_AND)


def _step_written_words(item: Dict) -> List[str]:
    """The archive words of an item in the form this step writes (the template's criteriaAnd, only archive
    suffixes in criteriaOr, only the role's DELETE allows), and none for an item holding anything else."""
    role = _s(item, 'groupId')
    try:
        criteria_or = _json_list(item, 'criteriaOr')
        words, exact = _anchored_words(_json_list(item, 'criteriaAnd'), criteria_or)
        groups, users = _entries(item)
    except UnreadableConstraint:
        return []
    suffixes = set(WORD_SUFFIX.values())
    only_suffixes = all(isinstance(c, dict) and c.get('field') == ROUTE_FIELD and c.get('operator') == 'ends_with'
                        and isinstance(c.get('value'), str) and c['value'] in suffixes for c in criteria_or)
    only_role_deletes = bool(groups) and not users and all(
        _is_delete_allow(entry) and entry.get('groupId') == role for entry in groups)
    return words if exact and only_suffixes and only_role_deletes else []


class Scan:
    """The stored api constraint items, sorted into what the step rewrites and what it only reports."""

    def __init__(self, items):
        # role -> [(item, criteriaOr, words)] for the items in the template's pre-v2.7 shape
        self.wide: Dict[str, List[Tuple[Dict, list, List[str]]]] = {}
        # role -> archive words its own DELETE allow items already grant in the template's anchored form
        self.anchored: Dict[str, set] = {}
        # role -> archive words its own DELETE allow items grant in the anchored form narrowed by more criteria
        self.narrower: Dict[str, set] = {}
        # role -> the item stored under the constraint id this step writes for the role (an earlier run's)
        self.written: Dict[str, Dict] = {}
        # (item, reason) for the items the step reports and leaves as they are
        self.review: List[Tuple[Dict, str]] = []
        self.unreadable: List[Tuple[Dict, str]] = []
        for item in items:
            try:
                self._sort(item)
            except UnreadableConstraint as e:
                self.unreadable.append((item, str(e)))
        # A role whose archive grant, after the step, would rest on a narrower anchored item, or on an earlier
        # run's anchored item that has been edited since, is left as it is.
        for role in sorted(self.wide):
            words = {word for _, _, item_words in self.wide[role] for word in item_words}
            if words <= self.anchored.get(role, set()):
                continue
            if role in self.narrower:
                reason = "the role also holds an archive constraint with criteria beyond the template's"
            elif role in self.written and not _step_written_words(self.written[role]):
                reason = "the archive constraint an earlier run of this step wrote for the role has been edited"
            else:
                continue
            for item, _, _ in self.wide.pop(role):
                self.review.append((item, reason + '; its archive grant is left for review'))

    def _sort(self, item: Dict):
        role = _s(item, 'groupId')
        if role and _s(item, 'constraintId') == f'{anchored_constraint_id(role)}#group#{role}':
            self.written[role] = item
        criteria_and = _json_list(item, 'criteriaAnd')
        criteria_or = _json_list(item, 'criteriaOr')
        groups, users = _entries(item)
        allows = [entry for entry in groups + users if (entry.get('permissionType') or 'allow') == 'allow']
        if not allows:
            return  # a deny-only item: a wide deny withholds more, never grants
        allows_delete = any(_is_delete_allow(entry) for entry in allows)
        anchored, exact = _anchored_words(criteria_and, criteria_or)
        if anchored and role and any(_is_delete_allow(e) and e.get('groupId') == role for e in groups):
            (self.anchored if exact else self.narrower).setdefault(role, set()).update(anchored)
        words = [c['value'] for c in criteria_or if _is_archive_word(c)]
        decidable = (bool(words) and bool(role) and not criteria_and and not users
                     and all(_is_delete_allow(entry) for entry in groups))
        if decidable:
            rest_or = [c for c in criteria_or if not _is_archive_word(c)]
            if any(_names_archive_word(c) or _unanchored(c, allows_delete) for c in rest_or):
                self.review.append((item, 'the item holds another route criterion that does not match whole '
                                          'segments as well'))
                return
            self.wide.setdefault(role, []).append((item, criteria_or, sorted(set(words), key=ARCHIVE_WORDS.index)))
            return
        if anchored:
            return
        if words:
            self.review.append((item, _review_reason(role, criteria_and, users, groups)))
            return
        flagged = [c for c in criteria_and + criteria_or if _names_archive_word(c) or _unanchored(c, allows_delete)]
        if flagged:
            shown = ', '.join(f"{c.get('operator')} {json.dumps(c.get('value'))}" for c in flagged)
            self.review.append((item, f'route criteria that do not match whole route segments: {shown}'))


def _review_reason(role: str, criteria_and: list, users: list, groups: list) -> str:
    if not role:
        return 'a user-level grant'
    if criteria_and:
        return 'the item has criteriaAnd as well'
    if users:
        return 'the item also grants users'
    actions = sorted({f"{e.get('permission')} {e.get('permissionType') or 'allow'}" for e in groups
                      if not _is_delete_allow(e)})
    return f"the item grants more than DELETE: {', '.join(actions)}"


def build_anchored_item(role: str, words: List[str], now: str) -> Dict:
    """The stored (denormalized, wire-format) item of the v2.7 template's archive constraint for ``role``,
    shaped as the template import writes it, with the suffixes of ``words``."""
    base_id = anchored_constraint_id(role)
    template = TEMPLATE_ANCHORED_CONSTRAINT
    permissions = [{
        'id': str(uuid.uuid5(_ID_NAMESPACE, f'{STEP}:{role}:{DELETE}')),
        'groupId': role,
        'permission': DELETE,
        'permissionType': 'allow',
    }]
    criteria_or = [{'field': ROUTE_FIELD, 'operator': 'ends_with', 'value': WORD_SUFFIX[word]} for word in words]
    return {
        'constraintId': {'S': f'{base_id}#group#{role}'},
        'groupId': {'S': role},
        'name': {'S': template['name'].replace(ROLE_NAME_VARIABLE, role)},
        'description': {'S': ANCHORED_DESCRIPTIONS[tuple(words)].replace(ROLE_NAME_VARIABLE, role)},
        'objectType': {'S': template['objectType']},
        'criteriaAnd': {'S': json.dumps(ANCHORED_AND)},
        'criteriaOr': {'S': json.dumps(criteria_or)},
        'groupPermissions': {'S': json.dumps(permissions)},
        'userPermissions': {'S': json.dumps([])},
        'dateCreated': {'S': now},
        'dateModified': {'S': now},
        'createdBy': {'S': SYSTEM_USER},
        'modifiedBy': {'S': SYSTEM_USER},
    }


def report_path(output_dir: str, dry_run: bool, started: datetime) -> str:
    """One report per run, named by its mode and start time (UTC), so a later run keeps earlier lines."""
    mode = 'dry-run' if dry_run else 'execute'
    return os.path.join(output_dir, f"{STEP}-{mode}-report-{started.strftime('%Y%m%dT%H%M%SZ')}.jsonl")


def _code(error: ClientError) -> str:
    return error.response.get('Error', {}).get('Code', '')


def _narrow(dynamodb_client, table: str, item: Dict, criteria_or: list, role: str, dry_run: bool,
            stamp: str, line: Dict) -> str:
    """Remove the two criteria from one item (or delete it when nothing is left); returns the outcome."""
    remaining = [c for c in criteria_or if not _is_archive_word(c)]
    line['removed'] = [c for c in criteria_or if _is_archive_word(c)]
    line['remainingCriteriaOr'] = len(remaining)
    key = {'constraintId': item['constraintId']}
    read = item.get('criteriaOr', {'S': '[]'})
    if not remaining:
        if dry_run:
            return OUTCOME_WOULD_REMOVE
        try:
            dynamodb_client.delete_item(TableName=table, Key=key, ConditionExpression='criteriaOr = :read',
                                        ExpressionAttributeValues={':read': read})
            return OUTCOME_REMOVED
        except ClientError as e:
            return _write_failure(e, line)
    if dry_run:
        return OUTCOME_WOULD_NARROW
    values = {':read': read, ':new': {'S': json.dumps(remaining)}, ':now': {'S': stamp},
              ':by': {'S': SYSTEM_USER}}
    update = 'SET criteriaOr = :new, dateModified = :now, modifiedBy = :by'
    for earlier, replacement in DELETE_DESCRIPTIONS.items():
        if _s(item, 'description') == earlier.replace(ROLE_NAME_VARIABLE, role):
            update += ', description = :description'
            values[':description'] = {'S': replacement.replace(ROLE_NAME_VARIABLE, role)}
            break
    try:
        dynamodb_client.update_item(TableName=table, Key=key, UpdateExpression=update,
                                    ConditionExpression='criteriaOr = :read', ExpressionAttributeValues=values)
        return OUTCOME_NARROWED
    except ClientError as e:
        return _write_failure(e, line)


def _add_anchored(dynamodb_client, table: str, role: str, missing: List[str], dry_run: bool, stamp: str,
                  line: Dict) -> str:
    """Write the anchored constraint for ``role`` with the suffixes of ``missing``; returns the outcome. An
    item stored under its id after the read is not one the step has checked, so it counts as changed."""
    item = build_anchored_item(role, missing, stamp)
    line['constraintId'] = item['constraintId']['S']
    if dry_run:
        return OUTCOME_WOULD_ADD
    try:
        dynamodb_client.put_item(TableName=table, Item=item, ConditionExpression='attribute_not_exists(constraintId)')
        return OUTCOME_ADDED
    except ClientError as e:
        return _write_failure(e, line)


def _extend_anchored(dynamodb_client, table: str, item: Dict, role: str, missing: List[str], dry_run: bool,
                     stamp: str, line: Dict) -> str:
    """Add the suffixes of ``missing`` to the anchored constraint an earlier run wrote for ``role``, so the role
    keeps one archive constraint for every archive route it held; returns the outcome."""
    covered = _step_written_words(item)
    words = [word for word in ARCHIVE_WORDS if word in covered or word in missing]
    line['constraintId'] = _s(item, 'constraintId')
    if dry_run:
        return OUTCOME_WOULD_EXTEND
    criteria_or = [{'field': ROUTE_FIELD, 'operator': 'ends_with', 'value': WORD_SUFFIX[word]} for word in words]
    values = {':new': {'S': json.dumps(criteria_or)}, ':now': {'S': stamp}, ':by': {'S': SYSTEM_USER}}
    update = 'SET criteriaOr = :new, dateModified = :now, modifiedBy = :by'
    if _s(item, 'description') == ANCHORED_DESCRIPTIONS[tuple(covered)].replace(ROLE_NAME_VARIABLE, role):
        update += ', description = :description'
        values[':description'] = {'S': ANCHORED_DESCRIPTIONS[tuple(words)].replace(ROLE_NAME_VARIABLE, role)}
    # Conditional on every attribute the decision read, so an edit made since leaves the item as it is.
    conditions = []
    for attribute, placeholder in (('criteriaOr', ':read'), ('criteriaAnd', ':readAnd'),
                                   ('groupPermissions', ':readGroups'), ('userPermissions', ':readUsers')):
        if attribute in item:
            conditions.append(f'{attribute} = {placeholder}')
            values[placeholder] = item[attribute]
        else:
            conditions.append(f'attribute_not_exists({attribute})')
    try:
        dynamodb_client.update_item(TableName=table, Key={'constraintId': item['constraintId']},
                                    UpdateExpression=update, ConditionExpression=' AND '.join(conditions),
                                    ExpressionAttributeValues=values)
        return OUTCOME_EXTENDED
    except ClientError as e:
        return _write_failure(e, line)


def _write_failure(error: ClientError, line: Dict) -> str:
    code = _code(error)
    if code == 'ConditionalCheckFailedException':
        return OUTCOME_CHANGED
    line['error'] = code or str(error)
    return OUTCOME_FAILED


def run_archive_route_constraints(dynamodb_client, constraints_table: str, dry_run: bool, output_dir: str,
                                  log: Optional[Callable[[str], None]] = None,
                                  now: Optional[datetime] = None) -> Dict:
    """Run the step. Returns the counts and the report path; writes nothing under ``dry_run``."""
    log = log or (lambda message: None)
    started = now or datetime.now(timezone.utc)
    stamp = started.isoformat()
    mode = 'dry-run' if dry_run else 'execute'

    os.makedirs(output_dir, exist_ok=True)
    path = report_path(output_dir, dry_run, started)
    log(f"  Report: {path}")
    counts = {key: 0 for key in ('rolesWithEarlierForm',) + COUNTED_OUTCOMES}
    # Appended, so two runs started in the same second keep each other's lines. Each line is written as it
    # is decided, so a run that stops on an error keeps what it did.
    with open(path, 'a', encoding='utf-8') as report:
        def record(line: Dict, outcome: str):
            line['outcome'] = outcome
            counts[outcome] += 1
            report.write(json.dumps(line, sort_keys=True) + '\n')
            report.flush()

        _apply(dynamodb_client, constraints_table, dry_run, mode, stamp, log, counts, record)
    return {'counts': counts, 'report': path}


def _apply(dynamodb_client, constraints_table: str, dry_run: bool, mode: str, stamp: str,
           log: Callable[[str], None], counts: Dict[str, int], record: Callable[[Dict, str], None]):
    """Scan the table, then move each decidable role's archive grant and report the rest, line by line."""
    found = Scan(list(list_constraint_items(dynamodb_client, constraints_table, API_OBJECT_TYPE)))
    for role in sorted(found.wide):
        counts['rolesWithEarlierForm'] += 1
        entries = found.wide[role]
        words = [word for word in ARCHIVE_WORDS if any(word in item_words for _, _, item_words in entries)]
        line = {'step': STEP, 'mode': mode, 'kind': 'anchoredConstraint', 'role': role, 'words': words}
        missing = [word for word in words if word not in found.anchored.get(role, set())]
        if not missing:
            anchored = OUTCOME_ALREADY_ANCHORED
        else:
            line['suffixes'] = [WORD_SUFFIX[word] for word in missing]
            if role in found.written:
                anchored = _extend_anchored(dynamodb_client, constraints_table, found.written[role], role, missing,
                                            dry_run, stamp, line)
            else:
                anchored = _add_anchored(dynamodb_client, constraints_table, role, missing, dry_run, stamp, line)
        record(line, anchored)
        log(f"  {role}: {anchored}")
        for item, criteria_or, item_words in entries:
            item_line = {'step': STEP, 'mode': mode, 'kind': 'earlierForm', 'role': role,
                         'constraintId': _s(item, 'constraintId'), 'name': _s(item, 'name'), 'words': item_words}
            if anchored in (OUTCOME_FAILED, OUTCOME_CHANGED):
                # The archive grant is moved, never dropped: without the anchored constraint the item stays.
                outcome = OUTCOME_NOT_CHANGED
            else:
                outcome = _narrow(dynamodb_client, constraints_table, item, criteria_or, role, dry_run, stamp,
                                  item_line)
            record(item_line, outcome)
            log(f"    {_s(item, 'name') or _base_id(item)}: {outcome}")

    for kind, outcome, entries in (('review', OUTCOME_REVIEW, found.review),
                                   ('unreadable', OUTCOME_UNREADABLE, found.unreadable)):
        for item, reason in entries:
            line = {'step': STEP, 'mode': mode, 'kind': kind, 'constraintId': _s(item, 'constraintId'),
                    'name': _s(item, 'name'), 'reason': reason}
            if _s(item, 'groupId'):
                line['role'] = _s(item, 'groupId')
            if _s(item, 'userId'):
                line['user'] = _s(item, 'userId')
            record(line, outcome)
            log(f"  {line.get('role') or line.get('user') or '-'} {line['name']}: {outcome} ({reason})")


def summary_lines(result: Dict, dry_run: bool) -> List[str]:
    """The step's closing summary, one count per line."""
    counts = result['counts']
    added, extended, narrowed, removed = (
        (OUTCOME_WOULD_ADD, OUTCOME_WOULD_EXTEND, OUTCOME_WOULD_NARROW, OUTCOME_WOULD_REMOVE) if dry_run
        else (OUTCOME_ADDED, OUTCOME_EXTENDED, OUTCOME_NARROWED, OUTCOME_REMOVED))
    rows = [
        ('Roles holding the pre-v2.7 archive criteria', counts['rolesWithEarlierForm']),
        (f'  anchored archive constraint {"to add" if dry_run else "added"} ({added})', counts[added]),
        (f'  already holding one ({OUTCOME_ALREADY_ANCHORED})', counts[OUTCOME_ALREADY_ANCHORED]),
        (f'  written by an earlier run, {"to extend" if dry_run else "extended"} ({extended})', counts[extended]),
        (f'Items {"to narrow" if dry_run else "narrowed"} ({narrowed})', counts[narrowed]),
        (f'Items {"to delete" if dry_run else "deleted"}, no criterion left ({removed})', counts[removed]),
        (f'Items changed since read, left as they are ({OUTCOME_CHANGED})', counts[OUTCOME_CHANGED]),
        (f'Items left as they are, anchored write failed ({OUTCOME_NOT_CHANGED})', counts[OUTCOME_NOT_CHANGED]),
        (f'Writes failed ({OUTCOME_FAILED})', counts[OUTCOME_FAILED]),
        (f'Items to review by hand ({OUTCOME_REVIEW})', counts[OUTCOME_REVIEW]),
        (f'Items unreadable ({OUTCOME_UNREADABLE})', counts[OUTCOME_UNREADABLE]),
    ]
    width = max(len(label) for label, _ in rows)
    return [f"{label}:{' ' * (width - len(label))} {value}" for label, value in rows] + [
        f"Report: {result['report']}"]


def exit_status(result: Dict) -> int:
    """Non-zero when a write failed or an item was left because of one; a reported item is for review."""
    counts = result['counts']
    return 1 if counts[OUTCOME_FAILED] or counts[OUTCOME_NOT_CHANGED] else 0
