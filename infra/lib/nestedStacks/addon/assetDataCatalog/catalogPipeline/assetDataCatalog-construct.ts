/*
 * Asset Data Catalog add-on: the catalog system pipeline (state machine, functions, optional Fargate extractor,
 * registration). Built inside the add-on's nested stack; not a nested stack of its own.
 *
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as path from "path";
import { CustomResource, Duration, Stack } from "aws-cdk-lib";
import * as batch from "aws-cdk-lib/aws-batch";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as iam from "aws-cdk-lib/aws-iam";
import * as kms from "aws-cdk-lib/aws-kms";
import * as ecrAssets from "aws-cdk-lib/aws-ecr-assets";
import * as lambda from "aws-cdk-lib/aws-lambda";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import * as logs from "aws-cdk-lib/aws-logs";
import * as sqs from "aws-cdk-lib/aws-sqs";
import * as sfn from "aws-cdk-lib/aws-stepfunctions";
import * as tasks from "aws-cdk-lib/aws-stepfunctions-tasks";
import { Construct } from "constructs";
import { ADDON_PIPELINE_TAG_VALUES } from "../../../../../common/addonPipelineTagValues";
import {
    SYSTEM_ASSET_DATA_CATALOG_CATALOG_PIPELINE_ID,
    SYSTEM_ASSET_DATA_CATALOG_CATALOG_WORKFLOW_ID,
    SYSTEM_WORKFLOW_DATABASE_ID,
} from "../../../../../common/addonSystemPipelines";
import {
    assetDataCatalogRos2AttemptSeconds,
    assetDataCatalogRos2JobEnvironment,
} from "../../../../../config/addon/assetDataCatalogRos2Config";
import * as Config from "../../../../../config/config";
import {
    NAG_REASON_ECS_TASK_EXECUTION_MANAGED,
    addIamNagSuppressions,
    grantCatalogAccessToAllAssetBuckets,
    suppressCdkNagEcrAuthTokenWildcard,
    suppressCdkNagErrorsByGrantReadWrite,
} from "../../../../helper/security";
import { Service } from "../../../../helper/service-helper";
import { stateMachineLogs } from "../../../../helper/stateMachineLogging";
import {
    BatchFargatePipelineConstruct,
    infrastructureFaultRetry,
} from "../../../pipelines/constructs/batch-fargate-pipeline";
import {
    pipelineJobTags,
    suppressBatchJobTaggingNag,
} from "../../../pipelines/constructs/pipelineJobTags";
import { StateTimeoutBatchSubmitJob } from "../../../pipelines/constructs/stateTimeoutBatchSubmitJob";
import { VamsSchemaRegistration } from "../../../pipelines/constructs/vamsSchemaRegistration-construct";
import { CatalogStorageResources } from "../assetDataCatalogTables";
import { CatalogImageCodeBuildConstruct } from "../constructs/catalogImageCodeBuild-construct";
import {
    CATALOG_LAMBDA_DIR,
    DATA_CATALOG_CATALOG_WRITE_NAG_REASON,
} from "../lambdaBuilder/assetDataCatalogFunctions";
import {
    CATALOG_AUX_OBJECTS,
    STATE_TIMEOUT_MARGIN_SECONDS,
    buildCatalogOpenPipelineFunction,
    buildCatalogStepFunctions,
    buildCatalogVamsExecuteFunction,
    catalogPipelineEnvironment,
    grantAuxiliaryRunObjects,
    grantCatalogKms,
} from "../lambdaBuilder/catalogPipelineFunctions";

/**
 * The timeout chain (`infra/lib/nestedStacks/pipelines/CLAUDE.md` "A Batch State Bounds Its Own Queue Wait"): one
 * Fargate extraction may run 1 h 45 min (the job attempt, 6,300 s) and wait 15 min in the queue (the state's own
 * bound, 7,200 s), so one Fargate-routed item fits inside the Map's budget with the Lambda items of its run
 * (decided 2026-12-12, replacing 4.5 h / 1 h). The machine stays 20,700 s and the bundle's
 * `taskTimeout` 21,600 s.
 */
export const CATALOG_EXTRACT_ATTEMPT_SECONDS = 6300;
export const CATALOG_EXTRACT_STATE_SECONDS = 7200;
export const CATALOG_STATE_MACHINE_TIMEOUT_SECONDS = 20700;
/** Attempts of an extraction job whose task failed to start. */
export const CATALOG_EXTRACT_ATTEMPTS = 3;
/**
 * The most vCPUs the isolated batch compute environment runs at once: 16 four-vCPU jobs. AWS Batch starts no
 * instance while the queue is empty, so nothing bills at idle, and this ceiling bounds what a burst can cost.
 * The Batch default is 256.
 */
export const CATALOG_BATCH_MAX_VCPUS = 64;
/**
 * The auxiliary-bucket prefix the ROS 2 job's request and result objects live under. The job role reads and writes
 * objects under it and nothing else in the auxiliary bucket; the submitter writes the request and reads the result.
 */
export const CATALOG_ROS2_AUX_PREFIX = "pipelines/system-asset-data-catalog/ros2/";
/** Ephemeral storage of one ROS 2 batch job, the Fargate maximum, which bounds what a job can stage under /tmp. */
export const CATALOG_ROS2_EPHEMERAL_GIB = 200;

/**
 * The Lambda service-error retrier of every Lambda Task state (in place of CDK's default of 6 attempts, which waits
 * up to 126 s): `CATALOG_LAMBDA_RETRY_ERRORS`, 3 attempts after 2, 4 and 8 s, so at most 14 s of waits per state.
 * It never matches `States.Timeout`, so a timed-out attempt is not run again. `Lambda.ClientExecutionTimeoutException`
 * is not in the list on purpose: an attempt that failed by a client-side timeout may already have used a long wait,
 * and a retry would hold the state for up to its timeout again, which the bound below does not count. Every handler
 * is bounded by its own Lambda timeout (at most 900 s) and the state's `TimeoutSeconds`, so nothing needs the retry.
 */
export const CATALOG_LAMBDA_RETRY_ERRORS = [
    "Lambda.ServiceException",
    "Lambda.AWSLambdaException",
    "Lambda.SdkClientException",
];
export const CATALOG_LAMBDA_RETRY_ATTEMPTS = 3;
export const CATALOG_LAMBDA_RETRY_INTERVAL_SECONDS = 2;
export const CATALOG_LAMBDA_RETRY_WAIT_SECONDS = 2 + 4 + 8;

/**
 * The replay retrier of CommitTask. A step after the commit's guard that raises
 * (`CommitReplayPending`) is run again from the commit intent, which is idempotent; the handler counts the replays
 * and takes the commit back on the last one, so `CATALOG_COMMIT_REPLAY_ATTEMPTS` equals the handler's
 * `REPLAY_MAX_RETRIES`. A replay does a fixed few DynamoDB, S3, Glue and SQS calls and raises its own name, never a
 * timeout, so each is counted at `CATALOG_COMMIT_REPLAY_SECONDS` (its calls) plus its wait (10 s, doubling).
 */
export const CATALOG_COMMIT_REPLAY_ATTEMPTS = 2;
export const CATALOG_COMMIT_REPLAY_INTERVAL_SECONDS = 10;
export const CATALOG_COMMIT_REPLAY_SECONDS = 120;
export const CATALOG_COMMIT_REPLAY_WAIT_SECONDS = 10 + 20;

/**
 * The time the states outside the Map may take at worst, each bounded by its own `TimeoutSeconds` (its function's
 * timeout plus the 30 s margin) plus its service-error retrier's 14 s of waits: the gate 330, the schema step 930,
 * the commit 930 plus its `CommitLeaseHeld` retrier's waits (15 s doubling to the 300 s cap, 12 attempts: 2,565 s),
 * the report 930 and the pipeline end 930, and the commit's two replays (2 x 120 s of calls and 30 s of waits);
 * 6,955 s in all.
 */
export const CATALOG_NON_MAP_SECONDS =
    330 +
    930 +
    (930 + 2565) +
    CATALOG_COMMIT_REPLAY_ATTEMPTS * CATALOG_COMMIT_REPLAY_SECONDS +
    CATALOG_COMMIT_REPLAY_WAIT_SECONDS +
    930 +
    930 +
    5 * CATALOG_LAMBDA_RETRY_WAIT_SECONDS;
/** What is left of the machine timeout for the Map: 20,700 - 6,955 = 13,745 s. */
export const CATALOG_MAP_BUDGET_SECONDS =
    CATALOG_STATE_MACHINE_TIMEOUT_SECONDS - CATALOG_NON_MAP_SECONDS;
/**
 * The longest one Lambda-routed item can hold a Map slot: the claim (90 s) then the extraction (930 s), each with
 * its retrier's waits: 1,048 s.
 */
export const CATALOG_ITEM_LAMBDA_SECONDS = 90 + 930 + 2 * CATALOG_LAMBDA_RETRY_WAIT_SECONDS;
/**
 * The longest one Fargate-routed item can hold a Map slot: the claim, the Batch state's bound (no retrier), the
 * result step, and the two Lambda retriers' waits: 7,408 s.
 */
export const CATALOG_ITEM_FARGATE_SECONDS =
    90 + CATALOG_EXTRACT_STATE_SECONDS + 90 + 2 * CATALOG_LAMBDA_RETRY_WAIT_SECONDS;

/**
 * The most Map items one run plans: `lambda` Lambda-routed items (resolveSchema's `DATA_CATALOG_RUN_ITEMS_MAX`)
 * and, with the Fargate extractor, `fargate` Fargate-routed items (`DATA_CATALOG_RUN_FARGATE_ITEMS_MAX`); the
 * ItemReader's `MaxItems` is their sum. Worst case, every item takes its full timeouts: the Fargate-routed items,
 * at most one per slot, run in the first wave (resolveSchema plans them first), and the Lambda-routed items run in
 * `ceil(lambda / concurrency)` waves of 1,048 s after them (a slot holds at most one Fargate item, so greedy
 * dispatch ends by the longest Fargate item plus the Lambda waves), so
 *
 *     fargate > 0 ? 7,408 : 0  +  ceil(lambda / concurrency) x 1,048  <=  13,745 (the Map's budget).
 *
 * Without the extractor: 10 x floor(13,745 / 1,048) = 130 at concurrency 10 (13 waves, 13,624 s). With it: 10
 * Fargate-routed items and 10 x floor((13,745 - 7,408) / 1,048) = 60 Lambda-routed items (7,408 + 6 x 1,048 =
 * 13,696 s). Every retrier's waits are inside these figures, so a run cannot reach the machine timeout (which would
 * end it TIMED_OUT, skipping every Catch). Files past the caps are left for a later run (`leftForLaterRun`), never
 * failed.
 */
export function catalogRunItemsMax(
    concurrency: number,
    fargateExtractor: boolean
): { lambda: number; fargate: number } {
    const lambdaBudget = fargateExtractor
        ? CATALOG_MAP_BUDGET_SECONDS - CATALOG_ITEM_FARGATE_SECONDS
        : CATALOG_MAP_BUDGET_SECONDS;
    const waves = Math.floor(lambdaBudget / CATALOG_ITEM_LAMBDA_SECONDS);
    if (waves < 1) {
        throw new Error(
            "The catalog Map budget does not fit one Lambda wave after the Fargate wave."
        );
    }
    return { lambda: concurrency * waves, fargate: fargateExtractor ? concurrency : 0 };
}

/** A Task state's own bound: its function's timeout plus the margin, so `States.Timeout` can be caught. */
function stateTimeout(fn: lambda.Function): sfn.Timeout {
    return sfn.Timeout.duration(
        Duration.seconds((fn.timeout?.toSeconds() ?? 900) + STATE_TIMEOUT_MARGIN_SECONDS)
    );
}

/** The service-error retrier the item caps count (`CATALOG_LAMBDA_RETRY_WAIT_SECONDS`). */
function withServiceRetry(task: tasks.LambdaInvoke): tasks.LambdaInvoke {
    task.addRetry({
        errors: CATALOG_LAMBDA_RETRY_ERRORS,
        interval: Duration.seconds(CATALOG_LAMBDA_RETRY_INTERVAL_SECONDS),
        backoffRate: 2,
        maxAttempts: CATALOG_LAMBDA_RETRY_ATTEMPTS,
    });
    return task;
}

/** Reason for the Distributed Map's child-execution wildcards. */
const DISTRIBUTED_MAP_NAG_REASON =
    "Child executions of the extract Distributed Map are named by Step Functions at run time, so the execution ARNs are scoped to this state machine with a trailing wildcard.";

/** Reason for the state machine role's own wildcards. */
const STATE_MACHINE_ROLE_NAG_REASON =
    "The CloudWatch Logs delivery actions the ALL-level execution log needs and the X-Ray trace actions publish no resource type; the Distributed Map's item and result grants name the auxiliary bucket's objects, and a Deny on every other key limits them to its pipelines/ prefix, where each run's keys are named at run time; with the Fargate extractor, batch:DescribeJobs has no resource type, the .sync job's id is generated at submit, so TerminateJob names job/* limited to this deployment's catalog jobs by their vams:pipeline and vams:stackname tags, and CDK's SubmitJob grant on job-definition/* is limited by a Deny to the extractor's own job definition and queue.";

export interface AssetDataCatalogConstructProps {
    config: Config.Config;
    storageResources: CatalogStorageResources;
    lambdaCommonBaseLayer: LayerVersion;
    vpc: ec2.IVpc;
    isolatedSubnets: ec2.ISubnet[];
    vpceSecurityGroup?: ec2.ISecurityGroup;
    kmsKey?: kms.IKey;
    importGlobalPipelineWorkflowV2FunctionName: string;
    glueDatabaseName: string;
    assetSyncQueue: sqs.IQueue;
    stateMachineLogGroup: logs.ILogGroup;
    fargateExtractLogGroup?: logs.ILogGroup;
}

/**
 * The catalog pipeline:
 *
 *   CatalogGateTask -> GateOutcomeChoice -> ResolveSchemaTask -> ResolveOutcomeChoice -> ExtractChoice
 *     ExtractChoice ($.itemCount > 0) -> ExtractMap | NoItemsPass -> CommitTask -> CommitOutcomeChoice
 *     -> WriteReportTask -> PipelineEndTask
 *   A recorded outcome ($.outcome) goes straight to WriteReportTask; every step but PipelineEndTask catches into
 *   HandleCatalogError -> PipelineEndTask.
 */
export class AssetDataCatalogConstruct extends Construct {
    public readonly stateMachine: sfn.StateMachine;
    public readonly vamsExecuteFunction: lambda.Function;
    /** The image of one handler (local image asset, or the CodeBuild-built ECR image); the prune function uses it. */
    public readonly imageCode: (handler: string) => lambda.DockerImageCode;
    /** The CodeBuild image build, when `catalog.useCodeBuild` is on: every image function depends on it. */
    public readonly imageBuild?: CustomResource;
    /**
     * The ROS 2 batch job, while a compute sub-switch is on: its job definition (revision-less name, which Batch
     * resolves to the latest active revision) and the job queue. Absent otherwise. The slice that submits a job
     * grants itself `batch:SubmitJob` on exactly these two and reads the job contract in `ros2Job.py`.
     */
    public ros2Job?: { jobDefinitionPhysicalName: string; jobQueue: batch.JobQueue };
    /** The commit step's function: it writes the catalog lag metric (catalogLag.py) under its own name. */
    public commitFunction!: lambda.Function;
    /** The step functions that write into asset folders (extract and commit), for the file-sync filter. */
    public writerFunctions: lambda.Function[] = [];

    constructor(scope: Construct, id: string, props: AssetDataCatalogConstructProps) {
        super(scope, id);

        const config = props.config;
        const catalog = config.app.addons.useAssetDataCatalog.catalog;
        const storage = props.storageResources;
        const aux = storage.s3.assetAuxiliaryBucket;
        const stack = Stack.of(this);

        const runItems = catalogRunItemsMax(
            catalog.distributedMapMaxConcurrency,
            catalog.useFargateExtractor
        );
        const runItemsMax = runItems.lambda + runItems.fargate;
        const environment = catalogPipelineEnvironment(
            config,
            storage,
            props.glueDatabaseName,
            runItems
        );

        // The image: built in AWS CodeBuild into a VAMS-owned repository with catalog.useCodeBuild, otherwise a
        // local Docker image asset. Lambda validates an image when a function is created, so every image function
        // waits for the build.
        const codeBuild = catalog.useCodeBuild
            ? new CatalogImageCodeBuildConstruct(this, "CatalogImageCodeBuild", {
                  config,
                  kmsKey: props.kmsKey,
              })
            : undefined;
        const imageCode = (handler: string) =>
            codeBuild
                ? lambda.DockerImageCode.fromEcr(codeBuild.lambdaImageRepository, {
                      tagOrDigest: codeBuild.imageTag,
                      cmd: [handler],
                  })
                : lambda.DockerImageCode.fromImageAsset(CATALOG_LAMBDA_DIR, {
                      cmd: [handler],
                      platform: ecrAssets.Platform.LINUX_AMD64,
                  });

        this.imageCode = imageCode;
        this.imageBuild = codeBuild?.imageBuild;

        const functionProps = {
            config,
            storageResources: storage,
            lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
            vpc: props.vpc,
            isolatedSubnets: props.isolatedSubnets,
            kmsKey: props.kmsKey,
            environment,
            imageCode,
        };
        const fns = buildCatalogStepFunctions(this, functionProps, {
            config,
            storageResources: storage,
            glueDatabaseName: props.glueDatabaseName,
            assetSyncQueueUrl: props.assetSyncQueue.queueUrl,
            // An exact send statement; the deployment key through SQS comes from grantCatalogKms.
            grantAssetSyncSend: (fn) =>
                fn.addToRolePolicy(
                    new iam.PolicyStatement({
                        effect: iam.Effect.ALLOW,
                        actions: ["sqs:SendMessage"],
                        resources: [props.assetSyncQueue.queueArn],
                    })
                ),
        });
        this.commitFunction = fns.CommitTask;
        this.writerFunctions = [fns.ExtractFileTask, fns.CommitTask];
        if (codeBuild) {
            for (const fn of [
                fns.CatalogGateTask,
                fns.ResolveSchemaTask,
                fns.ExtractFileTask,
                fns.CommitTask,
            ]) {
                fn.node.addDependency(codeBuild.imageBuild);
            }
        }

        // ------------------------------------------------------------------ the Fargate extractor (opt-in)
        let batchPipeline: BatchFargatePipelineConstruct | undefined;
        if (catalog.useFargateExtractor) {
            batchPipeline = this.buildFargateExtractor(props, environment, codeBuild);
            const ros2Environment = assetDataCatalogRos2JobEnvironment(config);
            if (Object.keys(ros2Environment).length > 0) {
                this.ros2Job = this.buildRos2Job(
                    props,
                    environment,
                    ros2Environment,
                    codeBuild,
                    batchPipeline
                );
            }
        }

        // ------------------------------------------------------------------ states
        const invoke = (stateId: string, fn: lambda.Function) =>
            withServiceRetry(
                new tasks.LambdaInvoke(this, stateId, {
                    lambdaFunction: fn,
                    outputPath: "$.Payload",
                    taskTimeout: stateTimeout(fn),
                    retryOnServiceExceptions: false,
                })
            );

        const handleCatalogError = new sfn.Pass(this, "HandleCatalogError", {
            comment: "A raised error: the run ends through PipelineEndTask with SendTaskFailure.",
        });
        const catchError = { errors: [sfn.Errors.ALL], resultPath: "$.error" };

        const gateTask = invoke("CatalogGateTask", fns.CatalogGateTask);
        const resolveTask = invoke("ResolveSchemaTask", fns.ResolveSchemaTask);
        const commitTask = new tasks.LambdaInvoke(this, "CommitTask", {
            lambdaFunction: fns.CommitTask,
            payload: sfn.TaskInput.fromObject({
                "state.$": "$",
                "retryCount.$": "$$.State.RetryCount",
            }),
            outputPath: "$.Payload",
            taskTimeout: stateTimeout(fns.CommitTask),
            retryOnServiceExceptions: false,
        });
        withServiceRetry(commitTask);
        commitTask.addRetry({
            errors: ["CommitLeaseHeld"],
            interval: Duration.seconds(15),
            backoffRate: 2,
            maxDelay: Duration.seconds(300),
            maxAttempts: 12,
        });
        commitTask.addRetry({
            errors: ["CommitReplayPending"],
            interval: Duration.seconds(CATALOG_COMMIT_REPLAY_INTERVAL_SECONDS),
            backoffRate: 2,
            maxAttempts: CATALOG_COMMIT_REPLAY_ATTEMPTS,
        });
        const writeReportTask = invoke("WriteReportTask", fns.WriteReportTask);
        const pipelineEndTask = invoke("PipelineEndTask", fns.PipelineEndTask);

        // The Map child: claim and route each item, then extract it in Lambda, on Fargate, or record a skip.
        const item = (reason: string, status: string) => ({
            status,
            reason,
            "relativeFileKey.$": "$.item.relativeFileKey",
            "versionId.$": "$.item.versionId",
        });
        const pass = (passId: string, status: string, reason: string) =>
            new sfn.Pass(this, passId, { parameters: item(reason, status) });
        const extractTimeoutPass = pass("ExtractTimeoutPass", "failed", "extractTimeout");
        const extractErrorPass = pass("ExtractErrorPass", "failed", "extractError");
        const skipTooLargePass = pass("SkipTooLargePass", "skipped", "fileTooLargeForLambda");
        const skippedClaimedPass = pass("SkippedClaimedPass", "skipped", "skippedClaimed");
        const unknownRoutePass = pass("UnknownRoutePass", "failed", "extractRouteUnknown");

        const claimTask = invoke("ClaimAndRouteTask", fns.ClaimAndRouteTask);
        claimTask.addCatch(extractErrorPass, catchError);
        const extractFileTask = invoke("ExtractFileTask", fns.ExtractFileTask);
        // A call that never answers raises States.Timeout at the state's bound; a function that reaches its own
        // 900 s limit answers Sandbox.Timedout first. Both are one timeout to the report.
        extractFileTask.addCatch(extractTimeoutPass, {
            errors: [sfn.Errors.TIMEOUT, "Sandbox.Timedout"],
            resultPath: "$.error",
        });
        extractFileTask.addCatch(extractErrorPass, catchError);

        const sizeChoice = new sfn.Choice(this, "SizeChoice").when(
            sfn.Condition.stringEquals("$.route", "lambda"),
            extractFileTask
        );
        if (batchPipeline) {
            const fargateJobFailedPass = pass("FargateJobFailedPass", "failed", "fargateJobFailed");
            const collectTask = invoke("CollectFargateResultTask", fns.CollectFargateResultTask);
            collectTask.addCatch(extractErrorPass, catchError);
            const fargateJob = new StateTimeoutBatchSubmitJob(this, "FargateExtractJob", {
                jobTags: pipelineJobTags(config, ADDON_PIPELINE_TAG_VALUES.assetDataCatalog),
                stateTimeout: Duration.seconds(CATALOG_EXTRACT_STATE_SECONDS),
                jobName: "AssetDataCatalogExtract",
                // The revision-less ARN, which Batch resolves to the latest ACTIVE revision, so a deploy that
                // replaced the definition during a run never submits against a deregistered revision (#1033).
                jobDefinitionArn: stack.formatArn({
                    service: "batch",
                    resource: "job-definition",
                    resourceName: batchPipeline.batchJobDefinitionPhysicalName,
                }),
                jobQueueArn: batchPipeline.batchJobQueue.jobQueueArn,
                integrationPattern: sfn.IntegrationPattern.RUN_JOB,
                containerOverrides: {
                    environment: {
                        CATALOG_ITEM_S3_URI: sfn.JsonPath.stringAt("$.itemS3Uri"),
                        CATALOG_RESULT_S3_URI: sfn.JsonPath.stringAt("$.resultS3Uri"),
                    },
                },
                // A .sync task returns the job description; discarding it keeps $.resultS3Uri for the next state.
                resultPath: sfn.JsonPath.DISCARD,
            });
            fargateJob.addCatch(fargateJobFailedPass, catchError);
            fargateJob.next(collectTask);
            sizeChoice.when(sfn.Condition.stringEquals("$.route", "fargate"), fargateJob);
        }
        sizeChoice
            .when(sfn.Condition.stringEquals("$.route", "tooLarge"), skipTooLargePass)
            .when(sfn.Condition.stringEquals("$.route", "skippedClaimed"), skippedClaimedPass)
            // A route no branch names (or "fargate" without the extractor) records one failed item; it never
            // fails the Map, whose tolerated failure is 0.
            .otherwise(unknownRoutePass);
        claimTask.next(sizeChoice);

        const extractMap = new sfn.DistributedMap(this, "ExtractMap", {
            mapExecutionType: sfn.StateMachineType.STANDARD,
            maxConcurrency: catalog.distributedMapMaxConcurrency,
            toleratedFailurePercentage: 0,
            itemReader: new sfn.S3JsonItemReader({
                bucket: aux,
                key: sfn.JsonPath.stringAt("$.planKey"),
                // A backstop: resolveSchema plans at most this many items already.
                maxItems: runItemsMax,
            }),
            itemSelector: {
                "item.$": "$$.Map.Item.Value",
                "run.$": "$.run",
                "databaseId.$": "$.databaseId",
                "assetId.$": "$.assetId",
                "changeUserId.$": "$.changeUserId",
                "workflowExecutionId.$": "$.workflowExecutionId",
                "auxRunPrefix.$": "$.auxRunPrefix",
                "schema.$": "$.schema",
            },
            resultWriter: new sfn.ResultWriter({
                bucket: aux,
                prefix: sfn.JsonPath.stringAt("$.mapResultKeyPrefix"),
            }),
            resultPath: "$.mapResult",
        });
        extractMap.itemProcessor(claimTask);

        const noItemsPass = new sfn.Pass(this, "NoItemsPass", {
            comment: "No extract item: the commit still writes the asset's file_index.",
        });
        const extractChoice = new sfn.Choice(this, "ExtractChoice")
            .when(sfn.Condition.numberGreaterThan("$.itemCount", 0), extractMap)
            .otherwise(noItemsPass);

        const outcome = (choiceId: string, next: sfn.IChainable) =>
            new sfn.Choice(this, choiceId)
                .when(sfn.Condition.isPresent("$.outcome"), writeReportTask)
                .otherwise(next);

        for (const task of [gateTask, resolveTask, extractMap, commitTask, writeReportTask]) {
            task.addCatch(handleCatalogError, catchError);
        }
        handleCatalogError.next(pipelineEndTask);
        gateTask.next(outcome("GateOutcomeChoice", resolveTask));
        resolveTask.next(outcome("ResolveOutcomeChoice", extractChoice));
        extractMap.next(commitTask);
        noItemsPass.next(commitTask);
        commitTask.next(outcome("CommitOutcomeChoice", writeReportTask));
        writeReportTask.next(pipelineEndTask);

        this.stateMachine = new sfn.StateMachine(this, "AssetDataCatalogStateMachine", {
            definitionBody: sfn.DefinitionBody.fromChainable(gateTask),
            timeout: Duration.seconds(CATALOG_STATE_MACHINE_TIMEOUT_SECONDS),
            logs: stateMachineLogs(props.stateMachineLogGroup),
            tracingEnabled: true,
        });

        // The Map's items file and result manifest are encrypted with the deployment key when it is on.
        grantCatalogKms(this.stateMachine, props.kmsKey, ["s3"]);
        // The Distributed Map's item reader and result writer grant their actions on every object of the
        // auxiliary bucket (CDK names `<bucket>/*`); this Deny limits them to the run prefixes under pipelines/.
        this.stateMachine.addToRolePolicy(
            new iam.PolicyStatement({
                effect: iam.Effect.DENY,
                actions: [
                    "s3:GetObject",
                    "s3:PutObject",
                    "s3:AbortMultipartUpload",
                    "s3:ListMultipartUploadParts",
                ],
                notResources: [aux.arnForObjects("pipelines/*")],
            })
        );
        if (batchPipeline) {
            // Stopping the machine cancels the .sync job, which needs DescribeJobs and TerminateJob.
            this.stateMachine.addToRolePolicy(
                new iam.PolicyStatement({
                    effect: iam.Effect.ALLOW,
                    actions: ["batch:DescribeJobs"],
                    resources: ["*"],
                })
            );
            // TerminateJob names a job id generated at submit, so it takes job/* and is limited to this
            // deployment's catalog jobs by their tags (the job resource supports aws:ResourceTag).
            const jobTags = pipelineJobTags(config, ADDON_PIPELINE_TAG_VALUES.assetDataCatalog);
            this.stateMachine.addToRolePolicy(
                new iam.PolicyStatement({
                    effect: iam.Effect.ALLOW,
                    actions: ["batch:TerminateJob"],
                    resources: [
                        stack.formatArn({ service: "batch", resource: "job", resourceName: "*" }),
                    ],
                    conditions: {
                        StringEquals: Object.fromEntries(
                            Object.entries(jobTags).map(([key, value]) => [
                                `aws:ResourceTag/${key}`,
                                value,
                            ])
                        ),
                    },
                })
            );
            // CDK's SubmitJob grant names job-definition/*; this Deny keeps it to the extractor's own job
            // definition (any revision) and queue.
            const jobDefinitionArn = stack.formatArn({
                service: "batch",
                resource: "job-definition",
                resourceName: batchPipeline.batchJobDefinitionPhysicalName,
            });
            this.stateMachine.addToRolePolicy(
                new iam.PolicyStatement({
                    effect: iam.Effect.DENY,
                    actions: ["batch:SubmitJob"],
                    notResources: [
                        jobDefinitionArn,
                        `${jobDefinitionArn}:*`,
                        batchPipeline.batchJobQueue.jobQueueArn,
                        stack.formatArn({ service: "batch", resource: "job", resourceName: "*" }),
                    ],
                })
            );
            suppressBatchJobTaggingNag(this.stateMachine);
        }
        suppressCdkNagErrorsByGrantReadWrite(this.stateMachine);
        addIamNagSuppressions(this.stateMachine, [
            {
                id: "AwsSolutions-IAM5",
                reason: STATE_MACHINE_ROLE_NAG_REASON,
                appliesTo: [
                    "Resource::*",
                    "Action::kms:GenerateDataKey*",
                    "Action::kms:ReEncrypt*",
                    { regex: "/^Resource::arn:<AWS::Partition>:s3:::<.*>\\/\\*$/g" },
                    {
                        regex: "/^Resource::arn:<AWS::Partition>:batch:<AWS::Region>:<AWS::AccountId>:job\\/\\*$/g",
                    },
                    {
                        regex: "/^Resource::arn:<AWS::Partition>:batch:<AWS::Region>:<AWS::AccountId>:job-definition\\/\\*$/g",
                    },
                ],
            },
            {
                id: "AwsSolutions-IAM5",
                reason: DISTRIBUTED_MAP_NAG_REASON,
                appliesTo: [
                    { regex: "/^Resource::arn:<AWS::Partition>:states:.*:execution:.*:\\*$/g" },
                ],
            },
        ]);

        // ------------------------------------------------------------------ entry functions
        const functionNames = stack.toJsonString(
            Object.fromEntries(
                Object.entries(fns).map(([stateName, fn]) => [stateName, fn.functionName])
            )
        );
        const openPipeline = buildCatalogOpenPipelineFunction(this, functionProps, {
            stateMachineArn: this.stateMachine.stateMachineArn,
            stateMachineLogGroupName: props.stateMachineLogGroup.logGroupName,
            stateMachineLogGroupArn: props.stateMachineLogGroup.logGroupArn,
            orchestrationBusName: storage.eventBridge.orchestrationBus.eventBusName,
            functionNames,
            batch:
                batchPipeline && props.fargateExtractLogGroup
                    ? {
                          jobDefinitionName: batchPipeline.batchJobDefinition.jobDefinitionName,
                          logGroupName: props.fargateExtractLogGroup.logGroupName,
                          logGroupArn: props.fargateExtractLogGroup.logGroupArn,
                      }
                    : undefined,
        });
        this.stateMachine.grantStartExecution(openPipeline);
        storage.eventBridge.orchestrationBus.grantPutEventsTo(openPipeline);

        this.vamsExecuteFunction = buildCatalogVamsExecuteFunction(
            this,
            functionProps,
            openPipeline
        );

        // ------------------------------------------------------------------ registration
        new VamsSchemaRegistration(this, "VamsSchemaRegistration", {
            importFunctionName: props.importGlobalPipelineWorkflowV2FunctionName,
            artefactsBucket: storage.s3.artefactsBucket,
            vamsSchemaDir: path.join(
                __dirname,
                "../../../../../../backendPipelines/system/assetDataCatalog/vamsSchema"
            ),
            resourceOverrides: { lambdaName: this.vamsExecuteFunction.functionName },
            idOverrides: {
                pipelineId: SYSTEM_ASSET_DATA_CATALOG_CATALOG_PIPELINE_ID,
                pipelineDatabaseId: SYSTEM_WORKFLOW_DATABASE_ID,
                workflowId: SYSTEM_ASSET_DATA_CATALOG_CATALOG_WORKFLOW_ID,
                workflowDatabaseId: SYSTEM_WORKFLOW_DATABASE_ID,
            },
            // The catalog launcher enforces the same limits (LAUNCHER_LAUNCH_RATE_*); the registration stores them
            // on the workflow record, re-asserted on every deploy.
            launchRate: props.config.app.addons.useAssetDataCatalog.launcher.launchRate,
        });
    }

    /**
     * The Fargate extractor: one job definition from the pipeline's own image (`CATALOG_RUN_MODE=batch`), in the
     * isolated subnets behind the endpoint security group, with its own job role ("Fargate extractor job
     * role") and the infrastructure-fault retry.
     */
    private buildFargateExtractor(
        props: AssetDataCatalogConstructProps,
        environment: Record<string, string>,
        codeBuild: CatalogImageCodeBuildConstruct | undefined
    ): BatchFargatePipelineConstruct {
        const config = props.config;
        const storage = props.storageResources;
        if (!props.vpceSecurityGroup) {
            throw new Error(
                "addons.useAssetDataCatalog.catalog.useFargateExtractor needs the VPC endpoint security group"
            );
        }
        const managed = [
            iam.ManagedPolicy.fromAwsManagedPolicyName(
                "service-role/AmazonECSTaskExecutionRolePolicy"
            ),
        ];
        const executionRole = new iam.Role(this, "FargateExtractExecutionRole", {
            assumedBy: Service("ECS_TASKS").Principal,
            managedPolicies: managed,
        });
        const jobRole = new iam.Role(this, "FargateExtractJobRole", {
            assumedBy: Service("ECS_TASKS").Principal,
        });
        // Stages catalog parts like the extract Lambda: no version delete (the commit alone prunes).
        grantCatalogAccessToAllAssetBuckets(
            jobRole,
            "catalogStage",
            config.env.region,
            DATA_CATALOG_CATALOG_WRITE_NAG_REASON
        );
        // The job parses untrusted files: no DynamoDB, and in the auxiliary bucket only its item object and the
        // planning document (read) and its result object (write); the result travels to CollectFargateResultTask.
        grantAuxiliaryRunObjects(
            jobRole,
            storage.s3.assetAuxiliaryBucket,
            ["s3:GetObject"],
            [CATALOG_AUX_OBJECTS.fargateItem, CATALOG_AUX_OBJECTS.planningDocument]
        );
        grantAuxiliaryRunObjects(
            jobRole,
            storage.s3.assetAuxiliaryBucket,
            ["s3:PutObject"],
            [CATALOG_AUX_OBJECTS.fargateResult]
        );
        grantCatalogKms(jobRole, props.kmsKey, ["s3"]);

        const batchPipeline = new BatchFargatePipelineConstruct(this, "FargateExtract", {
            config,
            vpc: props.vpc,
            subnets: props.isolatedSubnets,
            securityGroups: [props.vpceSecurityGroup],
            jobRole,
            executionRole,
            // Relative to the shared construct's own directory (infra/lib/nestedStacks/pipelines/constructs).
            imageAssetPath: path.join(
                "..",
                "..",
                "..",
                "..",
                "..",
                "backendPipelines",
                "system",
                "assetDataCatalog",
                "lambda"
            ),
            dockerfileName: "Dockerfile",
            batchJobDefinitionName:
                "AssetDataCatalogExtract" + config.name + "_" + config.app.baseStackName,
            cpu: 4,
            memoryMiB: 16384,
            ephemeralStorageGiB: 200,
            attemptDuration: Duration.seconds(CATALOG_EXTRACT_ATTEMPT_SECONDS),
            logGroup: props.fargateExtractLogGroup,
            // The modules the container imports read the same names as the Lambda functions.
            environment: { ...environment, CATALOG_RUN_MODE: "batch" },
            ecrImage: codeBuild
                ? { repository: codeBuild.repository, tag: codeBuild.imageTag }
                : undefined,
            retry: infrastructureFaultRetry(CATALOG_EXTRACT_ATTEMPTS),
            maxvCpus: CATALOG_BATCH_MAX_VCPUS,
        });

        addIamNagSuppressions(executionRole, [
            { id: "AwsSolutions-IAM4", reason: NAG_REASON_ECS_TASK_EXECUTION_MANAGED },
        ]);
        suppressCdkNagEcrAuthTokenWildcard(executionRole);
        addIamNagSuppressions(jobRole, [
            {
                id: "AwsSolutions-IAM5",
                reason: "The deployment key's data-key and re-encrypt actions, only through Amazon S3 (the job role has no DynamoDB access).",
                appliesTo: [{ regex: "/^Action::kms:(.*)\\*$/g" }],
            },
        ]);
        if (codeBuild) batchPipeline.node.addDependency(codeBuild.imageBuild);
        return batchPipeline;
    }

    /**
     * The ROS 2 batch job (camera and point-cloud extraction, conversion): a second job definition of the same image
     * (`CATALOG_RUN_MODE=ros2`) on the extractor's own job queue, with the extractor's task execution role (it pulls
     * the image and writes logs and reaches no data) and its OWN job role, `Ros2JobRole`, created only while a ROS 2
     * compute sub-switch is on. The process that decodes hostile bags holds nothing the extractor's job role holds:
     * its grants are the read of asset objects and versions, new objects only under an asset's `.vams-catalog/ros2/`
     * folder (`catalogRos2Stage`: no `.vams-catalog/tables/`, no delete), the objects under `CATALOG_ROS2_AUX_PREFIX` of
     * the auxiliary bucket (read the request, write the result) and the deployment key through Amazon S3. No
     * DynamoDB, queue, Glue or task-token action. One IAM role more than the extractor alone.
     */
    private buildRos2Job(
        props: AssetDataCatalogConstructProps,
        environment: Record<string, string>,
        ros2Environment: Record<string, string>,
        codeBuild: CatalogImageCodeBuildConstruct | undefined,
        extractor: BatchFargatePipelineConstruct
    ): { jobDefinitionPhysicalName: string; jobQueue: batch.JobQueue } {
        const config = props.config;
        const executionRole = this.node.findChild("FargateExtractExecutionRole") as iam.Role;
        const jobRole = new iam.Role(this, "Ros2JobRole", {
            assumedBy: Service("ECS_TASKS").Principal,
        });
        grantCatalogAccessToAllAssetBuckets(
            jobRole,
            "catalogRos2Stage",
            config.env.region,
            DATA_CATALOG_CATALOG_WRITE_NAG_REASON
        );
        const aux = props.storageResources.s3.assetAuxiliaryBucket;
        jobRole.addToPolicy(
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: ["s3:GetObject", "s3:PutObject"],
                resources: [aux.arnForObjects(`${CATALOG_ROS2_AUX_PREFIX}*`)],
            })
        );
        grantCatalogKms(jobRole, props.kmsKey, ["s3"]);
        addIamNagSuppressions(jobRole, [
            {
                id: "AwsSolutions-IAM5",
                reason: "The ROS 2 job reads its request and writes its result under one auxiliary-bucket prefix (the object names are made per job by the submitter) and uses the deployment key's data-key and re-encrypt actions only through Amazon S3.",
                appliesTo: [
                    { regex: "/^Action::kms:(.*)\\*$/g" },
                    {
                        regex: "/^Resource::<.*Bucket.*\\.Arn>\\/pipelines\\/system-asset-data-catalog\\/ros2\\/\\*$/g",
                    },
                ],
            },
        ]);
        const ros2 = new BatchFargatePipelineConstruct(this, "FargateRos2", {
            config,
            vpc: props.vpc,
            subnets: props.isolatedSubnets,
            // eslint-disable-next-line @typescript-eslint/no-non-null-assertion
            securityGroups: [props.vpceSecurityGroup!],
            jobRole,
            executionRole,
            imageAssetPath: path.join(
                "..",
                "..",
                "..",
                "..",
                "..",
                "backendPipelines",
                "system",
                "assetDataCatalog",
                "lambda"
            ),
            dockerfileName: "Dockerfile",
            batchJobDefinitionName:
                "AssetDataCatalogRos2" + config.name + "_" + config.app.baseStackName,
            cpu: 4,
            memoryMiB: 16384,
            ephemeralStorageGiB: CATALOG_ROS2_EPHEMERAL_GIB,
            attemptDuration: Duration.seconds(assetDataCatalogRos2AttemptSeconds(config)),
            logGroup: props.fargateExtractLogGroup,
            environment: { ...environment, ...ros2Environment, CATALOG_RUN_MODE: "ros2" },
            ecrImage: codeBuild
                ? { repository: codeBuild.repository, tag: codeBuild.imageTag }
                : undefined,
            retry: infrastructureFaultRetry(CATALOG_EXTRACT_ATTEMPTS),
            existingJobQueue: extractor.batchJobQueue,
        });
        if (codeBuild) ros2.node.addDependency(codeBuild.imageBuild);
        return {
            jobDefinitionPhysicalName: ros2.batchJobDefinitionPhysicalName,
            jobQueue: extractor.batchJobQueue,
        };
    }
}
