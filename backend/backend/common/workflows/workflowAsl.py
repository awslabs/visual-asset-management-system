# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Workflow record -> Step Functions ASL adapter.

The shared ASL generator (common/workflows/workflowAslBuilder.generate_workflow_asl) consumes flat
pipeline dicts — it reads each pipeline's `name`, `pipelineExecutionType`, `waitForCallback`,
`taskTimeout`, `taskHeartbeatTimeout`, and a `userProvidedResource` JSON string. A pipeline record
stores that information structurally in its `executionConfig` map. This module bridges the two:
`to_asl_pipeline_dict` maps a pipeline record + its workflow job name into the flat dict the
generator/builders expect.

`deploy_state_machine` generates the full ASL (per-pipeline task states + interim-tracking /
error-handler / process-output scaffolding) and creates or updates the Step Functions state machine
with create_state_machine/update_state_machine. The scaffolding Lambda names + IAM role + partition it
needs are read LAZILY from the environment inside the function (not at import), so this module keeps
its no-AWS/no-env import contract: importing it — as the pipeline/workflow read paths and tests do —
triggers no boto3 client build and no env lookup.
"""

import hashlib
import json
import os
import time
import uuid

import boto3
from botocore.config import Config

from customLogging.logger import safeLogger
from common.largeObjectCopy import MAX_OUTPUT_INGESTION_WAIT_HOURS
from common.workflows.workflowAslBuilder import generate_workflow_asl
from common.workflows.stepfunctions_builder import (
    create_state_machine,
    update_state_machine,
    publish_state_machine_version,
)

logger = safeLogger()

# ASL schema version stamped on the workflow record. A workflow deployed with an older version is
# redeployed by its next launch or pipeline refresh (deployment_matches -> asl_schema_current, which
# compares the stored aslSchemaVersion). Bump it, together with workflowAslBuilder.ASL_SCHEMA_VERSION,
# whenever the builders change every definition. 2 adds the wait for large outputs (#1123); 3 adds the
# process-output retry of Sandbox.Timedout and EarlierIngestionInProgress (#1290, #1271); 4 the retry
# of a refused resource-name lookup on the scaffolding states (#1187); 5 that retry's 15 s first
# interval (#1187); 6 the retry of CrossCallThrottled by the throttle retrier (#1857); 7 the output
# asset's root key in the interim state's payload (#2292).
ASL_SCHEMA_VERSION = 7

# Published versions kept per workflow state machine. Step Functions caps a state machine at 1000
# versions; older ones are deleted after each deploy. A launch reads the newest from the workflow
# record, so a handful of older ones only has to cover a launch that read the record just before a
# few redeploys landed.
MAX_RETAINED_STATE_MACHINE_VERSIONS = 5

# Bounded retry for the ConflictException Step Functions raises on overlapping publishes.
MAX_PUBLISH_CONFLICT_RETRIES = 3
PUBLISH_CONFLICT_BACKOFF_SECONDS = 0.5

# Configure AWS clients with retry configuration.
_retry_config = Config(retries={"max_attempts": 5, "mode": "adaptive"})


def _execution_config_to_user_resource(execution_config):
    """Map an executionConfig map to the `userProvidedResource` dict the task builders read.

    The builders read: resourceId (Lambda fn / SQS QueueUrl / EventBridge bus), resourceType,
    eventSource / eventDetailType (EventBridge), and the deadline* fields (DeadlineCloud). The stored
    executionConfig nests these under per-type blocks (lambda/sqs/eventBridge/deadlineCloud)."""
    execution_config = execution_config or {}
    exec_type = execution_config.get("executionType", "Lambda")
    lam = execution_config.get("lambda") or {}
    sqs = execution_config.get("sqs") or {}
    eb = execution_config.get("eventBridge") or {}
    dc = execution_config.get("deadlineCloud") or {}

    if exec_type == "SQS":
        return {"resourceType": "SQS", "resourceId": sqs.get("queueUrl", "")}
    if exec_type == "EventBridge":
        return {
            "resourceType": "EventBridge",
            "resourceId": eb.get("busArn", "") or "default",
            "eventSource": eb.get("source", ""),
            "eventDetailType": eb.get("detailType", ""),
        }
    if exec_type == "DeadlineCloud":
        # The numeric fields are loaded from DynamoDB as Decimal; coerce to int so the resulting
        # dict is JSON-serializable (json.dumps cannot encode Decimal). Absent values stay None.
        def _as_int(v):
            return int(v) if v not in (None, "") else v
        return {
            "resourceType": "DeadlineCloud",
            "resourceId": "",
            "deadlineFarmId": dc.get("farmId", ""),
            "deadlineQueueId": dc.get("queueId", ""),
            "deadlineStorageProfileId": dc.get("storageProfileId", ""),
            "deadlineTemplate": dc.get("template", ""),
            "deadlineTemplateType": dc.get("templateType", "YAML") or "YAML",
            "deadlinePriority": _as_int(dc.get("priority")),
            "deadlineMaxRetriesPerTask": _as_int(dc.get("maxRetriesPerTask")),
            "deadlineMaxFailedTasksCount": _as_int(dc.get("maxFailedTasksCount")),
        }
    # Lambda (default): resourceId is the target Lambda function name/ARN.
    return {"resourceType": "Lambda", "resourceId": lam.get("resourceId", ""), "isProvided": True}


def to_asl_pipeline_dict(pipeline_record, job_name=""):
    """Map a pipeline record (+ workflow-ref job name) to the flat pipeline dict the shared ASL
    generator + task builders consume. `name` uses the workflow ref's job name when provided, else
    the pipeline id (the generator uses `name` for state/job names + output-path templates)."""
    execution_config = pipeline_record.get("executionConfig", {}) or {}
    return {
        "name": job_name or pipeline_record.get("pipelineId", ""),
        "pipelineId": pipeline_record.get("pipelineId", ""),
        "databaseId": pipeline_record.get("databaseId", ""),
        "pipelineExecutionType": execution_config.get("executionType", "Lambda"),
        "waitForCallback": execution_config.get("waitForCallback", "Disabled"),
        "taskTimeout": execution_config.get("taskTimeout", ""),
        "taskHeartbeatTimeout": execution_config.get("taskHeartbeatTimeout", ""),
        "userProvidedResource": json.dumps(_execution_config_to_user_resource(execution_config)),
    }


def to_asl_pipeline_dicts(ref_records):
    """Map a list of (ref, pipeline_record) tuples (workflow order) to flat pipeline dicts. A ref is
    either a request model (attribute access) or a stored specifiedPipelines entry (a dict)."""
    return [to_asl_pipeline_dict(rec, _ref_job_name(ref)) for ref, rec in ref_records]


def _ref_job_name(ref):
    if isinstance(ref, dict):
        return ref.get("jobName", "") or ""
    return getattr(ref, "jobName", "") or ""


def pipeline_asl_fingerprint(pipeline_record):
    """Stable hash of everything a pipeline record contributes to a workflow's state machine
    definition: the flat dict the ASL generator reads, minus the workflow-owned step `name`.

    Two records with the same fingerprint produce the same task state, so a workflow whose stored
    fingerprints equal its pipelines' current ones is running a definition built from their current
    settings. The resource block is compared parsed, so key order inside it does not matter."""
    flat = to_asl_pipeline_dict(pipeline_record or {})
    flat.pop("name", None)
    flat["userProvidedResource"] = json.loads(flat.get("userProvidedResource") or "{}")
    canonical = json.dumps(flat, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def workflow_pipeline_fingerprints(pipeline_records):
    """{"pipelineDatabaseId:pipelineId": fingerprint} for the pipelines a workflow references. The
    definition schema is compared separately (asl_schema_current), so this map stays per pipeline."""
    return {
        f"{rec.get('databaseId', '')}:{rec.get('pipelineId', '')}": pipeline_asl_fingerprint(rec)
        for rec in pipeline_records or []
    }


def fingerprints_match(workflow_item, pipeline_records):
    """True when the workflow record names a published version AND its stored per-pipeline
    fingerprints equal these pipeline records' current ones — i.e. the version was built from exactly
    these settings. A record written before versions and fingerprints were stored never matches."""
    if not (workflow_item or {}).get("workflowVersionArn"):
        return False
    stored = (workflow_item or {}).get("pipelineFingerprints") or {}
    return dict(stored) == workflow_pipeline_fingerprints(pipeline_records)


def asl_schema_current(workflow_item):
    """True when the workflow's deployed definition was generated with the current ASL schema and
    with the current maximum output-ingestion wait (the wait is baked into the definition, so a
    release that changes MAX_OUTPUT_INGESTION_WAIT_HOURS redeploys the workflow at its next launch)."""
    item = workflow_item or {}
    if str(item.get("aslSchemaVersion") or "") != str(ASL_SCHEMA_VERSION):
        return False
    return str(item.get("outputIngestionWaitHours") or "") == str(_max_wait_hours())


def deployment_matches(workflow_item, pipeline_records):
    """True when the deployed version was built from these pipeline records (fingerprints_match) with
    the current ASL schema. A workflow deployed with an older schema is redeployed by its next launch
    or pipeline refresh, which is how existing workflows move to a new definition."""
    return fingerprints_match(workflow_item, pipeline_records) and asl_schema_current(workflow_item)


def _deploy_env():
    """Read the state-machine deployment values from the environment (lazily, so import stays
    AWS/env-free). Raises if a required value is unset."""
    return {
        "process_workflow_output_function": os.environ["PROCESS_WORKFLOW_OUTPUT_LAMBDA_FUNCTION_NAME"],
        "interim_tracking_function": os.environ["INTERIM_PIPELINE_TRACKING_LAMBDA_FUNCTION_NAME"],
        "error_handler_function": os.environ["HANDLE_EXECUTION_ERROR_LAMBDA_FUNCTION_NAME"],
        "role_arn": os.environ["LAMBDA_ROLE_ARN"],
        "log_group_arn": os.environ["LOG_GROUP_ARN"],
        # Deployment partition for the service-integration ARNs embedded in the ASL (defaults to
        # commercial "aws"); GovCloud/China/ISO inject the matching partition.
        "aws_partition": os.environ.get("AWS_PARTITION", "aws") or "aws",
        # Maximum wait for large outputs (common.largeObjectCopy MAX_OUTPUT_INGESTION_WAIT_HOURS).
        "max_output_ingestion_wait_hours": _max_wait_hours(),
    }


def _max_wait_hours():
    """The maximum output-ingestion wait, in hours (a fixed value)."""
    return MAX_OUTPUT_INGESTION_WAIT_HOURS


def _sf_client():
    """Build a retry-configured Step Functions client lazily (kept out of import to preserve the
    no-AWS-at-import contract)."""
    return boto3.client("stepfunctions", config=_retry_config)


def _state_machine_exists(sf_client, workflow_arn):
    """True if the state machine ARN still resolves. Any other describe failure propagates: treating
    it as absent would create a second state machine and orphan the recorded one."""
    try:
        sf_client.describe_state_machine(stateMachineArn=workflow_arn)
        return True
    except sf_client.exceptions.StateMachineDoesNotExist:
        logger.warning(f"State machine does not exist: {workflow_arn}")
        return False
    except Exception as e:
        logger.exception(f"Error verifying state machine existence for {workflow_arn}: {e}")
        raise


# Tags of a state machine VAMS creates for a workflow. The state machine is not a stack resource, so
# deleting the stack leaves it; the tags let an administrator find it once the stack is gone (the
# uninstall guide's "Workflow state machines and asset subscription topics"). VAMS never deletes it.
STATE_MACHINE_TAG_CREATED_BY = "VAMS:createdBy"
STATE_MACHINE_TAG_STACK = "VAMS:stack"
STATE_MACHINE_CREATED_BY = "VAMS workflow"


def _tag_state_machine(sf_client, state_machine_arn):
    """Tag a state machine VAMS created, best effort.

    A separate TagResource rather than CreateStateMachine's tags, so a refused tag (a custom role
    without states:TagResource, an organization tag policy, throttling) leaves the state machine and the
    workflow save as they are; the refusal is logged and the state machine stays untagged."""
    tags = [{"key": STATE_MACHINE_TAG_CREATED_BY, "value": STATE_MACHINE_CREATED_BY}]
    stack_name = os.environ.get("VAMS_STACK_NAME", "")
    if stack_name:
        tags.append({"key": STATE_MACHINE_TAG_STACK, "value": stack_name})
    try:
        sf_client.tag_resource(resourceArn=state_machine_arn, tags=tags)
    except Exception as e:
        logger.warning(f"Tagging state machine {state_machine_arn} failed (non-fatal): {e}")


def _generate_state_machine_name(workflow_id):
    """Build a unique, <=80-char, 'vams-'-prefixed state machine name."""
    # uuid1 only makes a state-machine or job name unique; the value is neither a secret nor a
    # capability token, so predictability has no security consequence.
    # nosemgrep: python.lang.security.insecure-uuid-version.insecure-uuid-version
    suffix = uuid.uuid1().hex[:8]
    name = workflow_id[:80 - len("vams-") - len(suffix)]
    return "vams-" + name + suffix


def _is_conflict(error):
    """True for the Step Functions ConflictException raised when two publishes of one state machine
    (or a publish and a version delete) overlap."""
    code = getattr(error, "response", {}).get("Error", {}).get("Code", "")
    return code == "ConflictException"


def _with_conflict_retry(operation):
    """Run a publishing call, retrying a ConflictException a bounded number of times. A workflow can
    be redeployed by a save, a pipeline-change refresh and a launch at the same moment, and Step
    Functions rejects overlapping publishes of one state machine rather than queueing them."""
    for attempt in range(MAX_PUBLISH_CONFLICT_RETRIES + 1):
        try:
            return operation()
        except Exception as e:
            if not _is_conflict(e) or attempt == MAX_PUBLISH_CONFLICT_RETRIES:
                raise
            logger.info(f"State machine publish conflicted; retrying (attempt {attempt + 1})")
            time.sleep(PUBLISH_CONFLICT_BACKOFF_SECONDS * (attempt + 1))


def prune_state_machine_versions(sf_client, state_machine_arn, keep_version_arns=(),
                                 recorded_version_arn=""):
    """Delete published versions beyond the newest MAX_RETAINED_STATE_MACHINE_VERSIONS that are older
    than recorded_version_arn (the version the workflow record named when the deploy read it), never
    one named in keep_version_arns. Every deploy publishes one, and Step Functions caps a state
    machine's versions, so unpruned versions would eventually block every save of a long-lived
    workflow.

    A version newer than the recorded one is never deleted: concurrent redeploys each publish one,
    and any of them may be the one the winning write records, so a burst of them must not prune the
    version that becomes the record's. When the recorded version is not listed (none recorded yet,
    or it is gone), nothing is deleted; the next deploy that reads a listed version prunes.

    Deleting a version stops new executions from starting on it and leaves its in-progress executions
    running. Best-effort: a failure is logged and the next deploy retries the sweep."""
    keep = {arn for arn in keep_version_arns if arn}
    try:
        newest_first = []
        kwargs = {"stateMachineArn": state_machine_arn}
        while True:
            # Newest first (ListStateMachineVersions orders by creation time, descending).
            response = sf_client.list_state_machine_versions(**kwargs) or {}
            for version in response.get("stateMachineVersions", []) or []:
                version_arn = (version or {}).get("stateMachineVersionArn", "")
                if version_arn:
                    newest_first.append(version_arn)
            if not response.get("nextToken"):
                break
            kwargs["nextToken"] = response["nextToken"]
        if not recorded_version_arn or recorded_version_arn not in newest_first:
            return
        # Keep the recorded version, every version newer than it, and at least the newest
        # MAX_RETAINED_STATE_MACHINE_VERSIONS.
        retained = max(MAX_RETAINED_STATE_MACHINE_VERSIONS, newest_first.index(recorded_version_arn) + 1)
        for version_arn in newest_first[retained:]:
            if version_arn not in keep:
                sf_client.delete_state_machine_version(stateMachineVersionArn=version_arn)
    except Exception as e:
        logger.warning(f"Pruning state machine versions for {state_machine_arn} failed "
                       f"(non-fatal): {e}")


def deploy_state_machine(database_id, workflow_id, ref_records, existing_arn="", job_names=None,
                         recorded_version_arn=""):
    """Generate the workflow ASL from its referenced pipelines, deploy the Step Functions state
    machine, and publish the deployed revision as a version. Returns
    (state_machine_arn, job_names, state_machine_version_arn).

    Creates a new state machine when there is no existing ARN (or the recorded ARN no longer exists —
    the orphaned-record case), otherwise updates the existing one in place (preserving its ARN +
    execution history). The ASL is produced by the shared generator from the flat pipeline dicts
    to_asl_pipeline_dicts(ref_records) yields, using the scaffolding Lambda names + IAM role read
    lazily from the environment.

    job_names are the per-pipeline job names the generator baked into the ASL's output S3 paths
    (ordered to match ref_records). Passing the previously stored names keeps them when they still
    fit the steps (workflowAslBuilder.reusable_job_names), so a redeploy of an unchanged step list
    leaves every output prefix where it was. The caller persists them on the workflow record's
    `jobNames` so the execute handler reconstructs the identical output prefixes.

    The version is immutable: an execution started on its ARN runs exactly this definition, which an
    execution started on the unqualified ARN right after an update is not guaranteed to do. The
    caller persists it with the job names, and the execute handler starts on it. recorded_version_arn
    is the version the workflow record named when the caller read it; older versions are pruned only
    past it (prune_state_machine_versions).

    Raises on a deployment failure (missing env, ASL/validation error, or a boto3 error) so the
    caller aborts the save rather than persisting a workflow whose state machine was not deployed."""
    if not ref_records:
        # No pipelines to deploy (empty workflow): keep any existing ARN, deploy nothing.
        return existing_arn or "", [], ""

    env = _deploy_env()
    sf_client = _sf_client()

    pipelines = to_asl_pipeline_dicts(ref_records)
    workflow_definition, job_names = generate_workflow_asl(
        pipelines, database_id, workflow_id,
        process_workflow_output_function=env["process_workflow_output_function"],
        interim_tracking_function=env["interim_tracking_function"],
        error_handler_function=env["error_handler_function"],
        aws_partition=env["aws_partition"],
        job_names=job_names,
        max_output_ingestion_wait_hours=env.get("max_output_ingestion_wait_hours") or _max_wait_hours(),
    )

    # Update in place only when the recorded ARN still resolves; otherwise (new workflow or orphaned
    # record whose state machine was deleted) create a fresh state machine.
    if existing_arn and _state_machine_exists(sf_client, existing_arn):
        logger.info(f"Updating existing state machine for workflow {workflow_id}")
        version_arn = _with_conflict_retry(lambda: update_state_machine(
            sf_client=sf_client,
            state_machine_arn=existing_arn,
            definition=workflow_definition,
            role_arn=env["role_arn"],
            log_group_arn=env["log_group_arn"],
            publish=True,
        ))
        state_machine_arn = existing_arn
    else:
        logger.info(f"Creating new state machine for workflow {workflow_id}")
        state_machine_arn = create_state_machine(
            sf_client=sf_client,
            name=_generate_state_machine_name(workflow_id),
            definition=workflow_definition,
            role_arn=env["role_arn"],
            log_group_arn=env["log_group_arn"],
            state_machine_type="STANDARD",
        )
        _tag_state_machine(sf_client, state_machine_arn)
        version_arn = _with_conflict_retry(
            lambda: publish_state_machine_version(sf_client, state_machine_arn))

    prune_state_machine_versions(sf_client, state_machine_arn, keep_version_arns=[version_arn],
                                 recorded_version_arn=recorded_version_arn)
    return state_machine_arn, job_names, version_arn or ""
