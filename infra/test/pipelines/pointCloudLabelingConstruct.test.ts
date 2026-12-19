/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Point Cloud Labeling construct, synthesized alone on the shared pipeline harness: the GPU job
 * definition, the compute environment, the IAM grants, the weights bucket, the state machine and its
 * timeout chain.
 */

import * as fs from "fs";
import * as path from "path";
import { Template } from "aws-cdk-lib/assertions";
import * as Config from "../../config/config";
import {
    PointCloudLabelingConstruct,
    POINT_CLOUD_LABELING_ATTEMPT_SECONDS_ENV,
    POINT_CLOUD_LABELING_BATCH_ATTEMPT_DURATION,
    POINT_CLOUD_LABELING_BATCH_STATE_TIMEOUT,
    POINT_CLOUD_LABELING_STATE_MACHINE_TIMEOUT,
} from "../../lib/nestedStacks/pipelines/analysis/pointCloudLabeling/constructs/pointCloudLabeling-construct";
import { makePipelineHarness } from "../support/pipelineConstructHarness";
import { parseAsl, singleStateMachine } from "../support/asl";
import { expectBatchStateTimeoutCleanup } from "../support/batchStateTimeoutCleanup";

const WEIGHTS_KEY = "models/fcaf3d_scannet/model.pth";

const pclBlock = (overrides: Record<string, unknown> = {}) => ({
    enabled: true,
    useCodeBuild: false,
    autoRegisterWithVAMS: false,
    autoRegisterAutoTriggerOnFileUpload: false,
    instanceTypes: ["g5.2xlarge", "g6.2xlarge"],
    maxVCpus: 96,
    maxInputFileBytes: 17179869184,
    weights: {
        existingBucketName: "",
        models: {
            fcaf3d_scannet: {
                key: WEIGHTS_KEY,
                sha256: "0123456789abcdef".repeat(4),
                versionId: "",
            },
        },
    },
    pretrainedCheckpoints: { allowNonCommercial: false, acceptNonCommercialLicenseTerms: false },
    ...overrides,
});

const build = (id: string, block: Record<string, unknown> = pclBlock()) => {
    const h = makePipelineHarness(id, (c) => {
        (c.app.pipelines as any).usePointCloudLabeling = block;
    });
    new PointCloudLabelingConstruct(h.stack, "PointCloudLabelingPipeline", {
        config: h.config,
        storageResources: h.storage,
        vpc: h.vpc,
        pipelineSubnets: h.subnets,
        pipelineSecurityGroups: h.securityGroups,
        lambdaCommonBaseLayer: h.lambdaCommonBaseLayer,
        importGlobalPipelineWorkflowV2FunctionName: "importGlobalPipelineWorkflow",
        codeBuildImage: h.codeBuildImage,
    });
    return { h, template: Template.fromStack(h.stack) };
};

const single = (template: Template, type: string): any => {
    const found = Object.values(template.findResources(type)) as any[];
    expect(found).toHaveLength(1);
    return found[0];
};

const actionsOf = (statement: any): string[] =>
    Array.isArray(statement.Action) ? statement.Action : [statement.Action];

/** Every IAM statement of every policy and inline role policy in the template. */
const allowStatements = (template: Template): any[] => {
    const fromPolicies = (
        Object.values(template.findResources("AWS::IAM::Policy")) as any[]
    ).flatMap((p) => p.Properties.PolicyDocument.Statement);
    const fromRoles = (Object.values(template.findResources("AWS::IAM::Role")) as any[]).flatMap(
        (r) =>
            (r.Properties.Policies ?? []).flatMap((p: any) => p.PolicyDocument.Statement as any[])
    );
    return [...fromPolicies, ...fromRoles].filter((s) => s.Effect === "Allow");
};

describe("Point Cloud Labeling construct", () => {
    let template: Template;
    let weightsBucketId: string;

    beforeAll(() => {
        ({ template } = build("PclConstructStack"));
        const buckets = template.findResources("AWS::S3::Bucket") as Record<string, any>;
        const weights = Object.keys(buckets).filter((id) =>
            /PointCloudLabelingWeightsBucket/.test(id)
        );
        expect(weights).toHaveLength(1);
        weightsBucketId = weights[0];
    });

    describe("job definition", () => {
        let props: any;
        beforeAll(() => {
            props = single(template, "AWS::Batch::JobDefinition").Properties.ContainerProperties;
        });

        test("reserves exactly one GPU", () => {
            expect(props.ResourceRequirements).toEqual([
                { Type: "GPU", Value: String(Config.PCL_JOB_GPUS) },
            ]);
            expect(Config.PCL_JOB_GPUS).toBe(1);
        });

        test("is not privileged and maps no device", () => {
            expect(props.Privileged).toBeUndefined();
            expect(props.LinuxParameters?.Devices).toBeUndefined();
        });

        test("mounts a volume of its own at /tmp, never a folder on the instance", () => {
            const mounts = (props.MountPoints ?? []).filter((m: any) => m.ContainerPath === "/tmp");
            expect(mounts).toHaveLength(1);
            const volume = (props.Volumes ?? []).find(
                (v: any) => v.Name === mounts[0].SourceVolume
            );
            expect(volume).toBeDefined();
            expect(volume.Host).toBeUndefined();
        });

        test("vCPUs and memory equal the shared constants", () => {
            expect(props.Vcpus).toBe(Config.PCL_JOB_VCPUS);
            expect(props.Memory).toBe(Config.PCL_JOB_MEMORY_MIB);
            expect([Config.PCL_JOB_VCPUS, Config.PCL_JOB_MEMORY_MIB]).toEqual([4, 28000]);
        });

        test("the job name is the contract name and the attempt is bounded", () => {
            const definition = single(template, "AWS::Batch::JobDefinition").Properties;
            expect(JSON.stringify(definition.JobDefinitionName)).toContain(
                "PointCloudLabelingGpuJob-"
            );
            expect(definition.Timeout.AttemptDurationSeconds).toBe(
                POINT_CLOUD_LABELING_BATCH_ATTEMPT_DURATION.toSeconds()
            );
            expect(definition.RetryStrategy.Attempts).toBe(1);
        });

        test("the container learns the attempt duration from the job definition", () => {
            const definition = single(template, "AWS::Batch::JobDefinition").Properties;
            const env = (definition.ContainerProperties.Environment ?? []).find(
                (e: any) => e.Name === POINT_CLOUD_LABELING_ATTEMPT_SECONDS_ENV
            );
            expect(env).toBeDefined();
            expect(env.Value).toBe(
                POINT_CLOUD_LABELING_BATCH_ATTEMPT_DURATION.toSeconds().toString()
            );
            expect(definition.Timeout.AttemptDurationSeconds).toBe(Number(env.Value));
        });
    });

    describe("compute environment", () => {
        test("takes instance types and the vCPU ceiling from config", () => {
            const compute = single(template, "AWS::Batch::ComputeEnvironment").Properties
                .ComputeResources;
            expect(compute.InstanceTypes).toEqual(["g5.2xlarge", "g6.2xlarge"]);
            expect(compute.MaxvCpus).toBe(96);
            expect(compute.MinvCpus).toBe(0);
        });

        test("uses the service-linked role and a versioned launch template", () => {
            const environment = single(template, "AWS::Batch::ComputeEnvironment").Properties;
            expect(environment.ServiceRole).toBeUndefined();
            expect(JSON.stringify(environment.ComputeResources.LaunchTemplate.Version)).toContain(
                "LatestVersionNumber"
            );
        });
    });

    describe("IAM", () => {
        test("the job role reads versioned objects of the asset buckets", () => {
            const reads = allowStatements(template).filter((s) =>
                actionsOf(s).includes("s3:GetObjectVersion")
            );
            expect(reads.length).toBeGreaterThan(0);
        });

        test("the job role writes only under the run output area of the asset buckets", () => {
            const writes = allowStatements(template).filter((s) =>
                actionsOf(s).includes("s3:PutObject")
            );
            expect(writes.length).toBeGreaterThan(0);
            for (const statement of writes) {
                const resource = JSON.stringify(statement.Resource);
                expect(
                    resource.includes("pipelines/*/*/output/*") ||
                        resource.includes("/preview/PointCloudLabels/*")
                ).toBe(true);
            }
        });

        describe("viewer tiles", () => {
            const tileStatements = () =>
                allowStatements(template).filter((s) =>
                    JSON.stringify(s.Resource ?? "").includes("/preview/PointCloudLabels/")
                );

            test("the job role may put and abort a multipart upload under the tile folder, nothing else", () => {
                const found = tileStatements();
                expect(found).toHaveLength(1);
                expect(actionsOf(found[0]).sort()).toEqual([
                    "s3:AbortMultipartUpload",
                    "s3:PutObject",
                ]);
                const resources = Array.isArray(found[0].Resource)
                    ? found[0].Resource
                    : [found[0].Resource];
                expect(resources).toHaveLength(1);
                expect(JSON.stringify(resources[0])).toContain("/*/preview/PointCloudLabels/*");
            });

            test("the tile grant is its own policy of the job role, not part of the asset bucket policy", () => {
                const roles = Object.entries(template.findResources("AWS::IAM::Role")).filter(
                    ([id]) => /PointCloudLabelingJobRole/.test(id)
                ) as Array<[string, any]>;
                const policies = roles[0][1].Properties.Policies as any[];
                const tiles = policies.find((p) => p.PolicyName === "ViewerTilesPolicy");
                expect(tiles).toBeDefined();
                expect(tiles.PolicyDocument.Statement).toHaveLength(1);
                const assets = policies.find((p) => p.PolicyName === "AssetBucketPolicy");
                expect(JSON.stringify(assets)).not.toContain("PointCloudLabels");
            });

            test("no statement grants anything but put and abort on the tile folder", () => {
                const other = tileStatements().filter((s) =>
                    actionsOf(s).some(
                        (a) => !["s3:PutObject", "s3:AbortMultipartUpload"].includes(a)
                    )
                );
                expect(other).toEqual([]);
            });

            test("the job role keeps a KMS data-key statement for the encrypted buckets", () => {
                const kms = allowStatements(template).filter((s) =>
                    actionsOf(s).includes("kms:GenerateDataKey*")
                );
                expect(kms.length).toBeGreaterThan(0);
            });
        });

        test("the job role reads the configured weights object and nothing more of that bucket", () => {
            const onWeights = allowStatements(template).filter((s) =>
                JSON.stringify(s.Resource ?? "").includes(weightsBucketId)
            );
            const reads = onWeights.filter((s) => actionsOf(s).includes("s3:GetObject"));
            expect(reads).toHaveLength(1);
            expect(JSON.stringify(reads[0].Resource)).toContain(WEIGHTS_KEY);
            expect(actionsOf(reads[0]).sort()).toEqual(["s3:GetObject", "s3:GetObjectVersion"]);
        });

        test("no role can put, delete or administer the weights bucket", () => {
            // A positive control above shows a weights statement exists; here none may write.
            const mutating = allowStatements(template).filter(
                (s) =>
                    JSON.stringify(s.Resource ?? "").includes(weightsBucketId) &&
                    actionsOf(s).some(
                        (a) => /^s3:(Put|Delete|\*|Replicate|Restore)/.test(a) || a === "*"
                    )
            );
            expect(mutating).toEqual([]);
        });

        test("no role holds an action the pipeline is documented not to need", () => {
            // The pipeline Lambda functions read the resource-name parameters through the shared
            // helper; the container roles may not hold any of these services.
            const forbidden = /^(dynamodb|ssm|secretsmanager|bedrock|sqs|xray):/;
            const containerRoles = new Set(
                Object.keys(template.findResources("AWS::IAM::Role")).filter((id) =>
                    /PointCloudLabeling(Job|Execution)Role/.test(id)
                )
            );
            expect(containerRoles.size).toBe(2);
            const offending = (Object.values(template.findResources("AWS::IAM::Role")) as any[])
                .filter((r, i) =>
                    containerRoles.has(Object.keys(template.findResources("AWS::IAM::Role"))[i])
                )
                .flatMap((r) =>
                    (r.Properties.Policies ?? []).flatMap((p: any) => p.PolicyDocument.Statement)
                )
                .filter((s: any) => actionsOf(s).some((a) => forbidden.test(a)));
            expect(offending).toEqual([]);
        });

        test("no job role carries a managed policy", () => {
            const roles = Object.entries(template.findResources("AWS::IAM::Role")).filter(([id]) =>
                /PointCloudLabelingJobRole/.test(id)
            ) as Array<[string, any]>;
            expect(roles).toHaveLength(1);
            expect(roles[0][1].Properties.ManagedPolicyArns).toBeUndefined();
        });

        test("the pipeline-end function can end a timed-out job on its own queue only", () => {
            expectBatchStateTimeoutCleanup(template);
        });
    });

    describe("weights bucket", () => {
        let bucket: any;
        beforeAll(() => {
            bucket = (template.findResources("AWS::S3::Bucket") as Record<string, any>)[
                weightsBucketId
            ];
        });

        test("blocks all public access, encrypts with KMS, versions and is retained", () => {
            expect(bucket.Properties.PublicAccessBlockConfiguration).toEqual({
                BlockPublicAcls: true,
                BlockPublicPolicy: true,
                IgnorePublicAcls: true,
                RestrictPublicBuckets: true,
            });
            expect(
                bucket.Properties.BucketEncryption.ServerSideEncryptionConfiguration[0]
                    .ServerSideEncryptionByDefault.SSEAlgorithm
            ).toBe("aws:kms");
            expect(bucket.Properties.VersioningConfiguration.Status).toBe("Enabled");
            expect(bucket.DeletionPolicy).toBe("Retain");
        });

        test("refuses requests that are not over TLS", () => {
            const policies = Object.values(
                template.findResources("AWS::S3::BucketPolicy")
            ) as any[];
            const forWeights = policies.filter((p) =>
                JSON.stringify(p.Properties.Bucket).includes(weightsBucketId)
            );
            expect(forWeights).toHaveLength(1);
            expect(JSON.stringify(forWeights[0].Properties.PolicyDocument)).toContain(
                "aws:SecureTransport"
            );
        });

        test("an existing bucket is referenced, not created", () => {
            const { template: other } = build(
                "PclExistingBucketStack",
                pclBlock({
                    weights: {
                        existingBucketName: "operator-weights-bucket",
                        models: {
                            fcaf3d_scannet: {
                                key: WEIGHTS_KEY,
                                sha256: "0123456789abcdef".repeat(4),
                                versionId: "v1",
                            },
                        },
                    },
                })
            );
            const ids = Object.keys(other.findResources("AWS::S3::Bucket")).filter((id) =>
                /PointCloudLabelingWeightsBucket/.test(id)
            );
            expect(ids).toEqual([]);
            const grants = allowStatements(other).filter((s) =>
                JSON.stringify(s.Resource ?? "").includes("operator-weights-bucket")
            );
            expect(grants).toHaveLength(1);
            expect(actionsOf(grants[0]).sort()).toEqual(["s3:GetObject", "s3:GetObjectVersion"]);
        });

        test("no weights statement exists when no key is configured", () => {
            const { template: other } = build(
                "PclNoWeightsStack",
                pclBlock({
                    weights: {
                        existingBucketName: "",
                        models: { fcaf3d_scannet: { key: "", sha256: "", versionId: "" } },
                    },
                })
            );
            const onWeights = allowStatements(other).filter((s) =>
                JSON.stringify(s.Resource ?? "").includes("PointCloudLabelingWeightsBucket")
            );
            expect(onWeights).toEqual([]);
        });

        test.each(["models/*", "models/a?b.pth", "models/${aws:username}/m.pth"])(
            "refuses a key that would widen the grant: %s",
            (key) => {
                expect(() =>
                    build(
                        `PclUnsafeKeyStack${Buffer.from(key).toString("hex").slice(0, 8)}`,
                        pclBlock({
                            weights: {
                                existingBucketName: "",
                                models: {
                                    fcaf3d_scannet: {
                                        key,
                                        sha256: "0123456789abcdef".repeat(4),
                                        versionId: "",
                                    },
                                },
                            },
                        })
                    )
                ).toThrow(/must not contain/);
            }
        );
    });

    describe("deployer environment", () => {
        const envOf = (tpl: Template, handler: string) => {
            const fn = (Object.values(tpl.findResources("AWS::Lambda::Function")) as any[]).find(
                (f) => f.Properties.Handler === handler
            );
            return fn.Properties.Environment?.Variables ?? {};
        };

        test("the launch function receives the weights, opt-in and size ceiling", () => {
            const env = envOf(template, "vamsExecutePointCloudLabelingPipeline.lambda_handler");
            expect(Object.keys(env)).toEqual(
                expect.arrayContaining([
                    "PCL_WEIGHTS_JSON",
                    "PCL_ALLOW_NONCOMMERCIAL",
                    "PCL_MAX_INPUT_BYTES",
                ])
            );
            expect(env.PCL_ALLOW_NONCOMMERCIAL).toBe("false");
            expect(env.PCL_MAX_INPUT_BYTES).toBe("17179869184");
            expect(JSON.stringify(env.PCL_WEIGHTS_JSON)).toContain(WEIGHTS_KEY);
        });

        test("the construct function receives the weights, the opt-in and the size ceiling", () => {
            const env = envOf(template, "constructPipeline.lambda_handler");
            expect(
                Object.keys(env)
                    .filter((k) => k.startsWith("PCL_"))
                    .sort()
            ).toEqual(["PCL_ALLOW_NONCOMMERCIAL", "PCL_MAX_INPUT_BYTES", "PCL_WEIGHTS_JSON"]);
            expect(env.PCL_MAX_INPUT_BYTES).toBe("17179869184");
        });

        test("the opt-in reaches the environment only when both keys are set", () => {
            const both = build(
                "PclOptInStack",
                pclBlock({
                    pretrainedCheckpoints: {
                        allowNonCommercial: true,
                        acceptNonCommercialLicenseTerms: true,
                    },
                })
            ).template;
            expect(envOf(both, "constructPipeline.lambda_handler").PCL_ALLOW_NONCOMMERCIAL).toBe(
                "true"
            );
            const half = build(
                "PclHalfOptInStack",
                pclBlock({
                    pretrainedCheckpoints: {
                        allowNonCommercial: true,
                        acceptNonCommercialLicenseTerms: false,
                    },
                })
            ).template;
            expect(envOf(half, "constructPipeline.lambda_handler").PCL_ALLOW_NONCOMMERCIAL).toBe(
                "false"
            );
        });

        test("no function receives the Region list of the isolated-subnet pipelines", () => {
            for (const fn of Object.values(
                template.findResources("AWS::Lambda::Function")
            ) as any[]) {
                expect(Object.keys(fn.Properties.Environment?.Variables ?? {})).not.toContain(
                    "CROSS_REGION_S3_ENDPOINT_REGIONS"
                );
            }
        });
    });

    describe("state machine", () => {
        let definition: any;
        beforeAll(() => {
            definition = parseAsl(singleStateMachine(template));
        });

        test("the Batch state is a state-bounded submit named by the contract", () => {
            const state = definition.States.PointCloudLabelingBatchJob;
            expect(state).toBeDefined();
            expect(state.Resource).toContain("batch:submitJob.sync");
            expect(state.TimeoutSeconds).toBe(POINT_CLOUD_LABELING_BATCH_STATE_TIMEOUT.toSeconds());
            expect(state.Next).toBe("PipelineEndTask");
        });

        test("the job carries the stack and pipeline tags", () => {
            const state = definition.States.PointCloudLabelingBatchJob;
            expect(state.Parameters.Tags["vams:pipeline"]).toBe("pointCloudLabeling");
            expect(state.Parameters.Tags["vams:stackname"]).toBeDefined();
        });

        test("a Batch failure and a construct failure both reach the pipeline-end state", () => {
            const batchCatch = definition.States.PointCloudLabelingBatchJob.Catch;
            expect(batchCatch).toHaveLength(1);
            const constructCatch = definition.States.ConstructPipelineTask.Catch;
            expect(constructCatch).toHaveLength(1);
            expect(constructCatch[0].ResultPath).toBe("$.error");
            const target = (name: string) => definition.States[name].Next;
            expect(target(batchCatch[0].Next)).toBe("PipelineEndTask");
            expect(target(constructCatch[0].Next)).toBe("PipelineEndTask");
        });

        test("the timeout chain nests: attempt, Batch state, state machine, task timeout", () => {
            const attempt = POINT_CLOUD_LABELING_BATCH_ATTEMPT_DURATION.toSeconds();
            const state = POINT_CLOUD_LABELING_BATCH_STATE_TIMEOUT.toSeconds();
            const machine = POINT_CLOUD_LABELING_STATE_MACHINE_TIMEOUT.toSeconds();
            expect(definition.TimeoutSeconds).toBe(machine);
            expect(attempt).toBeLessThanOrEqual(state);
            // Room for the two 5-minute Lambda states around the Batch state.
            expect(machine - state).toBeGreaterThanOrEqual(15 * 60);
            const pipeline = JSON.parse(
                fs.readFileSync(
                    path.resolve(
                        __dirname,
                        "../../../backendPipelines/analysis/pointCloudLabeling/vamsSchema/pipeline.json"
                    ),
                    "utf-8"
                )
            );
            expect(Number(pipeline.executionConfig.taskTimeout)).toBeGreaterThan(machine);
        });

        test("logs every event without execution data", () => {
            expect(singleStateMachine(template).LoggingConfiguration).toMatchObject({
                Level: "ALL",
                IncludeExecutionData: false,
            });
        });
    });

    test("no output carries an export name", () => {
        for (const output of Object.values(
            (template.toJSON().Outputs ?? {}) as Record<string, any>
        )) {
            expect(output.Export).toBeUndefined();
        }
    });

    test("an ECR repository exists only through the CodeBuild construct", () => {
        expect(Object.keys(template.findResources("AWS::ECR::Repository"))).toEqual([]);
    });
});

describe("Point Cloud Labeling registration", () => {
    const registrations = (tpl: Template) =>
        Object.values(tpl.findResources("Custom::VamsSchemaRegistration", {})) as any[];

    test("registers nothing when autoRegisterWithVAMS is off", () => {
        const { template } = build("PclNoRegistrationStack", pclBlock());
        expect(JSON.stringify(template.toJSON())).not.toContain("analysis-point-cloud-labeling");
    });

    test("registers the contract ids with the upload trigger off by default", () => {
        const { template } = build(
            "PclRegistrationStack",
            pclBlock({ autoRegisterWithVAMS: true })
        );
        const text = JSON.stringify(template.toJSON());
        expect(text).toContain("analysis-point-cloud-labeling");
        expect(text).toMatch(
            /"?triggerEnabled"?:\s*(false|"false")|TriggerEnabled":\s*(false|"false")/i
        );
        expect(text).not.toMatch(/TriggerEnabled":\s*(true|"true")/i);
        void registrations;
    });

    test("arms the upload trigger only when the deployer asks for it", () => {
        const { template } = build(
            "PclTriggerStack",
            pclBlock({ autoRegisterWithVAMS: true, autoRegisterAutoTriggerOnFileUpload: true })
        );
        expect(JSON.stringify(template.toJSON())).toMatch(/TriggerEnabled":\s*(true|"true")/i);
    });
});
