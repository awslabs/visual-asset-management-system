/* eslint-disable @typescript-eslint/no-unused-vars */
/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { Construct } from "constructs";
import { storageResources } from "../storage/storageBuilder-nestedStack";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import * as cdk from "aws-cdk-lib";
import { Stack, NestedStack } from "aws-cdk-lib";
import { SecurityGroupGatewayPipelineConstruct } from "./constructs/securitygroup-gateway-pipeline-construct";
import { PcPotreeViewerBuilderNestedStack } from "./preview/pcPotreeViewer/pcPotreeViewerBuilder-nestedStack";
import { SplatToolboxBuilderNestedStack } from "./3dRecon/splatToolbox/splatToolboxBuilder-nestedStack";
import { SystemGenAiMetadataNestedStack } from "./system/genAiMetadata/systemGenAiMetadataBuilder-nestedStack";
import { RapidPipelineNestedStack } from "./multi/rapidPipeline/rapidPipeline-nestedStack";
import { RapidPipelineEKSNestedStack } from "./multi/rapidPipelineEKS/rapidPipelineEKS-nestedStack";
import { Conversion3dBasicNestedStack } from "./conversion/3dBasic/conversion3dBasicBuilder-nestedStack";
import { CoordinateTransformBuilderNestedStack } from "./conversion/coordinateTransform/coordinateTransformBuilder-nestedStack";
import { CogConvertBuilderNestedStack } from "./conversion/cogConvert/cogConvertBuilder-nestedStack";
import { ZipArchiveBuilderNestedStack } from "./utility/zipArchive/zipArchiveBuilder-nestedStack";
import { VideoSopBomBuilderNestedStack } from "./genAi/videoSopBom/videoSopBomBuilder-nestedStack";
import { CadStepAgentBuilderNestedStack } from "./genAi/cadStepAgent/cadStepAgentBuilder-nestedStack";
import { ModelOpsNestedStack } from "./multi/modelOps/modelOps-nestedStack";
import { IsaacLabTrainingBuilderNestedStack } from "./simulation/isaacLabTraining/isaacLabTrainingBuilder-nestedStack";
import { Preview3dThumbnailBuilderNestedStack } from "./preview/3dThumbnail/preview3dThumbnailBuilder-nestedStack";
import { CosmosBuilderNestedStack } from "./genAi/nvidia/cosmos/cosmosBuilder-nestedStack";
import { Gr00tBuilderNestedStack } from "./genAi/nvidia/gr00t/gr00tBuilder-nestedStack";
import { FoundationFlowBuilderNestedStack } from "./genAi/nvidia/foundationflow/foundationFlowBuilder-nestedStack";
import { ImageTo3dBuilderNestedStack } from "./genAi/imageTo3d/imageTo3dBuilder-nestedStack";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as Config from "../../../config/config";
import * as lambda from "aws-cdk-lib/aws-lambda";
import { LAMBDA_NODE_RUNTIME } from "../../../config/config";
import * as kms from "aws-cdk-lib/aws-kms";
import { NagSuppressions } from "cdk-nag";
import { suppressCdkNagLambda } from "../../helper/security";

export interface PipelineBuilderNestedStackProps extends cdk.StackProps {
    config: Config.Config;
    vpc: ec2.IVpc;
    privateSubnets: ec2.ISubnet[];
    isolatedSubnets: ec2.ISubnet[];
    vpceSecurityGroup: ec2.ISecurityGroup;
    storageResources: storageResources;
    lambdaCommonBaseLayer: LayerVersion;
    // vamsSchema import CR lambda name (ApiBuilder2). Threaded to each pipeline stack that
    // registers a built-in via a VamsSchemaRegistration construct.
    importGlobalPipelineWorkflowV2FunctionName: string;
}

/**
 * Default input properties
 */
const defaultProps: Partial<PipelineBuilderNestedStackProps> = {};

export class PipelineBuilderNestedStack extends NestedStack {
    public pipelineVamsLambdaFunctionNames: string[] = [];

    constructor(parent: Construct, name: string, props: PipelineBuilderNestedStackProps) {
        super(parent, name);

        props = { ...defaultProps, ...props };

        const pipelineNetwork = new SecurityGroupGatewayPipelineConstruct(this, "PipelineNetwork", {
            ...props,
            config: props.config,
            vpc: props.vpc,
            vpceSecurityGroup: props.vpceSecurityGroup,
            privateSubnets: props.privateSubnets,
            isolatedSubnets: props.isolatedSubnets,
        });

        ////Non-VPC Required Pipelines
        //Note: May still use VPC if config set to put lambdas into VPC
        if (props.config.app.pipelines.useConversion3dBasic.enabled) {
            const conversion3dBasicPipelineNestedStack = new Conversion3dBasicNestedStack(
                this,
                "Conversion3dBasicNestedStack",
                {
                    ...props,
                    config: props.config,
                    storageResources: props.storageResources,
                    vpc: props.vpc,
                    pipelineSubnets: pipelineNetwork.isolatedSubnets.pipeline,
                    pipelineSecurityGroups: [pipelineNetwork.securityGroups.pipeline],
                    lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
                    importGlobalPipelineWorkflowV2FunctionName:
                        props.importGlobalPipelineWorkflowV2FunctionName,
                }
            );

            //Add function name to array for stack output
            this.pipelineVamsLambdaFunctionNames.push(
                conversion3dBasicPipelineNestedStack.pipelineVamsLambdaFunctionName
            );
        }

        if (props.config.app.pipelines.useSplatToolbox.enabled) {
            const splatToolboxPipelineNestedStack = new SplatToolboxBuilderNestedStack(
                this,
                "SplatToolboxBuilderNestedStack",
                {
                    ...props,
                    config: props.config,
                    storageResources: props.storageResources,
                    vpc: props.vpc,
                    pipelineSubnets: pipelineNetwork.privateSubnets.pipeline,
                    pipelineSecurityGroups: [pipelineNetwork.securityGroups.pipeline],
                    lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
                    importGlobalPipelineWorkflowV2FunctionName:
                        props.importGlobalPipelineWorkflowV2FunctionName,
                }
            );
            //Add function name to array for stack output
            this.pipelineVamsLambdaFunctionNames.push(
                splatToolboxPipelineNestedStack.pipelineVamsLambdaFunctionName
            );
        }

        if (
            props.config.app.pipelines.useNvidiaCosmos.enabled ||
            props.config.app.pipelines.useNvidiaCosmos3.enabled
        ) {
            const cosmosBuilderNestedStack = new CosmosBuilderNestedStack(
                this,
                "CosmosBuilderNestedStack",
                {
                    ...props,
                    config: props.config,
                    storageResources: props.storageResources,
                    vpc: props.vpc,
                    pipelineSubnets: pipelineNetwork.privateSubnets.pipeline,
                    pipelineSecurityGroups: [pipelineNetwork.securityGroups.pipeline],
                    lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
                    importGlobalPipelineWorkflowV2FunctionName:
                        props.importGlobalPipelineWorkflowV2FunctionName,
                }
            );

            if (
                props.config.app.pipelines.useNvidiaCosmos.modelsPredict.text2world2B_v2?.enabled &&
                cosmosBuilderNestedStack.pipelineText2World2Bv2VamsLambdaFunctionName
            ) {
                this.pipelineVamsLambdaFunctionNames.push(
                    cosmosBuilderNestedStack.pipelineText2World2Bv2VamsLambdaFunctionName
                );
            }
            if (
                props.config.app.pipelines.useNvidiaCosmos.modelsPredict.video2world2B_v2
                    ?.enabled &&
                cosmosBuilderNestedStack.pipelineVideo2World2Bv2VamsLambdaFunctionName
            ) {
                this.pipelineVamsLambdaFunctionNames.push(
                    cosmosBuilderNestedStack.pipelineVideo2World2Bv2VamsLambdaFunctionName
                );
            }
            if (
                props.config.app.pipelines.useNvidiaCosmos.modelsPredict.text2world14B_v2
                    ?.enabled &&
                cosmosBuilderNestedStack.pipelineText2World14Bv2VamsLambdaFunctionName
            ) {
                this.pipelineVamsLambdaFunctionNames.push(
                    cosmosBuilderNestedStack.pipelineText2World14Bv2VamsLambdaFunctionName
                );
            }
            if (
                props.config.app.pipelines.useNvidiaCosmos.modelsPredict.video2world14B_v2
                    ?.enabled &&
                cosmosBuilderNestedStack.pipelineVideo2World14Bv2VamsLambdaFunctionName
            ) {
                this.pipelineVamsLambdaFunctionNames.push(
                    cosmosBuilderNestedStack.pipelineVideo2World14Bv2VamsLambdaFunctionName
                );
            }
            if (
                props.config.app.pipelines.useNvidiaCosmos.modelsTransfer?.transfer2B?.enabled &&
                cosmosBuilderNestedStack.pipelineTransfer2BVamsLambdaFunctionName
            ) {
                this.pipelineVamsLambdaFunctionNames.push(
                    cosmosBuilderNestedStack.pipelineTransfer2BVamsLambdaFunctionName
                );
            }
            if (
                props.config.app.pipelines.useNvidiaCosmos.modelsReason?.reason2B?.enabled &&
                cosmosBuilderNestedStack.pipelineReason2BVamsLambdaFunctionName
            ) {
                this.pipelineVamsLambdaFunctionNames.push(
                    cosmosBuilderNestedStack.pipelineReason2BVamsLambdaFunctionName
                );
            }
            if (
                props.config.app.pipelines.useNvidiaCosmos.modelsReason?.reason8B?.enabled &&
                cosmosBuilderNestedStack.pipelineReason8BVamsLambdaFunctionName
            ) {
                this.pipelineVamsLambdaFunctionNames.push(
                    cosmosBuilderNestedStack.pipelineReason8BVamsLambdaFunctionName
                );
            }
            if (
                props.config.app.pipelines.useNvidiaCosmos3.modelsOmni?.nano16B?.enabled &&
                cosmosBuilderNestedStack.pipelineCosmos3Nano16BVamsLambdaFunctionName
            ) {
                this.pipelineVamsLambdaFunctionNames.push(
                    cosmosBuilderNestedStack.pipelineCosmos3Nano16BVamsLambdaFunctionName
                );
            }
            if (
                props.config.app.pipelines.useNvidiaCosmos3.modelsOmni?.super64B?.enabled &&
                cosmosBuilderNestedStack.pipelineCosmos3Super64BVamsLambdaFunctionName
            ) {
                this.pipelineVamsLambdaFunctionNames.push(
                    cosmosBuilderNestedStack.pipelineCosmos3Super64BVamsLambdaFunctionName
                );
            }
            if (
                props.config.app.pipelines.useNvidiaCosmos3.modelsOmni?.superText2Image64B
                    ?.enabled &&
                cosmosBuilderNestedStack.pipelineCosmos3SuperText2Image64BVamsLambdaFunctionName
            ) {
                this.pipelineVamsLambdaFunctionNames.push(
                    cosmosBuilderNestedStack.pipelineCosmos3SuperText2Image64BVamsLambdaFunctionName
                );
            }
            if (
                props.config.app.pipelines.useNvidiaCosmos3.modelsOmni?.superImage2Video64B
                    ?.enabled &&
                cosmosBuilderNestedStack.pipelineCosmos3SuperImage2Video64BVamsLambdaFunctionName
            ) {
                this.pipelineVamsLambdaFunctionNames.push(
                    cosmosBuilderNestedStack.pipelineCosmos3SuperImage2Video64BVamsLambdaFunctionName
                );
            }
            for (const name of [
                cosmosBuilderNestedStack.pipelineCosmos3Edge4BVamsLambdaFunctionName,
                cosmosBuilderNestedStack.pipelineCosmos3EdgeReason4BVamsLambdaFunctionName,
                cosmosBuilderNestedStack.pipelineCosmos3NanoReason16BVamsLambdaFunctionName,
            ]) {
                if (name) {
                    this.pipelineVamsLambdaFunctionNames.push(name);
                }
            }
        }

        if (props.config.app.pipelines.useNvidiaGr00t.enabled) {
            const gr00tBuilderNestedStack = new Gr00tBuilderNestedStack(
                this,
                "Gr00tBuilderNestedStack",
                {
                    ...props,
                    config: props.config,
                    storageResources: props.storageResources,
                    vpc: props.vpc,
                    pipelineSubnets: pipelineNetwork.privateSubnets.pipeline,
                    pipelineSecurityGroups: [pipelineNetwork.securityGroups.pipeline],
                    lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
                    importGlobalPipelineWorkflowV2FunctionName:
                        props.importGlobalPipelineWorkflowV2FunctionName,
                }
            );

            if (
                props.config.app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B?.enabled &&
                gr00tBuilderNestedStack.pipelineGr00tFinetuneN17VamsLambdaFunctionName
            ) {
                this.pipelineVamsLambdaFunctionNames.push(
                    gr00tBuilderNestedStack.pipelineGr00tFinetuneN17VamsLambdaFunctionName
                );
            }
        }

        // NVIDIA FoundationFlow scene flow: its own nested stack, independent of the Cosmos one. It
        // references only this stack's pipeline network and the storage resources, which the core stack
        // orders before this one, so it depends on no sibling stack.
        if (props.config.app.pipelines.useNvidiaFoundationFlow?.enabled) {
            const foundationFlowBuilderNestedStack = new FoundationFlowBuilderNestedStack(
                this,
                "FoundationFlowBuilderNestedStack",
                {
                    ...props,
                    config: props.config,
                    storageResources: props.storageResources,
                    vpc: props.vpc,
                    // GPU compute needs NAT egress for the checkpoint download from Hugging Face
                    pipelineSubnets: pipelineNetwork.privateSubnets.pipeline,
                    pipelineSecurityGroups: [pipelineNetwork.securityGroups.pipeline],
                    lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
                    importGlobalPipelineWorkflowV2FunctionName:
                        props.importGlobalPipelineWorkflowV2FunctionName,
                }
            );

            //Add function name to array for stack output
            this.pipelineVamsLambdaFunctionNames.push(
                foundationFlowBuilderNestedStack.pipelineVamsLambdaFunctionName
            );
        }

        if (props.config.app.pipelines.useImageTo3d?.enabled) {
            const imageTo3dBuilderNestedStack = new ImageTo3dBuilderNestedStack(
                this,
                "ImageTo3dBuilderNestedStack",
                {
                    ...props,
                    config: props.config,
                    storageResources: props.storageResources,
                    vpc: props.vpc,
                    //GPU compute needs NAT egress for model weight downloads
                    pipelineSubnets: pipelineNetwork.privateSubnets.pipeline,
                    pipelineSecurityGroups: [pipelineNetwork.securityGroups.pipeline],
                    lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
                    importGlobalPipelineWorkflowV2FunctionName:
                        props.importGlobalPipelineWorkflowV2FunctionName,
                }
            );

            //Add function name to array for stack output
            this.pipelineVamsLambdaFunctionNames.push(
                imageTo3dBuilderNestedStack.pipelineVamsLambdaFunctionName
            );
        }

        if (props.config.app.pipelines.useSystemGenAiMetadata.enabled) {
            const systemGenAiMetadataNestedStack = new SystemGenAiMetadataNestedStack(
                this,
                "SystemGenAiMetadataNestedStack",
                {
                    ...props,
                    config: props.config,
                    storageResources: props.storageResources,
                    vpc: props.vpc,
                    pipelineSubnets: pipelineNetwork.isolatedSubnets.pipeline,
                    pipelineSecurityGroups: [pipelineNetwork.securityGroups.pipeline],
                    lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
                    importGlobalPipelineWorkflowV2FunctionName:
                        props.importGlobalPipelineWorkflowV2FunctionName,
                }
            );

            //Add function name to array for stack output
            this.pipelineVamsLambdaFunctionNames.push(
                systemGenAiMetadataNestedStack.pipelineVamsLambdaFunctionName
            );
        }

        ////VPC-Required Pipelines
        if (
            props.config.app.pipelines.usePreviewPcPotreeViewer.enabled ||
            props.config.app.pipelines.usePreview3dThumbnail.enabled ||
            props.config.app.pipelines.useMediaPreviews?.enabled ||
            props.config.app.pipelines.useConversionCoordinateTransform?.enabled ||
            props.config.app.pipelines.useCogConversion?.enabled ||
            props.config.app.pipelines.useGenAiVideoSopBom?.enabled ||
            props.config.app.pipelines.useGenAiCadStepAgent?.enabled ||
            props.config.app.pipelines.useRapidPipeline.useEcs.enabled ||
            props.config.app.pipelines.useRapidPipeline.useEks.enabled ||
            props.config.app.pipelines.useModelOps.enabled ||
            props.config.app.pipelines.useIsaacLabTraining.enabled ||
            props.config.app.pipelines.useZipDownloads.enabled
        ) {
            //Create nested stack for each turned on pipeline
            if (props.config.app.pipelines.usePreviewPcPotreeViewer.enabled) {
                const previewPcPotreeViewerPipelineNestedStack =
                    new PcPotreeViewerBuilderNestedStack(this, "PcPotreeViewerBuilderNestedStack", {
                        ...props,
                        config: props.config,
                        storageResources: props.storageResources,
                        lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
                        vpc: props.vpc,
                        pipelineSubnets: pipelineNetwork.isolatedSubnets.pipeline,
                        pipelineSecurityGroups: [pipelineNetwork.securityGroups.pipeline],
                        importGlobalPipelineWorkflowV2FunctionName:
                            props.importGlobalPipelineWorkflowV2FunctionName,
                    });

                //Add function name to array for stack output
                this.pipelineVamsLambdaFunctionNames.push(
                    previewPcPotreeViewerPipelineNestedStack.pipelineVamsLambdaFunctionName
                );
            }

            if (props.config.app.pipelines.useConversionCoordinateTransform.enabled) {
                const coordinateTransformPipelineNestedStack =
                    new CoordinateTransformBuilderNestedStack(
                        this,
                        "CoordinateTransformBuilderNestedStack",
                        {
                            ...props,
                            config: props.config,
                            vpc: props.vpc,
                            pipelineSubnets: pipelineNetwork.isolatedSubnets.pipeline,
                            pipelineSecurityGroups: [pipelineNetwork.securityGroups.pipeline],
                            lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
                            assetAuxiliaryBucket: props.storageResources.s3.assetAuxiliaryBucket,
                            kmsKey: props.storageResources.encryption.kmsKey,
                            importGlobalPipelineWorkflowV2FunctionName:
                                props.importGlobalPipelineWorkflowV2FunctionName,
                        }
                    );

                this.pipelineVamsLambdaFunctionNames.push(
                    coordinateTransformPipelineNestedStack.pipelineVamsLambdaFunctionName
                );
            }

            if (props.config.app.pipelines.useCogConversion?.enabled) {
                const cogConvertPipelineNestedStack = new CogConvertBuilderNestedStack(
                    this,
                    "CogConvertBuilderNestedStack",
                    {
                        ...props,
                        config: props.config,
                        vpc: props.vpc,
                        pipelineSubnets: pipelineNetwork.isolatedSubnets.pipeline,
                        pipelineSecurityGroups: [pipelineNetwork.securityGroups.pipeline],
                        lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
                        assetAuxiliaryBucket: props.storageResources.s3.assetAuxiliaryBucket,
                        storageResources: props.storageResources,
                        kmsKey: props.storageResources.encryption.kmsKey,
                        importGlobalPipelineWorkflowV2FunctionName:
                            props.importGlobalPipelineWorkflowV2FunctionName,
                    }
                );

                this.pipelineVamsLambdaFunctionNames.push(
                    cogConvertPipelineNestedStack.pipelineVamsLambdaFunctionName
                );
            }

            // Download as Zip: the zipArchive system pipeline. It registers itself (isSystem, fixed ids
            // GLOBAL/utility-zip-archive), so its execute function is not listed for manual registration.
            if (props.config.app.pipelines.useZipDownloads.enabled) {
                new ZipArchiveBuilderNestedStack(this, "ZipArchiveBuilderNestedStack", {
                    ...props,
                    config: props.config,
                    vpc: props.vpc,
                    pipelineSubnets: pipelineNetwork.isolatedSubnets.pipeline,
                    pipelineSecurityGroups: [pipelineNetwork.securityGroups.pipeline],
                    lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
                    assetAuxiliaryBucket: props.storageResources.s3.assetAuxiliaryBucket,
                    kmsKey: props.storageResources.encryption.kmsKey,
                    importGlobalPipelineWorkflowV2FunctionName:
                        props.importGlobalPipelineWorkflowV2FunctionName,
                });
            }

            if (props.config.app.pipelines.useGenAiVideoSopBom?.enabled) {
                const videoSopBomPipelineNestedStack = new VideoSopBomBuilderNestedStack(
                    this,
                    "VideoSopBomBuilderNestedStack",
                    {
                        ...props,
                        config: props.config,
                        vpc: props.vpc,
                        pipelineSubnets: pipelineNetwork.isolatedSubnets.pipeline,
                        pipelineSecurityGroups: [pipelineNetwork.securityGroups.pipeline],
                        lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
                        assetAuxiliaryBucket: props.storageResources.s3.assetAuxiliaryBucket,
                        kmsKey: props.storageResources.encryption.kmsKey,
                        importGlobalPipelineWorkflowV2FunctionName:
                            props.importGlobalPipelineWorkflowV2FunctionName,
                    }
                );

                this.pipelineVamsLambdaFunctionNames.push(
                    videoSopBomPipelineNestedStack.pipelineVamsLambdaFunctionName
                );
            }

            if (props.config.app.pipelines.useGenAiCadStepAgent.enabled) {
                // The Fargate runtime runs the agent container in the private subnets so its research
                // tools have NAT egress; the AgentCore runtime reaches the internet through the service
                // (PUBLIC network mode), so only its Lambdas sit in the isolated pipeline subnets.
                const cadStepAgentRuntime = props.config.app.pipelines.useGenAiCadStepAgent.runtime;
                const cadStepAgentPipelineNestedStack = new CadStepAgentBuilderNestedStack(
                    this,
                    "CadStepAgentBuilderNestedStack",
                    {
                        ...props,
                        config: props.config,
                        vpc: props.vpc,
                        pipelineSubnets:
                            cadStepAgentRuntime === "fargate"
                                ? pipelineNetwork.privateSubnets.pipeline
                                : pipelineNetwork.isolatedSubnets.pipeline,
                        pipelineSecurityGroups: [pipelineNetwork.securityGroups.pipeline],
                        lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
                        assetAuxiliaryBucket: props.storageResources.s3.assetAuxiliaryBucket,
                        kmsKey: props.storageResources.encryption.kmsKey,
                        importGlobalPipelineWorkflowV2FunctionName:
                            props.importGlobalPipelineWorkflowV2FunctionName,
                    }
                );

                this.pipelineVamsLambdaFunctionNames.push(
                    cadStepAgentPipelineNestedStack.pipelineVamsLambdaFunctionName
                );
            }

            // One deployment (container, Batch queue, state machine) serves the 3D and the media
            // workflows; either flag deploys it and each registers its own workflow.
            if (
                props.config.app.pipelines.usePreview3dThumbnail.enabled ||
                props.config.app.pipelines.useMediaPreviews?.enabled
            ) {
                const preview3dThumbnailPipelineNestedStack =
                    new Preview3dThumbnailBuilderNestedStack(
                        this,
                        "Preview3dThumbnailBuilderNestedStack",
                        {
                            ...props,
                            config: props.config,
                            storageResources: props.storageResources,
                            lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
                            vpc: props.vpc,
                            pipelineSubnets: pipelineNetwork.isolatedSubnets.pipeline,
                            pipelineSecurityGroups: [pipelineNetwork.securityGroups.pipeline],
                            importGlobalPipelineWorkflowV2FunctionName:
                                props.importGlobalPipelineWorkflowV2FunctionName,
                        }
                    );

                //Add function name to array for stack output
                this.pipelineVamsLambdaFunctionNames.push(
                    preview3dThumbnailPipelineNestedStack.pipelineVamsLambdaFunctionName
                );
            }

            if (props.config.app.pipelines.useModelOps.enabled) {
                const modelOpsNestedStack = new ModelOpsNestedStack(this, "ModelOpsNestedStack", {
                    ...props,
                    config: props.config,
                    storageResources: props.storageResources,
                    lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
                    vpc: props.vpc,
                    pipelineSubnetsPrivate: pipelineNetwork.privateSubnets.pipeline,
                    pipelineSubnetsIsolated: pipelineNetwork.isolatedSubnets.pipeline,
                    pipelineSecurityGroups: [pipelineNetwork.securityGroups.pipeline],
                    importGlobalPipelineWorkflowV2FunctionName:
                        props.importGlobalPipelineWorkflowV2FunctionName,
                });
                //Add function name to array for stack output
                this.pipelineVamsLambdaFunctionNames.push(
                    modelOpsNestedStack.pipelineVamsLambdaFunctionName
                );
            }

            if (props.config.app.pipelines.useRapidPipeline.useEcs.enabled) {
                const rapidPipelineNestedStack = new RapidPipelineNestedStack(
                    this,
                    "RapidPipelineNestedStack",
                    {
                        ...props,
                        config: props.config,
                        storageResources: props.storageResources,
                        lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
                        vpc: props.vpc,
                        pipelineSubnetsPrivate: pipelineNetwork.privateSubnets.pipeline,
                        pipelineSubnetsIsolated: pipelineNetwork.isolatedSubnets.pipeline,
                        pipelineSecurityGroups: [pipelineNetwork.securityGroups.pipeline],
                        importGlobalPipelineWorkflowV2FunctionName:
                            props.importGlobalPipelineWorkflowV2FunctionName,
                    }
                );
                //Add function name to array for stack output
                this.pipelineVamsLambdaFunctionNames.push(
                    rapidPipelineNestedStack.pipelineVamsLambdaFunctionName
                );
            }

            if (props.config.app.pipelines.useRapidPipeline.useEks.enabled) {
                const rapidPipelineEKSNestedStack = new RapidPipelineEKSNestedStack(
                    this,
                    "RapidPipelineEKSNestedStack",
                    {
                        config: props.config,
                        storageResources: props.storageResources,
                        lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
                        vpc: props.vpc,
                        pipelineSubnetsPrivate: pipelineNetwork.privateSubnets.pipeline,
                        pipelineSubnetsIsolated: pipelineNetwork.isolatedSubnets.pipeline,
                        pipelineSecurityGroups: [pipelineNetwork.securityGroups.pipeline],
                        importGlobalPipelineWorkflowV2FunctionName:
                            props.importGlobalPipelineWorkflowV2FunctionName,
                    }
                );
                //Add function name to array for stack output
                this.pipelineVamsLambdaFunctionNames.push(
                    rapidPipelineEKSNestedStack.pipelineVamsLambdaFunctionName
                );
            }

            if (props.config.app.pipelines.useIsaacLabTraining.enabled) {
                const isaacLabTrainingNestedStack = new IsaacLabTrainingBuilderNestedStack(
                    this,
                    "IsaacLabTrainingNestedStack",
                    {
                        ...props,
                        config: props.config,
                        storageResources: props.storageResources,
                        lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
                        vpc: props.vpc,
                        // Use private subnets for compute - requires NAT Gateway for
                        // internet access to download assets from Omniverse content server
                        pipelineSubnets: pipelineNetwork.privateSubnets.pipeline,
                        // Use isolated subnets for EFS - no internet access needed
                        pipelineSubnetsIsolated: pipelineNetwork.isolatedSubnets.pipeline,
                        pipelineSecurityGroups: [pipelineNetwork.securityGroups.pipeline],
                        importGlobalPipelineWorkflowV2FunctionName:
                            props.importGlobalPipelineWorkflowV2FunctionName,
                    }
                );
                //Add function name to array for stack output
                this.pipelineVamsLambdaFunctionNames.push(
                    isaacLabTrainingNestedStack.pipelineVamsLambdaFunctionName
                );
            }
        }

        ////////////////////////////////////////////////////////////////////////////////////
        ///Create empty lambda with no permissions in case the nested stack has no
        // other components or pipelines enables (otherwise synth will error)
        const lambdaFn = new lambda.Function(this, "PipelineNestedStackEmptyLambda", {
            runtime: LAMBDA_NODE_RUNTIME,
            handler: "index.handler",
            code: lambda.Code.fromInline(
                `
                exports.handler = async function(event, context) {
                    return {
                        headers: {
                            'Content-Type': 'application/json'
                        },
                        statusCode: 400,
                        body: '',
                    };
                };
            `
            ),
            vpc:
                props.config.app.useGlobalVpc.enabled &&
                props.config.app.useGlobalVpc.useForAllLambdas
                    ? props.vpc
                    : undefined, //Use VPC when flagged to use for all lambdas
            vpcSubnets:
                props.config.app.useGlobalVpc.enabled &&
                props.config.app.useGlobalVpc.useForAllLambdas
                    ? { subnets: props.isolatedSubnets }
                    : undefined,
            securityGroups:
                props.config.app.useGlobalVpc.enabled &&
                props.config.app.useGlobalVpc.useForAllLambdas
                    ? [pipelineNetwork.securityGroups.pipeline]
                    : undefined,
            timeout: cdk.Duration.seconds(1),
        });

        suppressCdkNagLambda(lambdaFn);
    }
}
