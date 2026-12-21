/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The whole app with CDK Nag, as bin/infra.ts runs it, with the global VPC on (`useForAllLambdas` off),
 * every pipeline on with its image built in AWS CodeBuild where the pipeline has the option, every model
 * of the multi-model pipelines, and every add-on on, the EDH Workstations image build included
 * (placeholder values). CI's synth job runs the default configuration, which leaves all of these off.
 *
 * While the deployment has a VPC, `LambdaVpcEniPermissionsAspect` attaches `AWSLambdaVPCAccessExecutionRole`
 * to the role of every Lambda function, including the CodeBuild build triggers and their custom resource
 * providers, which run outside the VPC. Their AwsSolutions-IAM4 suppressions are scoped with `appliesTo`, so
 * each names that policy in an entry of its own, with a reason that says why the policy is there.
 *
 * - No CDK Nag error anywhere in the app.
 * - [control] every CodeBuild build construct is in the synth, and its trigger role carries the policy.
 * - The VPC access finding on every build trigger and provider role is suppressed by the VPC access entry
 *   (`NAG_SUPPRESSION_LAMBDA_VPC_ACCESS_OUTSIDE_VPC`), never by an entry written for the basic execution
 *   policy.
 */

import { NAG_SUPPRESSION_LAMBDA_VPC_ACCESS_OUTSIDE_VPC } from "../../lib/helper/security";
import { enableEdhAmiBuilds, enableEdhContainers } from "../addon/edh/support/edhSynth";
import { ACCOUNT, SynthResult, synthTemplate } from "../support/templateSynth";

jest.setTimeout(900_000);

/**
 * The construct id of each CodeBuild image build, as it appears in the construct path (the EDH
 * Workstations image build is `ImageBuild-<image name>`). The trigger function's role sits at
 * `<id>/BuildTrigger-<name>/ServiceRole` and the provider framework's at
 * `<id>/BuildProvider-<name>/framework-<handler>/ServiceRole`.
 */
const CODEBUILD_CONSTRUCTS = [
    "VideoSopBomCodeBuild",
    "SplatToolboxCodeBuild",
    "CogConvertCodeBuild",
    "CoordTransformCodeBuild",
    "CadStepAgentCodeBuild",
    "ImageTo3dCodeBuild",
    "CosmosCodeBuild",
    "Gr00tCodeBuild",
    "IsaacLabCodeBuild",
    "ZipArchiveCodeBuild",
    "ImageBuild-sim-worker",
];

/** A suppressed finding, as CDK Nag logs it: `CdkNagSuppression[<finding>]: <rule> was triggered but suppressed.` */
const SUPPRESSED_VPC_ACCESS =
    /^CdkNagSuppression\[Policy::[^\]]*AWSLambdaVPCAccessExecutionRole\]: AwsSolutions-IAM4 was triggered/;

/** Every pipeline on, CodeBuild where offered, every model; every add-on on with placeholder values. */
function everyPipelineAndAddon(c: any): void {
    c.app.useGlobalVpc.enabled = true;
    c.app.useGlobalVpc.useForAllLambdas = false;
    const pipelines = c.app.pipelines;
    for (const block of Object.values<any>(pipelines)) {
        if (!block || typeof block !== "object" || Array.isArray(block)) continue;
        if ("enabled" in block) block.enabled = true;
        if ("useCodeBuild" in block) block.useCodeBuild = true;
        for (const [key, models] of Object.entries<any>(block)) {
            if (!key.startsWith("models") || !models || typeof models !== "object") continue;
            for (const model of Object.values<any>(models)) {
                if (model && typeof model === "object" && "enabled" in model) model.enabled = true;
            }
        }
    }
    const image = (repo: string) =>
        `${ACCOUNT}.dkr.ecr.${c.env.region}.amazonaws.com/placeholder/${repo}:1`;
    pipelines.useRapidPipeline.useEcs.enabled = true;
    pipelines.useRapidPipeline.useEcs.ecrContainerImageURI = image("rapid-ecs");
    pipelines.useRapidPipeline.useEks.enabled = true;
    pipelines.useRapidPipeline.useEks.ecrContainerImageURI = image("rapid-eks");
    pipelines.useModelOps.ecrContainerImageURI = image("modelops");
    pipelines.useIsaacLabTraining.acceptNvidiaEula = true;
    const tokenSecret = `arn:${c.env.partition}:secretsmanager:${c.env.region}:${ACCOUNT}:secret:placeholder-hf-AbCdEf`; // pragma: allowlist secret - test fixture, a placeholder or field name, not a credential
    for (const name of ["useNvidiaCosmos", "useNvidiaCosmos3", "useNvidiaGr00t", "useImageTo3d"]) {
        pipelines[name].huggingFaceToken = "";
        pipelines[name].huggingFaceTokenSecretArn = tokenSecret;
    }

    // The containers hybrid re-applies the add-on base, which leaves the AMI builds block alone.
    enableEdhAmiBuilds(c);
    enableEdhContainers(c);
    const edh = c.app.addons.useEdhWorkstations;
    edh.sessionBootstrap.enabled = true;
    edh.sessionBootstrap.workstationInstanceRoleArns = [
        `arn:${c.env.partition}:iam::${ACCOUNT}:role/EdhDesktopInstanceRole`,
    ];
    // A tracked Dockerfile directory, so the image build's source asset stages on a fresh checkout.
    edh.containers.buildAndPushImages = [
        {
            name: "sim-worker",
            dockerfileDir: "backendPipelines/conversion/coordinateTransform/container",
        },
    ];
    edh.containers.jobDefinitions = [
        { name: "edh-sim-train", imageRef: "sim-worker", vcpus: 4, memory: 16384 },
    ];
    edh.containers.imagePullRoleArns = [
        `arn:${c.env.partition}:iam::${ACCOUNT}:role/edh-batch-execution`,
    ];
    const physna = c.app.addons.usePhysnaSync;
    physna.enabled = true;
    physna.tenantId = "11111111-2222-3333-4444-555555555555";
    physna.credentialsSecretArn = `arn:${c.env.partition}:secretsmanager:${c.env.region}:${ACCOUNT}:secret:physna-AbCdEf`; // pragma: allowlist secret - test fixture, a placeholder or field name, not a credential
    const garnet = c.app.addons.useGarnetFramework;
    garnet.enabled = true;
    garnet.garnetApiEndpoint = "https://garnet.example.com";
    garnet.garnetApiToken = "placeholder";
    garnet.garnetIngestionQueueSqsUrl = `https://sqs.${c.env.region}.amazonaws.com/${ACCOUNT}/garnet-ingest`;
}

const nagSynth = (): SynthResult =>
    synthTemplate("commercial", {
        mutate: everyPipelineAndAddon,
        mutateKey: "codeBuildTriggerNag-every-pipeline-every-addon",
        nag: true,
    });

/** The suppressed VPC access findings logged under one CodeBuild construct. */
const suppressedVpcAccess = (s: SynthResult, constructId: string) =>
    s.infos.filter(
        (m) => m.path.includes(`/${constructId}/`) && SUPPRESSED_VPC_ACCESS.test(m.message)
    );

describe("CDK Nag: VPC on, every pipeline on CodeBuild, every add-on", () => {
    test("no CDK Nag error anywhere in the app", () => {
        const errors = nagSynth().errors.map((e) => `${e.path}: ${e.message}`.slice(0, 220));
        expect(errors).toEqual([]);
    });

    test.each(CODEBUILD_CONSTRUCTS)(
        "%s: [control] its trigger role carries the VPC access policy",
        (constructId) => {
            const s = nagSynth();
            // The trigger function's role, as the finding on it was logged.
            const onTrigger = suppressedVpcAccess(s, constructId).filter((m) =>
                /\/BuildTrigger-[^/]+\/ServiceRole\/Resource$/.test(m.path)
            );
            expect(onTrigger.length).toBeGreaterThan(0);
        }
    );

    test.each(CODEBUILD_CONSTRUCTS)(
        "%s: each VPC access finding is suppressed by the VPC access entry",
        (constructId) => {
            const found = suppressedVpcAccess(nagSynth(), constructId);
            expect(found.length).toBeGreaterThan(0);
            const otherReason = found
                // The logged reason is `[<finding>] <reason>`.
                .filter(
                    (m) =>
                        !m.message.includes(
                            `${NAG_SUPPRESSION_LAMBDA_VPC_ACCESS_OUTSIDE_VPC.reason}"`
                        )
                )
                .map((m) => `${m.path}: ${m.message.slice(0, 200)}`);
            expect(otherReason).toEqual([]);
        }
    );
});
