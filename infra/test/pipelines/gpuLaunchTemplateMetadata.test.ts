/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The GPU Batch construct launches its instances with instance metadata version 2 required and a
 * response hop limit of 1, so a container on bridge networking cannot reach the metadata endpoint.
 */

import { Template } from "aws-cdk-lib/assertions";
import * as iam from "aws-cdk-lib/aws-iam";
import { BatchGpuPipelineConstruct } from "../../lib/nestedStacks/pipelines/constructs/batch-gpu-pipeline";
import { SplatToolboxConstruct } from "../../lib/nestedStacks/pipelines/3dRecon/splatToolbox/constructs/splatToolbox-construct";
import { makePipelineHarness } from "../support/pipelineConstructHarness";

const expectMetadataOptions = (template: Template): void => {
    const templates = Object.values(template.findResources("AWS::EC2::LaunchTemplate")) as any[];
    expect(templates.length).toBeGreaterThan(0);
    for (const launchTemplate of templates) {
        expect(launchTemplate.Properties.LaunchTemplateData.MetadataOptions).toEqual({
            HttpTokens: "required",
            HttpPutResponseHopLimit: 1,
        });
    }
};

describe("GPU Batch launch template instance metadata options", () => {
    test("the shared GPU construct requires IMDSv2 with a hop limit of 1", () => {
        const h = makePipelineHarness("GpuMetadataOptionsStack");
        const role = (id: string) =>
            new iam.Role(h.stack, id, {
                assumedBy: new iam.ServicePrincipal("ecs-tasks.amazonaws.com"),
            });
        new BatchGpuPipelineConstruct(h.stack, "MetadataOptions", {
            vpc: h.vpc,
            subnets: h.subnets,
            securityGroups: h.securityGroups,
            jobRole: role("JobRole"),
            executionRole: role("ExecutionRole"),
            imageAssetPath: "unused-with-codebuild-image",
            dockerfileName: "Dockerfile",
            codeBuildImage: h.codeBuildImage,
            containerExecutionCommand: ["python", "__main__.py"],
            batchJobDefinitionName: "MetadataOptionsJob",
        });
        expectMetadataOptions(Template.fromStack(h.stack));
    });

    test("the Splat Toolbox pipeline inherits them", () => {
        const h = makePipelineHarness("SplatMetadataOptionsStack", (c) => {
            c.app.pipelines.useSplatToolbox.autoRegisterWithVAMS = false;
        });
        (SplatToolboxConstruct as any).syncedCommit = SplatToolboxConstruct.GITHUB_REPO_COMMIT_HASH;
        new SplatToolboxConstruct(h.stack, "SplatToolboxPipeline", {
            config: h.config,
            storageResources: h.storage,
            vpc: h.vpc,
            pipelineSubnets: h.subnets,
            pipelineSecurityGroups: h.securityGroups,
            lambdaCommonBaseLayer: h.lambdaCommonBaseLayer,
            importGlobalPipelineWorkflowV2FunctionName: "importGlobalPipelineWorkflow",
            codeBuildImage: h.codeBuildImage,
        });
        expectMetadataOptions(Template.fromStack(h.stack));
    });
});
