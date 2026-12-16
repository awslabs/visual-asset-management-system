/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Point Cloud Labeling runs its GPU compute in the private subnets, which have NAT egress: the
 * detector's optional pretrained-checkpoint download and the image build both need it. The ECS
 * control-plane endpoint is created for it, and no file-system endpoint is, because the pipeline has
 * no shared model cache.
 *
 * The synth is the whole app, so it needs the pipeline builder to construct the nested stack.
 */

import { SynthResult, synthTemplate } from "../support/templateSynth";
import { markPointCloudLabelingSourcesSynced } from "../../lib/nestedStacks/pipelines/analysis/pointCloudLabeling/constructs/upstreamSourceSync";

/** Enable exactly this pipeline, and no other feature that would create public subnets. */
function onlyPipeline(flag: string) {
    return (c: any) => {
        c.app.useGlobalVpc.enabled = true;
        c.app.useGlobalVpc.addVpcEndpoints = true;
        c.app.useAlb.enabled = false;
        c.app.useCloudFront.enabled = true;
        for (const name of Object.keys(c.app.pipelines)) {
            const entry = c.app.pipelines[name];
            if (entry && typeof entry === "object" && "enabled" in entry) {
                entry.enabled = name === flag;
                if (entry.autoRegisterWithVAMS !== undefined) {
                    entry.autoRegisterWithVAMS = false;
                }
            }
        }
        if (c.app.pipelines.useRapidPipeline) {
            c.app.pipelines.useRapidPipeline.useEcs.enabled = false;
            c.app.pipelines.useRapidPipeline.useEks.enabled = false;
        }
    };
}

const endpointServices = (synth: SynthResult): string[] =>
    synth
        .ofType("AWS::EC2::VPCEndpoint")
        .map((e) => SynthResult.flatten((e.properties as any).ServiceName));

describe("Point Cloud Labeling placement", () => {
    let synth: SynthResult;

    beforeAll(() => {
        // The pinned upstream sources are fetched over the network at synth; mark them synced.
        markPointCloudLabelingSourcesSynced();
        synth = synthTemplate("commercial", {
            mutate: (c: any) => {
                onlyPipeline("usePointCloudLabeling")(c);
                // The image comes from the CodeBuild repository, so the synth builds no local asset.
                c.app.pipelines.usePointCloudLabeling.useCodeBuild = true;
            },
            mutateKey: "vpc-only-point-cloud-labeling",
        });
    });

    test("[control] the pipeline's GPU compute environment is in this synth", () => {
        const gpu = synth
            .ofType("AWS::Batch::ComputeEnvironment")
            .filter((e) =>
                /ECS_AL2023_NVIDIA/.test(JSON.stringify((e.properties as any).ComputeResources))
            );
        expect(gpu.length).toBeGreaterThan(0);
    });

    test("NAT gateways and public subnets are created", () => {
        expect(synth.ofType("AWS::EC2::NatGateway").length).toBeGreaterThan(0);
        const publicSubnets = synth.ofType("AWS::EC2::Subnet").filter((s) => {
            const tags = ((s.properties as any).Tags ?? []) as Array<{
                Key: string;
                Value: unknown;
            }>;
            return tags.some(
                (t) => t.Key === "aws-cdk:subnet-type" && String(t.Value) === "Public"
            );
        });
        expect(publicSubnets.length).toBeGreaterThan(0);
    });

    test("the ECS control-plane endpoint is created", () => {
        expect(endpointServices(synth).filter((s) => /\.ecs$/.test(s)).length).toBeGreaterThan(0);
    });

    test("no file-system endpoint and no file system is created", () => {
        expect(endpointServices(synth).filter((s) => /elasticfilesystem/.test(s))).toEqual([]);
        expect(synth.ofType("AWS::EFS::FileSystem")).toEqual([]);
    });

    test("the compute environment's instances carry no public address", () => {
        for (const environment of synth.ofType("AWS::Batch::ComputeEnvironment")) {
            expect(JSON.stringify((environment.properties as any).ComputeResources)).not.toMatch(
                /AssociatePublicIpAddress/
            );
        }
    });
});
