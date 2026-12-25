# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Pure vamsSchema -> V2 cross-call request builder.

A pipeline's ``vamsSchema/`` bundle registers a built-in (or externally self-registered) pipeline +
workflow into the V2 tables at CDK deploy time. This module has NO AWS/env dependency beyond the
module-level logger so it unit-tests in isolation: it turns a parsed schema bundle plus the deploy-time
resolved resource values into the ordered list of ``SYSTEM_USER`` cross-call requests the import
custom-resource lambda invokes against the V2 service handlers (pipelineServiceV2 /
pipelineTemplateService / workflowServiceV2 / workflowTriggerService).

Bundle shape (all but ``pipeline`` optional — minimal-required ingestion, plan decision S14):

    {
      "pipeline":  { pipelineId?, databaseId?, pipelineName, category?, description?, systemConfig?,
                     executionConfig?, enabled?, isSystem? },
      "workflow":  { workflowId?, databaseId?, workflowName, category?, description?, systemConfig?,
                     subDashboardUrl?, specifiedPipelines?, isSystem?, triggers?: [ {triggerType,
                     inputFileFilters?, defaultTemplateIds?, enabled?} ] },
      "templates": [ { templateId, templateName, description?, configFormat?, configBody?,
                       webFormJson?, allowCustomEdit?, inputInstructions?, overrides?, tagSchema?,
                       isDefault? } ]
    }

``isSystem`` marks a deployment-owned record the API holds read-only (common.workflows.systemRecords);
only this importer's cross-calls may set it, so the key means nothing in a bundle registered by any
other caller. It must be a JSON boolean: any other value fails the registration.

``schemaVersion?`` is accepted alongside any of those objects: it says which shape the bundle was
written against, and records read their own version with a default rather than matching it.

Deploy-time resource injection: the schema files are static, but a built-in pipeline's execution
target (Lambda function name / SQS queue url / EventBridge bus arn) is only known at deploy. Those
resolved values are passed as ``resource_overrides`` and merged into the pipeline ``executionConfig``
per its ``executionType`` so the schema files carry no hard-coded ARNs. ID overrides let a built-in
keep a known id across deployments.

The builder is pure: it emits request descriptors (each a dict with ``target``, ``method``, ``path``,
``pathParameters``, ``body``). The lambda maps ``target`` -> the concrete V2 service function name and
invokes it as a ``lambdaCrossCall`` SYSTEM_USER event. Idempotency (create-vs-update, unarchive) is
decided by the lambda after probing existence; this module only produces the create-shaped bodies +
the update-shaped bodies so the lambda can pick.
"""

from customLogging.logger import safeLogger

logger = safeLogger()

GLOBAL_DATABASE = "GLOBAL"

# assetScope shorthand -> canonical key (mirrors executionValidation._ASSET_SCOPE_SHORTHAND). A bundle
# may spell whole-asset support either way, so a shorthand declaration must suppress the canonical
# default rather than being silently overridden by it.
_ASSET_SCOPE_SHORTHAND = {"wholeAsset": "wholeAssetAllowed"}

# The keys each level of a bundle may declare — the shape documented above. A key outside these sets
# reaches no create/update body, so it is reported rather than passing unremarked: a trigger whose
# `inputFileFilters` is misspelled registers a filter-less — match-all — auto-trigger. Unknown keys stay
# ignored rather than rejected, so a bundle written against a newer VAMS keeps registering; the
# `schemaVersion` marker is a declaration of exactly that, so it is accepted wherever a bundle writes
# it rather than reported. The shipped bundles are held to zero unknown keys by
# tests/common/workflows/test_vamsSchemaImport_unknown_keys.py.
_BUNDLE_KEYS = frozenset({"pipeline", "workflow", "templates", "schemaVersion"})
_PIPELINE_KEYS = frozenset({"pipelineId", "databaseId", "pipelineName", "category", "description",
                            "systemConfig", "executionConfig", "enabled", "isSystem", "schemaVersion"})
_WORKFLOW_KEYS = frozenset({"workflowId", "databaseId", "workflowName", "category", "description",
                            "systemConfig", "subDashboardUrl", "specifiedPipelines", "triggers",
                            "isSystem", "schemaVersion"})
_TEMPLATE_KEYS = frozenset({"templateId", "templateName", "description", "configFormat",
                            "configBody", "webFormJson", "allowCustomEdit", "inputInstructions",
                            "overrides", "tagSchema", "isDefault", "schemaVersion"})
_TRIGGER_KEYS = frozenset({"triggerType", "inputFileFilters", "defaultTemplateIds", "enabled"})

# Cross-call targets (mapped to concrete function names by the lambda).
TARGET_PIPELINE_SERVICE = "pipelineService"
TARGET_TEMPLATE_SERVICE = "templateService"
TARGET_WORKFLOW_SERVICE = "workflowService"
TARGET_TRIGGER_SERVICE = "triggerService"


class VamsSchemaError(Exception):
    """Raised when a vamsSchema bundle is structurally invalid (before any cross-call)."""


def _require(mapping, key, where):
    value = mapping.get(key)
    if value is None or (isinstance(value, str) and not value.strip()):
        raise VamsSchemaError(f"{where}: required field '{key}' is missing or empty")
    return value


def _is_system(mapping, where):
    """A bundle's isSystem flag: absent or null reads False, and anything other than a JSON boolean
    fails the registration. Read for truthiness, the string "false" would mark a record system."""
    value = mapping.get("isSystem")
    if value is None:
        return False
    if not isinstance(value, bool):
        raise VamsSchemaError(f"{where}: 'isSystem' must be true or false (got {type(value).__name__})")
    return value


def _inject_execution_resources(execution_config, resource_overrides):
    """Merge deploy-time resolved resource values into the pipeline executionConfig, per its
    executionType. resource_overrides is the flat map the CR receives, e.g.
    {lambdaName, sqsQueueUrl, eventBridgeBusArn, eventBridgeSource, eventBridgeDetailType,
    deadlineFarmId, deadlineQueueId, ...}. Returns a NEW dict; inputs are not mutated. A value only
    overrides when non-empty, so a schema that hard-codes a resource (external self-registration) is
    left intact when no override is supplied."""
    config = dict(execution_config or {})
    overrides = resource_overrides or {}
    exec_type = config.get("executionType", "Lambda")

    def _sub(block_key):
        block = dict(config.get(block_key) or {})
        return block

    if exec_type == "Lambda":
        lam = _sub("lambda")
        if overrides.get("lambdaName"):
            lam["resourceId"] = overrides["lambdaName"]
        config["lambda"] = lam
    elif exec_type == "SQS":
        sqs = _sub("sqs")
        if overrides.get("sqsQueueUrl"):
            sqs["queueUrl"] = overrides["sqsQueueUrl"]
        config["sqs"] = sqs
    elif exec_type == "EventBridge":
        eb = _sub("eventBridge")
        if overrides.get("eventBridgeBusArn"):
            eb["busArn"] = overrides["eventBridgeBusArn"]
        if overrides.get("eventBridgeSource"):
            eb["source"] = overrides["eventBridgeSource"]
        if overrides.get("eventBridgeDetailType"):
            eb["detailType"] = overrides["eventBridgeDetailType"]
        config["eventBridge"] = eb
    elif exec_type == "DeadlineCloud":
        dc = _sub("deadlineCloud")
        for src, dst in (("deadlineFarmId", "farmId"), ("deadlineQueueId", "queueId"),
                         ("deadlineStorageProfileId", "storageProfileId")):
            if overrides.get(src):
                dc[dst] = overrides[src]
        config["deadlineCloud"] = dc
    return config


# The execution-config fields a deployment may override at registration, and the values each takes.
# `lambdaName` is the Lambda invoke target (executionConfig.lambda.resourceId); the rest are the
# scalar executionConfig fields the generated state machine encodes.
_EXECUTION_CONFIG_OVERRIDE_KEYS = frozenset(
    {"waitForCallback", "taskTimeout", "taskHeartbeatTimeout", "lambdaName"})
_WAIT_FOR_CALLBACK_OVERRIDE_VALUES = ("Enabled", "Disabled")


def apply_execution_config_overrides(execution_config, execution_config_overrides):
    """Apply a deployment's registration-time executionConfig overrides on top of the bundle's own
    (and the injected resource values), so one shipped bundle can register with a different execution
    config per deployment. Returns a NEW dict; inputs are not mutated. An absent or empty override map
    returns the config unchanged, so a registration that declares none sends exactly the request it
    always did.

    ``execution_config_overrides`` keys: waitForCallback ("Enabled"|"Disabled"), taskTimeout,
    taskHeartbeatTimeout (seconds, as a string or a number; "" clears the value: no heartbeat, and for
    taskTimeout the platform default of 24 hours), lambdaName (the
    Lambda invoke target; Lambda execution type only). A key outside that set, a wrong type or an
    unknown waitForCallback value raises VamsSchemaError before any cross-call. A value of None is
    treated as absent. The pipeline service validates the resulting config again when it saves it."""
    if not execution_config_overrides:
        return execution_config
    if not isinstance(execution_config_overrides, dict):
        raise VamsSchemaError("executionConfigOverrides must be a JSON object")
    unknown = sorted(set(execution_config_overrides) - _EXECUTION_CONFIG_OVERRIDE_KEYS)
    if unknown:
        raise VamsSchemaError(
            f"executionConfigOverrides has unknown key(s) {unknown}; "
            f"allowed: {sorted(_EXECUTION_CONFIG_OVERRIDE_KEYS)}")

    config = dict(execution_config or {})
    for key, value in execution_config_overrides.items():
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            raise VamsSchemaError(f"executionConfigOverrides.{key} must be a string or a number")
        value = str(value)
        if key == "waitForCallback":
            if value not in _WAIT_FOR_CALLBACK_OVERRIDE_VALUES:
                raise VamsSchemaError(
                    "executionConfigOverrides.waitForCallback must be one of: "
                    f"{', '.join(_WAIT_FOR_CALLBACK_OVERRIDE_VALUES)}")
            config["waitForCallback"] = value
        elif key == "lambdaName":
            if config.get("executionType", "Lambda") != "Lambda":
                raise VamsSchemaError(
                    "executionConfigOverrides.lambdaName applies to the Lambda execution type only")
            if not value:
                raise VamsSchemaError("executionConfigOverrides.lambdaName must not be empty")
            lam = dict(config.get("lambda") or {})
            lam["resourceId"] = value
            config["lambda"] = lam
        else:  # taskTimeout / taskHeartbeatTimeout
            config[key] = value
    return config


def _fill_system_config_defaults(declared, defaults):
    """A bundle's partial systemConfig, completed with the builder defaults for every field it omits.

    Both the pipeline and workflow records store systemConfig WHOLESALE — create/update replace the
    field rather than merging it — so a bundle that declares only some fields would otherwise persist a
    partial block, and adding a new systemConfig field later would silently change the stored meaning
    of every existing bundle. Filling here keeps a bundle's declaration authoritative for what it says
    while making omissions explicitly the documented defaults, so a new field is inert for bundles
    written before it existed.

    Nested boolean maps (`assetScope`, `metadataInputs`) and `inputFileFilters` are filled key-by-key
    for the same reason: a partial `{"wholeAsset": true}` should not drop the other three scope rules.
    A declared `assetScope` shorthand suppresses its canonical counterpart's default, since both
    spellings mean the same thing and supplying both would let the default contradict the declaration.

    `declared` is not mutated; a `None`/empty declaration yields the defaults unchanged.
    """
    merged = dict(defaults)
    for key, declared_value in (declared or {}).items():
        merged[key] = declared_value
    for key, default_value in defaults.items():
        declared_value = (declared or {}).get(key)
        if not isinstance(default_value, dict) or not isinstance(declared_value, dict):
            continue
        nested = dict(default_value)
        if key == "assetScope":
            for shorthand, canonical in _ASSET_SCOPE_SHORTHAND.items():
                if shorthand in declared_value:
                    nested.pop(canonical, None)
        nested.update(declared_value)
        merged[key] = nested
    return merged


def _pipeline_system_config(pipeline):
    """The pipeline systemConfig to store: what the bundle declares, defaults for the rest."""
    from common.workflows.pipelineRecords import build_pipeline_system_config
    return _fill_system_config_defaults(
        pipeline.get("systemConfig") or {}, build_pipeline_system_config())


def apply_launch_rate_override(system_config, launch_rate_override):
    """Apply a deployment's `launchRate` to a workflow systemConfig about to be stored. Returns a NEW dict;
    the input is not mutated. An absent or empty override returns the config unchanged, so a registration
    that names none sends exactly the request it always did.

    The override is deploy-owned like the other registration-time overrides: it replaces whatever the
    bundle declares, and is re-asserted on every deploy. The block is stored with the fields that are
    positive whole numbers (`launchThrottle.parse_launch_rate` reads an absent field as unlimited); an
    override with no positive field removes the key, which is how a limit set by an earlier deploy goes
    away. A field outside the two limits or a value that is not a whole number from 0 to MAX_LAUNCH_RATE
    raises VamsSchemaError before any cross-call."""
    if not launch_rate_override:
        return system_config
    from common.workflows import launchThrottle as lt
    if not isinstance(launch_rate_override, dict):
        raise VamsSchemaError("launchRateOverride must be a JSON object")
    try:
        lt.validate_launch_rate({lt.LAUNCH_RATE_KEY: launch_rate_override})
    except ValueError as e:
        raise VamsSchemaError(f"launchRateOverride: {e}")
    block = {field: launch_rate_override[field] for field in lt.LAUNCH_RATE_FIELDS
             if isinstance(launch_rate_override.get(field), int) and launch_rate_override[field] > 0}
    config = {key: value for key, value in system_config.items() if key != lt.LAUNCH_RATE_KEY}
    if block:
        config[lt.LAUNCH_RATE_KEY] = block
    return config


def _workflow_system_config(workflow, launch_rate_override=None):
    """The workflow systemConfig to store: what the bundle declares, defaults for the rest, then the
    deployment's launch rate override."""
    from common.workflows.workflowRecords import build_workflow_system_config
    return apply_launch_rate_override(_fill_system_config_defaults(
        workflow.get("systemConfig") or {}, build_workflow_system_config()), launch_rate_override)


def _pipeline_create_body(pipeline, database_id, pipeline_id, execution_config):
    return {
        "databaseId": database_id,
        "pipelineId": pipeline_id,
        "pipelineName": pipeline.get("pipelineName") or pipeline_id,
        "category": pipeline.get("category", "") or "",
        "description": pipeline.get("description", "") or "",
        "executionConfig": execution_config,
        "systemConfig": _pipeline_system_config(pipeline),
        "enabled": pipeline.get("enabled", True),
        "isSystem": _is_system(pipeline, "pipeline"),
    }


def _pipeline_update_body(pipeline, execution_config):
    # Update omits ids (path-scoped) and always re-enables (re-register unarchive/enable, decision 12).
    return {
        "pipelineName": pipeline.get("pipelineName"),
        "category": pipeline.get("category", "") or "",
        "description": pipeline.get("description", "") or "",
        "executionConfig": execution_config,
        "systemConfig": _pipeline_system_config(pipeline),
        "enabled": True,
        "isSystem": _is_system(pipeline, "pipeline"),
    }


def _template_create_body(template, template_id):
    return {
        "templateId": template_id,
        "templateName": template.get("templateName") or template_id,
        "description": template.get("description", "") or "",
        "configFormat": template.get("configFormat", "json") or "json",
        "configBody": template.get("configBody", "") or "",
        "webFormJson": template.get("webFormJson", "") or "",
        "allowCustomEdit": bool(template.get("allowCustomEdit", False)),
        "inputInstructions": template.get("inputInstructions", "") or "",
        "overrides": template.get("overrides", {}) or {},
        "tagSchema": template.get("tagSchema"),
        # The pipeline's default template is auto-selected at execute time, which is what lets a
        # requireTemplate pipeline run without the caller naming a template.
        "isDefault": bool(template.get("isDefault", False)),
    }


def _workflow_create_body(workflow, database_id, workflow_id, pipeline_database_id, pipeline_id,
                          launch_rate_override=None):
    # A built-in workflow references its one pipeline by default; an explicit specifiedPipelines list
    # in the schema (multi-pipeline built-ins) wins.
    specified = workflow.get("specifiedPipelines")
    if not specified:
        specified = [{"pipelineDatabaseId": pipeline_database_id, "pipelineId": pipeline_id}]
    return {
        "databaseId": database_id,
        "workflowId": workflow_id,
        "workflowName": workflow.get("workflowName") or workflow_id,
        "category": workflow.get("category", "") or "",
        "description": workflow.get("description", "") or "",
        "specifiedPipelines": specified,
        "systemConfig": _workflow_system_config(workflow, launch_rate_override),
        "subDashboardUrl": workflow.get("subDashboardUrl", "") or "",
        "isSystem": _is_system(workflow, "workflow"),
    }


def _workflow_update_body(workflow, pipeline_database_id, pipeline_id, launch_rate_override=None):
    specified = workflow.get("specifiedPipelines")
    if not specified:
        specified = [{"pipelineDatabaseId": pipeline_database_id, "pipelineId": pipeline_id}]
    body = {
        "workflowName": workflow.get("workflowName"),
        "category": workflow.get("category", "") or "",
        "description": workflow.get("description", "") or "",
        "specifiedPipelines": specified,
        "subDashboardUrl": workflow.get("subDashboardUrl", "") or "",
        "enabled": True,
        "isSystem": _is_system(workflow, "workflow"),
    }
    # systemConfig is always sent FILLED — the bundle's declaration plus the defaults for whatever it
    # omits. Sending the raw `{}` of a bundle that declares nothing is what once blanked the stored
    # block on every redeploy (update_workflow stores the field verbatim), and merely OMITTING it
    # instead left rows already blanked that way stuck empty, since nothing ever rewrote them. Sending
    # the completed block makes registration idempotent and self-healing: after any deploy the stored
    # row equals declaration + current defaults, which is what keeps a newly-added field from changing
    # an existing bundle's meaning. A built-in's systemConfig is therefore deploy-owned; an operator
    # edit to one is re-asserted on the next deploy.
    body["systemConfig"] = _workflow_system_config(workflow, launch_rate_override)
    return body


def _trigger_body(trigger, trigger_enabled_override=None, exclude_asset_capabilities=None):
    # `enabled` comes from the schema by default; a deploy-time override (the pipeline's
    # autoRegisterAutoTriggerOnFileUpload config) wins when supplied, so a built-in ships its trigger
    # definition (filters + default templates) but only auto-fires when the deployment opts in.
    enabled = trigger.get("enabled", True)
    if trigger_enabled_override is not None:
        enabled = bool(trigger_enabled_override)
    body = {
        "inputFileFilters": trigger.get("inputFileFilters", {}) or {},
        "defaultTemplateIds": trigger.get("defaultTemplateIds", {}) or {},
        "enabled": enabled,
    }
    # Deploy-time exclusions: sent for every workflow a deployment names (an empty list removes the
    # exclusion), and left out for any other, whose request is exactly what it was without the field.
    if exclude_asset_capabilities is not None:
        body["excludeAssetCapabilities"] = list(exclude_asset_capabilities)
    return body


def unknown_bundle_keys(bundle):
    """Every key a bundle declares that no create/update body reads, as sorted dotted paths
    (``workflow.triggers[0].fileFilters``). The interiors of ``systemConfig`` / ``executionConfig`` /
    a template's ``overrides`` are not walked: those blocks are copied through to the request models,
    which police their own keys. Any shape is tolerated — a malformed bundle yields the keys that are
    visible rather than raising, so the structural errors build_import_requests raises stay the ones a
    caller sees."""
    if not isinstance(bundle, dict):
        return []
    unknown = [key for key in bundle if key not in _BUNDLE_KEYS]
    for section, allowed in (("pipeline", _PIPELINE_KEYS), ("workflow", _WORKFLOW_KEYS)):
        block = bundle.get(section)
        if isinstance(block, dict):
            unknown.extend(f"{section}.{key}" for key in block if key not in allowed)
    templates = bundle.get("templates")
    if isinstance(templates, list):
        for index, template in enumerate(templates):
            if isinstance(template, dict):
                unknown.extend(f"templates[{index}].{key}" for key in template
                               if key not in _TEMPLATE_KEYS)
    workflow = bundle.get("workflow")
    triggers = workflow.get("triggers") if isinstance(workflow, dict) else None
    if isinstance(triggers, list):
        for index, trigger in enumerate(triggers):
            if isinstance(trigger, dict):
                unknown.extend(f"workflow.triggers[{index}].{key}" for key in trigger
                               if key not in _TRIGGER_KEYS)
    return sorted(unknown)


def resolve_ids(bundle, id_overrides=None):
    """Resolve the effective pipeline/workflow/database ids for a bundle, applying deploy-time id
    overrides (built-ins keep known ids for external references). Returns
    (pipeline_database_id, pipeline_id, workflow_database_id, workflow_id). Built-ins are GLOBAL by
    default; a bundle/override may set a specific database. Raises VamsSchemaError when a required id
    cannot be resolved (no schema value and no override)."""
    overrides = id_overrides or {}
    pipeline = bundle.get("pipeline") or {}
    workflow = bundle.get("workflow") or {}

    pipeline_database_id = (overrides.get("pipelineDatabaseId")
                            or pipeline.get("databaseId") or GLOBAL_DATABASE)
    pipeline_id = overrides.get("pipelineId") or pipeline.get("pipelineId")
    if not pipeline_id:
        raise VamsSchemaError("pipeline: a pipelineId is required (schema value or id override)")

    workflow_database_id = (overrides.get("workflowDatabaseId")
                            or workflow.get("databaseId") or GLOBAL_DATABASE)
    workflow_id = overrides.get("workflowId") or workflow.get("workflowId") or pipeline_id
    return pipeline_database_id, pipeline_id, workflow_database_id, workflow_id


def build_import_requests(bundle, resource_overrides=None, id_overrides=None,
                          trigger_enabled_override=None, execution_config_overrides=None,
                          trigger_exclusion_overrides=None, launch_rate_override=None):
    """Turn a parsed vamsSchema bundle into the ordered list of cross-call request descriptors.

    Order matters: pipeline first (create/update), then its templates (a template references its
    owning pipeline), then the workflow (references the pipeline), then the workflow's triggers
    (reference the workflow). Each descriptor is
      {target, method, path, pathParameters, createBody, updateBody?, existsPath?}
    where the lambda probes ``existsPath`` (GET) to choose create (POST) vs update (PUT). Templates
    and triggers use PUT-idempotent set semantics where the service supports it; pipelines/workflows
    use create-then-update.

    ``trigger_enabled_override`` (deploy-time) forces every trigger's ``enabled`` flag when not None,
    so a built-in ships its trigger definition but only auto-fires when the deployment opts in (the
    pipeline's autoRegisterAutoTriggerOnFileUpload config). None leaves the schema value intact.

    ``trigger_exclusion_overrides`` (deploy-time, optional) maps a workflow id to the asset capability
    ids its fileUpload triggers exclude (`excludeAssetCapabilities`). A workflow named in it gets the
    list on every trigger request, an empty list when the contributing feature is off, so the value is
    re-asserted and removed on each deploy like the other deploy-owned values; a workflow not named gets
    no field, and None or empty leaves every request exactly as without it.

    ``launch_rate_override`` (deploy-time, optional) is the `launchRate` of the registered workflow's
    systemConfig (`{"perAssetPerMinute": n, "perWorkflowPerMinute": n}`), applied by
    ``apply_launch_rate_override``. A system workflow is read-only through the API, so this is how a
    deployment limits the launches of a shipped workflow; None or empty leaves every request as it was.

    ``execution_config_overrides`` (deploy-time, optional) overrides waitForCallback, taskTimeout,
    taskHeartbeatTimeout and the Lambda name in the pipeline executionConfig, so a deployment can
    register an existing bundle with a different execution config (see
    ``apply_execution_config_overrides``). None or empty leaves the request exactly as without it.

    Only ``pipeline`` is required. ``workflow``/``templates`` are optional (minimal-required
    ingestion). Raises VamsSchemaError on a structurally invalid bundle. A key no body reads is
    ignored, so a bundle written against a newer VAMS still registers, but it is logged: the key names
    an author's typo, whose registered record otherwise looks deliberate."""
    if not isinstance(bundle, dict):
        raise VamsSchemaError("vamsSchema bundle must be a JSON object")
    unknown = unknown_bundle_keys(bundle)
    if unknown:
        logger.warning("vamsSchema bundle declares keys that no pipeline/template/workflow/trigger "
                       f"field reads, so they are ignored: {unknown}")
    pipeline = bundle.get("pipeline")
    if not pipeline:
        raise VamsSchemaError("vamsSchema bundle: 'pipeline' is required")
    _require(pipeline, "pipelineName", "pipeline")

    pdb, pid, wdb, wid = resolve_ids(bundle, id_overrides)
    execution_config = _inject_execution_resources(
        pipeline.get("executionConfig", {}), resource_overrides)
    execution_config = apply_execution_config_overrides(execution_config, execution_config_overrides)

    requests = []

    # 1) Pipeline (create when absent, else update + re-enable).
    requests.append({
        "target": TARGET_PIPELINE_SERVICE,
        "kind": "pipeline",
        "id": pid,
        "existsPath": f"/database/{pdb}/pipelines/{pid}",
        "existsPathParameters": {"databaseId": pdb, "pipelineId": pid},
        "createPath": f"/database/{pdb}/pipelines",
        "createPathParameters": {"databaseId": pdb},
        "updatePath": f"/database/{pdb}/pipelines/{pid}",
        "updatePathParameters": {"databaseId": pdb, "pipelineId": pid},
        "createBody": _pipeline_create_body(pipeline, pdb, pid, execution_config),
        "updateBody": _pipeline_update_body(pipeline, execution_config),
    })

    # 2) Templates (optional). Each is scoped to the owning pipeline; the template service is
    #    create(POST)/update(PUT) keyed on templateId under the pipeline.
    templates = bundle.get("templates") or []

    # A requireTemplate pipeline cannot execute unless the caller names a template or the pipeline
    # has a default to auto-select. When the bundle ships exactly one template and marks none as
    # default, that single template is the only possible choice, so promote it.
    if (
        len(templates) == 1
        and (pipeline.get("systemConfig") or {}).get("requireTemplate")
        and not any(t.get("isDefault") for t in templates)
    ):
        templates = [{**templates[0], "isDefault": True}]

    for template in templates:
        _require(template, "templateName", "template")
        tpl_id = template.get("templateId")
        if not tpl_id:
            raise VamsSchemaError("template: a templateId is required for a built-in template")
        requests.append({
            "target": TARGET_TEMPLATE_SERVICE,
            "kind": "template",
            "id": tpl_id,
            "existsPath": f"/database/{pdb}/pipelines/{pid}/templates/{tpl_id}",
            "existsPathParameters": {"databaseId": pdb, "pipelineId": pid, "templateId": tpl_id},
            "createPath": f"/database/{pdb}/pipelines/{pid}/templates",
            "createPathParameters": {"databaseId": pdb, "pipelineId": pid},
            "updatePath": f"/database/{pdb}/pipelines/{pid}/templates/{tpl_id}",
            "updatePathParameters": {"databaseId": pdb, "pipelineId": pid, "templateId": tpl_id},
            "createBody": _template_create_body(template, tpl_id),
            "updateBody": _template_create_body(template, tpl_id),
        })

    # 3) Workflow (optional but usual — one built-in workflow per pipeline).
    workflow = bundle.get("workflow")
    if workflow:
        _require(workflow, "workflowName", "workflow")
        requests.append({
            "target": TARGET_WORKFLOW_SERVICE,
            "kind": "workflow",
            "id": wid,
            "existsPath": f"/database/{wdb}/workflows/{wid}",
            "existsPathParameters": {"databaseId": wdb, "workflowId": wid},
            "createPath": f"/database/{wdb}/workflows",
            "createPathParameters": {"databaseId": wdb},
            "updatePath": f"/database/{wdb}/workflows/{wid}",
            "updatePathParameters": {"databaseId": wdb, "workflowId": wid},
            "createBody": _workflow_create_body(workflow, wdb, wid, pdb, pid, launch_rate_override),
            "updateBody": _workflow_update_body(workflow, pdb, pid, launch_rate_override),
        })

        # 4) Triggers (optional; PUT-idempotent set on the workflow).
        for trigger in workflow.get("triggers") or []:
            trigger_type = _require(trigger, "triggerType", "trigger")
            requests.append({
                "target": TARGET_TRIGGER_SERVICE,
                "kind": "trigger",
                "id": trigger_type,
                "setPath": f"/database/{wdb}/workflows/{wid}/triggers/{trigger_type}",
                "setPathParameters": {"databaseId": wdb, "workflowId": wid, "triggerType": trigger_type},
                "setBody": _trigger_body(
                    trigger, trigger_enabled_override,
                    (trigger_exclusion_overrides or {}).get(wid)),
            })

    return requests


def collect_ids(bundle, id_overrides=None):
    """Return {pipelineDatabaseId, pipelineId, workflowDatabaseId, workflowId} for a bundle — used by
    the CR to stamp the CloudFormation physical id and to drive DELETE (archive) of the built-in."""
    pdb, pid, wdb, wid = resolve_ids(bundle, id_overrides)
    return {
        "pipelineDatabaseId": pdb, "pipelineId": pid,
        "workflowDatabaseId": wdb, "workflowId": wid,
    }
