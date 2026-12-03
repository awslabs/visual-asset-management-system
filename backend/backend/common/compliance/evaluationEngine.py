#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Compliance evaluation engine: pure rule logic for vams-rules-v1 schemas.

Every function here is a pure function over data the caller has already fetched (schema
bodies, asset, file, file-attribute and asset-link metadata, metadata schemas, asset links,
pipeline measurements, the asset row, the asset's current files and the file versions its asset
versions record). DynamoDB / S3 / Lambda access lives in
`handlers/compliance/complianceEvaluationStore.py`, which calls into this module.
"""

import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Set, Tuple

from common.compliance import listing
from common.logRedaction import redact_log_text
from common.metadataSchemaValidation import extract_file_extension
from customLogging.logger import safeLogger
from models.compliance import (
    ASSET_ATTRIBUTE_TAGS,
    METADATA_FILE_SCOPES,
    AssetAttributesRule,
    ComplianceRule,
    EnforcementLevel,
    EvaluationVerdict,
    FileStructureRule,
    MetadataCheck,
    MetadataRule,
    MetadataScope,
    PipelineRule,
    RelationshipCheck,
    RelationshipRule,
    RuleResult,
    RULE_STATUS_ERROR,
    RULE_STATUS_EVALUATED,
    RULE_TYPE_MODELS,
    RESERVED_RULE_NAME_PREFIX,
    Tolerance,
    ToleranceOperator,
    VersionCoverageRule,
    determine_verdict as verdict_of_results,
    resolve_schema_inheritance,
)

logger = safeLogger()

VAMS_RULES_V1 = "vams-rules-v1"
# The `schemaFormat` the schema listing reports for a stored body that does not declare
# vams-rules-v1 (a JSON-Schema row from before the format existed). Such a schema cannot be
# evaluated, updated or bound; it can only be inspected and deleted.
SCHEMA_FORMAT_LEGACY = "legacy"

TOOLING_FAILURES_APPLY_ENFORCEMENT = False
"""Whether a `status: error` rule result counts against the asset.

A pipeline rule errors — rather than fails — when the tooling could not evaluate it: its input
selection is not accepted by the workflow, did not match exactly one file or names a file the asset
does not have, or its workflow execution could not be started. These are schema-author or platform
mistakes, not properties of the asset.

    False (default): errored results are left out of `determine_verdict` and `violations`; an
        evaluation whose every rule errored has verdict `error` and leaves the asset state unchanged.
    True: an errored result is treated as a failed rule and its enforcement applies (a `quarantine`
        rule that cannot run quarantines the asset).

The switch is read at call time, so flipping this one line changes the behaviour everywhere.

A workflow execution that ran and ended other than SUCCEEDED (FAILED, ABORTED, TIMED_OUT) is not a
tooling failure in this sense: the rule was evaluated and the execution's outcome is its result, so
`evaluate_pipeline_rules` records it as `status: evaluated`, failed, and its enforcement applies
whatever this switch says. An asset whose pipeline cannot complete on it does not pass the rule.
"""

# Compliance states stored on the asset-state table.
STATE_COMPLIANT = "compliant"
STATE_NON_COMPLIANT = "non_compliant"
STATE_QUARANTINED = "quarantined"
STATE_PENDING_EVALUATION = "pending_evaluation"
STATE_UNKNOWN = "unknown"
# An asset whose latest evaluation failed while a quarantine exception is active: released, never
# quarantined, with the violations kept on the evaluation row.
STATE_EXCEPTION = "exception"
# Never stored: the state the asset-state read reports for an archived asset, which is not evaluated
# while it is archived. Its record keeps its stored state, which applies again once it is unarchived.
STATE_ARCHIVED = "archived"

# Asset-state attributes a quarantine exception writes. `exceptionSchemaName` /
# `exceptionSchemaVersion` scope the exception to the schema name and `internalVersion` it was
# granted against; an evaluation against any other schema or version supersedes it.
EXCEPTION_GRANTED_FIELD = "exceptionGranted"
EXCEPTION_SCHEMA_NAME_FIELD = "exceptionSchemaName"
EXCEPTION_SCHEMA_VERSION_FIELD = "exceptionSchemaVersion"
EXCEPTION_FIELDS = (
    EXCEPTION_GRANTED_FIELD,
    "exceptionReason",
    "exceptionGrantedBy",
    "exceptionGrantedAt",
    EXCEPTION_SCHEMA_NAME_FIELD,
    EXCEPTION_SCHEMA_VERSION_FIELD,
)

# The human decision on a quarantined asset that an evaluation begun before it does not undo
# (D159): a release (`released`) or an exception grant (`exceptionGranted`), and when it was made.
# Written by the release and grant routes; removed by an exception revoke (the asset returns to its
# verdicts) and by the write of an evaluation begun after it that applies its outcome. While it is
# on the record, an evaluation that began (`evaluatedAt`) before `manualDecisionAt` records its
# outcome on its own row, the record's evaluation pointers and the audit trail, and leaves the
# state, the quarantine fields and the exception fields as the decision left them.
MANUAL_DECISION_FIELD = "manualDecision"
MANUAL_DECISION_AT_FIELD = "manualDecisionAt"
MANUAL_DECISION_FIELDS = (MANUAL_DECISION_FIELD, MANUAL_DECISION_AT_FIELD)
MANUAL_DECISION_RELEASED = "released"
MANUAL_DECISION_EXCEPTION_GRANTED = "exceptionGranted"
# The human decisions recorded on the compliance record (`MANUAL_DECISION_FIELD`).
MANUAL_DECISIONS = (MANUAL_DECISION_RELEASED, MANUAL_DECISION_EXCEPTION_GRANTED)
# An evaluation outranked by a binding change made after it began (`began_before_binding_change`),
# and one whose outcome could not be written to the record before its claim was undone.
NOT_APPLIED_BINDING_CHANGED = "bindingChanged"
NOT_APPLIED_NOT_RECORDED = "notRecorded"
# The evaluation-row `notApplied` values with their `notAppliedMessage`: the decision that outranked
# the evaluation's outcome (a `MANUAL_DECISIONS` value), a binding change, or a write that failed.
NOT_APPLIED_MESSAGES = {
    MANUAL_DECISION_RELEASED: "Not applied: the asset was released after this evaluation began",
    MANUAL_DECISION_EXCEPTION_GRANTED: (
        "Not applied: an exception was granted after this evaluation began"),
    NOT_APPLIED_BINDING_CHANGED: (
        "Not applied: the asset's compliance schema binding changed after this evaluation began"),
    NOT_APPLIED_NOT_RECORDED: "Not applied: the outcome could not be written to the asset",
}

# Evaluation record statuses.
EVALUATION_STATUS_COMPLETED = "completed"
EVALUATION_STATUS_PENDING_PIPELINE = "pending_pipeline"
EVALUATION_STATUS_ERROR = "error"
EVALUATION_STATUS_FAILED = "failed"

# The measurement file a pipeline writes under its execution's results output prefix.
COMPLIANCE_OUTPUT_FILE_NAME = "compliance-output.json"

# Bound on a failed pipeline rule's `executionFailureReason`, in characters.
MAX_EXECUTION_FAILURE_REASON_LENGTH = 1000

# The asset-state attribute holding, while the asset is quarantined, the failure reasons of the
# failed pipeline rules' executions (`quarantine_execution_failures`).
QUARANTINE_EXECUTION_FAILURES_FIELD = "quarantineExecutionFailures"

# The asset-state attribute holding when the asset's current quarantine started
# (`quarantined_at_fields`): set by the write that quarantines it, kept while it stays quarantined
# (a re-evaluation that quarantines it again, a binding change that keeps the quarantine), null on
# any other state. `updatedAt` moves with every write to the record.
QUARANTINED_AT_FIELD = "quarantinedAt"

# Bound on the schema `extends` chain, so a self-referencing schema cannot recurse forever.
MAX_SCHEMA_INHERITANCE_DEPTH = 10

# Asset-link directions on the relationship-check `direction` field.
LINK_DIRECTION_PARENTS = "parents"
LINK_DIRECTION_CHILDREN = "children"
LINK_DIRECTION_RELATED = "related"

_VERDICT_TO_STATE = {
    EvaluationVerdict.compliant: STATE_COMPLIANT,
    EvaluationVerdict.non_compliant: STATE_NON_COMPLIANT,
    EvaluationVerdict.quarantined: STATE_QUARANTINED,
    EvaluationVerdict.pending_pipeline: STATE_PENDING_EVALUATION,
    EvaluationVerdict.error: STATE_UNKNOWN,
}

_METADATA_TYPE_MAP = {
    "STRING": str,
    "NUMBER": (int, float),
    "BOOLEAN": bool,
}


# --- Schema body helpers ---


def parse_schema_body(raw: Any) -> Optional[Dict[str, Any]]:
    """A stored schema body (JSON string or dict) as a dict; None when it is not parseable."""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def is_vams_rules_schema(schema_body: Optional[Dict[str, Any]]) -> bool:
    """True when the body declares the vams-rules-v1 format."""
    return bool(schema_body) and schema_body.get("schemaFormat") == VAMS_RULES_V1


def schema_format(schema_body: Any) -> str:
    """The format a stored schema body is in: `vams-rules-v1` when it declares that format,
    `SCHEMA_FORMAT_LEGACY` for anything else (a JSON-Schema body, an unparseable one)."""
    return VAMS_RULES_V1 if is_vams_rules_schema(parse_schema_body(schema_body)) else SCHEMA_FORMAT_LEGACY


# The `status: error` results of the rules an evaluation could not read (`unreadable_rule_results`):
# a rule that does not parse, and the rules of a parent `extends` names that was not found. The
# messages name no schema and no rule content.
UNREADABLE_RULE_MESSAGE = "The rule definition could not be read"
# Under the reserved prefix, so no rule of the schema can carry the same name.
UNRESOLVED_PARENT_RULE_NAME = f"{RESERVED_RULE_NAME_PREFIX}extends"
UNRESOLVED_PARENT_MESSAGE = ("The parent schema was not found as a vams-rules-v1 schema, or the "
                             "inheritance chain is too deep; its rules were not evaluated")
# An evaluation whose schema has a rule it could not read, or a parent it could not resolve,
# reaches no verdict whatever the other rules say (`TOOLING_FAILURES_APPLY_ENFORCEMENT` either
# way): its pipeline rules are not launched, and the asset's state is left as it is.
UNREADABLE_SCHEMA_MESSAGE = ("The schema has a rule that could not be read, or a parent schema "
                             "that was not found; no verdict was reached")
PIPELINE_RULE_NOT_RUN_MESSAGE = ("Pipeline rule not run: the schema has a rule that could not be "
                                 "read, or a parent schema that was not found")
# A dry run (an evaluation against a schema other than the asset's bound one) launches no workflow.
DRY_RUN_PIPELINE_RULE_MESSAGE = "Pipeline rules do not run in a dry run"


def pipeline_rules_not_run(pipeline_rules: Dict[str, Any], message: str) -> List[RuleResult]:
    """One `status: error` result per pipeline rule that is not launched, with `message`."""
    return [_tooling_error(name, _enum_value(rule.ruleType), _enum_value(rule.enforcement), message)
            for name, rule in (pipeline_rules or {}).items()]


def _enum_value(value: Any) -> str:
    return value.value if isinstance(value, Enum) else str(value)


def resolve_rules(
    schema_body: Dict[str, Any],
    load_parent: Callable[[str], Optional[Dict[str, Any]]],
    depth: int = 0,
    unresolved: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Merged rule dicts for a schema body, following its `extends` chain.

    `load_parent(schema_name)` returns a parent's schema body (or None). A missing parent, a
    non-vams-rules parent, or a chain deeper than MAX_SCHEMA_INHERITANCE_DEPTH stops the walk
    and the child's own rules are used from that point; the parent's name is then appended to
    `unresolved` when one is given, so the evaluation records that rules were left out.
    """
    parent_name = schema_body.get("extends")
    if not parent_name:
        return schema_body.get("rules", {}) or {}
    if depth >= MAX_SCHEMA_INHERITANCE_DEPTH:
        logger.warning("Schema inheritance chain exceeds the depth bound; using child rules only")
        if unresolved is not None:
            unresolved.append(parent_name)
        return schema_body.get("rules", {}) or {}

    parent_body = load_parent(parent_name)
    if parent_body is None or not is_vams_rules_schema(parent_body):
        logger.warning("Parent schema not found or not vams-rules-v1; using child rules only")
        if unresolved is not None:
            unresolved.append(parent_name)
        return schema_body.get("rules", {}) or {}

    parent_rules = resolve_rules(parent_body, load_parent, depth + 1, unresolved)
    return resolve_schema_inheritance(schema_body, {"rules": parent_rules})


def parse_resolved_rules(rules: Dict[str, Any]) -> Dict[str, ComplianceRule]:
    """Typed rule models for raw rule dicts; a rule that fails to parse is logged and skipped
    (`unreadable_rule_results` records it for the evaluation)."""
    parsed: Dict[str, ComplianceRule] = {}
    for rule_name, rule_def in (rules or {}).items():
        model = RULE_TYPE_MODELS.get(rule_def.get("ruleType")) if isinstance(rule_def, dict) else None
        if model is None:
            logger.warning(f"Unknown rule type in rule '{rule_name}'")
            continue
        try:
            parsed[rule_name] = model(**rule_def)
        except (ValueError, TypeError) as e:
            logger.warning(f"Failed to parse rule '{rule_name}': {e}")
    return parsed


def unreadable_rule_results(rules: Dict[str, Any], parsed: Dict[str, ComplianceRule],
                            unresolved_parents: List[str]) -> List[RuleResult]:
    """One `status: error` result for each raw rule `parse_resolved_rules` left out of `parsed`,
    and one for the rules of a parent the `extends` chain did not resolve (`unresolved_parents`).
    The evaluation therefore records that it ran on part of its rules, and one whose every rule
    is left out reaches no verdict rather than a compliant one. A result keeps the rule's own type
    and enforcement when they are valid; otherwise it is recorded as `quarantine`, the strictest,
    which applies when `TOOLING_FAILURES_APPLY_ENFORCEMENT` is set."""
    results = []
    for rule_name, rule_def in (rules or {}).items():
        if rule_name in parsed:
            continue
        rule_def = rule_def if isinstance(rule_def, dict) else {}
        rule_type = rule_def.get("ruleType")
        enforcement = rule_def.get("enforcement")
        results.append(_tooling_error(
            str(rule_name), rule_type if isinstance(rule_type, str) and rule_type else "unknown",
            enforcement if enforcement in {level.value for level in EnforcementLevel}
            else EnforcementLevel.quarantine.value,
            UNREADABLE_RULE_MESSAGE))
    if unresolved_parents:
        results.append(_tooling_error(UNRESOLVED_PARENT_RULE_NAME, UNRESOLVED_PARENT_RULE_NAME,
                                      EnforcementLevel.quarantine.value, UNRESOLVED_PARENT_MESSAGE))
    return results


class RuleGroups(NamedTuple):
    """Typed rules partitioned by kind, each keyed by rule name."""
    metadata: Dict[str, MetadataRule]
    relationship: Dict[str, RelationshipRule]
    pipeline: Dict[str, PipelineRule]
    fileStructure: Dict[str, FileStructureRule]
    versionCoverage: Dict[str, VersionCoverageRule]
    assetAttributes: Dict[str, AssetAttributesRule]


_RULE_GROUP_OF_MODEL = {
    MetadataRule: "metadata",
    RelationshipRule: "relationship",
    PipelineRule: "pipeline",
    FileStructureRule: "fileStructure",
    VersionCoverageRule: "versionCoverage",
    AssetAttributesRule: "assetAttributes",
}


def split_rules(typed_rules: Dict[str, ComplianceRule]) -> RuleGroups:
    """Partition typed rules by kind."""
    groups: Dict[str, Dict[str, ComplianceRule]] = {name: {} for name in RuleGroups._fields}
    for rule_name, rule in typed_rules.items():
        group = _RULE_GROUP_OF_MODEL.get(type(rule))
        if group is not None:
            groups[group][rule_name] = rule
    return RuleGroups(**groups)


# --- Metadata rules ---


def coerce_metadata_value(value: Optional[str], value_type: str) -> Any:
    """A stored metadata value string in its typed form (number / boolean / string)."""
    if value is None:
        return None
    upper = (value_type or "").upper()
    if upper == "NUMBER":
        try:
            return float(value)
        except (ValueError, TypeError):
            return value
    if upper == "BOOLEAN":
        return str(value).lower() in ("true", "1", "yes")
    return value


def normalize_metadata_schema_fields(fields_raw: Any) -> Optional[List[Dict[str, Any]]]:
    """A metadata schema's `fields` attribute (JSON string, list, or {"fields": [...]}) as
    `[{"field", "required", "type"}]`; None when the value is not a field list."""
    if isinstance(fields_raw, str):
        try:
            fields_raw = json.loads(fields_raw)
        except (json.JSONDecodeError, TypeError):
            return None
    if isinstance(fields_raw, dict) and "fields" in fields_raw:
        fields_raw = fields_raw["fields"]
    if not isinstance(fields_raw, list):
        return None
    return [
        {
            "field": f.get("metadataFieldKeyName") or f.get("field", ""),
            "required": bool(f.get("required", False)),
            "type": f.get("metadataFieldValueType") or f.get("type", "string"),
        }
        for f in fields_raw
        if isinstance(f, dict)
    ]


def check_type_match(value: Any, expected_type: str) -> bool:
    """True when a metadata value matches the declared type (unknown types always match)."""
    expected = _METADATA_TYPE_MAP.get((expected_type or "").upper())
    if expected is None:
        return True
    return isinstance(value, expected)


def run_metadata_check(
    check: MetadataCheck,
    asset_metadata: Dict[str, Any],
    schema_fields: Optional[List[Dict[str, Any]]],
) -> Tuple[bool, str]:
    """One metadata check against the asset's metadata. Returns (passed, message)."""
    if check.validateRequired and schema_fields is not None:
        required_from_schema = [f["field"] for f in schema_fields if f.get("required")]
        missing = [f for f in required_from_schema if f not in asset_metadata]
        if missing:
            return False, f"{check.name}: missing required schema fields: {missing}"

    if check.additionalRequiredFields:
        missing = [f for f in check.additionalRequiredFields if f not in asset_metadata]
        if missing:
            return False, f"{check.name}: missing additional required fields: {missing}"

    if check.validateTypes and schema_fields is not None:
        type_errors = []
        for field_def in schema_fields:
            field_name = field_def.get("field")
            expected_type = field_def.get("type")
            if field_name in asset_metadata and expected_type:
                if not check_type_match(asset_metadata[field_name], expected_type):
                    type_errors.append(f"{field_name}: expected {expected_type}")
        if type_errors:
            return False, f"{check.name}: type mismatches: {type_errors}"

    return True, ""


# The metadata-schema entity type each metadata rule scope reads: a rule's referenced schema must be
# of this type. The values are `models.metadataSchema.MetadataSchemaEntityType` members (pinned by a
# test rather than imported, so the engine stays free of the metadata-schema request models).
SCOPE_ENTITY_TYPE = {
    MetadataScope.asset: "assetMetadata",
    MetadataScope.files: "fileMetadata",
    MetadataScope.fileAttributes: "fileAttribute",
    MetadataScope.links: "assetLinkMetadata",
}

# The most asset links a `links`-scope metadata rule reads, one metadata query per link (the same
# bound as a cascade's nodes). An asset with more links in the rule's scope is a `status: error`
# result, never a partial pass.
MAX_LINKS_PER_METADATA_RULE = 500


@dataclass
class MetadataRuleInputs:
    """What one metadata rule reads, as the store fetched it. `schema` is the rule's referenced
    metadata schema (`{"fields", "entityType", "fileKeyTypeRestriction"}`) or None when no schema of
    that name exists; a schema the store found only under another entity type carries that type,
    which the rule reports as a scope mismatch. The per-file maps are keyed by the asset-relative
    path as the file list shows it (`normalize_relative_key`, the `CurrentFile.relativeKey` form);
    `link_metadata_by_id` by assetLinkId. A source the rule's scope does not read may be None."""
    asset_metadata: Optional[Dict[str, Any]] = None
    schema: Optional[Dict[str, Any]] = None
    current_files: Optional[List["CurrentFile"]] = None
    file_metadata_by_path: Optional[Dict[str, Dict[str, Any]]] = None
    file_attributes_by_path: Optional[Dict[str, Dict[str, Any]]] = None
    asset_links: Optional[Dict[str, List[Dict[str, Any]]]] = None
    link_metadata_by_id: Optional[Dict[str, Dict[str, Any]]] = None


def schema_applies_to_file(file_key_type_restriction: Any, relative_key: str) -> bool:
    """Whether a metadata schema's `fileKeyTypeRestriction` admits a file, decided the way the
    metadata write path decides it (`common.metadataSchemaValidation.get_aggregated_schemas`): no
    restriction, or one listing `.all`, admits every file; a file with an extension
    (`extract_file_extension`: the basename's text after its last dot, lowercased, with the dot) is
    admitted when it equals one comma-delimited entry, stripped and lowercased; a file without an
    extension (README, LICENSE) is not admitted, because the write path applies a restricted schema
    only to files with one of its extensions (#1036)."""
    if not isinstance(file_key_type_restriction, str) or not file_key_type_restriction.strip():
        return True
    allowed = [entry.strip().lower() for entry in file_key_type_restriction.split(",")]
    if ".all" in allowed:
        return True
    extension = extract_file_extension(relative_key)
    return extension is not None and extension in allowed


def links_in_scope(asset_links: Dict[str, List[Dict[str, Any]]], direction: Optional[str],
                   relationship_type: Optional[str]) -> List[Dict[str, Any]]:
    """The asset's link rows in `direction` (the `count_links` vocabulary; None or `related` is
    both sides) of `relationship_type` (None: either type), one per assetLinkId, sorted by it."""
    if direction == LINK_DIRECTION_PARENTS:
        rows = asset_links.get(LINK_DIRECTION_PARENTS, [])
    elif direction == LINK_DIRECTION_CHILDREN:
        rows = asset_links.get(LINK_DIRECTION_CHILDREN, [])
    else:
        rows = (asset_links.get(LINK_DIRECTION_PARENTS, [])
                + asset_links.get(LINK_DIRECTION_CHILDREN, []))
    by_id: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        link_id = row.get("assetLinkId")
        if not link_id:
            continue
        if relationship_type is not None and row.get("relationshipType") != relationship_type:
            continue
        by_id.setdefault(link_id, row)
    return [by_id[link_id] for link_id in sorted(by_id)]


def link_ids_to_read(metadata_rules: Dict[str, MetadataRule],
                     asset_links: Dict[str, List[Dict[str, Any]]]) -> List[str]:
    """The assetLinkIds whose metadata the `links`-scope rules read: the links in each rule's scope,
    for the rules whose scope holds at most MAX_LINKS_PER_METADATA_RULE links (a rule over the bound
    records an error and reads nothing), sorted."""
    ids: Set[str] = set()
    for rule in metadata_rules.values():
        if rule.scope != MetadataScope.links:
            continue
        rows = links_in_scope(asset_links, rule.linkDirection, rule.relationshipType)
        if len(rows) <= MAX_LINKS_PER_METADATA_RULE:
            ids.update(row["assetLinkId"] for row in rows)
    return sorted(ids)


# --- Relationship rules ---


def count_links(
    asset_links: Dict[str, List[Dict[str, Any]]], direction: str, relationship_type: str,
) -> int:
    """Links of `relationship_type` in `direction` for an asset.

    `asset_links` is `{"parents": [link rows where the asset is the `to` side],
    "children": [link rows where the asset is the `from` side]}`; `related` counts both.
    """
    if direction == LINK_DIRECTION_PARENTS:
        rows = asset_links.get(LINK_DIRECTION_PARENTS, [])
    elif direction == LINK_DIRECTION_CHILDREN:
        rows = asset_links.get(LINK_DIRECTION_CHILDREN, [])
    else:
        rows = (asset_links.get(LINK_DIRECTION_PARENTS, [])
                + asset_links.get(LINK_DIRECTION_CHILDREN, []))
    return sum(1 for row in rows if row.get("relationshipType") == relationship_type)


def check_count(check: RelationshipCheck, count: int) -> Tuple[bool, str]:
    """Whether a link count satisfies the check's min/max bounds. Returns (passed, message)."""
    if check.minCount is not None and count < check.minCount:
        return False, f"{check.name}: found {count} links, minimum is {check.minCount}"
    if check.maxCount is not None and count > check.maxCount:
        return False, f"{check.name}: found {count} links, maximum is {check.maxCount}"
    return True, ""


def evaluate_relationship_rule(
    rule_name: str,
    rule: RelationshipRule,
    asset_links: Dict[str, List[Dict[str, Any]]],
) -> RuleResult:
    """A relationship rule against the asset's already-fetched links."""
    all_passed = True
    messages = []
    measured = {}
    for check in rule.checks:
        count = count_links(asset_links, check.direction, check.relationshipType)
        measured[check.name] = count
        passed, msg = check_count(check, count)
        if not passed:
            all_passed = False
            messages.append(msg)

    return RuleResult(
        ruleName=rule_name,
        ruleType="relationship",
        enforcement=rule.enforcement.value,
        passed=all_passed,
        message="; ".join(messages) if messages else None,
        measured=measured,
    )


# --- Pipeline rules ---


def compare_tolerance(check_name: str, value: Any, tolerance: Tolerance) -> Tuple[bool, str]:
    """A measured value against a tolerance. Returns (passed, message)."""
    try:
        measured = float(value)
    except (ValueError, TypeError):
        return False, f"{check_name}: value is not numeric"

    op = tolerance.operator
    if op == ToleranceOperator.lte:
        if measured <= tolerance.value:
            return True, ""
        return False, f"{check_name}: {measured} > {tolerance.value} (max)"
    if op == ToleranceOperator.gte:
        if measured >= tolerance.value:
            return True, ""
        return False, f"{check_name}: {measured} < {tolerance.value} (min)"
    if op == ToleranceOperator.eq:
        epsilon = tolerance.epsilon or 0.001
        if abs(measured - tolerance.value) <= epsilon:
            return True, ""
        return False, f"{check_name}: {measured} != {tolerance.value} (epsilon={epsilon})"
    if op == ToleranceOperator.between:
        if tolerance.min <= measured <= tolerance.max:
            return True, ""
        return False, f"{check_name}: {measured} not in [{tolerance.min}, {tolerance.max}]"
    return False, f"{check_name}: unknown operator '{op}'"


def evaluate_pipeline_rule(
    rule_name: str, rule: PipelineRule, measurements: Dict[str, Any],
    execution_id: Optional[str] = None,
) -> RuleResult:
    """A pipeline rule's checks against the measurements the pipeline reported, naming the
    execution they came from."""
    rule_passed = True
    messages = []
    measured = {}
    expected = {}
    for check in rule.checks:
        value = measurements.get(check.outputField)
        measured[check.outputField] = value
        expected[check.outputField] = {
            "operator": check.tolerance.operator.value,
            "value": check.tolerance.value,
            "min": check.tolerance.min,
            "max": check.tolerance.max,
        }
        if value is None:
            rule_passed = False
            messages.append(f"{check.name}: output field '{check.outputField}' missing")
            continue
        check_passed, msg = compare_tolerance(check.name, value, check.tolerance)
        if not check_passed:
            rule_passed = False
            messages.append(msg)

    return RuleResult(
        ruleName=rule_name,
        ruleType="pipeline",
        enforcement=rule.enforcement.value,
        passed=rule_passed,
        message="; ".join(messages) if messages else None,
        measured=measured,
        expected=expected,
        executionId=execution_id or None,
    )


def failed_pipeline_rule_results(
    pipeline_rules: Dict[str, PipelineRule], message: str, status: str = RULE_STATUS_EVALUATED,
    execution_id: Optional[str] = None, failure_reason: Optional[str] = None,
) -> List[RuleResult]:
    """Every pipeline rule marked not passed with one message. `status` is `evaluated` for a rule
    whose execution ran and failed (execution failed / pipeline reported an error) and
    `RULE_STATUS_ERROR` for a rule the tooling could not evaluate (input selection refused, launch
    not started). A rule whose execution ran names it (`execution_id`) and carries the reason the
    execution recorded for its failure (`failure_reason`, see `execution_failure_reason`)."""
    return [
        RuleResult(
            ruleName=rule_name,
            ruleType="pipeline",
            enforcement=rule.enforcement.value,
            passed=False,
            status=status,
            message=message,
            executionId=execution_id or None,
            executionFailureReason=failure_reason or None,
        )
        for rule_name, rule in pipeline_rules.items()
    ]


def _without_control_characters(text: str) -> str:
    """`text` with every control and format character (Unicode categories Cc and Cf: terminal
    escapes, bidirectional overrides, zero-width marks) replaced by a space, runs of whitespace
    collapsed to one space."""
    cleaned = "".join(" " if unicodedata.category(ch) in ("Cc", "Cf") else ch for ch in text)
    return " ".join(cleaned.split())


def execution_failure_reason(execution_error: Any) -> Optional[str]:
    """The failure reason a failed pipeline rule records from its execution's `executionError` (the
    `Error: Cause` text the workflow error handler writes on the execution's main row): the final
    non-blank line, so a Python stack trace contributes only its last line, which names the
    exception and its message; credentials redacted as the execution routes redact the error
    (`redact_log_text`); control and format characters removed; cut to
    MAX_EXECUTION_FAILURE_REASON_LENGTH characters, the cut marked with an ellipsis. None when the
    execution recorded no error text."""
    if not isinstance(execution_error, str):
        return None
    lines = [line for line in execution_error.splitlines() if line.strip()]
    if not lines:
        return None
    reason = _without_control_characters(redact_log_text(lines[-1]))
    if not reason:
        return None
    if len(reason) > MAX_EXECUTION_FAILURE_REASON_LENGTH:
        reason = reason[:MAX_EXECUTION_FAILURE_REASON_LENGTH - 1].rstrip() + "\u2026"
    return reason


def errored_pipeline_rule_results(
    pipeline_rules: Dict[str, PipelineRule], message: str,
) -> List[RuleResult]:
    """Every pipeline rule marked `status: error` with one message: the rule could not be
    evaluated, so `TOOLING_FAILURES_APPLY_ENFORCEMENT` decides whether it counts against the asset."""
    return failed_pipeline_rule_results(pipeline_rules, message, status=RULE_STATUS_ERROR)


def parse_compliance_output(text: Any) -> Optional[Dict[str, Any]]:
    """The measurement document a pipeline wrote (`compliance-output.json`), or None when the
    text is not a JSON object flagged with `complianceOutput: true`."""
    if isinstance(text, dict):
        document = text
    else:
        try:
            document = json.loads(text or "")
        except (json.JSONDecodeError, TypeError):
            return None
    if not isinstance(document, dict) or document.get("complianceOutput") is not True:
        return None
    return document


def default_pipeline_measurements(
    execution_status: str, started_at: Optional[str], completed_at: Optional[str],
) -> Dict[str, Any]:
    """Measurements available for every execution, used when a pipeline writes no
    compliance-output document: `execution_success` (1.0 / 0.0) and, when both timestamps
    parse, `processing_duration_seconds`."""
    measurements: Dict[str, Any] = {
        "execution_success": 1.0 if execution_status == "SUCCEEDED" else 0.0,
    }
    if started_at and completed_at:
        try:
            start = datetime.fromisoformat(str(started_at).replace("Z", "+00:00"))
            stop = datetime.fromisoformat(str(completed_at).replace("Z", "+00:00"))
            measurements["processing_duration_seconds"] = round((stop - start).total_seconds(), 2)
        except (ValueError, TypeError):
            pass
    return measurements


def evaluate_pipeline_rules(
    pipeline_rules: Dict[str, PipelineRule],
    execution_status: str,
    compliance_output: Optional[Dict[str, Any]],
    started_at: Optional[str] = None,
    completed_at: Optional[str] = None,
    execution_id: Optional[str] = None,
    failure_reason: Optional[str] = None,
) -> List[RuleResult]:
    """Pipeline-rule results once the workflow execution `execution_id` has completed; every result
    names that execution.

    A non-succeeded execution fails every rule with the message `Pipeline execution <status>` and
    the execution's own `failure_reason` beside it (`executionFailureReason`); an output document
    with `status: error` fails every rule; otherwise each rule's checks run against the document's
    measurements (or the default execution measurements when the pipeline wrote no document).
    """
    if execution_status != "SUCCEEDED":
        return failed_pipeline_rule_results(
            pipeline_rules, f"Pipeline execution {execution_status}",
            execution_id=execution_id, failure_reason=failure_reason)

    if compliance_output is None:
        measurements = default_pipeline_measurements(execution_status, started_at, completed_at)
    elif compliance_output.get("status") == "error":
        return failed_pipeline_rule_results(pipeline_rules, "Pipeline reported an error",
                                            execution_id=execution_id)
    else:
        measurements = compliance_output.get("measurements") or {}
        if not isinstance(measurements, dict):
            measurements = {}

    return [
        evaluate_pipeline_rule(rule_name, rule, measurements, execution_id=execution_id)
        for rule_name, rule in pipeline_rules.items()
    ]


# --- File-structure, version-coverage and asset-attribute rules ---


class CurrentFile(NamedTuple):
    """One current, non-archived file of an asset: its asset-relative key as the file list shows it
    (a leading '/'; `//x.glb` is its own file, apart from `/x.glb`) and the S3 version id of its
    current version (None for an object without one, which is what an unversioned bucket holds)."""
    relativeKey: str
    versionId: Optional[str]


# Result messages of a rule the tooling could not evaluate. They name no pattern, key or value.
INVALID_PATTERN_MESSAGE = "Invalid pattern in rule"
FILES_UNAVAILABLE_MESSAGE = "Asset files could not be listed"
ASSET_VERSIONS_UNAVAILABLE_MESSAGE = "Asset versions could not be read"
ASSET_UNAVAILABLE_MESSAGE = "Asset could not be read"

# The most file keys a message or a `measured` list names; the rest are counted.
MAX_REPORTED_KEYS = 10
# Length a measured asset name or description is cut to.
MAX_MEASURED_TEXT_LENGTH = 256


def pattern_subject(relative_key: str) -> str:
    """The text a path pattern is searched in: the asset-relative key without its leading '/', so
    `^models/` anchors at the asset root. Exactly one '/' is removed: `//x.glb`, the key with an
    empty segment after the location, is searched as `/x.glb`, not as the other file `x.glb` (#2256)."""
    return relative_key[1:] if relative_key.startswith("/") else relative_key


def normalize_relative_key(key: str) -> str:
    """An asset-relative key in the form the file list shows it (backend Rule 13): a '/' is added
    when the key has none, and repeated leading slashes are kept, so `//x.glb` (the key with an
    empty segment after the location) stays its own file, not `/x.glb` (#2256). An asset version's
    stored `x.glb` and legacy `/x.glb` both read as `/x.glb`, and its `//x.glb` as `//x.glb`."""
    key = str(key or "")
    return key if key.startswith("/") else "/" + key


def _compile(patterns: List[str]) -> List["re.Pattern"]:
    """The patterns compiled; raises `re.error` on one that does not compile."""
    return [re.compile(pattern) for pattern in patterns]


def _reported(keys: List[str]) -> str:
    """At most MAX_REPORTED_KEYS keys, with the remainder counted."""
    shown = ", ".join(keys[:MAX_REPORTED_KEYS])
    extra = len(keys) - MAX_REPORTED_KEYS
    return f"{shown} and {extra} more" if extra > 0 else shown


def _unique(values: List[Any]) -> List[Any]:
    """The values in first-seen order without repeats."""
    seen = []
    for value in values:
        if value not in seen:
            seen.append(value)
    return seen


def _tooling_error(rule_name: str, rule_type: str, enforcement: str, message: str) -> RuleResult:
    """A `status: error` result: the rule could not be evaluated."""
    return RuleResult(ruleName=rule_name, ruleType=rule_type, enforcement=enforcement,
                      passed=False, status=RULE_STATUS_ERROR, message=message)


# Result messages of a metadata rule the tooling could not evaluate. They name no pattern.
METADATA_SCHEMA_NOT_FOUND_MESSAGE = "Metadata schema not found"
METADATA_SCHEMA_SCOPE_MISMATCH_MESSAGE = (
    "Metadata schema entity type does not match the rule scope")
METADATA_SCHEMA_FIELDS_UNREADABLE_MESSAGE = "Metadata schema fields could not be read"
METADATA_UNAVAILABLE_MESSAGE = "Metadata could not be read"
ASSET_LINKS_UNAVAILABLE_MESSAGE = "Asset links could not be read"
TOO_MANY_LINKS_MESSAGE = (
    f"The asset has more than {MAX_LINKS_PER_METADATA_RULE} links in the rule's scope; "
    "too many links to evaluate")


def _reported_units(failing: List[Tuple[str, str]]) -> str:
    """`<unit>: <message>` for at most MAX_REPORTED_KEYS failing units, the remainder counted."""
    shown = "; ".join(f"{unit}: {message}" for unit, message in failing[:MAX_REPORTED_KEYS])
    extra = len(failing) - MAX_REPORTED_KEYS
    return f"{shown}; and {extra} more" if extra > 0 else shown


def _failed_check_messages(checks: List[MetadataCheck], metadata: Dict[str, Any],
                           schema_fields: List[Dict[str, Any]]) -> List[str]:
    """The messages of the checks one metadata dict fails, in check order."""
    messages = []
    for check in checks:
        passed, message = run_metadata_check(check, metadata, schema_fields)
        if not passed:
            messages.append(message)
    return messages


def evaluate_metadata_rule(rule_name: str, rule: MetadataRule,
                           data: MetadataRuleInputs) -> RuleResult:
    """A metadata rule against the metadata its scope selects and its referenced schema.

    `asset` checks the asset's own metadata. `files` / `fileAttributes` check each of the asset's
    current, non-archived files (`data.current_files`, not the metadata rows, so a file without
    rows fails `validateRequired`) that the schema's `fileKeyTypeRestriction` admits, that matches
    an `includePaths` pattern when any is given and that matches no `excludePaths` pattern. `links`
    checks the metadata of each asset link in `linkDirection` of `relationshipType`. The rule passes
    when every evaluated unit passes every check; no unit in scope is a pass.

    A missing schema, a schema of another entity type than the scope reads
    (`SCOPE_ENTITY_TYPE`), a schema whose fields cannot be read, an input the scope needs that is
    None, a pattern that does not compile, or more than MAX_LINKS_PER_METADATA_RULE links in scope
    is a `status: error` result. `measured` carries the scope, the evaluated and failing counts and
    the first MAX_REPORTED_KEYS failing units (plus `metadataKeys` on the asset scope); neither it,
    `expected` nor the message carries a pattern."""
    rule_type = rule.ruleType.value
    enforcement = rule.enforcement.value
    scope = MetadataScope(rule.scope)
    schema = data.schema

    def error(message: str) -> RuleResult:
        return _tooling_error(rule_name, rule_type, enforcement, message)

    if schema is None:
        return error(METADATA_SCHEMA_NOT_FOUND_MESSAGE)
    if schema.get("entityType") != SCOPE_ENTITY_TYPE[scope]:
        return error(METADATA_SCHEMA_SCOPE_MISMATCH_MESSAGE)
    schema_fields = schema.get("fields")
    if schema_fields is None:
        return error(METADATA_SCHEMA_FIELDS_UNREADABLE_MESSAGE)
    ref = rule.metadataSchemaRef
    expected = {"schemaRef": metadata_schema_ref_label(ref), "scope": scope.value}

    if scope == MetadataScope.asset:
        if data.asset_metadata is None:
            return error(METADATA_UNAVAILABLE_MESSAGE)
        messages = _failed_check_messages(rule.checks, data.asset_metadata, schema_fields)
        return RuleResult(
            ruleName=rule_name,
            ruleType=rule_type,
            enforcement=enforcement,
            passed=not messages,
            message="; ".join(messages) if messages else None,
            measured={
                "scope": scope.value,
                "evaluatedCount": 1,
                "failingCount": 1 if messages else 0,
                "failing": [{"message": "; ".join(messages)}] if messages else [],
                "metadataKeys": sorted(data.asset_metadata.keys()),
            },
            expected=expected,
        )

    units: List[Tuple[str, Dict[str, Any]]] = []
    if scope in METADATA_FILE_SCOPES:
        unit_key, noun = "path", "files"
        by_path = (data.file_metadata_by_path if scope == MetadataScope.files
                   else data.file_attributes_by_path)
        if data.current_files is None:
            return error(FILES_UNAVAILABLE_MESSAGE)
        if by_path is None:
            return error(METADATA_UNAVAILABLE_MESSAGE)
        try:
            includes, excludes = _compile(rule.includePaths), _compile(rule.excludePaths)
        except re.error:
            logger.warning(f"Rule '{rule_name}' carries a path pattern that does not compile")
            return error(INVALID_PATTERN_MESSAGE)
        restriction = schema.get("fileKeyTypeRestriction")
        for current in data.current_files:
            subject = pattern_subject(current.relativeKey)
            if not schema_applies_to_file(restriction, current.relativeKey):
                continue
            if includes and not any(regex.search(subject) for regex in includes):
                continue
            if any(regex.search(subject) for regex in excludes):
                continue
            units.append((current.relativeKey, by_path.get(current.relativeKey) or {}))
    else:
        unit_key, noun = "assetLinkId", "links"
        if data.asset_links is None:
            return error(ASSET_LINKS_UNAVAILABLE_MESSAGE)
        rows = links_in_scope(data.asset_links, rule.linkDirection, rule.relationshipType)
        if len(rows) > MAX_LINKS_PER_METADATA_RULE:
            return error(TOO_MANY_LINKS_MESSAGE)
        if data.link_metadata_by_id is None:
            return error(METADATA_UNAVAILABLE_MESSAGE)
        units = [(row["assetLinkId"], data.link_metadata_by_id.get(row["assetLinkId"]) or {})
                 for row in rows]

    failing: List[Tuple[str, str]] = []
    for unit, metadata in units:
        messages = _failed_check_messages(rule.checks, metadata, schema_fields)
        if messages:
            failing.append((unit, "; ".join(messages)))
    return RuleResult(
        ruleName=rule_name,
        ruleType=rule_type,
        enforcement=enforcement,
        passed=not failing,
        message=(f"{len(failing)} of {len(units)} {noun} fail: {_reported_units(failing)}"
                 if failing else None),
        measured={
            "scope": scope.value,
            "evaluatedCount": len(units),
            "failingCount": len(failing),
            "failing": [{unit_key: unit, "message": message}
                        for unit, message in failing[:MAX_REPORTED_KEYS]],
        },
        expected=expected,
    )


def evaluate_file_structure_rule(
    rule_name: str,
    rule: FileStructureRule,
    current_files: Optional[List[CurrentFile]],
) -> RuleResult:
    """A file-structure rule against the asset's current files. `current_files` None (the listing
    could not be made) or a pattern that does not compile is a `status: error` result."""
    rule_type = rule.ruleType.value
    enforcement = rule.enforcement.value
    if current_files is None:
        return _tooling_error(rule_name, rule_type, enforcement, FILES_UNAVAILABLE_MESSAGE)
    try:
        compiled = [(_compile(check.requiredPaths), _compile(check.forbiddenPaths))
                    for check in rule.checks]
    except re.error:
        logger.warning(f"Rule '{rule_name}' carries a path pattern that does not compile")
        return _tooling_error(rule_name, rule_type, enforcement, INVALID_PATTERN_MESSAGE)

    subjects = [(f.relativeKey, pattern_subject(f.relativeKey)) for f in current_files]
    file_count = len(current_files)
    messages: List[str] = []
    unmatched_required: List[str] = []
    forbidden_matches: List[str] = []
    expected: Dict[str, Any] = {}
    for check, (required, forbidden) in zip(rule.checks, compiled):
        expected[check.name] = {key: value for key, value in (
            ("requiredPaths", check.requiredPaths), ("forbiddenPaths", check.forbiddenPaths),
            ("minFiles", check.minFiles), ("maxFiles", check.maxFiles),
        ) if value not in (None, [])}
        unmatched = [pattern for pattern, regex in zip(check.requiredPaths, required)
                     if not any(regex.search(subject) for _, subject in subjects)]
        if unmatched:
            messages.append(f"{check.name}: no file matches required path pattern(s) "
                            f"{', '.join(unmatched)}")
            unmatched_required.extend(unmatched)
        offending = [key for key, subject in subjects
                     if any(regex.search(subject) for regex in forbidden)]
        if offending:
            messages.append(f"{check.name}: {len(offending)} file(s) match a forbidden path "
                            f"pattern: {_reported(offending)}")
            forbidden_matches.extend(offending)
        if check.minFiles is not None and file_count < check.minFiles:
            messages.append(f"{check.name}: found {file_count} files, minimum is {check.minFiles}")
        if check.maxFiles is not None and file_count > check.maxFiles:
            messages.append(f"{check.name}: found {file_count} files, maximum is {check.maxFiles}")

    return RuleResult(
        ruleName=rule_name,
        ruleType=rule_type,
        enforcement=enforcement,
        passed=not messages,
        message="; ".join(messages) if messages else None,
        measured={
            "fileCount": file_count,
            "unmatchedRequired": _unique(unmatched_required),
            "forbiddenMatches": _unique(forbidden_matches)[:MAX_REPORTED_KEYS],
        },
        expected=expected,
    )


def evaluate_version_coverage_rule(
    rule_name: str,
    rule: VersionCoverageRule,
    current_files: Optional[List[CurrentFile]],
    versioned_file_keys: Optional[Set[Tuple[str, str]]],
) -> RuleResult:
    """A version-coverage rule: every current file not excluded by a check's `excludePaths` has its
    current S3 version recorded in some asset version, i.e. `(relativeKey, versionId)` is in
    `versioned_file_keys`. A file without an S3 version id is uncovered and reported on its own.
    Either input None (the listing or the asset-version read could not be made) or a pattern that
    does not compile is a `status: error` result."""
    rule_type = rule.ruleType.value
    enforcement = rule.enforcement.value
    if current_files is None:
        return _tooling_error(rule_name, rule_type, enforcement, FILES_UNAVAILABLE_MESSAGE)
    if versioned_file_keys is None:
        return _tooling_error(rule_name, rule_type, enforcement, ASSET_VERSIONS_UNAVAILABLE_MESSAGE)
    try:
        compiled = [_compile(check.excludePaths) for check in rule.checks]
    except re.error:
        logger.warning(f"Rule '{rule_name}' carries an exclude pattern that does not compile")
        return _tooling_error(rule_name, rule_type, enforcement, INVALID_PATTERN_MESSAGE)

    messages: List[str] = []
    uncovered_keys: List[str] = []
    expected: Dict[str, Any] = {}
    for check, excludes in zip(rule.checks, compiled):
        expected[check.name] = {"excludePaths": check.excludePaths} if check.excludePaths else {}
        candidates = [f for f in current_files
                      if not any(regex.search(pattern_subject(f.relativeKey)) for regex in excludes)]
        unversioned = [f.relativeKey for f in candidates if not f.versionId]
        uncovered = [f.relativeKey for f in candidates
                     if f.versionId and (f.relativeKey, f.versionId) not in versioned_file_keys]
        if uncovered:
            messages.append(f"{check.name}: {len(uncovered)} file(s) whose current version is not "
                            f"recorded in any asset version: {_reported(uncovered)}")
        if unversioned:
            messages.append(f"{check.name}: {len(unversioned)} file(s) without an S3 version id "
                            f"cannot be recorded in an asset version: {_reported(unversioned)}")
        uncovered_keys.extend(uncovered + unversioned)

    uncovered_keys = sorted(_unique(uncovered_keys))
    return RuleResult(
        ruleName=rule_name,
        ruleType=rule_type,
        enforcement=enforcement,
        passed=not messages,
        message="; ".join(messages) if messages else None,
        measured={
            "fileCount": len(current_files),
            "uncoveredCount": len(uncovered_keys),
            "uncovered": uncovered_keys[:MAX_REPORTED_KEYS],
        },
        expected=expected,
    )


def asset_tags(asset_row: Dict[str, Any]) -> List[str]:
    """The asset's tag values as a list of strings (a set-typed attribute sorted), [] when none."""
    tags = asset_row.get(ASSET_ATTRIBUTE_TAGS) or []
    if isinstance(tags, (set, frozenset)):
        tags = sorted(tags)
    return [tag for tag in tags if isinstance(tag, str)] if isinstance(tags, list) else []


def asset_text_attribute(asset_row: Dict[str, Any], field: str) -> str:
    """A string attribute of the asset row; "" when absent or not a string."""
    value = asset_row.get(field)
    return value if isinstance(value, str) else ""


def evaluate_asset_attributes_rule(
    rule_name: str,
    rule: AssetAttributesRule,
    asset_row: Optional[Dict[str, Any]],
) -> RuleResult:
    """An asset-attribute rule against the asset row. `measured` carries the values the checks read
    (a name or description cut to MAX_MEASURED_TEXT_LENGTH, the tag list) and never a pattern. A
    missing asset row or a pattern that does not compile is a `status: error` result."""
    rule_type = rule.ruleType.value
    enforcement = rule.enforcement.value
    if asset_row is None:
        return _tooling_error(rule_name, rule_type, enforcement, ASSET_UNAVAILABLE_MESSAGE)
    try:
        compiled = [re.compile(check.matches if check.matches is not None else check.notMatches)
                    if check.field != ASSET_ATTRIBUTE_TAGS else None
                    for check in rule.checks]
    except re.error:
        logger.warning(f"Rule '{rule_name}' carries an attribute pattern that does not compile")
        return _tooling_error(rule_name, rule_type, enforcement, INVALID_PATTERN_MESSAGE)

    messages: List[str] = []
    measured: Dict[str, Any] = {}
    expected: Dict[str, Any] = {}
    tags = asset_tags(asset_row)
    for check, regex in zip(rule.checks, compiled):
        if check.field == ASSET_ATTRIBUTE_TAGS:
            measured[ASSET_ATTRIBUTE_TAGS] = tags
            expected[check.name] = {key: value for key, value in (
                ("requiredTags", check.requiredTags), ("forbiddenTags", check.forbiddenTags),
                ("minTags", check.minTags),
            ) if value not in (None, [])}
            missing = [tag for tag in check.requiredTags if tag not in tags]
            if missing:
                messages.append(f"{check.name}: missing required tags {', '.join(missing)}")
            present = [tag for tag in check.forbiddenTags if tag in tags]
            if present:
                messages.append(f"{check.name}: carries forbidden tags {', '.join(present)}")
            if check.minTags is not None and len(tags) < check.minTags:
                messages.append(f"{check.name}: has {len(tags)} tags, minimum is {check.minTags}")
            continue

        value = asset_text_attribute(asset_row, check.field)
        measured[check.field] = value[:MAX_MEASURED_TEXT_LENGTH]
        if check.matches is not None:
            expected[check.name] = {"field": check.field, "condition": "matches"}
            if not value:
                messages.append(f"{check.name}: {check.field} is empty")
            elif not regex.search(value):
                messages.append(f"{check.name}: {check.field} does not match the required pattern")
        else:
            expected[check.name] = {"field": check.field, "condition": "notMatches"}
            if value and regex.search(value):
                messages.append(f"{check.name}: {check.field} matches a forbidden pattern")

    return RuleResult(
        ruleName=rule_name,
        ruleType=rule_type,
        enforcement=enforcement,
        passed=not messages,
        message="; ".join(messages) if messages else None,
        measured=measured,
        expected=expected,
    )


# --- Aggregation ---


def evaluate_rules(
    typed_rules: Dict[str, ComplianceRule],
    asset_metadata: Dict[str, Any],
    metadata_schemas: Dict[str, Optional[Dict[str, Any]]],
    asset_links: Dict[str, List[Dict[str, Any]]],
    current_files: Optional[List[CurrentFile]] = None,
    versioned_file_keys: Optional[Set[Tuple[str, str]]] = None,
    asset_row: Optional[Dict[str, Any]] = None,
    file_metadata_by_path: Optional[Dict[str, Dict[str, Any]]] = None,
    file_attributes_by_path: Optional[Dict[str, Dict[str, Any]]] = None,
    link_metadata_by_id: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Tuple[List[RuleResult], Dict[str, PipelineRule]]:
    """Run every synchronous rule (metadata, relationship, file-structure, version-coverage,
    asset-attribute); return their results and the pipeline rules that still need a workflow
    execution.

    `metadata_schemas` is keyed by `metadata_schema_ref_key(rule.metadataSchemaRef, rule.scope)`;
    a key without a schema is a rule whose schema was not found. `current_files`,
    `versioned_file_keys`, `asset_row`, `file_metadata_by_path`, `file_attributes_by_path` and
    `link_metadata_by_id` are read only by the rules that need them (see the `needs_*` helpers); a
    rule whose input is None records a `status: error` result.
    """
    groups = split_rules(typed_rules)
    results: List[RuleResult] = []
    for rule_name, rule in groups.metadata.items():
        inputs = MetadataRuleInputs(
            asset_metadata=asset_metadata,
            schema=metadata_schemas.get(metadata_schema_ref_key(rule.metadataSchemaRef, rule.scope)),
            current_files=current_files,
            file_metadata_by_path=file_metadata_by_path,
            file_attributes_by_path=file_attributes_by_path,
            asset_links=asset_links,
            link_metadata_by_id=link_metadata_by_id,
        )
        results.append(evaluate_metadata_rule(rule_name, rule, inputs))
    for rule_name, rule in groups.relationship.items():
        results.append(evaluate_relationship_rule(rule_name, rule, asset_links))
    for rule_name, rule in groups.fileStructure.items():
        results.append(evaluate_file_structure_rule(rule_name, rule, current_files))
    for rule_name, rule in groups.versionCoverage.items():
        results.append(evaluate_version_coverage_rule(
            rule_name, rule, current_files, versioned_file_keys))
    for rule_name, rule in groups.assetAttributes.items():
        results.append(evaluate_asset_attributes_rule(rule_name, rule, asset_row))
    return results, groups.pipeline


def _metadata_scopes(groups: RuleGroups) -> Set[MetadataScope]:
    """The scopes the metadata rules read."""
    return {MetadataScope(rule.scope) for rule in groups.metadata.values()}


def needs_file_metadata(groups: RuleGroups) -> bool:
    """Whether the rules read the asset's file metadata rows."""
    return MetadataScope.files in _metadata_scopes(groups)


def needs_file_attributes(groups: RuleGroups) -> bool:
    """Whether the rules read the asset's file attribute rows."""
    return MetadataScope.fileAttributes in _metadata_scopes(groups)


def needs_link_metadata(groups: RuleGroups) -> bool:
    """Whether the rules read the metadata of the asset's links."""
    return MetadataScope.links in _metadata_scopes(groups)


def needs_current_files(groups: RuleGroups) -> bool:
    """Whether the rules read the asset's current file listing: a file-structure or version-coverage
    rule, or a metadata rule of a file scope (it iterates the current files, not the metadata
    rows)."""
    return bool(groups.fileStructure or groups.versionCoverage
                or needs_file_metadata(groups) or needs_file_attributes(groups))


def needs_versioned_file_keys(groups: RuleGroups) -> bool:
    """Whether the rules read the file versions the asset's versions record."""
    return bool(groups.versionCoverage)


def needs_asset_row(groups: RuleGroups) -> bool:
    """Whether the rules read the asset row (its attributes, or the S3 location of its files)."""
    return bool(groups.assetAttributes) or needs_current_files(groups)


# Stands for "the evaluated asset's database" in a metadata schema reference without `databaseId`.
ASSET_DATABASE_REF = "@assetDatabase"


def metadata_schema_lookup_database(ref, asset_database_id: str) -> str:
    """The database a metadata rule's schema is looked up in (then GLOBAL): the reference's
    `databaseId` when it pins one, else the evaluated asset's database."""
    return ref.databaseId or asset_database_id


def metadata_schema_ref_label(ref) -> str:
    """How a rule result names its schema reference: 'databaseId/schemaName' for a pinned
    reference, the schema name alone for one looked up in the asset's database (then GLOBAL)."""
    return f"{ref.databaseId}/{ref.schemaName}" if ref.databaseId else ref.schemaName


def metadata_schema_ref_key(ref, scope: Any = MetadataScope.asset) -> str:
    """Lookup key for a metadata rule's schema: 'databaseId/schemaName/scope', with
    ASSET_DATABASE_REF for a reference without `databaseId` (one evaluation is of one asset, so
    that stands for one database). The scope is part of the key because it selects the entity type
    the schema is looked up under, so two rules naming one schema with different scopes do not
    share an entry."""
    scope_value = scope.value if isinstance(scope, MetadataScope) else str(scope)
    return f"{ref.databaseId or ASSET_DATABASE_REF}/{ref.schemaName}/{scope_value}"


def verdict_to_state(verdict: EvaluationVerdict) -> str:
    """The asset-state value for an evaluation verdict."""
    return _VERDICT_TO_STATE.get(verdict, STATE_UNKNOWN)


# --- Quarantine exceptions ---


def schema_version_number(value: Any) -> Optional[int]:
    """A stored `internalVersion` (int, Decimal or numeric string) as an int; None when absent or
    not numeric."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def exception_applies(state_row: Optional[Dict[str, Any]], schema_name: str,
                      schema_version: Any) -> bool:
    """Whether the asset-state row carries an exception granted against exactly this schema name
    and `internalVersion`. An exception granted against another schema or an earlier version does
    not apply; the evaluation supersedes it."""
    if not state_row or not state_row.get(EXCEPTION_GRANTED_FIELD):
        return False
    if state_row.get(EXCEPTION_SCHEMA_NAME_FIELD) != schema_name:
        return False
    granted_version = schema_version_number(state_row.get(EXCEPTION_SCHEMA_VERSION_FIELD))
    return granted_version is not None and granted_version == schema_version_number(schema_version)


def exception_is_superseded(state_row: Optional[Dict[str, Any]], schema_name: str,
                            schema_version: Any) -> bool:
    """Whether the row carries an exception that this evaluation's schema name / version does not
    match, so the evaluation clears it and applies its verdict normally."""
    return bool((state_row or {}).get(EXCEPTION_GRANTED_FIELD)) and not exception_applies(
        state_row, schema_name, schema_version)


def quarantined_at_fields(previous_state: Optional[str], new_state: Optional[str],
                          now: str) -> Dict[str, Any]:
    """The `quarantinedAt` part of an asset-state write that sets the state to `new_state`: `now`
    when it starts a quarantine, nothing (the time it started is kept) when the asset was already
    quarantined, and null on any other state."""
    if new_state == STATE_QUARANTINED:
        return {} if previous_state == STATE_QUARANTINED else {QUARANTINED_AT_FIELD: now}
    return {QUARANTINED_AT_FIELD: None}


def cleared_exception_fields() -> Dict[str, Any]:
    """The asset-state update that removes an exception: `exceptionGranted` false and every other
    exception attribute null. Written when an exception is revoked or superseded."""
    return {field: (False if field == EXCEPTION_GRANTED_FIELD else None)
            for field in EXCEPTION_FIELDS}


def exception_state(verdict: EvaluationVerdict) -> str:
    """The asset state an evaluation produces while an exception is active: a compliant verdict is
    `compliant`, a verdict still awaiting pipeline rules is `pending_evaluation`, an evaluation that
    could not run is `unknown`, and any failing verdict is `exception` — never `quarantined` or
    `non_compliant`."""
    if verdict in (EvaluationVerdict.compliant, EvaluationVerdict.pending_pipeline,
                   EvaluationVerdict.error):
        return verdict_to_state(verdict)
    return STATE_EXCEPTION


def violations(rule_results: List[RuleResult]) -> List[str]:
    """Messages of the verdict-bearing rules that did not pass."""
    return [r.message for r in verdict_results(rule_results) if not r.passed and r.message]


def quarantine_execution_failures(rule_results: List[RuleResult]) -> List[Dict[str, Any]]:
    """`{ruleName, executionId, executionFailureReason}` for each verdict-bearing rule that did not
    pass and carries its execution's failure reason, in result order: the reasons kept beside the
    quarantine reason (which holds the rules' messages only) while the asset is quarantined."""
    return [
        {"ruleName": r.ruleName, "executionId": r.executionId,
         "executionFailureReason": r.executionFailureReason}
        for r in verdict_results(rule_results)
        if not r.passed and r.executionId and r.executionFailureReason
    ]


def failed_rule_names(rule_results: List[RuleResult]) -> List[str]:
    """Names of the verdict-bearing rules that did not pass."""
    return [r.ruleName for r in verdict_results(rule_results) if not r.passed]


# --- Rule errors and the verdict ---


def is_errored(result: RuleResult) -> bool:
    """Whether a rule result records a rule the tooling could not evaluate."""
    return result.status == RULE_STATUS_ERROR


def errored_rule_names(rule_results: List[RuleResult]) -> List[str]:
    """Names of the rules that could not be evaluated (`status: error`), in result order."""
    return [r.ruleName for r in rule_results if is_errored(r)]


def verdict_results(rule_results: List[RuleResult]) -> List[RuleResult]:
    """The results that bear on the verdict: every result while
    `TOOLING_FAILURES_APPLY_ENFORCEMENT` is set, otherwise the evaluated ones only."""
    if TOOLING_FAILURES_APPLY_ENFORCEMENT:
        return list(rule_results)
    return [r for r in rule_results if not is_errored(r)]


def no_verdict(rule_results: List[RuleResult]) -> bool:
    """Whether the results yield no verdict: at least one rule errored and no verdict-bearing result
    remains. Never true while `TOOLING_FAILURES_APPLY_ENFORCEMENT` is set (every result then bears
    on the verdict); an evaluation with no results at all is a compliant verdict, not an error."""
    return bool(errored_rule_names(rule_results)) and not verdict_results(rule_results)


def determine_verdict(rule_results: List[RuleResult]) -> EvaluationVerdict:
    """The verdict of a completed evaluation: `error` when the results yield none (`no_verdict`),
    otherwise the enforcement precedence of the verdict-bearing results."""
    if no_verdict(rule_results):
        return EvaluationVerdict.error
    return verdict_of_results(verdict_results(rule_results))


def evaluation_status_for(verdict: EvaluationVerdict) -> str:
    """The evaluation-row `status` a verdict records: `pending_pipeline` while pipeline rules run,
    `error` when the results yield no verdict, `completed` otherwise. The same value is written to
    the asset-state row as `lastEvaluationStatus`."""
    if verdict == EvaluationVerdict.pending_pipeline:
        return EVALUATION_STATUS_PENDING_PIPELINE
    if verdict == EvaluationVerdict.error:
        return EVALUATION_STATUS_ERROR
    return EVALUATION_STATUS_COMPLETED


# --- Evaluations closed without a verdict ---
#
# An evaluation that cannot finish is closed: a newer evaluation of the asset began while one of its
# pipeline rules waited (`superseded`), or its asset was archived or deleted, or its database
# deleted, while a pipeline rule was outstanding. Its row ends `status: error`, `verdict: error`
# (no verdict), with `closedReason` and the fixed `errorMessage` of that reason, every pipeline
# entry `completed` and no violations, so no reader takes it for a measured result. The asset's
# compliance state is not changed by it.

CLOSED_REASON_FIELD = "closedReason"
CLOSED_SUPERSEDED = "superseded"
CLOSED_ASSET_ARCHIVED = "assetArchived"
CLOSED_ASSET_DELETED = "assetDeleted"
CLOSED_DATABASE_DELETED = "databaseDeleted"
CLOSED_EVALUATION_MESSAGES = {
    CLOSED_SUPERSEDED: "Not completed: a newer evaluation of the asset started",
    CLOSED_ASSET_ARCHIVED: "Not completed: the asset was archived",
    CLOSED_ASSET_DELETED: "Not completed: the asset was deleted",
    CLOSED_DATABASE_DELETED: "Not completed: the database was deleted",
}
# Pipeline-execution entries that have reported; every other entry is completed when the
# evaluation is closed.
_REPORTED_PIPELINE_ENTRY_STATUSES = ("completed", "not_started")
# Removed from a closed evaluation's row: it lists no rule as "not evaluated".
CLOSED_EVALUATION_REMOVED_FIELDS = ("errorRules",)


def closed_evaluation_fields(pipeline_executions: Optional[List[Dict[str, Any]]],
                             rule_results: List[RuleResult], reason: str,
                             completed_at: str) -> Dict[str, Any]:
    """The evaluation-row attributes of an evaluation closed for `reason` (one of
    CLOSED_EVALUATION_MESSAGES): no verdict, the reason's message, the rule results as recorded,
    and every pipeline entry that had not reported marked `completed`."""
    entries = [
        dict(entry) if entry.get("status") in _REPORTED_PIPELINE_ENTRY_STATUSES
        else {**entry, "status": "completed"}
        for entry in (pipeline_executions or []) if isinstance(entry, dict)
    ]
    return {
        "status": EVALUATION_STATUS_ERROR,
        "verdict": EvaluationVerdict.error.value,
        CLOSED_REASON_FIELD: reason,
        "errorMessage": CLOSED_EVALUATION_MESSAGES[reason],
        "pipelineExecutions": entries,
        "ruleResults": json.dumps([r.dict() for r in rule_results]),
        "violations": [],
        "hasRuleErrors": False,
        "completedAt": completed_at,
    }


# --- Evaluation ordering against the asset-state row ---


def parse_timestamp(value: Any) -> Optional[datetime]:
    """An ISO-8601 timestamp (the store's `isoformat()` output, a trailing `Z` accepted) as an aware
    datetime; None when absent or unparseable. A naive value is read as UTC."""
    if value is None or value == "":
        return None
    try:
        parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


# When a binding last changed on the record (a database binding applied to it or removed from it,
# an asset override set or cleared). An evaluation that began at or before it ran under the binding
# before it, so it no longer owns the record (`evaluation_owns_state_row`).
BINDING_CHANGED_AT_FIELD = listing.BINDING_CHANGED_AT_ATTRIBUTE


def began_before_binding_change(state_row: Optional[Dict[str, Any]], evaluated_at: Any) -> bool:
    """Whether an evaluation began (`evaluated_at`) at or before the record's last binding change
    (`BINDING_CHANGED_AT_FIELD`). A record without the stamp has had no binding change since it was
    stamped, so no evaluation is held off by it. An unparseable time on either side is compared as
    text."""
    changed = (state_row or {}).get(BINDING_CHANGED_AT_FIELD)
    if not changed:
        return False
    this_time, changed_time = parse_timestamp(evaluated_at), parse_timestamp(changed)
    if this_time is not None and changed_time is not None:
        return this_time <= changed_time
    return str(evaluated_at) <= str(changed)


def evaluation_owns_state_row(state_row: Optional[Dict[str, Any]], evaluation_id: str,
                              evaluated_at: Any) -> bool:
    """Whether an evaluation may write the asset-state row: it is the row's `lastEvaluationId`, or
    it began (`evaluated_at`) after the row's `lastEvaluatedAt`, or the row records no evaluation
    yet. An evaluation older than the row's last one — a synchronous evaluation that lost the race,
    a pipeline-rule callback landing after a newer evaluation — does not own the row, so its outcome
    never replaces a newer one. An evaluation that began before the record's binding last changed
    (`began_before_binding_change`) owns it in no case: it ran under the binding before the change.
    An unparseable timestamp on either side is compared as text."""
    row = state_row or {}
    if began_before_binding_change(row, evaluated_at):
        return False
    if not row.get("lastEvaluationId") or row.get("lastEvaluationId") == evaluation_id:
        return True
    last = row.get("lastEvaluatedAt")
    if not last:
        return True
    this_time, last_time = parse_timestamp(evaluated_at), parse_timestamp(last)
    if this_time is not None and last_time is not None:
        return this_time > last_time
    return str(evaluated_at) > str(last)


def outranking_decision(state_row: Optional[Dict[str, Any]], evaluated_at: Any) -> Optional[str]:
    """The human decision on the record (`MANUAL_DECISION_FIELD`) when it was made after the
    evaluation began (`evaluated_at`), so the evaluation's outcome does not change the state, the
    quarantine fields or the exception fields (D159); None otherwise. A record written before the
    decision was recorded carries none and behaves as before. A time that does not parse on either
    side counts as before the evaluation, so the evaluation decides as it always did."""
    row = state_row or {}
    decision = row.get(MANUAL_DECISION_FIELD)
    if decision not in MANUAL_DECISIONS:
        return None
    decided, started = parse_timestamp(row.get(MANUAL_DECISION_AT_FIELD)), parse_timestamp(evaluated_at)
    if decided is None or started is None or decided <= started:
        return None
    return decision


def rule_results_from_json(text: Any) -> List[RuleResult]:
    """Stored rule results (JSON string or list) as RuleResult models."""
    if isinstance(text, str):
        try:
            text = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            return []
    if not isinstance(text, list):
        return []
    results = []
    for entry in text:
        if isinstance(entry, dict):
            try:
                results.append(RuleResult(**entry))
            except (ValueError, TypeError):
                continue
    return results


def pipeline_rules_from_json(text: Any) -> Dict[str, PipelineRule]:
    """Stored pending pipeline rules (JSON string or list of {ruleName, rule}) as models."""
    if isinstance(text, str):
        try:
            text = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            return {}
    if not isinstance(text, list):
        return {}
    rules: Dict[str, PipelineRule] = {}
    for entry in text:
        if not isinstance(entry, dict) or not entry.get("ruleName"):
            continue
        try:
            rules[entry["ruleName"]] = PipelineRule(**(entry.get("rule") or {}))
        except (ValueError, TypeError):
            logger.warning(f"Stored pipeline rule '{entry.get('ruleName')}' failed to parse")
    return rules


def pipeline_rules_to_json(pipeline_rules: Dict[str, PipelineRule]) -> str:
    """Pending pipeline rules serialized for the evaluation record."""
    return json.dumps(
        [{"ruleName": name, "rule": rule.dict()} for name, rule in pipeline_rules.items()])


def template_tags_from_input_parameters(input_parameters: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """A pipeline rule's `inputParameters` as execute-request template tag entries."""
    return [{"key": key, "value": value} for key, value in (input_parameters or {}).items()]
