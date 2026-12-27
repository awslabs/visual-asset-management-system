/* eslint-disable @typescript-eslint/no-unused-vars */
/*
 * Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { Construct } from "constructs";
import { storageResources } from "../../../../storage/storageBuilder-nestedStack";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import * as lambda from "aws-cdk-lib/aws-lambda";
import * as cdk from "aws-cdk-lib";
import { NestedStack } from "aws-cdk-lib";
import { CosmosCommonConstruct } from "./constructs/cosmosCommon-construct";
import { CosmosPredictConstruct } from "./constructs/cosmosPredict-construct";
import { CosmosTransferConstruct } from "./constructs/cosmosTransfer-construct";
import { CosmosReasonConstruct } from "./constructs/cosmosReason-construct";
import { CosmosCodeBuildConstruct } from "./constructs/cosmosCodeBuild-construct";
import { Cosmos3Construct } from "./constructs/cosmos3-construct";
import { FoundationFlowConstruct } from "./constructs/foundationFlow-construct";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as Config from "../../../../../../config/config";

export interface CosmosBuilderNestedStackProps extends cdk.StackProps {
    config: Config.Config;
    vpc: ec2.IVpc;
    pipelineSubnets: ec2.ISubnet[];
    pipelineSecurityGroups: ec2.ISecurityGroup[];
    storageResources: storageResources;
    lambdaCommonBaseLayer: LayerVersion;
    importGlobalPipelineWorkflowV2FunctionName: string;
}

/**
 * Default input properties
 */
const defaultProps: Partial<CosmosBuilderNestedStackProps> = {};

/**
 * CosmosBuilderNestedStack
 *
 * Common nested stack entry point for all NVIDIA Cosmos pipelines.
 * Creates shared resources (S3 model cache, EFS) via CosmosCommonConstruct,
 * then conditionally creates sub-constructs for each Cosmos model type.
 *
 * Current model types:
 * - Predict (Text2World, Video2World)
 * - Transfer (style/content transfer with control signals)
 * - Reason (Vision Language Model for video analysis)
 * - FoundationFlow scene flow (`modelsSceneFlow`): an NVIDIA Isaac research model, not a Cosmos
 *   model, hosted here because it shares the block's token, image build and model cache
 *
 * Future model types (will be added here):
 * - Tokenize
 */
export class CosmosBuilderNestedStack extends NestedStack {
    public pipelineText2World2Bv2VamsLambdaFunctionName?: string;
    public pipelineVideo2World2Bv2VamsLambdaFunctionName?: string;
    public pipelineText2World14Bv2VamsLambdaFunctionName?: string;
    public pipelineVideo2World14Bv2VamsLambdaFunctionName?: string;
    public pipelineTransfer2BVamsLambdaFunctionName?: string;
    public pipelineReason2BVamsLambdaFunctionName?: string;
    public pipelineReason8BVamsLambdaFunctionName?: string;
    public pipelineFoundationFlowV1VamsLambdaFunctionName?: string;
    public pipelineCosmos3Nano16BVamsLambdaFunctionName?: string;
    public pipelineCosmos3Super64BVamsLambdaFunctionName?: string;
    public pipelineCosmos3SuperText2Image64BVamsLambdaFunctionName?: string;
    public pipelineCosmos3SuperImage2Video64BVamsLambdaFunctionName?: string;

    constructor(parent: Construct, name: string, props: CosmosBuilderNestedStackProps) {
        super(parent, name);

        props = { ...defaultProps, ...props };

        // Create shared Cosmos resources (S3 model cache bucket, EFS filesystem)
        const cosmosCommon = new CosmosCommonConstruct(this, "CosmosCommon", {
            config: props.config,
            vpc: props.vpc,
            subnets: props.pipelineSubnets,
            securityGroups: props.pipelineSecurityGroups,
            storageResources: props.storageResources,
        });

        // Conditionally create CodeBuild construct for container image builds. Each Cosmos family
        // opts in independently: `useNvidiaCosmos.useCodeBuild` covers Predict/Transfer/Reason and
        // `useNvidiaCosmos3.useCodeBuild` covers Cosmos3 (omni). The construct is created when
        // EITHER opts in and builds only the repos of the families that did, so a family left on
        // the local Docker build never receives a CodeBuild-built image.
        const cosmosConfig = props.config.app.pipelines.useNvidiaCosmos;
        const cosmos3ConfigEarly = props.config.app.pipelines.useNvidiaCosmos3;
        const cosmosUseCodeBuild = cosmosConfig.useCodeBuild === true;
        const cosmos3UseCodeBuild = cosmos3ConfigEarly?.useCodeBuild === true;
        let codeBuildConstruct: CosmosCodeBuildConstruct | undefined;
        if (cosmosUseCodeBuild || cosmos3UseCodeBuild) {
            codeBuildConstruct = new CosmosCodeBuildConstruct(this, "CosmosCodeBuild", {
                config: props.config,
                modelCacheBucket: cosmosCommon.modelCacheBucket,
                vpc: props.vpc,
                pipelineSubnets: props.pipelineSubnets,
                pipelineSecurityGroups: props.pipelineSecurityGroups,
                buildCosmosRepos: cosmosUseCodeBuild,
                buildCosmos3Repos: cosmos3UseCodeBuild,
                kmsKey: props.storageResources.encryption.kmsKey,
            });
        }

        // Create Predict pipeline (conditional on useNvidiaCosmos.enabled and a Predict, Transfer or
        // Reason model). Every configuration that enabled one of those before FoundationFlow existed
        // keeps its Predict resources, so its template is unchanged. A block whose only model is
        // FoundationFlow gets none: no idle Predict compute environment, and no warm instances from
        // useWarmInstances.
        const predictModels = props.config.app.pipelines.useNvidiaCosmos.modelsPredict;
        const predictHostsAModel =
            !!predictModels?.text2world2B_v2?.enabled ||
            !!predictModels?.video2world2B_v2?.enabled ||
            !!predictModels?.text2world14B_v2?.enabled ||
            !!predictModels?.video2world14B_v2?.enabled ||
            !!props.config.app.pipelines.useNvidiaCosmos.modelsTransfer?.transfer2B?.enabled ||
            !!props.config.app.pipelines.useNvidiaCosmos.modelsReason?.reason2B?.enabled ||
            !!props.config.app.pipelines.useNvidiaCosmos.modelsReason?.reason8B?.enabled;
        if (props.config.app.pipelines.useNvidiaCosmos.enabled && predictHostsAModel) {
            const cosmosPredictConstruct = new CosmosPredictConstruct(
                this,
                "CosmosPredictPipeline",
                {
                    config: props.config,
                    storageResources: props.storageResources,
                    vpc: props.vpc,
                    pipelineSubnets: props.pipelineSubnets,
                    pipelineSecurityGroups: props.pipelineSecurityGroups,
                    lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
                    importGlobalPipelineWorkflowV2FunctionName:
                        props.importGlobalPipelineWorkflowV2FunctionName,
                    // Shared resources from common construct
                    modelCacheBucket: cosmosCommon.modelCacheBucket,
                    efsFileSystem: cosmosCommon.efsFileSystem,
                    efsSecurityGroup: cosmosCommon.efsSecurityGroup,
                    // CodeBuild-built image (optional)
                    ...(codeBuildConstruct?.predictV2Repo
                        ? {
                              codeBuildImageUri: codeBuildConstruct.predictV2Repo.imageUri,
                          }
                        : {}),
                }
            );

            this.pipelineText2World2Bv2VamsLambdaFunctionName =
                cosmosPredictConstruct.pipelineText2World2Bv2VamsLambdaFunctionName;
            this.pipelineVideo2World2Bv2VamsLambdaFunctionName =
                cosmosPredictConstruct.pipelineVideo2World2Bv2VamsLambdaFunctionName;
            this.pipelineText2World14Bv2VamsLambdaFunctionName =
                cosmosPredictConstruct.pipelineText2World14Bv2VamsLambdaFunctionName;
            this.pipelineVideo2World14Bv2VamsLambdaFunctionName =
                cosmosPredictConstruct.pipelineVideo2World14Bv2VamsLambdaFunctionName;
        }

        // Create Transfer pipeline (conditional on modelsTransfer being configured)
        const transferConfig = props.config.app.pipelines.useNvidiaCosmos.modelsTransfer;
        if (transferConfig?.transfer2B?.enabled) {
            const cosmosTransferConstruct = new CosmosTransferConstruct(
                this,
                "CosmosTransferPipeline",
                {
                    config: props.config,
                    storageResources: props.storageResources,
                    vpc: props.vpc,
                    pipelineSubnets: props.pipelineSubnets,
                    pipelineSecurityGroups: props.pipelineSecurityGroups,
                    lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
                    importGlobalPipelineWorkflowV2FunctionName:
                        props.importGlobalPipelineWorkflowV2FunctionName,
                    // Shared resources from common construct
                    modelCacheBucket: cosmosCommon.modelCacheBucket,
                    efsFileSystem: cosmosCommon.efsFileSystem,
                    efsSecurityGroup: cosmosCommon.efsSecurityGroup,
                    // CodeBuild-built image (optional)
                    ...(codeBuildConstruct?.transferRepo
                        ? {
                              codeBuildImageUri: codeBuildConstruct.transferRepo.imageUri,
                          }
                        : {}),
                }
            );

            this.pipelineTransfer2BVamsLambdaFunctionName =
                cosmosTransferConstruct.pipelineTransfer2BVamsLambdaFunctionName;
        }

        // Create Reason pipeline (conditional on modelsReason being configured)
        const reasonConfig = props.config.app.pipelines.useNvidiaCosmos.modelsReason;
        const anyReasonEnabled = reasonConfig?.reason2B?.enabled || reasonConfig?.reason8B?.enabled;

        if (anyReasonEnabled) {
            const cosmosReasonConstruct = new CosmosReasonConstruct(this, "CosmosReasonPipeline", {
                config: props.config,
                storageResources: props.storageResources,
                vpc: props.vpc,
                pipelineSubnets: props.pipelineSubnets,
                pipelineSecurityGroups: props.pipelineSecurityGroups,
                lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
                importGlobalPipelineWorkflowV2FunctionName:
                    props.importGlobalPipelineWorkflowV2FunctionName,
                // Shared resources from common construct
                modelCacheBucket: cosmosCommon.modelCacheBucket,
                efsFileSystem: cosmosCommon.efsFileSystem,
                efsSecurityGroup: cosmosCommon.efsSecurityGroup,
                // CodeBuild-built image (optional)
                ...(codeBuildConstruct?.reasonRepo
                    ? {
                          codeBuildImageUri: codeBuildConstruct.reasonRepo.imageUri,
                      }
                    : {}),
            });

            this.pipelineReason2BVamsLambdaFunctionName =
                cosmosReasonConstruct.pipelineReason2BVamsLambdaFunctionName;
            this.pipelineReason8BVamsLambdaFunctionName =
                cosmosReasonConstruct.pipelineReason8BVamsLambdaFunctionName;
        }

        // Create FoundationFlow scene-flow pipeline (conditional on useNvidiaCosmos.enabled and
        // modelsSceneFlow.foundationFlowV1)
        if (
            props.config.app.pipelines.useNvidiaCosmos.enabled &&
            props.config.app.pipelines.useNvidiaCosmos.modelsSceneFlow?.foundationFlowV1?.enabled
        ) {
            const foundationFlowConstruct = new FoundationFlowConstruct(
                this,
                "FoundationFlowPipeline",
                {
                    config: props.config,
                    storageResources: props.storageResources,
                    vpc: props.vpc,
                    pipelineSubnets: props.pipelineSubnets,
                    pipelineSecurityGroups: props.pipelineSecurityGroups,
                    lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
                    importGlobalPipelineWorkflowV2FunctionName:
                        props.importGlobalPipelineWorkflowV2FunctionName,
                    modelCacheBucket: cosmosCommon.modelCacheBucket,
                    efsFileSystem: cosmosCommon.efsFileSystem,
                    efsSecurityGroup: cosmosCommon.efsSecurityGroup,
                    ...(codeBuildConstruct?.foundationFlowRepo
                        ? { codeBuildImageUri: codeBuildConstruct.foundationFlowRepo.imageUri }
                        : {}),
                }
            );

            this.pipelineFoundationFlowV1VamsLambdaFunctionName =
                foundationFlowConstruct.pipelineFoundationFlowV1VamsLambdaFunctionName;
        }

        // Create Cosmos 3 (omni) pipeline (conditional on useNvidiaCosmos3)
        const cosmos3Config = props.config.app.pipelines.useNvidiaCosmos3;
        const anyCosmos3Enabled =
            cosmos3Config?.enabled &&
            (cosmos3Config.modelsOmni?.nano16B?.enabled ||
                cosmos3Config.modelsOmni?.super64B?.enabled ||
                cosmos3Config.modelsOmni?.superText2Image64B?.enabled ||
                cosmos3Config.modelsOmni?.superImage2Video64B?.enabled);

        if (anyCosmos3Enabled) {
            const cosmos3Construct = new Cosmos3Construct(this, "Cosmos3Pipeline", {
                config: props.config,
                storageResources: props.storageResources,
                vpc: props.vpc,
                pipelineSubnets: props.pipelineSubnets,
                pipelineSecurityGroups: props.pipelineSecurityGroups,
                lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
                importGlobalPipelineWorkflowV2FunctionName:
                    props.importGlobalPipelineWorkflowV2FunctionName,
                modelCacheBucket: cosmosCommon.modelCacheBucket,
                efsFileSystem: cosmosCommon.efsFileSystem,
                efsSecurityGroup: cosmosCommon.efsSecurityGroup,
                ...(codeBuildConstruct?.cosmos3Repo
                    ? { codeBuildImageUri: codeBuildConstruct.cosmos3Repo.imageUri }
                    : {}),
            });

            this.pipelineCosmos3Nano16BVamsLambdaFunctionName =
                cosmos3Construct.pipelineCosmos3Nano16BVamsLambdaFunctionName;
            this.pipelineCosmos3Super64BVamsLambdaFunctionName =
                cosmos3Construct.pipelineCosmos3Super64BVamsLambdaFunctionName;
            this.pipelineCosmos3SuperText2Image64BVamsLambdaFunctionName =
                cosmos3Construct.pipelineCosmos3SuperText2Image64BVamsLambdaFunctionName;
            this.pipelineCosmos3SuperImage2Video64BVamsLambdaFunctionName =
                cosmos3Construct.pipelineCosmos3SuperImage2Video64BVamsLambdaFunctionName;
        }

        // Future: other Cosmos model types would be added here
        // if (props.config.app.pipelines.useCosmosTokenize.enabled) { ... }
    }
}
