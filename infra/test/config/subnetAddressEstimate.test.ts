/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The free addresses a subnet needs, derived from the configuration (#2581). The figures are the ones of
 * "IP Addresses by Option" and "Does Each Subnet Fit?" in docs/architecture/networking.md; the profile
 * tests pin the function to the totals that page documents (subnet total = options + 5 reserved).
 */

import * as fs from "fs";
import * as path from "path";
import {
    availabilityZoneCount,
    estimateSubnetAddresses,
    RESERVED_SUBNET_ADDRESSES,
} from "../../scripts/subnetAddressEstimate";

const E = { enabled: true };

function config(
    vpc: object = {},
    app: object = {},
    pipelines: object = {},
    extra: object = {}
): any {
    return {
        env: { region: "us-east-1" },
        app: {
            useGlobalVpc: { enabled: true, addVpcEndpoints: true, ...vpc },
            openSearch: { useServerless: { enabled: true, allowPublic: true } },
            vectorSearch: { enabled: true },
            pipelines,
            ...app,
            ...extra,
        },
    };
}

/** Documented subnet totals (options + the 5 AWS reserves). */
function totals(c: any, group: "isolated" | "private" | "public" = "isolated") {
    const n = estimateSubnetAddresses(c)[group];
    return [n.low + RESERVED_SUBNET_ADDRESSES, n.high + RESERVED_SUBNET_ADDRESSES];
}

const privateServerless = { openSearch: { useServerless: { enabled: true, allowPublic: false } } };

const fargatePipelines = {
    useConversion3dBasic: { enabled: true, batchTier: E },
    usePreview3dThumbnail: { enabled: true, computeTiers: { standard: { vcpu: 4 } } },
    useMediaPreviews: E,
    useSystemGenAiMetadata: { enabled: true, useFargateRenderer: true },
    usePreviewPcPotreeViewer: E,
    useConversionCoordinateTransform: E,
    useCogConversion: E,
    useGenAiVideoSopBom: E,
    useZipDownloads: { enabled: true, computeVcpu: 16 },
};

describe("estimateSubnetAddresses: documented example profiles", () => {
    it("Minimal: the common endpoints only", () => {
        expect(totals(config())).toEqual([14, 23]);
    });

    it("Standard with search: useForAllLambdas and a private Serverless collection", () => {
        expect(totals(config({ useForAllLambdas: true }, privateServerless))).toEqual([103, 201]);
    });

    it("Standard with Amazon OpenSearch Service (Provisioned), no useForAllLambdas", () => {
        const c = config(
            {},
            { openSearch: { useProvisioned: { enabled: true, availabilityZoneCount: 2 } } }
        );
        expect(totals(c)).toEqual([27, 49]);
    });

    it("Standard with search and the isolated-subnet Fargate pipelines", () => {
        const c = config({ useForAllLambdas: true }, privateServerless, fargatePipelines);
        expect(totals(c)).toEqual([266, 527]);
    });

    it("Full: every pipeline with every model, Deadline Cloud and the add-ons", () => {
        const model = (extra: object = {}) => ({ enabled: true, maxVCpus: 192, ...extra });
        const pipelines = {
            ...fargatePipelines,
            useSplatToolbox: E,
            useRapidPipeline: { useEcs: E, useEks: { enabled: true, desiredNodes: 2 } },
            useModelOps: E,
            useIsaacLabTraining: E,
            useNvidiaCosmos: {
                enabled: true,
                modelsPredict: {
                    text2world2B_v2: model(),
                    video2world2B_v2: model(),
                    text2world14B_v2: model(),
                    video2world14B_v2: model(),
                },
                modelsTransfer: { transfer2B: model() },
                modelsReason: { reason2B: model(), reason8B: model() },
            },
            useNvidiaCosmos3: {
                enabled: true,
                modelsOmni: {
                    nano16B: model(),
                    super64B: model(),
                    superText2Image64B: model(),
                    superImage2Video64B: model(),
                    edge4B: model({ maxVCpus: 64 }),
                    edgeReason4B: model({ maxVCpus: 64 }),
                    nanoReason16B: model(),
                },
            },
            useNvidiaGr00t: {
                enabled: true,
                modelsFinetune: { gr00tN1_7_3B: model() },
            },
            useNvidiaFoundationFlow: { enabled: true, maxVCpus: 32 },
            useImageTo3d: {
                enabled: true,
                maxVCpus: 48,
                models: { blenderagent: E },
            },
            useGenAiCadStepAgent: { enabled: true, runtime: "fargate" },
            deadlineCloudExecutionTypeEnabled: true,
        };
        const c = config({ useForAllLambdas: true }, privateServerless, pipelines);
        c.app.addons = { useGarnetFramework: E, usePhysnaSync: E };
        expect(totals(c, "isolated")).toEqual([282, 559]);
        expect(totals(c, "private")).toEqual([231, 457]);
        expect(totals(c, "public")).toEqual([5, 5]);
        // "Without Amazon EKS the private figure is ..."
        delete c.app.pipelines.useRapidPipeline.useEks;
        expect(totals(c, "private")).toEqual([205, 405]);
    });

    it("an internet-facing Application Load Balancer adds 9 / 18 to the public subnets", () => {
        const c = config({}, { useAlb: { enabled: true, usePublicSubnet: true } });
        expect(estimateSubnetAddresses(c).public).toEqual({ low: 9, high: 18 });
        expect(estimateSubnetAddresses(c).isolated).toEqual({ low: 9, high: 18 });
    });

    it("an internal Application Load Balancer takes its addresses in the isolated subnets", () => {
        const c = config({}, { useAlb: { enabled: true, usePublicSubnet: false } });
        expect(estimateSubnetAddresses(c).public.low).toBe(0);
        expect(estimateSubnetAddresses(c).isolated).toEqual({ low: 18, high: 36 });
    });
});

describe("estimateSubnetAddresses: single options and switches", () => {
    it("is zero without a VPC", () => {
        const c = config({ enabled: false });
        expect(estimateSubnetAddresses(c).isolated).toEqual({ low: 0, high: 0 });
    });

    it("counts no interface endpoint with addVpcEndpoints=false, but keeps the Lambda pairings", () => {
        expect(estimateSubnetAddresses(config({ addVpcEndpoints: false })).isolated.low).toBe(0);
        const c = config({ addVpcEndpoints: false, useForAllLambdas: true });
        expect(estimateSubnetAddresses(c).isolated.low).toBe(87);
    });

    it("counts no interface endpoint when addVpcEndpoints is absent (no default, as in the VPC builder)", () => {
        const c = config({ useForAllLambdas: true });
        delete c.app.useGlobalVpc.addVpcEndpoints;
        expect(estimateSubnetAddresses(c).isolated.low).toBe(87);
    });

    it("counts the AWS KMS endpoint, and two with FIPS", () => {
        const kms = { useKmsCmkEncryption: E };
        expect(estimateSubnetAddresses(config({}, kms)).isolated.low).toBe(10);
        expect(estimateSubnetAddresses(config({}, { ...kms, useFips: true })).isolated.low).toBe(
            11
        );
    });

    it("counts the execute-api endpoint of a private REST API", () => {
        const c = config({}, { api: { apiGatewayRest: { endpointType: "PRIVATE" } } });
        expect(estimateSubnetAddresses(c).isolated.low).toBe(10);
    });

    it("counts one cross-Region Amazon S3 endpoint per other Region", () => {
        const buckets = [
            { bucketRegion: "us-east-1" },
            { bucketRegion: "eu-west-1" },
            { bucketRegion: "eu-west-1" },
            { bucketRegion: "ap-south-1" },
        ];
        const app = { assetBuckets: { externalAssetBuckets: buckets } };
        expect(estimateSubnetAddresses(config({}, app)).isolated.low).toBe(11);
        const off = config({ addCrossRegionS3Endpoints: false }, app);
        expect(estimateSubnetAddresses(off).isolated.low).toBe(9);
    });

    it("counts the Bedrock endpoint for the Video SOP/BOM pipeline and Transcribe with it", () => {
        const c = config({}, {}, { useGenAiVideoSopBom: E });
        // 9 common + Bedrock + Transcribe + 3 shared Batch endpoints + 32 tasks
        expect(estimateSubnetAddresses(c).isolated.low).toBe(9 + 1 + 1 + 3 + 32);
    });

    it("scales Download as Zip with computeVcpu", () => {
        const at = (computeVcpu: number) =>
            estimateSubnetAddresses(
                config({}, {}, { useZipDownloads: { enabled: true, computeVcpu } })
            ).isolated.low - 12;
        expect(at(16)).toBe(8);
        expect(at(8)).toBe(16);
        expect(at(4)).toBe(32);
    });

    it("does not count a pipeline that is switched off", () => {
        const c = config({}, {}, { useZipDownloads: { enabled: false, computeVcpu: 4 } });
        expect(estimateSubnetAddresses(c).isolated.low).toBe(9);
    });

    it("puts GPU pipelines in the private subnets with the Amazon ECS endpoint", () => {
        const c = config({}, {}, { useSplatToolbox: E });
        expect(estimateSubnetAddresses(c).private).toEqual({ low: 2 + 1, high: 6 });
        expect(estimateSubnetAddresses(c).isolated.low).toBe(9 + 3);
    });

    it("counts the Cosmos 3 Edge environment once for edge4B and edgeReason4B", () => {
        const cosmos3 = (modelsOmni: object) =>
            config({}, {}, { useNvidiaCosmos3: { enabled: true, modelsOmni } });
        // 128 vCPU environment, 8 vCPU smallest: 8 per zone, + EFS mount target + Amazon ECS endpoint
        const edge = cosmos3({ edge4B: { enabled: true, maxVCpus: 64 } });
        expect(estimateSubnetAddresses(edge).private).toEqual({ low: 8 + 2, high: 20 });
        // 9 common + 3 shared Batch endpoints + the Amazon EFS endpoint
        expect(estimateSubnetAddresses(edge).isolated.low).toBe(9 + 3 + 1);
        const reason = cosmos3({ edgeReason4B: { enabled: true, maxVCpus: 64 } });
        expect(estimateSubnetAddresses(reason).private.low).toBe(8 + 2);
        // one shared environment sized by the larger maxVCpus
        const both = cosmos3({
            edge4B: { enabled: true, maxVCpus: 64 },
            edgeReason4B: { enabled: true, maxVCpus: 128 },
        });
        expect(estimateSubnetAddresses(both).private.low).toBe(16 + 2);
        const off = cosmos3({ edge4B: { enabled: false, maxVCpus: 64 } });
        expect(estimateSubnetAddresses(off).private.low).toBe(2);
    });

    it("counts the Cosmos 3 Nano environment once for nano16B and nanoReason16B", () => {
        const cosmos3 = (modelsOmni: object) =>
            config({}, {}, { useNvidiaCosmos3: { enabled: true, modelsOmni } });
        // 384 vCPU environment, 48 vCPU smallest: 4 per zone, + EFS mount target + Amazon ECS endpoint
        const reason = cosmos3({ nanoReason16B: { enabled: true, maxVCpus: 192 } });
        expect(estimateSubnetAddresses(reason).private.low).toBe(4 + 2);
        const both = cosmos3({
            nano16B: { enabled: true, maxVCpus: 96 },
            nanoReason16B: { enabled: true, maxVCpus: 192 },
        });
        expect(estimateSubnetAddresses(both).private.low).toBe(4 + 2);
    });

    it("pairs two functions with each Cosmos 3 model under useForAllLambdas", () => {
        const c = config(
            { useForAllLambdas: true },
            {},
            {
                useNvidiaCosmos3: {
                    enabled: true,
                    modelsOmni: {
                        edge4B: { enabled: true, maxVCpus: 64 },
                        edgeReason4B: { enabled: true, maxVCpus: 64 },
                        nanoReason16B: { enabled: true, maxVCpus: 192 },
                    },
                },
            }
        );
        // Edge 8 + Nano 4 + EFS 1 + Amazon ECS endpoint 1 + shared pairing 1 + 2 for each of 3 models
        expect(estimateSubnetAddresses(c).private.low).toBe(8 + 4 + 1 + 1 + 1 + 6);
    });

    it("counts the FoundationFlow environment and its functions in the private subnets", () => {
        const ff = (maxVCpus: number) => ({
            useNvidiaFoundationFlow: { enabled: true, maxVCpus },
        });
        // 8 instances per zone, 1 EFS mount target, the Amazon ECS endpoint
        expect(estimateSubnetAddresses(config({}, {}, ff(32))).private.low).toBe(8 + 1 + 1);
        expect(estimateSubnetAddresses(config({}, {}, ff(64))).private.low).toBe(16 + 1 + 1);
        // AWS Batch, Amazon ECR API, Amazon ECR Docker and Amazon EFS endpoints in the isolated subnets
        expect(estimateSubnetAddresses(config({}, {}, ff(32))).isolated.low).toBe(9 + 3 + 1);
        // with useForAllLambdas: the shared pairing and 2 for the pipeline
        const all = config({ useForAllLambdas: true }, {}, ff(32));
        expect(estimateSubnetAddresses(all).private.low).toBe(8 + 1 + 1 + 1 + 2);
    });

    it("counts FoundationFlow's own file system next to the Cosmos one", () => {
        const both = config(
            {},
            {},
            {
                useNvidiaFoundationFlow: { enabled: true, maxVCpus: 32 },
                useNvidiaCosmos: {
                    enabled: true,
                    modelsReason: { reason2B: { enabled: true, maxVCpus: 192 } },
                },
            }
        );
        // FoundationFlow 8 + Cosmos Reason 4 instances, 2 EFS mount targets, the Amazon ECS endpoint
        expect(estimateSubnetAddresses(both).private.low).toBe(8 + 4 + 2 + 1);
    });

    it("always gives the high-end as twice the low-end", () => {
        const c = config({ useForAllLambdas: true }, privateServerless, fargatePipelines);
        for (const g of Object.values(estimateSubnetAddresses(c))) expect(g.high).toBe(g.low * 2);
    });
});

describe("estimateSubnetAddresses: three Availability Zones", () => {
    const provisioned3 = (pipelines: object = {}) =>
        config(
            {},
            { openSearch: { useProvisioned: { enabled: true, availabilityZoneCount: 3 } } },
            pipelines
        );

    it("reads the zone count from Provisioned OpenSearch", () => {
        expect(availabilityZoneCount(provisioned3())).toBe(3);
        expect(availabilityZoneCount(config())).toBe(2);
    });

    it("keeps the per-zone figures of endpoints and the domain, which are the same in every zone", () => {
        expect(estimateSubnetAddresses(provisioned3()).isolated.low).toBe(27 - 5);
    });

    it("spreads tasks over three zones (two thirds of the two-zone figure, rounded up)", () => {
        const c = provisioned3({ useZipDownloads: { enabled: true, computeVcpu: 16 } });
        // 9 common + 10 search and Bedrock + 3 domain + 3 Batch endpoints + ceil(8 * 2 / 3) tasks
        expect(estimateSubnetAddresses(c).isolated.low).toBe(9 + 9 + 1 + 3 + 3 + 6);
    });
});

describe("the documented example profiles", () => {
    it("are the ones the page lists", () => {
        const page = fs.readFileSync(
            path.join(
                __dirname,
                "../../../documentation/docusaurus-site/docs/architecture/networking.md"
            ),
            "utf8"
        );
        for (const text of [
            "14 / 23",
            "103 / 201",
            "27 / 49",
            "266 / 527",
            "282 / 559",
            "231 / 457",
            "205 / 405",
        ]) {
            expect(page).toContain(text);
        }
    });
});
