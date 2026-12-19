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
 * - the state machine routes a native CAD run (`nativeCad`) to its own Batch states on the CAD job
 *   definition and the standard tier's queue; the standard states are unchanged.
 */

import { spawnSync } from "child_process";
import { Template, Match } from "aws-cdk-lib/assertions";
import { Conversion3dBasicConstruct } from "../../lib/nestedStacks/pipelines/conversion/3dBasic/constructs/conversion3dBasic-construct";
import { makePipelineHarness } from "../support/pipelineConstructHarness";
import {
    jobDefinitionRefOf,
    lambdaEnvironmentsByHandler,
    parseAsl,
    singleStateMachine,
} from "../support/asl";

interface Options {
    native: boolean;
    codeBuild?: boolean;
    autoCadRevit?: boolean;
}

function synth(id: string, options: Options): Template {
    const h = makePipelineHarness(id, (c) => {
        const block = c.app.pipelines.useConversion3dBasic;
        block.enabled = true;
        block.autoRegisterWithVAMS = true;
        block.enableStepInput = false;
        block.batchTier = { enabled: true, maxMemoryGiB: 120 };
        block.enableNativeCadInput = options.native;
        block.enableAutoCadRevitInput = options.autoCadRevit === true;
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

    test("the CAD job definition shares the standard tier's queue and compute environment", () => {
        // One Fargate compute environment, so one 128 vCPU ceiling for both definitions.
        template.resourceCountIs("AWS::Batch::ComputeEnvironment", 1);
        template.resourceCountIs("AWS::Batch::JobQueue", 1);
        template.hasResourceProperties("AWS::Batch::ComputeEnvironment", {
            ComputeResources: Match.objectLike({ MaxvCpus: 128, Type: "FARGATE" }),
        });
    });

    test("the AutoCAD and Revit switch is environment of the CAD job definition, not a build argument", () => {
        const environment = (t: Template) => {
            const [cad] = cadJobDefinitions(t);
            return Object.fromEntries(
                cad.Properties.ContainerProperties.Environment.map((e: any) => [e.Name, e.Value])
            );
        };
        expect(environment(template).ENABLE_AUTOCAD_REVIT_INPUT).toBe("false");
        expect(
            environment(synth("t2852ar", { native: true, autoCadRevit: true }))
                .ENABLE_AUTOCAD_REVIT_INPUT
        ).toBe("true");
        // The standard job definition never carries it.
        const all = Object.values<any>(template.findResources("AWS::Batch::JobDefinition"));
        const [cad] = cadJobDefinitions(template);
        const standard = all.find((r) => r !== cad);
        expect(JSON.stringify(standard.Properties.ContainerProperties.Environment)).not.toContain(
            "AUTOCAD"
        );
    });

    test("a native CAD run is routed to its own Batch states, on the CAD job definition and the shared queue", () => {
        const asl = parseAsl(singleStateMachine(template));
        const start = asl.States.ComputeTierChoice;
        // The CAD branch is the first choice, so it wins over a forced tier.
        expect(start.Choices[0].Next).toBe("UseNativeCadJobSize");
        expect(JSON.stringify(start.Choices[0])).toContain("$.nativeCad");
        expect(asl.States.UseNativeCadJobSize.Next).toBe("ConstructCadPipelineTask");
        expect(asl.States.ConstructCadPipelineTask.Next).toBe("CadJobSizeChoice");
        const choice = asl.States.CadJobSizeChoice;
        const targets = [...choice.Choices.map((c: any) => c.Next), choice.Default].sort();
        expect(targets).toEqual([
            "ConversionCadBatchJob",
            "ConversionCadBatchJob16Vcpu",
            "ConversionCadBatchJob8Vcpu",
        ]);
        // The definitions are tokens in the rendered ASL, so they are counted in the CloudFormation definition:
        // three CAD states name the CAD job definition and three standard states the standard one.
        const definition = JSON.stringify(singleStateMachine(template).DefinitionString);
        const ids = Object.keys(template.findResources("AWS::Batch::JobDefinition"));
        const cadId = ids.find((id) => /NativeCad/.test(id))!;
        const standardId = ids.find((id) => !/NativeCad/.test(id))!;
        const count = (id: string) => definition.split(`{"Ref":"${id}"}`).length - 1;
        expect(count(cadId)).toBe(3);
        expect(count(standardId)).toBe(3);
        const states = targets.map((name) => asl.States[name]);
        for (const state of states) {
            expect(state.Next).toBe("PipelineEndTask");
            expect(state.Catch?.[0]?.Next).toBe("HandleError");
        }
        // The same sizes as the standard states.
        const memory = states.map(
            (state: any) => state.Parameters.ContainerOverrides.ResourceRequirements
        );
        expect(JSON.stringify(memory)).toContain("30720");
        expect(JSON.stringify(memory)).toContain("122880");
    });

    test("the standard states and their ids are unchanged", () => {
        const asl = parseAsl(singleStateMachine(template));
        for (const name of [
            "ConversionBatchJob",
            "ConversionBatchJob8Vcpu",
            "ConversionBatchJob16Vcpu",
        ]) {
            expect(asl.States[name]).toBeDefined();
        }
        expect(JSON.stringify(asl.States.ConstructPipelineTask)).not.toContain("Cad");
        expect(asl.States.JobSizeChoice.Default).toBe("ConversionBatchJob");
    });

    test("openPipeline carries the switches and the CAD extensions, and constructPipeline the CAD definition", () => {
        const [open] = lambdaEnvironmentsByHandler(template, "openPipeline.lambda_handler");
        expect(open.ENABLE_NATIVE_CAD_INPUT).toBe("true");
        expect(open.ENABLE_AUTOCAD_REVIT_INPUT).toBe("false");
        const extensions = open.ALLOWED_INPUT_FILEEXTENSIONS.split(",");
        expect(extensions).toEqual(
            expect.arrayContaining([".sldprt", ".catpart", ".jt", ".ifc", ".igs"])
        );
        expect(extensions).not.toEqual(expect.arrayContaining([".dwg"]));
        const [construct] = lambdaEnvironmentsByHandler(
            template,
            "constructPipeline.lambda_handler"
        );
        expect(construct.CAD_BATCH_JOB_DEFINITION_NAME).toBeDefined();
        expect(JSON.parse(construct.CAD_BATCH_STATE_NAMES)).toEqual({
            "30720": "ConversionCadBatchJob",
            "61440": "ConversionCadBatchJob8Vcpu",
            "122880": "ConversionCadBatchJob16Vcpu",
        });
        // The log stream prefix is built from the physical name of the CAD definition, not its ARN.
        expect(jobDefinitionRefOf(construct.CAD_BATCH_JOB_DEFINITION_NAME)).toMatch(/NativeCad/);
    });

    test("with AutoCAD and Revit on, openPipeline accepts DWG, DXF and Revit", () => {
        const on = synth("t2852arx", { native: true, autoCadRevit: true });
        const [open] = lambdaEnvironmentsByHandler(on, "openPipeline.lambda_handler");
        expect(open.ENABLE_AUTOCAD_REVIT_INPUT).toBe("true");
        expect(open.ALLOWED_INPUT_FILEEXTENSIONS.split(",")).toEqual(
            expect.arrayContaining([".dwg", ".dxf", ".rvt", ".rfa"])
        );
    });

    test("the job role holds no new action: still no Step Functions action and the same write prefix", () => {
        const roles = Object.entries<any>(template.findResources("AWS::IAM::Role")).filter(([id]) =>
            /Conversion3dBasicBatchJobRole/.test(id)
        );
        expect(roles).toHaveLength(1);
        const actions = roles[0][1].Properties.Policies.flatMap((p: any) =>
            p.PolicyDocument.Statement.flatMap((st: any) => st.Action)
        );
        expect(actions.filter((a: string) => a.startsWith("states:"))).toEqual([]);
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
