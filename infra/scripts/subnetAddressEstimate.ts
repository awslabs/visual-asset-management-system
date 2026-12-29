/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Free addresses a subnet needs, derived from the enabled features in the configuration file.
 *
 * Pure and offline: it reads the configuration only (no AWS call, no Region table), so it is the same in
 * every partition. The options that exist only in the commercial partition (AWS Deadline Cloud, the
 * `agentcore` runtime, cross-Region Amazon S3 endpoints) are rejected by `getConfig()` elsewhere, so a
 * configuration that reaches a deploy there never enables them.
 *
 * THE FIGURES live in one place: the `Option` rows built by `buildOptions` below. They are the figures of
 * the "IP Addresses by Option" tables in documentation/docusaurus-site/docs/architecture/networking.md
 * (section "CIDR and IP Address Planning"), per Availability Zone subnet for 2 zones. Change a row here and
 * in that page together; test/config/subnetAddressEstimate.test.ts pins the documented example profiles
 * ("Does Each Subnet Fit?") so the two cannot drift apart.
 *
 * Rules (the page's "Planning Assumptions"):
 *  - low-end is the addresses the enabled options take at their maximum, per zone;
 *  - high-end is twice the low-end figure (the one buffer rule);
 *  - the 5 addresses AWS reserves in each subnet are NOT in these figures. EC2 `AvailableIpAddressCount`
 *    already excludes them, so a subnet needs `low` free addresses (and should have `high`); the
 *    documented subnet totals are `low + 5` and `high + 5`.
 *
 * Approximations, all on the safe side of a false FAIL (a wrong FAIL blocks a correct deployment):
 *  - Lambda pairings of the isolated-subnet Fargate pipelines (23 for all eight) are shared out in
 *    proportion to the pipelines enabled, rounded up; the page gives only the total.
 *  - The Lambda pairings with `useForAllLambdas` are the default-configuration 87, whatever the search
 *    placement; the page's figure assumes a private Serverless collection.
 *  - Instance and task counts scale with the configured `maxVCpus` / `computeVcpu` / tier vCPUs relative to
 *    the page's defaults. The smallest allowed instance type is taken as the documented default.
 */

export type SubnetGroup = "isolated" | "private" | "public";

export interface SubnetAddressNeed {
    /** Free addresses the subnet needs at the low-end (fail below this). */
    low: number;
    /** Free addresses the subnet should have at the high-end (warn below this). Twice `low`. */
    high: number;
}

export type SubnetAddressEstimate = Record<SubnetGroup, SubnetAddressNeed>;

/** Addresses AWS reserves in every subnet; add to `low` / `high` for the documented subnet totals. */
export const RESERVED_SUBNET_ADDRESSES = 5;

/** Availability Zones of the deployment: the Provisioned OpenSearch zone count (2 or 3), else 2. */
export function availabilityZoneCount(config: any): number {
    const os = config?.app?.openSearch?.useProvisioned;
    return os?.enabled === true && Number(os?.availabilityZoneCount) === 3 ? 3 : 2;
}

interface Option {
    group: SubnetGroup;
    /** Low-end addresses per zone, for 2 zones. */
    low: number;
    /**
     * `fixed`: the same in every zone (an endpoint, a Lambda pairing, a mount target, a domain node).
     * `spread`: tasks and instances, which divide across the zones (a 3-zone deployment holds 2/3 of the
     * 2-zone figure in each).
     */
    kind: "fixed" | "spread";
}

const on = (o: any): boolean => o?.enabled === true;
const num = (v: unknown, fallback: number): number => {
    const n = Number(v);
    return Number.isFinite(n) && n > 0 ? n : fallback;
};
/** `low` scaled by configured / documented-default, rounded up. */
const scaled = (low: number, configured: unknown, reference: number): number =>
    Math.ceil((low * num(configured, reference)) / reference);

/**
 * `app.pipelines.*` options that run on AWS Fargate in the isolated subnets, with the number of tasks at
 * maximum per zone (2 zones) from the "Pipelines on AWS Fargate in the Isolated Subnets" table.
 */
function isolatedFargateTasks(p: any): number[] {
    const tasks: number[] = [];
    if (on(p.useConversion3dBasic) && on(p.useConversion3dBasic.batchTier)) tasks.push(16);
    if (on(p.usePreview3dThumbnail) || on(p.useMediaPreviews)) {
        tasks.push(Math.ceil(128 / num(p.usePreview3dThumbnail?.computeTiers?.standard?.vcpu, 4)));
    }
    if (on(p.useSystemGenAiMetadata) && p.useSystemGenAiMetadata.useFargateRenderer === true)
        tasks.push(8);
    if (on(p.usePreviewPcPotreeViewer)) tasks.push(16);
    if (on(p.useConversionCoordinateTransform)) tasks.push(8);
    if (on(p.useCogConversion)) tasks.push(16);
    if (on(p.useGenAiVideoSopBom)) tasks.push(32);
    if (on(p.useZipDownloads)) tasks.push(Math.ceil(128 / num(p.useZipDownloads.computeVcpu, 16)));
    return tasks;
}

/** Number of enabled models in a `models*` block. */
const enabledModels = (block: any): number =>
    Object.values(block ?? {}).filter((m: any) => m?.enabled === true).length;

function buildOptions(config: any): Option[] {
    const app = config?.app ?? {};
    const vpc = app.useGlobalVpc ?? {};
    const p = app.pipelines ?? {};
    const out: Option[] = [];
    const add = (group: SubnetGroup, low: number, kind: "fixed" | "spread" = "fixed") => {
        if (low > 0) out.push({ group, low, kind });
    };

    const allLambdas = vpc.useForAllLambdas === true;
    // Interface endpoints exist only when VAMS creates them (getConfig sets no default, so an absent key creates
    // none, like the VPC builder); with addVpcEndpoints=false the operator's own
    // endpoints take the addresses and are not in the configuration.
    const endpoints = vpc.addVpcEndpoints === true;
    const endpoint = (group: SubnetGroup, n = 1) => endpoints && add(group, n);

    const provisioned = on(app.openSearch?.useProvisioned);
    const privateServerless =
        on(app.openSearch?.useServerless) && app.openSearch.useServerless.allowPublic === false;
    const vectorSearch = on(app.vectorSearch);
    // lib/helper/searchPlacement.ts searchLambdasInVpc()
    const searchInVpc = provisioned || allLambdas || privateServerless;
    const alb = on(app.useAlb);
    const albPublic = alb && app.useAlb.usePublicSubnet === true;

    // ---- Core and Search (isolated) ----
    endpoint("isolated", 9); // SSM, Lambda, STS, Logs, Step Functions, SNS, SQS, EventBridge, Secrets Manager
    if (on(app.useKmsCmkEncryption)) endpoint("isolated", app.useFips === true ? 2 : 1);
    if (app.api?.apiGatewayRest?.endpointType === "PRIVATE") endpoint("isolated"); // execute-api
    if (endpoints && vpc.addCrossRegionS3Endpoints !== false) {
        const region = config?.env?.region;
        const regions = new Set<string>();
        for (const b of app.assetBuckets?.externalAssetBuckets ?? []) {
            const r = b?.bucketRegion;
            if (r && r !== "UNDEFINED" && r !== region) regions.add(r);
        }
        add("isolated", regions.size);
    }
    if (allLambdas) add("isolated", 87);
    else if (searchInVpc) add("isolated", 9); // the nine search, indexing and vector search functions
    const bedrockFromAllLambdas =
        allLambdas &&
        ((on(p.useSystemGenAiMetadata) && p.useSystemGenAiMetadata.useGenAiAnalysis !== false) ||
            vectorSearch);
    const bedrockFromSearch = vectorSearch && searchInVpc;
    const videoSopBom = on(p.useGenAiVideoSopBom);
    if (bedrockFromAllLambdas || bedrockFromSearch || videoSopBom) endpoint("isolated");
    if (privateServerless) endpoint("isolated"); // aoss-data
    if (provisioned) add("isolated", 3); // AWS reserves 3 per data node per zone; one data node per zone
    if (alb) {
        // 8 free addresses per load balancer zone, plus the Amazon S3 endpoint of addAlbS3SpecialVpcEndpoint
        const s3 = endpoints && app.useAlb.addAlbS3SpecialVpcEndpoint !== false ? 1 : 0;
        add(albPublic ? "public" : "isolated", 8 + s3);
    }
    // The NAT gateways belong to a VPC that VAMS creates; an imported VPC brings its own.
    if (allLambdas && p.deadlineCloudExecutionTypeEnabled === true) {
        endpoint("isolated"); // deadline.management
        add("isolated", 1); // job callback function pairing
    }
    const cad = p.useGenAiCadStepAgent;
    const cadAgentCore = on(cad) && cad.runtime === "agentcore";
    const cadFargate = on(cad) && cad.runtime === "fargate";
    if (allLambdas && cadAgentCore) {
        endpoint("isolated"); // bedrock-agentcore
        add("isolated", 5);
    }

    // ---- Add-ons using the VPC ----
    const addons = app.addons ?? {};
    if (allLambdas && on(addons.useGarnetFramework)) add("isolated", 3);
    if (allLambdas && on(addons.usePhysnaSync)) add("isolated", 3);
    if (on(addons.useEdhWorkstations)) {
        const edh = addons.useEdhWorkstations;
        if (edh.lambdaSubnets === "private") {
            add("private", 1);
            endpoint("isolated"); // Amazon EC2 endpoint
        } else {
            add("isolated", 2);
        }
        if (on(edh.containers)) add("isolated", 1);
        if (on(edh.amiBuilds)) add("isolated", 3);
    }
    const mirisUpload = on(addons.useMirisStreaming) && on(addons.useMirisStreaming.upload);
    if (mirisUpload) {
        add("private", 64, "spread"); // 128 tasks at maximum
        endpoint("isolated", 3); // AWS Batch and Amazon ECR endpoints
    }

    // ---- Pipelines on AWS Fargate in the isolated subnets ----
    const fargate = isolatedFargateTasks(p);
    for (const t of fargate) add("isolated", t, "spread");
    const batchEndpoints =
        fargate.length > 0 ||
        on(p.useRapidPipeline?.useEcs) ||
        on(p.useRapidPipeline?.useEks) ||
        on(p.useModelOps) ||
        on(p.useSplatToolbox) ||
        on(p.useIsaacLabTraining) ||
        on(p.useNvidiaCosmos) ||
        on(p.useNvidiaCosmos3) ||
        on(p.useNvidiaGr00t) ||
        on(p.useNvidiaFoundationFlow) ||
        cadFargate ||
        on(p.useImageTo3d);
    if (batchEndpoints) endpoint("isolated", 3); // AWS Batch, Amazon ECR API, Amazon ECR Docker
    if (videoSopBom) endpoint("isolated"); // Amazon Transcribe (the Bedrock endpoint is counted above)
    if (allLambdas && fargate.length > 0) {
        add("isolated", Math.ceil((23 * fargate.length) / 8));
    }

    // ---- Pipelines on GPU instances and Amazon ECS in the private subnets ----
    const cosmos = p.useNvidiaCosmos;
    const cosmos3 = p.useNvidiaCosmos3;
    const gr00t = p.useNvidiaGr00t;
    const foundationFlow = p.useNvidiaFoundationFlow;
    const image = p.useImageTo3d;
    const splat = on(p.useSplatToolbox);
    const isaac = on(p.useIsaacLabTraining);
    const rapidEcs = on(p.useRapidPipeline?.useEcs);
    const rapidEks = on(p.useRapidPipeline?.useEks);
    const modelOps = on(p.useModelOps);

    const maxV = (block: any, key?: string) => (key ? block?.[key]?.maxVCpus : block?.maxVCpus);
    let cosmosModelCount = 0;
    if (on(cosmos)) {
        const predict2b = ["text2world2B_v2", "video2world2B_v2"].filter(
            (k) => cosmos.modelsPredict?.[k]?.enabled === true
        );
        const predict14b = ["text2world14B_v2", "video2world14B_v2"].filter(
            (k) => cosmos.modelsPredict?.[k]?.enabled === true
        );
        const reason = ["reason2B", "reason8B"].filter(
            (k) => cosmos.modelsReason?.[k]?.enabled === true
        );
        const transfer = cosmos.modelsTransfer?.transfer2B?.enabled === true;
        if (predict2b.length)
            add("private", scaled(4, maxV(cosmos.modelsPredict, predict2b[0]), 192), "spread");
        if (reason.length)
            add("private", scaled(4, maxV(cosmos.modelsReason, reason[0]), 192), "spread");
        if (predict14b.length)
            add("private", scaled(1, maxV(cosmos.modelsPredict, predict14b[0]), 192), "spread");
        if (transfer)
            add("private", scaled(1, maxV(cosmos.modelsTransfer, "transfer2B"), 192), "spread");
        cosmosModelCount += enabledModels(cosmos.modelsPredict);
        cosmosModelCount += enabledModels(cosmos.modelsReason);
        cosmosModelCount += transfer ? 1 : 0;
    }
    if (on(cosmos3)) {
        const omni = cosmos3.modelsOmni ?? {};
        // One environment per tier, shared by its keys; its maxvCpus is twice the largest maxVCpus of the
        // enabled keys, with the construct's floor (cosmos3-construct.ts: 48 Nano, 8 Edge).
        const tierMaxVCpus = (keys: string[], fallback: number, floor: number) =>
            Math.max(
                ...keys
                    .filter((k) => omni[k]?.enabled === true)
                    .map((k) => num(omni[k].maxVCpus, fallback)),
                floor
            );
        const nanoKeys = ["nano16B", "nanoReason16B"];
        if (nanoKeys.some((k) => omni[k]?.enabled === true))
            add("private", scaled(4, tierMaxVCpus(nanoKeys, 192, 48), 192), "spread");
        // Edge: 128 vCPU environment by default (maxVCpus 64 x 2), g6e.2xlarge (8 vCPU) smallest
        const edgeKeys = ["edge4B", "edgeReason4B"];
        if (edgeKeys.some((k) => omni[k]?.enabled === true))
            add("private", scaled(8, tierMaxVCpus(edgeKeys, 64, 8), 64), "spread");
        const supers = ["super64B", "superText2Image64B", "superImage2Video64B"].filter(
            (k) => omni[k]?.enabled === true
        );
        if (supers.length) add("private", scaled(1, omni[supers[0]].maxVCpus, 192), "spread");
        cosmosModelCount += enabledModels(omni);
    }
    // The GR00T N1.7 compute environment, sized by its maxVCpus.
    const gr00tModels = on(gr00t)
        ? ["gr00tN1_7_3B"].filter((k) => gr00t.modelsFinetune?.[k]?.enabled === true)
        : [];
    for (const k of gr00tModels)
        add("private", scaled(12, maxV(gr00t.modelsFinetune, k), 192), "spread");
    // FoundationFlow: 64 vCPU environment (maxVCpus 32 x 2), g6e.xlarge (4 vCPU) smallest default type
    if (on(foundationFlow)) add("private", scaled(8, foundationFlow.maxVCpus, 32), "spread");
    if (on(image)) {
        add("private", scaled(6, image.maxVCpus, 48), "spread");
        if (image.models?.blenderagent?.enabled === true)
            add("private", scaled(12, image.maxVCpus, 48), "spread");
    }
    if (splat) add("private", 2, "spread");
    if (isaac) add("private", 16, "spread");
    if (cadFargate) add("private", 64, "spread");
    if (rapidEcs) add("private", 5, "spread");
    if (modelOps) add("private", 5, "spread");
    if (rapidEks) {
        const eks = p.useRapidPipeline.useEks;
        add("private", 6); // 7 cluster and kubectl handler functions share 6 pairings
        add("private", 2); // cluster ENIs
        add("private", 8 * num(eks.desiredNodes, 2), "spread"); // node and warm pod addresses
        if (allLambdas) add("private", 2); // the pipeline's own functions
    }
    // EFS mount targets (one file system each) and the EFS interface endpoint
    const efsCosmos = on(cosmos) || on(cosmos3);
    const efsCount =
        (efsCosmos ? 1 : 0) +
        (on(gr00t) ? 1 : 0) +
        (on(foundationFlow) ? 1 : 0) +
        (on(image) ? 1 : 0);
    add("private", efsCount);
    if (efsCount > 0) endpoint("isolated");
    if (isaac) {
        add("isolated", 1); // Isaac Lab training places its mount targets in the isolated subnets
        endpoint("isolated", 2); // Amazon ECS Agent and Amazon ECS Telemetry
    }
    // The Amazon ECS endpoint is one endpoint: in the private subnets when any private pipeline needs it,
    // in the isolated subnets when only Isaac Lab training does.
    const needsEcsPrivate =
        modelOps ||
        rapidEcs ||
        rapidEks ||
        splat ||
        on(cosmos) ||
        on(cosmos3) ||
        on(gr00t) ||
        on(foundationFlow) ||
        cadFargate ||
        on(image);
    if (needsEcsPrivate) endpoint("private");
    else if (isaac) endpoint("isolated");

    if (allLambdas) {
        // Lambda pairings of the private-subnet pipelines (one pairing, the VPC endpoint security group,
        // is shared by all of them and counted once).
        const sharedPrivate =
            splat || efsCosmos || on(gr00t) || on(foundationFlow) || on(image) || isaac;
        if (sharedPrivate) add("private", 1);
        if (splat) add("private", 2);
        add("private", 2 * cosmosModelCount);
        if (on(gr00t)) add("private", 2 * Math.max(1, gr00tModels.length));
        if (on(foundationFlow)) add("private", 2);
        if (on(image)) add("private", 2);
        if (cadFargate) add("private", 5);
        // Lambda pairings in the isolated subnets of RapidPipeline on Amazon ECS and ModelOps
        if (rapidEcs) add("isolated", 2);
        if (modelOps) add("isolated", 2);
    }
    return out;
}

/**
 * Free addresses each subnet group needs, per Availability Zone, for the configuration.
 * `useGlobalVpc.enabled` false (no VPC) needs nothing.
 */
export function estimateSubnetAddresses(config: any): SubnetAddressEstimate {
    const result: SubnetAddressEstimate = {
        isolated: { low: 0, high: 0 },
        private: { low: 0, high: 0 },
        public: { low: 0, high: 0 },
    };
    if (config?.app?.useGlobalVpc?.enabled !== true) return result;
    const zones = availabilityZoneCount(config);
    const lows: Record<SubnetGroup, number> = { isolated: 0, private: 0, public: 0 };
    for (const o of buildOptions(config)) {
        lows[o.group] += o.kind === "spread" && zones === 3 ? Math.ceil((o.low * 2) / 3) : o.low;
    }
    for (const g of ["isolated", "private", "public"] as SubnetGroup[]) {
        result[g] = { low: lows[g], high: lows[g] * 2 };
    }
    return result;
}
