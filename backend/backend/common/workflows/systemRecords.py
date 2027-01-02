# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Pure rules for system (deployment-owned) pipeline and workflow records.

A pipeline or workflow row carrying ``isSystem: true`` was registered from a ``vamsSchema`` bundle by
the deployment's import custom resource, which owns it: through the API the record may be switched on
and off and the content of its templates may be edited, and every other change is refused with a 400
carrying one of the messages below. The import custom resource is exempt — it re-asserts the bundle on
every deploy — and identifies itself with a marker on its ``lambdaCrossCall`` envelope. An API Gateway
request cannot carry that envelope: the proxy integration builds the event itself and confines caller
data to the body, headers, path and query parameters.

This module has NO AWS or environment dependency so it imports and unit-tests in isolation, like the
other ``common.workflows`` record helpers.
"""

from typing import Optional

from common.workflows.workflowRecords import build_file_upload_trigger_config
from common.constants import SYSTEM_USER_ID

# The marker the import custom resource adds to its cross-call envelope:
# {"lambdaCrossCall": {"userName": "SYSTEM_USER", "source": IMPORT_SOURCE_MARKER}}.
IMPORT_SOURCE_MARKER = "vamsSchemaImport"

# The identity the importer runs as. The marker is trusted only together with it.
_IMPORT_USER_NAME = SYSTEM_USER_ID

# Refusal messages. Every refusal is a 400 with an explicit body: the CLI and the MCP server surface
# a 400 message verbatim and discard the body of a 403. A PUT refusal names the field it refuses: the
# two READONLY templates are filled in by system_pipeline_update_refusal / system_workflow_update_refusal.
SYSTEM_PIPELINE_READONLY_MESSAGE = (
    'System pipelines are read-only except "enabled"; "{field}" cannot be changed.')
SYSTEM_WORKFLOW_READONLY_MESSAGE = (
    'System workflows are read-only except "enabled"; "{field}" cannot be changed.')
SYSTEM_PIPELINE_ARCHIVE_MESSAGE = (
    "System pipelines cannot be archived or restored through the API; the deployment owns them.")
SYSTEM_WORKFLOW_ARCHIVE_MESSAGE = (
    "System workflows cannot be archived or restored through the API; the deployment owns them.")
SYSTEM_TEMPLATE_LOCKED_MESSAGE = "Templates of system pipelines cannot be added or deleted."
SYSTEM_TRIGGER_LOCKED_MESSAGE = "Triggers of system workflows cannot be added or deleted."
# A compliance pipeline rule that names a system workflow or pipeline: refused when a schema is saved,
# and recorded as the rule's error result when a schema stored before the refusal is evaluated.
SYSTEM_RECORD_PIPELINE_RULE_MESSAGE = (
    "A pipeline rule cannot use a system pipeline. To require the generated metadata, add a metadata "
    "rule on its genai_* fields.")

# The one field a PUT may change on a system pipeline or workflow.
SYSTEM_UPDATE_ALLOWED_FIELDS = frozenset({"enabled"})

# A system pipeline's template: the fields an API caller may change, and the fields that must equal
# the stored value when supplied (the web form sends the whole template body on every save).
TEMPLATE_UNLOCKED_FIELDS = frozenset({"configBody", "tagSchema", "webFormJson"})
TEMPLATE_LOCKED_FIELDS = ("templateName", "description", "configFormat", "allowCustomEdit",
                          "inputInstructions", "overrides", "isDefault")
# What a stored template row reads as for a field it omits (pipelineRecords.build_template_record).
_TEMPLATE_STORED_DEFAULTS = {
    "templateName": "", "description": "", "configFormat": "json", "allowCustomEdit": False,
    "inputInstructions": "", "overrides": {}, "isDefault": False,
}

# A system workflow's trigger: the locked fields. `enabled` is free.
# `excludeAssetCapabilities` is deploy-owned like the rest: an add-on contributes it to the shipped
# triggers while its feature is on (the importer, which is exempt from this lock, re-asserts it each
# deploy), and no API caller edits it.
TRIGGER_LOCKED_FIELDS = ("inputFileFilters", "defaultTemplateIds", "excludeAssetCapabilities")
# The locked trigger fields whose value is a list rather than a mapping.
_TRIGGER_LIST_FIELDS = frozenset({"excludeAssetCapabilities"})


def is_system_record(record) -> bool:
    """Whether a stored pipeline or workflow row is a system record (`isSystem` set by the import)."""
    return isinstance(record, dict) and bool(record.get("isSystem", False))


def workflow_pipeline_keys(workflow) -> list:
    """`(pipelineDatabaseId, pipelineId)` of every pipeline a workflow row runs, in step order (a step
    without its own database runs a pipeline of the workflow's)."""
    if not isinstance(workflow, dict):
        return []
    return [(step.get("pipelineDatabaseId") or workflow.get("databaseId", ""), step.get("pipelineId", ""))
            for step in workflow.get("specifiedPipelines", []) or [] if isinstance(step, dict)]


def names_system_record(workflow, pipelines) -> bool:
    """Whether a compliance pipeline rule uses a system record: its workflow row, or any of the
    pipeline rows given (the rule's own pipeline and the workflow's steps), is a system record. A row
    that was not found (None) is not one."""
    return is_system_record(workflow) or any(is_system_record(pipeline) for pipeline in pipelines)


def is_schema_import_call(event) -> bool:
    """True only for the import custom resource's own cross-call: the reserved system identity AND
    the importer's source marker. Every other caller — an API request, which cannot carry a top-level
    lambdaCrossCall key, or another SYSTEM_USER cross-caller — is not exempt."""
    if not isinstance(event, dict):
        return False
    cross_call = event.get("lambdaCrossCall")
    if not isinstance(cross_call, dict):
        return False
    return (cross_call.get("userName") == _IMPORT_USER_NAME
            and cross_call.get("source") == IMPORT_SOURCE_MARKER)


def import_call_is_system(body, import_call: bool, absent=False):
    """The isSystem value a create or update stores from a request `body`.

    Only the importer's marked cross-call may set the flag, and only a JSON boolean counts: a string
    such as "true" or "false" is not a boolean and is ignored rather than read for its truthiness.
    Returns `absent` when the caller is not the importer, the key is missing, or its value is not a
    boolean (create passes False, update passes None for "leave the stored flag alone")."""
    if not import_call or not isinstance(body, dict):
        return absent
    value = body.get("isSystem")
    return value if isinstance(value, bool) else absent


def system_update_allowed_fields(raw_body: dict, allowed: set) -> Optional[str]:
    """The first supplied field (sorted) that a system record's PUT may not change, or None when every
    supplied field is allowed. A key whose value is None is not supplied.

    The rule is key-based: a field other than `enabled` is refused even when its value equals the
    stored one. The pipeline and workflow clients send only the fields that change, and comparing the
    stored execution config or step list with a request's form would need the service's own
    normalisation; templates and triggers, which the web editor re-sends whole, compare values."""
    supplied = sorted(key for key, value in (raw_body or {}).items() if value is not None)
    for field in supplied:
        if field not in allowed:
            return field
    return None


def system_pipeline_update_refusal(field: str) -> str:
    """The 400 body for a PUT on a system pipeline that supplies `field`. Clearing or setting
    `archived` is the archive/restore action and is refused with that message."""
    if field == "archived":
        return SYSTEM_PIPELINE_ARCHIVE_MESSAGE
    return SYSTEM_PIPELINE_READONLY_MESSAGE.format(field=field)


def system_workflow_update_refusal(field: str) -> str:
    """The 400 body for a PUT on a system workflow that supplies `field`. Clearing or setting
    `archived` is the archive/restore action and is refused with that message."""
    if field == "archived":
        return SYSTEM_WORKFLOW_ARCHIVE_MESSAGE
    return SYSTEM_WORKFLOW_READONLY_MESSAGE.format(field=field)


def _same_template_value(field, supplied, stored):
    if field in ("allowCustomEdit", "isDefault"):
        return bool(supplied) == bool(stored)
    if field == "overrides":
        return dict(supplied or {}) == dict(stored or {})
    return supplied == stored


def template_locked_field_changed(raw_body, stored, unlocked=TEMPLATE_UNLOCKED_FIELDS) -> Optional[str]:
    """The first locked template field the request would change, or None.

    Value-based: a supplied field equal to the stored value is not a change, because the web form
    sends the whole template body on every save; a field that is absent or None is not supplied. Only
    TEMPLATE_LOCKED_FIELDS are compared, and `unlocked` names the fields that may change."""
    body = raw_body or {}
    row = stored or {}
    for field in TEMPLATE_LOCKED_FIELDS:
        if field in unlocked or field not in body or body[field] is None:
            continue
        current = row.get(field)
        if current is None:
            current = _TEMPLATE_STORED_DEFAULTS[field]
        if not _same_template_value(field, body[field], current):
            return field
    return None


def system_template_locked_field_message(field: str) -> str:
    """The 400 body for a template PUT that changes a locked field of a system pipeline's template."""
    return ('Templates of system pipelines are read-only except "configBody", "tagSchema" and '
            f'"webFormJson"; "{field}" differs from the stored value.')


def _pattern_list(value):
    if isinstance(value, list):
        return sorted(str(pattern) for pattern in value)
    return [str(value)] if value else []


def _normalized_trigger_config(input_file_filters, default_template_ids, exclude_asset_capabilities=None):
    """The comparable form of a trigger's locked fields: the shape build_file_upload_trigger_config
    stores, with a missing allow/exclude read as empty and the pattern lists order-insensitive. An
    absent and an empty exclusion list compare equal, as they store the same."""
    config = build_file_upload_trigger_config(
        input_file_filters=dict(input_file_filters or {}) or None,
        default_template_ids=dict(default_template_ids or {}) or None,
        exclude_asset_capabilities=exclude_asset_capabilities)
    filters = config["inputFileFilters"]
    return {
        "inputFileFilters": {
            "allow": _pattern_list(filters.get("allow")),
            "exclude": _pattern_list(filters.get("exclude")),
        },
        "defaultTemplateIds": dict(config["defaultTemplateIds"]),
        "excludeAssetCapabilities": sorted(str(i) for i in config.get("excludeAssetCapabilities", [])),
    }


def trigger_locked_field_changed(raw_body, stored_config) -> Optional[str]:
    """The first locked trigger field a PUT would change on a system workflow's trigger, or None.

    Reads the RAW request body: the request model defaults an absent field to an empty mapping, and an
    absent field here means "keep the stored value", not "blank it". A supplied field is compared with
    the stored triggerConfig after both are normalised the way the store writes them, so a client that
    re-sends the stored trigger with only `enabled` flipped compares equal. A supplied value of the wrong
    type (not a mapping, or for a list field not a list) is a change (the request model rejects it as
    well)."""
    body = raw_body or {}
    stored = stored_config or {}
    supplied = {}
    for field in TRIGGER_LOCKED_FIELDS:
        value = body.get(field)
        expected_type = list if field in _TRIGGER_LIST_FIELDS else dict
        if value is None:
            supplied[field] = stored.get(field)
        elif not isinstance(value, expected_type):
            return field
        else:
            supplied[field] = value
    before = _normalized_trigger_config(stored.get("inputFileFilters"), stored.get("defaultTemplateIds"),
                                        stored.get("excludeAssetCapabilities"))
    after = _normalized_trigger_config(supplied["inputFileFilters"], supplied["defaultTemplateIds"],
                                       supplied["excludeAssetCapabilities"])
    for field in TRIGGER_LOCKED_FIELDS:
        if before[field] != after[field]:
            return field
    return None


def system_trigger_locked_field_message(field: str) -> str:
    """The 400 body for a trigger PUT that changes a locked field of a system workflow's trigger."""
    return (f'Triggers of system workflows are read-only except "enabled"; "{field}" differs from '
            'the stored trigger.')
