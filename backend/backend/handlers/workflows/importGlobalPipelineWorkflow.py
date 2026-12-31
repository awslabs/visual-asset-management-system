#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Global Pipeline + Workflow Import Lambda (CloudFormation custom resource).

Registers a built-in (or externally self-registered) pipeline + workflow into the pipeline/workflow
tables from a ``vamsSchema`` bundle at CDK deploy time. It upserts via SYSTEM_USER cross-calls to the
service handlers (pipelineServiceV2, pipelineTemplateService, workflowServiceV2, workflowTriggerService).

Schema delivery: the static schema files (pipeline.json / workflow.json / templates/*.json) are
uploaded to the artefacts bucket by CDK; the CR receives their S3 keys (avoids CFN property / lambda
payload size limits) plus the small deploy-time values — resolved resource ids (Lambda name / SQS url /
bus arn), optional id overrides, and the deploy-time trigger-enable flag. The CR fetches + merges +
parses the bundle, then upserts. An optional ``executionConfigOverrides`` property (waitForCallback,
taskTimeout, taskHeartbeatTimeout, lambdaName) lets a deployment register a bundle with a different
execution config; the pipeline service then redeploys every workflow referencing the pipeline. The CR
is also invocable outside CloudFormation (a direct invoke with
an ``inlineBundle`` or ``bundleS3Keys`` payload) so external solutions can self-register.

Idempotent re-register: on redeploy an existing built-in pipeline/workflow is UPDATED (and re-enabled —
a soft-archived built-in unarchives), so redeploying overwrites from the schema while preserving
execution history. DELETE archives (soft) rather than hard-deletes.
"""

import json
import os
from urllib.parse import quote

import boto3
from botocore.config import Config
from aws_lambda_powertools.utilities.typing import LambdaContext

from customLogging.logger import safeLogger
from customLogging.auditLogging import audited_handler, log_action
from common.resourceNames import ResourceKeys, get_bucket_name
from common.workflows import vamsSchemaImport as vsi
from common.workflows.systemRecords import IMPORT_SOURCE_MARKER
from common.constants import SYSTEM_USER_ID

retry_config = Config(retries={"max_attempts": 5, "mode": "adaptive"})

lambda_client = boto3.client("lambda", config=retry_config)
s3_client = boto3.client("s3", config=retry_config)
logger = safeLogger(service="ImportGlobalPipelineWorkflow")

try:
    pipeline_service_function = os.environ["PIPELINE_SERVICE_V2_FUNCTION_NAME"]
    template_service_function = os.environ["PIPELINE_TEMPLATE_SERVICE_FUNCTION_NAME"]
    workflow_service_function = os.environ["WORKFLOW_SERVICE_V2_FUNCTION_NAME"]
    trigger_service_function = os.environ["WORKFLOW_TRIGGER_SERVICE_FUNCTION_NAME"]
    # Artefacts/deployment bucket the vamsSchema files are uploaded to (optional: inline bundles
    # don't need it).
    schema_bucket = get_bucket_name(ResourceKeys.ARTEFACTS_BUCKET)
except Exception as e:
    logger.exception("Failed loading environment variables")
    raise e

_TARGET_FUNCTIONS = {
    vsi.TARGET_PIPELINE_SERVICE: lambda: pipeline_service_function,
    vsi.TARGET_TEMPLATE_SERVICE: lambda: template_service_function,
    vsi.TARGET_WORKFLOW_SERVICE: lambda: workflow_service_function,
    vsi.TARGET_TRIGGER_SERVICE: lambda: trigger_service_function,
}


class ImportError_(Exception):
    """Import failure surfaced to CloudFormation as a FAILED response."""


# ---------------------------------------------------------------------------
# Cross-call plumbing
# ---------------------------------------------------------------------------

def _invoke(target, method, path, path_parameters, body=None, query_parameters=None):
    """Invoke a V2 service handler as a SYSTEM_USER lambda cross-call. Returns (status_code, parsed
    body dict). Raises ImportError_ on a transport/parse failure."""
    function_name = _TARGET_FUNCTIONS[target]()
    event = {
        "requestContext": {"http": {"method": method, "path": path}},
        "pathParameters": path_parameters or {},
        "queryStringParameters": dict(query_parameters or {}),
        # The identity the services authorize as, plus the marker they trust for the read-only
        # exemption and for the isSystem flag a bundle declares.
        "lambdaCrossCall": {"userName": SYSTEM_USER_ID, "source": IMPORT_SOURCE_MARKER},
    }
    if body is not None:
        event["body"] = json.dumps(body)
    try:
        response = lambda_client.invoke(
            FunctionName=function_name, InvocationType="RequestResponse",
            Payload=json.dumps(event).encode("utf-8"))
    except Exception as e:
        logger.exception(f"Cross-call transport error invoking {function_name} {method} {path}: {e}")
        raise ImportError_(f"Failed invoking {target} service")
    payload = response.get("Payload")
    if not payload:
        raise ImportError_(f"No payload from {target} service")
    parsed = json.loads(payload.read().decode("utf-8"))
    if "errorMessage" in parsed:
        raise ImportError_(f"{target} service errored: {parsed['errorMessage']}")
    status_code = parsed.get("statusCode", 500)
    inner = {}
    if parsed.get("body"):
        try:
            inner = json.loads(parsed["body"])
        except (ValueError, TypeError):
            inner = {}
    return status_code, inner


def _exists(request):
    """GET the exists-path to decide create-vs-update. 200 -> exists, 404 -> absent, else raise. The
    probe includes archived rows: a soft-archived built-in still occupies its id, so it must take the
    update (unarchive) branch rather than a create that the service rejects as a duplicate."""
    status_code, _ = _invoke(
        request["target"], "GET", request["existsPath"], request.get("existsPathParameters"),
        query_parameters={"includeArchived": "true"})
    if status_code == 200:
        return True
    if status_code == 404:
        return False
    raise ImportError_(
        f"Unexpected status {status_code} probing {request['kind']} '{request['id']}'")


def _apply_request(request):
    """Upsert one request descriptor. Templates/triggers use PUT-idempotent set; pipeline/workflow
    probe then create-or-update. Raises ImportError_ on a non-2xx service response."""
    kind = request["kind"]

    if "setPath" in request:  # trigger: idempotent PUT
        status_code, inner = _invoke(
            request["target"], "PUT", request["setPath"], request.get("setPathParameters"),
            body=request["setBody"])
        if status_code != 200:
            raise ImportError_(f"Failed setting {kind} '{request['id']}': {inner.get('message', status_code)}")
        return f"{kind} '{request['id']}' set"

    if kind == "template":
        # Template service is POST-create / PUT-update keyed on templateId.
        if _exists(request):
            status_code, inner = _invoke(
                request["target"], "PUT", request["updatePath"],
                request.get("updatePathParameters"), body=request["updateBody"])
            action = "updated"
        else:
            status_code, inner = _invoke(
                request["target"], "POST", request["createPath"],
                request.get("createPathParameters"), body=request["createBody"])
            action = "created"
        if status_code != 200:
            raise ImportError_(f"Failed {action} {kind} '{request['id']}': {inner.get('message', status_code)}")
        return f"{kind} '{request['id']}' {action}"

    # pipeline / workflow: probe then create or update. The update clears `archived` alongside the
    # re-enable in updateBody so re-registering a soft-archived built-in restores it.
    if _exists(request):
        update_body = dict(request["updateBody"])
        update_body["archived"] = False
        status_code, inner = _invoke(
            request["target"], "PUT", request["updatePath"],
            request.get("updatePathParameters"), body=update_body)
        action = "updated"
    else:
        status_code, inner = _invoke(
            request["target"], "POST", request["createPath"],
            request.get("createPathParameters"), body=request["createBody"])
        action = "created"
    if status_code != 200:
        raise ImportError_(f"Failed {action} {kind} '{request['id']}': {inner.get('message', status_code)}")
    return f"{kind} '{request['id']}' {action}"


# ---------------------------------------------------------------------------
# Bundle assembly (inline or S3)
# ---------------------------------------------------------------------------

def _read_s3_json(key):
    if not schema_bucket:
        raise ImportError_(
            "The artefacts bucket name could not be resolved but an S3 schema key was supplied")
    try:
        obj = s3_client.get_object(Bucket=schema_bucket, Key=key)
        return json.loads(obj["Body"].read().decode("utf-8"))
    except Exception as e:
        logger.exception(f"Failed reading schema object {key}: {e}")
        raise ImportError_(f"Failed reading schema file: {key}")


def assemble_bundle(resource_properties):
    """Assemble the vamsSchema bundle from the CR resource properties. Two delivery modes:
      - inlineBundle: the full bundle object inline (small external self-registrations).
      - bundleS3Keys: {pipeline, workflow?, templates?: [key,...]} of S3 keys; each is fetched from
        the schema bucket. Missing OPTIONAL keys are skipped (minimal-required ingestion).
    Returns the assembled bundle dict. Raises ImportError_ when neither mode nor 'pipeline' present."""
    inline = resource_properties.get("inlineBundle")
    if inline:
        if isinstance(inline, str):
            inline = json.loads(inline)
        return inline

    keys = resource_properties.get("bundleS3Keys") or {}
    if isinstance(keys, str):
        keys = json.loads(keys)
    if not keys.get("pipeline"):
        raise ImportError_("No inlineBundle and no bundleS3Keys.pipeline supplied")

    bundle = {"pipeline": _read_s3_json(keys["pipeline"])}
    if keys.get("workflow"):
        bundle["workflow"] = _read_s3_json(keys["workflow"])
    template_keys = keys.get("templates") or []
    if template_keys:
        bundle["templates"] = [_read_s3_json(k) for k in template_keys]
    return bundle


def _parse_json_prop(value):
    """A CloudFormation resource property may arrive as a JSON string or an object; normalize to a
    dict (empty dict when absent)."""
    if not value:
        return {}
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (ValueError, TypeError):
            return {}
    return dict(value)


def _parse_overrides_prop(value, name):
    """Normalize the optional executionConfigOverrides property to a dict. Unlike the id and resource
    overrides, a value that is present but unparsable fails the registration: silently dropping it
    would register the pipeline with the execution config the deployment meant to replace."""
    if value is None or value == "":
        return {}
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            raise ImportError_(f"{name} is not valid JSON")
    if not isinstance(value, dict):
        raise ImportError_(f"{name} must be a JSON object")
    return dict(value)


def _parse_trigger_exclusions_prop(value):
    """Normalize the optional triggerExclusionOverrides property to {workflowId: [capability id, ...]}.
    Like executionConfigOverrides, a value that is present but malformed fails the registration:
    ignoring it would leave a trigger without the exclusion the deployment asked for. Absent or empty
    means no exclusions."""
    if value is None or value == "":
        return {}
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            raise ImportError_("triggerExclusionOverrides is not valid JSON")
    if not isinstance(value, dict):
        raise ImportError_("triggerExclusionOverrides must be a JSON object")
    parsed = {}
    for workflow_id, ids in value.items():
        if not isinstance(workflow_id, str) or not isinstance(ids, list) \
                or not all(isinstance(i, str) for i in ids):
            raise ImportError_("triggerExclusionOverrides must map a workflow id to a list of capability ids")
        parsed[workflow_id] = list(ids)
    return parsed


def _parse_bool_prop(value):
    """Normalize an optional CloudFormation boolean-ish property to True/False/None. CloudFormation
    passes properties as strings, so "true"/"false" (case-insensitive) and actual bools are honored;
    an absent/empty property returns None (no override)."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() == "true"


# ---------------------------------------------------------------------------
# Operations
# ---------------------------------------------------------------------------

def register_bundle(resource_properties):
    """Assemble + upsert a vamsSchema bundle. Returns a result dict with the resolved ids + applied
    actions. Raises ImportError_/VamsSchemaError on failure."""
    bundle = assemble_bundle(resource_properties)
    resource_overrides = _parse_json_prop(resource_properties.get("resourceOverrides"))
    id_overrides = _parse_json_prop(resource_properties.get("idOverrides"))
    # Deploy-time trigger enable (the pipeline's autoRegisterAutoTriggerOnFileUpload). A CloudFormation
    # property arrives as a string; treat only "true" (case-insensitive) as True, absent as no override.
    trigger_enabled_override = _parse_bool_prop(resource_properties.get("triggerEnabled"))

    # Optional deploy-time override of the pipeline's execution config (waitForCallback, timeouts,
    # Lambda name). Absent builds exactly the request it always did.
    execution_config_overrides = _parse_overrides_prop(
        resource_properties.get("executionConfigOverrides"), "executionConfigOverrides")

    # Optional deploy-time asset capability exclusions for the bundle's triggers, keyed by workflow id.
    trigger_exclusion_overrides = _parse_trigger_exclusions_prop(
        resource_properties.get("triggerExclusionOverrides"))

    # Optional deploy-time launch limits for the bundle's workflow ({"perAssetPerMinute", "perWorkflowPerMinute"}).
    launch_rate_override = _parse_overrides_prop(
        resource_properties.get("launchRateOverride"), "launchRateOverride")

    requests = vsi.build_import_requests(
        bundle, resource_overrides, id_overrides, trigger_enabled_override=trigger_enabled_override,
        execution_config_overrides=execution_config_overrides,
        trigger_exclusion_overrides=trigger_exclusion_overrides,
        launch_rate_override=launch_rate_override)
    ids = vsi.collect_ids(bundle, id_overrides)

    applied = []
    for request in requests:
        applied.append(_apply_request(request))

    logger.info(f"Registered vamsSchema bundle: {ids} | {applied}")
    return {"ids": ids, "applied": applied}


def _archive_ids(resource_properties):
    """Resolve the ids an archive targets. For archive only the ids are needed; assemble the bundle
    when present, else fall back to id overrides alone (a Delete may arrive with only the
    physical-id ids)."""
    id_overrides = _parse_json_prop(resource_properties.get("idOverrides"))
    try:
        bundle = assemble_bundle(resource_properties)
        return vsi.collect_ids(bundle, id_overrides)
    except Exception:
        # Fall back to id overrides only (Delete of a resource created by an older revision).
        return {
            "pipelineDatabaseId": id_overrides.get("pipelineDatabaseId", vsi.GLOBAL_DATABASE),
            "pipelineId": id_overrides.get("pipelineId", ""),
            "workflowDatabaseId": id_overrides.get("workflowDatabaseId", vsi.GLOBAL_DATABASE),
            "workflowId": id_overrides.get("workflowId", ""),
        }


# Page size the archive path asks the trigger service for: its listing maximum.
_TRIGGER_LIST_PAGE_SIZE = "500"


def _list_workflow_trigger_keys(ids):
    """Every trigger key of the workflow a bundle registered, read through the trigger service to
    exhaustion. Returns [] when the workflow does not exist (404). Raises ImportError_ on any other
    non-200 response or a transport failure."""
    path = f"/database/{ids['workflowDatabaseId']}/workflows/{ids['workflowId']}/triggers"
    path_parameters = {"databaseId": ids["workflowDatabaseId"], "workflowId": ids["workflowId"]}
    keys = []
    query = {"maxItems": _TRIGGER_LIST_PAGE_SIZE, "pageSize": _TRIGGER_LIST_PAGE_SIZE}
    while True:
        status_code, inner = _invoke(
            vsi.TARGET_TRIGGER_SERVICE, "GET", path, path_parameters, query_parameters=query)
        if status_code == 404:
            return []
        if status_code != 200:
            raise ImportError_(
                f"Unexpected status {status_code} listing triggers of workflow '{ids['workflowId']}'")
        # A 200 whose body is not a listing page (a plain acknowledgement string) carries no keys.
        page = inner.get("message")
        page = page if isinstance(page, dict) else {}
        keys.extend(item.get("triggerType") for item in page.get("Items") or [] if item.get("triggerType"))
        next_token = page.get("NextToken")
        if not next_token:
            return keys
        query = dict(query, startingToken=next_token)


def _delete_workflow_triggers(ids, warnings):
    """DELETE every trigger of the workflow before it is archived, appending a warning instead of
    raising. A trigger row that outlives its workflow keeps matching uploads and costs a launch the
    execute handler refuses, so the teardown removes them here as well as through the workflow
    service's own archive."""
    if not ids.get("workflowId"):
        return
    try:
        trigger_keys = _list_workflow_trigger_keys(ids)
    except Exception as e:
        warnings.append(f"trigger listing: {e}")
        return
    for trigger_key in trigger_keys:
        # The key travels percent-encoded, as API Gateway delivers it: a "type#triggerId" key carries
        # a '#' that the trigger service decodes from the path parameter.
        encoded = quote(trigger_key, safe="")
        try:
            status_code, inner = _invoke(
                vsi.TARGET_TRIGGER_SERVICE, "DELETE",
                f"/database/{ids['workflowDatabaseId']}/workflows/{ids['workflowId']}/triggers/{encoded}",
                {"databaseId": ids["workflowDatabaseId"], "workflowId": ids["workflowId"],
                 "triggerType": encoded})
            if status_code not in (200, 404):
                warnings.append(f"trigger delete {trigger_key}: {inner.get('message', status_code)}")
        except Exception as e:
            warnings.append(f"trigger delete {trigger_key}: {e}")


def archive_bundle(resource_properties):
    """Archive (soft-delete) the built-in pipeline + workflow a bundle registered, deleting the
    workflow's triggers first. Best-effort: a stack teardown is never blocked by a missing/already-archived
    resource."""
    ids = _archive_ids(resource_properties)

    warnings = []
    _delete_workflow_triggers(ids, warnings)
    _archive_workflow(ids, warnings)
    _archive_pipeline(ids, warnings)
    return {"ids": ids, "warnings": warnings}


def _archive_workflow(ids, warnings):
    """DELETE (archive) one workflow by id, appending a warning instead of raising."""
    if not ids.get("workflowId"):
        return
    try:
        _invoke(vsi.TARGET_WORKFLOW_SERVICE, "DELETE",
                f"/database/{ids['workflowDatabaseId']}/workflows/{ids['workflowId']}",
                {"databaseId": ids["workflowDatabaseId"], "workflowId": ids["workflowId"]})
    except Exception as e:
        warnings.append(f"workflow archive: {e}")


def _archive_pipeline(ids, warnings):
    """DELETE (archive) one pipeline by id, appending a warning instead of raising."""
    if not ids.get("pipelineId"):
        return
    try:
        _invoke(vsi.TARGET_PIPELINE_SERVICE, "DELETE",
                f"/database/{ids['pipelineDatabaseId']}/pipelines/{ids['pipelineId']}",
                {"databaseId": ids["pipelineDatabaseId"], "pipelineId": ids["pipelineId"]})
    except Exception as e:
        warnings.append(f"pipeline archive: {e}")


def archive_superseded_ids(old_resource_properties, new_ids):
    """Archive the ids a previous revision of the resource registered when an Update changes them.

    CloudFormation delivers the prior properties on an Update as ``OldResourceProperties``, so a
    pipeline/workflow id change (e.g. an ``idOverrides.pipelineId`` rename) is detectable here: the
    retired rows stay registered and enabled otherwise. Only an id that actually changed is archived,
    so a plain re-register never touches the rows the same invocation just wrote. Best-effort —
    failures are returned as warnings."""
    if not old_resource_properties:
        return []
    try:
        old_ids = _archive_ids(old_resource_properties)
    except Exception as e:
        logger.exception(f"Failed resolving superseded ids: {e}")
        return [f"superseded id resolution: {e}"]

    warnings = []
    old_pipeline = (old_ids.get("pipelineDatabaseId"), old_ids.get("pipelineId"))
    if old_pipeline[1] and old_pipeline != (new_ids.get("pipelineDatabaseId"),
                                           new_ids.get("pipelineId")):
        logger.info(f"Archiving superseded pipeline {old_pipeline[0]}:{old_pipeline[1]}")
        _archive_pipeline(old_ids, warnings)
    old_workflow = (old_ids.get("workflowDatabaseId"), old_ids.get("workflowId"))
    if old_workflow[1] and old_workflow != (new_ids.get("workflowDatabaseId"),
                                            new_ids.get("workflowId")):
        logger.info(f"Archiving superseded workflow {old_workflow[0]}:{old_workflow[1]}")
        _archive_workflow(old_ids, warnings)
    return warnings


# ---------------------------------------------------------------------------
# CloudFormation custom-resource plumbing
# ---------------------------------------------------------------------------

def _physical_id(resource_properties, ids, fallback):
    """Physical id from the resolved pipeline id, so the CloudFormation resource is identifiable by
    the built-in it registers."""
    return ids.get("pipelineId") or resource_properties.get("logicalName") or fallback


def _response_data(result):
    """Flat string attributes returned to CloudFormation for the registration resource."""
    ids = result.get("ids") or {}
    data = {key: str(value) for key, value in ids.items()}
    applied = result.get("applied")
    if applied:
        data["applied"] = "; ".join(applied)
    warnings = result.get("warnings")
    if warnings:
        data["warnings"] = "; ".join(warnings)
    return data


def _parse_inline_bundle_for_log(properties):
    """Replace a JSON-string ``inlineBundle`` in place with its parsed structure, so the key walk
    reaches the content keys inside it. A value that does not parse to a dict/list cannot be walked at
    all; the key is kept so the record still shows a bundle was submitted."""
    inline = properties.get("inlineBundle")
    if not isinstance(inline, str):
        return
    try:
        parsed = json.loads(inline)
    except Exception:
        # Any parse failure yields the marker: json.loads raises past ValueError (a value nested
        # deeper than the interpreter's recursion limit raises RecursionError), and building the log
        # view runs ahead of the Delete branch whose archive is best-effort so that a malformed
        # bundle cannot block teardown.
        parsed = None
    properties["inlineBundle"] = parsed if isinstance(parsed, (dict, list)) else "<unparsable>"


def _loggable_event(event):
    """The event in a form safeLogger can still redact. Its ``inlineBundle`` carries template
    configBody / webFormJson / inputInstructions, which are redacted by key name — so the structure
    has to be walkable. An inlineBundle may arrive as a JSON string rather than an object — the form
    ``assemble_bundle`` also accepts — which the key walk sees as one opaque value. Parsed for the log
    view only, at the three places the bundle can sit; the event itself is left untouched."""
    if not isinstance(event, dict):
        return event
    loggable = dict(event)
    _parse_inline_bundle_for_log(loggable)
    for holder in ("ResourceProperties", "OldResourceProperties"):
        properties = loggable.get(holder)
        if isinstance(properties, dict):
            loggable[holder] = dict(properties)
            _parse_inline_bundle_for_log(loggable[holder])
    return loggable


def _log_import(event, result, request_type):
    """Record one import (a register or an archive) of a pipeline and workflow bundle."""
    ids = result.get("ids") or {}
    log_action(event, "pipelineImport", database_id=ids.get("pipelineDatabaseId"),
               pipelineId=ids.get("pipelineId"), workflowId=ids.get("workflowId"),
               item_count=len(result.get("applied") or []) if "applied" in result else None,
               changes={"applied": result["applied"]} if result.get("applied") else None,
               details={"requestType": request_type, "workflowDatabaseId": ids.get("workflowDatabaseId")})


@audited_handler
def lambda_handler(event, context: LambdaContext):
    """CloudFormation custom resource + direct-invoke handler. A CloudFormation event carries
    RequestType; a direct invoke (external self-registration) omits it and is treated as a register.

    As the ``onEventHandler`` of a custom-resource Provider, the CloudFormation response is written by
    the provider framework: this handler returns the ``{PhysicalResourceId, Data}`` shape on success
    and raises on failure so the framework signals FAILED and the deployment stops."""
    # Logged as a walkable structure, not a rendered string: safeLogger redacts the template content
    # keys an inlineBundle carries by key name only, which needs the structure intact.
    logger.info(_loggable_event(event))

    # Direct (non-CloudFormation) invoke: register + return the result inline.
    if "RequestType" not in event:
        result = register_bundle(event.get("ResourceProperties") or event)
        _log_import(event, result, "Register")
        return {"statusCode": 200, "body": json.dumps(result)}

    request_type = event["RequestType"]
    resource_properties = event.get("ResourceProperties", {}) or {}

    if request_type == "Delete":
        # A Delete must never block teardown: an archive failure is reported as a warning attribute
        # on an otherwise successful response. The physical id is left to the framework (a Delete may
        # not change it).
        try:
            result = archive_bundle(resource_properties)
        except Exception as e:
            logger.exception(f"Delete failed: {e}")
            result = {"warnings": [str(e)]}
        _log_import(event, result, request_type)
        return {"Data": _response_data(result)}

    if request_type not in ("Create", "Update"):
        raise ImportError_(f"Unsupported RequestType: {request_type}")

    result = register_bundle(resource_properties)
    # An Update that changes the resolved ids (e.g. an idOverrides.pipelineId rename) leaves the
    # previously registered rows behind: the physical id is unchanged, so CloudFormation issues no
    # replacement and no Delete for them. Archive them from the Update itself, using the prior
    # properties CloudFormation supplies as OldResourceProperties.
    if request_type == "Update":
        superseded = archive_superseded_ids(
            event.get("OldResourceProperties") or {}, result.get("ids", {}))
        if superseded:
            result["warnings"] = list(result.get("warnings") or []) + superseded
    _log_import(event, result, request_type)

    physical_id = event.get("PhysicalResourceId") or _physical_id(
        resource_properties, result.get("ids", {}), context.log_stream_name)
    return {"PhysicalResourceId": physical_id, "Data": _response_data(result)}
