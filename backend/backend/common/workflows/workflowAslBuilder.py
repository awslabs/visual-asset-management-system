# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Builds a workflow's Amazon States Language definition from its ordered pipeline list.

A pure function of (pipelines, workflowId) plus four deployment-specific values the caller passes
explicitly (rather than reading module globals): the process-output / interim-tracking /
error-handler Lambda function names and the AWS partition. Has no AWS or env dependency at import —
only the side-effect-free stepfunctions_builder + s3PathPatterns imports.
"""

import uuid

from customLogging.logger import safeLogger
from common.workflows.stepfunctions_builder import (
    create_lambda_task_state,
    create_fail_state,
    create_retry_config,
    create_catch_all_configs,
    create_workflow_definition,
    create_interim_tracking_state,
    create_error_handler_state,
    get_task_builder,
)
from common.s3PathPatterns import (
    PIPELINES_PREFIX,
    PIPELINE_OUTPUT_PREFIX,
    PIPELINE_OUTPUT_FILES_PREFIX,
    PIPELINE_OUTPUT_PREVIEWS_PREFIX,
    PIPELINE_OUTPUT_METADATA_PREFIX,
    PIPELINE_OUTPUT_RESULTS_PREFIX,
)

logger = safeLogger()

# ASL schema version stamped in the definition Comment field; equal to workflowAsl.ASL_SCHEMA_VERSION
# (bumped together, see there). 2 adds the wait for large outputs after the process-output state
# (AwaitOutputIngestion + FinalizeOutputs); 3 the process-output retry of Sandbox.Timedout and
# EarlierIngestionInProgress (#1290, #1271); 4 the retry of a refused resource-name lookup on the
# scaffolding states (RESOURCE_NAME_UNAVAILABLE_RETRIER, #1187); 5 that retrier's 15 s first interval;
# 6 THROTTLE_RETRIER also retries CrossCallThrottled (#1857); 7 the interim state passes the output
# asset's root key to the next step's manifest (outputAssetRootS3Key, #2292).
ASL_SCHEMA_VERSION = 7

# Default maximum wait for large outputs. Mirrors common.largeObjectCopy MAX_OUTPUT_INGESTION_WAIT_HOURS
# (this module keeps its import-free contract; a unit test pins the two equal).
DEFAULT_MAX_OUTPUT_INGESTION_WAIT_HOURS = 48

# State ids of the large-output wait (fixed: they appear once per definition).
INGESTION_CHOICE_STATE_ID = "OutputIngestionPending"
AWAIT_INGESTION_STATE_ID = "AwaitOutputIngestion"
INGESTION_TIMEOUT_STATE_ID = "OutputIngestionTimedOut"
FINALIZE_OUTPUTS_STATE_ID = "FinalizeOutputs"
WORKFLOW_SUCCEEDED_STATE_ID = "WorkflowSucceeded"
INGESTION_TIMEOUT_ERROR = "OutputIngestionTimeout"

# Lambda throttling on the output states (process-output, the ingestion wait, finalize) waits for
# capacity with long jittered backoff instead of failing the run, whose error handler
# would then cancel the run's copies. A throttled invoke never ran the handler, so retrying it repeats
# nothing. It is listed first: Step Functions uses the first retrier whose errors match. The copy
# engine's tasks use the same values (infra assetFunctions.ts THROTTLE_RETRY). With full
# jitter each delay is uniform between 0 and its computed value (10 s doubling to a 300 s cap), so 99
# attempts wait about 4 hours on average and at most about 7.9 hours.
# CrossCallThrottled is the output step's own error for a synchronous call (file ingestion, metadata
# service) that Lambda throttled on every in-invocation attempt: the callee never ran, so the retried
# step repeats nothing (#1857).
THROTTLE_RETRIER = {
    "ErrorEquals": ["Lambda.TooManyRequestsException", "CrossCallThrottled"],
    "IntervalSeconds": 10,
    "BackoffRate": 2.0,
    "MaxAttempts": 99,
    "MaxDelaySeconds": 300,
    "JitterStrategy": "FULL",
}

# The output step states (process-output, the ingestion wait, finalize) raise
# LargeObjectCopyEngineBusy (common.largeObjectCopy) when the copy engine was still throttled after
# the invocation's own waiting. That is not a failure: the state is retried, so a throttle slows the
# run and never ends it FAILED while its copies are alive. Bounded; the wait state's own timeout
# (the maximum output-ingestion wait) is unchanged, and an exhausted retry goes to the usual Catch.
ENGINE_BUSY_ERROR = "LargeObjectCopyEngineBusy"
ENGINE_BUSY_RETRIER = {
    "ErrorEquals": [ENGINE_BUSY_ERROR],
    "IntervalSeconds": 30,
    "BackoffRate": 2.0,
    "MaxAttempts": 8,
    "MaxDelaySeconds": 300,
    "JitterStrategy": "FULL",
}

# The VAMS Lambdas behind the scaffolding states (process-output, the ingestion wait, finalize, the
# interim pipeline tracking and the error handler) resolve their resource names at import (backend
# Rule 10). When Parameter Store throttles a burst of cold starts, common.resourceNames refuses the
# lookup with ResourceNameUnavailableError and the Lambda's init fails, so its handler never ran and
# a retry repeats nothing. Lambda re-runs a failed init once and then discards the environment, so the
# state's next attempt starts cold again: this retrier spaces the attempts out until the burst is
# over instead of failing the run at the first refusal. A handler that has started holds every
# published name from its init sweep and is never refused one. The process-output Lambda also raises
# the error when a function it calls synchronously (file ingestion, the metadata service, the copy
# engine) could not start for the same reason; it first releases its ingest-ledger claims on what that
# call did not ingest, so the retry ingests exactly the rest (#1271). On a test deployment, 1,000 runs
# at about 7 per second kept Parameter Store throttled for 150 to 240 seconds (#1187). The delays
# double from 15 s to a 60 s cap, so early retries do not add to the burst; with full jitter, 12
# attempts wait about 5.4 minutes on average and at most about 10.8 minutes, on top of each attempt's
# own refused start. Listed before any States.ALL retrier the state carries, since Step Functions uses
# the first retrier whose errors match.
RESOURCE_NAME_UNAVAILABLE_ERROR = "ResourceNameUnavailableError"
RESOURCE_NAME_UNAVAILABLE_RETRIER = {
    "ErrorEquals": [RESOURCE_NAME_UNAVAILABLE_ERROR],
    "IntervalSeconds": 15,
    "BackoffRate": 2.0,
    "MaxAttempts": 12,
    "MaxDelaySeconds": 60,
    "JitterStrategy": "FULL",
}

# Characters that cannot appear in a pipeline name spliced into a States.Format() intrinsic
# argument: the single quote closes the intrinsic's string literal, the braces are its
# placeholder syntax, and the backslash is its escape character. A name carrying any of them
# produces an intrinsic Step Functions rejects when the definition is created.
_ASL_INTRINSIC_UNSAFE_CHARS = "'{}\\"



# The errors the process-output state retries (see build_* below). Changing this list changes every
# workflow's definition: bump workflowAsl.ASL_SCHEMA_VERSION (and this module's) in the same change so deployed
# workflows are redeployed at their next launch.
PROCESS_OUTPUT_RETRY_ERRORS = [
    "Lambda.ServiceException",
    "Lambda.AWSLambdaException",
    "Lambda.SdkClientException",
    # Lambda.TooManyRequestsException is THROTTLE_RETRIER's (listed first on the state).
    "States.Timeout",
    "Sandbox.Timedout",
    "EarlierIngestionInProgress",
]

def _validate_asl_pipeline_name(name):
    """Reject a pipeline name that cannot be embedded in the generated ASL's States.Format
    intrinsics (its output-path templates). Raises ValueError, which the workflow save path
    surfaces as a validation error rather than a Step Functions definition failure."""
    if not name:
        raise ValueError("Each workflow pipeline requires a job name or pipeline id")
    if any(c in name for c in _ASL_INTRINSIC_UNSAFE_CHARS) or any(ord(c) < 0x20 for c in name):
        logger.warning(f"Pipeline job name unusable in ASL output paths: {name}")
        raise ValueError(
            "Pipeline job names cannot contain quotes, braces, backslashes, or control "
            "characters. Use letters, numbers, dashes, and underscores.")


def _job_name(prefix, name):
    """One generated job name: a short unique prefix in front of the pipeline name, trimmed to 80."""
    return (prefix + "-" + name)[:80]


def reusable_job_names(stored_job_names, pipelines):
    """The stored job names when each one is still the generated name for its pipeline at the same
    position, else None.

    A job name is a generated prefix plus the step's pipeline name, so a stored list stays valid for
    as long as the steps keep their order and names. Reusing it keeps the output prefixes an
    in-flight launch read from the workflow record identical to the ones a redeploy bakes in."""
    stored = list(stored_job_names or [])
    if not stored or len(stored) != len(pipelines):
        return None
    for job_name, pipeline in zip(stored, pipelines):
        if not isinstance(job_name, str) or len(job_name) < 7 or job_name[5] != "-":
            return None
        if job_name != _job_name(job_name[:5], pipeline.get('name') or ""):
            return None
    return stored


def generate_workflow_asl(pipelines, databaseId, workflowId,
                          process_workflow_output_function,
                          interim_tracking_function,
                          error_handler_function,
                          aws_partition="aws",
                          job_names=None,
                          max_output_ingestion_wait_hours=DEFAULT_MAX_OUTPUT_INGESTION_WAIT_HOURS):
    """
    Generate the ASL workflow definition for a workflow.
    Uses the builder pattern from stepfunctions_builder to dispatch
    Lambda, SQS, EventBridge, and DeadlineCloud task states.

    Args:
        pipelines: List of pipeline configurations (V1-shaped dicts: name, pipelineExecutionType,
            waitForCallback, userProvidedResource, taskTimeout, ...)
        databaseId: Database ID for the workflow
        workflowId: Workflow ID
        process_workflow_output_function: name of the end-state process-output Lambda
        interim_tracking_function: name of the interim pipeline-tracking Lambda
        error_handler_function: name of the execution error-handler Lambda
        aws_partition: deployment AWS partition for service-integration ARNs (default "aws")
        job_names: previously generated job names to keep; used only when reusable_job_names
            accepts them for these pipelines, otherwise new ones are generated
        max_output_ingestion_wait_hours: how long the run waits for its large outputs to land in
            the asset before it fails (the AwaitOutputIngestion state's timeout)

    Returns:
        Tuple of (workflow_definition dict, job_names list)
    """
    logger.info("Generating workflow ASL definition")

    # Each pipeline name becomes a path segment inside the ASL's States.Format intrinsics, so it is
    # checked before any template is built.
    for pipeline in pipelines:
        _validate_asl_pipeline_name(pipeline.get('name'))

    # Generate unique names for each pipeline job
    # Trim UID to first 5 chars, place in front of pipeline name, then trim to 80 chars
    job_names = reusable_job_names(job_names, pipelines) or [
        # uuid1 only makes a state-machine or job name unique; the value is neither a secret nor a
        # capability token, so predictability has no security consequence.
        # nosemgrep: python.lang.security.insecure-uuid-version.insecure-uuid-version
        _job_name(uuid.uuid1().hex[:5], x['name']) for x in pipelines
    ]
    logger.info(f"Generated job names: {job_names}")

    # Create failure state
    failed_state_id = "WorkflowProcessingJobFailed"
    failed_state = create_fail_state(
        state_id=failed_state_id,
        cause="WorkflowProcessingJobFailed",
        error="States.TaskFailed"
    )

    # Error-handler state: every Catch routes here (error at $.errorInfo) to reconcile the
    # tables to FAILED, then transitions to the Fail state.
    error_handler_state_id = "HandleExecutionError"
    error_handler_payload = {
        "body": {
            "workflowExecutionId.$": "$.workflowExecutionId",
            "workflowDatabaseId.$": "$.workflowDatabaseId",
            "workflowId.$": "$.workflowId",
        },
        "errorInfo.$": "$.errorInfo",
    }
    error_handler_state = create_error_handler_state(
        state_id=error_handler_state_id,
        function_name=error_handler_function,
        payload=error_handler_payload,
        fail_state=failed_state_id,
        partition=aws_partition,
    )
    error_handler_state["Retry"] = [dict(RESOURCE_NAME_UNAVAILABLE_RETRIER)] + error_handler_state["Retry"]

    # Generate GLOBAL output paths (shared by ALL pipelines)
    # Use the FIRST pipeline's name for the global output location
    first_pipeline_name = pipelines[0]['name']
    first_job_name = job_names[0]

    # Output prefixes for each output kind, RELATIVE to the VAMS-owned area of the run I/O bucket (no
    # s3:// scheme, no bucket, no baseAssetsPrefix). The next pipeline's manifest carries these plus
    # the output bucket separately; downstream reconstructs s3://{bucket}/{basePrefix}{prefix} as
    # needed. The output bucket is the workflow-execution I/O bucket
    # ($.workflowExecutionS3InputOutputBucket) and the area within it is
    # $.workflowExecutionS3InputOutputBasePrefix, both threaded to the interim and process-output
    # lambdas, which join them. Keeping the templates relative is what lets the base prefix be a
    # per-execution value instead of one baked in when the definition was created — and it keeps
    # the process-output path keys in the shape ASSET_PATH_PIPELINE validates.
    output_files_prefix_template = f"{PIPELINES_PREFIX}{first_pipeline_name}/{first_job_name}{PIPELINE_OUTPUT_PREFIX}{{}}{PIPELINE_OUTPUT_FILES_PREFIX}"
    output_previews_prefix_template = f"{PIPELINES_PREFIX}{first_pipeline_name}/{first_job_name}{PIPELINE_OUTPUT_PREFIX}{{}}{PIPELINE_OUTPUT_PREVIEWS_PREFIX}"
    output_metadata_prefix_template = f"{PIPELINES_PREFIX}{first_pipeline_name}/{first_job_name}{PIPELINE_OUTPUT_PREFIX}{{}}{PIPELINE_OUTPUT_METADATA_PREFIX}"
    output_results_prefix_template = f"{PIPELINES_PREFIX}{first_pipeline_name}/{first_job_name}{PIPELINE_OUTPUT_PREFIX}{{}}{PIPELINE_OUTPUT_RESULTS_PREFIX}"
    output_files_prefix_uri = f"States.Format('{output_files_prefix_template}', $$.Execution.Name)"
    output_previews_prefix_uri = f"States.Format('{output_previews_prefix_template}', $$.Execution.Name)"
    output_metadata_prefix_uri = f"States.Format('{output_metadata_prefix_template}', $$.Execution.Name)"
    output_results_prefix_uri = f"States.Format('{output_results_prefix_template}', $$.Execution.Name)"

    # Per-execution input-definition folder, relative to the run bucket's VAMS-owned area and keyed
    # only on the execution id so it matches er.execution_input_prefix(executionId) and the keys
    # executeWorkflow writes.
    input_folder_template = f"{PIPELINES_PREFIX}workflowExecutionInputs/{{}}/"

    # These two mint FULL s3:// URIs a pipeline reads directly, so they carry the run bucket's
    # VAMS-owned area between the bucket and the relative key. The base prefix arrives already
    # normalized ("" for the bucket root, otherwise exactly one trailing slash), so the same template
    # yields a bucket-root URI on a deployment whose default bucket declares no prefix.
    def _pipeline_input_uri(pipeline_index, filename):
        return (f"States.Format('s3://{{}}/{{}}{input_folder_template}"
                f"pipeline{pipeline_index}/{filename}', "
                f"$.workflowExecutionS3InputOutputBucket, "
                f"$.workflowExecutionS3InputOutputBasePrefix, $$.Execution.Name)")

    input_metadata_uri = (f"States.Format('s3://{{}}/{{}}{input_folder_template}metadata.json', "
                          f"$.workflowExecutionS3InputOutputBucket, "
                          f"$.workflowExecutionS3InputOutputBasePrefix, $$.Execution.Name)")

    # Build list of pipeline states, inserting an interim-tracking state between each pair
    states = []

    for i, pipeline in enumerate(pipelines):
        logger.info(f"Processing pipeline {i}: {pipeline['name']}")

        # Determine execution type (default to Lambda)
        exec_type = pipeline.get('pipelineExecutionType', 'Lambda')

        # Build path context for the builder. The pipeline reads its resolved inputs/outputs from
        # the manifest; only the manifest + per-pipeline config S3 locations travel in the body
        # (asset bucket execution input folder; 1-indexed pipeline folders). The step's
        # pipelineExecutionId reference is supplied for builders whose completion callback
        # must locate the pipeline-execution row (DeadlineCloud); other builders ignore it.
        path_context = {
            "inputManifestS3Location": _pipeline_input_uri(i + 1, "manifest.json"),
            "inputConfigurationS3Location": _pipeline_input_uri(i + 1, "config.json"),
            "pipelineExecutionIdRef": f"$.pipelineExecutionIds[{i}]",
        }

        # Get the appropriate builder (partition-aware service-integration ARNs)
        builder = get_task_builder(exec_type, partition=aws_partition)

        # Build payload using the builder (shared payload construction)
        payload = builder.build_payload(pipeline, path_context)

        # Apply callback (adds TaskToken if enabled)
        payload = builder.apply_callback(payload, pipeline)

        # State name. The step position leads so it survives the 80-char trim, making the name
        # unique within the definition even when two steps carry the same job name — states are
        # keyed by name, so a repeated name would drop a step from the deployed workflow.
        # uuid1 only makes a state-machine or job name unique; the value is neither a secret nor a
        # capability token, so predictability has no security consequence.
        # nosemgrep: python.lang.security.insecure-uuid-version.insecure-uuid-version
        state_name = f"step{i + 1}-{uuid.uuid1().hex[:5]}-{pipeline['name']}"[:80]

        # Build the task state using the builder
        # EventBridge: payload is placed directly as the Detail object in Entries,
        # Step Functions serializes it automatically. No Pass state needed.
        task_state = builder.build_task_state(pipeline, state_name, payload)

        # Re-point the Catch to the error-handler state (caught error at $.errorInfo).
        task_state["Catch"] = create_catch_all_configs(
            next_state=error_handler_state_id, result_path="$.errorInfo")

        states.append((state_name, task_state))

        # Insert an interim-tracking state between this pipeline and the next.
        if i < len(pipelines) - 1:
            # uuid1 only makes a state-machine or job name unique; the value is neither a secret nor
            # a capability token, so predictability has no security consequence.
            # nosemgrep: python.lang.security.insecure-uuid-version.insecure-uuid-version
            interim_state_id = f"interim-{i + 1}-{uuid.uuid1().hex[:8]}"
            # Bucket-relative, execution-scoped aux temp working prefix for the NEXT pipeline
            # (pipelines/{nextName}/{executionId}/). The next pipeline's per-input-file aux preview
            # prefix is built inside the interim lambda from the input rows, not here.
            # This one carries NO base prefix: it addresses the VAMS-created auxiliary bucket, which
            # has no baseAssetsPrefix, so joining the run bucket's area would misplace it.
            next_pipeline = pipelines[i + 1]
            next_aux_temp_prefix_uri = (
                f"States.Format('{PIPELINES_PREFIX}{next_pipeline['name']}/{{}}/', "
                f"$$.Execution.Name)")
            interim_payload = {
                "body": {
                    # --- Workflow-execution identity + I/O bucket (the aux bucket is resolved by
                    #     the interim lambda itself, not threaded through the SFN input) ---
                    "workflowExecutionId.$": "$.workflowExecutionId",
                    "workflowExecutionS3InputOutputBucket.$": "$.workflowExecutionS3InputOutputBucket",
                    # The VAMS-owned area within that bucket, which every relative key below is
                    # joined to before it reaches S3. Per-execution, so a definition created before
                    # the bucket's prefix changed still writes to the area in force for the run.
                    "workflowExecutionS3InputOutputBasePrefix.$": "$.workflowExecutionS3InputOutputBasePrefix",

                    # --- Just-finished pipeline: output diff (list its output files, attribute,
                    #     and record them). outputFilesPrefix is the VAMS-area-RELATIVE listing
                    #     prefix, reused below as the next manifest's relative output FILES prefix.
                    "fromPipelineExecutionId.$": f"$.pipelineExecutionIds[{i}]",
                    "priorPipelineExecutionIds.$": "$.pipelineExecutionIds",
                    "outputFilesPrefix.$": output_files_prefix_uri,

                    # --- Next pipeline: where to write its manifest + config, its id and aux prefix ---
                    "nextPipelineExecutionId.$": f"$.pipelineExecutionIds[{i + 1}]",
                    "nextPipelineManifestS3Key.$": (
                        f"States.Format('{input_folder_template}pipeline{i + 2}/manifest.json', "
                        f"$$.Execution.Name)"),
                    "nextPipelineConfigS3Key.$": (
                        f"States.Format('{input_folder_template}pipeline{i + 2}/config.json', "
                        f"$$.Execution.Name)"),
                    "nextPipelineAuxTempPrefix.$": next_aux_temp_prefix_uri,
                    # The NEXT step's configured viewer subfolder. Its manifest must carry the same
                    # value the execute handler supplies for step 1, or the same pipeline writes its
                    # viewer data to a different aux location purely because of its position in the
                    # workflow. Resolved per execution off the pipeline record, so only the index is
                    # static here — same reason as the metadata key and the input gates below.
                    "nextPipelineAuxPreviewSuffix.$": f"$.stepAuxPreviewSuffixes[{i + 1}]",
                    # The NEXT step's own narrowed input-metadata key, or "" when that step reads the
                    # shared per-execution envelope. Resolved per execution (templates are chosen at
                    # execute time, the ASL is baked at save time), so only the index is static here.
                    "nextPipelineMetadataS3Key.$": f"$.stepMetadataS3Keys[{i + 1}]",
                    # The NEXT step's effective input-file filters and arity, so the interim step
                    # narrows its manifest to what that step accepts instead of handing it inputs its
                    # own gate rejects. Indexed by static position for the same reason as the metadata
                    # key above.
                    "nextPipelineInputFileFilters.$": f"$.stepInputFilters[{i + 1}]",
                    "nextPipelineInputFileArity.$": f"$.stepInputArity[{i + 1}]",
                    # Next pipeline identity for template-tag rendering of its input configuration
                    # (pipeline id + database id + job name are known at ASL-build time; the
                    # workflow ids and executing-user context come from the SFN input). The
                    # pipeline id — not the jobName-derived path name — is threaded so the
                    # {{pipelineId}}/{{pipelineName}} tags render the same value the execute
                    # handler supplies for the first pipeline.
                    "nextPipelineId": next_pipeline.get('pipelineId') or next_pipeline['name'],
                    "nextPipelineDatabaseId": next_pipeline.get('databaseId', ''),
                    "nextPipelineJobName": job_names[i + 1],
                    "workflowId.$": "$.workflowId",
                    "workflowDatabaseId.$": "$.workflowDatabaseId",
                    "executingUserName.$": "$.executingUserName",

                    # --- Envelope context written into the NEXT pipeline's manifest. Output
                    #     prefixes are VAMS-area-RELATIVE (no s3://, no base prefix); the output
                    #     bucket and the area within it are threaded separately above, and the
                    #     interim lambda joins them before writing the manifest. ---
                    "outputFilesPrefixRelative.$": output_files_prefix_uri,
                    "outputPreviewsPrefixRelative.$": output_previews_prefix_uri,
                    "outputMetadataPrefixRelative.$": output_metadata_prefix_uri,
                    "outputResultsPrefixRelative.$": output_results_prefix_uri,
                    "inputMetadataS3Location.$": input_metadata_uri,
                    "outputLocationType.$": "$.outputLocationType",
                    "outputAssetId.$": "$.outputAssetId",
                    "outputDatabaseId.$": "$.outputDatabaseId",
                    "outputAssetRootS3Key.$": "$.outputAssetRootS3Key",
                    "outputFileBaseExecutionPathExtension.$": "$.outputFileBaseExecutionPathExtension",
                },
            }
            interim_state = create_interim_tracking_state(
                state_id=interim_state_id,
                function_name=interim_tracking_function,
                payload=interim_payload,
                result_path=f"$.{interim_state_id}.output",
                error_handler_state=error_handler_state_id,
                partition=aws_partition,
            )
            # Ahead of the state's own States.ALL retrier, which would otherwise match first.
            interim_state["Retry"] = [dict(RESOURCE_NAME_UNAVAILABLE_RETRIER)] + interim_state["Retry"]
            states.append((interim_state_id, interim_state))

    # Create SINGLE process output state (runs ONCE after ALL pipelines complete). Its body carries
    # only keys processWorkflowExecutionOutput reads; the shared output-folder prefixes it lists are
    # the FIRST pipeline's (all steps write into the same execution output folder).
    # uuid1 only makes a state-machine or job name unique; the value is neither a secret nor a
    # capability token, so predictability has no security consequence.
    # nosemgrep: python.lang.security.insecure-uuid-version.insecure-uuid-version
    process_output_state_id = f"process-outputs-{uuid.uuid1().hex}"
    process_output_payload = {
        "body": {
            # --- Workflow-execution identity ---
            "workflowExecutionId.$": "$.workflowExecutionId",
            "workflowDatabaseId.$": "$.workflowDatabaseId",
            "workflowId.$": "$.workflowId",
            "endStatePipelineExecutionId.$": "$.endStatePipelineExecutionId",
            # All pipeline-execution ids for the end-state output diff baseline.
            "priorPipelineExecutionIds.$": "$.pipelineExecutionIds",

            # --- Shared output-folder prefixes the end-state lambda lists for produced files.
            #     VAMS-area-RELATIVE: the end-state lambda validates them against
            #     ASSET_PATH_PIPELINE (anchored at 'pipelines/') and joins the base prefix below
            #     afterwards, so a prefixed deployment's outputs are still validated and then read
            #     from the right place. ---
            "filesPathKey.$": f"States.Format('{PIPELINES_PREFIX}{first_pipeline_name}/{first_job_name}{PIPELINE_OUTPUT_PREFIX}{{}}{PIPELINE_OUTPUT_FILES_PREFIX}', $$.Execution.Name)",
            "metadataPathKey.$": f"States.Format('{PIPELINES_PREFIX}{first_pipeline_name}/{first_job_name}{PIPELINE_OUTPUT_PREFIX}{{}}{PIPELINE_OUTPUT_METADATA_PREFIX}', $$.Execution.Name)",
            "previewPathKey.$": f"States.Format('{PIPELINES_PREFIX}{first_pipeline_name}/{first_job_name}{PIPELINE_OUTPUT_PREFIX}{{}}{PIPELINE_OUTPUT_PREVIEWS_PREFIX}', $$.Execution.Name)",
            "resultsPathKey.$": f"States.Format('{PIPELINES_PREFIX}{first_pipeline_name}/{first_job_name}{PIPELINE_OUTPUT_PREFIX}{{}}{PIPELINE_OUTPUT_RESULTS_PREFIX}', $$.Execution.Name)",

            # --- Run I/O bucket where the pipelines actually STAGED those output prefixes (the VAMS
            #     default asset bucket, threaded by the execute handler). The end-state lambda LISTS
            #     produced files from this bucket, then writes them back to the output asset's own
            #     bucket. Without this it would list from the output asset's bucket and find nothing
            #     when the run bucket differs (multi-bucket deployments).
            "workflowExecutionS3InputOutputBucket.$": "$.workflowExecutionS3InputOutputBucket",
            # The VAMS-owned area within the run bucket, joined onto the four path keys above after
            # they are validated. Per-execution, for the same reason as in the interim payload.
            "workflowExecutionS3InputOutputBasePrefix.$": "$.workflowExecutionS3InputOutputBasePrefix",

            # --- Output target identity (where outputs are written; == the input asset today). The
            #     end-state lambda writes outputs to this asset; it does not receive the input asset.
            "outputLocationType.$": "$.outputLocationType",
            "outputAssetId.$": "$.outputAssetId",
            "outputDatabaseId.$": "$.outputDatabaseId",
            "outputFileBaseExecutionPathExtension.$": "$.outputFileBaseExecutionPathExtension",

            # --- Executing-user context ---
            "executingUserName.$": "$.executingUserName",
            "executingRequestContext.$": "$.executingRequestContext",

            # --- A wait state follows: outputs over the async threshold are handed to copy jobs
            #     and this definition waits for them (ASL v2). Absent on a v1 definition, which the
            #     copy engine finalizes instead.
            "awaitOutputIngestion": True,
            # Retry count of this state (0 on the first attempt). A retried attempt folds in the
            # copy jobs an earlier attempt started, whose files it may no longer list.
            "outputStepAttempt.$": "$$.State.RetryCount",
        }
    }

    # Create retry and catch configs for process output (Catch routes through the
    # error-handler state, capturing the error at $.errorInfo).
    # Retry only transient AWS/Lambda faults, a timed-out attempt, and an attempt that stood aside for
    # another attempt still ingesting. A blanket States.ALL retry of an application error would re-run
    # a failed write-back; such errors go straight to the Catch instead. Retrying is safe because every
    # attempt claims each output in the run's ingest ledger before ingesting it (#1271): a retry
    # records what earlier attempts ingested and never ingests an output twice.
    #   Sandbox.Timedout - the Lambda's own timeout on current runtimes (#1290); States.Timeout is
    #     raised only for a state TimeoutSeconds.
    #   EarlierIngestionInProgress - processWorkflowExecutionOutput left outputs to a live earlier
    #     attempt that had not finished them within this attempt's time.
    po_retry_config = create_retry_config(
        error_equals=PROCESS_OUTPUT_RETRY_ERRORS,
        interval_seconds=5,
        backoff_rate=2.0,
        max_attempts=3
    )
    po_catch_config = create_catch_all_configs(
        next_state=error_handler_state_id, result_path="$.errorInfo")

    process_output_state = create_lambda_task_state(
        state_id=process_output_state_id,
        function_name=process_workflow_output_function,
        payload=process_output_payload,
        result_path=f"$.{process_output_state_id}.output",
        retry_config=po_retry_config,
        catch_config=po_catch_config,
        partition=aws_partition
    )
    process_output_state["Retry"] = [dict(THROTTLE_RETRIER), dict(RESOURCE_NAME_UNAVAILABLE_RETRIER),
                                     dict(ENGINE_BUSY_RETRIER), po_retry_config]

    # Add the single process_output state to the states list
    states.append((process_output_state_id, process_output_state))

    # Create the complete workflow definition (without fail state in sequential flow)
    workflow_definition = create_workflow_definition(
        states=states,
        comment=f"VAMS Pipeline Workflow for {workflowId} | aslSchemaVersion={ASL_SCHEMA_VERSION}"
    )

    # The wait for large outputs (ASL v2). The process-output state no longer ends the run: it
    # answers outputIngestionPending when it handed files to copy jobs, and the run then waits on its
    # ingestion batch (task token, bounded by the maximum wait) and finalizes the outcome.
    workflow_definition["States"][process_output_state_id].pop("End", None)
    workflow_definition["States"][process_output_state_id]["Next"] = INGESTION_CHOICE_STATE_ID
    workflow_definition["States"].update(_output_ingestion_states(
        process_output_state_id, process_workflow_output_function, error_handler_state_id,
        po_retry_config, aws_partition, max_output_ingestion_wait_hours))

    # Add the error-handler + failure states to the States dict (reachable only via Catch handlers)
    workflow_definition["States"][error_handler_state_id] = error_handler_state
    workflow_definition["States"][failed_state_id] = failed_state

    return workflow_definition, job_names


def _output_ingestion_states(process_output_state_id, process_workflow_output_function,
                             error_handler_state_id, retry_config, aws_partition, wait_hours):
    """The states after process-output: a Choice on outputIngestionPending, the task-token wait, the
    timeout marker, the finalize task and the success end. The wait and the finalize invoke the same
    process-output Lambda in another mode, so the workflow role needs no new invoke grant."""
    pending_path = f"$.{process_output_state_id}.output.Payload.outputIngestionPending"
    batch_path = f"$.{process_output_state_id}.output.Payload.batchId"
    wait_seconds = int(wait_hours) * 3600

    await_state = create_lambda_task_state(
        state_id=AWAIT_INGESTION_STATE_ID,
        function_name=process_workflow_output_function,
        payload={"body": {"mode": "await", "batchId.$": batch_path, "taskToken.$": "$$.Task.Token",
                          "workflowExecutionId.$": "$.workflowExecutionId"}},
        result_path="$.outputIngestion",
        wait_for_callback=True,
        timeout_seconds=wait_seconds,
        # Retried only on a fault of the Lambda invoke itself (throttling: THROTTLE_RETRIER, set
        # below). A timeout ends the wait: retrying it would wait the whole maximum again.
        retry_config=create_retry_config(
            error_equals=["Lambda.ServiceException", "Lambda.AWSLambdaException",
                          "Lambda.SdkClientException"],
            interval_seconds=5, backoff_rate=2.0, max_attempts=3),
        catch_config=[
            {"ErrorEquals": ["States.Timeout"], "Next": INGESTION_TIMEOUT_STATE_ID,
             "ResultPath": "$.errorInfo"},
            *create_catch_all_configs(next_state=error_handler_state_id, result_path="$.errorInfo"),
        ],
        partition=aws_partition,
    )
    finalize_state = create_lambda_task_state(
        state_id=FINALIZE_OUTPUTS_STATE_ID,
        function_name=process_workflow_output_function,
        payload={"body": {"mode": "finalize", "batchId.$": batch_path,
                          "workflowExecutionId.$": "$.workflowExecutionId"}},
        result_path="$.finalizeOutputs",
        retry_config=retry_config,
        catch_config=create_catch_all_configs(next_state=error_handler_state_id,
                                              result_path="$.errorInfo"),
        partition=aws_partition,
    )
    for state in (await_state, finalize_state):
        state["Retry"] = ([dict(THROTTLE_RETRIER), dict(RESOURCE_NAME_UNAVAILABLE_RETRIER),
                           dict(ENGINE_BUSY_RETRIER)]
                          + list(state.get("Retry") or []))
    finalize_state["Next"] = WORKFLOW_SUCCEEDED_STATE_ID
    await_state["Next"] = FINALIZE_OUTPUTS_STATE_ID
    return {
        INGESTION_CHOICE_STATE_ID: {
            "Type": "Choice",
            "Choices": [{
                "And": [{"Variable": pending_path, "IsPresent": True},
                        {"Variable": pending_path, "BooleanEquals": True}],
                "Next": AWAIT_INGESTION_STATE_ID,
            }],
            "Default": WORKFLOW_SUCCEEDED_STATE_ID,
        },
        AWAIT_INGESTION_STATE_ID: await_state,
        INGESTION_TIMEOUT_STATE_ID: {
            "Type": "Pass",
            "Result": {"Error": INGESTION_TIMEOUT_ERROR,
                       "Cause": f"Ingesting output files did not finish within {int(wait_hours)} hours."},
            "ResultPath": "$.errorInfo",
            "Next": error_handler_state_id,
        },
        FINALIZE_OUTPUTS_STATE_ID: finalize_state,
        WORKFLOW_SUCCEEDED_STATE_ID: {"Type": "Succeed"},
    }
