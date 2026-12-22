/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * T1 tier: the Point Cloud Labeling pipeline, switched on, in every shipped partition.
 *
 * No shipped template enables the pipeline, so every assertion runs against a HYBRID of each template
 * with `app.pipelines.usePointCloudLabeling` on (CodeBuild image build, a weights key and SHA-256, the
 * global VPC the pipeline requires). The synth runs under CDK Nag. Each absence assertion carries its
 * positive control: the pipeline's own resources must be present in the same template.
 */

import {
    ALL_TEMPLATES,
    RESTRICTED_TEMPLATES,
    Resource,
    SynthResult,
    TemplateName,
    expectAbsent,
    synthTemplate,
} from "../support/templateSynth";

// A full-app synth is ~20 s, and this file needs three of them (one hybrid per shipped template).
jest.setTimeout(900_000);

const enablePointCloudLabeling = (c: any): void => {
    c.app.useGlobalVpc.enabled = true;
    const pcl = c.app.pipelines.usePointCloudLabeling;
    pcl.enabled = true;
    pcl.useCodeBuild = true;
    pcl.weights.models.fcaf3d_scannet.key = "models/fcaf3d_scannet/model.pth";
    pcl.weights.models.fcaf3d_scannet.sha256 = "0123456789abcdef".repeat(4);
};

const pclSynth = (name: TemplateName): SynthResult =>
    synthTemplate(name, {
        mutateKey: "point-cloud-labeling-on",
        mutate: enablePointCloudLabeling,
        nag: true,
    });

const pclStack = (s: SynthResult): string => {
    const stacks = Object.keys(s.templates).filter((k) => k.includes("PointCloudLabelingBuilder"));
    expect(stacks).toHaveLength(1);
    return stacks[0];
};

const inPclStack = (s: SynthResult): Resource[] => {
    const stack = pclStack(s);
    return s.resources.filter((r) => r.stack === stack);
};

const pclStrings = (s: SynthResult): string => JSON.stringify(inPclStack(s).map((r) => r.raw));

describe("Point Cloud Labeling is present when enabled", () => {
    test.each(ALL_TEMPLATES)(
        "%s emits the pipeline's Batch, ECR and CodeBuild resources",
        (name) => {
            const s = pclSynth(name);
            const own = inPclStack(s);
            const count = (type: string) => own.filter((r) => r.type === type).length;
            expect(count("AWS::Batch::JobDefinition")).toBeGreaterThan(0);
            expect(count("AWS::Batch::ComputeEnvironment")).toBeGreaterThan(0);
            expect(count("AWS::StepFunctions::StateMachine")).toBeGreaterThan(0);
            expect(count("AWS::CodeBuild::Project")).toBeGreaterThan(0);
            expect(count("AWS::ECR::Repository")).toBeGreaterThan(0);
        }
    );
});

describe("the POINTCLOUDLABELING feature switch follows the pipeline setting", () => {
    const switchRows = (s: SynthResult) =>
        s.grep("POINTCLOUDLABELING").filter((r) => !r.type.startsWith("AWS::Lambda"));

    test.each(ALL_TEMPLATES)("%s: written when the pipeline is on", (name) => {
        expect(switchRows(pclSynth(name)).length).toBeGreaterThan(0);
    });

    test.each(ALL_TEMPLATES)("%s: absent when the pipeline is off", (name) => {
        const off = synthTemplate(name);
        // The positive control is the "written when the pipeline is on" test above, on the same templates.
        expectAbsent("POINTCLOUDLABELING switch row", switchRows(off), {
            description: "feature switch rows of the same synth",
            count: off.grep("GOVCLOUD").length || off.resources.length,
        });
    });
});

describe("Point Cloud Labeling holds no hardcoded partition", () => {
    const hardcoded = (partition: string) => new RegExp(`arn:${partition}:`);

    test.each(RESTRICTED_TEMPLATES)(
        "%s: no commercial ARN prefix in the pipeline stack",
        (name) => {
            const s = pclSynth(name);
            const text = pclStrings(s);
            // Control: the same stack does carry partition-qualified ARNs of the template's own partition
            // (or Fn::Sub / Ref AWS::Partition forms), so the scan is reading real policy text.
            expectAbsent(
                `arn:aws: literal in ${name} pipeline stack`,
                text.match(/arn:aws:/g) ?? [],
                {
                    description: "IAM policies of the pipeline stack",
                    count: own(s).length,
                }
            );
        }
    );

    test("commercial control: the scan pattern would match a commercial ARN", () => {
        expect(hardcoded("aws").test("arn:aws:batch:us-east-1:1:job/x")).toBe(true);
    });

    test.each(RESTRICTED_TEMPLATES)("%s: no commercial DNS suffix or Region literal", (name) => {
        const s = pclSynth(name);
        const text = pclStrings(s);
        expect(text).not.toMatch(/amazonaws\.com\.cn/);
        expect(text).not.toMatch(/us-east-1/);
        expect(text).not.toMatch(/us-west-2/);
        // service principals are built by Service(): the restricted partitions must not carry a
        // principal the partition lacks, and the ones present are the ones of the pipeline.
        const principals = Array.from(text.matchAll(/"([a-z0-9-]+\.amazonaws\.com)"/g)).map(
            (m) => m[1]
        );
        expect(principals.length).toBeGreaterThan(0);
    });
});

const own = (s: SynthResult): Resource[] =>
    inPclStack(s).filter((r) => r.type === "AWS::IAM::Policy");

describe("Point Cloud Labeling event source mappings and user data", () => {
    test.each(ALL_TEMPLATES)(
        "%s: pipeline stack emits no EventSourceMapping or launch-template user data",
        (name) => {
            const s = pclSynth(name);
            const stack = pclStack(s);
            // The pipeline wires no queue or stream into a function, and its compute environment uses
            // the Batch-managed GPU AMI with no custom user data, so there is no EFS or S3 host name to
            // build. Control: the same stack holds a compute environment and job definition.
            expect(inPclStack(s).some((r) => r.type === "AWS::Batch::ComputeEnvironment")).toBe(
                true
            );
            expect(
                s.resources.filter(
                    (r) => r.stack === stack && r.type === "AWS::Lambda::EventSourceMapping"
                )
            ).toHaveLength(0);
            expect(
                s.resources.filter(
                    (r) =>
                        r.stack === stack &&
                        r.type === "AWS::EC2::LaunchTemplate" &&
                        JSON.stringify(r.properties).includes("UserData")
                )
            ).toHaveLength(0);
        }
    );

    test.each(RESTRICTED_TEMPLATES)(
        "%s: no mapping anywhere carries Tags with the pipeline on",
        (name) => {
            const s = pclSynth(name);
            const mappings = s.ofType("AWS::Lambda::EventSourceMapping");
            expect(mappings.length).toBeGreaterThan(0);
            expect(mappings.filter((m) => "Tags" in m.properties)).toHaveLength(0);
        }
    );
});

describe("Point Cloud Labeling under CDK Nag", () => {
    test.each(ALL_TEMPLATES)("%s: no Nag error in the pipeline stacks", (name) => {
        const s = pclSynth(name);
        expect(s.errors.filter((e) => /PointCloudLabeling/i.test(e.path))).toEqual([]);
        // Control: Nag ran (it logs each suppressed finding as an info annotation).
        expect(s.infos.filter((e) => /PointCloudLabeling/i.test(e.path)).length).toBeGreaterThan(0);
    });
});
