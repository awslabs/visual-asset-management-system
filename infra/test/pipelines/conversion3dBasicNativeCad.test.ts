/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Native CAD resources of the 3D Basic Conversion pipeline (issue 2852,
 * app.pipelines.useConversion3dBasic.enableNativeCadInput), asserted on the synthesized construct:
 *
 * - switch off: the Batch tier holds the one job definition it always had and no CodeBuild resource;
 * - switch on: a second job definition for the `batch-cad` image, pinned to X86_64 Fargate, with the same
 *   size, storage, attempt limit and job role as the first, and no CodeBuild resource while
 *   `nativeCad.useCodeBuild` is off;
 * - useCodeBuild on: a CodeBuild project that builds only the `batch-cad` target, a repository, a
 *   build trigger, and a job definition that names the tag the build pushes;
 * - the CAD job definition is not referenced by any state machine yet (the feature is inert).
 */

import { spawnSync } from "child_process";
import { Template, Match } from "aws-cdk-lib/assertions";
import { Conversion3dBasicConstruct } from "../../lib/nestedStacks/pipelines/conversion/3dBasic/constructs/conversion3dBasic-construct";
import { makePipelineHarness } from "../support/pipelineConstructHarness";

interface Options {
    native: boolean;
    codeBuild?: boolean;
}

function synth(id: string, options: Options): Template {
    const h = makePipelineHarness(id, (c) => {
        const block = c.app.pipelines.useConversion3dBasic;
        block.enabled = true;
        block.autoRegisterWithVAMS = true;
        block.enableStepInput = false;
        block.batchTier = { enabled: true, maxMemoryGiB: 120 };
        block.enableNativeCadInput = options.native;
        block.nativeCad = { useCodeBuild: options.codeBuild === true };
    });
    const construct = new Conversion3dBasicConstruct(h.stack, "Conversion3dBasicPipeline", {
        config: h.config,
        storageResources: h.storage,
        vpc: h.vpc,
        pipelineSubnets: h.subnets,
        pipelineSecurityGroups: h.securityGroups,
        lambdaCommonBaseLayer: h.lambdaCommonBaseLayer,
        importGlobalPipelineWorkflowV2FunctionName: "importGlobalPipelineWorkflow",
    });
    return Template.fromStack(construct);
}

const cadJobDefinitions = (template: Template): any[] =>
    Object.entries<any>(template.findResources("AWS::Batch::JobDefinition"))
        .filter(([id]) => /NativeCad/.test(id))
        .map(([, resource]) => resource);

describe("native CAD off", () => {
    const template = synth("t2852off", { native: false });

    test("the tier keeps its one job definition, compute environment and queue", () => {
        template.resourceCountIs("AWS::Batch::JobDefinition", 1);
        template.resourceCountIs("AWS::Batch::ComputeEnvironment", 1);
        template.resourceCountIs("AWS::Batch::JobQueue", 1);
        expect(cadJobDefinitions(template)).toHaveLength(0);
    });

    test("no CodeBuild project, repository or build trigger is created", () => {
        template.resourceCountIs("AWS::CodeBuild::Project", 0);
        template.resourceCountIs("AWS::ECR::Repository", 0);
    });

    test("useCodeBuild alone creates nothing while the switch is off", () => {
        const withFlag = synth("t2852offcb", { native: false, codeBuild: true });
        withFlag.resourceCountIs("AWS::CodeBuild::Project", 0);
        withFlag.resourceCountIs("AWS::Batch::JobDefinition", 1);
    });
});

describe("native CAD on, image built on the deploying host", () => {
    const template = synth("t2852on", { native: true });

    test("a second job definition exists beside the first", () => {
        template.resourceCountIs("AWS::Batch::JobDefinition", 2);
        expect(cadJobDefinitions(template)).toHaveLength(1);
    });

    test("the CAD job definition is pinned to X86_64 Fargate", () => {
        const [cad] = cadJobDefinitions(template);
        expect(cad.Properties.PlatformCapabilities).toEqual(["FARGATE"]);
        expect(cad.Properties.ContainerProperties.RuntimePlatform?.CpuArchitecture).toBe("X86_64");
    });

    test("it has the standard job's size, storage, attempt limit and retry", () => {
        const all = Object.values<any>(template.findResources("AWS::Batch::JobDefinition"));
        const [cad] = cadJobDefinitions(template);
        const standard = all.find((r) => r !== cad);
        const pick = (r: any) => ({
            vcpu: r.Properties.ContainerProperties.ResourceRequirements,
            storage: r.Properties.ContainerProperties.EphemeralStorage,
            timeout: r.Properties.Timeout,
            retry: r.Properties.RetryStrategy,
        });
        expect(pick(cad)).toEqual(pick(standard));
        expect(cad.Properties.ContainerProperties.EphemeralStorage).toEqual({ SizeInGiB: 200 });
        expect(cad.Properties.Timeout).toEqual({ AttemptDurationSeconds: 4 * 60 * 60 + 15 * 60 });
    });

    test("it runs under the standard job's role, so its IAM is no wider", () => {
        const all = Object.values<any>(template.findResources("AWS::Batch::JobDefinition"));
        const [cad] = cadJobDefinitions(template);
        const standard = all.find((r) => r !== cad);
        expect(cad.Properties.ContainerProperties.JobRoleArn).toEqual(
            standard.Properties.ContainerProperties.JobRoleArn
        );
        expect(cad.Properties.ContainerProperties.ExecutionRoleArn).toEqual(
            standard.Properties.ContainerProperties.ExecutionRoleArn
        );
        // One job role and one execution role for both job definitions: nothing new to grant.
        const jobRoles = Object.keys(template.findResources("AWS::IAM::Role")).filter((id) =>
            /Conversion3dBasicBatchJobRole/.test(id)
        );
        expect(jobRoles).toHaveLength(1);
    });

    test("nothing starts a CAD job yet: no state machine or Lambda names the CAD job definition", () => {
        const cadId = Object.keys(template.findResources("AWS::Batch::JobDefinition")).find((id) =>
            /NativeCad/.test(id)
        )!;
        const machines = template.findResources("AWS::StepFunctions::StateMachine");
        const lambdas = template.findResources("AWS::Lambda::Function");
        expect(JSON.stringify(machines)).not.toContain(cadId);
        expect(JSON.stringify(lambdas)).not.toContain(cadId);
    });

    test("no CodeBuild project is created", () => {
        template.resourceCountIs("AWS::CodeBuild::Project", 0);
    });
});

describe("native CAD on, image built in AWS CodeBuild", () => {
    const template = synth("t2852cb", { native: true, codeBuild: true });

    test("one CodeBuild project builds the batch-cad target only", () => {
        template.resourceCountIs("AWS::CodeBuild::Project", 1);
        const [project] = Object.values<any>(template.findResources("AWS::CodeBuild::Project"));
        const spec = String(project.Properties.Source.BuildSpec);
        expect(spec).toContain("--target batch-cad");
        expect(spec).not.toContain("--target batch ");
        expect(spec).not.toContain("--target lambda");
        expect(project.Properties.Environment.PrivilegedMode).toBe(true);
    });

    test("the build is started by a custom resource that watches the repository and the tag", () => {
        template.hasResourceProperties(
            "AWS::CloudFormation::CustomResource",
            Match.objectLike({
                ProjectName: Match.anyValue(),
                SourceHash: Match.anyValue(),
                EcrRepositoryUri: Match.anyValue(),
                ImageTag: Match.anyValue(),
            })
        );
    });

    test("every buildspec command parses as shell (D1: an apostrophe in an unquoted echo broke the build)", () => {
        const [project] = Object.values<any>(template.findResources("AWS::CodeBuild::Project"));
        const spec = JSON.parse(String(project.Properties.Source.BuildSpec));
        const commands: string[] = Object.values<any>(spec.phases).flatMap((p: any) => p.commands);
        expect(commands.length).toBeGreaterThan(5);
        for (const phase of Object.keys(spec.phases)) {
            const script = spec.phases[phase].commands.join("\n");
            const result = spawnSync("sh", ["-n"], { input: script, encoding: "utf8" });
            expect({ phase, status: result.status, stderr: result.stderr }).toEqual({
                phase,
                status: 0,
                stderr: "",
            });
        }
    });

    test("a failed build fails the deployment and a build-script change starts a build (D2)", () => {
        template.hasResourceProperties(
            "AWS::CloudFormation::CustomResource",
            Match.objectLike({ BuildSpecHash: Match.stringLikeRegexp("^[0-9a-f]{64}$") })
        );
        // The provider framework's waiter state machine polls the build to a terminal status.
        template.hasResourceProperties("AWS::Lambda::Function", {
            Handler: "imageBuildCustomResource.is_complete",
        });
        template.hasResourceProperties("AWS::IAM::Policy", {
            PolicyDocument: {
                Statement: Match.arrayWith([
                    Match.objectLike({ Action: "codebuild:BatchGetBuilds" }),
                ]),
            },
        });
    });

    test("the build wait ends after the project timeout and before CloudFormation's 1 hour limit (L1)", () => {
        const [project] = Object.values<any>(template.findResources("AWS::CodeBuild::Project"));
        const projectMinutes = project.Properties.TimeoutInMinutes;
        expect(projectMinutes).toBe(45);
        // The framework's waiter retries every 30 s for totalTimeout: MaxAttempts x IntervalSeconds.
        const waits: number[] = [];
        for (const machine of Object.values<any>(
            template.findResources("AWS::StepFunctions::StateMachine")
        )) {
            const text = JSON.stringify(machine.Properties.DefinitionString ?? "");
            const interval = /IntervalSeconds\\?":(\d+)/.exec(text);
            const attempts = /MaxAttempts\\?":(\d+)/.exec(text);
            if (interval && attempts && text.includes("isComplete")) {
                waits.push(Number(interval[1]) * Number(attempts[1]));
            }
        }
        expect(waits).toHaveLength(1);
        expect(waits[0]).toBeGreaterThan(projectMinutes * 60);
        expect(waits[0]).toBeLessThan(60 * 60);
    });

    test("the CAD job definition names the tag the build pushes", () => {
        const [project] = Object.values<any>(template.findResources("AWS::CodeBuild::Project"));
        const tag = project.Properties.Environment.EnvironmentVariables.find(
            (v: any) => v.Name === "IMAGE_TAG"
        ).Value;
        expect(tag).toMatch(/^[0-9a-f]{32}$/);
        const [cad] = cadJobDefinitions(template);
        expect(JSON.stringify(cad.Properties.ContainerProperties.Image)).toContain(`:${tag}`);
        // The standard job definition keeps its own build path: its image is a CDK asset, not this repository.
        const all = Object.values<any>(template.findResources("AWS::Batch::JobDefinition"));
        const standard = all.find((r) => r !== cad);
        expect(JSON.stringify(standard.Properties.ContainerProperties.Image)).not.toContain(tag);
    });

    test("the repository has an explicit short name and scans on push", () => {
        template.hasResourceProperties("AWS::ECR::Repository", {
            RepositoryName: Match.stringLikeRegexp("conv3dbasiccad"),
            ImageScanningConfiguration: { ScanOnPush: true },
        });
    });
});
