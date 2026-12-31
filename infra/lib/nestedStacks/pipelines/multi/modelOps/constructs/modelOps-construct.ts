/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */
import { storageResources } from "../../../../storage/storageBuilder-nestedStack";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import { Peer, Port } from "aws-cdk-lib/aws-ec2";
import * as ecs from "aws-cdk-lib/aws-ecs";
import * as logs from "aws-cdk-lib/aws-logs";
import * as sfn from "aws-cdk-lib/aws-stepfunctions";
import * as tasks from "aws-cdk-lib/aws-stepfunctions-tasks";
import * as iam from "aws-cdk-lib/aws-iam";
import * as path from "path";
import * as cdk from "aws-cdk-lib";
import { Duration, Stack, Names, NestedStack } from "aws-cdk-lib";
import { Construct } from "constructs";
import {
    buildConstructPipelineFunction,
    buildOpenPipelineFunction,
    buildVamsExecuteModelOpsFunction,
    buildPipelineEndFunction,
} from "../lambdaBuilder/modelOpsFunctions";
import { NagSuppressions } from "cdk-nag";
import { CfnOutput } from "aws-cdk-lib";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import * as ServiceHelper from "../../../../../helper/service-helper";
import * as s3AssetBuckets from "../../../../../helper/s3AssetBuckets";
import { Service } from "../../../../../helper/service-helper";
import * as Config from "../../../../../../config/config";
import {
    NAG_REASON_ECS_TASK_EXECUTION_MANAGED,
    generateUniqueNameHash,
    addRoleDefaultPolicySuppressionsByPath,
} from "../../../../../helper/security";
import { kmsKeyPolicyStatementGenerator } from "../../../../../helper/security";
import {
    grantExternalAssetBucketKmsKeys,
    suppressCdkNagExternalAssetBucketObjects,
    tagRuntimeBucketAccess,
} from "../../../../../helper/security";
import { VamsSchemaRegistration } from "../../../constructs/vamsSchemaRegistration-construct";
import {
    pipelineJobTags,
    tagEcsTaskDefinition,
    VAMS_PIPELINE_TAG_VALUES,
} from "../../../constructs/pipelineJobTags";
import { stateMachineLogs } from "../../../../../helper/stateMachineLogging";

export interface ModelOpsConstructProps extends cdk.StackProps {
    config: Config.Config;
    storageResources: storageResources;
    vpc: ec2.IVpc;
    pipelineSubnetsPrivate: ec2.ISubnet[];
    pipelineSubnetsIsolated: ec2.ISubnet[];
    pipelineSecurityGroups: ec2.ISecurityGroup[];
    lambdaCommonBaseLayer: LayerVersion;
    importGlobalPipelineWorkflowV2FunctionName: string;
}

/**
 * Default input properties
 */
const defaultProps: Partial<ModelOpsConstructProps> = {
    //stackName: "",
    //env: {},
};

/**
 * Deploys a Step Function for ECS RunTask workflow
 * Creates:
 * - SFN
 * - ECS
 * - IAM Roles / Policy Documents for permissions to S3 / Lambda
 * On redeployment, will automatically invalidate the CloudFront distribution cache
 */
export class ModelOpsConstruct extends NestedStack {
    public pipelineVamsLambdaFunctionName: string;
    constructor(parent: Construct, name: string, props: ModelOpsConstructProps) {
        super(parent, name);

        props = { ...defaultProps, ...props };

        const region = Stack.of(this).region;
        const account = Stack.of(this).account;

        /**
         * ECS Task Resources
         */
        const inputBucketPolicy = new iam.PolicyDocument({
            statements: [
                // Add permissions for all asset buckets from the global array
                ...s3AssetBuckets.getS3AssetBucketRecords().map((record) => {
                    const prefix = record.prefix || "/";
                    // Build the object-level resource as {bucketArn}/{prefix}*. Strip any
                    // leading slash from the prefix so the '/' separator after the bucket
                    // ARN is always present (root prefix yields {bucketArn}/*).
                    const normalizedPrefix = prefix.endsWith("/") ? prefix : prefix + "/";
                    const objectPrefix = normalizedPrefix.replace(/^\/+/, "");

                    return new iam.PolicyStatement({
                        effect: iam.Effect.ALLOW,
                        actions: [
                            "s3:PutObject",
                            "s3:GetObject",
                            "s3:ListBucket",
                            "s3:DeleteObject",
                            "s3:GetObjectVersion",
                        ],
                        resources: [
                            record.bucket.bucketArn,
                            `${record.bucket.bucketArn}/${objectPrefix}*`,
                        ],
                    });
                }),
            ],
        });

        const outputBucketPolicy = new iam.PolicyDocument({
            statements: [
                new iam.PolicyStatement({
                    actions: ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"],
                    resources: [
                        props.storageResources.s3.assetAuxiliaryBucket.bucketArn,
                        `${props.storageResources.s3.assetAuxiliaryBucket.bucketArn}/*`,
                    ],
                }),
                new iam.PolicyStatement({
                    actions: ["s3:ListBucket"],
                    resources: [props.storageResources.s3.assetAuxiliaryBucket.bucketArn],
                }),
            ],
        });

        //Add KMS key use if provided
        if (props.storageResources.encryption.kmsKey) {
            inputBucketPolicy.addStatements(
                kmsKeyPolicyStatementGenerator(props.storageResources.encryption.kmsKey)
            );

            outputBucketPolicy.addStatements(
                kmsKeyPolicyStatementGenerator(props.storageResources.encryption.kmsKey)
            );
        }

        const stateTaskPolicy = new iam.PolicyDocument({
            statements: [
                new iam.PolicyStatement({
                    actions: ["states:SendTaskSuccess", "states:SendTaskFailure"],
                    resources: [`arn:${ServiceHelper.Partition()}:states:${region}:${account}:*`],
                }),
            ],
        });

        // Allows AWS Marketplace to track container usage
        const marketplaceUsagePolicy = new iam.PolicyDocument({
            statements: [
                new iam.PolicyStatement({
                    actions: ["aws-marketplace:RegisterUsage", "aws-marketplace:MeterUsage"],
                    resources: ["*"],
                }),
            ],
        });

        const containerExecutionRole = new iam.Role(this, "ModelOpsContainerExecutionRole", {
            assumedBy: Service("ECS_TASKS").Principal,
            inlinePolicies: {
                InputBucketPolicy: inputBucketPolicy,
                OutputBucketPolicy: outputBucketPolicy,
                StateTaskPolicy: stateTaskPolicy,
                MarketplaceUsagePolicy: marketplaceUsagePolicy,
            },
            managedPolicies: [
                iam.ManagedPolicy.fromAwsManagedPolicyName(
                    "service-role/AmazonECSTaskExecutionRolePolicy"
                ),
                iam.ManagedPolicy.fromAwsManagedPolicyName("AWSXrayWriteOnlyAccess"),
            ],
        });

        const containerJobRole = new iam.Role(this, "ModelOpsContainerJobRole", {
            assumedBy: Service("ECS_TASKS").Principal,
            inlinePolicies: {
                InputBucketPolicy: inputBucketPolicy,
                OutputBucketPolicy: outputBucketPolicy,
                StateTaskPolicy: stateTaskPolicy,
                MarketplaceUsagePolicy: marketplaceUsagePolicy,
            },
            managedPolicies: [
                iam.ManagedPolicy.fromAwsManagedPolicyName(
                    "service-role/AmazonECSTaskExecutionRolePolicy"
                ),
                iam.ManagedPolicy.fromAwsManagedPolicyName("AWSXrayWriteOnlyAccess"),
            ],
        });

        // Grant access to any external asset bucket customer managed KMS keys so the
        // container can read/write objects in cross-account encrypted buckets
        // (no-op when no external keys are configured)
        grantExternalAssetBucketKmsKeys(containerJobRole);
        tagRuntimeBucketAccess(containerJobRole, "read");

        /**
         * SFN States
         */

        // connect pipeline lambda function
        // transforms data input for AWS ECS RunTask
        const constructPipelineFunction = buildConstructPipelineFunction(
            this,
            props.lambdaCommonBaseLayer,
            props.config,
            props.vpc,
            props.pipelineSubnetsIsolated,
            props.pipelineSecurityGroups,
            props.storageResources.s3.assetAuxiliaryBucket,
            props.storageResources.encryption.kmsKey
        );

        // creates pipeline definition based on event notification input
        const constructPipelineTask = new tasks.LambdaInvoke(this, "ConstructPipelineTask", {
            lambdaFunction: constructPipelineFunction,
            outputPath: "$.Payload",
        });

        // end state: success
        const successState = new sfn.Succeed(this, "SuccessState", {
            comment: "Pipeline returned SUCCESS",
        });

        // end state: failure
        const failState = new sfn.Fail(this, "FailState", {
            causePath: sfn.JsonPath.stringAt("$.error.Cause"),
            errorPath: sfn.JsonPath.stringAt("$.error.Error"),
        });

        // end state evaluation: success or failure
        const endStatesChoice = new sfn.Choice(this, "EndStatesChoice")
            .when(sfn.Condition.isPresent("$.error"), failState)
            .otherwise(successState);

        // final lambda called on pipeline end to close out the statemachine run
        const pipelineEndFunction = buildPipelineEndFunction(
            this,
            props.lambdaCommonBaseLayer,
            props.storageResources.s3.assetAuxiliaryBucket,
            props.config,
            props.vpc,
            props.pipelineSubnetsIsolated,
            props.pipelineSecurityGroups,
            props.storageResources.encryption.kmsKey
        );

        const pipeLineEndTask = new tasks.LambdaInvoke(this, "PipelineEndTask", {
            lambdaFunction: pipelineEndFunction,
            inputPath: "$",
            outputPath: "$.Payload",
        }).next(endStatesChoice);

        // error handler passthrough - from ModelOps ECS Task
        const handleModelOpsError = new sfn.Pass(this, "HandleModelOpsError", {
            resultPath: "$",
        }).next(pipeLineEndTask);

        // ConstructPipelineTask is the first state, so a failure there ends the execution before
        // PipelineEndTask runs -- and PipelineEndTask is the only state that reports on the parent
        // workflow's callback token, which then pends for its full taskTimeout. The handler reports the
        // token for the errors it raises itself; this covers the failures where it never runs at all:
        // the function timeout, an out-of-memory kill, an import failure, or an invoke fault that
        // exhausts the task's service-exception retries.
        const handleConstructPipelineError = new sfn.Pass(this, "HandleConstructPipelineError", {
            resultPath: "$",
        }).next(pipeLineEndTask);

        // resultPath keeps the state and appends the error, so pipelineEnd still finds
        // externalSfnTaskToken alongside it.
        constructPipelineTask.addCatch(handleConstructPipelineError, {
            resultPath: "$.error",
        });

        /**
         * ModelOps Container Setup
         */

        const containerName =
            "ModelOpsContainer" +
            generateUniqueNameHash(
                props.config.env.coreStackName,
                props.config.env.account,
                "VAMS-ECR-Container",
                10
            );

        const containerImage = ecs.ContainerImage.fromRegistry(
            props.config.app.pipelines.useModelOps.ecrContainerImageURI
        );

        // Overriding cluster name bc AWS Marketplace team is having issues with long cluster names
        const cluster = new ecs.Cluster(this, "ModelOpsEcsCluster", {
            clusterName:
                "modelops-cluster" +
                generateUniqueNameHash(
                    props.config.env.coreStackName,
                    props.config.env.account,
                    "VAMS-ECS-Cluster",
                    10
                ),
            vpc: props.vpc,
            containerInsights: true,
        });

        const logGroup = new cdk.aws_logs.LogGroup(this, "ModelOpsLogGroup", {
            // Encrypted with the shared VAMS CMK when the deployment enables one; undefined
            // leaves the CloudWatch Logs AWS-managed key.
            encryptionKey: props.storageResources.encryption.kmsKey,
            logGroupName: "/aws/vendedlogs/Pipelines/" + containerName,
            removalPolicy: cdk.RemovalPolicy.DESTROY,
            retention: logs.RetentionDays.ONE_MONTH,
        });

        const taskDefinition = new ecs.FargateTaskDefinition(this, "ModelOpsTaskDefinition", {
            executionRole: containerExecutionRole,
            taskRole: containerJobRole,
            memoryLimitMiB: 16384, // 16 GB
            cpu: 2048, // 2 vCPU
        });
        // Each task the state machine starts takes these by propagation (propagatedTagSource below).
        tagEcsTaskDefinition(
            taskDefinition,
            pipelineJobTags(props.config, VAMS_PIPELINE_TAG_VALUES.modelOps)
        );

        const containerDefinition = taskDefinition.addContainer("ModelOpsContainerDefinition", {
            image: containerImage,
            logging: ecs.LogDrivers.awsLogs({
                logGroup: logGroup,
                streamPrefix: "ecs",
            }),
            memoryLimitMiB: 16384,
            cpu: 2048,
        });

        // ECS cluster needs to be in private subnet (with egress) to connect to AWS Marketplace API
        const subnetSelection: ec2.SubnetSelection = {
            subnets: props.pipelineSubnetsPrivate,
        };

        // Step function task for ECS
        const runModelOpsJob = new tasks.EcsRunTask(this, "ModelOpsRunFargate", {
            integrationPattern: sfn.IntegrationPattern.RUN_JOB,
            cluster,
            taskDefinition,
            assignPublicIp: false,
            containerOverrides: [
                {
                    containerDefinition,
                    command: sfn.JsonPath.listAt("$.commands"),
                    environment: [
                        {
                            name: "externalSfnTaskToken",
                            value: sfn.JsonPath.stringAt("$.externalSfnTaskToken"),
                        },
                    ],
                },
            ],
            launchTarget: new tasks.EcsFargateLaunchTarget(),
            propagatedTagSource: ecs.PropagatedTagSource.TASK_DEFINITION,
            securityGroups: props.pipelineSecurityGroups,
            subnets: subnetSelection,
            // Keeps constructPipeline's output as the state, so PipelineEndTask finds the staged
            // input copy it deletes (stagedInputS3Uri) on the success route as on the error route.
            resultPath: "$.ModelOpsTaskResult",
        })
            .addCatch(handleModelOpsError, {
                resultPath: "$.error",
            })
            .next(pipeLineEndTask);

        /**
         * SFN Definition
         */
        const sfnPipelineDefinition = sfn.Chain.start(constructPipelineTask.next(runModelOpsJob));

        /**
         * CloudWatch Log Group
         */
        const stateMachineLogGroup = new logs.LogGroup(
            this,
            "ModelOpsProcessing-StateMachineLogGroup",
            {
                encryptionKey: props.storageResources.encryption.kmsKey,
                logGroupName:
                    "/aws/vendedlogs/VAMSStateMachine-ModelOps" +
                    generateUniqueNameHash(
                        props.config.env.coreStackName,
                        props.config.env.account,
                        "ModelOpsProcessing-StateMachineLogGroup",
                        10
                    ),
                retention: logs.RetentionDays.ONE_YEAR,
                removalPolicy: cdk.RemovalPolicy.DESTROY,
            }
        );

        /**
         * SFN State Machine
         */
        const pipelineStateMachine = new sfn.StateMachine(this, "ModelOpsProcessing-StateMachine", {
            definitionBody: sfn.DefinitionBody.fromChainable(sfnPipelineDefinition),
            timeout: Duration.hours(5),
            logs: stateMachineLogs(stateMachineLogGroup),
            tracingEnabled: true,
        });

        /**
         * Lambda Resources
         */

        //Build Lambda Pipeline Resources to Open the Pipeline
        // ******  See ModelOps documentation for available file extensions *******
        const allowedInputFileExtensions = ".glb,.gltf,.fbx,.obj,.stl,.ply,.usd,.usdz,.dae,.abc"; // TODO: Double-check ModelOps docs for compatible input file types
        const openPipelineFunction = buildOpenPipelineFunction(
            this,
            props.lambdaCommonBaseLayer,
            props.storageResources.s3.assetAuxiliaryBucket,
            pipelineStateMachine,
            allowedInputFileExtensions,
            props.config,
            props.vpc,
            props.pipelineSubnetsIsolated,
            props.storageResources.eventBridge.orchestrationBus,
            stateMachineLogGroup,
            logGroup,
            props.storageResources.encryption.kmsKey
        );

        //Build Lambda VAMS Execution Function (as an optional pipeline execution action)
        const modelOpsExecuteFunction = buildVamsExecuteModelOpsFunction(
            this,
            props.lambdaCommonBaseLayer,
            props.storageResources.s3.assetAuxiliaryBucket,
            openPipelineFunction,
            props.config,
            props.vpc,
            props.pipelineSubnetsIsolated,
            props.storageResources.encryption.kmsKey
        );

        this.pipelineVamsLambdaFunctionName = modelOpsExecuteFunction.functionName;

        // Auto-register with VAMS (V2 vamsSchema bundle -> V2 pipeline/workflow/template tables). The
        // former per-output-format registrations (usdz / glb / gltf, with a duplicate) collapse to ONE
        // pipeline + three templates (model-ops-to-{usdz,glb,gltf}) selected per execution.
        if (props.config.app.pipelines.useModelOps.autoRegisterWithVAMS === true) {
            new VamsSchemaRegistration(this, "ModelOpsRegistration", {
                importFunctionName: props.importGlobalPipelineWorkflowV2FunctionName,
                artefactsBucket: props.storageResources.s3.artefactsBucket,
                vamsSchemaDir: path.join(
                    __dirname,
                    "..",
                    "..",
                    "..",
                    "..",
                    "..",
                    "..",
                    "..",
                    "backendPipelines",
                    "multi",
                    "modelOps",
                    "vamsSchema"
                ),
                resourceOverrides: {
                    lambdaName: modelOpsExecuteFunction.functionName,
                },
                idOverrides: {
                    pipelineId: "vntana-model-ops",
                    workflowId: "vntana-model-ops",
                },
            });
        }

        //Output VAMS Pipeline Execution Function name
        new CfnOutput(this, "ModelOpsLambdaExecutionFunctionName", {
            value: modelOpsExecuteFunction.functionName,
            description: "The ModelOps Lambda Function Name to use in a VAMS Pipeline",
        });

        //Nag Supressions
        const reason =
            "Intended Solution. The pipeline lambda functions need appropriate access to S3.";
        NagSuppressions.addResourceSuppressions(
            this,
            [
                {
                    id: "AwsSolutions-IAM5",
                    reason: reason,
                    appliesTo: [
                        {
                            regex: "/Action::s3:.*/g",
                        },
                    ],
                },
                {
                    id: "AwsSolutions-IAM5",
                    reason: "Object ARNs of the named asset and auxiliary buckets: a bucket grant covers its objects, and Amazon S3 expresses that only as the bucket ARN plus a key wildcard.",
                    appliesTo: [
                        {
                            // https://github.com/cdklabs/cdk-nag#suppressing-a-rule
                            regex: "/^Resource::<.*Bucket.*\\.Arn>\\/(\\*|pipelines\\/modelops\\.staged-inputs\\/\\*)$/g",
                        },
                    ],
                },
                {
                    id: "AwsSolutions-IAM5",
                    reason: "Qualifier ARNs of this pipeline's own functions: grantInvoke covers a function's versions and aliases, which reaches no other function.",
                    appliesTo: [{ regex: "/^Resource::<.*\\.Arn>:\\*$/g" }],
                },
                {
                    id: "AwsSolutions-IAM5",
                    reason: "states:SendTaskSuccess and SendTaskFailure take a task token and support no resource-level scoping; the executions holding the tokens are created per run. Scoped to this account and Region.",
                    appliesTo: [
                        {
                            regex: "/^Resource::arn:[A-Za-z0-9-]+:states:[A-Za-z0-9-]+:[A-Za-z0-9-]+:\\*$/g",
                        },
                    ],
                },
                {
                    id: "AwsSolutions-IAM5",
                    reason: "All revisions of this pipeline's one ECS task definition: the Step Functions ECS RunTask integration grants the task definition family with a revision wildcard.",
                    appliesTo: [
                        {
                            regex: '/^Resource::arn:.*"Ref":"ModelOpsTaskDefinition[A-Z0-9]+".*:\\*$/g',
                        },
                    ],
                },
            ],
            true
        );
        // The functions' asset bucket grants on an external bucket name it by its configured ARN, which
        // the stack-reference entry above does not match.
        suppressCdkNagExternalAssetBucketObjects(this);

        NagSuppressions.addResourceSuppressions(
            this,
            [
                {
                    id: "AwsSolutions-IAM5",
                    reason: reason,
                    appliesTo: [
                        {
                            // https://github.com/cdklabs/cdk-nag#suppressing-a-rule
                            regex: "/^Resource::.*openPipeline/ServiceRole/.*/g",
                        },
                    ],
                },
            ],
            true
        );

        NagSuppressions.addResourceSuppressions(
            this,
            [
                {
                    id: "AwsSolutions-IAM5",
                    reason: reason,
                    appliesTo: [
                        {
                            // https://github.com/cdklabs/cdk-nag#suppressing-a-rule
                            regex: "/^Resource::.*ModelOpsProcessing-StateMachine/Role/.*/g",
                        },
                    ],
                },
            ],
            true
        );

        NagSuppressions.addResourceSuppressions(
            this,
            [
                {
                    id: "AwsSolutions-IAM5",
                    reason: reason,
                    appliesTo: [
                        {
                            // https://github.com/cdklabs/cdk-nag#suppressing-a-rule
                            regex: "/^Resource::.*pipelineEnd/ServiceRole/.*/g",
                        },
                    ],
                },
            ],
            true
        );

        NagSuppressions.addResourceSuppressions(
            this,
            [
                {
                    id: "AwsSolutions-IAM5",
                    reason: reason,
                    appliesTo: [
                        {
                            // https://github.com/cdklabs/cdk-nag#suppressing-a-rule
                            regex: "/^Resource::.*vamsExecuteModelOps/ServiceRole/.*/g",
                        },
                    ],
                },
            ],
            true
        );

        NagSuppressions.addResourceSuppressions(
            containerExecutionRole,
            [
                {
                    id: "AwsSolutions-IAM4",
                    reason: NAG_REASON_ECS_TASK_EXECUTION_MANAGED,
                },
                {
                    id: "AwsSolutions-IAM5",
                    reason: "ECS Containers require access to objects in the DataBucket",
                },
            ],
            true
        );

        NagSuppressions.addResourceSuppressions(
            containerJobRole,
            [
                {
                    id: "AwsSolutions-IAM4",
                    reason: NAG_REASON_ECS_TASK_EXECUTION_MANAGED,
                },
                {
                    id: "AwsSolutions-IAM5",
                    reason: "ECS Containers require access to objects in the DataBucket",
                },
            ],
            true
        );

        addRoleDefaultPolicySuppressionsByPath(
            Stack.of(this),
            `/${this.toString()}/ModelOpsProcessing-StateMachine/Role/DefaultPolicy/Resource`,
            [
                {
                    id: "AwsSolutions-IAM5",
                    reason: "PipelineProcessingStateMachine uses default policy that contains wildcard",
                    appliesTo: [
                        "Resource::*",
                        "Action::kms:GenerateDataKey*",
                        {
                            regex: "/^Resource::arn:<AWS::Partition>:batch:(?:[a-z0-9-]+|<AWS::Region>):(?:\\d{12}|<AWS::AccountId>):job-definition\\/\\*$/g",
                        },
                        {
                            regex: "/^Resource::<.*Function.*.Arn>:.*$/g",
                        },
                        {
                            regex: "/^Action::s3:.*$/g",
                        },
                    ],
                },
            ],
            true
        );

        NagSuppressions.addResourceSuppressionsByPath(
            Stack.of(this),
            `/${this.toString()}/openPipeline/ServiceRole/Resource`,
            [
                {
                    id: "AwsSolutions-IAM4",
                    reason: "openPipeline requires AWS Managed Policies, AWSLambdaBasicExecutionRole and AWSLambdaVPCAccessExecutionRole",
                    appliesTo: [
                        "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole",
                        "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole",
                    ],
                },
                {
                    id: "AwsSolutions-IAM5",
                    reason: "openPipeline uses default policy that contains wildcard",
                    appliesTo: ["Resource::*"],
                },
            ],
            true
        );

        NagSuppressions.addResourceSuppressionsByPath(
            Stack.of(this),
            `/${this.toString()}/constructPipeline/ServiceRole/Resource`,
            [
                {
                    id: "AwsSolutions-IAM4",
                    reason: "constructPipeline requires AWS Managed Policies, AWSLambdaBasicExecutionRole and AWSLambdaVPCAccessExecutionRole",
                    appliesTo: [
                        "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole",
                        "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole",
                    ],
                },
                {
                    id: "AwsSolutions-IAM5",
                    reason: "openPipeline uses default policy that contains wildcard",
                    appliesTo: ["Resource::*"],
                },
            ],
            true
        );

        addRoleDefaultPolicySuppressionsByPath(
            Stack.of(this),
            `/${this.toString()}/vamsExecuteModelOps/ServiceRole/DefaultPolicy/Resource`,
            [
                {
                    id: "AwsSolutions-IAM4",
                    reason: "vamsExecuteModelOps requires AWS Managed Policies, AWSLambdaBasicExecutionRole and AWSLambdaVPCAccessExecutionRole",
                    appliesTo: [
                        "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole",
                        "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole",
                    ],
                },
                {
                    id: "AwsSolutions-IAM5",
                    reason: "vamsExecuteModelOps uses default policy that contains wildcard",
                    appliesTo: ["Resource::*"],
                },
                {
                    id: "AwsSolutions-IAM5",
                    reason: "vamsExecuteModelOps uses default policy that contains wildcard",
                    appliesTo: [
                        "Action::kms:GenerateDataKey*",
                        {
                            regex: "/^Resource::<.*Function.*.Arn>:.*$/g",
                        },
                    ],
                },
            ],
            true
        );

        NagSuppressions.addResourceSuppressionsByPath(
            Stack.of(this),
            `/${this.toString()}/pipelineEnd/ServiceRole/Resource`,
            [
                {
                    id: "AwsSolutions-IAM4",
                    reason: "pipelineEnd requires AWS Managed Policies, AWSLambdaBasicExecutionRole and AWSLambdaVPCAccessExecutionRole",
                    appliesTo: [
                        "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole",
                        "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole",
                    ],
                },
                {
                    id: "AwsSolutions-IAM5",
                    reason: "pipelineEnd uses default policy that contains wildcard",
                    appliesTo: ["Resource::*"],
                },
            ],
            true
        );
    }
}
