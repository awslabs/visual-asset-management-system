# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Workflow CRUD service.

Handles the database-scoped workflow endpoints:
  GET    /workflows                                  list all workflows (Casbin-filtered)
  POST   /database/{databaseId}/workflows            create a workflow
  GET    /database/{databaseId}/workflows            list a database's workflows
  GET    /database/{databaseId}/workflows/{workflowId}   details (+ its triggers)
  PUT    /database/{databaseId}/workflows/{workflowId}   update / enable-disable
  DELETE /database/{databaseId}/workflows/{workflowId}   archive (soft delete)

Two-tier Casbin: Tier-1 (enforceAPI) gates the route; Tier-2 (enforce on the workflow object, now
carrying category + name) gates the specific workflow, and every referenced pipeline is authorized
(GET) + database-scope-checked at create/update. Workflows are database-scoped rows (PK databaseId,
SK workflowId) in WorkflowStorageTableV2 and are never hard-deleted — DELETE sets archived=true and
removes the workflow's trigger rows, so an archived workflow stops firing on uploads.

Create/update assemble the Step Functions ASL from the referenced pipeline records (mapping each
pipeline's executionConfig to the shape the shared generator reads) and (re)deploy the state machine.
Create/update also return a non-fatal warnings[] array from the workflow<->pipeline save-consistency
checks (executionValidation.validate_workflow_save).
"""

import json
import os
from datetime import datetime, timezone, timedelta

import boto3
import botocore.exceptions
from boto3.dynamodb.conditions import Key, Attr
from botocore.paginate import TokenEncoder
from botocore.config import Config
from aws_lambda_powertools.utilities.typing import LambdaContext
from aws_lambda_powertools.utilities.parser import ValidationError

from common.validators import validate
from common.resourceNames import get_table_name, ResourceKeys
from common.auth.apiEvent import normalize_event
from common.dynamodb import validate_pagination_info, to_update_expr, batch_get_items
from common.pagingToken import bind_request, issue_token, read_optional_token
from handlers.auth import request_to_claims
from handlers.authz import CasbinEnforcer
from customLogging.logger import safeLogger
from common.eventLogSummary import event_log_summary
from customLogging.auditLogging import audited_handler, log_action, log_actions
from models.common import (
    APIGatewayProxyResponseV2,
    success,
    validation_error,
    authorization_error,
    internal_error,
    general_error,
    VAMSGeneralErrorResponse,
    validation_error_message,
)
from models.workflows import (
    CreateWorkflowRequestModel,
    UpdateWorkflowRequestModel,
    WorkflowResponseModel,
    GetWorkflowsResponseModel,
)
from common.workflows import workflowRecords as wr
from common.workflows import pipelineRecords as pr
from common.workflows import executionValidation as ev
from common.workflows import workflowAsl
from common.workflows.systemRecords import (
    import_call_is_system,
    is_schema_import_call,
    system_update_allowed_fields,
    system_workflow_update_refusal,
    SYSTEM_UPDATE_ALLOWED_FIELDS,
    SYSTEM_WORKFLOW_ARCHIVE_MESSAGE,
)
from common.constants import SYSTEM_USER_ID

logger = safeLogger(service_name="WorkflowService")

retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})
dynamodb = boto3.resource("dynamodb", config=retry_config)

try:
    workflow_table_name = get_table_name(ResourceKeys.WORKFLOW_STORAGE_TABLE_V2)
    triggers_table_name = get_table_name(ResourceKeys.WORKFLOW_TRIGGERS_STORAGE_TABLE)
    pipeline_table_name = get_table_name(ResourceKeys.PIPELINE_STORAGE_TABLE_V2)
    templates_table_name = get_table_name(ResourceKeys.PIPELINE_TEMPLATES_STORAGE_TABLE)
    workflow_execution_table_name = get_table_name(ResourceKeys.WORKFLOW_EXECUTIONS_STORAGE_TABLE_V2)
except Exception as e:
    logger.exception("Failed resolving resource names")
    raise e

# GSI (PK "workflowDatabaseId:workflowId", SK executionStartDate) used to COUNT a workflow's
# executions without a scan; the SK lets the count be bounded to recent executions.
WORKFLOW_EXECUTIONS_BY_WORKFLOW_GSI = "WorkflowExecutionsByWorkflowGSI"

# The list response's executionCount is a RECENT count — executions started within this many days —
# not the workflow's lifetime total. The window is what bounds the COUNT query: an unbounded count
# pages 1 MB of index at a time, so a heavily-used workflow would cost many round trips per listed row
# and a page of 500 workflows would not complete. Every surface that shows the value labels it as this
# window.
EXECUTION_COUNT_LOOKBACK_DAYS = 90

# Ceiling on the number of workflows one list page accumulates, regardless of the caller's
# maxItems/pageSize. Each returned workflow costs one COUNT query for its executionCount, so this
# bounds the per-request query fan-out; callers read the rest of the set through NextToken.
MAX_LIST_PAGE_ITEMS = 500

# Byte budget for one list page, measured over the serialized response items. The row cap alone does
# not bound the response: a workflow row carries specifiedPipelines, systemConfig and the computed
# aggregate filters, so a page at the row cap ranges from tens of KB to past the 6 MB Lambda
# synchronous-response limit — which fails the whole request with a 502 carrying no body and no
# NextToken, leaving the caller unable to page past it. The page stops accumulating at this budget and
# continues from the last row it kept.
MAX_LIST_PAGE_BYTES = 4 * 1024 * 1024

OBJECT_TYPE_WORKFLOW = "workflow"
OBJECT_TYPE_PIPELINE = "pipeline"
GLOBAL_DATABASE = "GLOBAL"

# Page cap for the cross-database id-uniqueness lookup (see pipelineService.MAX_ID_LOOKUP_PAGES).
MAX_ID_LOOKUP_PAGES = 50

# Internal actions other VAMS Lambdas invoke directly. An event is dispatched to one only when it
# carries the top-level INTERNAL_ACTION_KEY, a SYSTEM_USER lambdaCrossCall identity and no
# requestContext. API Gateway builds every proxy event with a requestContext and cannot add top-level
# keys, so no API route reaches these actions. Neither action changes anything a workflow's author
# wrote: both regenerate the state machine from the stored step list and the pipelines' current
# records.
INTERNAL_ACTION_KEY = wr.INTERNAL_ACTION_KEY
INTERNAL_ACTION_REFRESH_PIPELINE_REFERENCES = wr.INTERNAL_ACTION_REFRESH_PIPELINE_REFERENCES
INTERNAL_ACTION_REDEPLOY_WORKFLOW = wr.INTERNAL_ACTION_REDEPLOY_WORKFLOW
SYSTEM_USER = SYSTEM_USER_ID

# Page size for the referencing-workflow walk behind refreshPipelineReferences. The walk itself is
# not capped: every workflow that references the changed pipeline is redeployed.
REFERENCING_WORKFLOW_PAGE_SIZE = 200

# How many times a redeploy re-reads the workflow after another writer redeployed it first.
MAX_REDEPLOY_WRITE_ATTEMPTS = 3


def _workflow_table():
    return dynamodb.Table(workflow_table_name)


def _triggers_table():
    return dynamodb.Table(triggers_table_name)


def _pipeline_table():
    return dynamodb.Table(pipeline_table_name)


def _templates_table():
    return dynamodb.Table(templates_table_name)


def _execution_count(database_id, workflow_id):
    """Count of RECENT executions for one workflow (started within EXECUTION_COUNT_LOOKBACK_DAYS) via
    a COUNT query on the by-workflow GSI (no item read, no scan). The GSI sort key is
    executionStartDate, so the recency window is a key-condition range — the count stays meaningful
    as history grows and the query stays bounded. Pages through Count (DynamoDB caps a COUNT query at
    1MB of scanned index per page). Best-effort: returns None on any error so a count failure never
    breaks the workflow listing.

    This is NOT the workflow's lifetime total: a workflow last run before the window counts 0 here
    while its executions are still listable through GET /workflows/executions with an explicit
    filterStartDate. Callers presenting the number must name the window."""
    composite = f"{database_id}:{workflow_id}"
    cutoff = (datetime.now(timezone.utc)
              - timedelta(days=EXECUTION_COUNT_LOOKBACK_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        table = dynamodb.Table(workflow_execution_table_name)
        total = 0
        kwargs = {
            "IndexName": WORKFLOW_EXECUTIONS_BY_WORKFLOW_GSI,
            "KeyConditionExpression": (Key("workflowDatabaseId:workflowId").eq(composite)
                                       & Key("executionStartDate").gte(cutoff)),
            "Select": "COUNT",
        }
        while True:
            resp = table.query(**kwargs)
            total += resp.get("Count", 0)
            if "LastEvaluatedKey" not in resp:
                break
            kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]
        return total
    except Exception as e:
        logger.warning(f"Execution count failed for {composite}: {e}")
        return None


#######################
# Casbin helpers
#######################

def _workflow_casbin_object(item):
    obj = dict(item)
    obj["object__type"] = OBJECT_TYPE_WORKFLOW
    obj.setdefault("name", item.get("workflowName", ""))
    return obj


def _enforce_workflow(claims_and_roles, item, action):
    if claims_and_roles and len(claims_and_roles["tokens"]) > 0:
        return CasbinEnforcer(claims_and_roles).enforce(_workflow_casbin_object(item), action)
    return False


def _enforce_missing_workflow(claims_and_roles, database_id, workflow_id, action):
    """Tier-2 check for a workflow row that does not exist, run against a provisional record carrying
    only the path-scoped ids. Callers run this before returning 404, so the 404 is answered only to a
    caller the check allows."""
    return _enforce_workflow(
        claims_and_roles, {"databaseId": database_id, "workflowId": workflow_id}, action)


#######################
# Pipeline resolution (for authorization, save-validation, and ASL generation)
#######################

def _get_pipeline_record(pipeline_database_id, pipeline_id, consistent_read=False):
    """The pipeline row, or None. `consistent_read` makes the read strongly consistent, for a caller
    that must see a write made just before it was invoked."""
    kwargs = {"Key": {"databaseId": pipeline_database_id, "pipelineId": pipeline_id}}
    if consistent_read:
        kwargs["ConsistentRead"] = True
    return _pipeline_table().get_item(**kwargs).get("Item")


def _resolve_referenced_pipelines(workflow_database_id, specified_pipelines, claims_and_roles):
    """Resolve + authorize each referenced pipeline. Returns (error_response_or_None, records) where
    records is a list of (ref, pipeline_record) in workflow order. Enforces database scope (GLOBAL
    workflow -> only GLOBAL pipelines; database workflow -> GLOBAL or same-database pipelines) and
    Tier-2 GET on each pipeline object."""
    records = []
    for ref in specified_pipelines:
        pipeline_db = ref.pipelineDatabaseId or workflow_database_id
        # Database-scope rule (mirrors V1 authorize_pipelines). Log the specific ids/databases for
        # debugging; return a generic message that does not echo caller input or other databases'
        # ids (Rule 11).
        if workflow_database_id == GLOBAL_DATABASE and pipeline_db != GLOBAL_DATABASE:
            logger.info(f"GLOBAL workflow references non-GLOBAL pipeline "
                        f"{pipeline_db}:{ref.pipelineId}")
            return validation_error(body={
                "message": "A GLOBAL workflow may only reference GLOBAL pipelines."}), None
        if (workflow_database_id != GLOBAL_DATABASE
                and pipeline_db not in (GLOBAL_DATABASE, workflow_database_id)):
            logger.info(f"Workflow database {workflow_database_id} references out-of-scope pipeline "
                        f"{pipeline_db}:{ref.pipelineId}")
            return validation_error(body={
                "message": "A workflow may only reference GLOBAL or same-database pipelines."}), None

        record = _get_pipeline_record(pipeline_db, ref.pipelineId)
        if not record:
            logger.info(f"Referenced pipeline {pipeline_db}:{ref.pipelineId} not found")
            return validation_error(status_code=404, body={
                "message": "A referenced pipeline was not found."}), None
        if record.get("archived"):
            logger.info(f"Referenced pipeline {pipeline_db}:{ref.pipelineId} is archived")
            return validation_error(body={
                "message": "A referenced pipeline is archived and cannot be added to a workflow."}), None

        # Tier-2 GET on the pipeline object (surface the flat pipelineExecutionType ABAC field).
        # Absent claims or an empty token list deny: there is no identity to evaluate, and skipping
        # the check would let a workflow reference a pipeline the caller cannot read
        # (backend/CLAUDE.md Rule 4).
        if not claims_and_roles or len(claims_and_roles["tokens"]) == 0:
            return authorization_error(), None
        pobj = dict(record)
        pobj["object__type"] = OBJECT_TYPE_PIPELINE
        pr.apply_pipeline_constraint_fields(pobj, record)
        if not CasbinEnforcer(claims_and_roles).enforce(pobj, "GET"):
            return authorization_error(), None

        records.append((ref, record))
    return None, records


def _template_exists(pipeline_database_id, pipeline_id, template_id):
    return bool(_templates_table().get_item(
        Key={"pipelineDatabaseId:pipelineId": pr.pipeline_composite_key(pipeline_database_id, pipeline_id),
             "templateId": template_id}).get("Item"))


def _check_default_templates(ref_records, stored_refs=None):
    """Check each step's `defaultTemplateId` against the pipeline's templates (#1411).

    Returns (error_response_or_None, warnings). A reference that is new or changed in this save and
    names a template its pipeline does not have is refused with a 400. The caller already passed Tier-2
    GET on the pipeline (_resolve_referenced_pipelines), so naming the template id discloses nothing
    beyond what the pipeline's template list shows. A reference that is unchanged from the stored
    workflow and has since gone stale (the template was deleted) is a warning only, so a rename or an
    unrelated edit still saves, as for an archived pipeline."""
    unchanged = {(ref.get("pipelineDatabaseId", ""), ref.get("pipelineId", ""), ref.get("defaultTemplateId") or "")
                 for ref in (stored_refs or [])}
    warnings = []
    for ref, rec in ref_records:
        template_id = ref.defaultTemplateId or ""
        if not template_id:
            continue
        pipeline_db = rec.get("databaseId", "")
        pipeline_id = rec.get("pipelineId", "")
        if _template_exists(pipeline_db, pipeline_id, template_id):
            continue
        message = f"template '{template_id}' was not found for pipeline '{pipeline_db}:{pipeline_id}'."
        if (pipeline_db, pipeline_id, template_id) in unchanged:
            logger.info(f"Stored default template {template_id} of {pipeline_db}:{pipeline_id} no longer exists")
            warnings.append(f"The default {message}")
            continue
        logger.info(f"Workflow save names unknown default template {template_id} for "
                    f"{pipeline_db}:{pipeline_id}")
        return validation_error(body={"message": f"The default {message}"}), warnings
    return None, warnings


#######################
# Data operations
#######################

def _aggregate_fields(item, pipeline_system_configs):
    """The display-only aggregates for a workflow response. `pipeline_system_configs` is the ordered
    list of the referenced pipelines' systemConfig dicts; pass None to omit the aggregates entirely
    (rather than computing them from an empty list, which would misreport an open restriction)."""
    if pipeline_system_configs is None:
        return {}
    wsc = item.get("systemConfig", {}) or {}
    return {
        "aggregateWorkflowPipelineInputFileFilters":
            ev.aggregate_input_file_filters(wsc, pipeline_system_configs),
        "aggregateWorkflowPipelineMetadataInputs":
            ev.aggregate_metadata_inputs(wsc, pipeline_system_configs),
    }


def _item_to_response(item, triggers=None, warnings=None, execution_count=None,
                      pipeline_system_configs=None, trigger_summary=None):
    summary = trigger_summary or {}
    return WorkflowResponseModel(
        **_aggregate_fields(item, pipeline_system_configs),
        triggerCount=summary.get("triggerCount"),
        triggersEnabledCount=summary.get("triggersEnabledCount"),
        databaseId=item.get("databaseId", ""),
        workflowId=item.get("workflowId", ""),
        workflowName=item.get("workflowName", ""),
        category=item.get("category", ""),
        description=item.get("description", ""),
        workflow_arn=item.get("workflow_arn", ""),
        aslSchemaVersion=item.get("aslSchemaVersion", ""),
        specifiedPipelines=item.get("specifiedPipelines", []),
        systemConfig=item.get("systemConfig", {}),
        subDashboardUrl=item.get("subDashboardUrl", ""),
        enabled=item.get("enabled", True),
        archived=item.get("archived", False),
        isSystem=bool(item.get("isSystem", False)),
        dateCreated=item.get("dateCreated", ""),
        dateModified=item.get("dateModified", ""),
        createdBy=item.get("createdBy", ""),
        modifiedBy=item.get("modifiedBy", ""),
        schemaVersion=item.get("schemaVersion", 1),
        deploymentStale=item.get("deploymentStale") or None,
        deploymentStaleReason=(item.get("deploymentStaleReason") or None)
        if item.get("deploymentStale") else None,
        triggers=triggers,
        warnings=warnings,
        executionCount=execution_count,
    )


def get_workflow_item(database_id, workflow_id, consistent_read=False):
    """The workflow row, or None. `consistent_read` makes the read strongly consistent."""
    kwargs = {"Key": {"databaseId": database_id, "workflowId": workflow_id}}
    if consistent_read:
        kwargs["ConsistentRead"] = True
    return _workflow_table().get_item(**kwargs).get("Item")


def _write_workflow_updates(database_id, workflow_id, updates, condition=None):
    """SET only the attributes a request changed on an existing workflow row.

    Update and archive both read the row, mutate it in memory, and can then spend seconds elsewhere
    (update redeploys the state machine) before the write lands, so writing the whole item back
    carries every attribute of that stale snapshot with it and reverts whatever another writer
    changed in between — an archive erased by a concurrent pipeline-set update, or that update
    reverted by a concurrent archive while its freshly deployed state machine stays deployed. A
    targeted SET touches only the attributes the caller supplied, so the two writes merge instead of
    overwriting each other; the existence condition keeps update_item from creating a row that is no
    longer there. `condition` is ANDed onto it.

    Returns False when the condition fails (nothing was written)."""
    keys_map, values_map, expr = to_update_expr(updates)
    write_condition = Attr("workflowId").exists()
    if condition is not None:
        write_condition = write_condition & condition
    try:
        _workflow_table().update_item(
            Key={"databaseId": database_id, "workflowId": workflow_id},
            UpdateExpression=expr,
            ExpressionAttributeNames=keys_map,
            ExpressionAttributeValues=values_map,
            ConditionExpression=write_condition,
        )
        return True
    except botocore.exceptions.ClientError as e:
        if e.response.get("Error", {}).get("Code", "") != "ConditionalCheckFailedException":
            raise
        logger.info(f"Workflow {database_id}:{workflow_id} changed or no longer exists; "
                    "nothing written")
        return False


#######################
# State machine deployment
#######################

def _ref_identity(ref):
    """(pipeline composite, jobName) for a request ref model or a stored ref dict."""
    if isinstance(ref, dict):
        composite = (ref.get("pipelineDatabaseId:pipelineId")
                     or f"{ref.get('pipelineDatabaseId', '')}:{ref.get('pipelineId', '')}")
        return composite, ref.get("jobName", "") or ""
    return None, getattr(ref, "jobName", "") or ""


def _same_steps(stored_refs, ref_records):
    """Whether ref_records are the stored workflow's steps, in the same order with the same job
    names — the case in which a redeploy keeps the stored jobNames instead of generating new ones."""
    stored = [_ref_identity(ref) for ref in stored_refs or []]
    current = [(f"{rec.get('databaseId', '')}:{rec.get('pipelineId', '')}", _ref_identity(ref)[1])
               for ref, rec in ref_records]
    return bool(stored) and stored == current


def _deploy_fields(database_id, workflow_id, ref_records, item=None):
    """Deploy a workflow's state machine from (ref, pipeline record) pairs and return the workflow
    attributes that describe the deployment. Every path that (re)deploys a workflow — create, update,
    a pipeline-change refresh, and the launch-time check — goes through here, so the state machine,
    the version a launch starts on, the job names and the per-pipeline fingerprints are always
    written together.

    The stored jobNames are kept when the steps are unchanged, so an execution that read them just
    before a redeploy still reconstructs the output prefixes the definition uses. Raises on a deploy
    failure."""
    item = item or {}
    stored_job_names = (item.get("jobNames")
                        if _same_steps(item.get("specifiedPipelines"), ref_records) else None)
    workflow_arn, job_names, version_arn = workflowAsl.deploy_state_machine(
        database_id, workflow_id, ref_records, existing_arn=item.get("workflow_arn", ""),
        job_names=stored_job_names, recorded_version_arn=item.get("workflowVersionArn", ""))
    return {
        "workflow_arn": workflow_arn or item.get("workflow_arn", ""),
        "workflowVersionArn": version_arn or "",
        "jobNames": job_names or [],
        "pipelineFingerprints": workflowAsl.workflow_pipeline_fingerprints(
            [rec for _ref, rec in ref_records]),
        # The schema the definition was generated with; an older one is redeployed at next launch.
        "aslSchemaVersion": str(workflowAsl.ASL_SCHEMA_VERSION),
        # The maximum output-ingestion wait the definition was generated with (compared by the
        # deployment check, like the schema version).
        "outputIngestionWaitHours": str(workflowAsl._max_wait_hours()),
        "deploymentRevision": int(item.get("deploymentRevision") or 0) + 1,
        "deploymentStale": False,
        "deploymentStaleReason": "",
    }


def deployment_is_stale(item, pipeline_records):
    """True when the workflow's deployed definition was not built from these pipeline records: no
    published version is recorded (a workflow deployed before versions were published), or a stored
    per-pipeline fingerprint differs from the record's current one (a missing map counts as
    different). A workflow with no steps has nothing deployed and is never stale."""
    if not (item.get("specifiedPipelines") or []):
        return False
    return not workflowAsl.deployment_matches(item, pipeline_records)


def _align_snapshot_records(item, pipeline_records):
    """Pair each stored step with its pipeline record, in workflow order. Returns None when any
    step's pipeline record is absent, since a definition cannot be built without it."""
    by_composite = {f"{rec.get('databaseId', '')}:{rec.get('pipelineId', '')}": rec
                    for rec in pipeline_records or []}
    pairs = []
    for ref in item.get("specifiedPipelines", []) or []:
        composite, _job = _ref_identity(ref)
        if composite not in by_composite:
            return None
        pairs.append((ref, by_composite[composite]))
    return pairs


def _deploy_failure_reason(error):
    """A short reason recorded on a workflow whose redeploy failed. A ValueError from the ASL
    generator already carries a caller-facing message; anything else is named by its error code."""
    if isinstance(error, ValueError):
        return str(error)[:500]
    code = getattr(error, "response", {}).get("Error", {}).get("Code") or type(error).__name__
    return f"The state machine could not be redeployed ({code})."


def _mark_deployment_stale(database_id, workflow_id, reason):
    """Record that a workflow's deployed definition no longer matches its pipelines. Best-effort:
    the launch-time check refuses to run a stale definition either way."""
    try:
        _write_workflow_updates(database_id, workflow_id, {
            "deploymentStale": True,
            "deploymentStaleReason": reason,
            "deploymentStaleDate": pr.iso_now(),
        })
    except Exception:
        logger.exception(f"Could not record the stale deployment of {database_id}:{workflow_id}")


def _deployment_view(item):
    """The deployment attributes the launch-time check needs back from a redeploy."""
    return {
        "workflow_arn": item.get("workflow_arn", ""),
        "workflowVersionArn": item.get("workflowVersionArn", ""),
        "jobNames": list(item.get("jobNames") or []),
        "pipelineFingerprints": dict(item.get("pipelineFingerprints") or {}),
        "aslSchemaVersion": str(item.get("aslSchemaVersion") or ""),
        "outputIngestionWaitHours": str(item.get("outputIngestionWaitHours") or ""),
    }


def redeploy_workflow(database_id, workflow_id, reason=""):
    """Redeploy one workflow from its stored steps and its pipelines' current records when the
    deployed definition is stale. Returns {"outcome": current|redeployed|missing|empty|failed, ...};
    current and redeployed carry the deployment view.

    Both reads are strongly consistent. A pipeline save invokes this path right after its write, and
    the re-read after a lost conditional write must see the other writer's deployment; an eventually
    consistent read in either place can return the previous row and conclude nothing changed.

    The write is conditional on the deploymentRevision this call read, so it never replaces a
    deployment another writer recorded in the meantime; the workflow is then re-read and re-checked.
    A failure is recorded on the workflow (deploymentStale + reason) rather than raised."""
    for _attempt in range(MAX_REDEPLOY_WRITE_ATTEMPTS):
        item = get_workflow_item(database_id, workflow_id, consistent_read=True)
        if not item:
            return {"outcome": "missing"}
        if not (item.get("specifiedPipelines") or []):
            return {"outcome": "empty"}
        ref_records = _align_snapshot_records(
            item, _resolve_snapshot_pipeline_records(item, consistent_read=True))
        if ref_records is None:
            failure = "A referenced pipeline no longer exists, so the state machine was not redeployed."
            _mark_deployment_stale(database_id, workflow_id, failure)
            return {"outcome": "failed", "reason": failure}
        if not deployment_is_stale(item, [rec for _ref, rec in ref_records]):
            return {"outcome": "current", **_deployment_view(item)}
        try:
            fields = _deploy_fields(database_id, workflow_id, ref_records, item)
        except Exception as e:
            logger.exception(f"Redeploy of workflow {database_id}:{workflow_id} failed ({reason})")
            failure = _deploy_failure_reason(e)
            _mark_deployment_stale(database_id, workflow_id, failure)
            return {"outcome": "failed", "reason": failure}
        read_revision = item.get("deploymentRevision")
        revision_unchanged = (Attr("deploymentRevision").eq(read_revision)
                              if read_revision is not None
                              else Attr("deploymentRevision").not_exists())
        if _write_workflow_updates(database_id, workflow_id, fields, condition=revision_unchanged):
            logger.info(f"Redeployed workflow {database_id}:{workflow_id} ({reason})")
            return {"outcome": "redeployed", **_deployment_view(fields)}
    logger.warning(f"Workflow {database_id}:{workflow_id} kept changing during its redeploy")
    return {"outcome": "failed", "reason": "The workflow changed repeatedly during its redeploy."}


def _referencing_workflow_keys(pipeline_database_id, pipeline_id):
    """(databaseId, workflowId) of every non-archived workflow whose steps include this pipeline.

    Pages the constant-partition by-date GSI to exhaustion with only the match attributes projected.
    Unlike the pipeline-save warning lookup this walk has no cap: each workflow it misses would keep
    its stale definition until its next launch."""
    composite = pr.pipeline_composite_key(pipeline_database_id, pipeline_id)
    keys = []
    kwargs = {
        "IndexName": "WorkflowsByDateGSI",
        "KeyConditionExpression": Key("allListPartition").eq(wr.ALL_WORKFLOWS_LIST_PARTITION),
        "ProjectionExpression": "databaseId, workflowId, specifiedPipelines, #archived",
        "ExpressionAttributeNames": {"#archived": "archived"},
        "Limit": REFERENCING_WORKFLOW_PAGE_SIZE,
    }
    table = _workflow_table()
    while True:
        response = table.query(**kwargs) or {}
        for workflow in response.get("Items", []) or []:
            if workflow.get("archived"):
                continue
            if any(_ref_identity(ref or {})[0] == composite
                   for ref in workflow.get("specifiedPipelines", []) or []):
                keys.append((workflow.get("databaseId", ""), workflow.get("workflowId", "")))
        if "LastEvaluatedKey" not in response:
            return keys
        kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]


def refresh_pipeline_references(pipeline_database_id, pipeline_id, event=None):
    """Redeploy every workflow that references a pipeline whose definition-relevant settings changed.
    The target list is derived here from the stored workflows; the caller names only the pipeline.
    One workflow's failure is recorded on it and does not stop the walk."""
    composite = pr.pipeline_composite_key(pipeline_database_id, pipeline_id)
    keys = _referencing_workflow_keys(pipeline_database_id, pipeline_id)
    outcomes = {}
    for database_id, workflow_id in keys:
        try:
            outcome = redeploy_workflow(
                database_id, workflow_id, reason=f"pipeline {composite} changed")["outcome"]
        except Exception:
            logger.exception(f"Refresh of workflow {database_id}:{workflow_id} failed")
            outcome = "failed"
        outcomes[outcome] = outcomes.get(outcome, 0) + 1
    logger.info(f"Refreshed {len(keys)} workflow(s) referencing {composite}: {outcomes}")
    # AUDIT LOG: system-initiated redeploy of the workflows referencing a changed pipeline.
    log_actions(event or {}, "workflowPipelineRefresh", {
        "pipelineDatabaseId": pipeline_database_id,
        "pipelineId": pipeline_id,
        "workflowCount": len(keys),
        "outcomes": outcomes,
        "operation": "refresh",
    })
    return {"workflowCount": len(keys), "outcomes": outcomes}


def find_workflow_id_owner(workflow_id, excluding_database_id=None):
    """The databaseId of an existing workflow carrying this workflowId, or None. Ids are unique
    across all databases (GLOBAL included); archived rows still hold their id. Queries the
    constant-partition by-date GSI rather than scanning."""
    table = _workflow_table()
    query_kwargs = {
        "IndexName": "WorkflowsByDateGSI",
        "KeyConditionExpression": Key("allListPartition").eq(wr.ALL_WORKFLOWS_LIST_PARTITION),
        "FilterExpression": Attr("workflowId").eq(workflow_id),
    }
    for _ in range(MAX_ID_LOOKUP_PAGES):
        response = table.query(**query_kwargs) or {}
        for item in response.get("Items") or []:
            owner = (item or {}).get("databaseId")
            if not owner or owner == excluding_database_id:
                continue
            return owner
        if "LastEvaluatedKey" not in response:
            return None
        query_kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]
    logger.warning(
        f"Workflow id uniqueness lookup stopped after {MAX_ID_LOOKUP_PAGES} pages; "
        "treating the id as free.")
    return None


def _trigger_summary(database_id, workflow_id):
    """Trigger counts for one workflow: {"triggerCount": N, "triggersEnabledCount": M}.

    Queries the triggers table by its partition key, so the fan-out is one paged read per authorized
    workflow on the page (the same shape and fan-out bound as _execution_count). The rows are read
    rather than COUNTed because the enabled/disabled split is an item attribute, not a key — a
    workflow can carry a trigger that exists but is switched off, and the list needs to show the
    difference. A workflow may carry several triggers of one base type, each with its own filters and
    default templates, so the partition is read to exhaustion; only the two counters are kept rather
    than the rows, because these counts also drive the hasTriggers filter and a short read would drop
    a workflow from the listing.

    Best-effort: returns None on any error so a trigger-read failure never breaks the listing.
    """
    try:
        total = 0
        enabled = 0
        kwargs = {"KeyConditionExpression": Key("workflowDatabaseId:workflowId").eq(
            wr.workflow_composite_key(database_id, workflow_id))}
        while True:
            response = _triggers_table().query(**kwargs)
            rows = response.get("Items", [])
            total += len(rows)
            # A row with no explicit `enabled` predates the flag and is treated as enabled, matching
            # get_workflow_triggers and the trigger-dispatch default.
            enabled += sum(1 for r in rows if r.get("enabled", True))
            if "LastEvaluatedKey" not in response:
                break
            kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]
        return {
            "triggerCount": total,
            "triggersEnabledCount": enabled,
        }
    except Exception as e:
        logger.warning(f"Trigger count failed for {database_id}:{workflow_id} (non-fatal): {e}")
        return None


def _matches_trigger_filter(summary, has_triggers_filter):
    """Whether a workflow's trigger summary satisfies the optional hasTriggers list filter.

    `has_triggers_filter` is the validated query value: "true" keeps workflows with at least one
    ENABLED trigger, "false" keeps those with none. A workflow whose summary could not be read is
    kept rather than dropped — a best-effort count failure must not silently shorten the list.
    """
    if not has_triggers_filter:
        return True
    if summary is None:
        return True
    enabled = summary.get("triggersEnabledCount", 0)
    return enabled > 0 if has_triggers_filter == "true" else enabled == 0


def get_workflow_triggers(database_id, workflow_id):
    """Every trigger of one workflow, for the single-workflow details response.

    A workflow may carry several triggers of one base type, so the partition is read to exhaustion:
    the response carries no truncation signal, and a trigger absent from it is still firing."""
    composite = wr.workflow_composite_key(database_id, workflow_id)
    triggers = []
    kwargs = {"KeyConditionExpression": Key("workflowDatabaseId:workflowId").eq(composite)}
    while True:
        response = _triggers_table().query(**kwargs)
        for row in response.get("Items", []):
            triggers.append({
                "triggerType": row.get("triggerType", ""),
                "triggerConfig": row.get("triggerConfig", {}),
                "enabled": row.get("enabled", True),
            })
        if "LastEvaluatedKey" not in response:
            return triggers
        kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]


def _pagination_config(query_params):
    """Boto3 paginator config from the validated query params (validate_pagination_info fills
    maxItems/pageSize/startingToken). Both sizes are clamped to MAX_LIST_PAGE_ITEMS so a caller
    cannot ask one request to accumulate the whole table (and one COUNT query per accumulated row);
    the remainder is reachable through NextToken.

    The caller's startingToken is an opaque token (common.pagingToken); the paginator gets the
    cursor it carries."""
    max_items = min(int(query_params["maxItems"]), MAX_LIST_PAGE_ITEMS)
    page_size = min(int(query_params["pageSize"]), max_items)
    return {
        "MaxItems": max_items,
        "PageSize": page_size,
        "StartingToken": read_optional_token(query_params["startingToken"]),
    }


def _response_item_bytes(response_item):
    """Serialized UTF-8 size of one list item, measured on the shape the response returns so the
    budget reflects what the caller actually receives. An unserializable item measures as 0 rather
    than raising — the response serializer is where that failure belongs."""
    try:
        return len(json.dumps(response_item.dict(), default=str).encode("utf-8"))
    except Exception:
        return 0


def _list_resume_key(item, on_by_date_gsi):
    """The ExclusiveStartKey that resumes the workflow listing after this row.

    A GSI continuation names both the index's own keys and the base table's, so a token for the
    by-date listing carries all four. Returns None when the row is missing any of them, so a
    malformed row yields no token rather than one that resumes from the wrong place."""
    key = {"databaseId": item.get("databaseId"), "workflowId": item.get("workflowId")}
    if on_by_date_gsi:
        key["allListPartition"] = item.get("allListPartition")
        key["dateModified"] = item.get("dateModified")
    return key if all(key.values()) else None


def _resume_token(item, on_by_date_gsi):
    """A paginator-compatible cursor resuming after `item`, or None. Encoded exactly as the boto3
    paginator encodes its own, so the paginator takes it back as StartingToken once the opaque
    NextToken that carries it is read."""
    key = _list_resume_key(item, on_by_date_gsi)
    if not key:
        return None
    return TokenEncoder().encode({"ExclusiveStartKey": key})


def _filtered_page(page_iterator, include_archived, claims_and_roles, has_triggers="",
                   on_by_date_gsi=False):
    authorized = []
    for item in page_iterator.get("Items", []):
        if not include_archived and item.get("archived"):
            continue
        if _enforce_workflow(claims_and_roles, item, "GET"):
            authorized.append(item)

    # Referenced pipelines are read once for the whole page, AFTER authorization filtering, so an
    # unauthorized workflow's pipelines are never fetched.
    pipeline_configs = _batch_pipeline_system_configs(authorized)

    items = []
    used_bytes = 0
    budget_stopped_after = None
    for item in authorized:
        # Execution count is a bounded COUNT query per authorized workflow on this page
        # (MAX_LIST_PAGE_ITEMS caps the fan-out). Best-effort — None on failure.
        count = _execution_count(item.get("databaseId", ""), item.get("workflowId", ""))
        summary = _trigger_summary(item.get("databaseId", ""), item.get("workflowId", ""))
        # The trigger filter is applied HERE rather than in the DynamoDB query: triggers live in a
        # separate table, so "has an enabled trigger" is not expressible as a condition on the
        # workflow row. Filtering after the page is read means a filtered page can return fewer
        # items than pageSize while still reporting a NextToken — the caller pages until the token
        # is absent, exactly as with the authorization filter above.
        if not _matches_trigger_filter(summary, has_triggers):
            continue
        response_item = _item_to_response(
            item, execution_count=count, trigger_summary=summary,
            pipeline_system_configs=_ordered_pipeline_system_configs(item, pipeline_configs))
        item_bytes = _response_item_bytes(response_item)
        # The first item is always kept, whatever it measures: a page that came back empty would read
        # as "no workflows" rather than as a bound, and the caller could not page past it either.
        if items and used_bytes + item_bytes > MAX_LIST_PAGE_BYTES:
            logger.info(f"Workflow list page trimmed to {len(items)} of {len(authorized)} authorized "
                        f"workflows to stay within {MAX_LIST_PAGE_BYTES} bytes.")
            break
        items.append(response_item)
        used_bytes += item_bytes
        budget_stopped_after = item
    result = GetWorkflowsResponseModel(Items=items)
    if len(items) < len(authorized) and budget_stopped_after is not None:
        # The page stopped short of what it read, so the continuation resumes from the last row it
        # kept rather than from the query's own end — otherwise the untrimmed rows would be
        # unreachable instead of deferred. A row that cannot produce a key yields no token, and the
        # paginator's own token (if any) still applies. Either cursor reaches the caller as an
        # opaque token (common.pagingToken).
        token = _resume_token(budget_stopped_after, on_by_date_gsi)
        if token:
            result.NextToken = issue_token(token)
            return result
    if "NextToken" in page_iterator:
        result.NextToken = issue_token(page_iterator["NextToken"])
    return result


def get_all_workflows(query_params, include_archived, claims_and_roles):
    # Query the by-date GSI (constant partition, newest-first) instead of scanning the whole table.
    paginator = dynamodb.meta.client.get_paginator("query")
    page_iterator = paginator.paginate(
        TableName=workflow_table_name,
        IndexName="WorkflowsByDateGSI",
        KeyConditionExpression=Key("allListPartition").eq(wr.ALL_WORKFLOWS_LIST_PARTITION),
        ScanIndexForward=False,
        PaginationConfig=_pagination_config(query_params),
    ).build_full_result()
    return _filtered_page(page_iterator, include_archived, claims_and_roles,
                          has_triggers=query_params.get("hasTriggers", ""), on_by_date_gsi=True)


def get_database_workflows(database_id, query_params, include_archived, claims_and_roles):
    paginator = dynamodb.meta.client.get_paginator("query")
    page_iterator = paginator.paginate(
        TableName=workflow_table_name,
        KeyConditionExpression=Key("databaseId").eq(database_id),
        PaginationConfig=_pagination_config(query_params),
    ).build_full_result()
    return _filtered_page(page_iterator, include_archived, claims_and_roles,
                          has_triggers=query_params.get("hasTriggers", ""))


def _save_validation(workflow_system_config, pipeline_records):
    """Run the workflow<->pipeline save-consistency checks. Returns (errors, warnings): errors are
    hard (block the save — e.g. an archived pipeline that got archived after being added), warnings
    are non-fatal and returned on the save response."""
    pipeline_configs = [{
        "pipelineId": rec.get("pipelineId", ""),
        "pipelineDatabaseId": rec.get("databaseId", ""),
        "enabled": rec.get("enabled", True),
        "archived": rec.get("archived", False),
        "systemConfig": rec.get("systemConfig", {}),
    } for rec in pipeline_records]
    return ev.validate_workflow_save(workflow_system_config, pipeline_configs)


def create_workflow(database_id, request, username, claims_and_roles, event=None, is_system=False):
    # A GUID is generated when the caller does not supply a workflowId (workflowRecords has no id
    # generator of its own; the shared pipelineRecords.new_guid produces a 32-hex GUID).
    workflow_id = request.workflowId or pr.new_guid()
    system_config = request.systemConfig or wr.build_workflow_system_config()

    # Tier-2 FIRST: authorize creating this workflow object BEFORE any referenced-pipeline probe, so
    # a caller not authorized for the workflow cannot use pipeline resolution (404/400/403) as a
    # cross-domain pipeline existence oracle. The workflow Casbin object does not depend on the
    # resolved pipelines (it enforces on databaseId/category/name), so it can be built up-front.
    provisional = wr.build_workflow_record(
        database_id=database_id, workflow_id=workflow_id,
        workflow_name=request.workflowName, category=request.category or "",
        description=request.description or "", specified_pipelines=[],
        system_config=system_config, sub_dashboard_url=request.subDashboardUrl or "",
        enabled=request.enabled if request.enabled is not None else True,
        asl_schema_version=str(workflowAsl.ASL_SCHEMA_VERSION),
        created_by=username, modified_by=username, is_system=is_system,
    )
    if not _enforce_workflow(claims_and_roles, provisional, "POST"):
        return authorization_error()
    if get_workflow_item(database_id, workflow_id):
        logger.info(f"Workflow {database_id}:{workflow_id} already exists")
        return validation_error(body={"message": "A workflow with this ID already exists."})

    # Ids are unique across databases; the owning database is logged, never returned.
    other_owner = find_workflow_id_owner(workflow_id, excluding_database_id=database_id)
    if other_owner:
        logger.info(f"workflowId {workflow_id} is already in use by database {other_owner}")
        return validation_error(body={
            "message": "Workflow ID is already in use by another database. Choose a different ID."})

    # Now resolve + authorize referenced pipelines (also database-scope check).
    err, ref_records = _resolve_referenced_pipelines(
        database_id, request.specifiedPipelines, claims_and_roles)
    if err:
        return err
    err, template_warnings = _check_default_templates(ref_records)
    if err:
        return err

    record = dict(provisional)
    record["specifiedPipelines"] = [
        wr.build_specified_pipeline_ref(rec.get("databaseId", ""), rec.get("pipelineId", ""),
                                        ref.jobName or "", ref.defaultTemplateId or "")
        for ref, rec in ref_records
    ]

    # Save-consistency validation: block on hard errors, surface warnings on the response.
    pipeline_records = [rec for _ref, rec in ref_records]
    errors, warnings = _save_validation(system_config, pipeline_records)
    if errors:
        return validation_error(body={"message": {"saveErrors": errors}})
    warnings = list(warnings) + template_warnings

    # Generate + deploy the state machine from the referenced pipelines. The returned job names are
    # the ASL's uuid-prefixed per-pipeline output-path job names; persist them on the record so the
    # execute handler reconstructs the identical output prefixes (parity with V1's jobNames). The
    # per-ref jobName (the stable ASL state name) is left untouched.
    record.update(_deploy_fields(database_id, workflow_id, ref_records))

    _workflow_table().put_item(Item=record)
    # AUDIT LOG: workflow created (after the write, so a failed write is never audited as a success).
    log_actions(event or {}, "workflowCreate", {
        "databaseId": database_id,
        "workflowId": workflow_id,
        "pipelineCount": len(pipeline_records),
        "operation": "create",
    })
    return success(body={"message": _item_to_response(
        record, warnings=warnings,
        pipeline_system_configs=[rec.get("systemConfig", {}) or {}
                                 for rec in pipeline_records]).dict()})


def update_workflow(database_id, workflow_id, request, username, claims_and_roles, event=None,
                    is_system=None, import_call=False):
    item = get_workflow_item(database_id, workflow_id)
    if not item:
        if not _enforce_missing_workflow(claims_and_roles, database_id, workflow_id, "PUT"):
            return authorization_error()
        return validation_error(status_code=404, body={"message": "Workflow not found"})
    if not _enforce_workflow(claims_and_roles, item, "PUT"):
        return authorization_error()

    # A system workflow is owned by the deployment: only its enabled switch may change through the
    # API. The importer's own update — the deploy-wins path that re-asserts every bundle field,
    # `archived` included — is exempt.
    if item.get("isSystem") and not import_call:
        disallowed = system_update_allowed_fields(
            request.dict(exclude_none=True), SYSTEM_UPDATE_ALLOWED_FIELDS)
        if disallowed is not None:
            logger.info(f"Update of system workflow {database_id}:{workflow_id} refused: "
                        f"'{disallowed}' is read-only")
            return validation_error(
                body={"message": system_workflow_update_refusal(disallowed)}, event=event)

    # The deployment as stored, before this request's changes are merged into `item`: the redeploy
    # below compares its steps with the new ones to decide whether the stored job names still apply.
    stored_deployment = dict(item)

    # The attributes this request changes are collected separately from the row that was read: only
    # they are written (see _write_workflow_updates), while `item` carries the merged view the
    # enforcement, save-validation and response steps below read.
    updates = {}

    # If pipelines are changing, re-resolve/authorize them and regenerate the state machine.
    ref_records = None
    if request.specifiedPipelines is not None:
        err, ref_records = _resolve_referenced_pipelines(
            database_id, request.specifiedPipelines, claims_and_roles)
        if err:
            return err
        err, template_warnings = _check_default_templates(
            ref_records, stored_deployment.get("specifiedPipelines"))
        if err:
            return err
        updates["specifiedPipelines"] = [
            wr.build_specified_pipeline_ref(rec.get("databaseId", ""), rec.get("pipelineId", ""),
                                            ref.jobName or "", ref.defaultTemplateId or "")
            for ref, rec in ref_records
        ]

    if request.workflowName is not None:
        updates["workflowName"] = request.workflowName
    if request.category is not None:
        updates["category"] = request.category
        updates["databaseId:category"] = f"{database_id}:{request.category}"
    if request.description is not None:
        updates["description"] = request.description
    if request.systemConfig is not None:
        updates["systemConfig"] = request.systemConfig
    if request.subDashboardUrl is not None:
        updates["subDashboardUrl"] = request.subDashboardUrl
    if request.enabled is not None:
        updates["enabled"] = request.enabled
    if request.archived is not None:
        updates["archived"] = request.archived
    if is_system is not None:
        updates["isSystem"] = bool(is_system)
    updates["dateModified"] = pr.iso_now()
    updates["modifiedBy"] = username
    item.update(updates)

    # Re-enforce Tier-2 PUT on the MUTATED object: workflowName (-> the `name` constraint field) and
    # category are policy-evaluated attributes, so a caller must be authorized for the workflow it is
    # writing as well as the one it read — otherwise a scoped role could move a workflow into a
    # category/name scope its own constraints deny.
    if not _enforce_workflow(claims_and_roles, item, "PUT"):
        return authorization_error()

    # Save-consistency validation against the (possibly updated) pipeline set, BEFORE persisting or
    # (re)deploying. A hard error blocks only when the caller is supplying the pipeline set; for an
    # edit that leaves the stored set untouched (rename, description, enable/disable) the same
    # conditions — e.g. a referenced pipeline archived after it was added — are reported as warnings so
    # the workflow stays editable without a full pipeline-list replacement.
    if ref_records is not None:
        pipeline_records = [rec for _ref, rec in ref_records]
    else:
        pipeline_records = _resolve_snapshot_pipeline_records(item)
    errors, warnings = _save_validation(item.get("systemConfig", {}), pipeline_records)
    if errors:
        if ref_records is not None:
            return validation_error(body={"message": {"saveErrors": errors}})
        warnings = list(warnings) + errors
    if ref_records is not None:
        warnings = list(warnings) + template_warnings

    # Regenerate the state machine when the pipeline set changed. Persist the refreshed jobNames on
    # the record so the execute handler's output-path reconstruction stays in parity (the per-ref
    # stable ASL state name is left untouched).
    if ref_records is not None:
        updates.update(_deploy_fields(database_id, workflow_id, ref_records, stored_deployment))
        item.update(updates)
    else:
        # An edit that leaves the step list alone still redeploys when the deployed definition no
        # longer matches the pipelines' current settings, so saving a workflow is always enough to
        # bring it up to date. A redeploy failure does not block the edit: it is recorded on the
        # workflow and reported as a warning, and the launch-time check refuses the stale definition.
        snapshot_records = _align_snapshot_records(item, pipeline_records)
        if snapshot_records and deployment_is_stale(item, pipeline_records):
            try:
                updates.update(_deploy_fields(
                    database_id, workflow_id, snapshot_records, stored_deployment))
            except Exception as e:
                logger.exception(f"Redeploy of workflow {database_id}:{workflow_id} on update failed")
                failure = _deploy_failure_reason(e)
                updates.update({"deploymentStale": True, "deploymentStaleReason": failure,
                                "deploymentStaleDate": pr.iso_now()})
                warnings = list(warnings) + [failure]
            item.update(updates)

    if not _write_workflow_updates(database_id, workflow_id, updates):
        return validation_error(status_code=404, body={"message": "Workflow not found"})
    # An update that archives the workflow removes its trigger rows, as the DELETE route does, so a
    # later restore does not bring them back. Deleted after the write, so a failed update leaves them.
    audit_details = {
        "databaseId": database_id,
        "workflowId": workflow_id,
        "pipelineCount": len(pipeline_records),
        "operation": "update",
    }
    if request.archived is True:
        audit_details["triggersDeleted"] = _delete_workflow_triggers(database_id, workflow_id, event)
    # AUDIT LOG: workflow updated.
    log_actions(event or {}, "workflowUpdate", audit_details)
    return success(body={"message": _item_to_response(
        item, warnings=warnings,
        pipeline_system_configs=[rec.get("systemConfig", {}) or {}
                                 for rec in pipeline_records]).dict()})


def _batch_pipeline_system_configs(workflow_items):
    """systemConfig for every pipeline referenced by a page of workflows, as
    {(databaseId, pipelineId): systemConfig}.

    One BatchGetItem per 100 distinct pipelines instead of a get_item per reference: a page of
    workflows referencing the same few built-in pipelines would otherwise re-read each of them once
    per workflow. Best-effort — a pipeline that no longer exists is simply absent, and callers treat a
    missing entry as an empty systemConfig."""
    wanted = set()
    for item in workflow_items:
        for ref in item.get("specifiedPipelines", []) or []:
            pipeline_id = ref.get("pipelineId")
            if pipeline_id:
                wanted.add((ref.get("pipelineDatabaseId", ""), pipeline_id))
    if not wanted:
        return {}

    configs = {}
    keys = [{"databaseId": db, "pipelineId": pid} for db, pid in sorted(wanted)]
    try:
        # UnprocessedKeys are left unread rather than retried: the aggregates are display-only, so
        # a partial read degrades the hint instead of failing the list.
        rows, unresolved_keys = batch_get_items(
            dynamodb, pipeline_table_name, keys, max_retries=0)
        for record in rows:
            configs[(record.get("databaseId", ""), record.get("pipelineId", ""))] = \
                record.get("systemConfig", {}) or {}
        if unresolved_keys:
            logger.warning("Pipeline batch read left keys unprocessed; workflow filter "
                           "aggregates on this page may be incomplete")
    except Exception:
        logger.exception("Failed batch-reading pipeline configs for workflow aggregates")
    return configs


def _ordered_pipeline_system_configs(workflow_item, configs_by_key):
    """The referenced pipelines' systemConfig in workflow order, from a batch-read map."""
    return [
        configs_by_key.get(
            (ref.get("pipelineDatabaseId", ""), ref.get("pipelineId", "")), {})
        for ref in workflow_item.get("specifiedPipelines", []) or []
        if ref.get("pipelineId")
    ]


def _resolve_snapshot_pipeline_records(workflow_item, consistent_read=False):
    """Fetch the pipeline records referenced by a stored workflow's specifiedPipelines snapshot
    (best-effort; skips any that no longer exist). The full record (incl. current enabled/archived
    state) is returned so save-validation can flag a pipeline archived/disabled after it was added.
    `consistent_read` is passed to each pipeline read."""
    records = []
    for ref in workflow_item.get("specifiedPipelines", []) or []:
        rec = _get_pipeline_record(ref.get("pipelineDatabaseId", ""), ref.get("pipelineId", ""),
                                   consistent_read=consistent_read)
        if rec:
            records.append(rec)
    return records


def _delete_workflow_triggers(database_id, workflow_id, event=None):
    """Delete every trigger row of one workflow, auditing each deletion as the trigger service's DELETE
    route does. Returns the number deleted.

    The partition is read to exhaustion (a workflow may carry several triggers of one type). Best-effort
    throughout: a failed partition read is logged and yields 0, and a failed delete is logged while the
    remaining rows are still attempted, so an archived workflow keeps as few live triggers as possible
    without the archive itself answering an error; the upload dispatcher additionally skips any row
    left behind for an archived workflow."""
    composite = wr.workflow_composite_key(database_id, workflow_id)
    table = _triggers_table()
    trigger_keys = []
    kwargs = {"KeyConditionExpression": Key("workflowDatabaseId:workflowId").eq(composite)}
    try:
        while True:
            response = table.query(**kwargs)
            trigger_keys.extend(row.get("triggerType", "") for row in response.get("Items", []))
            if "LastEvaluatedKey" not in response:
                break
            kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]
    except Exception as e:
        logger.exception(f"Failed listing triggers of archived workflow {database_id}:{workflow_id} "
                         f"(continuing): {e}")
        return 0

    deleted = 0
    for trigger_type in trigger_keys:
        if not trigger_type:
            continue
        try:
            table.delete_item(
                Key={"workflowDatabaseId:workflowId": composite, "triggerType": trigger_type})
        except Exception as e:
            logger.exception(f"Failed deleting trigger {trigger_type} of archived workflow "
                             f"{database_id}:{workflow_id} (continuing): {e}")
            continue
        deleted += 1
        # AUDIT LOG: trigger deleted with its workflow's archive — the workflow stops firing automatically.
        log_actions(event or {}, "workflowTriggerDelete", {
            "databaseId": database_id,
            "workflowId": workflow_id,
            "triggerType": trigger_type,
            "operation": "delete",
        })
    return deleted


def archive_workflow(database_id, workflow_id, username, claims_and_roles, event=None,
                     import_call=False):
    item = get_workflow_item(database_id, workflow_id)
    if not item:
        if not _enforce_missing_workflow(claims_and_roles, database_id, workflow_id, "DELETE"):
            return authorization_error()
        return validation_error(status_code=404, body={"message": "Workflow not found"})
    if not _enforce_workflow(claims_and_roles, item, "DELETE"):
        return authorization_error()
    # The deployment archives its own system workflows (stack teardown, a retired bundle); the API
    # caller's archive is refused before the row is written and before its trigger rows are touched.
    if item.get("isSystem") and not import_call:
        logger.info(f"Archive of system workflow {database_id}:{workflow_id} refused")
        return validation_error(body={"message": SYSTEM_WORKFLOW_ARCHIVE_MESSAGE}, event=event)
    if not _write_workflow_updates(database_id, workflow_id, {
        "archived": True,
        "enabled": False,
        "dateModified": pr.iso_now(),
        "modifiedBy": username,
    }):
        return validation_error(status_code=404, body={"message": "Workflow not found"})
    # The archived workflow's triggers go with it: a trigger row that outlives its workflow keeps
    # matching uploads, and each match costs a launch the execute handler refuses. Deleted after the
    # archive write, so a refused or failed archive leaves them untouched.
    deleted_triggers = _delete_workflow_triggers(database_id, workflow_id, event)
    # AUDIT LOG: workflow archived (the delete route archives rather than removing).
    log_actions(event or {}, "workflowArchive", {
        "databaseId": database_id,
        "workflowId": workflow_id,
        "triggersDeleted": deleted_triggers,
        "operation": "archive",
    })
    return success(body={"message": "Workflow archived"})


#######################
# Route handlers
#######################

def _request_body(event):
    """Parsed JSON request body as a mapping. A valid-JSON-but-non-object body (list/string/null)
    is a client error, not an internal one."""
    body = json.loads(event.get("body") or "{}")
    if not isinstance(body, dict):
        raise ValueError("Request body must be a JSON object")
    return body


def _validate_path_ids(path_parameters):
    checks = [("databaseId", True)]
    if "workflowId" in path_parameters:
        checks.append(("workflowId", False))
    for pid, allow_global in checks:
        (valid, message) = validate({
            pid: {"value": path_parameters.get(pid), "validator": "ID", "allowGlobalKeyword": allow_global}
        })
        if not valid:
            return message
    return None


def _is_internal_action_event(event):
    return isinstance(event, dict) and INTERNAL_ACTION_KEY in event


def _validated_internal_ids(payload, database_field, id_field):
    """(databaseId, entityId) from an internal-action payload, or None when either fails the ID
    validator."""
    database_id = payload.get(database_field)
    entity_id = payload.get(id_field)
    (valid, _message) = validate({
        database_field: {"value": database_id, "validator": "ID", "allowGlobalKeyword": True},
        id_field: {"value": entity_id, "validator": "ID"},
    })
    return (database_id, entity_id) if valid else None


def handle_internal_action(event):
    """Serve an internal action invoked by another VAMS Lambda (see INTERNAL_ACTION_KEY). Rejected
    unless the event is a SYSTEM_USER cross-call with no API Gateway requestContext."""
    cross_call = event.get("lambdaCrossCall") if isinstance(event.get("lambdaCrossCall"), dict) else {}
    if "requestContext" in event or cross_call.get("userName") != SYSTEM_USER:
        logger.warning("Rejected an internal action that is not a SYSTEM_USER cross-call")
        return authorization_error()
    action = event.get(INTERNAL_ACTION_KEY)
    payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}

    if action == INTERNAL_ACTION_REFRESH_PIPELINE_REFERENCES:
        ids = _validated_internal_ids(payload, "pipelineDatabaseId", "pipelineId")
        if not ids:
            return validation_error(body={"message": "Invalid pipeline identifier."})
        return success(body={"message": refresh_pipeline_references(ids[0], ids[1], event)})

    if action == INTERNAL_ACTION_REDEPLOY_WORKFLOW:
        ids = _validated_internal_ids(payload, "workflowDatabaseId", "workflowId")
        if not ids:
            return validation_error(body={"message": "Invalid workflow identifier."})
        result = redeploy_workflow(ids[0], ids[1], reason="launch-time check")
        if result.get("outcome") == "redeployed":
            # AUDIT LOG: system-initiated redeploy of one workflow before it was launched.
            log_actions(event, "workflowRedeploy", {
                "databaseId": ids[0], "workflowId": ids[1], "operation": "redeploy"})
        return success(body={"message": result})

    logger.warning(f"Unknown internal action: {action}")
    return validation_error(body={"message": "Unknown internal action."})


@audited_handler
def lambda_handler(event, context: LambdaContext) -> APIGatewayProxyResponseV2:
    if _is_internal_action_event(event):
        try:
            return handle_internal_action(event)
        except Exception as e:
            logger.exception(f"Internal action failed: {e}")
            # The refresh is invoked asynchronously, so raising hands it to Lambda's asynchronous
            # retry. Each workflow's own failure is caught inside the walk; what reaches here is the
            # walk itself failing, and a retry skips the workflows already brought up to date.
            if event.get(INTERNAL_ACTION_KEY) == INTERNAL_ACTION_REFRESH_PIPELINE_REFERENCES:
                raise
            return internal_error()
    normalize_event(event)
    logger.info(f"Event: {event_log_summary(event)}")
    try:
        path_parameters = event.get("pathParameters", {}) or {}
        query_parameters = event.get("queryStringParameters", {}) or {}
        include_archived = str(query_parameters.get("includeArchived", "")).lower() in (
            "true", "1", "yes")
        # Optional list filter: keep only workflows that do ("true") or do not ("false") have an
        # ENABLED trigger. Normalized to the canonical "true"/"false"/"" here so the filter helper
        # never has to re-parse; an unrecognized value is rejected rather than silently ignored,
        # which would return an unfiltered list the caller believes was filtered.
        has_triggers_raw = str(query_parameters.get("hasTriggers", "")).strip().lower()
        if has_triggers_raw in ("true", "1", "yes"):
            query_parameters["hasTriggers"] = "true"
        elif has_triggers_raw in ("false", "0", "no"):
            query_parameters["hasTriggers"] = "false"
        elif has_triggers_raw:
            return validation_error(
                body={"message": "hasTriggers must be true or false."}, event=event)
        # Bound the default page (100): an unparameterized list returns a small page + NextToken rather
        # than accumulating up to the 10000 default into one response (Rule 15 / 6MB cap).
        validate_pagination_info(query_parameters, 100)

        method = event["requestContext"]["http"]["method"]

        claims_and_roles = request_to_claims(event)
        bind_request(event, claims_and_roles)
        allowed = False
        if len(claims_and_roles["tokens"]) > 0:
            if CasbinEnforcer(claims_and_roles).enforceAPI(event):
                allowed = True
        if not allowed:
            return authorization_error()

        if path_parameters:
            message = _validate_path_ids(path_parameters)
            if message:
                return validation_error(body={"message": message}, event=event)

        database_id = path_parameters.get("databaseId")
        workflow_id = path_parameters.get("workflowId")
        username = claims_and_roles["tokens"][0] if claims_and_roles.get("tokens") else ""

        if method == "GET":
            if workflow_id:
                item = get_workflow_item(database_id, workflow_id)
                if not item:
                    if not _enforce_missing_workflow(claims_and_roles, database_id, workflow_id, "GET"):
                        return authorization_error()
                    return validation_error(status_code=404, body={"message": "Workflow not found"}, event=event)
                if not _enforce_workflow(claims_and_roles, item, "GET"):
                    return authorization_error()
                if item.get("archived") and not include_archived:
                    return validation_error(status_code=404, body={"message": "Workflow not found"}, event=event)
                triggers = get_workflow_triggers(database_id, workflow_id)
                log_action(event, "workflowGet", database_id=database_id, workflowId=workflow_id,
                           request_parameters={"includeArchived": include_archived})
                return success(body={"message": _item_to_response(
                    item, triggers=triggers,
                    pipeline_system_configs=_ordered_pipeline_system_configs(
                        item, _batch_pipeline_system_configs([item]))).dict()})
            if database_id:
                # A listing scoped to one database answers only a caller who may read that database. It
                # is decided on the id alone, before any read, so an unknown id gets the same refusal.
                # GLOBAL names the global workflows, not a database.
                if database_id != GLOBAL_DATABASE:
                    if len(claims_and_roles["tokens"]) == 0:
                        return authorization_error()
                    if not CasbinEnforcer(claims_and_roles).enforce(
                            {"object__type": "database", "databaseId": database_id}, "GET"):
                        return authorization_error()
                listing = get_database_workflows(database_id, query_parameters, include_archived, claims_and_roles)
            else:
                listing = get_all_workflows(query_parameters, include_archived, claims_and_roles)
            log_action(event, "workflowList", database_id=database_id, item_count=len(listing.Items),
                       request_parameters={**query_parameters, "includeArchived": include_archived})
            return success(body={"message": listing.dict()})

        # The importer's marked cross-call is the one caller that may set isSystem and that is exempt
        # from the system-record guards. The request models ignore the key, so it is read from the
        # raw body here and only for that caller.
        import_call = is_schema_import_call(event)

        if method == "POST":
            if not database_id:
                return validation_error(body={"message": "databaseId required to create a workflow"}, event=event)
            body = _request_body(event)
            request = CreateWorkflowRequestModel(**body)
            is_system = import_call_is_system(body, import_call, absent=False)
            return create_workflow(database_id, request, username, claims_and_roles, event,
                                   is_system=is_system)

        if method == "PUT":
            if not workflow_id:
                return validation_error(body={"message": "workflowId required to update a workflow"}, event=event)
            body = _request_body(event)
            request = UpdateWorkflowRequestModel(**body)
            is_system = import_call_is_system(body, import_call, absent=None)
            return update_workflow(database_id, workflow_id, request, username, claims_and_roles, event,
                                   is_system=is_system, import_call=import_call)

        if method == "DELETE":
            if not workflow_id:
                return validation_error(body={"message": "workflowId required to archive a workflow"}, event=event)
            return archive_workflow(database_id, workflow_id, username, claims_and_roles, event,
                                    import_call=import_call)

        return authorization_error(body={"message": "Method not allowed"})

    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return general_error(body={"message": str(v)}, event=event)
    except json.JSONDecodeError:
        return validation_error(body={"message": "Invalid JSON in request body"}, event=event)
    # pydantic's ValidationError SUBCLASSES ValueError, so without this arm ABOVE the one
    # below a model-validation failure is caught there and str()'d whole into the response —
    # leaking the model class name and pydantic's error taxonomy (backend Rule 11). Placing it
    # after the ValueError arm would make it dead code.
    except ValidationError as ve:
        logger.exception(f"Validation error: {ve}")
        return validation_error(body={"message": validation_error_message(ve)}, event=event)
    except ValueError as ve:
        logger.exception(f"Validation error: {ve}")
        return validation_error(body={"message": str(ve)}, event=event)
    except Exception as e:
        logger.exception(f"Unhandled error in workflowService: {e}")
        return internal_error(event=event)
