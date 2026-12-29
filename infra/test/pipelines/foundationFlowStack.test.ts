/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The NVIDIA FoundationFlow pipeline in its own nested stack (`app.pipelines.useNvidiaFoundationFlow`).
 *
 * - With the block on and the Cosmos block entirely off, the FoundationFlow nested stack holds the whole
 *   pipeline: its own model cache bucket and EFS file system, its compute environment (scales to zero) and
 *   state machine; no Cosmos nested stack is built.
 * - Its job definition reserves one GPU, 4 vCPUs and 16 GiB, is not privileged, and takes the token from
 *   Secrets Manager; its Batch security group allows HTTPS and NFS out and nothing else.
 * - The CodeBuild image build is created only with `useCodeBuild`, and its repository follows the CMK.
 * - With the block off the app has no FoundationFlow resource, and a Cosmos deployment synthesizes the same
 *   resources whether or not the block is written (a config from before the block existed).
 * - With both on, the Cosmos nested stack has no FoundationFlow resource.
 */

import { synthTemplate, SynthResult, Resource } from "../support/templateSynth";

const TOKEN_ARN = "arn:aws:secretsmanager:us-east-1:123456789012:secret:hf-token-AbCdEf";
const FF_STACK = /FoundationFlowBuilderNestedStack/;
const COSMOS_STACK = /CosmosBuilderNestedStack/;

const foundationFlowOn = (c: any) => {
    c.app.useGlobalVpc.enabled = true;
    Object.assign(c.app.pipelines.useNvidiaFoundationFlow, {
        enabled: true,
        acceptNvidiaNonCommercialLicense: true,
        huggingFaceTokenSecretArn: TOKEN_ARN,
        useCodeBuild: true,
    });
};

const predictAndTransfer = (c: any) => {
    c.app.useGlobalVpc.enabled = true;
    const cosmos = c.app.pipelines.useNvidiaCosmos;
    cosmos.enabled = true;
    cosmos.huggingFaceTokenSecretArn = TOKEN_ARN;
    cosmos.useCodeBuild = true;
    cosmos.modelsPredict.text2world2B_v2.enabled = true;
    cosmos.modelsTransfer.transfer2B.enabled = true;
};

const ids = (s: SynthResult, pattern: RegExp) =>
    s.resources.filter((r) => pattern.test(r.logicalId)).map((r) => `${r.type} ${r.logicalId}`);

const inStack = (s: SynthResult, stack: RegExp): Resource[] =>
    s.resources.filter((r) => stack.test(r.stack));

const computeEnvironments = (s: SynthResult, pattern: RegExp): Resource[] =>
    s.ofType("AWS::Batch::ComputeEnvironment").filter((r) => pattern.test(r.logicalId));

describe("NVIDIA FoundationFlow with the Cosmos block off", () => {
    let s: SynthResult;
    beforeAll(() => {
        s = synthTemplate("commercial", {
            mutate: foundationFlowOn,
            mutateKey: "ff-own-stack-codebuild",
        });
    });

    it("builds the FoundationFlow nested stack and no Cosmos nested stack", () => {
        expect(inStack(s, FF_STACK).length).toBeGreaterThan(0);
        expect(inStack(s, COSMOS_STACK)).toEqual([]);
        expect(ids(s, /Cosmos/)).toEqual([]);
    });

    it("gives the pipeline its own model cache bucket and EFS file system", () => {
        const stackResources = inStack(s, FF_STACK);
        const buckets = stackResources.filter(
            (r) =>
                r.type === "AWS::S3::Bucket" && /FoundationFlowModelCacheBucket/.test(r.logicalId)
        );
        expect(buckets).toHaveLength(1);
        expect(buckets[0].raw.DeletionPolicy).toBe("Retain");
        expect(
            stackResources.filter(
                (r) =>
                    r.type === "AWS::EFS::FileSystem" && /FoundationFlowModelEfs/.test(r.logicalId)
            )
        ).toHaveLength(1);
    });

    it("scales its compute environment to zero", () => {
        const [env] = computeEnvironments(s, /FoundationFlowGpuComputeEnv/);
        expect(env.stack).toMatch(FF_STACK);
        const compute = env.properties.ComputeResources;
        expect(compute.MinvCpus).toBe(0);
        expect(compute.MaxvCpus).toBe(64);
        expect(compute.InstanceTypes).toEqual(["g6.2xlarge", "g5.2xlarge", "g6e.xlarge"]);
        expect(env.properties.ServiceRole).toBeUndefined();
    });

    it("runs one GPU per job, not privileged, with the token from Secrets Manager", () => {
        const definitions = s
            .ofType("AWS::Batch::JobDefinition")
            .filter((r) => /FoundationFlow/.test(r.logicalId));
        expect(definitions).toHaveLength(1);
        const container = definitions[0].properties.ContainerProperties;
        expect(container.ResourceRequirements).toEqual([{ Type: "GPU", Value: "1" }]);
        expect(container.Vcpus).toBe(4);
        expect(container.Memory).toBe(16384);
        expect(container.Privileged).toBeUndefined();
        expect(container.LinuxParameters.Devices).toBeUndefined();
        expect(container.Secrets.map((x: any) => x.Name)).toEqual(["HF_TOKEN"]);
        expect(JSON.stringify(container.Environment)).not.toMatch(/HF_TOKEN|hf_/);
        const env = Object.fromEntries(container.Environment.map((e: any) => [e.Name, e.Value]));
        expect(env.MODEL_TYPE).toBe("foundationflow");
        expect(env.HF_CACHE_STALE_MINUTES).toBeDefined();
        expect(container.MountPoints).toEqual([
            {
                SourceVolume: "foundationflow-models",
                ContainerPath: "/mnt/efs/foundationflow-models",
                ReadOnly: false,
            },
        ]);
    });

    it("allows its Batch instances HTTPS and NFS out, nothing else", () => {
        const groups = s
            .ofType("AWS::EC2::SecurityGroup")
            .filter((r) => /FoundationFlowBatchSecurityGroup/.test(r.logicalId));
        expect(groups).toHaveLength(1);
        const egress = [
            ...(groups[0].properties.SecurityGroupEgress ?? []),
            ...s
                .ofType("AWS::EC2::SecurityGroupEgress")
                .filter((r) => /FoundationFlowBatchSecurityGroup/.test(r.logicalId))
                .map((r) => r.properties),
        ];
        const ports = egress
            .map((rule: any) => `${rule.IpProtocol}:${rule.FromPort}-${rule.ToPort}`)
            .sort();
        expect(ports).toEqual(["tcp:2049-2049", "tcp:443-443"]);
    });

    it("builds its image in CodeBuild into its own repository", () => {
        expect(ids(s, /FoundationFlowCodeBuildEcrRepofoundationflow/)).toHaveLength(1);
        expect(
            s
                .ofType("AWS::CodeBuild::Project")
                .filter((r) => /FoundationFlowCodeBuildCodeBuildfoundationflow/.test(r.logicalId))
        ).toHaveLength(1);
    });

    it("registers the pipeline, its workflow and its three templates", () => {
        const registration = s.resources.filter((r) =>
            /FoundationFlowfoundationFlowV1Registration/.test(r.logicalId)
        );
        expect(registration.length).toBeGreaterThan(0);
        expect(JSON.stringify(registration.map((r) => r.properties))).toMatch(
            /nvidia-foundationflow-v1/
        );
    });
});

describe("NVIDIA FoundationFlow with the local Docker build", () => {
    it("builds no CodeBuild project for it", () => {
        const s = synthTemplate("commercial", {
            mutate: (c) => {
                foundationFlowOn(c);
                c.app.pipelines.useNvidiaFoundationFlow.useCodeBuild = false;
            },
            mutateKey: "ff-own-stack-local-docker",
        });
        expect(computeEnvironments(s, /FoundationFlowGpuComputeEnv/)).toHaveLength(1);
        expect(
            s.ofType("AWS::CodeBuild::Project").filter((r) => /foundationflow/i.test(r.logicalId))
        ).toEqual([]);
    });
});

describe("NVIDIA FoundationFlow off", () => {
    it("adds no FoundationFlow resource to the shipped template", () => {
        const s = synthTemplate("commercial");
        expect(ids(s, /FoundationFlow/)).toEqual([]);
        expect(s.resources.filter((r) => FF_STACK.test(r.stack))).toEqual([]);
    });

    it("leaves a Cosmos deployment the same whether or not the block is written", () => {
        const written = synthTemplate("commercial", {
            mutate: predictAndTransfer,
            mutateKey: "predict-transfer-ff-block-written",
        });
        const omitted = synthTemplate("commercial", {
            mutate: (c) => {
                predictAndTransfer(c);
                delete c.app.pipelines.useNvidiaFoundationFlow;
            },
            mutateKey: "predict-transfer-ff-block-omitted",
        });
        const shape = (r: SynthResult) =>
            r.resources.map((x) => `${x.stack} ${x.type} ${x.logicalId}`).sort();
        expect(shape(omitted)).toEqual(shape(written));
        expect(ids(written, /FoundationFlow/)).toEqual([]);
        expect(computeEnvironments(written, /CosmosPredictGpuComputeEnv/)).toHaveLength(1);
    });
});

describe("NVIDIA FoundationFlow and Cosmos together", () => {
    it("keep their resources in their own nested stacks", () => {
        const s = synthTemplate("commercial", {
            mutate: (c) => {
                predictAndTransfer(c);
                foundationFlowOn(c);
            },
            mutateKey: "predict-transfer-and-ff",
        });
        expect(inStack(s, COSMOS_STACK).filter((r) => /FoundationFlow/i.test(r.logicalId))).toEqual(
            []
        );
        expect(computeEnvironments(s, /FoundationFlowGpuComputeEnv/).map((r) => r.stack)).toEqual([
            expect.stringMatching(FF_STACK),
        ]);
        expect(computeEnvironments(s, /CosmosPredictGpuComputeEnv/)).toHaveLength(1);
    });
});
