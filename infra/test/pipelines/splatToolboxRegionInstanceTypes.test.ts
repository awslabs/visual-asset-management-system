/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Gaussian splat toolbox's AWS Batch compute environment lists only the GPU instance types the
 * deployment Region offers (#3089). AWS Batch can set a compute environment that names a type its Region
 * does not offer to INVALID, and then no job starts on any of its types: before this change the toolbox
 * listed g5.4xlarge, g5.8xlarge, g6.4xlarge and g6.8xlarge everywhere, so eu-west-1 (no G6) and the AWS
 * GovCloud (US) and AWS European Sovereign Cloud Regions (no G5) could start no splat job. A Region
 * missing from the table keeps the whole list, and so does a Region that offers none of the types, with a
 * warning and no refusal.
 */

import { Template } from "aws-cdk-lib/assertions";
import * as Config from "../../config/config";
import { SplatToolboxConstruct } from "../../lib/nestedStacks/pipelines/3dRecon/splatToolbox/constructs/splatToolbox-construct";
import { makePipelineHarness } from "../support/pipelineConstructHarness";

const ALL = ["g5.4xlarge", "g5.8xlarge", "g6.4xlarge", "g6.8xlarge"];
const G5 = ["g5.4xlarge", "g5.8xlarge"];
const G6 = ["g6.4xlarge", "g6.8xlarge"];

/** The InstanceTypes of the splat toolbox compute environment synthesized for `region`. */
const splatComputeEnvironmentTypes = (partition: string, region: string): string[] => {
    const h = makePipelineHarness(`SplatRegion${region.replace(/-/g, "")}`, (c) => {
        c.env.partition = partition;
        c.env.region = region;
        c.app.pipelines.useSplatToolbox.autoRegisterWithVAMS = false;
    });
    // The constructor syncs the pinned upstream container sources over the network; mark the pinned
    // commit as already synced so only the CDK resources are exercised.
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
    const environments = Object.values(
        Template.fromStack(h.stack).findResources("AWS::Batch::ComputeEnvironment")
    ) as any[];
    expect(environments).toHaveLength(1);
    return environments[0].Properties.ComputeResources.InstanceTypes;
};

describe("Gaussian splat toolbox compute environment instance types by Region", () => {
    test.each([
        ["aws", "us-east-1", ALL],
        // eu-west-1 offers G5 and no G6 (#3089).
        ["aws", "eu-west-1", G5],
        // A Region missing from the table keeps the whole list.
        ["aws", "af-south-1", ALL],
        // Regions that offer none of the four keep the list (the deployment warns).
        ["aws", "us-west-1", ALL],
        ["aws", "ap-northeast-3", ALL],
        ["aws", "ap-southeast-1", ALL],
        // Neither GovCloud Region nor the European Sovereign Cloud offers G5.
        ["aws-us-gov", "us-gov-west-1", G6],
        ["aws-us-gov", "us-gov-east-1", G6],
        ["aws-eusc", "eusc-de-east-1", G6],
    ])("%s %s", (partition, region, expected) => {
        jest.spyOn(console, "warn").mockImplementation(() => undefined);
        expect(splatComputeEnvironmentTypes(partition, region)).toEqual(expected);
        // The construct computes the list without warning; getConfig() prints the warnings once.
        expect(console.warn).not.toHaveBeenCalled();
        jest.restoreAllMocks();
    });
});

describe("splatToolboxInstanceTypes warnings", () => {
    let warnings: string[];

    beforeEach(() => {
        warnings = [];
        jest.spyOn(console, "warn").mockImplementation((message: string) => {
            warnings.push(message);
        });
    });

    afterEach(() => {
        jest.restoreAllMocks();
    });

    test("one warning for each type a Region does not offer", () => {
        expect(
            Config.splatToolboxInstanceTypes({ partition: "aws", region: "eu-west-1" }, true)
        ).toEqual(G5);
        expect(warnings).toEqual([
            "Configuration Warning: the Gaussian splat toolbox compute environment " +
                "(app.pipelines.useSplatToolbox) leaves g6.4xlarge out of its GPU instance types, " +
                "because eu-west-1 (commercial partition) does not offer it.",
            "Configuration Warning: the Gaussian splat toolbox compute environment " +
                "(app.pipelines.useSplatToolbox) leaves g6.8xlarge out of its GPU instance types, " +
                "because eu-west-1 (commercial partition) does not offer it.",
        ]);
    });

    test("GovCloud leaves the G5 types out", () => {
        expect(
            Config.splatToolboxInstanceTypes(
                { partition: "aws-us-gov", region: "us-gov-west-1" },
                true
            )
        ).toEqual(G6);
        expect(warnings).toHaveLength(2);
        expect(warnings[0]).toContain("leaves g5.4xlarge out");
        expect(warnings[0]).toContain("us-gov-west-1 (AWS GovCloud (US) partition)");
    });

    test("a Region that offers none of the types keeps the list, with one warning and no error", () => {
        expect(
            Config.splatToolboxInstanceTypes({ partition: "aws", region: "us-west-1" }, true)
        ).toEqual(ALL);
        expect(warnings).toEqual([
            "Configuration Warning: app.pipelines.useSplatToolbox is enabled while deploying to " +
                "us-west-1 (commercial partition), which offers none of the Gaussian splat toolbox's " +
                "GPU instance types (g5.4xlarge, g5.8xlarge, g6.4xlarge, g6.8xlarge), so AWS Batch " +
                "cannot start its jobs there. Set app.pipelines.useSplatToolbox.enabled to false, or " +
                "deploy to a Region that offers G5 or G6 instances.",
        ]);
    });

    test("no warning where the Region offers every type, or is missing from the table", () => {
        expect(
            Config.splatToolboxInstanceTypes({ partition: "aws", region: "us-east-1" }, true)
        ).toEqual(ALL);
        expect(
            Config.splatToolboxInstanceTypes({ partition: "aws", region: "af-south-1" }, true)
        ).toEqual(ALL);
        expect(warnings).toEqual([]);
    });

    test("no warning without the flag", () => {
        expect(Config.splatToolboxInstanceTypes({ partition: "aws", region: "eu-west-1" })).toEqual(
            G5
        );
        expect(Config.splatToolboxInstanceTypes({ partition: "aws", region: "us-west-1" })).toEqual(
            ALL
        );
        expect(warnings).toEqual([]);
    });
});
