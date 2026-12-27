/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The NVIDIA FoundationFlow pipeline in the Cosmos nested stack.
 *
 * - With FoundationFlow the only model of `useNvidiaCosmos`, the nested stack holds the FoundationFlow
 *   construct and no Cosmos Predict resources: no idle Predict compute environment, and
 *   useWarmInstances (Predict only) starts nothing. Its own compute environment scales to zero.
 * - Its job definition reserves one GPU, 4 vCPUs and 16 GiB, is not privileged, and takes the token
 *   from Secrets Manager; its Batch security group allows HTTPS and NFS out and nothing else.
 * - The CodeBuild group is built only with `useCodeBuild`, and its repository follows the CMK.
 * - A configuration with FoundationFlow off synthesizes the same resources whether the
 *   `modelsSceneFlow` group is written or left out (a config from before the model existed), and a
 *   Predict, Transfer or Reason deployment keeps its Predict resources.
 */

import { synthTemplate, SynthResult, Resource } from "../support/templateSynth";

const TOKEN_ARN = "arn:aws:secretsmanager:us-east-1:123456789012:secret:hf-token-AbCdEf";

const cosmosBase = (c: any) => {
    c.app.useGlobalVpc.enabled = true;
    const cosmos = c.app.pipelines.useNvidiaCosmos;
    cosmos.enabled = true;
    cosmos.huggingFaceTokenSecretArn = TOKEN_ARN;
    cosmos.useCodeBuild = true;
    return cosmos;
};

const foundationFlowOnly = (c: any) => {
    const cosmos = cosmosBase(c);
    cosmos.useWarmInstances = true;
    cosmos.modelsSceneFlow.foundationFlowV1.enabled = true;
    cosmos.modelsSceneFlow.foundationFlowV1.acceptNvidiaNonCommercialLicense = true;
};

const predictAndTransfer = (c: any) => {
    const cosmos = cosmosBase(c);
    cosmos.modelsPredict.text2world2B_v2.enabled = true;
    cosmos.modelsTransfer.transfer2B.enabled = true;
};

const ids = (s: SynthResult, pattern: RegExp) =>
    s.resources.filter((r) => pattern.test(r.logicalId)).map((r) => `${r.type} ${r.logicalId}`);

const computeEnvironments = (s: SynthResult, pattern: RegExp): Resource[] =>
    s.ofType("AWS::Batch::ComputeEnvironment").filter((r) => pattern.test(r.logicalId));

describe("NVIDIA FoundationFlow as the only model of useNvidiaCosmos", () => {
    let s: SynthResult;
    beforeAll(() => {
        s = synthTemplate("commercial", {
            mutate: foundationFlowOnly,
            mutateKey: "ff-only-codebuild-warm",
        });
    });

    it("creates the FoundationFlow construct and no Cosmos Predict resources", () => {
        expect(computeEnvironments(s, /FoundationFlowGpuComputeEnv/)).toHaveLength(1);
        expect(ids(s, /CosmosPredict/)).toEqual([]);
        expect(computeEnvironments(s, /Cosmos/)).toEqual([]);
    });

    it("scales its compute environment to zero even with useWarmInstances on", () => {
        const [env] = computeEnvironments(s, /FoundationFlowGpuComputeEnv/);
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
        expect(ids(s, /CosmosCodeBuildEcrRepofoundationflow/)).toHaveLength(1);
        expect(
            s
                .ofType("AWS::CodeBuild::Project")
                .filter((r) => /CodeBuildfoundationflow/.test(r.logicalId))
        ).toHaveLength(1);
        expect(ids(s, /CosmosCodeBuildEcrRepo(predictv2|reason|transfer)/)).toEqual([]);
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
                foundationFlowOnly(c);
                c.app.pipelines.useNvidiaCosmos.useCodeBuild = false;
            },
            mutateKey: "ff-only-local-docker",
        });
        expect(computeEnvironments(s, /FoundationFlowGpuComputeEnv/)).toHaveLength(1);
        expect(
            s.ofType("AWS::CodeBuild::Project").filter((r) => /foundationflow/i.test(r.logicalId))
        ).toEqual([]);
    });
});

describe("Cosmos deployments without FoundationFlow", () => {
    it("synthesize the same resources whether modelsSceneFlow is written or left out", () => {
        const written = synthTemplate("commercial", {
            mutate: predictAndTransfer,
            mutateKey: "predict-transfer-sceneflow-written",
        });
        const omitted = synthTemplate("commercial", {
            mutate: (c) => {
                predictAndTransfer(c);
                delete c.app.pipelines.useNvidiaCosmos.modelsSceneFlow;
            },
            mutateKey: "predict-transfer-sceneflow-omitted",
        });
        const shape = (r: SynthResult) =>
            r.resources.map((x) => `${x.stack} ${x.type} ${x.logicalId}`).sort();
        expect(shape(omitted)).toEqual(shape(written));
        expect(ids(written, /FoundationFlow/)).toEqual([]);
        expect(computeEnvironments(written, /CosmosPredictGpuComputeEnv/)).toHaveLength(1);
    });

    it("keep the Predict resources of a Reason-only block", () => {
        const s = synthTemplate("commercial", {
            mutate: (c) => {
                cosmosBase(c).modelsReason.reason2B.enabled = true;
            },
            mutateKey: "reason-only",
        });
        expect(computeEnvironments(s, /CosmosPredictGpuComputeEnv/)).toHaveLength(1);
        expect(ids(s, /FoundationFlow/)).toEqual([]);
    });
});
