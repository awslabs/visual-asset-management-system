#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""OpenPipeline - Asset Data Catalog catalog. Starts the catalog pipeline's state machine on the run's task token."""

import datetime
import json
import os
import time
import uuid

import catalogClients
import executionLogKeys
import manifestHelper
from customLogging.logger import safeLogger

logger = safeLogger(service="OpenPipeline-AssetDataCatalog")

sfn = catalogClients.client("stepfunctions")
events_client = catalogClients.client("events")

CATALOG_STATE_MACHINE_ARN = os.environ["CATALOG_STATE_MACHINE_ARN"]
ORCHESTRATION_BUS_NAME = os.environ.get("ORCHESTRATION_BUS_NAME", "")
STATE_MACHINE_LOG_GROUP_NAME = os.environ.get("STATE_MACHINE_LOG_GROUP_NAME", "")
STATE_MACHINE_LOG_GROUP_ARN = os.environ.get("STATE_MACHINE_LOG_GROUP_ARN", "")
# The Fargate extractor's vended container log group and job definition name; set only when the Batch arm is
# deployed. The container log source is registered only when both are set.
BATCH_JOB_LOG_GROUP_NAME = os.environ.get("BATCH_JOB_LOG_GROUP_NAME", "")
BATCH_JOB_LOG_GROUP_ARN = os.environ.get("BATCH_JOB_LOG_GROUP_ARN", "")
BATCH_JOB_DEFINITION_NAME = os.environ.get("BATCH_JOB_DEFINITION_NAME", "")
CATALOG_FUNCTION_NAMES = os.environ.get("CATALOG_FUNCTION_NAMES", "")

# The top-level states of the catalog state machine (each equal to its ASL state name). A state inside the
# ExtractMap child is named by no literal here: the Fargate job's state name is FARGATE_EXTRACT_CHILD_STATE below,
# which a stage-name scan of this module must not collect.
CATALOG_GATE_STATE_NAME = "CatalogGateTask"
RESOLVE_SCHEMA_STATE_NAME = "ResolveSchemaTask"
EXTRACT_MAP_STATE_NAME = "ExtractMap"
COMMIT_STATE_NAME = "CommitTask"
WRITE_REPORT_STATE_NAME = "WriteReportTask"
PIPELINE_END_STATE_NAME = "PipelineEndTask"
TOP_LEVEL_STATE_NAMES = (CATALOG_GATE_STATE_NAME, RESOLVE_SCHEMA_STATE_NAME, EXTRACT_MAP_STATE_NAME,
                         COMMIT_STATE_NAME, WRITE_REPORT_STATE_NAME, PIPELINE_END_STATE_NAME)
FARGATE_EXTRACT_CHILD_STATE = "FargateExtractJob"

LAMBDA_LOG_GROUP_PREFIX = "/aws/lambda/"
OPEN_PIPELINE_LOG_LABEL = "openPipeline Lambda"
REGISTER_DETAIL_TYPE = "pipeline.execution.register"
SUB_EXECUTION_LABEL = "Asset Data Catalog processing"
STATE_MACHINE_LOG_LABEL = "Asset Data Catalog state machine"

# The state-machine input: what vamsExecute forwards, unchanged. The executing identity is the user id only.
_FORWARDED_FIELDS = (
    "workflowExecutionId", "pipelineExecutionId", "orchestrationEventPrefix", "databaseId", "assetId", "bucketId",
    "relativeFileKey", "inputVersionId", "assetRootS3Key", "changeUserId", "inputConfigurationS3Location",
    "outputS3AssetResultsPath", "auxRunPrefix",
)


def abort_external_workflow(error, task_token):
    """Fail the parent workflow's task token. The token is a bearer credential and is never logged."""
    if not task_token:
        return
    logger.info("Aborting pipeline: failing the external workflow task", error=error)
    try:
        sfn.send_task_failure(taskToken=task_token, error="Pipeline Failure: " + error,
                              cause="See AWS cloudwatch logs for error cause.")
    except Exception as e:
        logger.error(f"Failed to send task failure callback: {type(e).__name__}")


def batch_container_log_entry():
    """The log source for the Fargate extractor's container, streamed under ``<jobDefinitionName>/default/``.
    None unless the group and the job definition are both configured."""
    if not (BATCH_JOB_LOG_GROUP_NAME or BATCH_JOB_LOG_GROUP_ARN) or not BATCH_JOB_DEFINITION_NAME:
        return None
    return {
        "logGroupArn": BATCH_JOB_LOG_GROUP_ARN,
        "logGroupName": BATCH_JOB_LOG_GROUP_NAME,
        "logStreamName": "",
        "logStreamPrefix": f"{BATCH_JOB_DEFINITION_NAME}/default/",
        "stageName": EXTRACT_MAP_STATE_NAME,
        "sourceType": "batch",
        "label": f"{EXTRACT_MAP_STATE_NAME} container",
    }


def _function_names():
    """{state name: function name} from CATALOG_FUNCTION_NAMES; {} when unset or not a JSON object."""
    try:
        names = json.loads(CATALOG_FUNCTION_NAMES or "{}")
    except ValueError:
        logger.warning("CATALOG_FUNCTION_NAMES is not JSON; the Lambda log sources are not registered")
        return {}
    return names if isinstance(names, dict) else {}


def lambda_log_entry(function_name, state_name, label):
    """The log source for one Lambda: its /aws/lambda/<function> group, in the account, Region and partition of
    the state machine's group. None without a function name."""
    if not isinstance(function_name, str) or not function_name:
        return None
    group_name = LAMBDA_LOG_GROUP_PREFIX + function_name
    arn_prefix, separator, _ = STATE_MACHINE_LOG_GROUP_ARN.partition(":log-group:")
    entry = {
        "logGroupArn": arn_prefix + separator + group_name if separator else "",
        "logGroupName": group_name,
        "logStreamName": "",
        "logStreamPrefix": "",
        "sourceType": "lambda",
        "label": label,
    }
    if state_name:
        entry["stageName"] = state_name
    return entry


def lambda_log_entries():
    """openPipeline's own group, then each state's Lambda: the top-level states in machine order, then any other
    entry of CATALOG_FUNCTION_NAMES, which runs inside the ExtractMap child and is registered under that stage."""
    entries = [lambda_log_entry(os.environ.get("AWS_LAMBDA_FUNCTION_NAME", ""), "", OPEN_PIPELINE_LOG_LABEL)]
    names = _function_names()
    for state_name in TOP_LEVEL_STATE_NAMES:
        entries.append(lambda_log_entry(names.get(state_name), state_name, f"{state_name} Lambda"))
    for state_name, function_name in names.items():
        if isinstance(state_name, str) and state_name and state_name not in TOP_LEVEL_STATE_NAMES:
            entries.append(lambda_log_entry(function_name, EXTRACT_MAP_STATE_NAME, f"{state_name} Lambda"))
    return [entry for entry in entries if entry]


def register_sub_execution(orchestration_event_prefix, sub_execution_arn):
    """Best-effort: report this sub-state-machine execution and its log sources to the orchestration bus."""
    if not ORCHESTRATION_BUS_NAME or not orchestration_event_prefix:
        logger.info("Orchestration bus/prefix not configured; skipping sub-process registration")
        return
    pipeline_execution_id = manifestHelper.pipeline_execution_id_from_event_prefix(orchestration_event_prefix)
    if not pipeline_execution_id:
        logger.warning("Could not derive pipelineExecutionId from event prefix; skipping registration")
        return
    detail = {"pipelineExecutionId": pipeline_execution_id,
              "subExecution": {"stateMachineArn": CATALOG_STATE_MACHINE_ARN,
                               "executionArn": sub_execution_arn or "", "label": SUB_EXECUTION_LABEL}}
    logs = []
    if STATE_MACHINE_LOG_GROUP_NAME or STATE_MACHINE_LOG_GROUP_ARN:
        logs.append({"logGroupArn": STATE_MACHINE_LOG_GROUP_ARN, "logGroupName": STATE_MACHINE_LOG_GROUP_NAME,
                     "logStreamName": "", "sourceType": "stateMachine", "label": STATE_MACHINE_LOG_LABEL})
    container_log = batch_container_log_entry()
    if container_log:
        logs.append(container_log)
    logs.extend(lambda_log_entries())
    if logs:
        detail["logs"] = logs
    try:
        events_client.put_events(Entries=[{"EventBusName": ORCHESTRATION_BUS_NAME,
                                           "Source": orchestration_event_prefix,
                                           "DetailType": REGISTER_DETAIL_TYPE,
                                           "Detail": json.dumps(detail)}])
    except Exception as e:  # nosec B110 - registration is best-effort; never fail the pipeline
        logger.warning(f"Sub-process registration failed (non-critical): {type(e).__name__}")


def lambda_handler(event, context):
    executionLogKeys.bind_execution_ids(logger, event)
    # Identifiers only: the event carries the parent workflow's task token, so it is never rendered whole.
    logger.info("Event", assetId=event.get("assetId", ""), databaseId=event.get("databaseId", ""),
                workflowExecutionId=event.get("workflowExecutionId", ""), eventKeys=sorted(event))

    external_sfn_task_token = event.get("sfnExternalTaskToken", "") or ""
    # The execution name is unique per start; the random suffix keeps starts within one millisecond distinct.
    job_name = f"CatalogJob_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S_%f')[:-3]}_{uuid.uuid4().hex[:8]}"
    sfn_input = {
        "externalSfnTaskToken": external_sfn_task_token,
        "excludeLocations": list(event.get("excludeLocations") or []),
        "startedAt": int(time.time()),
        # The launch context vamsExecute read from the manifest, or None for a direct run; the gate validates it.
        "systemExecutionContext": event.get("systemExecutionContext"),
    }
    for field in _FORWARDED_FIELDS:
        sfn_input[field] = event.get(field, "") or ""
    try:
        logger.info("Starting the catalog state machine", jobName=job_name, inputKeys=sorted(sfn_input))
        response = sfn.start_execution(stateMachineArn=CATALOG_STATE_MACHINE_ARN, name=job_name,
                                       input=json.dumps(sfn_input))
        register_sub_execution(sfn_input["orchestrationEventPrefix"], response.get("executionArn", ""))
    except Exception as e:
        logger.exception(e)
        abort_external_workflow("Internal Server Error", external_sfn_task_token)
        return {"statusCode": 500, "body": {"message": "Internal Server Error"}}
    return {"statusCode": 200, "body": {"message": "Starting the Asset Data Catalog state machine",
                                        "execution": {"executionArn": response.get("executionArn", ""),
                                                   "startDate": str(response.get("startDate", ""))}}}
