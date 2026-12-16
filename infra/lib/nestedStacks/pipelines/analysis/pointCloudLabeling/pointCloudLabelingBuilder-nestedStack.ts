/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { Construct } from "constructs";
import { storageResources } from "../../../storage/storageBuilder-nestedStack";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import * as cdk from "aws-cdk-lib";
import { NestedStack } from "aws-cdk-lib";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as Config from "../../../../../config/config";
import { PointCloudLabelingConstruct } from "./constructs/pointCloudLabeling-construct";
import { PointCloudLabelingCodeBuildConstruct } from "./constructs/pointCloudLabelingCodeBuild-construct";
import { syncPointCloudLabelingContainerSources } from "./constructs/upstreamSourceSync";

export interface PointCloudLabelingBuilderNestedStackProps extends cdk.StackProps {
    config: Config.Config;
    vpc: ec2.IVpc;
    pipelineSubnets: ec2.ISubnet[];
    pipelineSecurityGroups: ec2.ISecurityGroup[];
    storageResources: storageResources;
    lambdaCommonBaseLayer: LayerVersion;
    importGlobalPipelineWorkflowV2FunctionName: string;
}

export class PointCloudLabelingBuilderNestedStack extends NestedStack {
    public pipelineVamsLambdaFunctionName: string;

    constructor(
        parent: Construct,
        name: string,
        props: PointCloudLabelingBuilderNestedStackProps
    ) {
        super(parent, name);

        // The pinned upstream sources are synced into the container directory before any
        // construct hashes it: the CodeBuild source asset and the local Docker asset both read it.
        syncPointCloudLabelingContainerSources();

        // When useCodeBuild is on, the container image is built in the cloud (CodeBuild to ECR)
        // instead of locally by a Docker asset build.
        let codeBuildConstruct: PointCloudLabelingCodeBuildConstruct | undefined;
        if (props.config.app.pipelines.usePointCloudLabeling.useCodeBuild) {
            codeBuildConstruct = new PointCloudLabelingCodeBuildConstruct(
                this,
                "PointCloudLabelingCodeBuild",
                {
                    config: props.config,
                    vpc: props.vpc,
                    // Private subnets with NAT egress, so CodeBuild can pull base images.
                    pipelineSubnets: props.pipelineSubnets,
                    pipelineSecurityGroups: props.pipelineSecurityGroups,
                    kmsKey: props.storageResources.encryption.kmsKey,
                }
            );
        }

        const pipeline = new PointCloudLabelingConstruct(this, "PointCloudLabelingPipeline", {
            config: props.config,
            storageResources: props.storageResources,
            vpc: props.vpc,
            pipelineSubnets: props.pipelineSubnets,
            pipelineSecurityGroups: props.pipelineSecurityGroups,
            lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
            importGlobalPipelineWorkflowV2FunctionName:
                props.importGlobalPipelineWorkflowV2FunctionName,
            // The repository, not just its URI, so the Batch container definition grants the
            // execution role the ECR pull permissions.
            ...(codeBuildConstruct
                ? {
                      codeBuildImage: {
                          repository: codeBuildConstruct.pointCloudLabelingRepo.repository,
                          tag: codeBuildConstruct.pointCloudLabelingRepo.imageTag,
                      },
                  }
                : {}),
        });

        this.pipelineVamsLambdaFunctionName = pipeline.pipelineVamsLambdaFunctionName;
    }
}
