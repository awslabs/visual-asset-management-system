/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Review finding 4 (P1): the Splat Toolbox function-name output carried a fixed export name, and an
 * export name must be unique per account and Region, so two VAMS stacks in one account and Region
 * could not both enable the pipeline. The output stays; it has no export name.
 */

import { Template } from "aws-cdk-lib/assertions";
import { SplatToolboxConstruct } from "../../lib/nestedStacks/pipelines/3dRecon/splatToolbox/constructs/splatToolbox-construct";
import { makePipelineHarness } from "../support/pipelineConstructHarness";

describe("3dRecon/splatToolbox outputs", () => {
    let template: Template;

    beforeAll(() => {
        const h = makePipelineHarness("SplatToolboxExportStack", (c) => {
            c.app.pipelines.useSplatToolbox.autoRegisterWithVAMS = false;
        });
        // Skip the network sync of the pinned upstream container sources.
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
        template = Template.fromStack(h.stack);
    });

    test("no output has a fixed export name", () => {
        const outputs = template.toJSON().Outputs ?? {};
        const names = Object.keys(outputs).filter((k) => k.includes("SplatToolboxLambda"));
        expect(names.length).toBeGreaterThan(0);
        for (const k of Object.keys(outputs)) {
            expect(outputs[k].Export).toBeUndefined();
        }
    });
});
