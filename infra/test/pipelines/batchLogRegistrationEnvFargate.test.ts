/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Fargate Batch pipelines register their container log group as a per-stage log source, and four
 * facts have to agree for the execution log view to show container output: the registered group must
 * be the VAMS-owned vended group the job definition actually writes to through the `awslogs` driver
 * (not Batch's default `/aws/batch/job`, which these job definitions never touch); its ARN must be a
 * form the backend validator accepts; the job definition NAME the producer builds its
 * `<name>/default/` prefix from must be a name derived from that job definition (a raw Ref is the ARN
 * with a revision and matches nothing) AND must equal the job definition's `awslogs-stream-prefix`,
 * so the real stream `<prefix>/default/<task-id>` falls under the registered prefix and
 * `plan_source_read` reads it un-scoped; and the stage name attached must be a state of the
 * synthesized state machine. None of the four fails at synth or at registration — each surfaces only
 * as an empty log source.
 */

import * as path from "path";
import { Template } from "aws-cdk-lib/assertions";
import { Preview3dThumbnailConstruct } from "../../lib/nestedStacks/pipelines/preview/3dThumbnail/constructs/preview3dThumbnail-construct";
import { Conversion3dBasicConstruct } from "../../lib/nestedStacks/pipelines/conversion/3dBasic/constructs/conversion3dBasic-construct";
import { PcPotreeViewerConstruct } from "../../lib/nestedStacks/pipelines/preview/pcPotreeViewer/constructs/pcPotreeViewer-construct";
import { CogConvertConstruct } from "../../lib/nestedStacks/pipelines/conversion/cogConvert/constructs/cogConvert-construct";
import { CoordinateTransformConstruct } from "../../lib/nestedStacks/pipelines/conversion/coordinateTransform/constructs/coordinateTransform-construct";
import { SystemGenAiMetadataConstruct } from "../../lib/nestedStacks/pipelines/system/genAiMetadata/constructs/systemGenAiMetadata-construct";
import { ZipArchiveConstruct } from "../../lib/nestedStacks/pipelines/utility/zipArchive/constructs/zipArchive-construct";
import * as dynamodb from "aws-cdk-lib/aws-dynamodb";
import { VideoSopBomConstruct } from "../../lib/nestedStacks/pipelines/genAi/videoSopBom/constructs/videoSopBom-construct";
import { CadStepAgentConstruct } from "../../lib/nestedStacks/pipelines/genAi/cadStepAgent/constructs/cadStepAgent-construct";
import { makePipelineHarness } from "../support/pipelineConstructHarness";
import { makeMirisUploadHarness } from "../addon/mirisUploadHarness";
import { assetDataCatalogSynth } from "../addon/assetDataCatalog/support/assetDataCatalogSynth";
import {
    declaredStageNames,
    jobDefinitionRefOf,
    lambdaEnvironmentsByHandler,
    parseAsl,
    singleStateMachine,
} from "../support/asl";

const PIPELINE_LOG_GROUP_PREFIX = "/aws/vendedlogs/Pipelines/";
const PRODUCERS = path.resolve(__dirname, "..", "..", "..", "backendPipelines");

/** The environment of the one lambda in the template whose Handler is `handler`. */
export const registeringLambdaEnv = (template: Template, handler: string): Record<string, any> => {
    const envs = lambdaEnvironmentsByHandler(template, handler);
    expect(envs).toHaveLength(1);
    return envs[0];
};

/** `value` derives a job definition NAME from a job definition that exists in the template. */
export const expectDerivedJobDefinitionName = (template: Template, value: any): string => {
    const ref = jobDefinitionRefOf(value);
    expect(ref).toBeDefined();
    expect(template.findResources("AWS::Batch::JobDefinition")[ref!]).toBeDefined();
    return ref!;
};

/**
 * The registered group (`nameValue` / `arnValue`, the producer's `*_LOG_GROUP_NAME` / `_ARN` env) is
 * the vended group the job definition `jobDefinitionId` writes to, and that job definition's stream
 * prefix is its own name — so a stream `<JobDefinitionName>/default/<task-id>` starts with the
 * `<JobDefinitionName>/default/` prefix the producer registers from `nameValue`'s sibling env.
 */
export const expectVendedGroupRegistration = (
    template: Template,
    jobDefinitionId: string,
    nameValue: any,
    arnValue: any
) => {
    // A LogGroup resource's name renders as a Ref and its ARN as GetAtt Arn.
    const groupId = nameValue?.Ref;
    expect(groupId).toBeDefined();
    expect(arnValue).toEqual({ "Fn::GetAtt": [groupId, "Arn"] });

    const group = template.findResources("AWS::Logs::LogGroup")[groupId];
    expect(group).toBeDefined();
    const groupName = JSON.stringify(group.Properties.LogGroupName);
    expect(groupName).toContain(PIPELINE_LOG_GROUP_PREFIX);
    expect(groupName).not.toContain("/aws/batch/job");
    // KMS-encrypted, the property the relocation off Batch's default group was made for.
    expect(group.Properties.KmsKeyId).toBeDefined();

    const jd = template.findResources("AWS::Batch::JobDefinition")[jobDefinitionId].Properties;
    const lc = jd.ContainerProperties.LogConfiguration;
    expect(lc.LogDriver).toBe("awslogs");
    // The container writes to the SAME group the producer registers.
    expect(lc.Options["awslogs-group"]).toEqual({ Ref: groupId });
    // The stream prefix is the physical job definition name, which is what the producer's derived
    // `*_JOB_DEFINITION_NAME` resolves to at deploy time. With the unhashed base name here, the
    // resolved stream would sit outside the registered prefix and every container line be filtered out.
    expect(typeof jd.JobDefinitionName).toBe("string");
    expect(lc.Options["awslogs-stream-prefix"]).toBe(jd.JobDefinitionName);
};

/** Every stage name the producer declares is a state of the synthesized machine. */
export const expectDeclaredStagesInAsl = (template: Template, producerFile: string) => {
    const declared = declaredStageNames(producerFile);
    // Control: a producer that declares nothing would make the loop below assert nothing.
    expect(declared.length).toBeGreaterThan(0);
    const states = Object.keys(parseAsl(singleStateMachine(template)).States);
    for (const name of declared) {
        expect(states).toContain(name);
    }
};

/**
 * The {state name: function logical id} map behind a producer's `{state: functionName}` environment
 * value (a `Stack.toJsonString`), each value checked to be a function of this stack. The producer
 * registers /aws/lambda/<function> for every key, under the key as the stage name, so a missing or
 * misnamed key leaves that state's log out of the run's log view.
 */
const stateFunctionRefs = (template: Template, value: any): Record<string, string> => {
    const parts: any[] =
        typeof value === "string" ? [value] : (value["Fn::Join"] as [string, any[]])[1];
    const tokens: any[] = [];
    const text = parts
        .map((p) => {
            if (typeof p === "string") return p;
            tokens.push(p);
            return `__TOKEN_${tokens.length - 1}__`;
        })
        .join("");
    const names: Record<string, string> = JSON.parse(text);
    const functions = template.findResources("AWS::Lambda::Function");
    return Object.fromEntries(
        Object.entries(names).map(([state, placeholder]) => {
            const match = /^__TOKEN_(\d+)__$/.exec(placeholder);
            expect(match).not.toBeNull();
            const ref = tokens[Number(match![1])].Ref;
            expect(functions[ref]).toBeDefined();
            return [state, ref];
        })
    );
};

/** The states of the single state machine that invoke a Lambda function. */
const lambdaInvokeStates = (template: Template): string[] =>
    Object.entries(parseAsl(singleStateMachine(template)).States)
        .filter(([, s]: [string, any]) => s.Resource?.toString().includes("lambda:invoke"))
        .map(([n]) => n);

describe("preview/3dThumbnail openPipeline registration environment", () => {
    let template: Template;

    beforeAll(() => {
        const h = makePipelineHarness("Preview3dThumbnailEnvStack", (c) => {
            c.app.pipelines.usePreview3dThumbnail.enabled = true;
            c.app.pipelines.usePreview3dThumbnail.autoRegisterWithVAMS = false;
        });
        // The construct IS a NestedStack, so its resources live in its own template.
        const nested = new Preview3dThumbnailConstruct(h.stack, "Preview3dThumbnailPipeline", {
            config: h.config,
            storageResources: h.storage,
            vpc: h.vpc,
            pipelineSubnets: h.subnets,
            pipelineSecurityGroups: h.securityGroups,
            lambdaCommonBaseLayer: h.lambdaCommonBaseLayer,
            importGlobalPipelineWorkflowV2FunctionName: "importGlobalPipelineWorkflow",
        });
        template = Template.fromStack(nested);
    });

    test("registers the vended group its job definition writes to, under the job definition's own stream prefix", () => {
        const env = registeringLambdaEnv(template, "openPipeline.lambda_handler");
        const jobDefinitionId = expectDerivedJobDefinitionName(
            template,
            env.BATCH_JOB_DEFINITION_NAME
        );
        expectVendedGroupRegistration(
            template,
            jobDefinitionId,
            env.BATCH_JOB_LOG_GROUP_NAME,
            env.BATCH_JOB_LOG_GROUP_ARN
        );
    });

    test("every stage name the producer declares is a state of the machine", () => {
        expectDeclaredStagesInAsl(
            template,
            path.join(PRODUCERS, "preview", "3dThumbnail", "lambda", "openPipeline.py")
        );
    });
});

// openPipeline registers the state machine and the converter Lambda; constructPipeline registers the
// container, once the job size (and so the Batch state) is known.
describe("conversion/3dBasic launcher registration environment (Batch tier)", () => {
    let template: Template;

    beforeAll(() => {
        const h = makePipelineHarness("Conversion3dBasicEnvStack", (c) => {
            c.app.pipelines.useConversion3dBasic.autoRegisterWithVAMS = false;
            c.app.pipelines.useConversion3dBasic.batchTier = { enabled: true, maxMemoryGiB: 120 };
            // Native CAD input adds the CAD job definition and the Batch states constructPipeline names.
            c.app.pipelines.useConversion3dBasic.nvidiaCadConverter = {
                enabled: true,
                enableAutoCadRevitInput: false,
                cpuOnlyWithLicense: true,
                useCodeBuild: false,
                instanceTypes: ["g5.4xlarge"],
            };
        });
        const nested = new Conversion3dBasicConstruct(h.stack, "Conversion3dBasicPipeline", {
            config: h.config,
            storageResources: h.storage,
            vpc: h.vpc,
            pipelineSubnets: h.subnets,
            pipelineSecurityGroups: h.securityGroups,
            lambdaCommonBaseLayer: h.lambdaCommonBaseLayer,
            importGlobalPipelineWorkflowV2FunctionName: "importGlobalPipelineWorkflow",
        });
        template = Template.fromStack(nested);
    });

    test("constructPipeline registers the vended group its job definition writes to, under the job definition's own stream prefix", () => {
        const env = registeringLambdaEnv(template, "constructPipeline.lambda_handler");
        const jobDefinitionId = expectDerivedJobDefinitionName(
            template,
            env.BATCH_JOB_DEFINITION_NAME
        );
        expectVendedGroupRegistration(
            template,
            jobDefinitionId,
            env.BATCH_JOB_LOG_GROUP_NAME,
            env.BATCH_JOB_LOG_GROUP_ARN
        );
    });

    test("constructPipeline registers the native CAD job definition's streams under its own derived name", () => {
        const env = registeringLambdaEnv(template, "constructPipeline.lambda_handler");
        const jobDefinitionId = expectDerivedJobDefinitionName(
            template,
            env.CAD_BATCH_JOB_DEFINITION_NAME
        );
        expect(jobDefinitionId).toMatch(/NativeCad/);
        expectVendedGroupRegistration(
            template,
            jobDefinitionId,
            env.BATCH_JOB_LOG_GROUP_NAME,
            env.BATCH_JOB_LOG_GROUP_ARN
        );
    });

    test.each(["openPipeline.py", "constructPipeline.py"])(
        "every stage name %s declares is a state of the machine",
        (producer) => {
            expectDeclaredStagesInAsl(
                template,
                path.join(PRODUCERS, "conversion", "3dBasic", "lambda", producer)
            );
        }
    );
});

describe("preview/pcPotreeViewer openPipeline registration environment", () => {
    let template: Template;

    beforeAll(() => {
        const h = makePipelineHarness("PcPotreeViewerEnvStack", (c) => {
            c.app.pipelines.usePreviewPcPotreeViewer.enabled = true;
            c.app.pipelines.usePreviewPcPotreeViewer.autoRegisterWithVAMS = false;
        });
        const nested = new PcPotreeViewerConstruct(h.stack, "PcPotreeViewerPipeline", {
            config: h.config,
            storageResources: h.storage,
            vpc: h.vpc,
            pipelineSubnets: h.subnets,
            pipelineSecurityGroups: h.securityGroups,
            lambdaCommonBaseLayer: h.lambdaCommonBaseLayer,
            importGlobalPipelineWorkflowV2FunctionName: "importGlobalPipelineWorkflow",
        });
        template = Template.fromStack(nested);
    });

    test("registers one vended group per Batch job definition, each under that job's own stream prefix", () => {
        const env = registeringLambdaEnv(template, "openPipeline.lambda_handler");
        // No shared Batch-default pair: the two jobs write to two groups.
        expect(env.BATCH_JOB_LOG_GROUP_NAME).toBeUndefined();
        expect(env.BATCH_JOB_LOG_GROUP_ARN).toBeUndefined();
        const pdal = expectDerivedJobDefinitionName(template, env.PDAL_JOB_DEFINITION_NAME);
        const potree = expectDerivedJobDefinitionName(template, env.POTREE_JOB_DEFINITION_NAME);
        // Two converters, two job definitions: the same name on both would attribute every PDAL
        // stream to the Potree stage as well.
        expect(pdal).not.toEqual(potree);
        expect(Object.keys(template.findResources("AWS::Batch::JobDefinition"))).toHaveLength(2);
        expectVendedGroupRegistration(
            template,
            pdal,
            env.PDAL_JOB_LOG_GROUP_NAME,
            env.PDAL_JOB_LOG_GROUP_ARN
        );
        expectVendedGroupRegistration(
            template,
            potree,
            env.POTREE_JOB_LOG_GROUP_NAME,
            env.POTREE_JOB_LOG_GROUP_ARN
        );
        expect(env.PDAL_JOB_LOG_GROUP_NAME).not.toEqual(env.POTREE_JOB_LOG_GROUP_NAME);
    });

    test("both stage names the producer declares are states of the machine", () => {
        expectDeclaredStagesInAsl(
            template,
            path.join(PRODUCERS, "preview", "pcPotreeViewer", "lambda", "openPipeline.py")
        );
    });
});

describe("system/genAiMetadata openPipeline registration environment", () => {
    let template: Template;

    beforeAll(() => {
        const h = makePipelineHarness("SystemGenAiMetadataEnvStack", (c) => {
            c.app.pipelines.useSystemGenAiMetadata.enabled = true;
            c.app.pipelines.useSystemGenAiMetadata.autoRegisterWithVAMS = false;
            // The Batch branch, and with it the container log source, exists on this sub-flag only.
            c.app.pipelines.useSystemGenAiMetadata.useFargateRenderer = true;
        });
        const nested = new SystemGenAiMetadataConstruct(h.stack, "SystemGenAiMetadataPipeline", {
            config: h.config,
            storageResources: h.storage,
            vpc: h.vpc,
            pipelineSubnets: h.subnets,
            pipelineSecurityGroups: h.securityGroups,
            lambdaCommonBaseLayer: h.lambdaCommonBaseLayer,
            importGlobalPipelineWorkflowV2FunctionName: "importGlobalPipelineWorkflow",
        });
        template = Template.fromStack(nested);
    });

    test("registers the render job's vended group under the job definition's own stream prefix", () => {
        const env = registeringLambdaEnv(template, "openPipeline.lambda_handler");
        const jobDefinitionId = expectDerivedJobDefinitionName(
            template,
            env.BATCH_JOB_DEFINITION_NAME
        );
        expectVendedGroupRegistration(
            template,
            jobDefinitionId,
            env.BATCH_JOB_LOG_GROUP_NAME,
            env.BATCH_JOB_LOG_GROUP_ARN
        );
    });

    test("the stage name the producer declares is a state of the machine", () => {
        expectDeclaredStagesInAsl(
            template,
            path.join(PRODUCERS, "system", "genAiMetadata", "lambda", "openPipeline.py")
        );
    });

    test("names each Lambda state's function under that state's name", () => {
        // openPipeline registers /aws/lambda/<function> for every key of this map, under the key as the
        // stage name, so the keys must be its declared Lambda state names and each value a function of
        // this stack. A missing or misnamed key leaves that branch's log out of the run's log view.
        const env = registeringLambdaEnv(template, "openPipeline.lambda_handler");
        const names = stateFunctionRefs(template, env.ANALYSIS_FUNCTION_NAMES);
        const producer = path.join(
            PRODUCERS,
            "system",
            "genAiMetadata",
            "lambda",
            "openPipeline.py"
        );
        const lambdaStates = declaredStageNames(producer).filter((n) => n !== "FargateRenderJob");
        expect(lambdaStates.length).toBe(8);
        expect(Object.keys(names).sort()).toEqual([...lambdaStates].sort());
        // The map covers every Lambda the state machine invokes, so no branch is left unregistered.
        const invoked = lambdaInvokeStates(template);
        expect(invoked.length).toBeGreaterThan(0);
        for (const state of invoked) {
            expect(Object.keys(names)).toContain(state);
        }
    });

    test("without the Fargate renderer the registering lambda names no container group", () => {
        const h = makePipelineHarness("SystemGenAiMetadataLambdaOnlyEnvStack", (c) => {
            c.app.pipelines.useSystemGenAiMetadata.enabled = true;
            c.app.pipelines.useSystemGenAiMetadata.autoRegisterWithVAMS = false;
            c.app.pipelines.useSystemGenAiMetadata.useFargateRenderer = false;
        });
        const nested = new SystemGenAiMetadataConstruct(h.stack, "SystemGenAiMetadataPipeline", {
            config: h.config,
            storageResources: h.storage,
            vpc: h.vpc,
            pipelineSubnets: h.subnets,
            pipelineSecurityGroups: h.securityGroups,
            lambdaCommonBaseLayer: h.lambdaCommonBaseLayer,
            importGlobalPipelineWorkflowV2FunctionName: "importGlobalPipelineWorkflow",
        });
        const env = registeringLambdaEnv(Template.fromStack(nested), "openPipeline.lambda_handler");
        expect(env.BATCH_JOB_LOG_GROUP_NAME).toBeUndefined();
        expect(env.BATCH_JOB_LOG_GROUP_ARN).toBeUndefined();
        expect(env.BATCH_JOB_DEFINITION_NAME).toBeUndefined();
        // The producer's BATCH_STATE_NAME literal still names FargateRenderJob, which this ASL lacks;
        // the absent env above is what keeps that container entry out of the registration.
    });
});

describe("conversion/cogConvert registration environment and state machine logging", () => {
    let template: Template;

    beforeAll(() => {
        const h = makePipelineHarness("CogConvertEnvStack", (c) => {
            c.app.pipelines.useCogConversion.enabled = true;
            // Sources the container image from an ECR repository instead of a local Docker build.
            c.app.pipelines.useCogConversion.useCodeBuild = true;
            c.app.pipelines.useCogConversion.autoRegisterWithVAMS = false;
        });
        new CogConvertConstruct(h.stack, "CogConvertPipeline", {
            config: h.config,
            vpc: h.vpc,
            pipelineSubnets: h.subnets,
            pipelineSecurityGroups: h.securityGroups,
            lambdaCommonBaseLayer: h.lambdaCommonBaseLayer,
            assetAuxiliaryBucket: h.assetAuxiliaryBucket,
            storageResources: h.storage,
            kmsKey: h.kmsKey,
            importGlobalPipelineWorkflowV2FunctionName: "importGlobalPipelineWorkflow",
        });
        template = Template.fromStack(h.stack);
    });

    test("the job-submitting lambda registers the vended group beside its job definition name", () => {
        const env = registeringLambdaEnv(template, "executeBatchJob.lambda_handler");
        const jobDefinitionId = expectDerivedJobDefinitionName(template, env.BATCH_JOB_DEFINITION);
        expectVendedGroupRegistration(
            template,
            jobDefinitionId,
            env.BATCH_JOB_LOG_GROUP_NAME,
            env.BATCH_JOB_LOG_GROUP_ARN
        );
    });

    test("the stage the producer declares is a state of the machine", () => {
        expectDeclaredStagesInAsl(
            template,
            path.join(PRODUCERS, "conversion", "cogConvert", "lambda", "executeBatchJob.py")
        );
    });

    test("openPipeline names the function of each Lambda state, and every Lambda state is named", () => {
        const producer = path.join(
            PRODUCERS,
            "conversion",
            "cogConvert",
            "lambda",
            "openPipeline.py"
        );
        expectDeclaredStagesInAsl(template, producer);
        const env = registeringLambdaEnv(template, "openPipeline.lambda_handler");
        const refs = stateFunctionRefs(template, env.STATE_FUNCTION_NAMES);
        expect(Object.keys(refs)).toEqual(declaredStageNames(producer));
        expect(lambdaInvokeStates(template).sort()).toEqual(Object.keys(refs).sort());
        // Each state's group is that state's own function.
        const functions = template.findResources("AWS::Lambda::Function");
        const handlers = Object.fromEntries(
            Object.entries(refs).map(([state, ref]) => [state, functions[ref].Properties.Handler])
        );
        expect(handlers).toEqual({
            ConstructPipelineTask: "constructPipeline.lambda_handler",
            CogConvertBatchJob: "executeBatchJob.lambda_handler",
            PipelineEndTask: "pipelineEnd.lambda_handler",
        });
    });

    test("the batch task hands its Lambda both of the run's ids", () => {
        const states = parseAsl(singleStateMachine(template)).States;
        expect(states.CogConvertBatchJob.Parameters.Payload).toMatchObject({
            "orchestrationEventPrefix.$": "$.orchestrationEventPrefix",
            "workflowExecutionId.$": "$.workflowExecutionId",
        });
    });

    test("the state machine logs every event without execution data (the input carries the task token)", () => {
        const configuration = singleStateMachine(template).LoggingConfiguration;
        expect(configuration.Level).toBe("ALL");
        expect(configuration.IncludeExecutionData).toBe(false);
    });
});

describe("conversion/coordinateTransform executeBatchJob registration environment", () => {
    let template: Template;

    beforeAll(() => {
        const h = makePipelineHarness("CoordTransformEnvStack", (c) => {
            c.app.pipelines.useConversionCoordinateTransform.enabled = true;
            // Sources the container image from an ECR repository instead of a local Docker build.
            c.app.pipelines.useConversionCoordinateTransform.useCodeBuild = true;
            c.app.pipelines.useConversionCoordinateTransform.autoRegisterWithVAMS = false;
        });
        new CoordinateTransformConstruct(h.stack, "CoordinateTransformPipeline", {
            config: h.config,
            vpc: h.vpc,
            pipelineSubnets: h.subnets,
            pipelineSecurityGroups: h.securityGroups,
            lambdaCommonBaseLayer: h.lambdaCommonBaseLayer,
            assetAuxiliaryBucket: h.assetAuxiliaryBucket,
            storageResources: h.storage,
            kmsKey: h.kmsKey,
            importGlobalPipelineWorkflowV2FunctionName: "importGlobalPipelineWorkflow",
        });
        template = Template.fromStack(h.stack);
    });

    test("the job-submitting lambda registers the vended group beside its job definition name", () => {
        const env = registeringLambdaEnv(template, "executeBatchJob.lambda_handler");
        const jobDefinitionId = expectDerivedJobDefinitionName(template, env.BATCH_JOB_DEFINITION);
        expectVendedGroupRegistration(
            template,
            jobDefinitionId,
            env.BATCH_JOB_LOG_GROUP_NAME,
            env.BATCH_JOB_LOG_GROUP_ARN
        );
    });

    test("the stage the producer declares is a state of the machine", () => {
        expectDeclaredStagesInAsl(
            template,
            path.join(
                PRODUCERS,
                "conversion",
                "coordinateTransform",
                "lambda",
                "executeBatchJob.py"
            )
        );
    });
});

describe("utility/zipArchive executeBatchJob registration environment", () => {
    let template: Template;

    beforeAll(() => {
        const h = makePipelineHarness("ZipArchiveEnvStack", (c) => {
            c.app.pipelines.useZipDownloads.enabled = true;
        });
        // The zipArchive job writes its status to the zip job table and reads asset file versions.
        (h.storage as any).dynamo = {
            zipDownloadRequestsStorageTable: new dynamodb.Table(h.stack, "ZipTable", {
                partitionKey: { name: "userId", type: dynamodb.AttributeType.STRING },
            }),
            assetFileVersionsStorageTable: new dynamodb.Table(h.stack, "FileVersionsTable", {
                partitionKey: { name: "pk", type: dynamodb.AttributeType.STRING },
            }),
        };
        new ZipArchiveConstruct(h.stack, "ZipArchivePipeline", {
            config: h.config,
            vpc: h.vpc,
            pipelineSubnets: h.subnets,
            pipelineSecurityGroups: h.securityGroups,
            lambdaCommonBaseLayer: h.lambdaCommonBaseLayer,
            assetAuxiliaryBucket: h.assetAuxiliaryBucket,
            storageResources: h.storage,
            kmsKey: h.kmsKey,
            importGlobalPipelineWorkflowV2FunctionName: "importGlobalPipelineWorkflow",
        });
        template = Template.fromStack(h.stack);
    });

    test("the job-submitting lambda registers the vended group beside its job definition name", () => {
        const env = registeringLambdaEnv(template, "executeBatchJob.lambda_handler");
        const jobDefinitionId = expectDerivedJobDefinitionName(template, env.BATCH_JOB_DEFINITION);
        expectVendedGroupRegistration(
            template,
            jobDefinitionId,
            env.BATCH_JOB_LOG_GROUP_NAME,
            env.BATCH_JOB_LOG_GROUP_ARN
        );
    });

    test("the stage the producer declares is a state of the machine", () => {
        expectDeclaredStagesInAsl(
            template,
            path.join(PRODUCERS, "utility", "zipArchive", "lambda", "executeBatchJob.py")
        );
    });
});

describe("genAi/videoSopBom openPipeline registration environment", () => {
    let template: Template;

    beforeAll(() => {
        const h = makePipelineHarness("VideoSopBomEnvStack", (c) => {
            c.app.pipelines.useGenAiVideoSopBom.enabled = true;
            // Sources the container image from an ECR repository instead of a local Docker build.
            c.app.pipelines.useGenAiVideoSopBom.useCodeBuild = true;
            c.app.pipelines.useGenAiVideoSopBom.autoRegisterWithVAMS = false;
        });
        new VideoSopBomConstruct(h.stack, "VideoSopBomPipeline", {
            config: h.config,
            vpc: h.vpc,
            pipelineSubnets: h.subnets,
            pipelineSecurityGroups: h.securityGroups,
            lambdaCommonBaseLayer: h.lambdaCommonBaseLayer,
            assetAuxiliaryBucket: h.assetAuxiliaryBucket,
            storageResources: h.storage,
            kmsKey: h.kmsKey,
            importGlobalPipelineWorkflowV2FunctionName: "importGlobalPipelineWorkflow",
        });
        template = Template.fromStack(h.stack);
    });

    test("registers the vended group its job definition writes to, under the job definition's own stream prefix", () => {
        const env = registeringLambdaEnv(template, "openPipeline.lambda_handler");
        const jobDefinitionId = expectDerivedJobDefinitionName(
            template,
            env.BATCH_JOB_DEFINITION_NAME
        );
        expectVendedGroupRegistration(
            template,
            jobDefinitionId,
            env.BATCH_JOB_LOG_GROUP_NAME,
            env.BATCH_JOB_LOG_GROUP_ARN
        );
    });

    test("the stage the producer declares is a state of the machine", () => {
        expectDeclaredStagesInAsl(
            template,
            path.join(PRODUCERS, "genAi", "videoSopBom", "lambda", "openPipeline.py")
        );
    });
});

describe("genAi/cadStepAgent (fargate runtime) executeBatchJob registration environment", () => {
    let template: Template;

    beforeAll(() => {
        const h = makePipelineHarness("CadStepAgentEnvStack", (c) => {
            c.app.pipelines.useGenAiCadStepAgent.enabled = true;
            c.app.pipelines.useGenAiCadStepAgent.runtime = "fargate";
            // Sources the container image from an ECR repository instead of a local Docker build.
            c.app.pipelines.useGenAiCadStepAgent.useCodeBuild = true;
            c.app.pipelines.useGenAiCadStepAgent.autoRegisterWithVAMS = false;
        });
        new CadStepAgentConstruct(h.stack, "CadStepAgentPipeline", {
            config: h.config,
            vpc: h.vpc,
            pipelineSubnets: h.subnets,
            pipelineSecurityGroups: h.securityGroups,
            lambdaCommonBaseLayer: h.lambdaCommonBaseLayer,
            assetAuxiliaryBucket: h.assetAuxiliaryBucket,
            storageResources: h.storage,
            kmsKey: h.kmsKey,
            importGlobalPipelineWorkflowV2FunctionName: "importGlobalPipelineWorkflow",
        });
        template = Template.fromStack(h.stack);
    });

    test("the job-submitting lambda registers the vended group beside its job definition name", () => {
        const env = registeringLambdaEnv(template, "executeBatchJob.lambda_handler");
        const jobDefinitionId = expectDerivedJobDefinitionName(template, env.BATCH_JOB_DEFINITION);
        expectVendedGroupRegistration(
            template,
            jobDefinitionId,
            env.BATCH_JOB_LOG_GROUP_NAME,
            env.BATCH_JOB_LOG_GROUP_ARN
        );
    });

    test("the stage the producer declares is a state of the machine", () => {
        // The template holds two state machines: the pipeline's and the image-build Provider's
        // isComplete waiter. The declared stage belongs to the pipeline's.
        const machines = Object.entries(template.findResources("AWS::StepFunctions::StateMachine"));
        expect(machines.map(([id]) => id).some((id) => /waiterstatemachine/i.test(id))).toBe(true);
        const pipelineMachines = machines.filter(([id]) => !/waiterstatemachine/i.test(id));
        expect(pipelineMachines).toHaveLength(1);
        const declared = declaredStageNames(
            path.join(PRODUCERS, "genAi", "cadStepAgent", "lambda", "executeBatchJob.py")
        );
        expect(declared.length).toBeGreaterThan(0);
        const states = Object.keys(parseAsl((pipelineMachines[0][1] as any).Properties).States);
        for (const name of declared) {
            expect(states).toContain(name);
        }
    });
});

describe("addon/conversion/mirisUpload openPipeline registration environment", () => {
    let template: Template;

    beforeAll(() => {
        // With a customer managed key, so the vended group's encryption is asserted as for the peers.
        const h = makeMirisUploadHarness("MirisUploadEnvStack", { kms: true });
        template = Template.fromStack(h.stack);
    });

    test("registers the vended group its job definition writes to, under the job definition's own stream prefix", () => {
        const env = registeringLambdaEnv(template, "openPipeline.lambda_handler");
        const jobDefinitionId = expectDerivedJobDefinitionName(
            template,
            env.BATCH_JOB_DEFINITION_NAME
        );
        expectVendedGroupRegistration(
            template,
            jobDefinitionId,
            env.BATCH_JOB_LOG_GROUP_NAME,
            env.BATCH_JOB_LOG_GROUP_ARN
        );
    });

    test("the stage the producer declares is a state of the machine", () => {
        expectDeclaredStagesInAsl(
            template,
            path.join(PRODUCERS, "addon", "conversion", "mirisUpload", "lambda", "openPipeline.py")
        );
    });
});

describe("addon/assetDataCatalog catalog openPipeline registration environment", () => {
    let template: Template;

    beforeAll(() => {
        // GovCloud ships the deployment key on, so the vended group carries the KmsKeyId the peers assert.
        const s = assetDataCatalogSynth("govcloud", {
            mutate: (c: any) => {
                c.app.useGlobalVpc.enabled = true;
                c.app.addons.useAssetDataCatalog.catalog.useFargateExtractor = true;
            },
            mutateKey: "assetDataCatalogFargate",
        });
        const entry = Object.entries(s.templates).find(([name]) =>
            /AssetDataCatalogBuilderNestedStack/.test(name)
        );
        expect(entry).toBeDefined();
        template = Template.fromJSON(entry![1]);
    }, 900_000);

    test("registers the vended group its job definition writes to, under the job definition's own stream prefix", () => {
        const env = registeringLambdaEnv(template, "openPipeline.lambda_handler");
        const jobDefinitionId = expectDerivedJobDefinitionName(
            template,
            env.BATCH_JOB_DEFINITION_NAME
        );
        expectVendedGroupRegistration(
            template,
            jobDefinitionId,
            env.BATCH_JOB_LOG_GROUP_NAME,
            env.BATCH_JOB_LOG_GROUP_ARN
        );
    });

    test("the stages the producer declares are states of the machine", () => {
        expectDeclaredStagesInAsl(
            template,
            path.join(PRODUCERS, "system", "assetDataCatalog", "lambda", "openPipeline.py")
        );
    });
});
