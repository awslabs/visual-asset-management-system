/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Native CAD resources of the 3D Basic Conversion pipeline (issue 2852,
 * app.pipelines.useConversion3dBasic.nvidiaCadConverter), asserted on the synthesized construct:
 *
 * - switch off: the Batch tier holds the one job definition it always had and no CodeBuild resource;
 * - cpuOnlyWithLicense on: a second job definition for the `batch-cad` image, pinned to X86_64 Fargate, with the same
 *   size, storage, attempt limit and job role as the first, and no CodeBuild resource while
 *   `nvidiaCadConverter.useCodeBuild` is off;
 * - useCodeBuild on: a CodeBuild project that builds only the `batch-cad` target, a repository, a
 *   build trigger, and a job definition that names the tag the build pushes;
 * - the state machine routes a native CAD run (`nativeCad`) to its own Batch states on the CAD job
 *   definition and the standard tier's queue; the standard states are unchanged.
 */

import { spawnSync } from "child_process";
import { Stack } from "aws-cdk-lib";
import { Annotations, Template, Match } from "aws-cdk-lib/assertions";
import { Conversion3dBasicConstruct } from "../../lib/nestedStacks/pipelines/conversion/3dBasic/constructs/conversion3dBasic-construct";
import * as Config from "../../config/config";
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
    /** nvidiaCadConverter.cpuOnlyWithLicense: Fargate CPU instead of NVIDIA GPU instances. */
    autoCadRevit?: boolean;
    cpuOnly?: boolean;
    instanceTypes?: string[];
    /** Leave instanceTypes out and let config.ts resolve the block, as getConfig() does. */
    resolveDefaults?: boolean;
}

const stacks: Record<string, Stack> = {};

function synth(id: string, options: Options): Template {
    const h = makePipelineHarness(id, (c) => {
        const block = c.app.pipelines.useConversion3dBasic;
        block.enabled = true;
        block.autoRegisterWithVAMS = true;
        block.enableStepInput = false;
        block.batchTier = { enabled: true, maxMemoryGiB: 120 };
        block.nvidiaCadConverter = {
            enabled: options.native,
            enableAutoCadRevitInput: options.autoCadRevit === true,
            cpuOnlyWithLicense: options.cpuOnly === true,
            useCodeBuild: options.codeBuild === true,
            ...(options.resolveDefaults
                ? {}
                : {
                      instanceTypes: options.instanceTypes ?? [
                          "g5.2xlarge",
                          "g5.4xlarge",
                          "g5.8xlarge",
                          "g6.4xlarge",
                      ],
                  }),
        };
        if (options.resolveDefaults) Config.resolveConversion3dBasicNvidiaCadConverter(c);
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
    stacks[id] = h.stack;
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

describe("native CAD on, CPU-only with a licence (Fargate), image built on the deploying host", () => {
    const template = synth("t2852on", { native: true, cpuOnly: true });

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

describe("native CAD on, CPU-only with a licence (Fargate), image built in AWS CodeBuild", () => {
    const template = synth("t2852cb", { native: true, codeBuild: true, cpuOnly: true });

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

describe("native CAD on, the default: NVIDIA GPU instances in AWS Batch EC2", () => {
    const template = synth("t2852gpu", { native: true });
    const gpuJobs = (t: Template): any[] =>
        Object.values<any>(t.findResources("AWS::Batch::JobDefinition")).filter(
            (r) => r.Properties.PlatformCapabilities === undefined
        );

    test("the CAD job definition is an EC2 job that asks for one GPU and states its size", () => {
        const jobs = gpuJobs(template);
        expect(jobs).toHaveLength(1);
        const container = jobs[0].Properties.ContainerProperties;
        expect(container.ResourceRequirements).toEqual(
            expect.arrayContaining([
                { Type: "GPU", Value: "1" },
                { Type: "VCPU", Value: "4" },
                { Type: "MEMORY", Value: String(30 * 1024) },
            ])
        );
        expect(container.Vcpus).toBeUndefined();
        expect(container.Memory).toBeUndefined();
        // The job runs as the standard job's role, so its IAM is no wider.
        const fargate = Object.values<any>(
            template.findResources("AWS::Batch::JobDefinition")
        ).find((r) => r.Properties.PlatformCapabilities !== undefined);
        expect(container.JobRoleArn).toEqual(fargate.Properties.ContainerProperties.JobRoleArn);
        expect(container.ExecutionRoleArn).toEqual(
            fargate.Properties.ContainerProperties.ExecutionRoleArn
        );
        expect(jobs[0].Properties.Timeout).toEqual({
            AttemptDurationSeconds: 4 * 60 * 60 + 15 * 60,
        });
    });

    test("there is no Fargate CAD job definition: only the standard Fargate one remains", () => {
        template.resourceCountIs("AWS::Batch::JobDefinition", 2);
        const fargate = Object.entries<any>(
            template.findResources("AWS::Batch::JobDefinition")
        ).filter(([, r]) => r.Properties.PlatformCapabilities !== undefined);
        expect(fargate).toHaveLength(1);
        expect(fargate[0][0]).not.toMatch(/NativeCad/);
    });

    test("the EC2 compute environment holds only the listed GPU instance types, scales to zero and is X86_64", () => {
        const envs = Object.values<any>(template.findResources("AWS::Batch::ComputeEnvironment"));
        const ec2 = envs.filter((e) => e.Properties.ComputeResources.Type === "EC2");
        expect(ec2).toHaveLength(1);
        const resources = ec2[0].Properties.ComputeResources;
        expect(resources.MinvCpus).toBe(0);
        expect(resources.DesiredvCpus).toBe(0);
        expect(resources.MaxvCpus).toBe(128);
        expect(resources.InstanceTypes).toEqual([
            "g5.2xlarge",
            "g5.4xlarge",
            "g5.8xlarge",
            "g6.4xlarge",
        ]);
        for (const type of resources.InstanceTypes) {
            expect(type).toMatch(/^g[56]\./);
        }
        expect(resources.Ec2Configuration).toEqual([{ ImageType: "ECS_AL2023_NVIDIA" }]);
        // The Fargate environment of the standard tier stays, one of each.
        expect(envs).toHaveLength(2);
    });

    test("with no instanceTypes in the config, the defaults config.ts resolves reach the compute environment", () => {
        const resolved = synth("t2852gpudefaults", { native: true, resolveDefaults: true });
        const ec2 = Object.values<any>(
            resolved.findResources("AWS::Batch::ComputeEnvironment")
        ).find((e) => e.Properties.ComputeResources.Type === "EC2");
        expect(ec2.Properties.ComputeResources.InstanceTypes).toEqual([
            ...Config.DEFAULT_NVIDIA_CAD_CONVERTER_INSTANCE_TYPES,
        ]);
    });

    test("the CAD job queue feeds the EC2 compute environment", () => {
        const queues = Object.values<any>(template.findResources("AWS::Batch::JobQueue"));
        expect(queues).toHaveLength(2);
        const gpuQueue = queues.find((q) => /VAMS-GPU-Queue-/.test(JSON.stringify(q)));
        expect(gpuQueue).toBeDefined();
    });

    test("the container log goes to the pipeline's log group with the job definition's name as the prefix", () => {
        const [job] = gpuJobs(template);
        const log = job.Properties.ContainerProperties.LogConfiguration;
        expect(log.LogDriver).toBe("awslogs");
        expect(log.Options["awslogs-stream-prefix"]).toMatch(/^Conversion3dBasicCadJob/);
        expect(JSON.stringify(log.Options["awslogs-group"])).toContain(
            "Conversion3dBasicBatchJobLogGroup"
        );
    });

    test("the job retries a lost instance or an image pull, and ends on anything else", () => {
        const [job] = gpuJobs(template);
        expect(job.Properties.RetryStrategy.Attempts).toBe(3);
        expect(job.Properties.RetryStrategy.EvaluateOnExit).toEqual([
            { Action: "RETRY", OnStatusReason: "Host EC2*" },
            { Action: "RETRY", OnReason: "CannotPullContainerError*" },
            { Action: "EXIT", OnExitCode: "*" },
            { Action: "EXIT", OnStatusReason: "*" },
        ]);
    });

    test("no licence warning in the default mode", () => {
        const stack = stacks["t2852gpu"];
        Annotations.fromStack(stack).hasNoWarning("*", Match.stringLikeRegexp("NVIDIA Platforms"));
    });
});

describe("cpuOnlyWithLicense: the licence warning and the Fargate route", () => {
    synth("t2852cpuwarn", { native: true, cpuOnly: true });

    test("synth carries the warning that CPU-only use may need a licence from NVIDIA", () => {
        Annotations.fromStack(stacks["t2852cpuwarn"]).hasWarning(
            "*",
            "NVIDIA's Product Specific Terms license Omniverse components to run on systems with NVIDIA Platforms; CPU-only use may need a licence from NVIDIA that you obtain first. VAMS does not check it."
        );
    });

    test("it adds no EC2 compute environment and no GPU queue", () => {
        const template = Template.fromStack(stacks["t2852cpuwarn"]);
        const envs = Object.values<any>(template.findResources("AWS::Batch::ComputeEnvironment"));
        expect(envs.filter((e) => e.Properties.ComputeResources.Type === "EC2")).toHaveLength(0);
        expect(JSON.stringify(template.toJSON())).not.toContain("VAMS-GPU-Queue");
    });
});

describe("native CAD on, the default GPU mode: routing, queue and log registration", () => {
    const template = synth("t2852gpuroute", { native: true });
    const gpuJobId = () =>
        Object.entries<any>(template.findResources("AWS::Batch::JobDefinition")).find(
            ([, r]) => r.Properties.PlatformCapabilities === undefined
        )!;

    test("the three CAD states submit to the GPU job definition and the GPU queue, the standard states to the Fargate ones", () => {
        const definition = JSON.stringify(singleStateMachine(template).DefinitionString);
        const [gpuId] = gpuJobId();
        const queues = Object.entries<any>(template.findResources("AWS::Batch::JobQueue"));
        const gpuQueueId = queues.find(([, q]) => /VAMS-GPU-Queue-/.test(JSON.stringify(q)))![0];
        const fargateQueueId = queues.find(([id]) => id !== gpuQueueId)![0];
        const count = (id: string) => definition.split(`{"Ref":"${id}"}`).length - 1;
        expect(count(gpuId)).toBe(3);
        expect(count(gpuQueueId)).toBe(3);
        expect(definition.split(`"${fargateQueueId}"`).length - 1).toBe(3);
    });

    test("each CAD state overrides vCPU and memory with the ladder's sizes", () => {
        const asl = parseAsl(singleStateMachine(template));
        const sizes = [
            "ConversionCadBatchJob",
            "ConversionCadBatchJob8Vcpu",
            "ConversionCadBatchJob16Vcpu",
        ].map((name) => JSON.stringify(asl.States[name].Parameters.ContainerOverrides));
        expect(sizes[0]).toContain("30720");
        expect(sizes[1]).toContain("61440");
        expect(sizes[2]).toContain("122880");
    });

    test("openPipeline and constructPipeline carry the same names as in Fargate mode, and the log prefix matches the job definition", () => {
        const [open] = lambdaEnvironmentsByHandler(template, "openPipeline.lambda_handler");
        expect(open.ENABLE_NATIVE_CAD_INPUT).toBe("true");
        const [construct] = lambdaEnvironmentsByHandler(
            template,
            "constructPipeline.lambda_handler"
        );
        expect(JSON.parse(construct.CAD_BATCH_STATE_NAMES)).toEqual({
            "30720": "ConversionCadBatchJob",
            "61440": "ConversionCadBatchJob8Vcpu",
            "122880": "ConversionCadBatchJob16Vcpu",
        });
        const [, job] = gpuJobId();
        const prefix =
            job.Properties.ContainerProperties.LogConfiguration.Options["awslogs-stream-prefix"];
        // The registered stream prefix is the job definition's own name, the prefix the container logs under.
        expect(construct.CAD_BATCH_JOB_DEFINITION_NAME).toBe(prefix);
        expect(job.Properties.JobDefinitionName).toBe(prefix);
    });

    test("the AutoCAD and Revit switch reaches the GPU job definition as environment", () => {
        const on = synth("t2852gpuar", { native: true, autoCadRevit: true });
        const [job] = Object.values<any>(on.findResources("AWS::Batch::JobDefinition")).filter(
            (r) => r.Properties.PlatformCapabilities === undefined
        );
        const env = Object.fromEntries(
            job.Properties.ContainerProperties.Environment.map((e: any) => [e.Name, e.Value])
        );
        expect(env.ENABLE_AUTOCAD_REVIT_INPUT).toBe("true");
    });

    test("the GPU job role is the standard job's role, so no wider IAM", () => {
        const [, job] = gpuJobId();
        const fargate = Object.values<any>(
            template.findResources("AWS::Batch::JobDefinition")
        ).find((r) => r.Properties.PlatformCapabilities !== undefined);
        expect(job.Properties.ContainerProperties.JobRoleArn).toEqual(
            fargate.Properties.ContainerProperties.JobRoleArn
        );
    });
});
