/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { Construct } from "constructs";
import { storageResources } from "../../../../storage/storageBuilder-nestedStack";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import * as cdk from "aws-cdk-lib";
import { NestedStack } from "aws-cdk-lib";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import { FoundationFlowCommonConstruct } from "./constructs/foundationFlowCommon-construct";
import { FoundationFlowCodeBuildConstruct } from "./constructs/foundationFlowCodeBuild-construct";
import { FoundationFlowConstruct } from "./constructs/foundationFlow-construct";
import * as Config from "../../../../../../config/config";

export interface FoundationFlowBuilderNestedStackProps extends cdk.StackProps {
    config: Config.Config;
    vpc: ec2.IVpc;
    pipelineSubnets: ec2.ISubnet[];
    pipelineSecurityGroups: ec2.ISecurityGroup[];
    storageResources: storageResources;
    lambdaCommonBaseLayer: LayerVersion;
    importGlobalPipelineWorkflowV2FunctionName: string;
}

/**
 * FoundationFlowBuilderNestedStack
 *
 * Nested stack of the NVIDIA FoundationFlow scene-flow pipeline (`app.pipelines.useNvidiaFoundationFlow`),
 * an NVIDIA Isaac research model. It owns every resource the pipeline uses: the model cache (S3 bucket and
 * EFS file system, FoundationFlowCommonConstruct), the CodeBuild image build when `useCodeBuild` is on,
 * and the pipeline itself (FoundationFlowConstruct). It shares nothing with the NVIDIA Cosmos nested stack,
 * so either deploys without the other.
 */
export class FoundationFlowBuilderNestedStack extends NestedStack {
    public pipelineVamsLambdaFunctionName = "";

    constructor(parent: Construct, name: string, props: FoundationFlowBuilderNestedStackProps) {
        super(parent, name);

        const foundationFlowConfig = props.config.app.pipelines.useNvidiaFoundationFlow;

        const foundationFlowCommon = new FoundationFlowCommonConstruct(
            this,
            "FoundationFlowCommon",
            {
                config: props.config,
                vpc: props.vpc,
                subnets: props.pipelineSubnets,
                securityGroups: props.pipelineSecurityGroups,
                storageResources: props.storageResources,
            }
        );

        let codeBuildConstruct: FoundationFlowCodeBuildConstruct | undefined;
        if (foundationFlowConfig.useCodeBuild === true) {
            codeBuildConstruct = new FoundationFlowCodeBuildConstruct(
                this,
                "FoundationFlowCodeBuild",
                {
                    config: props.config,
                    vpc: props.vpc,
                    pipelineSubnets: props.pipelineSubnets,
                    pipelineSecurityGroups: props.pipelineSecurityGroups,
                    kmsKey: props.storageResources.encryption.kmsKey,
                }
            );
        }

        const foundationFlow = new FoundationFlowConstruct(this, "FoundationFlowPipeline", {
            config: props.config,
            storageResources: props.storageResources,
            vpc: props.vpc,
            pipelineSubnets: props.pipelineSubnets,
            pipelineSecurityGroups: props.pipelineSecurityGroups,
            lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
            importGlobalPipelineWorkflowV2FunctionName:
                props.importGlobalPipelineWorkflowV2FunctionName,
            modelCacheBucket: foundationFlowCommon.modelCacheBucket,
            efsFileSystem: foundationFlowCommon.efsFileSystem,
            efsSecurityGroup: foundationFlowCommon.efsSecurityGroup,
            ...(codeBuildConstruct ? { codeBuildImageUri: codeBuildConstruct.imageUri } : {}),
        });

        this.pipelineVamsLambdaFunctionName =
            foundationFlow.pipelineFoundationFlowV1VamsLambdaFunctionName ?? "";
    }
}
