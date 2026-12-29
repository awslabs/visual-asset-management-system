/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Least-privilege and VPC-endpoint gating checks for the shared security helper, the VPC
 * builder, and the core stack's nested-stack dependency graph.
 */

import * as fs from "fs";
import * as path from "path";
import * as cdk from "aws-cdk-lib";
import * as dynamodb from "aws-cdk-lib/aws-dynamodb";
import * as lambda from "aws-cdk-lib/aws-lambda";
import * as logs from "aws-cdk-lib/aws-logs";
import { Template } from "aws-cdk-lib/assertions";
import * as Config from "../../config/config";
import * as Service from "../../lib/helper/service-helper";
import { VPCBuilderNestedStack } from "../../lib/nestedStacks/vpc/vpcBuilder-nestedStack";
import { setupSecurityAndLoggingEnvironmentAndPermissions } from "../../lib/helper/security";
import { storageResources } from "../../lib/nestedStacks/storage/storageBuilder-nestedStack";
import commercialTemplate from "../../config/config.template.commercial.json";
import { newTestApp } from "../support/testApp";

/** Commercial-template config with a fixed synth environment. */
const createMockConfig = (): Config.Config => {
    const config = JSON.parse(JSON.stringify(commercialTemplate)) as Config.Config;
    config.env.account = "123456789012";
    config.env.region = "us-east-1";
    config.env.partition = "aws";
    config.env.coreStackName = "vams-test-us-east-1";
    config.env.loadContextIgnoreVPCStacks = false;
    config.app.baseStackName = "vams-test";
    config.app.useWaf = false;
    config.app.addStackCloudTrailLogs = false;
    config.app.openSearch.useServerless.enabled = false;
    config.app.openSearch.useProvisioned.enabled = false;
    config.app.useLocationService.enabled = false;
    config.app.useGlobalVpc.enabled = true;
    config.app.useGlobalVpc.addVpcEndpoints = true;
    config.enableCdkNag = false;
    config.dockerDefaultPlatform = "";
    config.s3AdditionalBucketPolicyJSON = undefined;
    config.iamRoleCustomizationJSON = undefined;
    config.resourceNamesSSMParamPrefix = "/vams-test-us-east-1/resourceNames";
    return config;
};

/** Synthesizes the VPC builder alone and returns its interface-endpoint service names. */
const synthVpcEndpointServices = (config: Config.Config): string[] => {
    Service.SetConfig(config);
    const app = newTestApp();
    const parent = new cdk.Stack(app, "ParentStack", {
        env: { account: config.env.account, region: config.env.region },
    });
    const vpcStack = new VPCBuilderNestedStack(parent, "VPCBuilder", { config });
    const endpoints = Template.fromStack(vpcStack).findResources("AWS::EC2::VPCEndpoint");
    return Object.values(endpoints).map((e: any) => JSON.stringify(e.Properties.ServiceName));
};

describe("Deadline Cloud VPC interface endpoint gating", () => {
    // The job-callback lambda is the only in-VPC caller of the Deadline management API, and it
    // is placed in the VPC only under useForAllLambdas. Creating the endpoint otherwise bills
    // one ENI per AZ with no consumer.
    test("is not created when lambdas do not run in the VPC", () => {
        const config = createMockConfig();
        config.app.pipelines.deadlineCloudExecutionTypeEnabled = true;
        config.app.useGlobalVpc.useForAllLambdas = false;
        const services = synthVpcEndpointServices(config);
        expect(services.filter((s) => s.includes("deadline"))).toHaveLength(0);
    });

    test("is created when the execution type is enabled and lambdas run in the VPC", () => {
        const config = createMockConfig();
        config.app.pipelines.deadlineCloudExecutionTypeEnabled = true;
        config.app.useGlobalVpc.useForAllLambdas = true;
        const services = synthVpcEndpointServices(config);
        expect(services.filter((s) => s.includes("deadline.management"))).toHaveLength(1);
    });

    test("is not created when the execution type is disabled", () => {
        const config = createMockConfig();
        config.app.pipelines.deadlineCloudExecutionTypeEnabled = false;
        config.app.useGlobalVpc.useForAllLambdas = true;
        const services = synthVpcEndpointServices(config);
        expect(services.filter((s) => s.includes("deadline"))).toHaveLength(0);
    });
});

describe("Bedrock Runtime and Transcribe VPC interface endpoint gating", () => {
    // The video SOP/BOM Batch container calls Amazon Bedrock Runtime and Amazon Transcribe from the
    // isolated subnets, which have no NAT, so both endpoints key on that pipeline's flag alone. The
    // SYSTEM GenAI metadata pipeline's Bedrock callers are Lambdas that are in the VPC only under
    // useForAllLambdas, so its half of the Bedrock gate keeps that condition. Vector search is off in
    // every case so the search Lambda's placement does not contribute to the gate.
    const servicesFor = (mutate: (c: Config.Config) => void): string[] => {
        const config = createMockConfig();
        config.app.vectorSearch.enabled = false;
        mutate(config);
        return synthVpcEndpointServices(config);
    };
    // Service names are JSON-stringified, so the closing quote pins the exact suffix: `.transcribe"`
    // does not match `transcribestreaming`, `.bedrock-runtime"` does not match `bedrock-runtime-fips`.
    const count = (services: string[], suffix: string): number =>
        services.filter((s) => s.includes(`.${suffix}"`)).length;

    test("both are created for the video SOP/BOM pipeline with lambdas outside the VPC", () => {
        const services = servicesFor((c) => {
            c.app.pipelines.useGenAiVideoSopBom.enabled = true;
            c.app.pipelines.useSystemGenAiMetadata.enabled = false;
            c.app.useGlobalVpc.useForAllLambdas = false;
        });
        expect(count(services, "transcribe")).toBe(1);
        expect(count(services, "bedrock-runtime")).toBe(1);
        expect(count(services, "rekognition")).toBe(0);
    });

    test("[control] the SYSTEM GenAI pipeline with in-VPC lambdas keeps Bedrock", () => {
        // The positive control for the Lambda path: the widened gate must still create what the
        // Lambda-gated gate created, and the Transcribe endpoint must not ride along.
        const services = servicesFor((c) => {
            c.app.pipelines.useGenAiVideoSopBom.enabled = false;
            c.app.pipelines.useSystemGenAiMetadata.enabled = true;
            c.app.useGlobalVpc.useForAllLambdas = true;
        });
        expect(count(services, "bedrock-runtime")).toBe(1);
        expect(count(services, "transcribe")).toBe(0);
    });

    test("the widened gate does not create Bedrock for the SYSTEM GenAI pipeline alone", () => {
        // Pins that the OR did not loosen the Lambda half: with lambdas outside the VPC the analysis
        // Lambdas reach Bedrock over the public endpoint and an interface endpoint has no consumer.
        const services = servicesFor((c) => {
            c.app.pipelines.useGenAiVideoSopBom.enabled = false;
            c.app.pipelines.useSystemGenAiMetadata.enabled = true;
            c.app.useGlobalVpc.useForAllLambdas = false;
        });
        expect(count(services, "bedrock-runtime")).toBe(0);
        expect(count(services, "transcribe")).toBe(0);
    });

    test("neither is created when both pipelines are disabled", () => {
        const services = servicesFor((c) => {
            c.app.pipelines.useGenAiVideoSopBom.enabled = false;
            c.app.pipelines.useSystemGenAiMetadata.enabled = false;
            c.app.useGlobalVpc.useForAllLambdas = true;
        });
        expect(count(services, "bedrock-runtime")).toBe(0);
        expect(count(services, "transcribe")).toBe(0);
    });
});

describe("Batch/ECS/Fargate pipeline VPC condition blocks", () => {
    // The three condition blocks are subnet creation (the shared predicate in lib/helper/vpcSubnetLayout.ts), the Batch/ECR endpoint block, and the ECS
    // endpoint block. Which of them a Batch/ECS/Fargate pipeline flag appears in is set out below.
    const source = fs.readFileSync(
        path.join(__dirname, "..", "../lib/nestedStacks/vpc/vpcBuilder-nestedStack.ts"),
        "utf8"
    );

    /**
     * Which blocks a pipeline belongs in depends on the subnets its compute runs in, not on whether it
     * uses Batch. A pipeline placed in PRIVATE subnets needs all three; one placed in ISOLATED subnets
     * needs only the endpoint block, and listing it in the other two creates a NAT gateway per
     * Availability Zone plus an ECS control-plane endpoint that its tasks never use.
     *
     * The split is read from `pipelineBuilder-nestedStack.ts`, which passes either
     * `pipelineNetwork.privateSubnets.pipeline` or `pipelineNetwork.isolatedSubnets.pipeline`.
     */
    const privateSubnetBatchFlags = [
        "useRapidPipeline.useEcs",
        "useRapidPipeline.useEks",
        "useModelOps",
        "useSplatToolbox",
        "useNvidiaCosmos",
        "useNvidiaCosmos3",
        "useNvidiaFoundationFlow",
        "useNvidiaGr00t",
    ];

    const isolatedSubnetBatchFlags = [
        "useConversionCoordinateTransform",
        "useCogConversion",
        "usePreviewPcPotreeViewer",
        "usePreview3dThumbnail",
        "useSystemGenAiMetadata.useFargateRenderer",
        "useGenAiVideoSopBom",
        // The zipArchive system pipeline of Download as Zip.
        "useZipDownloads",
        // The 3D Basic Conversion AWS Batch tier (batchTier.enabled): the Lambda function is unchanged.
        "useConversion3dBasic.batchTier",
    ];

    // The private and public subnet condition lives in one shared predicate (#2581).
    const layoutSource = fs.readFileSync(
        path.join(__dirname, "..", "../lib/helper/vpcSubnetLayout.ts"),
        "utf8"
    );
    const predicateStart = layoutSource.indexOf("export function vpcHasPrivateAndPublicSubnets");
    // The three blocks, keyed by an anchor unique to each.
    const blocks = (() => {
        const subnetBlock = layoutSource.slice(
            predicateStart,
            layoutSource.indexOf("\n}\n", predicateStart)
        );
        const batchStart = source.indexOf('"BatchEndpoint"');
        const batchBlock = source.slice(source.lastIndexOf("if (", batchStart), batchStart);
        const ecsStart = source.indexOf("const needsEcsIsolated");
        const ecsBlock = source.slice(source.indexOf("const needsEcsPrivate"), ecsStart);
        return { subnetBlock, batchBlock, ecsBlock };
    })();

    test.each(Object.entries(blocks))("%s is non-empty", (_name, block) => {
        expect(block.length).toBeGreaterThan(0);
    });

    test.each(privateSubnetBatchFlags)(
        "%s runs in private subnets, so it appears in all three condition blocks",
        (flag) => {
            expect(blocks.subnetBlock).toContain(flag);
            expect(blocks.batchBlock).toContain(flag);
            expect(blocks.ecsBlock).toContain(flag);
        }
    );

    test.each(isolatedSubnetBatchFlags)(
        "%s runs in isolated subnets, so it appears in the endpoint block ONLY",
        (flag) => {
            // The endpoint block is what its Fargate tasks actually need — Batch, ECR API, ECR Docker.
            // Present is the load-bearing half: without it the tasks cannot pull their image, which is
            // a silent break far worse than the wasted NAT gateway the other two assertions prevent.
            expect(blocks.batchBlock).toContain(flag);
            expect(blocks.subnetBlock).not.toContain(flag);
            expect(blocks.ecsBlock).not.toContain(flag);
        }
    );

    // IsaacLab runs Batch on EC2 in isolated subnets, so it is gated separately in the ECS
    // block (needsEcsIsolated) rather than in needsEcsPrivate.
    test("useIsaacLabTraining appears in the subnet and Batch blocks", () => {
        expect(blocks.subnetBlock).toContain("useIsaacLabTraining");
        expect(blocks.batchBlock).toContain("useIsaacLabTraining");
        expect(source).toContain(
            "needsEcsIsolated = props.config.app.pipelines.useIsaacLabTraining"
        );
    });

    // The GenAI CAD STEP agent's placement follows its runtime: on `fargate` its Batch compute is in
    // the private subnets (all three blocks), on `agentcore` the container runs outside the VPC and only
    // its Lambdas are in the isolated subnets (no block). So the flag is in each block only together
    // with the fargate runtime, and the AgentCore data-plane endpoint is gated on the other runtime.
    test("useGenAiCadStepAgent appears in all three blocks, each time only with the fargate runtime", () => {
        const fargateGate =
            /useGenAiCadStepAgent\?\.enabled &&\s+(?:props\.)?config\.app\.pipelines\.useGenAiCadStepAgent\.runtime === "fargate"/;
        for (const block of Object.values(blocks)) {
            expect(block).toMatch(fargateGate);
            expect(block.match(/useGenAiCadStepAgent\?\.enabled/g)).toHaveLength(1);
        }
        const agentCore = source.indexOf('"BedrockAgentCoreEndpoint"');
        expect(agentCore).toBeGreaterThan(0);
        expect(source.slice(source.lastIndexOf("if (", agentCore), agentCore)).toMatch(
            /useForAllLambdas &&\s+props\.config\.app\.pipelines\.useGenAiCadStepAgent\?\.enabled &&\s+props\.config\.app\.pipelines\.useGenAiCadStepAgent\.runtime === "agentcore"/
        );
    });
});

describe("core stack nested-stack dependencies", () => {
    // Every Lambda-bearing nested stack resolves resource names from the SSM parameters
    // published by ResourceNamesBuilder, so each must declare that dependency explicitly.
    const source = fs.readFileSync(path.join(__dirname, "..", "../lib/core-stack.ts"), "utf8");

    // Source text is matched with the comment lines stripped, so a dependency that has been
    // commented out cannot satisfy the assertion.
    const activeLines: string[] = source
        .split(/\r?\n/)
        .filter((line: string) => !line.trim().startsWith("//"));
    const activeSource = activeLines.join("\n");

    test.each([
        "authBuilderNestedStack",
        "apiBuilderNestedStack",
        "apiBuilder2NestedStack",
        "apiBuilder3NestedStack",
        "searchBuilderNestedStack",
        "addonBuilderNestedStack",
        "customBuilderNestedStack",
    ])("%s depends on resourceNamesNestedStack", (stackVar) => {
        // Matched on the current spelling: Stack#addDependency is deprecated in favour of
        // addStackDependency, and asserting the old name would fail a correct migration.
        expect(activeSource).toContain(`${stackVar}.addStackDependency(resourceNamesNestedStack)`);
    });

    test("no deprecated Stack#addDependency call remains", () => {
        // The rename is only complete if nothing still uses the deprecated spelling. node-level
        // construct dependencies (`x.node.addDependency`) are a different, non-deprecated API.
        const deprecated = activeLines.filter((line: string) =>
            /(?<!node)\.addDependency\(/.test(line)
        );
        expect(deprecated).toEqual([]);
    });

    // The V2 vamsSchema registration custom resources invoke the import lambda built in
    // ApiBuilder2.
    test("pipelineBuilderNestedStack depends on apiBuilder2NestedStack", () => {
        expect(source).toContain(
            "pipelineBuilderNestedStack.addStackDependency(apiBuilder2NestedStack)"
        );
    });

    // The system-workflow launcher built in SearchBuilder invokes the execute-workflow Lambda built in
    // ApiBuilder2 by name; ApiBuilder2 consumes nothing from Search, so the arrow is acyclic.
    test("searchBuilderNestedStack depends on apiBuilder2NestedStack", () => {
        expect(activeSource).toContain(
            "searchBuilderNestedStack.addStackDependency(apiBuilder2NestedStack)"
        );
    });
});

describe("setupSecurityAndLoggingEnvironmentAndPermissions", () => {
    const buildLambdaWithAuthGrants = () => {
        const app = newTestApp();
        const stack = new cdk.Stack(app, "GrantStack");
        const table = (id: string) =>
            new dynamodb.Table(stack, id, {
                partitionKey: { name: "pk", type: dynamodb.AttributeType.STRING },
            });
        const logGroup = (id: string) => new logs.LogGroup(stack, id);
        const fun = new lambda.Function(stack, "Fn", {
            runtime: lambda.Runtime.PYTHON_3_12,
            handler: "index.handler",
            code: lambda.Code.fromInline("def handler(e, c): pass"),
        });
        const resources = {
            dynamo: {
                authEntitiesStorageTable: table("AuthEntitiesTable"),
                constraintsStorageTable: table("ConstraintsTable"),
                userRolesStorageTable: table("UserRolesTable"),
                rolesStorageTable: table("RolesTable"),
            },
            cloudWatchAuditLogGroups: {
                authentication: logGroup("AuthenticationAuditLogGroup"),
                authorization: logGroup("AuthorizationAuditLogGroup"),
                fileUpload: logGroup("FileUploadAuditLogGroup"),
                fileDownload: logGroup("FileDownloadAuditLogGroup"),
                fileDownloadStreamed: logGroup("FileDownloadStreamedAuditLogGroup"),
                authOther: logGroup("AuthOtherAuditLogGroup"),
                authChanges: logGroup("AuthChangesAuditLogGroup"),
                actions: logGroup("ActionsAuditLogGroup"),
                errors: logGroup("ErrorsAuditLogGroup"),
            },
        } as unknown as storageResources;

        setupSecurityAndLoggingEnvironmentAndPermissions(fun, resources);
        return { stack, resources };
    };

    // Collects the logical IDs referenced as Resource on every dynamodb:GetItem statement.
    const dynamoReadResourceRefs = (template: Template): string[] => {
        const policies = template.findResources("AWS::IAM::Policy");
        const refs: string[] = [];
        for (const policy of Object.values(policies) as any[]) {
            for (const statement of policy.Properties.PolicyDocument.Statement) {
                const actions = ([] as string[]).concat(statement.Action ?? []);
                if (!actions.some((a) => a.startsWith("dynamodb:"))) {
                    continue;
                }
                refs.push(JSON.stringify(statement.Resource));
            }
        }
        return refs;
    };

    test("grants read on the three auth tables the backend resolves", () => {
        const { stack, resources } = buildLambdaWithAuthGrants();
        const refs = dynamoReadResourceRefs(Template.fromStack(stack)).join(" ");
        for (const table of [
            resources.dynamo.constraintsStorageTable,
            resources.dynamo.userRolesStorageTable,
            resources.dynamo.rolesStorageTable,
        ]) {
            expect(refs).toContain(JSON.stringify(stack.resolve(table.tableArn)));
        }
    });

    // No backend handler resolves AUTH_ENTITIES_STORAGE_TABLE, so no VAMS lambda should hold a
    // grant on it.
    test("grants nothing on the auth entities table", () => {
        const { stack, resources } = buildLambdaWithAuthGrants();
        const refs = dynamoReadResourceRefs(Template.fromStack(stack)).join(" ");
        expect(refs).not.toContain(
            JSON.stringify(stack.resolve(resources.dynamo.authEntitiesStorageTable.tableArn))
        );
    });
});

describe("Bedrock Runtime endpoint condition", () => {
    const source = fs.readFileSync(
        path.join(__dirname, "..", "../lib/nestedStacks/vpc/vpcBuilder-nestedStack.ts"),
        "utf8"
    );
    const bedrockAt = source.indexOf('"BedrockEndpoint"');
    const conditionBlock = source.slice(source.lastIndexOf("if (", bedrockAt), bedrockAt);
    // The two predicate constants directly above the `if`.
    const predicateBlock = source.slice(
        source.lastIndexOf("const bedrockFromAllLambdas", bedrockAt),
        bedrockAt
    );

    test("is gated on the system pipeline or vector search with every Lambda in the VPC, or on the search placement", () => {
        expect(bedrockAt).toBeGreaterThan(-1);
        expect(conditionBlock).toContain("bedrockFromAllLambdas || bedrockFromSearch");
        expect(predicateBlock).toContain("useForAllLambdas");
        expect(predicateBlock).toContain("useSystemGenAiMetadata.enabled");
        // An attributes-only pipeline (GenAI layer off) with vector search off calls no Bedrock API.
        expect(predicateBlock).toContain("useSystemGenAiMetadata.useGenAiAnalysis !== false");
        expect(predicateBlock).toContain("vectorSearch.enabled");
        expect(predicateBlock).toContain("searchLambdasInVpc(props.config)");
        // In the isolated subnets, where the pipeline and search Lambdas sit.
        expect(source.slice(bedrockAt, bedrockAt + 400)).toContain("this.isolatedSubnets");
    });

    test("no Rekognition endpoint is created", () => {
        expect(source).not.toContain("RekognitionEndpoint");
        expect(source).not.toContain("REKOGNITION");
    });
});
