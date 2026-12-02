/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Video SOP/BOM Extraction with its image built in AWS CodeBuild, synthesized with CDK Nag as bin/infra.ts
 * does, in the commercial template and in GovCloud. The pipeline requires the global VPC, and while the
 * deployment has one, `LambdaVpcEniPermissionsAspect` attaches `AWSLambdaVPCAccessExecutionRole` to the
 * role of every Lambda function, the build trigger and its provider included, although neither runs in
 * the VPC. The construct scopes its AwsSolutions-IAM4 suppressions with `appliesTo`, so each must name
 * that policy too. CI's synth job runs the default configuration, which leaves the pipeline off, so a
 * finding here would otherwise first show at a deployment.
 */

import { Resource, SynthResult, synthTemplate, TemplateName } from "../support/templateSynth";

jest.setTimeout(900_000);

const VPC_ACCESS = "iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole";
const CODEBUILD_PATH = /VideoSopBomBuilderNestedStack\/VideoSopBomPipeline\/VideoSopBomCodeBuild\//;

const videoSopBomOnCodeBuild = (extra?: (c: any) => void) => (c: any) => {
    c.app.useGlobalVpc.enabled = true;
    c.app.useGlobalVpc.useForAllLambdas = false;
    const block = c.app.pipelines.useGenAiVideoSopBom;
    block.enabled = true;
    block.useCodeBuild = true;
    block.autoRegisterWithVAMS = true;
    extra?.(c);
};

const cells: Array<[string, TemplateName, string, (c: any) => void]> = [
    [
        "commercial: global VPC, Video SOP/BOM on CodeBuild",
        "commercial",
        "vsb2193-commercial-vpc-codebuild",
        videoSopBomOnCodeBuild(),
    ],
    [
        "GovCloud: global VPC, Video SOP/BOM on CodeBuild",
        "govcloud",
        "vsb2193-gov-codebuild",
        // The GovCloud template ships this model id empty; the cell uses the template's own GovCloud
        // analysis model id.
        videoSopBomOnCodeBuild((c) => {
            c.app.pipelines.useGenAiVideoSopBom.bedrockModelId =
                "us-gov.anthropic.claude-sonnet-4-5-20250929-v1:0";
        }),
    ],
];

const nagSynth = (template: TemplateName, key: string, mutate: (c: any) => void): SynthResult =>
    synthTemplate(template, { mutate, mutateKey: key, nag: true });

const vpcAccessCount = (role: Resource): number =>
    ((role.properties.ManagedPolicyArns ?? []) as any[]).filter((arn) =>
        SynthResult.flatten(arn).endsWith(VPC_ACCESS)
    ).length;

/** The role of the build trigger function and of its provider's framework function. */
const codeBuildLambdaRoles = (s: SynthResult): Resource[] =>
    s
        .ofType("AWS::IAM::Role")
        .filter((r) =>
            /VideoSopBomCodeBuild(BuildTriggerVideoSopBom|BuildProviderVideoSopBom)/.test(
                r.logicalId
            )
        );

describe("Video SOP/BOM on CodeBuild, synth with CDK Nag", () => {
    test.each(cells)(
        "%s: [control] the trigger and provider roles carry the VPC access policy",
        (_label, template, key, mutate) => {
            const roles = codeBuildLambdaRoles(nagSynth(template, key, mutate));
            // Trigger function and the provider framework's onEvent function.
            expect(roles.map((r) => r.logicalId)).toHaveLength(2);
            expect(roles.filter((r) => vpcAccessCount(r) !== 1).map((r) => r.logicalId)).toEqual(
                []
            );
        }
    );

    test.each(cells)("%s: no CDK Nag error", (_label, template, key, mutate) => {
        const s = nagSynth(template, key, mutate);
        // The GovCloud template carries a finding of its own in the Cognito user pool (AwsSolutions-COG8,
        // in AuthBuilder), unrelated to this pipeline; GovCloud must have none in the pipeline, and the
        // commercial cell none at all.
        const errors = s.errors
            .filter((e) => template === "commercial" || /VideoSopBom/.test(e.path))
            .map((e) => `${e.path}: ${e.message}`.slice(0, 200));
        expect(errors).toEqual([]);
    });

    test.each(cells)(
        "%s: the VPC access finding on the build trigger's role is logged as suppressed",
        (_label, template, key, mutate) => {
            const s = nagSynth(template, key, mutate);
            const suppressed = s.infos.filter(
                (m) =>
                    CODEBUILD_PATH.test(m.path) &&
                    /BuildTrigger-VideoSopBom\/ServiceRole/.test(m.path) &&
                    /AwsSolutions-IAM4/.test(m.message) &&
                    /AWSLambdaVPCAccessExecutionRole/.test(m.message)
            );
            expect(suppressed.length).toBeGreaterThan(0);
        }
    );
});
