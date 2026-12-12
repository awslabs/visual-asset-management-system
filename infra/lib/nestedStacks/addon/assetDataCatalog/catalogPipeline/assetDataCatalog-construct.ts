/*
 * Asset Data Catalog add-on: the catalog system pipeline (state machine, functions, optional Fargate extractor,
 * registration). Built inside the add-on's nested stack; not a nested stack of its own.
 *
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as path from "path";
import { Duration, Stack } from "aws-cdk-lib";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as iam from "aws-cdk-lib/aws-iam";
import * as kms from "aws-cdk-lib/aws-kms";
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
import * as Config from "../../../../../config/config";
import {
    NAG_REASON_ECS_TASK_EXECUTION_MANAGED,
    addIamNagSuppressions,
    grantCatalogAccessToAllAssetBuckets,
    kmsKeyPolicyStatementGenerator,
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
import { storageResources } from "../../../storage/storageBuilder-nestedStack";
import {
    DATA_CATALOG_CATALOG_WRITE_NAG_REASON,
    dynamoStatement,
} from "../lambdaBuilder/assetDataCatalogFunctions";
import {
    CATALOG_STATE_READ_WRITE,
    DATA_CATALOG_RUN_IO_NAG_REASON,
    buildCatalogOpenPipelineFunction,
    buildCatalogStepFunctions,
    buildCatalogVamsExecuteFunction,
    catalogPipelineEnvironment,
} from "../lambdaBuilder/catalogPipelineFunctions";

/**
 * The timeout chain (spec 7.2, `infra/lib/nestedStacks/pipelines/CLAUDE.md` "A Batch State Bounds Its Own Queue
 * Wait"): one extraction may run 4.5 h (the job attempt) and wait 1 h in the queue (the state's own bound); the
 * machine allows 15 minutes more for the Lambda states; the bundle's `taskTimeout` (21,600 s) stays above it.
 */
export const CATALOG_EXTRACT_ATTEMPT_SECONDS = 16200;
export const CATALOG_EXTRACT_STATE_SECONDS = 19800;
export const CATALOG_STATE_MACHINE_TIMEOUT_SECONDS = 20700;
/** Attempts of an extraction job whose task failed to start (L-14). */
export const CATALOG_EXTRACT_ATTEMPTS = 3;

/** Reason for the Distributed Map's child-execution wildcards. */
const DISTRIBUTED_MAP_NAG_REASON =
    "Child executions of the extract Distributed Map are named by Step Functions at run time, so the execution ARNs are scoped to this state machine with a trailing wildcard.";

/** Reason for the state machine role's own wildcards. */
const STATE_MACHINE_ROLE_NAG_REASON =
    "The CloudWatch Logs delivery actions the ALL-level execution log needs and the X-Ray trace actions publish no resource type; the Distributed Map reads its items from and writes its results under run-time keys of the auxiliary bucket's pipelines/ prefix; with the Fargate extractor, batch:DescribeJobs has no resource type and the .sync job's id is generated at submit, so TerminateJob names this account's job/*.";

export interface AssetDataCatalogConstructProps {
    config: Config.Config;
    storageResources: storageResources;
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
 * The catalog pipeline (spec 7.2):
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

    constructor(scope: Construct, id: string, props: AssetDataCatalogConstructProps) {
        super(scope, id);

        const config = props.config;
        const catalog = config.app.addons.useAssetDataCatalog.catalog;
        const storage = props.storageResources;
        const aux = storage.s3.assetAuxiliaryBucket;
        const stack = Stack.of(this);

        const environment = catalogPipelineEnvironment(config, storage, props.glueDatabaseName);
        const functionProps = {
            config,
            storageResources: storage,
            lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
            vpc: props.vpc,
            isolatedSubnets: props.isolatedSubnets,
            kmsKey: props.kmsKey,
            environment,
        };
        const fns = buildCatalogStepFunctions(this, functionProps, {
            config,
            storageResources: storage,
            glueDatabaseName: props.glueDatabaseName,
            assetSyncQueueUrl: props.assetSyncQueue.queueUrl,
            grantAssetSyncSend: (fn) => props.assetSyncQueue.grantSendMessages(fn),
        });

        // ------------------------------------------------------------------ the Fargate extractor (opt-in)
        let batchPipeline: BatchFargatePipelineConstruct | undefined;
        if (catalog.useFargateExtractor) {
            batchPipeline = this.buildFargateExtractor(props);
        }

        // ------------------------------------------------------------------ states
        const invoke = (stateId: string, fn: lambda.IFunction) =>
            new tasks.LambdaInvoke(this, stateId, { lambdaFunction: fn, outputPath: "$.Payload" });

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
        });
        commitTask.addRetry({
            errors: ["CommitLeaseHeld"],
            interval: Duration.seconds(15),
            backoffRate: 2,
            maxDelay: Duration.seconds(300),
            maxAttempts: 12,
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

        const claimTask = invoke("ClaimAndRouteTask", fns.ClaimAndRouteTask);
        claimTask.addCatch(extractErrorPass, catchError);
        const extractFileTask = invoke("ExtractFileTask", fns.ExtractFileTask);
        extractFileTask.addCatch(extractTimeoutPass, {
            errors: [sfn.Errors.TIMEOUT],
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
            .when(sfn.Condition.stringEquals("$.route", "skippedClaimed"), skippedClaimedPass);
        claimTask.next(sizeChoice);

        const extractMap = new sfn.DistributedMap(this, "ExtractMap", {
            mapExecutionType: sfn.StateMachineType.STANDARD,
            maxConcurrency: catalog.distributedMapMaxConcurrency,
            toleratedFailurePercentage: 0,
            itemReader: new sfn.S3JsonItemReader({
                bucket: aux,
                key: sfn.JsonPath.stringAt("$.planKey"),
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
        if (props.kmsKey) {
            this.stateMachine.addToRolePolicy(kmsKeyPolicyStatementGenerator(props.kmsKey));
        }
        if (batchPipeline) {
            // Stopping the machine cancels the .sync job, which needs DescribeJobs and TerminateJob.
            this.stateMachine.addToRolePolicy(
                new iam.PolicyStatement({
                    effect: iam.Effect.ALLOW,
                    actions: ["batch:DescribeJobs"],
                    resources: ["*"],
                })
            );
            this.stateMachine.addToRolePolicy(
                new iam.PolicyStatement({
                    effect: iam.Effect.ALLOW,
                    actions: ["batch:TerminateJob"],
                    resources: [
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
        });
    }

    /**
     * The Fargate extractor: one job definition from the pipeline's own image (`CATALOG_RUN_MODE=batch`), in the
     * isolated subnets behind the endpoint security group, with its own job role (spec 3.5 "Fargate extractor job
     * role") and the infrastructure-fault retry.
     */
    private buildFargateExtractor(
        props: AssetDataCatalogConstructProps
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
        grantCatalogAccessToAllAssetBuckets(
            jobRole,
            "catalogWrite",
            config.env.region,
            DATA_CATALOG_CATALOG_WRITE_NAG_REASON
        );
        jobRole.addToPrincipalPolicy(
            dynamoStatement(CATALOG_STATE_READ_WRITE, [
                storage.dynamo.datasetCatalogStateStorageTable.tableArn,
            ])
        );
        jobRole.addToPrincipalPolicy(
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: ["s3:GetObject", "s3:PutObject"],
                resources: [storage.s3.assetAuxiliaryBucket.arnForObjects("pipelines/*")],
            })
        );
        if (props.kmsKey) {
            jobRole.addToPrincipalPolicy(
                new iam.PolicyStatement({
                    effect: iam.Effect.ALLOW,
                    actions: ["kms:Decrypt", "kms:GenerateDataKey*"],
                    resources: [props.kmsKey.keyArn],
                })
            );
        }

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
            environment: { CATALOG_RUN_MODE: "batch" },
            retry: infrastructureFaultRetry(CATALOG_EXTRACT_ATTEMPTS),
        });

        addIamNagSuppressions(executionRole, [
            { id: "AwsSolutions-IAM4", reason: NAG_REASON_ECS_TASK_EXECUTION_MANAGED },
        ]);
        suppressCdkNagEcrAuthTokenWildcard(executionRole);
        addIamNagSuppressions(jobRole, [
            {
                id: "AwsSolutions-IAM5",
                reason: DATA_CATALOG_RUN_IO_NAG_REASON,
                appliesTo: [{ regex: "/^Resource::.*\\/pipelines\\/\\*$/g" }],
            },
            {
                id: "AwsSolutions-IAM5",
                reason: "Allow permissions for KMS data-key generation on the deployment key.",
                appliesTo: ["Action::kms:GenerateDataKey*"],
            },
        ]);
        return batchPipeline;
    }
}
