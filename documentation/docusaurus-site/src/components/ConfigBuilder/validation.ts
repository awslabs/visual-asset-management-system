/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Validation rules ported rule-by-rule from `getConfig()` in
 * infra/config/config.ts. This is the fidelity contract: when config.ts adds
 * or changes a `throw new Error(...)` (or a meaningful `console.warn`), mirror
 * it here.
 *
 * Each section below names the `getConfig()` block it mirrors by quoting that
 * block's leading comment or its error-message text — search config.ts for the
 * quoted string to find it. Anchors are quoted rather than given as line numbers
 * because a line number goes stale silently: a wrong one reads exactly like a
 * right one until the file is opened.
 *
 * Predicates return true when the rule is VIOLATED (errors) or its advisory
 * condition is active (warnings).
 *
 * Note on ordering: the builder runs `applyDerived()` before evaluating rules.
 * `applyDerived()` mirrors the normalizations `getConfig()` performs (see `derived.ts`), so the
 * config these rules read is what `getConfig()` would validate. Where config.ts rejects a
 * configuration rather than adjusting it — the VPC requirement is the worked example (config.ts:
 * "Features that require a VPC") — the rejection is mirrored here as an error rule, not applied as
 * a mutation there.
 *
 * Each add-on's rules live in its module under `addon/` and join `RULES` through `ADDON_RULES`; their
 * anchors quote the add-on's configuration module under infra/config/addon/.
 */

import type { ConfigShape, Rule } from "./types";
import { isCidr, isVpceId } from "./fields/presignedUrlFormats";
import { ipAddressFamily } from "./fields/ipAddressFormats";
import {
    BEDROCK_MODEL_ID_MAX_LENGTH,
    SYSTEM_GENAI_MAX_MAX_TOKENS,
    SYSTEM_GENAI_MIN_MAX_TOKENS,
    embeddingFamilySummary,
    embeddingModelFamily,
    bedrockModelRejectsTemperature,
    bedrockProfilePrefixIssue,
    systemGenAiModelIdIssue,
} from "./fields/bedrockModelFormats";
import {
    g,
    INTERNAL_ENDPOINT_HOST_MESSAGE,
    isAbsent,
    isBlank,
    isInternalHostname,
    isUnset,
    isValidUrl,
    PARTITION_DNS_SUFFIXES,
    partitionForRegionName,
    SECRETSMANAGER_ARN_PATTERN,
    urlHostname,
} from "./ruleHelpers";
import type { VpcRequiringFeature } from "./ruleHelpers";
import { ADDON_RULES, ADDON_VPC_REQUIRING_FEATURES } from "./addon";

// Regexes copied verbatim from config.ts.
const CERT_ARN_PATTERN = /^arn:aws[a-z-]*:acm:us-east-1:\d{12}:certificate\/[a-f0-9-]+$/;
const ACM_CERTIFICATE_ARN_PATTERN =
    /^arn:(aws[a-z-]*):acm:([a-z0-9-]+):\d{12}:certificate\/[a-f0-9-]+$/;
const API_CUSTOM_DOMAIN_HOST_PATTERN =
    /^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/;
const ROUTE53_HOSTED_ZONE_ID_PATTERN = /^Z[A-Z0-9]{1,31}$/;
// config.ts EXTERNAL_OAUTH_USER_ID_CLAIM_PATTERN and EXTERNAL_OAUTH_JWT_AUDIENCE_CLAIMS.
const EXTERNAL_OAUTH_USER_ID_CLAIM_PATTERN = /^(?!vams:)[A-Za-z0-9_:.-]+$/i;
const EXTERNAL_OAUTH_JWT_AUDIENCE_CLAIMS = ["aud", "client_id"];
// config.ts API_CUSTOM_DOMAIN_PARTITIONS.
const API_CUSTOM_DOMAIN_PARTITIONS = ["aws", "aws-us-gov"];
// config.ts VECTOR_SEARCH_PARTITIONS.
const VECTOR_SEARCH_PARTITIONS = ["aws", "aws-us-gov"];
const COMMERCIAL_DNS_SUFFIX = "amazonaws.com";
// config.ts GPU_FAMILIES_OFFERED_BY_REGION (exported so infra/test/config/gpuPipelinePartitionOffering.test.ts
// can pin the copy), GPU_INSTANCE_TYPE_LISTS and the PARTITION_LABELS the checkGpuInstanceTypeOfferings()
// messages use.
export const GPU_FAMILIES_OFFERED_BY_REGION: Readonly<Record<string, readonly string[]>> = {
    "ap-northeast-1": [
        "g4dn",
        "g5",
        "g5g",
        "g6",
        "g6e",
        "g6f",
        "g7",
        "g7e",
        "gr6",
        "gr6f",
        "p3dn",
        "p4d",
        "p4de",
        "p5",
        "p5en",
        "p6-b300",
    ],
    "ap-northeast-2": [
        "g4dn",
        "g5",
        "g5g",
        "g6",
        "g6e",
        "g6f",
        "g7",
        "g7e",
        "gr6",
        "gr6f",
        "p4d",
        "p5",
        "p5en",
        "p6-b300",
    ],
    "ap-northeast-3": ["g4dn", "g6e"],
    "ap-south-1": [
        "g4dn",
        "g5",
        "g6",
        "g6e",
        "g6f",
        "g7",
        "g7e",
        "gr6",
        "gr6f",
        "p4d",
        "p5",
        "p5e",
        "p5en",
        "p6-b200",
    ],
    "ap-southeast-1": ["g4dn", "g5g", "p4de"],
    "ap-southeast-2": ["g4dn", "g5", "g6", "g6f", "g7", "g7e", "gr6", "gr6f", "p4d", "p5", "p5e"],
    "ca-central-1": ["g4dn", "g5", "g6", "g6f", "g7", "g7e", "gr6", "gr6f", "p4d", "p5", "p5en"],
    "eu-central-1": [
        "g4dn",
        "g5",
        "g5g",
        "g6",
        "g6e",
        "g6f",
        "g7",
        "g7e",
        "gr6",
        "gr6f",
        "p4d",
        "p4de",
        "p5",
    ],
    "eu-north-1": [
        "g4dn",
        "g5",
        "g6",
        "g6e",
        "g6f",
        "g7",
        "g7e",
        "gr6",
        "gr6f",
        "p4d",
        "p5",
        "p5e",
        "p5en",
        "p6-b200",
    ],
    "eu-west-1": ["g4dn", "g5", "p3dn", "p4d"],
    "eu-west-2": [
        "g4dn",
        "g5",
        "g6",
        "g6f",
        "g7",
        "g7e",
        "gr6",
        "gr6f",
        "p4d",
        "p5",
        "p5e",
        "p6-b300",
    ],
    "eu-west-3": ["g4dn", "g5", "g6", "gr6", "p5", "p6-b200"],
    "sa-east-1": ["g4dn", "g5", "g6", "g6f", "g7", "gr6", "gr6f", "p4d", "p5", "p5e", "p6-b300"],
    "us-east-1": [
        "g4dn",
        "g5",
        "g5g",
        "g6",
        "g6e",
        "g6f",
        "g7",
        "g7e",
        "gr6",
        "gr6f",
        "p3dn",
        "p4d",
        "p4de",
        "p5",
        "p5e",
        "p5en",
        "p6-b200",
        "p6-b300",
    ],
    "us-east-2": [
        "g4dn",
        "g5",
        "g6",
        "g6e",
        "g6f",
        "g7",
        "g7e",
        "gr6",
        "gr6f",
        "p4d",
        "p5",
        "p5e",
        "p5en",
        "p6-b200",
    ],
    "us-west-1": ["g4dn", "p5", "p5en"],
    "us-west-2": [
        "g4dn",
        "g5",
        "g5g",
        "g6",
        "g6e",
        "g6f",
        "g7",
        "g7e",
        "gr6",
        "gr6f",
        "p3dn",
        "p4d",
        "p4de",
        "p5",
        "p5e",
        "p5en",
        "p6-b200",
        "p6-b300",
        "p7-rubin",
    ],
    "us-gov-west-1": ["g4dn", "g6", "g7", "gr6", "p3dn", "p4d", "p5", "p5en", "p6-b200"],
    "us-gov-east-1": ["g4dn", "g6", "gr6", "p3dn", "p6-b200", "p6-b300"],
    "eusc-de-east-1": ["g6"],
};
const GPU_INSTANCE_TYPE_LISTS: ReadonlyArray<{
    block: string;
    switches: readonly string[];
    offSwitch?: string;
    sizedFor?: readonly string[];
}> = [
    {
        block: "useConversion3dBasic.nvidiaCadConverter",
        switches: [
            "useConversion3dBasic.enabled",
            "useConversion3dBasic.nvidiaCadConverter.enabled",
        ],
        offSwitch: "useConversion3dBasic.nvidiaCadConverter.cpuOnlyWithLicense",
    },
    { block: "useIsaacLabTraining", switches: ["useIsaacLabTraining.enabled"] },
    { block: "useImageTo3d", switches: ["useImageTo3d.enabled"] },
    ...(
        [
            ["useNvidiaCosmos", "modelsPredict.text2world2B_v2", ["g6e", "g5"]],
            ["useNvidiaCosmos", "modelsPredict.video2world2B_v2", ["g6e", "g5"]],
            ["useNvidiaCosmos", "modelsPredict.text2world14B_v2", ["g6e", "p5"]],
            ["useNvidiaCosmos", "modelsPredict.video2world14B_v2", ["g6e", "p5"]],
            ["useNvidiaCosmos", "modelsTransfer.transfer2B", ["g6e", "p5"]],
            ["useNvidiaCosmos", "modelsReason.reason2B", ["g6e", "g5"]],
            ["useNvidiaCosmos", "modelsReason.reason8B", ["g6e"]],
            ["useNvidiaCosmos3", "modelsOmni.nano16B", ["g6e"]],
            ["useNvidiaCosmos3", "modelsOmni.super64B", ["p5", "p5e", "p4de"]],
            ["useNvidiaCosmos3", "modelsOmni.superText2Image64B", ["p5", "p5e"]],
            ["useNvidiaCosmos3", "modelsOmni.superImage2Video64B", ["p5", "p5e", "p4de"]],
            ["useNvidiaCosmos3", "modelsOmni.edge4B", ["g6e", "g5"]],
            ["useNvidiaCosmos3", "modelsOmni.edgeReason4B", ["g6e", "g5"]],
            ["useNvidiaCosmos3", "modelsOmni.nanoReason16B", ["g6e"]],
            ["useNvidiaGr00t", "modelsFinetune.gr00tN1_7_3B", ["g6e"]],
        ] as const
    ).map(([pipeline, tier, sizedFor]) => ({
        block: `${pipeline}.${tier}`,
        switches: [`${pipeline}.enabled`, `${pipeline}.${tier}.enabled`],
        sizedFor,
    })),
    // One model, so the block is the tier: its shipped lists are drawn from G6, G5 and G6e.
    {
        block: "useNvidiaFoundationFlow",
        switches: ["useNvidiaFoundationFlow.enabled"],
        sizedFor: ["g6", "g5", "g6e"],
    },
];
const GPU_PARTITION_LABELS: Record<string, string> = {
    aws: "commercial partition",
    "aws-us-gov": "AWS GovCloud (US) partition",
    "aws-eusc": "AWS European Sovereign Cloud partition",
};
/** config.ts gpuFamilyName and joinAnd. */
const gpuFamilyName = (family: string): string =>
    family.charAt(0).toUpperCase() + family.slice(1).replace(/-([a-z])/g, (m) => m.toUpperCase());
const joinAnd = (items: readonly string[]): string =>
    items.length < 2
        ? items.join("")
        : `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`;

/**
 * What checkGpuInstanceTypeOfferings() in config.ts sees for one GPU list: undefined when the list is not
 * checked (its switches are off, the GPU is off, the Region is unset or not in the offering table, or the
 * list is empty), and otherwise the listed types split into offered and not offered.
 */
function gpuListOffering(cfg: ConfigShape, entry: (typeof GPU_INSTANCE_TYPE_LISTS)[number]) {
    const region = g(cfg, "env.region");
    if (typeof region !== "string") return undefined;
    const offered = GPU_FAMILIES_OFFERED_BY_REGION[region];
    if (!offered) return undefined;
    const p = (path: string) => g(cfg, `app.pipelines.${path}`);
    if (!entry.switches.every((s) => !!p(s)) || (entry.offSwitch && p(entry.offSwitch) === true)) {
        return undefined;
    }
    const list = p(`${entry.block}.instanceTypes`);
    if (!Array.isArray(list) || list.length === 0) return undefined;
    const types = list.filter((t): t is string => typeof t === "string");
    const familyOf = (t: string) => t.split(".")[0];
    const partition = partitionForRegionName(region) ?? "";
    return {
        region,
        partition,
        // config.ts RESTRICTED_GPU_PARTITIONS: only there is a list with no offered type an error.
        restricted: partition === "aws-us-gov" || partition === "aws-eusc",
        where: `${region} (${GPU_PARTITION_LABELS[partition] ?? `'${partition}' partition`})`,
        offered,
        types,
        listed: types.filter((t) => offered.includes(familyOf(t))),
        unoffered: types.filter((t) => !offered.includes(familyOf(t))),
        sizedForOffered: entry.sizedFor?.some((f) => offered.includes(f)) ?? false,
        listsSizedFor: types.some(
            (t) => offered.includes(familyOf(t)) && (entry.sizedFor?.includes(familyOf(t)) ?? false)
        ),
    };
}

// config.ts DEFAULT_SPLAT_TOOLBOX_INSTANCE_TYPES and RESTRICTED_PARTITION_SPLAT_TOOLBOX_INSTANCE_TYPES.
export const SPLAT_TOOLBOX_INSTANCE_TYPES = [
    "g5.4xlarge",
    "g5.8xlarge",
    "g6.4xlarge",
    "g6.8xlarge",
];
export const RESTRICTED_PARTITION_SPLAT_TOOLBOX_INSTANCE_TYPES = ["g6.4xlarge", "g6.8xlarge"];

/**
 * What checkGpuInstanceTypeOfferings() in config.ts sees for the Gaussian splat toolbox: undefined when it is
 * off or the Region is unset or not in the offering table, and otherwise its partition's list and the types
 * the Region offers.
 */
function splatToolboxOffering(cfg: ConfigShape) {
    const region = g(cfg, "env.region");
    if (typeof region !== "string" || !g(cfg, "app.pipelines.useSplatToolbox.enabled"))
        return undefined;
    const offered = GPU_FAMILIES_OFFERED_BY_REGION[region];
    if (!offered) return undefined;
    const partition = partitionForRegionName(region) ?? "";
    const types =
        partition === "aws-us-gov" || partition === "aws-eusc"
            ? RESTRICTED_PARTITION_SPLAT_TOOLBOX_INSTANCE_TYPES
            : SPLAT_TOOLBOX_INSTANCE_TYPES;
    return {
        where: `${region} (${GPU_PARTITION_LABELS[partition] ?? `'${partition}' partition`})`,
        types,
        listed: types.filter((t) => offered.includes(t.split(".")[0])),
    };
}

/**
 * A configured GPU list as config.ts checkGpuInstanceTypeOfferings() leaves it for the compute environment:
 * in a commercial Region of the offering table, a list that names a type the Region offers loses the types it
 * does not offer; otherwise the list as written. The caller applies it only where that check runs (the
 * list's pipeline switches on).
 */
function deployedGpuList(cfg: ConfigShape, list: unknown): unknown {
    const region = g(cfg, "env.region");
    if (typeof region !== "string" || !Array.isArray(list)) return list;
    const offered = GPU_FAMILIES_OFFERED_BY_REGION[region];
    const partition = partitionForRegionName(region) ?? "";
    if (!offered || partition === "aws-us-gov" || partition === "aws-eusc") return list;
    const kept = list.filter(
        (t): t is string => typeof t === "string" && offered.includes(t.split(".")[0])
    );
    return kept.length > 0 ? kept : list;
}

/**
 * The partition DNS suffix implied by `env.region`, or undefined when the region is unset — the
 * deploy-time region can still come from CDK context or the environment, which the browser cannot
 * read, so the partition is unknowable and suffix-specific rules stay silent.
 */
function partitionDnsSuffix(cfg: ConfigShape): string | undefined {
    const region = g(cfg, "env.region");
    if (isUnset(region) || typeof region !== "string") return undefined;
    const match = PARTITION_DNS_SUFFIXES.find((entry) => region.startsWith(entry.prefix));
    return match ? match.suffix : COMMERCIAL_DNS_SUFFIX;
}

/**
 * SQS queue URL pattern: https://sqs.<region>.<dnsSuffix>/<account>/<queue>. The suffix is pinned to
 * the configured region's partition. When the region is unset any known partition suffix is accepted,
 * so a blank region reports only a genuinely malformed URL.
 */
function sqsUrlPattern(cfg: ConfigShape): RegExp {
    const suffix = partitionDnsSuffix(cfg);
    const suffixes = suffix
        ? [suffix]
        : [COMMERCIAL_DNS_SUFFIX, ...PARTITION_DNS_SUFFIXES.map((entry) => entry.suffix)];
    const alternation = [...new Set(suffixes)]
        .map((entry) => entry.replace(/\./g, "\\."))
        .join("|");
    // The alternation is built from the constant partition DNS suffixes with dots escaped; no user
    // input reaches the pattern.
    // nosemgrep: javascript.lang.security.audit.detect-non-literal-regexp.detect-non-literal-regexp
    return new RegExp(`^https://sqs\\.[a-z0-9-]+\\.(?:${alternation})/\\d+/[a-zA-Z0-9_-]+$`);
}

/**
 * True when the region resolves to the commercial partition (config.ts: the
 * `config.env.partition !== "aws"` gates on `useCognito.useSaml` / `useOidc` and on
 * `deadlineCloudExecutionTypeEnabled`).
 */
function isCommercialPartition(cfg: ConfigShape): boolean {
    const region = g(cfg, "env.region");
    if (isUnset(region) || typeof region !== "string") return true;
    return !PARTITION_DNS_SUFFIXES.some((entry) => region.startsWith(entry.prefix));
}

/**
 * The four OpenSearch Serverless OCU fields config.ts bounds together (config.ts: "OCU bounds must be
 * non-negative integers").
 */
const OCU_FIELD_PATHS = [
    "app.openSearch.useServerless.minIndexingOcu",
    "app.openSearch.useServerless.maxIndexingOcu",
    "app.openSearch.useServerless.minSearchOcu",
    "app.openSearch.useServerless.maxSearchOcu",
];

/**
 * OpenSearch Serverless accepts only 0, 2, 4, 8, 16, or any multiple of 16 (config.ts: "must be one of
 * 0, 2, 4, 8, 16, or any multiple of 16").
 * A value that is not a non-negative integer fails the same rule, matching config.ts's ordering where
 * the integer check runs first.
 */
function isAllowedOcu(value: unknown): boolean {
    const n = Number(value);
    if (!Number.isInteger(n) || n < 0) return false;
    return n === 0 || n === 2 || n === 4 || n === 8 || (n >= 16 && n % 16 === 0);
}
const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

// Amazon Cognito's username limit, mirroring COGNITO_USERNAME_MAX_LENGTH in infra/config/config.ts.
const COGNITO_USERNAME_MAX_LENGTH = 128;

// The RapidPipeline EKS timeout chain, mirroring the RAPID_PIPELINE_EKS_* constants,
// rapidPipelineEksJobCheckAttempts() and rapidPipelineEksWorstCaseRunSeconds() in
// infra/config/config.ts. The longest run a jobTimeout allows (ConstructPipeline, RunJob, a poll that
// reaches its ceiling with a CheckJob allowance per call, and PipelineEnd) must fit in the state
// machine timeout, and jobTimeout must not exceed the maximum.
const RAPID_PIPELINE_EKS_MAX_JOB_TIMEOUT_SECONDS = 14400;
const RAPID_PIPELINE_EKS_STATE_MACHINE_TIMEOUT_SECONDS = 21600;
const RAPID_PIPELINE_EKS_CONSTRUCT_PIPELINE_TIMEOUT_SECONDS = 300;
const RAPID_PIPELINE_EKS_RUN_JOB_TIMEOUT_SECONDS = 960;
const RAPID_PIPELINE_EKS_PIPELINE_END_TIMEOUT_SECONDS = 300;
const RAPID_PIPELINE_EKS_JOB_CHECK_INTERVAL_SECONDS = 10;
const RAPID_PIPELINE_EKS_POLL_MARGIN_SECONDS = 60;
const RAPID_PIPELINE_EKS_CHECK_JOB_ALLOWANCE_SECONDS = 3;

function rapidPipelineEksWorstCaseRunSeconds(jobTimeoutSeconds: number): number {
    const attempts = Math.ceil(
        (jobTimeoutSeconds + RAPID_PIPELINE_EKS_POLL_MARGIN_SECONDS) /
            RAPID_PIPELINE_EKS_JOB_CHECK_INTERVAL_SECONDS
    );
    return (
        RAPID_PIPELINE_EKS_CONSTRUCT_PIPELINE_TIMEOUT_SECONDS +
        RAPID_PIPELINE_EKS_RUN_JOB_TIMEOUT_SECONDS +
        attempts * RAPID_PIPELINE_EKS_JOB_CHECK_INTERVAL_SECONDS +
        (attempts + 1) * RAPID_PIPELINE_EKS_CHECK_JOB_ALLOWANCE_SECONDS +
        RAPID_PIPELINE_EKS_PIPELINE_END_TIMEOUT_SECONDS
    );
}

/** The configured jobTimeout when it is a positive integer, which the other two rules then check. */
function rapidPipelineEksJobTimeout(c: ConfigShape): number | undefined {
    if (!g(c, "app.pipelines.useRapidPipeline.useEks.enabled")) return undefined;
    const timeout = g(c, "app.pipelines.useRapidPipeline.useEks.jobTimeout");
    return typeof timeout === "number" && Number.isInteger(timeout) && timeout > 0
        ? timeout
        : undefined;
}

// The 3D preview thumbnail compute tiers getConfig() fills in when a tier names none, mirroring
// PREVIEW_3D_THUMBNAIL_DEFAULT_COMPUTE_TIERS in infra/config/config.ts.
const PREVIEW_3D_THUMBNAIL_DEFAULT_COMPUTE_TIERS = {
    standard: { vcpu: 4, memoryGiB: 16 },
    large: { vcpu: 16, memoryGiB: 120 },
} as const;

/** `minGiB`..`maxGiB` in `stepGiB` increments, as MiB. */
function mibRange(minGiB: number, maxGiB: number, stepGiB: number): number[] {
    const values: number[] = [];
    for (let gib = minGiB; gib <= maxGiB; gib += stepGiB) values.push(gib * 1024);
    return values;
}

// The memory sizes (MiB) AWS Fargate accepts for each Linux task vCPU size, mirroring
// FARGATE_MEMORY_MIB_BY_VCPU in infra/config/config.ts.
const FARGATE_MEMORY_MIB_BY_VCPU: ReadonlyMap<number, readonly number[]> = new Map([
    [0.25, [512, 1024, 2048]],
    [0.5, mibRange(1, 4, 1)],
    [1, mibRange(2, 8, 1)],
    [2, mibRange(4, 16, 1)],
    [4, mibRange(8, 30, 1)],
    [8, mibRange(16, 60, 4)],
    [16, mibRange(32, 120, 8)],
]);

/** True when AWS Fargate runs a Linux task of `vcpu` vCPU with `memoryGiB` (config.ts: `isFargateCpuMemory`). */
function isFargateCpuMemory(vcpu: unknown, memoryGiB: unknown): boolean {
    if (typeof vcpu !== "number" || typeof memoryGiB !== "number") return false;
    const memoryMiB = memoryGiB * 1024;
    return (
        Number.isInteger(memoryMiB) &&
        (FARGATE_MEMORY_MIB_BY_VCPU.get(vcpu) ?? []).includes(memoryMiB)
    );
}

// The API implementation types the deployment accepts, mirroring SUPPORTED_API_TYPES in
// infra/config/config.ts.
const SUPPORTED_API_TYPES = ["APIGATEWAY_REST"];

/** Mirrors infra/config/config.ts EXECUTION_QUEUE_DEFAULTS keys and EXECUTION_QUEUE_FAIRNESS_MODES. */
export const EXECUTION_QUEUE_KEYS: readonly string[] = [
    "enabled",
    "maxInFlight",
    "systemMaxInFlight",
    "maxQueued",
    "maxQueueWaitHours",
    "fairness",
];
export const EXECUTION_QUEUE_FAIRNESS: readonly string[] = ["perAsset", "perWorkflow", "none"];

function executionQueueUnknownKeys(cfg: ConfigShape): string[] {
    const block = g(cfg, "app.workflows.executionQueue");
    if (!block || typeof block !== "object" || Array.isArray(block)) return [];
    return Object.keys(block).filter((key) => !EXECUTION_QUEUE_KEYS.includes(key));
}

/** Physna credentials supplied via an operator-managed secret ARN (config.ts: `hasSecretArn`). */
function physnaHasSecretArn(cfg: ConfigShape): boolean {
    return !isUnset(g(cfg, "app.addons.usePhysnaSync.credentialsSecretArn"));
}

/** Physna credentials supplied inline as clientId + clientSecret (config.ts: `hasInlineCreds`). */
function physnaHasInlineCreds(cfg: ConfigShape): boolean {
    return (
        !isUnset(g(cfg, "app.addons.usePhysnaSync.clientId")) &&
        !isUnset(g(cfg, "app.addons.usePhysnaSync.clientSecret"))
    );
}

/**
 * Rules for app.authProvider.<provider>.additionalTokenAudiences (config.ts:
 * validateAdditionalTokenAudiences, and the "additionalTokenAudiences is ignored because" warning
 * getConfig() gives when the provider is disabled). Each entry is matched exactly by the API
 * authorizer, so the shape rules reject what could never match or would widen it.
 */
const MAX_ADDITIONAL_TOKEN_AUDIENCES = 10;
const ADDITIONAL_TOKEN_AUDIENCE_MAX_LENGTH = 512;
const COGNITO_APP_CLIENT_ID_PATTERN = /^[\w+]{1,128}$/;

function additionalTokenAudienceRules(
    base: string,
    provider: "cognito" | "external",
    enabledLabel: string,
    primaryLabel: string
): Rule[] {
    const path = `${base}.additionalTokenAudiences`;
    const list = (c: ConfigShape): unknown[] | undefined => {
        const value = g(c, path);
        return Array.isArray(value) ? value : undefined;
    };
    const enabled = (c: ConfigShape) => !!g(c, `${base}.enabled`);
    return [
        {
            id: `${provider}-additional-token-audiences-ignored-warn`,
            severity: "warning",
            fieldPaths: [path],
            appliesWhen: (c) => !enabled(c) && (list(c)?.length ?? 0) > 0,
            message: `${path} is ignored because ${enabledLabel} is false.`,
        },
        {
            id: `${provider}-additional-token-audiences-shape`,
            severity: "error",
            fieldPaths: [path],
            appliesWhen: (c) => {
                if (!enabled(c)) return false;
                const value = g(c, path);
                if (value == null) return false;
                if (!Array.isArray(value) || value.length > MAX_ADDITIONAL_TOKEN_AUDIENCES)
                    return true;
                return value.some(
                    (a: unknown) =>
                        typeof a !== "string" ||
                        a.trim() === "" ||
                        a !== a.trim() ||
                        a.includes("*") ||
                        a.length > ADDITIONAL_TOKEN_AUDIENCE_MAX_LENGTH ||
                        (provider === "cognito" && !COGNITO_APP_CLIENT_ID_PATTERN.test(a))
                );
            },
            message:
                provider === "cognito"
                    ? `${path} must list at most ${MAX_ADDITIONAL_TOKEN_AUDIENCES} exact Amazon Cognito app client ids (letters, digits, '_' and '+') of app clients in the VAMS user pool; wildcards, blank entries and surrounding whitespace are not accepted.`
                    : `${path} must list at most ${MAX_ADDITIONAL_TOKEN_AUDIENCES} exact audience values of up to ${ADDITIONAL_TOKEN_AUDIENCE_MAX_LENGTH} characters; wildcards, blank entries and surrounding whitespace are not accepted.`,
        },
        {
            id: `${provider}-additional-token-audiences-duplicate`,
            severity: "error",
            fieldPaths: [path],
            appliesWhen: (c) => {
                const value = list(c);
                if (!enabled(c) || !value) return false;
                if (new Set(value.map((a) => String(a))).size !== value.length) return true;
                const primary =
                    provider === "external"
                        ? g(c, `${base}.lambdaAuthorizorJWTAudience`)
                        : undefined;
                return !!primary && value.some((a) => a === primary);
            },
            message: `${path} lists an audience more than once, or repeats ${primaryLabel}, which is always accepted.`,
        },
    ];
}

/**
 * True if any external-OAuth IdP required field is unset (config.ts: the
 * `useExternalOAuthIdp` required-field checks under "Check when implementing auth providers").
 * The MFA scope, principal domain and discovery endpoint are optional there: only "" and the
 * "UNDEFINED" placeholder are rejected for them, so their template null passes.
 */
function oauthFieldsMissing(cfg: ConfigShape): boolean {
    const base = "app.authProvider.useExternalOAuthIdp";
    const requiredPaths = [
        "idpAuthProviderUrl",
        "lambdaAuthorizorJWTIssuerUrl",
        "lambdaAuthorizorJWTAudience",
        "idpAuthClientId",
        "idpAuthProviderScope",
        "idpAuthProviderTokenEndpoint",
        "idpAuthProviderAuthorizationEndpoint",
    ];
    const optionalPaths = [
        "idpAuthPrincipalDomain",
        "idpAuthProviderScopeMfa",
        "idpAuthProviderDiscoveryEndpoint",
    ];
    const isPlaceholder = (value: unknown) => value === "" || value === "UNDEFINED";
    return (
        requiredPaths.some((p) => isUnset(g(cfg, `${base}.${p}`))) ||
        optionalPaths.some((p) => isPlaceholder(g(cfg, `${base}.${p}`)))
    );
}

/** True if any Cosmos model is enabled (config.ts: "Cosmos Predict/Transfer validation"). */
function anyCosmosModelEnabled(cfg: ConfigShape): boolean {
    const p = "app.pipelines.useNvidiaCosmos";
    return (
        !!g(cfg, `${p}.modelsPredict.text2world2B_v2.enabled`) ||
        !!g(cfg, `${p}.modelsPredict.video2world2B_v2.enabled`) ||
        !!g(cfg, `${p}.modelsPredict.text2world14B_v2.enabled`) ||
        !!g(cfg, `${p}.modelsPredict.video2world14B_v2.enabled`) ||
        !!g(cfg, `${p}.modelsTransfer.transfer2B.enabled`) ||
        !!g(cfg, `${p}.modelsReason.reason2B.enabled`) ||
        !!g(cfg, `${p}.modelsReason.reason8B.enabled`)
    );
}

// The families NVIDIA FoundationFlow cannot run on, with their GPU, mirroring
// FOUNDATIONFLOW_UNSUPPORTED_GPU_FAMILIES in infra/config/config.ts (Ampere, Ada Lovelace and Hopper
// only; the image builds its correlation kernel for those).
const FOUNDATIONFLOW_UNSUPPORTED_GPU_FAMILIES: Record<string, string> = {
    g4dn: "NVIDIA T4 (Turing)",
    p3: "NVIDIA V100 (Volta)",
    p3dn: "NVIDIA V100 (Volta)",
};
const FOUNDATIONFLOW = "app.pipelines.useNvidiaFoundationFlow";
// What one FoundationFlow pair job reserves, mirroring FOUNDATIONFLOW_JOB_GPUS, FOUNDATIONFLOW_JOB_VCPUS
// and FOUNDATIONFLOW_JOB_MEMORY_MIB in infra/config/config.ts.
const FOUNDATIONFLOW_JOB_GPUS = 1;
const FOUNDATIONFLOW_JOB_VCPUS = 4;
const FOUNDATIONFLOW_JOB_MEMORY_MIB = 16384;

/** True when FoundationFlow is enabled (config.ts validateFoundationFlowConfig). */
function foundationFlowEnabled(cfg: ConfigShape): boolean {
    return !!g(cfg, `${FOUNDATIONFLOW}.enabled`);
}

/** FoundationFlow's instanceTypes entries on a family it does not support. */
function foundationFlowUnsupportedTypes(cfg: ConfigShape): string[] {
    const types = g(cfg, `${FOUNDATIONFLOW}.instanceTypes`);
    if (!Array.isArray(types)) return [];
    return types.filter(
        (t) =>
            typeof t === "string" &&
            FOUNDATIONFLOW_UNSUPPORTED_GPU_FAMILIES[t.split(".")[0]] !== undefined
    );
}

/**
 * FoundationFlow's instanceTypes entries too small for the pair job (config.ts
 * validateFoundationFlowConfig, "A FoundationFlow pair job asks for"). A type the size table does not
 * list is not checked.
 */
function foundationFlowUndersizedTypes(cfg: ConfigShape): string[] {
    const types = g(cfg, `${FOUNDATIONFLOW}.instanceTypes`);
    if (!Array.isArray(types)) return [];
    return types.filter((t): t is string => {
        const spec = typeof t === "string" ? ISAAC_LAB_CAPABLE_INSTANCE_SPECS[t] : undefined;
        return (
            spec !== undefined &&
            (spec.vcpus < FOUNDATIONFLOW_JOB_VCPUS ||
                estimatedRegisteredMemoryMiB(spec.memoryMiB) < FOUNDATIONFLOW_JOB_MEMORY_MIB)
        );
    });
}

/** True if any Cosmos 3 model is enabled (config.ts: "Enable at least one model in useNvidiaCosmos3.modelsOmni."). */
function anyCosmos3ModelEnabled(cfg: ConfigShape): boolean {
    const p = "app.pipelines.useNvidiaCosmos3";
    return (
        !!g(cfg, `${p}.modelsOmni.nano16B.enabled`) ||
        !!g(cfg, `${p}.modelsOmni.super64B.enabled`) ||
        !!g(cfg, `${p}.modelsOmni.superText2Image64B.enabled`) ||
        !!g(cfg, `${p}.modelsOmni.superImage2Video64B.enabled`) ||
        !!g(cfg, `${p}.modelsOmni.edge4B.enabled`) ||
        !!g(cfg, `${p}.modelsOmni.edgeReason4B.enabled`) ||
        !!g(cfg, `${p}.modelsOmni.nanoReason16B.enabled`)
    );
}

// The Cosmos 2.x model keys deprecated in v2.8.0 with their replacements, mirroring
// COSMOS2_DEPRECATED_MODEL_KEYS and enabledDeprecatedCosmos2Keys in infra/config/config.ts: each key
// deploys only with useNvidiaCosmos.enabled and its own enabled flag (the family gate, #3171), so with
// the family off no key warns.
const COSMOS2_DEPRECATED_MODEL_KEYS: ReadonlyArray<{ key: string; replacement: string }> = [
    {
        key: "modelsPredict.text2world2B_v2",
        replacement: "useNvidiaCosmos3.modelsOmni.edge4B (or nano16B)",
    },
    {
        key: "modelsPredict.text2world14B_v2",
        replacement: "useNvidiaCosmos3.modelsOmni.nano16B (or super64B)",
    },
    {
        key: "modelsPredict.video2world2B_v2",
        replacement:
            "the Image-to-Video template of useNvidiaCosmos3.modelsOmni.edge4B or the Video-to-Video template of nano16B",
    },
    {
        key: "modelsPredict.video2world14B_v2",
        replacement:
            "the Video-to-Video template of useNvidiaCosmos3.modelsOmni.nano16B (or superImage2Video64B)",
    },
    {
        key: "modelsTransfer.transfer2B",
        replacement: "the Control-Signal Transfer template of useNvidiaCosmos3.modelsOmni.nano16B",
    },
    { key: "modelsReason.reason2B", replacement: "useNvidiaCosmos3.modelsOmni.edgeReason4B" },
    { key: "modelsReason.reason8B", replacement: "useNvidiaCosmos3.modelsOmni.nanoReason16B" },
];

function cosmos2DeprecatedKeyDeployed(cfg: ConfigShape, key: string): boolean {
    const p = "app.pipelines.useNvidiaCosmos";
    return g(cfg, `${p}.enabled`) === true && g(cfg, `${p}.${key}.enabled`) === true;
}

/** True if any Image to 3D model is enabled (config.ts:1122-1127). */
function anyImageTo3dModelEnabled(cfg: ConfigShape): boolean {
    const p = "app.pipelines.useImageTo3d.models";
    return (
        !!g(cfg, `${p}.sam3d.enabled`) ||
        !!g(cfg, `${p}.stable3dgen.enabled`) ||
        !!g(cfg, `${p}.trellis2.enabled`) ||
        !!g(cfg, `${p}.triposr.enabled`) ||
        !!g(cfg, `${p}.step1x3d.enabled`) ||
        !!g(cfg, `${p}.hunyuan3d.enabled`) ||
        !!g(cfg, `${p}.blenderagent.enabled`)
    );
}

/** Complete Secrets Manager secret ARN (config.ts: HUGGING_FACE_TOKEN_SECRET_ARN_PATTERN). */
const HF_SECRET_ARN =
    /^arn:aws(?:-[a-z]+)*:secretsmanager:[a-z0-9-]+:\d{12}:secret:[A-Za-z0-9/_+=.@-]+-[A-Za-z0-9]{6}$/;

/**
 * The warning getConfig() prints for an enabled pipeline whose token is the literal value
 * (config.ts: "huggingFaceToken holds the HuggingFace token value"). Both set is refused by the
 * `-hf-token-source-both` rule instead, as getConfig() throws before it warns.
 */
function hfTokenLiteralWarnRule(prefix: string, pipelineKey: string): Rule {
    const base = `app.pipelines.${pipelineKey}`;
    return {
        id: `${prefix}-hf-token-literal-warn`,
        severity: "warning",
        fieldPaths: [`${base}.huggingFaceToken`, `${base}.huggingFaceTokenSecretArn`],
        appliesWhen: (c) =>
            !!g(c, `${base}.enabled`) &&
            !isBlank(g(c, `${base}.huggingFaceToken`)) &&
            isBlank(g(c, `${base}.huggingFaceTokenSecretArn`)),
        message:
            `${pipelineKey}.huggingFaceToken holds the HuggingFace token value. Deployment packages the value ` +
            "into a Lambda function's code to store it in Secrets Manager, so anyone allowed lambda:GetFunction " +
            "on that function can read it, and it stays in the CDK assets bucket after you rotate it. Create a " +
            `Secrets Manager secret that holds the token and set ${pipelineKey}.huggingFaceTokenSecretArn to its ` +
            "ARN instead (leave huggingFaceToken empty). The token value is still accepted, for example for a " +
            "test deployment.",
    };
}

/** True when an enabled Image to 3D model other than the Blender agent needs the token (config.ts). */
function imageTo3dNeedsToken(cfg: ConfigShape): boolean {
    const p = "app.pipelines.useImageTo3d.models";
    return (
        !!g(cfg, `${p}.sam3d.enabled`) ||
        !!g(cfg, `${p}.stable3dgen.enabled`) ||
        !!g(cfg, `${p}.trellis2.enabled`) ||
        !!g(cfg, `${p}.triposr.enabled`) ||
        !!g(cfg, `${p}.step1x3d.enabled`) ||
        !!g(cfg, `${p}.hunyuan3d.enabled`)
    );
}

/** A Cosmos/Gr00t model with `enabled` true but an empty instanceTypes array. */
function modelInstanceTypesEmpty(cfg: ConfigShape, modelPath: string): boolean {
    if (!g(cfg, `${modelPath}.enabled`)) return false;
    const types = g(cfg, `${modelPath}.instanceTypes`);
    return !Array.isArray(types) || types.length === 0;
}

// GPUs each NVIDIA Cosmos 3 job reserves, mirroring COSMOS3_NANO_GPU_COUNT / COSMOS3_SUPER_GPU_COUNT
// in infra/config/config.ts. A tier pointed at a smaller instance leaves its jobs RUNNABLE forever,
// because AWS Batch has nowhere to place them and reports no error.
const COSMOS3_NANO_GPU_COUNT = 4;
const COSMOS3_SUPER_GPU_COUNT = 8;
// The Cosmos3-Edge job's reservation, mirroring COSMOS3_EDGE_GPU_COUNT, COSMOS3_EDGE_JOB_VCPUS and
// COSMOS3_EDGE_JOB_MEMORY_MIB in infra/config/config.ts.
const COSMOS3_EDGE_GPU_COUNT = 1;
const COSMOS3_EDGE_JOB_VCPUS = 6;
const COSMOS3_EDGE_JOB_MEMORY_MIB = 52000;

// GPUs per accelerated Amazon EC2 instance type, mirroring GPU_COUNT_BY_INSTANCE_TYPE in
// infra/config/config.ts. The count is not derivable from the size — g6e.16xlarge carries one GPU
// while the nominally smaller g6e.12xlarge carries four — so the mapping is explicit. Keep the two
// tables in step; the drift check does not cover this file.
const GPU_COUNT_BY_INSTANCE_TYPE: Record<string, number> = {
    "g4dn.xlarge": 1,
    "g4dn.2xlarge": 1,
    "g4dn.4xlarge": 1,
    "g4dn.8xlarge": 1,
    "g4dn.16xlarge": 1,
    "g4dn.12xlarge": 4,
    "g4dn.metal": 8,
    "g5.xlarge": 1,
    "g5.2xlarge": 1,
    "g5.4xlarge": 1,
    "g5.8xlarge": 1,
    "g5.16xlarge": 1,
    "g5.12xlarge": 4,
    "g5.24xlarge": 4,
    "g5.48xlarge": 8,
    "g6.xlarge": 1,
    "g6.2xlarge": 1,
    "g6.4xlarge": 1,
    "g6.8xlarge": 1,
    "g6.16xlarge": 1,
    "g6.12xlarge": 4,
    "g6.24xlarge": 4,
    "g6.48xlarge": 8,
    "gr6.4xlarge": 1,
    "gr6.8xlarge": 1,
    "g6e.xlarge": 1,
    "g6e.2xlarge": 1,
    "g6e.4xlarge": 1,
    "g6e.8xlarge": 1,
    "g6e.16xlarge": 1,
    "g6e.12xlarge": 4,
    "g6e.24xlarge": 4,
    "g6e.48xlarge": 8,
    "p3.2xlarge": 1,
    "p3.8xlarge": 4,
    "p3.16xlarge": 8,
    "p3dn.24xlarge": 8,
    "p4d.24xlarge": 8,
    "p4de.24xlarge": 8,
    "p5.48xlarge": 8,
    "p5e.48xlarge": 8,
    "p5en.48xlarge": 8,
};

/** Entries at `path` that are KNOWN to carry fewer than `requiredGpus` GPUs. */
function underGpuInstanceTypes(cfg: ConfigShape, path: string, requiredGpus: number): string[] {
    const types = g(cfg, path);
    if (!Array.isArray(types)) return [];
    return types.filter((t) => {
        const gpus = GPU_COUNT_BY_INSTANCE_TYPE[String(t)];
        return gpus !== undefined && gpus < requiredGpus;
    });
}

/** Entries at `path` whose GPU count is not in the table, so it cannot be checked either way. */
function unverifiedGpuInstanceTypes(cfg: ConfigShape, path: string): string[] {
    const types = g(cfg, path);
    if (!Array.isArray(types)) return [];
    return types.filter((t) => GPU_COUNT_BY_INSTANCE_TYPE[String(t)] === undefined);
}

// What one Isaac Lab Batch job reserves, mirroring ISAAC_LAB_JOB_VCPUS / ISAAC_LAB_JOB_MEMORY_MIB /
// ISAAC_LAB_JOB_GPUS in infra/config/config.ts. AWS Batch accepts a compute environment whose instance
// types cannot hold the job and then leaves the job RUNNABLE with no error.
const ISAAC_LAB_JOB_VCPUS = 8;
const ISAAC_LAB_JOB_MEMORY_MIB = 32768;
const ISAAC_LAB_JOB_GPUS = 1;

// vCPUs and installed memory (MiB) of the g5, g6, gr6 and g6e types, mirroring
// ISAAC_LAB_CAPABLE_INSTANCE_SPECS in infra/config/config.ts. Keep the two tables in step; the drift
// check does not cover this file.
const ISAAC_LAB_CAPABLE_INSTANCE_SPECS: Record<string, { vcpus: number; memoryMiB: number }> = {
    "g5.xlarge": { vcpus: 4, memoryMiB: 16384 },
    "g5.2xlarge": { vcpus: 8, memoryMiB: 32768 },
    "g5.4xlarge": { vcpus: 16, memoryMiB: 65536 },
    "g5.8xlarge": { vcpus: 32, memoryMiB: 131072 },
    "g5.16xlarge": { vcpus: 64, memoryMiB: 262144 },
    "g5.12xlarge": { vcpus: 48, memoryMiB: 196608 },
    "g5.24xlarge": { vcpus: 96, memoryMiB: 393216 },
    "g5.48xlarge": { vcpus: 192, memoryMiB: 786432 },
    "g6.xlarge": { vcpus: 4, memoryMiB: 16384 },
    "g6.2xlarge": { vcpus: 8, memoryMiB: 32768 },
    "g6.4xlarge": { vcpus: 16, memoryMiB: 65536 },
    "g6.8xlarge": { vcpus: 32, memoryMiB: 131072 },
    "g6.16xlarge": { vcpus: 64, memoryMiB: 262144 },
    "g6.12xlarge": { vcpus: 48, memoryMiB: 196608 },
    "g6.24xlarge": { vcpus: 96, memoryMiB: 393216 },
    "g6.48xlarge": { vcpus: 192, memoryMiB: 786432 },
    "gr6.4xlarge": { vcpus: 16, memoryMiB: 131072 },
    "gr6.8xlarge": { vcpus: 32, memoryMiB: 262144 },
    "g6e.xlarge": { vcpus: 4, memoryMiB: 32768 },
    "g6e.2xlarge": { vcpus: 8, memoryMiB: 65536 },
    "g6e.4xlarge": { vcpus: 16, memoryMiB: 131072 },
    "g6e.8xlarge": { vcpus: 32, memoryMiB: 262144 },
    "g6e.16xlarge": { vcpus: 64, memoryMiB: 524288 },
    "g6e.12xlarge": { vcpus: 48, memoryMiB: 393216 },
    "g6e.24xlarge": { vcpus: 96, memoryMiB: 786432 },
    "g6e.48xlarge": { vcpus: 192, memoryMiB: 1572864 },
};

// Families whose GPU has no RT cores, or under 16 GB of video memory, mirroring
// ISAAC_LAB_UNSUPPORTED_FAMILIES in infra/config/config.ts.
const ISAAC_LAB_UNSUPPORTED_FAMILIES = ["g4dn", "p3", "p3dn", "p4d", "p4de", "p5", "p5e", "p5en"];

/** Memory ECS registers for an instance, mirroring estimatedRegisteredMemoryMiB in config.ts. */
function estimatedRegisteredMemoryMiB(installedMiB: number): number {
    return Math.floor(installedMiB * 0.97) - 32;
}

/** Why an Isaac Lab instance type can never run the job, or undefined when it can (or is unknown). */
function isaacLabInstanceTypeProblem(instanceType: string): string | undefined {
    if (ISAAC_LAB_UNSUPPORTED_FAMILIES.includes(instanceType.split(".")[0])) {
        return `${instanceType} has a GPU without RT cores or with under 16 GB of video memory`;
    }
    const spec = ISAAC_LAB_CAPABLE_INSTANCE_SPECS[instanceType];
    if (spec === undefined) return undefined;
    const gpus = GPU_COUNT_BY_INSTANCE_TYPE[instanceType];
    if (gpus !== ISAAC_LAB_JOB_GPUS) {
        return `${instanceType} has ${gpus} GPUs and the job uses ${ISAAC_LAB_JOB_GPUS}`;
    }
    if (spec.vcpus < ISAAC_LAB_JOB_VCPUS) {
        return `${instanceType} has ${spec.vcpus} vCPUs and the job needs ${ISAAC_LAB_JOB_VCPUS}`;
    }
    if (estimatedRegisteredMemoryMiB(spec.memoryMiB) < ISAAC_LAB_JOB_MEMORY_MIB) {
        return `${instanceType} registers under ${ISAAC_LAB_JOB_MEMORY_MIB} MiB of memory with Amazon ECS`;
    }
    return undefined;
}

/** The configured Edge instance types too small for the Edge job (validateCosmos3EdgeInstanceTypeSize). */
function undersizedEdgeInstanceTypes(cfg: ConfigShape, path: string): string[] {
    const types = g(cfg, path);
    if (!Array.isArray(types)) return [];
    return types.filter((t): t is string => {
        const spec = typeof t === "string" ? ISAAC_LAB_CAPABLE_INSTANCE_SPECS[t] : undefined;
        return (
            spec !== undefined &&
            (spec.vcpus < COSMOS3_EDGE_JOB_VCPUS ||
                estimatedRegisteredMemoryMiB(spec.memoryMiB) < COSMOS3_EDGE_JOB_MEMORY_MIB)
        );
    });
}

/** The Isaac Lab instanceTypes entries, or undefined when the field is absent (getConfig() defaults it). */
function isaacLabInstanceTypes(cfg: ConfigShape): unknown[] | undefined {
    const types = g(cfg, "app.pipelines.useIsaacLabTraining.instanceTypes");
    return types === undefined ? undefined : Array.isArray(types) ? types : [];
}

// The families a GR00T N1.7 fine-tune cannot run on (an NVIDIA GPU older than Ampere, or under 40 GB), mirroring
// GR00T_N1_7_UNSUITED_GPU_FAMILIES in infra/config/config.ts, which refuses them.
const GR00T_N1_7_UNSUITED_GPU_FAMILIES = [
    "g3",
    "g4ad",
    "g4dn",
    "g5",
    "g5g",
    "g6",
    "g6f",
    "gr6",
    "gr6f",
    "p2",
    "p3",
    "p3dn",
];

/** The GR00T fine-tune models, config.ts "Gr00t Fine-Tuning validation". */
const GR00T_MODEL_KEYS = ["gr00tN1_7_3B"];

/** The enabled GR00T model's instanceTypes entries whose GPU GR00T N1.7 cannot run on. */
function gr00tUnsuitedGpuInstanceTypes(cfg: ConfigShape, key: string): string[] {
    const modelPath = `app.pipelines.useNvidiaGr00t.modelsFinetune.${key}`;
    if (!g(cfg, `${modelPath}.enabled`)) return [];
    const types = g(cfg, `${modelPath}.instanceTypes`);
    if (!Array.isArray(types)) return [];
    return types.filter(
        (t) => typeof t === "string" && GR00T_N1_7_UNSUITED_GPU_FAMILIES.includes(t.split(".")[0])
    );
}

/** The NVIDIA Cosmos 3 keys that share the Edge and the Nano compute environments. */
const COSMOS3_SHARED_POOLS: ReadonlyArray<{ tier: string; models: readonly string[] }> = [
    { tier: "Edge", models: ["edge4B", "edgeReason4B"] },
    { tier: "Nano", models: ["nano16B", "nanoReason16B"] },
];
const COSMOS3_EDGE_MODELS = ["edge4B", "edgeReason4B"];

/** The three NVIDIA Cosmos 3 Super variants that share one AWS Batch compute environment. */
const COSMOS3_SUPER_MODELS = ["super64B", "superText2Image64B", "superImage2Video64B"];

/**
 * The instanceTypes lists of the enabled Super variants, keyed by variant name (config.ts: "the
 * enabled useNvidiaCosmos3.modelsOmni Super variants share one"). The variants share one compute
 * environment, so the pool it can launch on is the intersection of these lists.
 */
function enabledSuperInstanceTypeLists(cfg: ConfigShape): [string, string[] | undefined][] {
    return COSMOS3_SUPER_MODELS.filter((model) =>
        g(cfg, `app.pipelines.useNvidiaCosmos3.modelsOmni.${model}.enabled`)
    ).map((model): [string, string[] | undefined] => [
        model,
        deployedGpuList(
            cfg,
            g(cfg, `app.pipelines.useNvidiaCosmos3.modelsOmni.${model}.instanceTypes`)
        ) as string[] | undefined,
    ]);
}

/** The instance types every supplied list permits, mirroring intersectInstanceTypes in config.ts. */
function intersectInstanceTypes(lists: (string[] | undefined)[]): string[] {
    const present = lists.filter(
        (list): list is string[] => Array.isArray(list) && list.length > 0
    );
    if (present.length === 0) return [];
    return present.reduce((common, list) => common.filter((type) => list.includes(type)));
}

/**
 * Pipelines whose containers run in (or reach an endpoint in) PUBLIC subnets (config.ts: the
 * `useAlb.usePublicSubnet` / RapidPipeline public-subnet check).
 */
function usesContainerVpcPipeline(cfg: ConfigShape): boolean {
    return (
        !!g(cfg, "app.pipelines.useRapidPipeline.useEcs.enabled") ||
        !!g(cfg, "app.pipelines.useRapidPipeline.useEks.enabled") ||
        !!g(cfg, "app.pipelines.useModelOps.enabled")
    );
}

/**
 * Pipelines that require a PRIVATE subnet in an imported VPC (config.ts: "If using a pipeline that
 * runs in (or reaches an endpoint in) private subnets"). A longer list than the public-subnet one —
 * every AWS Batch pipeline places its compute environment in private subnets.
 */
function usesPrivateSubnetPipeline(cfg: ConfigShape): boolean {
    return (
        usesContainerVpcPipeline(cfg) ||
        !!g(cfg, "app.pipelines.useSplatToolbox.enabled") ||
        !!g(cfg, "app.pipelines.useIsaacLabTraining.enabled") ||
        !!g(cfg, "app.pipelines.useNvidiaCosmos.enabled") ||
        !!g(cfg, "app.pipelines.useNvidiaCosmos3.enabled") ||
        !!g(cfg, "app.pipelines.useNvidiaGr00t.enabled") ||
        !!g(cfg, "app.pipelines.useNvidiaFoundationFlow.enabled")
    );
}

function hasExternalVpc(cfg: ConfigShape): boolean {
    return (
        !!g(cfg, "app.useGlobalVpc.enabled") &&
        !isUnset(g(cfg, "app.useGlobalVpc.optionalExternalVpcId"))
    );
}

/** The configured external asset bucket entries, as an array whatever the field holds. */
function externalBuckets(cfg: ConfigShape): any[] {
    const value = g(cfg, "app.assetBuckets.externalAssetBuckets");
    return Array.isArray(value) ? value.filter((entry) => !!entry) : [];
}

/** Mirror of config.ts `ASSET_LAYOUT_DATABASE_ASSET_ID` and `ASSET_LAYOUTS` (#1979). Change both together. */
export const ASSET_LAYOUT_DATABASE_ASSET_ID = "{databaseId}/{assetId}";
export const ASSET_LAYOUTS: readonly string[] = ["{assetId}", ASSET_LAYOUT_DATABASE_ASSET_ID];

/** The entries that carry layout settings: app.assetBuckets (the created bucket) and each external entry. */
function assetLayoutEntries(cfg: ConfigShape): any[] {
    return [g(cfg, "app.assetBuckets") || {}, ...externalBuckets(cfg)];
}

/**
 * The layout entries with the path config.ts `validateAssetLayouts` names them by: `app.assetBuckets`, and
 * `app.assetBuckets.externalAssetBuckets[i]` with `i` the entry's index in the configured array.
 */
function assetLayoutEntryPaths(cfg: ConfigShape): Array<{ path: string; entry: any }> {
    const value = g(cfg, "app.assetBuckets.externalAssetBuckets");
    const external = (Array.isArray(value) ? value : [])
        .map((entry, index) => ({ path: `app.assetBuckets.externalAssetBuckets[${index}]`, entry }))
        .filter(({ entry }) => !!entry);
    return [{ path: "app.assetBuckets", entry: g(cfg, "app.assetBuckets") || {} }, ...external];
}

/** An entry that turns autoCreateDatabases on without the {databaseId}/{assetId} layout (config.ts #1979). */
const autoCreatesDatabasesWithoutLayout = (entry: any): boolean =>
    entry.autoCreateDatabases === true && entry.assetLayout !== ASSET_LAYOUT_DATABASE_ASSET_ID;

/** True when S3 Transfer Acceleration is requested on the created bucket or any external entry. */
function s3taRequested(cfg: ConfigShape): boolean {
    return (
        g(cfg, "app.assetBuckets.useS3TransferAcceleration") === true ||
        externalBuckets(cfg).some((b) => b.useS3TransferAcceleration === true)
    );
}

/**
 * Mirror of config.ts `ACCELERATE_ALLOWS_IP_RANGE_RESTRICTION` (decision D6): whether
 * presignedUrlNetworkRestrictions.allowedIpRanges may be combined with S3 Transfer Acceleration.
 * Change both together.
 */
export const ACCELERATE_ALLOWS_IP_RANGE_RESTRICTION = true;

/**
 * True when the presigned URL restriction covers an accelerated bucket. The restriction is applied
 * only to the VAMS-created asset bucket and the auxiliary bucket, which follows the effective default
 * asset bucket (config.ts: createdBucketAccelerated / effectiveDefaultBucketAccelerated).
 */
function s3taRestrictionCoversAcceleratedBucket(cfg: ConfigShape): boolean {
    const created =
        !!g(cfg, "app.assetBuckets.createNewBucket") &&
        g(cfg, "app.assetBuckets.useS3TransferAcceleration") === true;
    const externalDefault = externalBuckets(cfg).find((b) => b.isDefault);
    const effectiveDefault = externalDefault
        ? externalDefault.useS3TransferAcceleration === true
        : created;
    return created || effectiveDefault;
}

/** True when the named presigned URL restriction list is non-empty. */
function s3taRestrictionList(cfg: ConfigShape, key: "allowedVpceIds" | "allowedIpRanges"): boolean {
    const list = g(cfg, `app.assetBuckets.presignedUrlNetworkRestrictions.${key}`);
    return Array.isArray(list) && list.length > 0;
}

/** Whether the IP-range rule fires; `allow` defaults to the constant and is a parameter for tests. */
export function s3taIpRangeRuleApplies(
    cfg: ConfigShape,
    allow: boolean = ACCELERATE_ALLOWS_IP_RANGE_RESTRICTION
): boolean {
    return (
        !allow &&
        s3taRestrictionCoversAcceleratedBucket(cfg) &&
        s3taRestrictionList(cfg, "allowedIpRanges")
    );
}

/** Region-name shape accepted for bucketRegion (config.ts: `AWS_REGION_NAME_PATTERN`, copied verbatim). */
const AWS_REGION_NAME_PATTERN = /^[a-z]{2,4}(-[a-z]+)+-\d{1,2}$/;

/** config.ts getConfig(): the Regions of app.assetBuckets.runtimeRegistration.regions other than the
 * deployment Region, with run-time registration on (#1735). */
function runtimeBucketOtherRegions(cfg: ConfigShape): string[] {
    if (g(cfg, "app.assetBuckets.runtimeRegistration.enabled") !== true) return [];
    const regions = g(cfg, "app.assetBuckets.runtimeRegistration.regions");
    const region = g(cfg, "env.region");
    return Array.isArray(regions)
        ? regions.filter((r) => typeof r === "string" && String(r) !== String(region))
        : [];
}

/**
 * External asset bucket entries whose bucketRegion is set and differs from env.region (config.ts:
 * `crossRegionExternalBuckets`). Empty when the deployment Region is unset, since "cross-Region" is
 * then undefined.
 */
function crossRegionExternalBuckets(cfg: ConfigShape): any[] {
    const region = g(cfg, "env.region");
    if (isUnset(region)) return [];
    return externalBuckets(cfg).filter(
        (b) => !isUnset(b.bucketRegion) && String(b.bucketRegion) !== String(region)
    );
}

/**
 * Mirrors `searchLambdasInVpc` in infra/lib/helper/searchPlacement.ts: the search, indexer and
 * vector Lambdas run in the VPC for a provisioned OpenSearch domain, for every Lambda under
 * `useForAllLambdas`, and for a private OpenSearch Serverless collection.
 */
function searchLambdasInVpc(cfg: ConfigShape): boolean {
    return (
        g(cfg, "app.openSearch.useProvisioned.enabled") === true ||
        (!!g(cfg, "app.useGlobalVpc.enabled") &&
            g(cfg, "app.useGlobalVpc.useForAllLambdas") === true) ||
        (g(cfg, "app.openSearch.useServerless.enabled") === true &&
            g(cfg, "app.openSearch.useServerless.allowPublic") !== true)
    );
}

/** The configured `app.pipelines.externalPipelineBridges` entries, with null entries dropped. */
function externalBridges(cfg: ConfigShape): any[] {
    const value = g(cfg, "app.pipelines.externalPipelineBridges");
    return Array.isArray(value)
        ? value.filter((entry) => !!entry && typeof entry === "object")
        : [];
}

/**
 * The partition a bridge ARN must carry, or undefined when env.region is unset (then any partition
 * token is accepted, so a blank region reports only a genuinely malformed ARN).
 */
function bridgePartition(cfg: ConfigShape): string | undefined {
    return partitionForRegionName(g(cfg, "env.region"));
}

function escapeRegExp(value: string): string {
    return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

// Regexes copied from config.ts (validateExternalPipelineBridges / validateExecutionLogReadPrefixes).
const BRIDGE_ROLE_NAME_CHARS = "[A-Za-z0-9+=,.@_\\-/]+";
const EXECUTION_LOG_READ_PREFIX_PATTERN =
    /^\/aws\/[A-Za-z0-9\-._#]+\/[A-Za-z0-9\-._#][A-Za-z0-9\-._/#]*\*?$/;

/**
 * config.ts: "roleArnPattern ... must be an IAM role ARN in account" — the deployment partition, the
 * entry's own account, IAM name characters, at most one trailing '*', no '?', and never a bare
 * 'role/*' or 'role/<path>/*'.
 */
function isValidBridgeRoleArnPattern(
    pattern: string,
    accountId: string,
    partition: string | undefined
): boolean {
    if (pattern === "" || pattern.includes("?")) return false;
    const firstStar = pattern.indexOf("*");
    if (firstStar !== -1 && firstStar !== pattern.length - 1) return false;
    const roleMarker = pattern.indexOf(":role/");
    const roleSuffix = roleMarker === -1 ? "" : pattern.substring(roleMarker + ":role/".length);
    if (roleSuffix === "*" || roleSuffix.endsWith("/*")) return false;
    const partitionToken = partition ? escapeRegExp(partition) : "aws[a-z-]*";
    // Built from the partition constant, a 12-digit account already validated, and a fixed character
    // class; no free-form operator value reaches the pattern.
    // nosemgrep: javascript.lang.security.audit.detect-non-literal-regexp.detect-non-literal-regexp
    return new RegExp(
        `^arn:${partitionToken}:iam::${accountId}:role/${BRIDGE_ROLE_NAME_CHARS}\\*?$`
    ).test(pattern);
}

/**
 * config.ts: "invokeTargets ... must be an exact Lambda function, SQS queue or EventBridge event-bus
 * ARN in account" — any Region, the entry's account, the deployment partition, no wildcard.
 */
function isValidBridgeInvokeTarget(
    target: string,
    accountId: string,
    partition: string | undefined
): boolean {
    if (target === "" || /[*?]/.test(target)) return false;
    const partitionToken = partition ? escapeRegExp(partition) : "aws[a-z-]*";
    // nosemgrep: javascript.lang.security.audit.detect-non-literal-regexp.detect-non-literal-regexp
    return new RegExp(
        `^arn:${partitionToken}:(lambda:[a-z0-9-]+:${accountId}:function:[A-Za-z0-9_\\-]+(:[A-Za-z0-9_\\-]+)?` +
            `|sqs:[a-z0-9-]+:${accountId}:[A-Za-z0-9_\\-]+(\\.fifo)?` +
            `|events:[a-z0-9-]+:${accountId}:event-bus/[A-Za-z0-9._\\-/]+)$`
    ).test(target);
}

/**
 * A `baseAssetsPrefix` reduced to a comparable form (config.ts: `normalizePrefix` in
 * validateExternalAssetBuckets). "", "/" and missing all mean the bucket root; anything else gets a
 * single trailing slash.
 */
function normalizeExternalPrefix(prefix: unknown): string {
    if (isUnset(prefix) || typeof prefix !== "string" || prefix === "/") return "/";
    return prefix.endsWith("/") ? prefix : prefix + "/";
}

/**
 * True when one prefix is a path-prefix of the other, so Amazon S3 cannot route an object-created
 * event to a single prefix-filtered notification (config.ts: `prefixesOverlap`). The root overlaps
 * everything.
 */
function externalPrefixesOverlap(a: string, b: string): boolean {
    if (a === "/" || b === "/") return true;
    return a === b || a.startsWith(b) || b.startsWith(a);
}

/**
 * True when a `bucketArn` names one bucket (config.ts: `EXTERNAL_BUCKET_ARN_PATTERN` and
 * `assertExternalBucketArnShape`): `arn:<partition>:s3:::<name>` with no wildcard and nothing after the
 * name, and a name the CDK bucket import accepts (3 to 63 letters, digits, `.`, `_` and `-`, a letter
 * or digit at both ends, no `..`, `.-` or `-.`, not an IPv4 address).
 */
function isValidExternalBucketArn(arn: unknown): boolean {
    return (
        typeof arn === "string" &&
        /^arn:[a-z-]+:s3:::(?!\d{1,3}(\.\d{1,3}){3}$)(?!.*(\.\.|\.-|-\.))[A-Za-z0-9][A-Za-z0-9._-]{1,61}[A-Za-z0-9]$/.test(
            arn
        )
    );
}

/** A per-bucket attribute reduced to undefined when unset (config.ts: `normalizeOptional`). */
function normalizeExternalAttribute(value: unknown): string | undefined {
    return isUnset(value) ? undefined : String(value);
}

/**
 * External asset bucket ARNs registered more than once with overlapping `baseAssetsPrefix` values
 * (config.ts: "has overlapping baseAssetsPrefix values").
 */
function externalBucketsWithOverlappingPrefixes(cfg: ConfigShape): string[] {
    const seen = new Map<string, string[]>();
    const offenders: string[] = [];
    for (const bucket of externalBuckets(cfg)) {
        const arn = String(bucket.bucketArn ?? "");
        const prefix = normalizeExternalPrefix(bucket.baseAssetsPrefix);
        const registered = seen.get(arn);
        if (!registered) {
            seen.set(arn, [prefix]);
            continue;
        }
        if (registered.some((other) => externalPrefixesOverlap(prefix, other))) {
            offenders.push(arn);
        }
        registered.push(prefix);
    }
    return [...new Set(offenders)];
}

/**
 * External asset bucket ARNs whose entries disagree on account, region, or KMS key (config.ts: "is
 * registered with inconsistent"). One ARN is one physical bucket, so those attributes must match
 * across every entry for it.
 */
function externalBucketsWithInconsistentAttributes(cfg: ConfigShape): string[] {
    const seen = new Map<string, (string | undefined)[]>();
    const offenders: string[] = [];
    for (const bucket of externalBuckets(cfg)) {
        const arn = String(bucket.bucketArn ?? "");
        const attributes = [
            normalizeExternalAttribute(bucket.bucketAccountId),
            normalizeExternalAttribute(bucket.bucketRegion),
            normalizeExternalAttribute(bucket.bucketKmsKeyArn),
        ];
        const first = seen.get(arn);
        if (!first) {
            seen.set(arn, attributes);
            continue;
        }
        if (attributes.some((value, index) => value !== first[index])) {
            offenders.push(arn);
        }
    }
    return [...new Set(offenders)];
}

/** True for every ISO partition variant (aws-iso, aws-iso-b, aws-iso-e, aws-iso-f). */
function isIsoPartitionRegion(region: unknown): boolean {
    return (partitionForRegionName(region) ?? "").startsWith("aws-iso");
}

/**
 * Every feature that requires a VPC, transcribed from the `vpcRequiringFeatures` collection in
 * config.ts (config.ts: "Features that require a VPC"). `label` is the exact string config.ts
 * pushes, so a builder message and a `cdk synth` failure name the feature identically. `fieldPaths`
 * are the fields the operator would change to clear the error. Adding a feature to the config.ts
 * collection means adding it here.
 */
const VPC_REQUIRING_FEATURES: VpcRequiringFeature[] = [
    {
        id: "vpc-required-use-alb",
        label: "useAlb",
        fieldPaths: ["app.useAlb.enabled"],
        appliesWhen: (c) => !!g(c, "app.useAlb.enabled"),
    },
    {
        id: "vpc-required-opensearch-provisioned",
        label: "openSearch.useProvisioned",
        fieldPaths: ["app.openSearch.useProvisioned.enabled"],
        appliesWhen: (c) => !!g(c, "app.openSearch.useProvisioned.enabled"),
    },
    {
        id: "vpc-required-opensearch-serverless-private",
        label: "openSearch.useServerless (allowPublic=false)",
        fieldPaths: [
            "app.openSearch.useServerless.enabled",
            "app.openSearch.useServerless.allowPublic",
        ],
        appliesWhen: (c) =>
            !!g(c, "app.openSearch.useServerless.enabled") &&
            !g(c, "app.openSearch.useServerless.allowPublic"),
    },
    {
        id: "vpc-required-potree-viewer",
        label: "pipelines.usePreviewPcPotreeViewer",
        fieldPaths: ["app.pipelines.usePreviewPcPotreeViewer.enabled"],
        appliesWhen: (c) => !!g(c, "app.pipelines.usePreviewPcPotreeViewer.enabled"),
    },
    {
        id: "vpc-required-splat-toolbox",
        label: "pipelines.useSplatToolbox",
        fieldPaths: ["app.pipelines.useSplatToolbox.enabled"],
        appliesWhen: (c) => !!g(c, "app.pipelines.useSplatToolbox.enabled"),
    },
    {
        id: "vpc-required-rapidpipeline-ecs",
        label: "pipelines.useRapidPipeline.useEcs",
        fieldPaths: ["app.pipelines.useRapidPipeline.useEcs.enabled"],
        appliesWhen: (c) => !!g(c, "app.pipelines.useRapidPipeline.useEcs.enabled"),
    },
    {
        id: "vpc-required-rapidpipeline-eks",
        label: "pipelines.useRapidPipeline.useEks",
        fieldPaths: ["app.pipelines.useRapidPipeline.useEks.enabled"],
        appliesWhen: (c) => !!g(c, "app.pipelines.useRapidPipeline.useEks.enabled"),
    },
    {
        id: "vpc-required-model-ops",
        label: "pipelines.useModelOps",
        fieldPaths: ["app.pipelines.useModelOps.enabled"],
        appliesWhen: (c) => !!g(c, "app.pipelines.useModelOps.enabled"),
    },
    {
        id: "vpc-required-isaac-lab-training",
        label: "pipelines.useIsaacLabTraining",
        fieldPaths: ["app.pipelines.useIsaacLabTraining.enabled"],
        appliesWhen: (c) => !!g(c, "app.pipelines.useIsaacLabTraining.enabled"),
    },
    {
        id: "vpc-required-media-previews",
        label: "pipelines.useMediaPreviews",
        fieldPaths: ["app.pipelines.useMediaPreviews.enabled"],
        appliesWhen: (c) => !!g(c, "app.pipelines.useMediaPreviews.enabled"),
    },
    {
        id: "vpc-required-conversion-3dbasic-batch-tier",
        label: "pipelines.useConversion3dBasic.batchTier",
        fieldPaths: ["app.pipelines.useConversion3dBasic.batchTier.enabled"],
        appliesWhen: (c) =>
            !!g(c, "app.pipelines.useConversion3dBasic.enabled") &&
            !!g(c, "app.pipelines.useConversion3dBasic.batchTier.enabled"),
    },
    {
        id: "vpc-required-preview-3d-thumbnail",
        label: "pipelines.usePreview3dThumbnail",
        fieldPaths: ["app.pipelines.usePreview3dThumbnail.enabled"],
        appliesWhen: (c) => !!g(c, "app.pipelines.usePreview3dThumbnail.enabled"),
    },
    {
        id: "vpc-required-system-genai-fargate-renderer",
        label: "pipelines.useSystemGenAiMetadata.useFargateRenderer",
        fieldPaths: [
            "app.pipelines.useSystemGenAiMetadata.enabled",
            "app.pipelines.useSystemGenAiMetadata.useFargateRenderer",
        ],
        // The render branch exists only in an enabled pipeline, so both flags are the condition.
        appliesWhen: (c) =>
            !!g(c, "app.pipelines.useSystemGenAiMetadata.enabled") &&
            !!g(c, "app.pipelines.useSystemGenAiMetadata.useFargateRenderer"),
    },
    {
        id: "vpc-required-nvidia-cosmos",
        label: "pipelines.useNvidiaCosmos",
        fieldPaths: ["app.pipelines.useNvidiaCosmos.enabled"],
        appliesWhen: (c) => !!g(c, "app.pipelines.useNvidiaCosmos.enabled"),
    },
    {
        id: "vpc-required-nvidia-cosmos3",
        label: "pipelines.useNvidiaCosmos3",
        fieldPaths: ["app.pipelines.useNvidiaCosmos3.enabled"],
        appliesWhen: (c) => !!g(c, "app.pipelines.useNvidiaCosmos3.enabled"),
    },
    {
        id: "vpc-required-nvidia-gr00t",
        label: "pipelines.useNvidiaGr00t",
        fieldPaths: ["app.pipelines.useNvidiaGr00t.enabled"],
        appliesWhen: (c) => !!g(c, "app.pipelines.useNvidiaGr00t.enabled"),
    },
    {
        id: "vpc-required-nvidia-foundationflow",
        label: "pipelines.useNvidiaFoundationFlow",
        fieldPaths: ["app.pipelines.useNvidiaFoundationFlow.enabled"],
        appliesWhen: (c) => !!g(c, "app.pipelines.useNvidiaFoundationFlow.enabled"),
    },
    {
        id: "vpc-required-image-to-3d",
        label: "pipelines.useImageTo3d",
        fieldPaths: ["app.pipelines.useImageTo3d.enabled"],
        appliesWhen: (c) => !!g(c, "app.pipelines.useImageTo3d.enabled"),
    },
    {
        id: "vpc-required-coordinate-transform",
        label: "pipelines.useConversionCoordinateTransform",
        fieldPaths: ["app.pipelines.useConversionCoordinateTransform.enabled"],
        appliesWhen: (c) => !!g(c, "app.pipelines.useConversionCoordinateTransform.enabled"),
    },
    {
        id: "vpc-required-cog-conversion",
        label: "pipelines.useCogConversion",
        fieldPaths: ["app.pipelines.useCogConversion.enabled"],
        appliesWhen: (c) => !!g(c, "app.pipelines.useCogConversion.enabled"),
    },
    {
        id: "vpc-required-genai-video-sop-bom",
        label: "pipelines.useGenAiVideoSopBom",
        fieldPaths: ["app.pipelines.useGenAiVideoSopBom.enabled"],
        appliesWhen: (c) => !!g(c, "app.pipelines.useGenAiVideoSopBom.enabled"),
    },
    {
        id: "vpc-required-pipelines-use-genai-cad-step-agent",
        label: "pipelines.useGenAiCadStepAgent",
        fieldPaths: ["app.pipelines.useGenAiCadStepAgent.enabled"],
        appliesWhen: (c) => !!g(c, "app.pipelines.useGenAiCadStepAgent.enabled"),
    },
    {
        id: "vpc-required-pipelines-use-zip-downloads",
        label: "pipelines.useZipDownloads",
        fieldPaths: ["app.pipelines.useZipDownloads.enabled"],
        appliesWhen: (c) => !!g(c, "app.pipelines.useZipDownloads.enabled"),
    },
    ...ADDON_VPC_REQUIRING_FEATURES,
];

/** Partitions whose capability downgrades are gated on app.govCloud.enabled (config.ts: `restrictedPartitionRequiringFlag`). */
function requiresGovCloudFlag(region: unknown): boolean {
    const partition = partitionForRegionName(region);
    return partition === "aws-us-gov" || partition === "aws-eusc" || isIsoPartitionRegion(region);
}

/**
 * The partition rules of a GenAI pipeline's Amazon Bedrock model id (config.ts:
 * `validateBedrockProfilePrefix`, which the Video SOP/BOM, CAD STEP agent and Blender agent checks
 * call): an error for a cross-Region inference-profile prefix the configured Region's partition does
 * not offer (fields/bedrockModelFormats.ts), and a warning for the commercial "us." prefix in an AWS
 * GovCloud (US) Region. Silent while the pipeline is off, the id is empty or the Region is unset.
 */
function bedrockProfilePrefixRules(
    idPrefix: string,
    field: string,
    path: string,
    enabled: (c: ConfigShape) => boolean
): Rule[] {
    const issue = (c: ConfigShape) => {
        if (!enabled(c)) return undefined;
        const id = String(g(c, path) ?? "").trim();
        if (id === "") return undefined;
        return bedrockProfilePrefixIssue(id, partitionForRegionName(g(c, "env.region")));
    };
    return [
        {
            id: `${idPrefix}-prefix-partition`,
            severity: "error",
            fieldPaths: [path, "env.region"],
            appliesWhen: (c) => issue(c) === "foreign-prefix",
            message: `${field} carries a cross-Region inference-profile prefix from another partition: "us-gov." exists only in AWS GovCloud (US); "global.", "eu.", "apac.", "au.", "jp.", "in." and "ca." only in the commercial partition; "us." in the commercial partition, and in AWS GovCloud (US) with a warning. Use a model id or inference profile offered in the configured Region's partition.`,
        },
        {
            id: `${idPrefix}-prefix-unverified`,
            severity: "warning",
            fieldPaths: [path, "env.region"],
            appliesWhen: (c) => issue(c) === "unverified-prefix",
            message: `${field} carries the commercial "us." cross-Region inference-profile prefix in an AWS GovCloud (US) Region. Verify that this inference profile exists in your GovCloud account before deploying; GovCloud profiles use the "us-gov." prefix.`,
        },
    ];
}

// ----- Audit log search limits (config.ts resolveAuditSearchConfig: an absent key takes its default, a
// present one must be an integer in range) -----
const AUDIT_SEARCH_LIMITS: ReadonlyArray<readonly [string, number, number]> = [
    ["maxQueryWindowDays", 1, 366],
    ["maxRows", 1, 10000],
    ["maxConcurrentQueries", 1, 20],
    ["queryDeadlineSeconds", 10, 900],
    ["maxContainsTermLength", 3, 128],
    ["maxContainsTerms", 1, 5],
    ["handleRetentionMinutes", 5, 1440],
];

function auditSearchValue(c: ConfigShape, key: string): unknown {
    return g(c, `app.auditLogging.search.${key}`);
}

function outOfRange(value: unknown, min: number, max: number): boolean {
    if (value === undefined || value === null) return false;
    return typeof value !== "number" || !Number.isInteger(value) || value < min || value > max;
}

function auditSearchLongPollMax(c: ConfigShape): number {
    const apiTimeout = g(c, "app.api.apiGatewayRest.apiGatewayTimeoutTime");
    return Math.min(25, (typeof apiTimeout === "number" ? apiTimeout : 29) - 4);
}

const AUDIT_SEARCH_RULES: Rule[] = [
    ...AUDIT_SEARCH_LIMITS.map(
        ([key, min, max]): Rule => ({
            id: `audit-search-${key}-in-range`,
            severity: "error",
            fieldPaths: [`app.auditLogging.search.${key}`],
            appliesWhen: (c) => outOfRange(auditSearchValue(c, key), min, max),
            message: `app.auditLogging.search.${key} must be an integer from ${min} to ${max}. Leave it out for the default.`,
        })
    ),
    {
        id: "audit-search-per-user-cap-within-vams-wide",
        severity: "error",
        fieldPaths: [
            "app.auditLogging.search.maxConcurrentQueriesPerUser",
            "app.auditLogging.search.maxConcurrentQueries",
        ],
        appliesWhen: (c) => {
            const wide = auditSearchValue(c, "maxConcurrentQueries");
            const perUser = auditSearchValue(c, "maxConcurrentQueriesPerUser");
            const wideValue = typeof wide === "number" ? wide : 5;
            return outOfRange(perUser, 1, wideValue);
        },
        message:
            "app.auditLogging.search.maxConcurrentQueriesPerUser must be an integer from 1 to the VAMS-wide maxConcurrentQueries. Leave it out for the default.",
    },
    {
        id: "audit-search-long-poll-within-api-timeout",
        severity: "error",
        fieldPaths: [
            "app.auditLogging.search.longPollWaitSeconds",
            "app.api.apiGatewayRest.apiGatewayTimeoutTime",
        ],
        appliesWhen: (c) =>
            outOfRange(auditSearchValue(c, "longPollWaitSeconds"), 0, auditSearchLongPollMax(c)),
        message:
            "app.auditLogging.search.longPollWaitSeconds must be an integer from 0 to 25 and at most the API Gateway timeout minus 4 seconds. Leave it out for the default.",
    },
];

// config.ts validateRuntimeBucketRegistration (app.assetBuckets.runtimeRegistration, #1735).
const RUNTIME_BUCKETS_PATH = "app.assetBuckets.runtimeRegistration";

function runtimeBucketRegions(c: ConfigShape): unknown {
    return g(c, `${RUNTIME_BUCKETS_PATH}.regions`);
}

function runtimeBucketRegionList(c: ConfigShape): string[] {
    const regions = runtimeBucketRegions(c);
    return Array.isArray(regions) ? regions.filter((r): r is string => typeof r === "string") : [];
}

const RUNTIME_BUCKET_RULES: Rule[] = [
    {
        id: "runtime-buckets-enabled-boolean",
        severity: "error",
        fieldPaths: [`${RUNTIME_BUCKETS_PATH}.enabled`],
        appliesWhen: (c) => {
            const value = g(c, `${RUNTIME_BUCKETS_PATH}.enabled`);
            return value !== undefined && value !== null && typeof value !== "boolean";
        },
        message: `${RUNTIME_BUCKETS_PATH}.enabled must be a boolean (true or false, not a string).`,
    },
    {
        id: "runtime-buckets-max-in-range",
        severity: "error",
        fieldPaths: [`${RUNTIME_BUCKETS_PATH}.maxBuckets`],
        appliesWhen: (c) => outOfRange(g(c, `${RUNTIME_BUCKETS_PATH}.maxBuckets`), 1, 250),
        message: `${RUNTIME_BUCKETS_PATH}.maxBuckets must be an integer from 1 to 250. Leave it out for the default (25).`,
    },
    {
        id: "runtime-buckets-regions-list",
        severity: "error",
        fieldPaths: [`${RUNTIME_BUCKETS_PATH}.regions`],
        appliesWhen: (c) => {
            const regions = runtimeBucketRegions(c);
            if (regions === undefined || regions === null) return false;
            return !Array.isArray(regions) || regions.some((r) => typeof r !== "string");
        },
        message: `${RUNTIME_BUCKETS_PATH}.regions must be a list of AWS Region names, for example ["us-west-2"].`,
    },
    {
        id: "runtime-buckets-regions-valid",
        severity: "error",
        fieldPaths: [`${RUNTIME_BUCKETS_PATH}.regions`],
        appliesWhen: (c) => {
            const regions = runtimeBucketRegionList(c);
            const region = g(c, "env.region");
            const deploymentPartition = isUnset(region)
                ? undefined
                : partitionForRegionName(region);
            return regions.some(
                (entry, index) =>
                    !AWS_REGION_NAME_PATTERN.test(entry) ||
                    regions.indexOf(entry) !== index ||
                    entry === region ||
                    (deploymentPartition !== undefined &&
                        partitionForRegionName(entry) !== deploymentPartition)
            );
        },
        message: `Each ${RUNTIME_BUCKETS_PATH}.regions entry must be a Region name of the deployment's partition, listed once, and not the deployment Region (which is always allowed).`,
    },
    {
        id: "runtime-buckets-regions-restricted-partition",
        severity: "error",
        fieldPaths: [`${RUNTIME_BUCKETS_PATH}.regions`, "env.region"],
        appliesWhen: (c) => {
            const partition = partitionForRegionName(g(c, "env.region"));
            return (
                (partition === "aws-us-gov" || partition === "aws-eusc") &&
                runtimeBucketRegionList(c).length > 0
            );
        },
        message: `${RUNTIME_BUCKETS_PATH}.regions must be empty in AWS GovCloud (US) and the AWS European Sovereign Cloud. Buckets registered at run time stay in the deployment Region there until other Regions are validated.`,
    },
    {
        id: "runtime-buckets-custom-roles-need-tags",
        severity: "warning",
        fieldPaths: [
            `${RUNTIME_BUCKETS_PATH}.enabled`,
            "app.iamRoleConfig.useCustomVamsStackRoles",
        ],
        appliesWhen: (c) =>
            g(c, `${RUNTIME_BUCKETS_PATH}.enabled`) === true &&
            g(c, "app.iamRoleConfig.useCustomVamsStackRoles") === true,
        message:
            "Pre-created VAMS roles must carry vams:stackname and the access tags vams:assetBucketsRead and vams:assetBucketsWrite that the synth lists for each role in cdk.out/vams-iam-role-bundle.json, or they cannot reach buckets registered at run time; vams-iam-roles plan and apply set them. Check a role with: aws iam list-role-tags --role-name <role name>. See the external bucket guide.",
    },
];

const CORE_RULES: Rule[] = [
    // ----- Restricted-partition flag agreement
    // (config.ts: "app.govCloud.enabled is the restricted-partition switch") -----
    {
        id: "restricted-partition-requires-govcloud-flag",
        severity: "error",
        fieldPaths: ["env.region", "app.govCloud.enabled"],
        appliesWhen: (c) =>
            requiresGovCloudFlag(g(c, "env.region")) && g(c, "app.govCloud.enabled") !== true,
        message:
            "Deploying to the AWS GovCloud, AWS European Sovereign Cloud, or an ISO partition requires app.govCloud.enabled to be true. The flag gates that partition's capability downgrades (including removing unsupported EventSourceMapping tags), so leaving it false deploys resources the partition rejects.",
    },
    {
        id: "iso-partition-requires-il6",
        severity: "error",
        fieldPaths: ["env.region", "app.govCloud.il6Compliant"],
        appliesWhen: (c) =>
            isIsoPartitionRegion(g(c, "env.region")) && g(c, "app.govCloud.il6Compliant") !== true,
        message: "Deploying to an ISO partition requires app.govCloud.il6Compliant to be true.",
    },

    // ----- GovCloud (config.ts: "If we are govCloud, check for certain features") -----
    {
        id: "govcloud-requires-vpc",
        severity: "error",
        fieldPaths: ["app.govCloud.enabled", "app.useGlobalVpc.enabled"],
        appliesWhen: (c) => g(c, "app.govCloud.enabled") && !g(c, "app.useGlobalVpc.enabled"),
        message: "GovCloud must have useGlobalVpc.enabled set to true.",
    },
    {
        id: "govcloud-no-cloudfront",
        severity: "error",
        fieldPaths: ["app.govCloud.enabled", "app.useCloudFront.enabled"],
        appliesWhen: (c) => g(c, "app.govCloud.enabled") && g(c, "app.useCloudFront.enabled"),
        message:
            "GovCloud does not support CloudFront. Use the ALB configuration for a VAMS front-end website deployment.",
    },
    {
        id: "govcloud-no-location",
        severity: "error",
        fieldPaths: ["app.govCloud.enabled", "app.useLocationService.enabled"],
        appliesWhen: (c) => g(c, "app.govCloud.enabled") && g(c, "app.useLocationService.enabled"),
        message: "GovCloud must have app.useLocationService.enabled set to false.",
    },
    // ----- 3D basic conversion STEP input (config.ts resolveConversion3dBasicStepInput: absent = false) -----
    {
        id: "conversion-3dbasic-step-input-boolean",
        severity: "error",
        fieldPaths: ["app.pipelines.useConversion3dBasic.enableStepInput"],
        appliesWhen: (c) => {
            const value = g(c, "app.pipelines.useConversion3dBasic.enableStepInput");
            return value !== undefined && value !== null && typeof value !== "boolean";
        },
        message:
            "app.pipelines.useConversion3dBasic.enableStepInput must be true or false (a JSON boolean). Leave it out to keep STEP input off.",
    },
    // ----- 3D basic conversion Batch tier (config.ts resolveConversion3dBasicBatchTier) -----
    {
        id: "conversion-3dbasic-batch-tier-enabled-boolean",
        severity: "error",
        fieldPaths: ["app.pipelines.useConversion3dBasic.batchTier.enabled"],
        appliesWhen: (c) => {
            const value = g(c, "app.pipelines.useConversion3dBasic.batchTier.enabled");
            return value !== undefined && value !== null && typeof value !== "boolean";
        },
        message:
            "app.pipelines.useConversion3dBasic.batchTier.enabled must be true or false (a JSON boolean). Leave it out to keep the Batch tier off.",
    },
    {
        id: "conversion-3dbasic-batch-tier-max-memory",
        severity: "error",
        fieldPaths: ["app.pipelines.useConversion3dBasic.batchTier.maxMemoryGiB"],
        appliesWhen: (c) => {
            const value = g(c, "app.pipelines.useConversion3dBasic.batchTier.maxMemoryGiB");
            return value !== undefined && value !== null && ![30, 60, 120].includes(value);
        },
        message:
            "app.pipelines.useConversion3dBasic.batchTier.maxMemoryGiB must be one of 30, 60, 120 (the memory in GiB of the largest job the tier may start).",
    },
    // ----- 3D basic conversion NVIDIA converter (config.ts resolveConversion3dBasicNvidiaCadConverter) -----
    {
        id: "conversion-3dbasic-native-cad-boolean",
        severity: "error",
        fieldPaths: [
            "app.pipelines.useConversion3dBasic.nvidiaCadConverter.enabled",
            "app.pipelines.useConversion3dBasic.nvidiaCadConverter.enableAutoCadRevitInput",
            "app.pipelines.useConversion3dBasic.nvidiaCadConverter.cpuOnlyWithLicense",
            "app.pipelines.useConversion3dBasic.nvidiaCadConverter.useCodeBuild",
        ],
        appliesWhen: (c) =>
            [
                "app.pipelines.useConversion3dBasic.nvidiaCadConverter.enabled",
                "app.pipelines.useConversion3dBasic.nvidiaCadConverter.enableAutoCadRevitInput",
                "app.pipelines.useConversion3dBasic.nvidiaCadConverter.cpuOnlyWithLicense",
                "app.pipelines.useConversion3dBasic.nvidiaCadConverter.useCodeBuild",
            ].some((path) => {
                const value = g(c, path);
                return value !== undefined && value !== null && typeof value !== "boolean";
            }),
        message:
            "app.pipelines.useConversion3dBasic.nvidiaCadConverter.enabled, enableAutoCadRevitInput, cpuOnlyWithLicense and useCodeBuild must each be true or false (a JSON boolean). Leave a key out to keep it off.",
    },
    {
        id: "conversion-3dbasic-native-cad-needs-batch-tier",
        severity: "error",
        fieldPaths: [
            "app.pipelines.useConversion3dBasic.nvidiaCadConverter.enabled",
            "app.pipelines.useConversion3dBasic.batchTier.enabled",
        ],
        appliesWhen: (c) =>
            g(c, "app.pipelines.useConversion3dBasic.nvidiaCadConverter.enabled") === true &&
            g(c, "app.pipelines.useConversion3dBasic.batchTier.enabled") !== true,
        message:
            "app.pipelines.useConversion3dBasic.nvidiaCadConverter.enabled requires app.pipelines.useConversion3dBasic.batchTier.enabled to be true, because native CAD files are converted only on AWS Batch.",
    },
    {
        id: "conversion-3dbasic-native-cad-instance-types",
        severity: "error",
        fieldPaths: ["app.pipelines.useConversion3dBasic.nvidiaCadConverter.instanceTypes"],
        appliesWhen: (c) => {
            const types = g(
                c,
                "app.pipelines.useConversion3dBasic.nvidiaCadConverter.instanceTypes"
            );
            if (types === undefined || types === null) return false;
            return (
                !Array.isArray(types) ||
                types.length === 0 ||
                types.some(
                    (type: unknown) =>
                        typeof type !== "string" ||
                        !/^[a-z][a-z0-9-]*\d[a-z0-9-]*\.[a-z0-9]+$/.test(type)
                )
            );
        },
        message:
            "app.pipelines.useConversion3dBasic.nvidiaCadConverter.instanceTypes must be a non-empty list of EC2 instance type names such as g5.4xlarge. Leave the key out for the default list.",
    },
    {
        id: "conversion-3dbasic-native-cad-instance-fitness",
        severity: "error",
        fieldPaths: [
            "app.pipelines.useConversion3dBasic.nvidiaCadConverter.instanceTypes",
            "app.pipelines.useConversion3dBasic.batchTier.maxMemoryGiB",
        ],
        appliesWhen: (c) => nativeCadInstanceFitnessProblem(c) !== undefined,
        message:
            "app.pipelines.useConversion3dBasic.nvidiaCadConverter.instanceTypes must hold only g or p GPU instance types, and at least one with the memory for the largest job (batchTier.maxMemoryGiB 30, 60 or 120 GiB needs an instance of 32, 64 or 128 GiB). Add a larger type such as g5.8xlarge or lower batchTier.maxMemoryGiB.",
    },
    {
        id: "conversion-3dbasic-autocad-revit-needs-native-cad",
        severity: "error",
        fieldPaths: [
            "app.pipelines.useConversion3dBasic.nvidiaCadConverter.enableAutoCadRevitInput",
            "app.pipelines.useConversion3dBasic.nvidiaCadConverter.enabled",
        ],
        appliesWhen: (c) =>
            g(
                c,
                "app.pipelines.useConversion3dBasic.nvidiaCadConverter.enableAutoCadRevitInput"
            ) === true &&
            g(c, "app.pipelines.useConversion3dBasic.nvidiaCadConverter.enabled") !== true,
        message:
            "app.pipelines.useConversion3dBasic.nvidiaCadConverter.enableAutoCadRevitInput requires app.pipelines.useConversion3dBasic.nvidiaCadConverter.enabled to be true.",
    },
    // ----- Audit logging (config.ts resolveAuditLoggingConfig: absent = true, else a boolean) -----
    {
        id: "audit-logging-record-reads-boolean",
        severity: "error",
        fieldPaths: ["app.auditLogging.recordReads"],
        appliesWhen: (c) => {
            const value = g(c, "app.auditLogging.recordReads");
            return value !== undefined && value !== null && typeof value !== "boolean";
        },
        message:
            "app.auditLogging.recordReads must be true or false (a JSON boolean). Leave it out to record reads.",
    },
    // Upload sessions (config.ts: "Configuration Error: app.uploadSessions.", resolveUploadSessionsConfig) -----
    {
        id: "upload-sessions-enabled-boolean",
        severity: "error",
        fieldPaths: ["app.uploadSessions.enabled"],
        appliesWhen: (c) => {
            const value = g(c, "app.uploadSessions.enabled");
            return value !== undefined && value !== null && typeof value !== "boolean";
        },
        message:
            "app.uploadSessions.enabled must be true or false (a JSON boolean). Leave it out to deploy upload sessions.",
    },
    ...(
        [
            ["expiryDays", 1, 30, "days"],
            ["maxOpenSessionsPerUser", 1, 200, "sessions"],
            ["defaultPartSizeMiB", 5, 512, "MiB"],
            ["maxFilesPerSession", 1, 100000, "files"],
            ["maxSessionBytesGiB", 1, 1048576, "GiB"],
            ["maxOpenBytesPerUserGiB", 1, 5242880, "GiB"],
            ["urlExpirySeconds", 300, 86400, "seconds"],
            ["clientRequestsPerSecond", 1, 10, "requests per second"],
            ["moveMaxConcurrency", 2, 20, "concurrent moves"],
        ] as Array<[string, number, number, string]>
    ).map(([key, min, max, unit]) => ({
        id: `upload-sessions-${key}-range`,
        severity: "error" as const,
        fieldPaths: [`app.uploadSessions.${key}`],
        appliesWhen: (c: ConfigShape) => {
            const value = g(c, `app.uploadSessions.${key}`);
            if (value === undefined || value === null || value === "") return false;
            const n = Number(value);
            return typeof value === "boolean" || !Number.isInteger(n) || n < min || n > max;
        },
        message: `app.uploadSessions.${key} must be a whole number of ${unit} between ${min} and ${max}.`,
    })),
    {
        id: "upload-sessions-session-bytes-not-above-user-bytes",
        severity: "error",
        fieldPaths: [
            "app.uploadSessions.maxSessionBytesGiB",
            "app.uploadSessions.maxOpenBytesPerUserGiB",
        ],
        appliesWhen: (c) => {
            const sessionValue = g(c, "app.uploadSessions.maxSessionBytesGiB");
            if (sessionValue === undefined || sessionValue === null || sessionValue === "") {
                return false; // a default per-session limit follows a lowered per-user limit
            }
            const session = Number(sessionValue);
            const user = Number(g(c, "app.uploadSessions.maxOpenBytesPerUserGiB") ?? 51200);
            return Number.isFinite(session) && Number.isFinite(user) && session > user;
        },
        message:
            "app.uploadSessions.maxSessionBytesGiB cannot exceed app.uploadSessions.maxOpenBytesPerUserGiB.",
    },
    ...AUDIT_SEARCH_RULES,
    ...RUNTIME_BUCKET_RULES,
    {
        id: "audit-search-enabled-boolean",
        severity: "error",
        fieldPaths: ["app.auditLogging.search.enabled"],
        appliesWhen: (c) => {
            const value = g(c, "app.auditLogging.search.enabled");
            return value !== undefined && value !== null && typeof value !== "boolean";
        },
        message:
            "app.auditLogging.search.enabled must be true or false (a JSON boolean). Leave it out to deploy Audit Log Search.",
    },
    {
        id: "audit-search-not-in-eusc",
        severity: "error",
        fieldPaths: ["env.region", "app.auditLogging.search.enabled"],
        appliesWhen: (c) =>
            partitionForRegionName(g(c, "env.region")) === "aws-eusc" &&
            g(c, "app.auditLogging.search.enabled") === true,
        message:
            "Audit Log Search needs Amazon CloudWatch Logs Insights, which is not available in the AWS European Sovereign Cloud (aws-eusc). Set app.auditLogging.search.enabled to false there; the recording of audit events is not affected.",
    },
    {
        id: "govcloud-no-deadline-cloud",
        severity: "error",
        fieldPaths: ["app.govCloud.enabled", "app.pipelines.deadlineCloudExecutionTypeEnabled"],
        appliesWhen: (c) =>
            g(c, "app.govCloud.enabled") && g(c, "app.pipelines.deadlineCloudExecutionTypeEnabled"),
        message:
            "AWS Deadline Cloud is not available in GovCloud. Set app.pipelines.deadlineCloudExecutionTypeEnabled to false.",
    },

    // ----- EU Sovereign Cloud availability zones
    // (config.ts: "The EU Sovereign Cloud (Germany) region eusc-de-east-1") -----
    {
        id: "eusovereign-opensearch-az",
        severity: "error",
        fieldPaths: [
            "env.region",
            "app.openSearch.useProvisioned.enabled",
            "app.openSearch.useProvisioned.availabilityZoneCount",
        ],
        appliesWhen: (c) =>
            g(c, "app.openSearch.useProvisioned.enabled") &&
            g(c, "env.region") === "eusc-de-east-1" &&
            g(c, "app.openSearch.useProvisioned.availabilityZoneCount") > 2,
        message:
            "Region eusc-de-east-1 (EU Sovereign Cloud) only supports up to 2 Availability Zones. " +
            "Set openSearch.useProvisioned.availabilityZoneCount to 2 when deploying OpenSearch provisioned to this region.",
    },

    // ----- FIPS in the EU Sovereign Cloud
    // (config.ts: "Sovereign Cloud offers FIPS endpoints for only four services") -----
    {
        id: "fips-not-in-eusovereign",
        severity: "warning",
        fieldPaths: ["app.useFips", "env.region"],
        // Keyed on the region's partition rather than app.govCloud.enabled: GovCloud publishes FIPS
        // endpoints for the services VAMS calls, the EU Sovereign Cloud (aws-eusc) does not.
        appliesWhen: (c) =>
            g(c, "app.useFips") === true &&
            partitionForRegionName(g(c, "env.region")) === "aws-eusc",
        message:
            "app.useFips is true in the AWS European Sovereign Cloud (aws-eusc), which offers FIPS endpoints for only AWS KMS, Amazon EFS, Amazon ElastiCache and AWS WAF. The flag provides no FIPS transport for the services VAMS calls; its only effect is the AWS KMS FIPS interface VPC endpoint. Unless that endpoint is required, set useFips to false and leave AWS_USE_FIPS_ENDPOINT unset.",
    },

    // ----- GovCloud IL6 (config.ts: "Now check additional IL6 compliance") -----
    {
        id: "il6-no-cognito",
        severity: "error",
        fieldPaths: ["app.govCloud.il6Compliant", "app.authProvider.useCognito.enabled"],
        appliesWhen: (c) =>
            g(c, "app.govCloud.enabled") &&
            g(c, "app.govCloud.il6Compliant") &&
            g(c, "app.authProvider.useCognito.enabled"),
        message: "GovCloud IL6 must have app.authProvider.useCognito.enabled set to false.",
    },
    {
        id: "il6-no-waf",
        severity: "error",
        fieldPaths: ["app.govCloud.il6Compliant", "app.useWaf"],
        appliesWhen: (c) =>
            g(c, "app.govCloud.enabled") && g(c, "app.govCloud.il6Compliant") && g(c, "app.useWaf"),
        message: "GovCloud IL6 must have app.useWaf set to false.",
    },
    {
        id: "il6-requires-kms",
        severity: "error",
        fieldPaths: ["app.govCloud.il6Compliant", "app.useKmsCmkEncryption.enabled"],
        appliesWhen: (c) =>
            g(c, "app.govCloud.enabled") &&
            g(c, "app.govCloud.il6Compliant") &&
            !g(c, "app.useKmsCmkEncryption.enabled"),
        message: "GovCloud IL6 must have app.useKmsCmkEncryption.enabled set to true.",
    },

    // ----- Isaac Lab EULA
    // (config.ts: "Validate NVIDIA EULA acceptance when Isaac Lab Training is enabled") -----
    {
        id: "isaac-eula",
        severity: "error",
        fieldPaths: [
            "app.pipelines.useIsaacLabTraining.enabled",
            "app.pipelines.useIsaacLabTraining.acceptNvidiaEula",
        ],
        appliesWhen: (c) =>
            g(c, "app.pipelines.useIsaacLabTraining.enabled") &&
            !g(c, "app.pipelines.useIsaacLabTraining.acceptNvidiaEula"),
        message:
            "Isaac Lab Training requires accepting the NVIDIA EULA — set useIsaacLabTraining.acceptNvidiaEula to true.",
    },

    // ----- Isaac Lab instance types
    // (config.ts: "Every instance type must be able to run the job" in the useIsaacLabTraining block,
    // and validateIsaacLabInstanceTypes) -----
    {
        id: "isaac-instance-types",
        severity: "error",
        fieldPaths: ["app.pipelines.useIsaacLabTraining.instanceTypes"],
        appliesWhen: (c) => {
            if (!g(c, "app.pipelines.useIsaacLabTraining.enabled")) return false;
            const types = isaacLabInstanceTypes(c);
            if (types === undefined) return false;
            return (
                types.length === 0 ||
                types.some((t) => typeof t !== "string" || t.trim() === "") ||
                types.some((t) => isaacLabInstanceTypeProblem(String(t)) !== undefined)
            );
        },
        message:
            "useIsaacLabTraining.instanceTypes must be a non-empty list of instance types that can each run " +
            "the Isaac Lab job: one GPU with RT cores and 16 GB or more of video memory (G5, G6, GR6 or G6e), " +
            `at least ${ISAAC_LAB_JOB_VCPUS} vCPUs and more than ${ISAAC_LAB_JOB_MEMORY_MIB} MiB of registered ` +
            "memory. g5.2xlarge and g6.2xlarge are too small, multi-GPU sizes such as g6e.12xlarge leave GPUs " +
            "idle, and g4dn and P-series GPUs lack RT cores or video memory. AWS Batch otherwise leaves the job " +
            "RUNNABLE without an error.",
    },
    {
        id: "isaac-instance-types-unverified",
        severity: "warning",
        fieldPaths: ["app.pipelines.useIsaacLabTraining.instanceTypes"],
        appliesWhen: (c) =>
            !!g(c, "app.pipelines.useIsaacLabTraining.enabled") &&
            (isaacLabInstanceTypes(c) || []).some(
                (t) =>
                    typeof t === "string" &&
                    t.trim() !== "" &&
                    !ISAAC_LAB_UNSUPPORTED_FAMILIES.includes(t.split(".")[0]) &&
                    ISAAC_LAB_CAPABLE_INSTANCE_SPECS[t] === undefined
            ),
        message:
            "useIsaacLabTraining.instanceTypes includes an instance type whose size and GPU cannot be " +
            `verified here. The Isaac Lab job needs ${ISAAC_LAB_JOB_VCPUS} vCPUs, ${ISAAC_LAB_JOB_MEMORY_MIB} ` +
            `MiB of registered memory, ${ISAAC_LAB_JOB_GPUS} GPU and an NVIDIA GPU with RT cores and 16 GB of ` +
            "video memory. Confirm the type offers them, because AWS Batch leaves the job RUNNABLE on one that " +
            "does not.",
    },

    // ----- Pipeline upload trigger without registration
    // (config.ts: "The upload trigger ships with the VamsSchemaRegistration custom resource") -----
    //
    // The trigger is created by the registration custom resource, which exists only when
    // autoRegisterWithVAMS is true, so an armed trigger on an unregistered pipeline is discarded
    // silently. One rule per pipeline, over the same pipelines config.ts iterates, so the marker lands on
    // the pipeline whose two adjacent toggles disagree.
    ...(
        [
            "useConversionCoordinateTransform",
            "useCogConversion",
            "useGenAiCadStepAgent",
            "usePreviewPcPotreeViewer",
            "usePreview3dThumbnail",
            "useSystemGenAiMetadata",
        ] as const
    ).map((name): Rule => {
        const base = `app.pipelines.${name}`;
        return {
            id: `pipeline-armed-trigger-unregistered-${name}`,
            severity: "warning",
            fieldPaths: [
                `${base}.autoRegisterWithVAMS`,
                `${base}.autoRegisterAutoTriggerOnFileUpload`,
            ],
            appliesWhen: (c) =>
                !!g(c, `${base}.enabled`) &&
                !!g(c, `${base}.autoRegisterAutoTriggerOnFileUpload`) &&
                g(c, `${base}.autoRegisterWithVAMS`) !== true,
            message:
                `pipelines.${name}.autoRegisterAutoTriggerOnFileUpload is true but autoRegisterWithVAMS ` +
                `is not, so no registration and no upload trigger are created. Set autoRegisterWithVAMS ` +
                `to true to arm the trigger.`,
        };
    }),

    // ----- GPU instance type lists against the Region's offered GPU families
    // (config.ts checkGpuInstanceTypeOfferings: "names no type", "does not offer", "outside the") -----
    //
    // Keyed on env.region, and silent while the region is unset or outside GPU_FAMILIES_OFFERED_BY_REGION.
    ...GPU_INSTANCE_TYPE_LISTS.flatMap((entry): Rule[] => {
        const block = `app.pipelines.${entry.block}`;
        const enabledPath = `app.pipelines.${entry.switches[entry.switches.length - 1]}`;
        const sizedFor = entry.sizedFor ? joinAnd(entry.sizedFor.map(gpuFamilyName)) : "";
        const fieldPaths = [enabledPath, `${block}.instanceTypes`, "env.region"];
        const rules: Rule[] = [
            {
                id: `gpu-instance-types-not-offered-${entry.block}`,
                severity: "error",
                fieldPaths,
                appliesWhen: (c) => {
                    const o = gpuListOffering(c, entry);
                    return !!o && o.listed.length === 0 && o.restricted;
                },
                message: `${block}.instanceTypes names no GPU type the deployment Region offers, so AWS Batch could never start its jobs there.`,
                describe: (c) => {
                    const o = gpuListOffering(c, entry)!;
                    if (entry.sizedFor && !o.sizedForOffered) {
                        const elsewhere = Object.keys(GPU_FAMILIES_OFFERED_BY_REGION).filter(
                            (r) =>
                                r !== o.region &&
                                partitionForRegionName(r) === o.partition &&
                                entry.sizedFor!.some((f) =>
                                    GPU_FAMILIES_OFFERED_BY_REGION[r].includes(f)
                                )
                        );
                        return (
                            `${block} is enabled while deploying to ${o.where}. AWS does not offer the ` +
                            `${sizedFor} GPU instances this model tier is sized for there${
                                elsewhere.length ? ` (${joinAnd(elsewhere)} offers them)` : ""
                            }, and its instanceTypes (${o.types.join(
                                ", "
                            )}) name no type the Region ` +
                            `offers, so AWS Batch could never start its jobs there. Set ${enabledPath} ` +
                            `to false${
                                elsewhere.length ? `, or deploy to ${elsewhere.join(" or ")}` : ""
                            }. A list that names a GPU type the Region offers is accepted with a ` +
                            `warning, because VAMS has not run this tier on one.`
                        );
                    }
                    return (
                        `${block}.instanceTypes (${o.types.join(", ")}) names no type that ${
                            o.where
                        } ` +
                        `offers, so AWS Batch could never start its jobs there. List types of the GPU ` +
                        `families the Region offers (${joinAnd(
                            o.offered.map(gpuFamilyName)
                        )}), or set ` +
                        `${enabledPath} to false.`
                    );
                },
            },
            {
                id: `gpu-instance-types-partly-offered-${entry.block}`,
                severity: "warning",
                fieldPaths,
                appliesWhen: (c) => {
                    const o = gpuListOffering(c, entry);
                    return !!o && o.unoffered.length > 0 && (o.listed.length > 0 || !o.restricted);
                },
                message: `${block}.instanceTypes names a type the deployment Region does not offer. Remove it.`,
                describe: (c) => {
                    const o = gpuListOffering(c, entry)!;
                    if (o.listed.length === 0) {
                        return (
                            `${block}.instanceTypes (${o.types.join(", ")}) names no type that ${
                                o.where
                            } offers ` +
                            `in VAMS's Region table, and is used as given. If AWS does not offer them there, ` +
                            `AWS Batch can never start its jobs: list types of the GPU families the Region ` +
                            `offers (${joinAnd(
                                o.offered.map(gpuFamilyName)
                            )}), or set ${enabledPath} to false.`
                        );
                    }
                    if (!o.restricted) {
                        // config.ts prints one warning per type it leaves out; this rule names them together.
                        return (
                            `${block}.instanceTypes names ${o.unoffered.join(", ")}, which ${
                                o.where
                            } does not offer, so its compute environment leaves them out. AWS Batch sets a ` +
                            `compute environment that lists a type its Region does not offer to INVALID, and ` +
                            `then it starts no job on any of its types.`
                        );
                    }
                    return (
                        `${block}.instanceTypes names ${o.unoffered.join(", ")}, which ${
                            o.where
                        } does ` +
                        `not offer. AWS Batch can set a compute environment that lists a type its Region ` +
                        `does not offer to INVALID, and then it starts no job on any of its types. Remove them.`
                    );
                },
            },
        ];
        if (entry.sizedFor) {
            rules.push({
                id: `gpu-model-tier-untested-types-${entry.block}`,
                severity: "warning",
                fieldPaths,
                appliesWhen: (c) => {
                    const o = gpuListOffering(c, entry);
                    // config.ts warns only in AWS GovCloud (US) and the AWS European Sovereign Cloud.
                    return !!o && o.restricted && o.listed.length > 0 && !o.listsSizedFor;
                },
                message: `${block}.instanceTypes names only GPU families this model tier has not been run on.`,
                describe: (c) => {
                    const o = gpuListOffering(c, entry)!;
                    return (
                        `${block}.instanceTypes names ${o.listed.join(
                            ", "
                        )}, outside the ${sizedFor} GPU ` +
                        `families this model tier is sized for. VAMS has not run the tier on them: check ` +
                        `that each carries the GPU count and memory the tier needs, and evaluate the tier ` +
                        `in a non-production deployment.`
                    );
                },
            });
        }
        return rules;
    }),
    // The Gaussian splat toolbox has no instanceTypes key (config.ts checkGpuInstanceTypeOfferings: "The Gaussian
    // splat toolbox has no instanceTypes key: its compute environment takes VAMS's list without the types the
    // Region does not offer"). The types its compute environment leaves out are a synth warning only.
    {
        id: "gpu-splat-toolbox-not-offered",
        severity: "error",
        fieldPaths: ["app.pipelines.useSplatToolbox.enabled", "env.region"],
        appliesWhen: (c) => splatToolboxOffering(c)?.listed.length === 0,
        message:
            "app.pipelines.useSplatToolbox is enabled, and the deployment Region offers none of the GPU instance types it runs on.",
        describe: (c) => {
            const o = splatToolboxOffering(c)!;
            return (
                `app.pipelines.useSplatToolbox is enabled while deploying to ${o.where}, which offers none ` +
                `of VAMS's default GPU instance types for it (${o.types.join(
                    ", "
                )}), so AWS Batch could ` +
                `never start its jobs there. Set app.pipelines.useSplatToolbox.enabled to false.`
            );
        },
    },

    // ----- NVIDIA Cosmos (config.ts: "Cosmos Predict/Transfer validation") -----
    {
        id: "cosmos-no-model",
        severity: "error",
        fieldPaths: ["app.pipelines.useNvidiaCosmos.enabled"],
        appliesWhen: (c) =>
            g(c, "app.pipelines.useNvidiaCosmos.enabled") && !anyCosmosModelEnabled(c),
        message:
            "useNvidiaCosmos is enabled but no model is enabled. Enable at least one model in modelsPredict, modelsTransfer, or modelsReason.",
    },
    {
        id: "cosmos-hf-token",
        severity: "error",
        fieldPaths: [
            "app.pipelines.useNvidiaCosmos.huggingFaceToken",
            "app.pipelines.useNvidiaCosmos.huggingFaceTokenSecretArn",
        ],
        appliesWhen: (c) =>
            g(c, "app.pipelines.useNvidiaCosmos.enabled") &&
            isBlank(g(c, "app.pipelines.useNvidiaCosmos.huggingFaceToken")) &&
            isBlank(g(c, "app.pipelines.useNvidiaCosmos.huggingFaceTokenSecretArn")),
        message:
            "useNvidiaCosmos requires a HuggingFace token for model downloads. Set huggingFaceToken (the token value itself) or huggingFaceTokenSecretArn (the ARN of an existing Secrets Manager secret that holds it), not both.",
    },
    {
        id: "cosmos-hf-token-source-both",
        severity: "error",
        fieldPaths: [
            "app.pipelines.useNvidiaCosmos.huggingFaceToken",
            "app.pipelines.useNvidiaCosmos.huggingFaceTokenSecretArn",
        ],
        appliesWhen: (c) =>
            g(c, "app.pipelines.useNvidiaCosmos.enabled") &&
            !isBlank(g(c, "app.pipelines.useNvidiaCosmos.huggingFaceToken")) &&
            !isBlank(g(c, "app.pipelines.useNvidiaCosmos.huggingFaceTokenSecretArn")),
        message:
            "useNvidiaCosmos sets both huggingFaceToken and huggingFaceTokenSecretArn. Set exactly one: the token value itself, or the ARN of an existing Secrets Manager secret that holds it.",
    },
    {
        id: "cosmos-hf-token-secret-arn-shape",
        severity: "error",
        fieldPaths: ["app.pipelines.useNvidiaCosmos.huggingFaceTokenSecretArn"],
        appliesWhen: (c) => {
            const arn = g(c, "app.pipelines.useNvidiaCosmos.huggingFaceTokenSecretArn");
            return (
                !!g(c, "app.pipelines.useNvidiaCosmos.enabled") &&
                !isBlank(arn) &&
                !(typeof arn === "string" && HF_SECRET_ARN.test(arn.trim()))
            );
        },
        message:
            "useNvidiaCosmos.huggingFaceTokenSecretArn must be the complete ARN of a Secrets Manager secret (arn:<partition>:secretsmanager:<region>:<account>:secret:<name>-<6 characters>).",
    },
    hfTokenLiteralWarnRule("cosmos", "useNvidiaCosmos"),
    {
        id: "cosmos-text2world2b-instancetypes",
        severity: "error",
        fieldPaths: ["app.pipelines.useNvidiaCosmos.modelsPredict.text2world2B_v2.instanceTypes"],
        appliesWhen: (c) =>
            g(c, "app.pipelines.useNvidiaCosmos.enabled") &&
            modelInstanceTypesEmpty(
                c,
                "app.pipelines.useNvidiaCosmos.modelsPredict.text2world2B_v2"
            ),
        message:
            "useNvidiaCosmos.modelsPredict.text2world2B_v2.instanceTypes must be a non-empty array.",
    },
    {
        id: "cosmos-video2world2b-instancetypes",
        severity: "error",
        fieldPaths: ["app.pipelines.useNvidiaCosmos.modelsPredict.video2world2B_v2.instanceTypes"],
        appliesWhen: (c) =>
            g(c, "app.pipelines.useNvidiaCosmos.enabled") &&
            modelInstanceTypesEmpty(
                c,
                "app.pipelines.useNvidiaCosmos.modelsPredict.video2world2B_v2"
            ),
        message:
            "useNvidiaCosmos.modelsPredict.video2world2B_v2.instanceTypes must be a non-empty array.",
    },
    {
        id: "cosmos-text2world14b-instancetypes",
        severity: "error",
        fieldPaths: ["app.pipelines.useNvidiaCosmos.modelsPredict.text2world14B_v2.instanceTypes"],
        appliesWhen: (c) =>
            g(c, "app.pipelines.useNvidiaCosmos.enabled") &&
            modelInstanceTypesEmpty(
                c,
                "app.pipelines.useNvidiaCosmos.modelsPredict.text2world14B_v2"
            ),
        message:
            "useNvidiaCosmos.modelsPredict.text2world14B_v2.instanceTypes must be a non-empty array.",
    },
    {
        id: "cosmos-video2world14b-instancetypes",
        severity: "error",
        fieldPaths: ["app.pipelines.useNvidiaCosmos.modelsPredict.video2world14B_v2.instanceTypes"],
        appliesWhen: (c) =>
            g(c, "app.pipelines.useNvidiaCosmos.enabled") &&
            modelInstanceTypesEmpty(
                c,
                "app.pipelines.useNvidiaCosmos.modelsPredict.video2world14B_v2"
            ),
        message:
            "useNvidiaCosmos.modelsPredict.video2world14B_v2.instanceTypes must be a non-empty array.",
    },
    {
        id: "cosmos-transfer2b-instancetypes",
        severity: "error",
        fieldPaths: ["app.pipelines.useNvidiaCosmos.modelsTransfer.transfer2B.instanceTypes"],
        appliesWhen: (c) =>
            g(c, "app.pipelines.useNvidiaCosmos.enabled") &&
            modelInstanceTypesEmpty(c, "app.pipelines.useNvidiaCosmos.modelsTransfer.transfer2B"),
        message:
            "useNvidiaCosmos.modelsTransfer.transfer2B.instanceTypes must be a non-empty array.",
    },
    {
        id: "cosmos-reason2b-instancetypes",
        severity: "error",
        fieldPaths: ["app.pipelines.useNvidiaCosmos.modelsReason.reason2B.instanceTypes"],
        appliesWhen: (c) =>
            g(c, "app.pipelines.useNvidiaCosmos.enabled") &&
            modelInstanceTypesEmpty(c, "app.pipelines.useNvidiaCosmos.modelsReason.reason2B"),
        message: "useNvidiaCosmos.modelsReason.reason2B.instanceTypes must be a non-empty array.",
    },
    {
        id: "cosmos-reason8b-instancetypes",
        severity: "error",
        fieldPaths: ["app.pipelines.useNvidiaCosmos.modelsReason.reason8B.instanceTypes"],
        appliesWhen: (c) =>
            g(c, "app.pipelines.useNvidiaCosmos.enabled") &&
            modelInstanceTypesEmpty(c, "app.pipelines.useNvidiaCosmos.modelsReason.reason8B"),
        message: "useNvidiaCosmos.modelsReason.reason8B.instanceTypes must be a non-empty array.",
    },

    // ----- NVIDIA FoundationFlow (config.ts: validateFoundationFlowConfig) -----
    {
        id: "foundationflow-licence",
        severity: "error",
        fieldPaths: [`${FOUNDATIONFLOW}.acceptNvidiaNonCommercialLicense`],
        appliesWhen: (c) =>
            foundationFlowEnabled(c) &&
            g(c, `${FOUNDATIONFLOW}.acceptNvidiaNonCommercialLicense`) !== true,
        message:
            "useNvidiaFoundationFlow is enabled, but useNvidiaFoundationFlow.acceptNvidiaNonCommercialLicense is not true. FoundationFlow code and weights are licensed under the NVIDIA License for non-commercial research or evaluation use only, and its checkpoint carries Meta's DINOv3 weights under the DINOv3 License. Read both licences, then set useNvidiaFoundationFlow.acceptNvidiaNonCommercialLicense to true to confirm that this deployment's use complies, or set useNvidiaFoundationFlow.enabled to false.",
    },
    {
        id: "foundationflow-instancetypes",
        severity: "error",
        fieldPaths: [`${FOUNDATIONFLOW}.instanceTypes`],
        appliesWhen: (c) => {
            if (!foundationFlowEnabled(c)) return false;
            const types = g(c, `${FOUNDATIONFLOW}.instanceTypes`);
            return (
                !Array.isArray(types) ||
                types.length === 0 ||
                types.some((t) => typeof t !== "string" || t.trim() === "")
            );
        },
        message:
            "useNvidiaFoundationFlow.instanceTypes must be a non-empty list of EC2 instance type names (for example g6.2xlarge).",
    },
    {
        id: "foundationflow-instancetypes-gpu-architecture",
        severity: "error",
        fieldPaths: [`${FOUNDATIONFLOW}.instanceTypes`],
        appliesWhen: (c) =>
            foundationFlowEnabled(c) && foundationFlowUnsupportedTypes(c).length > 0,
        message:
            "useNvidiaFoundationFlow.instanceTypes includes a g4dn (NVIDIA T4, Turing), p3 or p3dn (NVIDIA V100, Volta) instance type, which FoundationFlow does not support: it runs on NVIDIA Ampere, Ada Lovelace and Hopper GPUs, and its correlation kernel is built for those only. Use a G5, G6, G6e or P4/P5 type (for example g6.2xlarge).",
    },
    {
        id: "foundationflow-instancetypes-gpu-unverified",
        severity: "warning",
        fieldPaths: [`${FOUNDATIONFLOW}.instanceTypes`],
        appliesWhen: (c) =>
            foundationFlowEnabled(c) &&
            unverifiedGpuInstanceTypes(c, `${FOUNDATIONFLOW}.instanceTypes`).length > 0,
        message:
            `useNvidiaFoundationFlow.instanceTypes includes an instance type whose GPU count cannot be ` +
            `verified here. Its pair job reserves ${FOUNDATIONFLOW_JOB_GPUS} GPU; confirm the type ` +
            `carries at least that many.`,
    },
    {
        id: "foundationflow-instancetypes-size",
        severity: "error",
        fieldPaths: [`${FOUNDATIONFLOW}.instanceTypes`],
        appliesWhen: (c) => foundationFlowEnabled(c) && foundationFlowUndersizedTypes(c).length > 0,
        describe: (c) =>
            `useNvidiaFoundationFlow.instanceTypes includes ${foundationFlowUndersizedTypes(c).join(
                ", "
            )}, too small for a FoundationFlow pair job (${FOUNDATIONFLOW_JOB_VCPUS} vCPUs and ` +
            `${FOUNDATIONFLOW_JOB_MEMORY_MIB} MiB), so AWS Batch can never place it there. Use ` +
            `g6.2xlarge, g5.2xlarge, g6e.xlarge or a larger size.`,
        message:
            `useNvidiaFoundationFlow.instanceTypes includes a type too small for a FoundationFlow pair ` +
            `job (${FOUNDATIONFLOW_JOB_VCPUS} vCPUs and ${FOUNDATIONFLOW_JOB_MEMORY_MIB} MiB), so AWS ` +
            `Batch can never place it there. Use g6.2xlarge, g5.2xlarge, g6e.xlarge or a larger size.`,
    },
    {
        id: "foundationflow-maxvcpus",
        severity: "error",
        fieldPaths: [`${FOUNDATIONFLOW}.maxVCpus`],
        appliesWhen: (c) => {
            if (!foundationFlowEnabled(c)) return false;
            const value = g(c, `${FOUNDATIONFLOW}.maxVCpus`);
            return (
                value !== undefined &&
                (typeof value !== "number" || !Number.isInteger(value) || value < 1)
            );
        },
        message:
            "useNvidiaFoundationFlow.maxVCpus must be a positive whole number (the default is 32).",
    },
    {
        id: "foundationflow-hf-token",
        severity: "error",
        fieldPaths: [
            `${FOUNDATIONFLOW}.huggingFaceToken`,
            `${FOUNDATIONFLOW}.huggingFaceTokenSecretArn`,
        ],
        appliesWhen: (c) =>
            foundationFlowEnabled(c) &&
            isBlank(g(c, `${FOUNDATIONFLOW}.huggingFaceToken`)) &&
            isBlank(g(c, `${FOUNDATIONFLOW}.huggingFaceTokenSecretArn`)),
        message:
            "useNvidiaFoundationFlow requires a HuggingFace token for model downloads. Set huggingFaceToken (the token value itself) or huggingFaceTokenSecretArn (the ARN of an existing Secrets Manager secret that holds it), not both.",
    },
    {
        id: "foundationflow-hf-token-source-both",
        severity: "error",
        fieldPaths: [
            `${FOUNDATIONFLOW}.huggingFaceToken`,
            `${FOUNDATIONFLOW}.huggingFaceTokenSecretArn`,
        ],
        appliesWhen: (c) =>
            foundationFlowEnabled(c) &&
            !isBlank(g(c, `${FOUNDATIONFLOW}.huggingFaceToken`)) &&
            !isBlank(g(c, `${FOUNDATIONFLOW}.huggingFaceTokenSecretArn`)),
        message:
            "useNvidiaFoundationFlow sets both huggingFaceToken and huggingFaceTokenSecretArn. Set exactly one: the token value itself, or the ARN of an existing Secrets Manager secret that holds it.",
    },
    {
        id: "foundationflow-hf-token-secret-arn-shape",
        severity: "error",
        fieldPaths: [`${FOUNDATIONFLOW}.huggingFaceTokenSecretArn`],
        appliesWhen: (c) => {
            const arn = g(c, `${FOUNDATIONFLOW}.huggingFaceTokenSecretArn`);
            return (
                foundationFlowEnabled(c) &&
                !isBlank(arn) &&
                !(typeof arn === "string" && HF_SECRET_ARN.test(arn.trim()))
            );
        },
        message:
            "useNvidiaFoundationFlow.huggingFaceTokenSecretArn must be the complete ARN of a Secrets Manager secret (arn:<partition>:secretsmanager:<region>:<account>:secret:<name>-<6 characters>).",
    },
    hfTokenLiteralWarnRule("foundationflow", "useNvidiaFoundationFlow"),
    {
        id: "foundationflow-restricted-partition-licence-terms",
        severity: "warning",
        fieldPaths: [`${FOUNDATIONFLOW}.enabled`, "env.region"],
        appliesWhen: (c) => {
            if (!foundationFlowEnabled(c)) return false;
            const partition = partitionForRegionName(g(c, "env.region"));
            return partition === "aws-us-gov" || partition === "aws-eusc";
        },
        message:
            "useNvidiaFoundationFlow is enabled in the AWS GovCloud (US) or AWS European Sovereign Cloud partition. The FoundationFlow checkpoint carries Meta's DINOv3 weights, whose DINOv3 License bars use that is subject to the International Traffic in Arms Regulations (ITAR) and military, warfare, nuclear, espionage or weapons end uses. Confirm that this deployment's workload is outside those terms before you run the pipeline.",
    },

    // ----- NVIDIA Gr00t (config.ts: "Gr00t Fine-Tuning validation") -----
    {
        id: "gr00t-no-model",
        severity: "error",
        fieldPaths: ["app.pipelines.useNvidiaGr00t.enabled"],
        appliesWhen: (c) =>
            g(c, "app.pipelines.useNvidiaGr00t.enabled") &&
            !GR00T_MODEL_KEYS.some((k) =>
                g(c, `app.pipelines.useNvidiaGr00t.modelsFinetune.${k}.enabled`)
            ),
        message:
            "useNvidiaGr00t is enabled but no model types are enabled. " +
            "Enable useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B.",
    },
    {
        id: "gr00t-hf-token",
        severity: "error",
        fieldPaths: [
            "app.pipelines.useNvidiaGr00t.huggingFaceToken",
            "app.pipelines.useNvidiaGr00t.huggingFaceTokenSecretArn",
        ],
        appliesWhen: (c) =>
            g(c, "app.pipelines.useNvidiaGr00t.enabled") &&
            isBlank(g(c, "app.pipelines.useNvidiaGr00t.huggingFaceToken")) &&
            isBlank(g(c, "app.pipelines.useNvidiaGr00t.huggingFaceTokenSecretArn")),
        message:
            "useNvidiaGr00t requires a HuggingFace token for model downloads. Set huggingFaceToken (the token value itself) or huggingFaceTokenSecretArn (the ARN of an existing Secrets Manager secret that holds it), not both.",
    },
    {
        id: "gr00t-hf-token-source-both",
        severity: "error",
        fieldPaths: [
            "app.pipelines.useNvidiaGr00t.huggingFaceToken",
            "app.pipelines.useNvidiaGr00t.huggingFaceTokenSecretArn",
        ],
        appliesWhen: (c) =>
            g(c, "app.pipelines.useNvidiaGr00t.enabled") &&
            !isBlank(g(c, "app.pipelines.useNvidiaGr00t.huggingFaceToken")) &&
            !isBlank(g(c, "app.pipelines.useNvidiaGr00t.huggingFaceTokenSecretArn")),
        message:
            "useNvidiaGr00t sets both huggingFaceToken and huggingFaceTokenSecretArn. Set exactly one: the token value itself, or the ARN of an existing Secrets Manager secret that holds it.",
    },
    {
        id: "gr00t-hf-token-secret-arn-shape",
        severity: "error",
        fieldPaths: ["app.pipelines.useNvidiaGr00t.huggingFaceTokenSecretArn"],
        appliesWhen: (c) => {
            const arn = g(c, "app.pipelines.useNvidiaGr00t.huggingFaceTokenSecretArn");
            return (
                !!g(c, "app.pipelines.useNvidiaGr00t.enabled") &&
                !isBlank(arn) &&
                !(typeof arn === "string" && HF_SECRET_ARN.test(arn.trim()))
            );
        },
        message:
            "useNvidiaGr00t.huggingFaceTokenSecretArn must be the complete ARN of a Secrets Manager secret (arn:<partition>:secretsmanager:<region>:<account>:secret:<name>-<6 characters>).",
    },
    hfTokenLiteralWarnRule("gr00t", "useNvidiaGr00t"),
    ...GR00T_MODEL_KEYS.flatMap((key) => [
        {
            id: `gr00t-instancetypes-${key}`,
            severity: "error" as const,
            fieldPaths: [`app.pipelines.useNvidiaGr00t.modelsFinetune.${key}.instanceTypes`],
            appliesWhen: (c: ConfigShape) =>
                !!g(c, "app.pipelines.useNvidiaGr00t.enabled") &&
                modelInstanceTypesEmpty(c, `app.pipelines.useNvidiaGr00t.modelsFinetune.${key}`),
            message: `useNvidiaGr00t.modelsFinetune.${key}.instanceTypes must be a non-empty array.`,
        },
        {
            id: `gr00t-instancetypes-gpu-memory-${key}`,
            severity: "error" as const,
            fieldPaths: [`app.pipelines.useNvidiaGr00t.modelsFinetune.${key}.instanceTypes`],
            appliesWhen: (c: ConfigShape) =>
                !!g(c, "app.pipelines.useNvidiaGr00t.enabled") &&
                gr00tUnsuitedGpuInstanceTypes(c, key).length > 0,
            message:
                `useNvidiaGr00t.modelsFinetune.${key}.instanceTypes includes an instance type GR00T N1.7 ` +
                `cannot run on (${GR00T_N1_7_UNSUITED_GPU_FAMILIES.join(
                    ", "
                )}). GR00T N1.7 fine-tuning ` +
                "needs one NVIDIA GPU of the Ampere generation or newer with 40 GB of memory or more. " +
                "Use g6e (L40S, 48 GB), p4d or p4de (A100) or p5 (H100) types where the Region offers them.",
        },
    ]),
    {
        id: "gr00t-n1-7-maxvcpus",
        severity: "error",
        fieldPaths: ["app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B.maxVCpus"],
        appliesWhen: (c) => {
            if (!g(c, "app.pipelines.useNvidiaGr00t.enabled")) return false;
            if (!g(c, "app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B.enabled"))
                return false;
            const v = g(c, "app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B.maxVCpus");
            return typeof v !== "number" || !(v > 0);
        },
        message:
            "useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B.maxVCpus must be a number greater than 0.",
    },
    {
        // config.ts GR00T_N1_5_REMOVED_ERROR. Only an N1.5 block whose enabled is exactly true, under an enabled
        // useNvidiaGr00t, fails; getConfig() drops any other N1.5 block, so it passes here too.
        id: "gr00t-n1-5-removed",
        severity: "error",
        // The N1.5 key has no form field; the error shows on the N1.7 switch that replaces it.
        fieldPaths: [
            "app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B.enabled",
            "app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_5_3B.enabled",
        ],
        appliesWhen: (c) =>
            g(c, "app.pipelines.useNvidiaGr00t.enabled") === true &&
            g(c, "app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_5_3B.enabled") === true,
        message:
            "app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_5_3B is enabled, and it is not a supported " +
            "configuration option: VAMS v2.8.0 replaced GR00T N1.5 fine-tuning with GR00T N1.7. Enable " +
            "app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B instead, and set gr00tN1_5_3B.enabled to " +
            "false or remove the block. GR00T N1.7 cannot load a GR00T N1.5 checkpoint, so fine-tune your " +
            "datasets again on N1.7 (see NVIDIA GR00T fine-tuning, Upgrading from GR00T N1.5).",
    },

    // ----- RapidPipeline EKS cluster version (config.ts: "RapidPipeline EKS cluster version") -----
    {
        id: "rapidpipeline-eks-cluster-version",
        severity: "error",
        fieldPaths: ["app.pipelines.useRapidPipeline.useEks.eksClusterVersion"],
        appliesWhen: (c) => {
            if (!g(c, "app.pipelines.useRapidPipeline.useEks.enabled")) return false;
            const v = g(c, "app.pipelines.useRapidPipeline.useEks.eksClusterVersion");
            return typeof v !== "string" || !/^1\.\d{2,}$/.test(v);
        },
        message:
            'useRapidPipeline.useEks.eksClusterVersion must be an Amazon EKS Kubernetes minor version of the form "1.NN" (for example "1.31").',
    },

    // ----- RapidPipeline EKS job timeout
    // (config.ts: "The job timeout sits in the middle of a three-link chain") -----
    //
    // The state machine derives its poll ceiling from this value, the Kubernetes pod's
    // activeDeadlineSeconds is set from it, and the run it allows must fit in the state machine's own
    // timeout, which the registered pipeline's taskTimeout outlasts. An inconsistent value produces a
    // wrong outcome rather than an error: a pod outliving the poll makes the execution report FAILED
    // while it keeps writing output, and a run outliving the state machine is stopped before it
    // reports. The maximum sits below the largest value that fits.
    {
        id: "rapidpipeline-eks-job-timeout",
        severity: "error",
        fieldPaths: ["app.pipelines.useRapidPipeline.useEks.jobTimeout"],
        appliesWhen: (c) => {
            if (!g(c, "app.pipelines.useRapidPipeline.useEks.enabled")) return false;
            const timeout = g(c, "app.pipelines.useRapidPipeline.useEks.jobTimeout");
            return typeof timeout !== "number" || !Number.isInteger(timeout) || timeout <= 0;
        },
        message: "useRapidPipeline.useEks.jobTimeout must be a positive integer number of seconds.",
    },
    {
        id: "rapidpipeline-eks-job-timeout-exceeds-state-machine-timeout",
        severity: "error",
        fieldPaths: ["app.pipelines.useRapidPipeline.useEks.jobTimeout"],
        appliesWhen: (c) => {
            const timeout = rapidPipelineEksJobTimeout(c);
            return (
                timeout !== undefined &&
                rapidPipelineEksWorstCaseRunSeconds(timeout) >
                    RAPID_PIPELINE_EKS_STATE_MACHINE_TIMEOUT_SECONDS
            );
        },
        message:
            `useRapidPipeline.useEks.jobTimeout lets a pipeline run take longer than the ` +
            `${RAPID_PIPELINE_EKS_STATE_MACHINE_TIMEOUT_SECONDS}s timeout of the pipeline's state ` +
            `machine, which would stop the run before it reports its outcome to the parent workflow. ` +
            `Lower jobTimeout to at most ${RAPID_PIPELINE_EKS_MAX_JOB_TIMEOUT_SECONDS}.`,
    },
    {
        id: "rapidpipeline-eks-job-timeout-exceeds-maximum",
        severity: "error",
        fieldPaths: ["app.pipelines.useRapidPipeline.useEks.jobTimeout"],
        appliesWhen: (c) => {
            const timeout = rapidPipelineEksJobTimeout(c);
            return timeout !== undefined && timeout > RAPID_PIPELINE_EKS_MAX_JOB_TIMEOUT_SECONDS;
        },
        message:
            `useRapidPipeline.useEks.jobTimeout exceeds the ` +
            `${RAPID_PIPELINE_EKS_MAX_JOB_TIMEOUT_SECONDS}s maximum job runtime. Lower jobTimeout ` +
            `to at most ${RAPID_PIPELINE_EKS_MAX_JOB_TIMEOUT_SECONDS}.`,
    },

    // ----- 3D preview thumbnail compute tiers
    // (config.ts: "3D preview thumbnail compute tiers. Each tier's vCPU and memory are the resource
    // overrides") -----
    //
    // AWS Batch checks a tier's vCPU/memory override against the Fargate task sizes only when a job is
    // submitted, so an unsupported large-tier pair deploys and then fails every run routed to it. An
    // absent value takes the getConfig() default, which is valid.
    ...(["standard", "large"] as const).map(
        (tier): Rule => ({
            id: `preview3dthumbnail-${tier}-tier-fargate-size`,
            severity: "error",
            fieldPaths: [
                `app.pipelines.usePreview3dThumbnail.computeTiers.${tier}.vcpu`,
                `app.pipelines.usePreview3dThumbnail.computeTiers.${tier}.memoryGiB`,
            ],
            appliesWhen: (c) => {
                if (!containerDeploys(c)) return false;
                const base = `app.pipelines.usePreview3dThumbnail.computeTiers.${tier}`;
                const vcpu = g(c, `${base}.vcpu`);
                const memoryGiB = g(c, `${base}.memoryGiB`);
                return !isFargateCpuMemory(
                    vcpu === undefined
                        ? PREVIEW_3D_THUMBNAIL_DEFAULT_COMPUTE_TIERS[tier].vcpu
                        : vcpu,
                    memoryGiB === undefined
                        ? PREVIEW_3D_THUMBNAIL_DEFAULT_COMPUTE_TIERS[tier].memoryGiB
                        : memoryGiB
                );
            },
            message:
                `usePreview3dThumbnail.computeTiers.${tier} is not an AWS Fargate task size: vcpu ` +
                `must be 0.25, 0.5, 1, 2, 4, 8 or 16 with a memoryGiB that vCPU supports (4 vCPU: ` +
                `8–30 GiB in 1 GiB steps; 8 vCPU: 16–60 GiB in 4 GiB steps; 16 vCPU: 32–120 GiB in ` +
                `8 GiB steps).`,
        })
    ),
    {
        id: "preview3dthumbnail-large-tier-threshold",
        severity: "error",
        fieldPaths: ["app.pipelines.usePreview3dThumbnail.largeTierThresholdGiB"],
        appliesWhen: (c) => {
            if (!containerDeploys(c)) return false;
            const threshold = g(c, "app.pipelines.usePreview3dThumbnail.largeTierThresholdGiB");
            if (isAbsent(threshold)) return false;
            return typeof threshold !== "number" || !Number.isFinite(threshold) || threshold <= 0;
        },
        message: "usePreview3dThumbnail.largeTierThresholdGiB must be a positive number of GiB.",
    },

    // Launch limits of the shipped workflows (config.ts normalizeLaunchRate): a whole number from 0 to 6000.
    ...(
        [
            "app.pipelines.usePreview3dThumbnail.launchRate",
            "app.pipelines.useMediaPreviews.launchRate",
            "app.pipelines.useSystemGenAiMetadata.launchRate",
        ] as const
    ).flatMap((block) =>
        (["perAssetPerMinute", "perWorkflowPerMinute"] as const).map(
            (field): Rule => ({
                id: `launch-rate-${block.split(".")[2]}-${field}`,
                severity: "error",
                fieldPaths: [`${block}.${field}`],
                appliesWhen: (c) => {
                    const value = g(c, `${block}.${field}`);
                    if (isAbsent(value)) return false;
                    return (
                        typeof value !== "number" ||
                        !Number.isInteger(value) ||
                        value < 0 ||
                        value > 6000
                    );
                },
                message: `${block.replace(
                    "app.",
                    ""
                )}.${field} must be a whole number from 0 (unlimited) to 6000.`,
            })
        )
    ),

    // ----- Media previews
    // (config.ts: "Media previews (images, TGA/TIFF and video) share the 3D preview thumbnail container") -----
    {
        id: "media-previews-renamed",
        severity: "error",
        fieldPaths: ["app.pipelines.usePreview3dThumbnail.mediaPreviews"],
        appliesWhen: (c) => g(c, "app.pipelines.usePreview3dThumbnail.mediaPreviews") !== undefined,
        message:
            "usePreview3dThumbnail.mediaPreviews has been renamed to pipelines.useMediaPreviews " +
            "(a sibling of usePreview3dThumbnail with the same keys). Move the block and delete the old key.",
    },
    ...(
        [
            "enabled",
            "autoRegisterAutoTriggerOnFileUpload",
            "downscaleSelfPreviewableImages",
        ] as const
    ).map(
        (key): Rule => ({
            id: `media-previews-${key}-boolean`,
            severity: "error",
            fieldPaths: [`app.pipelines.useMediaPreviews.${key}`],
            appliesWhen: (c) => {
                const value = g(c, `app.pipelines.useMediaPreviews.${key}`);
                return !isAbsent(value) && typeof value !== "boolean";
            },
            message: `useMediaPreviews.${key} must be true or false.`,
        })
    ),
    ...(["autoRegisterAutoTriggerOnFileUpload", "downscaleSelfPreviewableImages"] as const).map(
        (key): Rule => ({
            id: `media-previews-${key}-needs-media`,
            severity: "error",
            fieldPaths: [
                `app.pipelines.useMediaPreviews.${key}`,
                "app.pipelines.useMediaPreviews.enabled",
            ],
            appliesWhen: (c) =>
                g(c, `app.pipelines.useMediaPreviews.${key}`) === true &&
                g(c, "app.pipelines.useMediaPreviews.enabled") !== true,
            message:
                `useMediaPreviews.${key} requires useMediaPreviews.enabled to be true. Enable ` +
                `media previews, or set ${key} to false.`,
        })
    ),

    // ----- NVIDIA Cosmos 3
    // (config.ts: the `useNvidiaCosmos3.enabled` block, "Enable at least one model in
    // useNvidiaCosmos3.modelsOmni.") -----
    {
        id: "cosmos3-no-model",
        severity: "error",
        fieldPaths: ["app.pipelines.useNvidiaCosmos3.enabled"],
        appliesWhen: (c) =>
            g(c, "app.pipelines.useNvidiaCosmos3.enabled") && !anyCosmos3ModelEnabled(c),
        message:
            "useNvidiaCosmos3 is enabled but no model is enabled. Enable at least one model in modelsOmni.",
    },
    {
        id: "cosmos3-hf-token",
        severity: "error",
        fieldPaths: [
            "app.pipelines.useNvidiaCosmos3.huggingFaceToken",
            "app.pipelines.useNvidiaCosmos3.huggingFaceTokenSecretArn",
        ],
        appliesWhen: (c) =>
            g(c, "app.pipelines.useNvidiaCosmos3.enabled") &&
            isBlank(g(c, "app.pipelines.useNvidiaCosmos3.huggingFaceToken")) &&
            isBlank(g(c, "app.pipelines.useNvidiaCosmos3.huggingFaceTokenSecretArn")),
        message:
            "useNvidiaCosmos3 requires a HuggingFace token for model downloads. Set huggingFaceToken (the token value itself) or huggingFaceTokenSecretArn (the ARN of an existing Secrets Manager secret that holds it), not both.",
    },
    {
        id: "cosmos3-hf-token-source-both",
        severity: "error",
        fieldPaths: [
            "app.pipelines.useNvidiaCosmos3.huggingFaceToken",
            "app.pipelines.useNvidiaCosmos3.huggingFaceTokenSecretArn",
        ],
        appliesWhen: (c) =>
            g(c, "app.pipelines.useNvidiaCosmos3.enabled") &&
            !isBlank(g(c, "app.pipelines.useNvidiaCosmos3.huggingFaceToken")) &&
            !isBlank(g(c, "app.pipelines.useNvidiaCosmos3.huggingFaceTokenSecretArn")),
        message:
            "useNvidiaCosmos3 sets both huggingFaceToken and huggingFaceTokenSecretArn. Set exactly one: the token value itself, or the ARN of an existing Secrets Manager secret that holds it.",
    },
    {
        id: "cosmos3-hf-token-secret-arn-shape",
        severity: "error",
        fieldPaths: ["app.pipelines.useNvidiaCosmos3.huggingFaceTokenSecretArn"],
        appliesWhen: (c) => {
            const arn = g(c, "app.pipelines.useNvidiaCosmos3.huggingFaceTokenSecretArn");
            return (
                !!g(c, "app.pipelines.useNvidiaCosmos3.enabled") &&
                !isBlank(arn) &&
                !(typeof arn === "string" && HF_SECRET_ARN.test(arn.trim()))
            );
        },
        message:
            "useNvidiaCosmos3.huggingFaceTokenSecretArn must be the complete ARN of a Secrets Manager secret (arn:<partition>:secretsmanager:<region>:<account>:secret:<name>-<6 characters>).",
    },
    hfTokenLiteralWarnRule("cosmos3", "useNvidiaCosmos3"),
    {
        id: "cosmos3-nano16b-instancetypes",
        severity: "error",
        fieldPaths: ["app.pipelines.useNvidiaCosmos3.modelsOmni.nano16B.instanceTypes"],
        appliesWhen: (c) =>
            g(c, "app.pipelines.useNvidiaCosmos3.enabled") &&
            modelInstanceTypesEmpty(c, "app.pipelines.useNvidiaCosmos3.modelsOmni.nano16B"),
        message: "useNvidiaCosmos3.modelsOmni.nano16B.instanceTypes must be a non-empty array.",
    },
    {
        id: "cosmos3-super64b-instancetypes",
        severity: "error",
        fieldPaths: ["app.pipelines.useNvidiaCosmos3.modelsOmni.super64B.instanceTypes"],
        appliesWhen: (c) =>
            g(c, "app.pipelines.useNvidiaCosmos3.enabled") &&
            modelInstanceTypesEmpty(c, "app.pipelines.useNvidiaCosmos3.modelsOmni.super64B"),
        message: "useNvidiaCosmos3.modelsOmni.super64B.instanceTypes must be a non-empty array.",
    },
    {
        id: "cosmos3-supertext2image64b-instancetypes",
        severity: "error",
        fieldPaths: ["app.pipelines.useNvidiaCosmos3.modelsOmni.superText2Image64B.instanceTypes"],
        appliesWhen: (c) =>
            g(c, "app.pipelines.useNvidiaCosmos3.enabled") &&
            modelInstanceTypesEmpty(
                c,
                "app.pipelines.useNvidiaCosmos3.modelsOmni.superText2Image64B"
            ),
        message:
            "useNvidiaCosmos3.modelsOmni.superText2Image64B.instanceTypes must be a non-empty array.",
    },
    {
        id: "cosmos3-superimage2video64b-instancetypes",
        severity: "error",
        fieldPaths: ["app.pipelines.useNvidiaCosmos3.modelsOmni.superImage2Video64B.instanceTypes"],
        appliesWhen: (c) =>
            g(c, "app.pipelines.useNvidiaCosmos3.enabled") &&
            modelInstanceTypesEmpty(
                c,
                "app.pipelines.useNvidiaCosmos3.modelsOmni.superImage2Video64B"
            ),
        message:
            "useNvidiaCosmos3.modelsOmni.superImage2Video64B.instanceTypes must be a non-empty array.",
    },
    ...["edge4B", "edgeReason4B", "nanoReason16B"].map(
        (model): Rule => ({
            id: `cosmos3-${model.toLowerCase()}-instancetypes`,
            severity: "error",
            fieldPaths: [`app.pipelines.useNvidiaCosmos3.modelsOmni.${model}.instanceTypes`],
            appliesWhen: (c) =>
                g(c, "app.pipelines.useNvidiaCosmos3.enabled") &&
                modelInstanceTypesEmpty(c, `app.pipelines.useNvidiaCosmos3.modelsOmni.${model}`),
            message: `useNvidiaCosmos3.modelsOmni.${model}.instanceTypes must be a non-empty array.`,
        })
    ),
    // ----- NVIDIA Cosmos 3 Edge and Nano shared compute environments (config.ts: "The Edge keys
    // share one compute environment, and so do nano16B and nanoReason16B") -----
    ...COSMOS3_SHARED_POOLS.map(
        ({ tier, models }): Rule => ({
            id: `cosmos3-${tier.toLowerCase()}-instancetypes-disjoint`,
            severity: "error",
            fieldPaths: models.map(
                (model) => `app.pipelines.useNvidiaCosmos3.modelsOmni.${model}.instanceTypes`
            ),
            appliesWhen: (c) => {
                if (!g(c, "app.pipelines.useNvidiaCosmos3.enabled")) return false;
                const lists = models
                    .filter((model) =>
                        g(c, `app.pipelines.useNvidiaCosmos3.modelsOmni.${model}.enabled`)
                    )
                    .map(
                        // The lists as their compute environment gets them, as for the Super variants.
                        (model) =>
                            deployedGpuList(
                                c,
                                g(
                                    c,
                                    `app.pipelines.useNvidiaCosmos3.modelsOmni.${model}.instanceTypes`
                                )
                            ) as string[] | undefined
                    );
                return lists.length > 1 && intersectInstanceTypes(lists).length === 0;
            },
            message: `The enabled useNvidiaCosmos3.modelsOmni ${tier} keys (${models.join(
                ", "
            )}) share one AWS Batch compute environment, and their instanceTypes have no type in common (in a commercial Region, after leaving out the types the Region does not offer). Give them at least one instance type in common.`,
        })
    ),
    {
        id: "cosmos3-edge-instancetypes-size",
        severity: "error",
        fieldPaths: COSMOS3_EDGE_MODELS.map(
            (model) => `app.pipelines.useNvidiaCosmos3.modelsOmni.${model}.instanceTypes`
        ),
        appliesWhen: (c) =>
            g(c, "app.pipelines.useNvidiaCosmos3.enabled") &&
            COSMOS3_EDGE_MODELS.some(
                (model) =>
                    g(c, `app.pipelines.useNvidiaCosmos3.modelsOmni.${model}.enabled`) &&
                    undersizedEdgeInstanceTypes(
                        c,
                        `app.pipelines.useNvidiaCosmos3.modelsOmni.${model}.instanceTypes`
                    ).length > 0
            ),
        message:
            `A useNvidiaCosmos3 Edge key's instanceTypes includes a type too small for the Edge job ` +
            `(${COSMOS3_EDGE_JOB_VCPUS} vCPUs and ${COSMOS3_EDGE_JOB_MEMORY_MIB} MiB), so AWS Batch can ` +
            `never place it there. Use g6e.2xlarge, g5.4xlarge or a larger size.`,
    },
    ...[
        { model: "nanoReason16B", gpus: COSMOS3_NANO_GPU_COUNT },
        { model: "edge4B", gpus: COSMOS3_EDGE_GPU_COUNT },
        { model: "edgeReason4B", gpus: COSMOS3_EDGE_GPU_COUNT },
    ].flatMap(({ model, gpus }): Rule[] => [
        {
            id: `cosmos3-${model.toLowerCase()}-instancetypes-gpu-count`,
            severity: "error",
            fieldPaths: [`app.pipelines.useNvidiaCosmos3.modelsOmni.${model}.instanceTypes`],
            appliesWhen: (c) =>
                g(c, "app.pipelines.useNvidiaCosmos3.enabled") &&
                g(c, `app.pipelines.useNvidiaCosmos3.modelsOmni.${model}.enabled`) &&
                underGpuInstanceTypes(
                    c,
                    `app.pipelines.useNvidiaCosmos3.modelsOmni.${model}.instanceTypes`,
                    gpus
                ).length > 0,
            message:
                `useNvidiaCosmos3.modelsOmni.${model}.instanceTypes includes an instance type with ` +
                `fewer than ${gpus} GPU(s). Its jobs reserve ${gpus}, so AWS Batch can never place them ` +
                `on it and they stay RUNNABLE without reporting an error.`,
        },
        {
            id: `cosmos3-${model.toLowerCase()}-instancetypes-gpu-unverified`,
            severity: "warning",
            fieldPaths: [`app.pipelines.useNvidiaCosmos3.modelsOmni.${model}.instanceTypes`],
            appliesWhen: (c) =>
                g(c, "app.pipelines.useNvidiaCosmos3.enabled") &&
                g(c, `app.pipelines.useNvidiaCosmos3.modelsOmni.${model}.enabled`) &&
                unverifiedGpuInstanceTypes(
                    c,
                    `app.pipelines.useNvidiaCosmos3.modelsOmni.${model}.instanceTypes`
                ).length > 0,
            message:
                `useNvidiaCosmos3.modelsOmni.${model}.instanceTypes includes an instance type whose GPU ` +
                `count cannot be verified here. Its jobs reserve ${gpus} GPU(s); confirm the type ` +
                `carries at least that many.`,
        },
    ]),
    // ----- Cosmos 2.x deprecation (config.ts: COSMOS2_DEPRECATED_MODEL_KEYS) -----
    ...COSMOS2_DEPRECATED_MODEL_KEYS.map(
        ({ key, replacement }): Rule => ({
            id: `cosmos2-deprecated-${key.split(".").pop()!.toLowerCase()}`,
            severity: "warning",
            fieldPaths: [`app.pipelines.useNvidiaCosmos.${key}.enabled`],
            appliesWhen: (c) => cosmos2DeprecatedKeyDeployed(c, key),
            message:
                `app.pipelines.useNvidiaCosmos.${key} is deprecated in v2.8.0 and is planned for removal ` +
                `in v2.9.0: NVIDIA no longer actively develops the Cosmos 2.5 and Reason 2 models and ` +
                `points users to Cosmos 3. It still deploys and runs. Replace it with ${replacement}; ` +
                `the NVIDIA Cosmos migration page of the documentation lists what changes.`,
        })
    ),

    // ----- Image to 3D (config.ts: "Image to 3D validation") -----
    {
        id: "imageto3d-no-model",
        severity: "error",
        fieldPaths: ["app.pipelines.useImageTo3d.enabled"],
        appliesWhen: (c) =>
            g(c, "app.pipelines.useImageTo3d.enabled") && !anyImageTo3dModelEnabled(c),
        message:
            "useImageTo3d is enabled but no models are enabled. Enable at least one model in useImageTo3d.models.",
    },
    {
        id: "imageto3d-hf-token",
        severity: "error",
        fieldPaths: [
            "app.pipelines.useImageTo3d.huggingFaceToken",
            "app.pipelines.useImageTo3d.huggingFaceTokenSecretArn",
        ],
        appliesWhen: (c) =>
            g(c, "app.pipelines.useImageTo3d.enabled") &&
            imageTo3dNeedsToken(c) &&
            isBlank(g(c, "app.pipelines.useImageTo3d.huggingFaceToken")) &&
            isBlank(g(c, "app.pipelines.useImageTo3d.huggingFaceTokenSecretArn")),
        message:
            "useImageTo3d requires a HuggingFace token for model downloads. Set huggingFaceToken (the token value itself) or huggingFaceTokenSecretArn (the ARN of an existing Secrets Manager secret that holds it), not both.",
    },
    {
        id: "imageto3d-hf-token-source-both",
        severity: "error",
        fieldPaths: [
            "app.pipelines.useImageTo3d.huggingFaceToken",
            "app.pipelines.useImageTo3d.huggingFaceTokenSecretArn",
        ],
        appliesWhen: (c) =>
            g(c, "app.pipelines.useImageTo3d.enabled") &&
            !isBlank(g(c, "app.pipelines.useImageTo3d.huggingFaceToken")) &&
            !isBlank(g(c, "app.pipelines.useImageTo3d.huggingFaceTokenSecretArn")),
        message:
            "useImageTo3d sets both huggingFaceToken and huggingFaceTokenSecretArn. Set exactly one: the token value itself, or the ARN of an existing Secrets Manager secret that holds it.",
    },
    {
        id: "imageto3d-hf-token-secret-arn-shape",
        severity: "error",
        fieldPaths: ["app.pipelines.useImageTo3d.huggingFaceTokenSecretArn"],
        appliesWhen: (c) => {
            const arn = g(c, "app.pipelines.useImageTo3d.huggingFaceTokenSecretArn");
            return (
                !!g(c, "app.pipelines.useImageTo3d.enabled") &&
                !isBlank(arn) &&
                !(typeof arn === "string" && HF_SECRET_ARN.test(arn.trim()))
            );
        },
        message:
            "useImageTo3d.huggingFaceTokenSecretArn must be the complete ARN of a Secrets Manager secret (arn:<partition>:secretsmanager:<region>:<account>:secret:<name>-<6 characters>).",
    },
    hfTokenLiteralWarnRule("imageto3d", "useImageTo3d"),
    {
        id: "imageto3d-instancetypes",
        severity: "error",
        fieldPaths: ["app.pipelines.useImageTo3d.instanceTypes"],
        appliesWhen: (c) => {
            if (!g(c, "app.pipelines.useImageTo3d.enabled")) return false;
            const types = g(c, "app.pipelines.useImageTo3d.instanceTypes");
            return !Array.isArray(types) || types.length === 0;
        },
        message: "useImageTo3d.instanceTypes must be a non-empty array.",
    },
    {
        id: "imageto3d-model-cache-generation",
        severity: "error",
        fieldPaths: ["app.pipelines.useImageTo3d.modelCacheGeneration"],
        appliesWhen: (c) => {
            if (!g(c, "app.pipelines.useImageTo3d.enabled")) return false;
            const generation = g(c, "app.pipelines.useImageTo3d.modelCacheGeneration");
            return !Number.isSafeInteger(generation) || generation < 0;
        },
        message:
            "useImageTo3d.modelCacheGeneration must be a whole number of 0 or more. Raise it by one to start every model on an empty weight cache.",
    },
    {
        id: "imageto3d-blenderagent-model-id",
        severity: "error",
        fieldPaths: ["app.pipelines.useImageTo3d.models.blenderagent.bedrockModelId"],
        appliesWhen: (c) =>
            !!g(c, "app.pipelines.useImageTo3d.enabled") &&
            !!g(c, "app.pipelines.useImageTo3d.models.blenderagent.enabled") &&
            isBlank(g(c, "app.pipelines.useImageTo3d.models.blenderagent.bedrockModelId")),
        message:
            "useImageTo3d.models.blenderagent.bedrockModelId must be set when the Blender agent is enabled. Foundation model availability differs by partition and account; the restricted-partition presets leave it empty.",
    },
    ...bedrockProfilePrefixRules(
        "imageto3d-blenderagent-model-id",
        "useImageTo3d.models.blenderagent.bedrockModelId",
        "app.pipelines.useImageTo3d.models.blenderagent.bedrockModelId",
        (c) =>
            !!g(c, "app.pipelines.useImageTo3d.enabled") &&
            !!g(c, "app.pipelines.useImageTo3d.models.blenderagent.enabled")
    ),
    {
        id: "imageto3d-blenderagent-image-editing-region",
        severity: "error",
        fieldPaths: [
            "app.pipelines.useImageTo3d.models.blenderagent.useStabilityImageEditing",
            "env.region",
        ],
        appliesWhen: (c) => {
            if (!g(c, "app.pipelines.useImageTo3d.enabled")) return false;
            if (!g(c, "app.pipelines.useImageTo3d.models.blenderagent.enabled")) return false;
            if (!g(c, "app.pipelines.useImageTo3d.models.blenderagent.useStabilityImageEditing"))
                return false;
            const region = g(c, "env.region");
            // An unset region is checked at deploy time, once it is known.
            if (isUnset(region) || typeof region !== "string") return false;
            return !(isCommercialPartition(c) && region.startsWith("us-"));
        },
        message:
            "useImageTo3d.models.blenderagent.useStabilityImageEditing can be enabled only in the commercial partition's US Regions, where the Stability AI us. inference profiles exist. Set it to false; the agent then textures from the photographs alone.",
    },
    {
        id: "imageto3d-hunyuan3d-territory",
        severity: "error",
        fieldPaths: ["app.pipelines.useImageTo3d.models.hunyuan3d.enabled", "env.region"],
        appliesWhen: (c) => {
            if (!g(c, "app.pipelines.useImageTo3d.enabled")) return false;
            if (!g(c, "app.pipelines.useImageTo3d.models.hunyuan3d.enabled")) return false;
            const region = String(g(c, "env.region") ?? "");
            // eu-central-2 is Zurich, which is in neither the European Union nor the United Kingdom.
            if (region === "eu-central-2") return false;
            return (
                region.startsWith("eu-") ||
                region.startsWith("eusc-") ||
                region === "ap-northeast-2"
            );
        },
        message:
            "useImageTo3d.models.hunyuan3d cannot be enabled in this region. The Tencent Hunyuan 3D 2.0 Community License Agreement grants no licence in the European Union, the United Kingdom or South Korea.",
    },

    // ----- NVIDIA Cosmos 3 instance-type GPU capacity
    // (config.ts: "Every tier's instance types must be able to hold the GPUs its jobs reserve.",
    // validateInstanceTypeGpuCount) -----
    //
    // Mirrors both halves of that helper: a KNOWN instance type with too few GPUs is an error, and one
    // absent from the table is a warning rather than an error, so a newly released accelerated family
    // is not blocked by a stale table.
    {
        id: "cosmos3-nano16b-instancetypes-gpu-count",
        severity: "error",
        fieldPaths: ["app.pipelines.useNvidiaCosmos3.modelsOmni.nano16B.instanceTypes"],
        appliesWhen: (c) =>
            g(c, "app.pipelines.useNvidiaCosmos3.enabled") &&
            g(c, "app.pipelines.useNvidiaCosmos3.modelsOmni.nano16B.enabled") &&
            underGpuInstanceTypes(
                c,
                "app.pipelines.useNvidiaCosmos3.modelsOmni.nano16B.instanceTypes",
                COSMOS3_NANO_GPU_COUNT
            ).length > 0,
        message:
            `useNvidiaCosmos3.modelsOmni.nano16B.instanceTypes includes an instance type with fewer ` +
            `than ${COSMOS3_NANO_GPU_COUNT} GPUs. Nano jobs reserve ${COSMOS3_NANO_GPU_COUNT}, so ` +
            `AWS Batch can never place them on it and they stay RUNNABLE without reporting an error. ` +
            `Use g6e.12xlarge or larger.`,
    },
    {
        id: "cosmos3-nano16b-instancetypes-gpu-unverified",
        severity: "warning",
        fieldPaths: ["app.pipelines.useNvidiaCosmos3.modelsOmni.nano16B.instanceTypes"],
        appliesWhen: (c) =>
            g(c, "app.pipelines.useNvidiaCosmos3.enabled") &&
            g(c, "app.pipelines.useNvidiaCosmos3.modelsOmni.nano16B.enabled") &&
            unverifiedGpuInstanceTypes(
                c,
                "app.pipelines.useNvidiaCosmos3.modelsOmni.nano16B.instanceTypes"
            ).length > 0,
        message:
            `useNvidiaCosmos3.modelsOmni.nano16B.instanceTypes includes an instance type whose GPU ` +
            `count cannot be verified here. Nano jobs reserve ${COSMOS3_NANO_GPU_COUNT} GPUs; ` +
            `confirm the type carries at least that many.`,
    },
    {
        id: "cosmos3-super-instancetypes-gpu-count",
        severity: "error",
        fieldPaths: COSMOS3_SUPER_MODELS.map(
            (model) => `app.pipelines.useNvidiaCosmos3.modelsOmni.${model}.instanceTypes`
        ),
        appliesWhen: (c) =>
            g(c, "app.pipelines.useNvidiaCosmos3.enabled") &&
            COSMOS3_SUPER_MODELS.some(
                (model) =>
                    g(c, `app.pipelines.useNvidiaCosmos3.modelsOmni.${model}.enabled`) &&
                    underGpuInstanceTypes(
                        c,
                        `app.pipelines.useNvidiaCosmos3.modelsOmni.${model}.instanceTypes`,
                        COSMOS3_SUPER_GPU_COUNT
                    ).length > 0
            ),
        message:
            `A useNvidiaCosmos3 Super tier's instanceTypes includes an instance type with fewer than ` +
            `${COSMOS3_SUPER_GPU_COUNT} GPUs. Super jobs reserve ${COSMOS3_SUPER_GPU_COUNT}, so AWS ` +
            `Batch can never place them on it and they stay RUNNABLE without reporting an error.`,
    },
    {
        id: "cosmos3-super-instancetypes-gpu-unverified",
        severity: "warning",
        fieldPaths: COSMOS3_SUPER_MODELS.map(
            (model) => `app.pipelines.useNvidiaCosmos3.modelsOmni.${model}.instanceTypes`
        ),
        appliesWhen: (c) =>
            g(c, "app.pipelines.useNvidiaCosmos3.enabled") &&
            COSMOS3_SUPER_MODELS.some(
                (model) =>
                    g(c, `app.pipelines.useNvidiaCosmos3.modelsOmni.${model}.enabled`) &&
                    unverifiedGpuInstanceTypes(
                        c,
                        `app.pipelines.useNvidiaCosmos3.modelsOmni.${model}.instanceTypes`
                    ).length > 0
            ),
        message:
            `A useNvidiaCosmos3 Super tier's instanceTypes includes an instance type whose GPU count ` +
            `cannot be verified here. Super jobs reserve ${COSMOS3_SUPER_GPU_COUNT} GPUs; confirm the ` +
            `type carries at least that many.`,
    },

    // ----- NVIDIA Cosmos 3 shared Super compute environment
    // (config.ts: "the enabled useNvidiaCosmos3.modelsOmni Super variants share one") -----
    //
    // The enabled Super variants share ONE compute environment, so its instance pool is the
    // intersection of their lists. Disjoint lists leave no type any variant permits, rendering a
    // compute environment that can launch nothing while its jobs sit RUNNABLE forever without an
    // error — and the symptom gives no hint that two unrelated config blocks are what disagree.
    {
        id: "cosmos3-super-instancetypes-disjoint",
        severity: "error",
        fieldPaths: COSMOS3_SUPER_MODELS.map(
            (model) => `app.pipelines.useNvidiaCosmos3.modelsOmni.${model}.instanceTypes`
        ),
        appliesWhen: (c) => {
            if (!g(c, "app.pipelines.useNvidiaCosmos3.enabled")) return false;
            const enabled = enabledSuperInstanceTypeLists(c);
            if (enabled.length < 2) return false;
            return intersectInstanceTypes(enabled.map(([, list]) => list)).length === 0;
        },
        message:
            "The enabled useNvidiaCosmos3.modelsOmni Super variants share one AWS Batch compute environment, and their instanceTypes have no type in common (in a commercial Region, after leaving out the types the Region does not offer). Give them at least one instance type in common, or enable only one Super variant per deployment.",
    },

    // ----- Asset buckets
    // (config.ts: "If we aren't creating a new bucket and aren't adding any external asset
    // buckets throw an error", "Validate external asset bucket entries", "Validate the default
    // asset bucket") -----
    {
        id: "assetbucket-sync-db",
        severity: "error",
        fieldPaths: ["app.assetBuckets.defaultNewBucketSyncDatabaseId"],
        appliesWhen: (c) =>
            g(c, "app.assetBuckets.createNewBucket") &&
            isUnset(g(c, "app.assetBuckets.defaultNewBucketSyncDatabaseId")),
        message:
            "Must define app.assetBuckets.defaultNewBucketSyncDatabaseId when createNewBucket is true.",
    },
    {
        id: "assetbucket-none",
        severity: "error",
        fieldPaths: ["app.assetBuckets.createNewBucket", "app.assetBuckets.externalAssetBuckets"],
        appliesWhen: (c) =>
            !g(c, "app.assetBuckets.createNewBucket") &&
            !g(c, "app.assetBuckets.externalAssetBuckets"),
        message:
            "Must define a new asset bucket and/or at least one app.assetBuckets.externalAssetBuckets.",
    },
    {
        id: "assetbucket-default-too-many",
        severity: "error",
        fieldPaths: ["app.assetBuckets.externalAssetBuckets"],
        appliesWhen: (c) =>
            ((g(c, "app.assetBuckets.externalAssetBuckets") || []) as any[]).filter(
                (b) => b && b.isDefault
            ).length > 1,
        message: "At most one app.assetBuckets.externalAssetBuckets entry may set isDefault=true.",
    },
    {
        id: "assetbucket-default-required",
        severity: "error",
        fieldPaths: ["app.assetBuckets.externalAssetBuckets", "app.assetBuckets.createNewBucket"],
        appliesWhen: (c) =>
            !g(c, "app.assetBuckets.createNewBucket") &&
            ((g(c, "app.assetBuckets.externalAssetBuckets") || []) as any[]).filter(
                (b) => b && b.isDefault
            ).length === 0,
        message:
            "Exactly one app.assetBuckets.externalAssetBuckets entry must set isDefault=true when createNewBucket is false.",
    },

    // ----- External asset bucket entries (config.ts validateExternalAssetBuckets) -----
    // config.ts: "is not a valid AWS Region name". A bucket in another Region of the deployment's
    // partition is supported (its notification topics are created there by a per-Region stack); a
    // malformed value would otherwise surface only when that stack's environment fails to resolve.
    {
        id: "externalbucket-region-format",
        severity: "error",
        fieldPaths: ["app.assetBuckets.externalAssetBuckets"],
        appliesWhen: (c) =>
            externalBuckets(c).some(
                (b) =>
                    !isUnset(b.bucketRegion) &&
                    !AWS_REGION_NAME_PATTERN.test(String(b.bucketRegion))
            ),
        message:
            "An app.assetBuckets.externalAssetBuckets bucketRegion is not a valid AWS Region name (for example 'us-east-1').",
    },
    // config.ts: "bucketRegion ... is in partition ... which does not match the deployment partition".
    // Silent when the deployment Region is unset, because the partition is then unknowable here.
    {
        id: "externalbucket-region-partition-matches-deployment",
        severity: "error",
        fieldPaths: ["app.assetBuckets.externalAssetBuckets", "env.region"],
        appliesWhen: (c) => {
            const partition = partitionForRegionName(g(c, "env.region"));
            if (!partition) return false;
            return externalBuckets(c).some((b) => {
                if (isUnset(b.bucketRegion)) return false;
                const bucketPartition = partitionForRegionName(b.bucketRegion);
                return !!bucketPartition && bucketPartition !== partition;
            });
        },
        message:
            "Every app.assetBuckets.externalAssetBuckets bucketRegion must be in the same AWS partition as the deployment Region. Cross-Region buckets must be in the deployment's partition.",
    },
    // config.ts: "is marked isDefault but is in ... while the deployment is in ... The default asset
    // bucket (pipeline template data and run I/O) must be in the deployment Region."
    {
        id: "external-bucket-default-must-be-deployment-region",
        severity: "error",
        fieldPaths: ["app.assetBuckets.externalAssetBuckets", "env.region"],
        appliesWhen: (c) => {
            const region = g(c, "env.region");
            if (isUnset(region)) return false;
            return externalBuckets(c).some(
                (b) => !!b.isDefault && !isUnset(b.bucketRegion) && b.bucketRegion !== region
            );
        },
        message:
            "The app.assetBuckets.externalAssetBuckets entry marked isDefault must be in the deployment Region (env.region). The default asset bucket holds pipeline template data and run I/O, which the deployment reads and writes from its own Region.",
    },
    // config.ts: "app.useGlobalVpc.addCrossRegionS3Endpoints is true, but cross-Region AWS PrivateLink to
    // Amazon S3 is available in the commercial partition only". Keyed on the resolved partition, not
    // app.govCloud.enabled.
    {
        id: "cross-region-s3-endpoints-commercial-only",
        severity: "error",
        fieldPaths: [
            "app.useGlobalVpc.addCrossRegionS3Endpoints",
            "app.assetBuckets.externalAssetBuckets",
            "env.region",
        ],
        appliesWhen: (c) =>
            !isCommercialPartition(c) &&
            !isUnset(g(c, "env.region")) &&
            crossRegionExternalBuckets(c).length > 0 &&
            g(c, "app.useGlobalVpc.addCrossRegionS3Endpoints") !== false,
        message:
            "app.useGlobalVpc.addCrossRegionS3Endpoints is true, but cross-Region AWS PrivateLink to Amazon S3 is available in the commercial partition only, and an external asset bucket is configured outside the deployment Region. Set app.useGlobalVpc.addCrossRegionS3Endpoints to false and provide your own network path from the VPC to Amazon S3 in the bucket's Region.",
    },
    // config.ts: "... app.useGlobalVpc.addCrossRegionS3Endpoints is false, but external asset
    // buckets are configured in ..." (console.warn). Fires for useForAllLambdas and for the search
    // and indexer Lambdas that searchPlacement.ts places in the VPC (provisioned OpenSearch, or a
    // private Serverless collection).
    {
        id: "cross-region-bucket-isolated-lambdas-no-endpoint",
        severity: "warning",
        fieldPaths: [
            "app.assetBuckets.runtimeRegistration.regions",
            "app.useGlobalVpc.useForAllLambdas",
            "app.useGlobalVpc.addCrossRegionS3Endpoints",
            "app.openSearch.useProvisioned.enabled",
            "app.openSearch.useServerless.enabled",
            "app.openSearch.useServerless.allowPublic",
            "app.assetBuckets.externalAssetBuckets",
        ],
        appliesWhen: (c) =>
            !!g(c, "app.useGlobalVpc.enabled") &&
            searchLambdasInVpc(c) &&
            g(c, "app.useGlobalVpc.addCrossRegionS3Endpoints") === false &&
            (crossRegionExternalBuckets(c).length > 0 || runtimeBucketOtherRegions(c).length > 0),
        message:
            "Lambdas that read asset buckets run in the VPC and app.useGlobalVpc.addCrossRegionS3Endpoints is false, but an external asset bucket is configured outside the deployment Region, or app.assetBuckets.runtimeRegistration.regions lets a bucket be registered at run time in another Region. Lambdas in the VPC's isolated subnets have no route to Amazon S3 in another Region, so indexing and search of that bucket fail (and with app.useGlobalVpc.useForAllLambdas, its uploads and downloads too) unless the VPC provides its own path (interface endpoint, NAT gateway or proxy) to Amazon S3 in that Region. To fix it, give the VPC its own path to Amazon S3 in that Region; in the commercial partition, app.useGlobalVpc.addCrossRegionS3Endpoints can instead be turned on, which creates that path. If records from that bucket have already failed, redrive the file indexer and vector indexer dead-letter queues to their source queues after the path exists; records that used all their retries do not recover on their own.",
    },
    {
        id: "externalbucket-account-id-format",
        severity: "error",
        fieldPaths: ["app.assetBuckets.externalAssetBuckets"],
        appliesWhen: (c) =>
            ((g(c, "app.assetBuckets.externalAssetBuckets") || []) as any[]).some(
                (b) =>
                    b && !isUnset(b.bucketAccountId) && !/^\d{12}$/.test(String(b.bucketAccountId))
            ),
        message:
            "app.assetBuckets.externalAssetBuckets bucketAccountId must be a 12-digit AWS account ID.",
    },
    {
        id: "externalbucket-prefix-trailing-slash",
        severity: "error",
        fieldPaths: ["app.assetBuckets.externalAssetBuckets"],
        appliesWhen: (c) =>
            ((g(c, "app.assetBuckets.externalAssetBuckets") || []) as any[]).some((b) => {
                if (!b || isUnset(b.baseAssetsPrefix)) return false;
                const p = String(b.baseAssetsPrefix);
                return p !== "/" && p !== "" && !p.endsWith("/");
            }),
        message:
            "app.assetBuckets.externalAssetBuckets baseAssetsPrefix must end in a slash, or be '/' for the bucket root.",
    },
    {
        // config.ts validateAssetLayouts (#1979): "assetLayout must be "{assetId}" or "{databaseId}/{assetId}"".
        id: "assetbucket-layout-value",
        severity: "error",
        fieldPaths: ["app.assetBuckets.assetLayout", "app.assetBuckets.externalAssetBuckets"],
        appliesWhen: (c) =>
            assetLayoutEntries(c).some(
                (entry) => !isUnset(entry.assetLayout) && !ASSET_LAYOUTS.includes(entry.assetLayout)
            ),
        message:
            'An asset bucket assetLayout (app.assetBuckets or an externalAssetBuckets entry) must be "{assetId}" or "{databaseId}/{assetId}". Fixed leading folders belong in baseAssetsPrefix.',
    },
    {
        // config.ts validateAssetLayouts (#1979): "autoCreateAssets / autoCreateDatabases must be a boolean (true or
        // false, not a string)". The form writes booleans; an imported configuration can carry a string.
        id: "assetbucket-auto-create-boolean",
        severity: "error",
        fieldPaths: [
            "app.assetBuckets.autoCreateAssets",
            "app.assetBuckets.autoCreateDatabases",
            "app.assetBuckets.externalAssetBuckets",
        ],
        appliesWhen: (c) =>
            assetLayoutEntries(c).some((entry) =>
                ["autoCreateAssets", "autoCreateDatabases"].some(
                    (flag) => entry[flag] !== undefined && typeof entry[flag] !== "boolean"
                )
            ),
        message:
            "autoCreateAssets and autoCreateDatabases on an asset bucket (app.assetBuckets or an externalAssetBuckets entry) must be a boolean (true or false, not a string).",
    },
    {
        // config.ts validateAssetLayouts (#1979): "autoCreateDatabases is true, which needs ... assetLayout set to
        // "{databaseId}/{assetId}"".
        id: "assetbucket-auto-create-databases-layout",
        severity: "error",
        fieldPaths: [
            "app.assetBuckets.autoCreateDatabases",
            "app.assetBuckets.assetLayout",
            "app.assetBuckets.externalAssetBuckets",
        ],
        appliesWhen: (c) => assetLayoutEntries(c).some(autoCreatesDatabasesWithoutLayout),
        message:
            'autoCreateDatabases is true on an asset bucket (app.assetBuckets or an externalAssetBuckets entry) whose assetLayout is not set to "{databaseId}/{assetId}". A registration with the "{assetId}" layout never names a database in its folders.',
        // Names each entry as getConfig() names the first one it refuses (D9).
        describe: (c) =>
            [
                ...assetLayoutEntryPaths(c)
                    .filter(({ entry }) => autoCreatesDatabasesWithoutLayout(entry))
                    .map(
                        ({ path }) =>
                            `${path}.autoCreateDatabases is true, which needs ${path}.assetLayout set to "${ASSET_LAYOUT_DATABASE_ASSET_ID}".`
                    ),
                'A registration with the "{assetId}" layout never names a database in its folders.',
            ].join(" "),
    },
    {
        id: "externalbucket-sync-database-required",
        severity: "error",
        fieldPaths: ["app.assetBuckets.externalAssetBuckets"],
        appliesWhen: (c) =>
            ((g(c, "app.assetBuckets.externalAssetBuckets") || []) as any[]).some(
                (b) => b && isUnset(b.defaultSyncDatabaseId)
            ),
        message:
            "Every app.assetBuckets.externalAssetBuckets entry must set defaultSyncDatabaseId.",
    },
    {
        id: "externalbucket-arn-partition-matches-deployment",
        severity: "error",
        fieldPaths: ["app.assetBuckets.externalAssetBuckets", "env.region"],
        // config.ts: "uses partition '...' which does not match the deployment partition". Silent when
        // the region is unset, because the deploy-time partition is then unknowable here.
        appliesWhen: (c) => {
            const partition = isUnset(g(c, "env.region"))
                ? undefined
                : partitionForRegionName(g(c, "env.region"));
            if (!partition) return false;
            // A malformed ARN gets only the externalbucket-arn-shape message, as in config.ts, where
            // the shape check runs before the partition check.
            return externalBuckets(c).some((b) => {
                if (!isValidExternalBucketArn(b.bucketArn)) return false;
                const arnPartition = String(b.bucketArn ?? "").split(":")[1];
                return !!arnPartition && arnPartition !== partition;
            });
        },
        message:
            "Every app.assetBuckets.externalAssetBuckets bucketArn must use the same AWS partition as the deployment region.",
    },
    {
        id: "externalbucket-arn-shape",
        severity: "error",
        fieldPaths: ["app.assetBuckets.externalAssetBuckets"],
        appliesWhen: (c) => externalBuckets(c).some((b) => !isValidExternalBucketArn(b.bucketArn)),
        message:
            "An app.assetBuckets.externalAssetBuckets bucketArn is not valid. It must name one bucket as arn:<partition>:s3:::<bucket-name>, with no wildcard (* or ?) and nothing after the name; the name is 3 to 63 characters of letters, digits, '.', '_' and '-', starts and ends with a letter or digit, has no '..', '.-' or '-.', and is not shaped like an IP address. List the bucket as arn:<partition>:s3:::<bucket-name> and set the key prefix in baseAssetsPrefix.",
    },
    {
        id: "externalbucket-overlapping-prefixes",
        severity: "error",
        fieldPaths: ["app.assetBuckets.externalAssetBuckets"],
        // One bucket ARN may be registered under several prefixes, but Amazon S3 permits one
        // notification configuration per bucket and cannot route an object to an ambiguous prefix.
        // "/" and "" both mean the bucket root, so either overlaps every other prefix.
        appliesWhen: (c) => externalBucketsWithOverlappingPrefixes(c).length > 0,
        message:
            "An app.assetBuckets.externalAssetBuckets bucketArn is registered with overlapping baseAssetsPrefix values. Prefixes registered for the same bucket must not overlap, and the bucket root ('/' or empty) overlaps every prefix.",
    },
    {
        id: "externalbucket-inconsistent-attributes",
        severity: "error",
        fieldPaths: ["app.assetBuckets.externalAssetBuckets"],
        appliesWhen: (c) => externalBucketsWithInconsistentAttributes(c).length > 0,
        message:
            "An app.assetBuckets.externalAssetBuckets bucketArn is registered with inconsistent bucketAccountId, bucketRegion, or bucketKmsKeyArn values across its entries. One ARN is one physical bucket, so those must match on every entry for it.",
    },
    // ----- S3 Transfer Acceleration (config.ts: validateS3TransferAcceleration) -----
    {
        id: "s3ta-commercial-only",
        severity: "error",
        fieldPaths: [
            "app.assetBuckets.useS3TransferAcceleration",
            "app.assetBuckets.externalAssetBuckets",
            "env.region",
        ],
        appliesWhen: (c) => s3taRequested(c) && !isCommercialPartition(c),
        message:
            "S3 Transfer Acceleration (app.assetBuckets.useS3TransferAcceleration, or the same key on an externalAssetBuckets entry) is available in the commercial partition only. Set it to false in this partition.",
    },
    {
        id: "s3ta-needs-created-bucket",
        severity: "error",
        fieldPaths: [
            "app.assetBuckets.useS3TransferAcceleration",
            "app.assetBuckets.createNewBucket",
        ],
        appliesWhen: (c) =>
            g(c, "app.assetBuckets.useS3TransferAcceleration") === true &&
            !g(c, "app.assetBuckets.createNewBucket"),
        message:
            "app.assetBuckets.useS3TransferAcceleration is true but createNewBucket is false, so there is no VAMS-created asset bucket to accelerate. Set useS3TransferAcceleration on the externalAssetBuckets entries instead; the auxiliary bucket follows the default asset bucket.",
    },
    {
        id: "s3ta-external-bucket-name",
        severity: "error",
        fieldPaths: ["app.assetBuckets.externalAssetBuckets"],
        appliesWhen: (c) =>
            externalBuckets(c).some(
                (b) =>
                    b.useS3TransferAcceleration === true &&
                    !/^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$/.test(
                        String(b.bucketArn ?? "")
                            .replace(/^.*:::/, "")
                            .split("/")[0]
                    )
            ),
        message:
            "An app.assetBuckets.externalAssetBuckets entry sets useS3TransferAcceleration but its bucket name is not valid for S3 Transfer Acceleration. The name must be 3 to 63 characters of lowercase letters, digits and hyphens with no period.",
    },
    {
        id: "s3ta-external-inconsistent",
        severity: "error",
        fieldPaths: ["app.assetBuckets.externalAssetBuckets"],
        appliesWhen: (c) => {
            const seen = new Map<string, boolean>();
            for (const b of externalBuckets(c)) {
                const flag = b.useS3TransferAcceleration === true;
                const arn = String(b.bucketArn ?? "");
                if (seen.has(arn) && seen.get(arn) !== flag) return true;
                seen.set(arn, flag);
            }
            return false;
        },
        message:
            "An app.assetBuckets.externalAssetBuckets bucketArn is registered with inconsistent useS3TransferAcceleration values across its entries. One ARN is one physical bucket, so every entry for it must agree.",
    },
    {
        id: "s3ta-not-boolean",
        severity: "error",
        fieldPaths: [
            "app.assetBuckets.useS3TransferAcceleration",
            "app.assetBuckets.externalAssetBuckets",
        ],
        appliesWhen: (c) => {
            const top = g(c, "app.assetBuckets.useS3TransferAcceleration");
            if (top !== undefined && top !== null && typeof top !== "boolean") return true;
            return externalBuckets(c).some(
                (b) =>
                    b.useS3TransferAcceleration !== undefined &&
                    typeof b.useS3TransferAcceleration !== "boolean"
            );
        },
        message:
            "app.assetBuckets.useS3TransferAcceleration and the same key on externalAssetBuckets entries must be a boolean (true or false, not a string).",
    },
    // ----- VAMS object tags (config.ts: validateTagSyncedObjects) -----
    {
        id: "tag-synced-objects-not-boolean",
        severity: "error",
        fieldPaths: ["app.assetBuckets.tagSyncedObjects", "app.assetBuckets.externalAssetBuckets"],
        appliesWhen: (c) => {
            const top = g(c, "app.assetBuckets.tagSyncedObjects");
            if (top !== undefined && top !== null && typeof top !== "boolean") return true;
            return externalBuckets(c).some(
                (b) => b.tagSyncedObjects !== undefined && typeof b.tagSyncedObjects !== "boolean"
            );
        },
        message:
            "app.assetBuckets.tagSyncedObjects and the same key on externalAssetBuckets entries must be a boolean (true or false, not a string).",
    },
    {
        id: "s3ta-vpce-restriction",
        severity: "error",
        fieldPaths: [
            "app.assetBuckets.useS3TransferAcceleration",
            "app.assetBuckets.externalAssetBuckets",
            "app.assetBuckets.presignedUrlNetworkRestrictions",
        ],
        appliesWhen: (c) =>
            s3taRestrictionCoversAcceleratedBucket(c) && s3taRestrictionList(c, "allowedVpceIds"),
        message:
            "S3 Transfer Acceleration cannot be combined with presignedUrlNetworkRestrictions.allowedVpceIds. Accelerated requests do not arrive through a VPC endpoint, so the restriction would deny them. Use allowedIpRanges, or turn useS3TransferAcceleration off.",
    },
    {
        id: "s3ta-ip-range-restriction",
        severity: "error",
        fieldPaths: [
            "app.assetBuckets.useS3TransferAcceleration",
            "app.assetBuckets.externalAssetBuckets",
            "app.assetBuckets.presignedUrlNetworkRestrictions",
        ],
        appliesWhen: (c) => s3taIpRangeRuleApplies(c),
        message:
            "S3 Transfer Acceleration cannot be combined with presignedUrlNetworkRestrictions.allowedIpRanges, because it is not confirmed that aws:SourceIp is the client's address for accelerated requests. Remove the IP-range restriction, or turn useS3TransferAcceleration off.",
    },
    {
        id: "externalbucket-account-matches-deployment-warn",
        severity: "warning",
        fieldPaths: ["app.assetBuckets.externalAssetBuckets", "env.account"],
        appliesWhen: (c) => {
            const account = g(c, "env.account");
            if (isUnset(account)) return false;
            return externalBuckets(c).some(
                (b) => !isUnset(b.bucketAccountId) && String(b.bucketAccountId) === String(account)
            );
        },
        message:
            "An app.assetBuckets.externalAssetBuckets bucketAccountId matches the deployment account, so that bucket is not actually cross-account. Leave bucketAccountId unset for a same-account bucket.",
    },

    // ----- External pipeline bridges (config.ts: "externalPipelineBridges") -----
    //
    // Each entry opens events:PutEvents on the orchestration bus to the roles matching its
    // roleArnPattern and adds its exact invokeTargets to the shared workflow role, so every value is
    // checked for shape here exactly as getConfig() checks it: a 12-digit account, a role ARN in that
    // account with at most one trailing '*' (never a bare 'role/*'), and exact Lambda / SQS /
    // EventBridge bus ARNs with no wildcard at all. Partition checks stay silent when env.region is
    // unset, because the deploy-time partition is then unknowable here.
    {
        id: "external-bridge-entry-shape",
        severity: "error",
        fieldPaths: ["app.pipelines.externalPipelineBridges"],
        // config.ts: "must be an array of { accountId, roleArnPattern, invokeTargets? } entries" /
        // "must be an object with accountId and roleArnPattern". The helpers below drop such entries,
        // so this is the one rule that reports them.
        appliesWhen: (c) => {
            const value = g(c, "app.pipelines.externalPipelineBridges");
            if (value == null) return false;
            if (!Array.isArray(value)) return true;
            return value.some((entry: unknown) => !entry || typeof entry !== "object");
        },
        message:
            "app.pipelines.externalPipelineBridges must be an array of { accountId, roleArnPattern, invokeTargets? } objects.",
    },
    {
        id: "external-bridge-account-id",
        severity: "error",
        fieldPaths: ["app.pipelines.externalPipelineBridges"],
        appliesWhen: (c) =>
            externalBridges(c).some((b) => !/^\d{12}$/.test(String(b.accountId ?? ""))),
        message:
            "Every app.pipelines.externalPipelineBridges accountId must be a 12-digit AWS account ID.",
    },
    {
        id: "external-bridge-role-arn-pattern",
        severity: "error",
        fieldPaths: ["app.pipelines.externalPipelineBridges", "env.region"],
        appliesWhen: (c) =>
            externalBridges(c).some((b) => {
                const pattern = String(b.roleArnPattern ?? "");
                if (!/^\d{12}$/.test(String(b.accountId ?? ""))) return false;
                return !isValidBridgeRoleArnPattern(pattern, b.accountId, bridgePartition(c));
            }),
        message:
            "Every app.pipelines.externalPipelineBridges roleArnPattern must be an IAM role ARN in the entry's own account and the deployment partition (arn:<partition>:iam::<accountId>:role/<path-or-name>), with at most one trailing '*' and never a bare 'role/*'; '?' is not accepted.",
    },
    {
        id: "external-bridge-duplicate",
        severity: "error",
        fieldPaths: ["app.pipelines.externalPipelineBridges"],
        appliesWhen: (c) => {
            const seen = new Set<string>();
            return externalBridges(c).some((b) => {
                const key = `${b.accountId}|${b.roleArnPattern}`;
                if (seen.has(key)) return true;
                seen.add(key);
                return false;
            });
        },
        message:
            "app.pipelines.externalPipelineBridges repeats an accountId + roleArnPattern pair; each bridge entry must be unique.",
    },
    {
        id: "external-bridge-invoke-target",
        severity: "error",
        fieldPaths: ["app.pipelines.externalPipelineBridges", "env.region"],
        appliesWhen: (c) =>
            externalBridges(c).some((b) => {
                if (b.invokeTargets == null) return false;
                if (!Array.isArray(b.invokeTargets)) return true;
                if (!/^\d{12}$/.test(String(b.accountId ?? ""))) return false;
                const seen = new Set<string>();
                return b.invokeTargets.some((t: unknown) => {
                    const target = String(t ?? "");
                    if (seen.has(target)) return true;
                    seen.add(target);
                    return !isValidBridgeInvokeTarget(target, b.accountId, bridgePartition(c));
                });
            }),
        message:
            "Every app.pipelines.externalPipelineBridges invokeTargets entry must be an exact, distinct Lambda function, SQS queue or EventBridge event-bus ARN in the entry's own account and the deployment partition; wildcards are not accepted.",
    },
    {
        id: "external-bridge-same-account",
        severity: "warning",
        fieldPaths: ["app.pipelines.externalPipelineBridges", "env.account"],
        appliesWhen: (c) => {
            const account = g(c, "env.account");
            if (isUnset(account)) return false;
            return externalBridges(c).some((b) => String(b.accountId) === String(account));
        },
        message:
            "An app.pipelines.externalPipelineBridges accountId matches the deployment account, so that bridge is not actually cross-account.",
    },

    // ----- Execution log read allow-list (config.ts: "executionLogReadPrefixes") -----
    //
    // Each entry is used verbatim as an IAM log-group resource name on the executionLogs read
    // grant, so getConfig() rejects '*', '/', '/aws/', '/aws/*', '/aws/<service>/*', anything outside
    // '/aws/', a '*' anywhere but last, '?', duplicates, an empty list and names over 512 characters.
    {
        id: "execution-log-prefix-shape",
        severity: "error",
        fieldPaths: ["app.pipelines.executionLogReadPrefixes"],
        appliesWhen: (c) => {
            const prefixes = g(c, "app.pipelines.executionLogReadPrefixes");
            if (prefixes == null) return false;
            if (!Array.isArray(prefixes) || prefixes.length === 0) return true;
            return prefixes.some((p: unknown) => {
                const prefix = String(p ?? "");
                if (prefix === "" || prefix.length > 512 || prefix.includes("?")) return true;
                const firstStar = prefix.indexOf("*");
                if (firstStar !== -1 && firstStar !== prefix.length - 1) return true;
                return !EXECUTION_LOG_READ_PREFIX_PATTERN.test(prefix);
            });
        },
        message:
            "app.pipelines.executionLogReadPrefixes must be a non-empty list of log-group names under /aws/<service>/ (for example /aws/vendedlogs/Pipelines/* or /aws/sagemaker/TrainingJobs), each with at most one trailing '*'; '*', '/', '/aws/*' and '/aws/<service>/*' are not accepted. Leave the field out to use the defaults.",
    },
    {
        id: "execution-log-prefix-duplicate",
        severity: "error",
        fieldPaths: ["app.pipelines.executionLogReadPrefixes"],
        appliesWhen: (c) => {
            const prefixes = g(c, "app.pipelines.executionLogReadPrefixes");
            if (!Array.isArray(prefixes)) return false;
            return new Set(prefixes.map((p: unknown) => String(p))).size !== prefixes.length;
        },
        message:
            "app.pipelines.executionLogReadPrefixes lists the same log-group name more than once.",
    },

    // ----- Presigned URL network restrictions (config.ts: validatePresignedUrlRestrictions) -----
    //
    // A request arrives either over the public path (aws:SourceIp) or through a VPC endpoint
    // (aws:SourceVpce), so a deployment restricts on one dimension. Entry formats come from
    // `fields/presignedUrlFormats`, transcribed from that function so the builder marks exactly the
    // entries a `cdk synth` would reject.
    {
        id: "presigned-restrictions-mutually-exclusive",
        severity: "error",
        fieldPaths: ["app.assetBuckets.presignedUrlNetworkRestrictions"],
        appliesWhen: (c) => {
            const base = "app.assetBuckets.presignedUrlNetworkRestrictions";
            const ranges = g(c, `${base}.allowedIpRanges`);
            const vpceIds = g(c, `${base}.allowedVpceIds`);
            return (
                Array.isArray(ranges) &&
                ranges.length > 0 &&
                Array.isArray(vpceIds) &&
                vpceIds.length > 0
            );
        },
        message:
            "app.assetBuckets.presignedUrlNetworkRestrictions cannot set both allowedIpRanges and allowedVpceIds. Restrict presigned URLs by IP range or by VPC endpoint, not both.",
    },
    {
        id: "presigned-restrictions-ip-range-format",
        severity: "error",
        fieldPaths: ["app.assetBuckets.presignedUrlNetworkRestrictions"],
        appliesWhen: (c) => {
            const ranges = g(c, "app.assetBuckets.presignedUrlNetworkRestrictions.allowedIpRanges");
            if (!Array.isArray(ranges)) return false;
            return ranges.some((entry) => !isCidr(String(entry)));
        },
        message:
            "Every app.assetBuckets.presignedUrlNetworkRestrictions allowedIpRanges entry must be an IPv4 or IPv6 CIDR (address/prefixLength), for example 203.0.113.0/24.",
    },
    {
        id: "presigned-restrictions-vpce-id-format",
        severity: "error",
        fieldPaths: ["app.assetBuckets.presignedUrlNetworkRestrictions"],
        appliesWhen: (c) => {
            const vpceIds = g(c, "app.assetBuckets.presignedUrlNetworkRestrictions.allowedVpceIds");
            if (!Array.isArray(vpceIds)) return false;
            return vpceIds.some((entry) => !isVpceId(String(entry)));
        },
        message:
            "Every app.assetBuckets.presignedUrlNetworkRestrictions allowedVpceIds entry must be a VPC endpoint ID (vpce- followed by at least eight hexadecimal digits).",
    },

    // ----- VPC-requiring features (config.ts: "Features that require a VPC") -----
    // config.ts collects every enabled feature that needs a VPC and rejects the configuration
    // when app.useGlobalVpc.enabled is false, naming the offenders. Emitted as one rule per
    // feature so the marker lands on the feature the operator actually turned on, and so the
    // per-section error counts attribute to that feature's own section. The feature labels are
    // the strings config.ts pushes, keeping these messages diffable against the deploy error.
    ...VPC_REQUIRING_FEATURES.map(
        ({ id, label, fieldPaths, appliesWhen }): Rule => ({
            id,
            severity: "error",
            fieldPaths: ["app.useGlobalVpc.enabled", ...fieldPaths],
            appliesWhen: (c) => appliesWhen(c) && !g(c, "app.useGlobalVpc.enabled"),
            message: `app.useGlobalVpc.enabled must be true because the following enabled feature(s) require a VPC: ${label}. Set app.useGlobalVpc.enabled to true, or disable these features.`,
        })
    ),

    // ----- Global VPC subnets / CIDR
    // (config.ts: "Must define either a global VPC Cidr Range or an External VPC ID.", "If using a
    // pipeline that runs in (or reaches an endpoint in) private subnets") -----
    {
        id: "vpc-cidr-or-external",
        severity: "error",
        fieldPaths: ["app.useGlobalVpc.vpcCidrRange", "app.useGlobalVpc.optionalExternalVpcId"],
        appliesWhen: (c) =>
            g(c, "app.useGlobalVpc.enabled") &&
            isUnset(g(c, "app.useGlobalVpc.vpcCidrRange")) &&
            isUnset(g(c, "app.useGlobalVpc.optionalExternalVpcId")),
        message: "Must define either a global VPC CIDR range or an external VPC ID.",
    },
    {
        id: "vpc-isolated-subnets",
        severity: "error",
        fieldPaths: ["app.useGlobalVpc.optionalExternalIsolatedSubnetIds"],
        appliesWhen: (c) =>
            hasExternalVpc(c) &&
            isUnset(g(c, "app.useGlobalVpc.optionalExternalIsolatedSubnetIds")),
        message: "Must define at least one isolated subnet ID when using an external VPC ID.",
    },
    {
        id: "vpc-private-subnets",
        severity: "error",
        fieldPaths: ["app.useGlobalVpc.optionalExternalPrivateSubnetIds"],
        // The private-subnet list is wider than the public-subnet one: every AWS Batch pipeline places
        // its compute environment in private subnets, so Splat Toolbox, Isaac Lab Training and the
        // three NVIDIA pipelines require one too, not only RapidPipeline and ModelOps.
        appliesWhen: (c) =>
            hasExternalVpc(c) &&
            usesPrivateSubnetPipeline(c) &&
            isUnset(g(c, "app.useGlobalVpc.optionalExternalPrivateSubnetIds")),
        message:
            "Must define at least one private subnet ID when using an external VPC with a pipeline that requires private subnets (RapidPipeline, ModelOps, Splat Toolbox, Isaac Lab Training, or an NVIDIA pipeline).",
    },
    {
        id: "vpc-public-subnets",
        severity: "error",
        fieldPaths: ["app.useGlobalVpc.optionalExternalPublicSubnetIds"],
        appliesWhen: (c) =>
            hasExternalVpc(c) &&
            ((g(c, "app.useAlb.enabled") && g(c, "app.useAlb.usePublicSubnet")) ||
                usesContainerVpcPipeline(c)) &&
            isUnset(g(c, "app.useGlobalVpc.optionalExternalPublicSubnetIds")),
        message:
            "Must define at least one public subnet ID when using an external VPC with a public ALB or RapidPipeline/ModelOps.",
    },

    // ----- Front-end CloudFront / ALB
    // (config.ts: "Cloudfront + ALB check (not more than 1)", "Cloudfront + ALB neither warning
    // check", "CloudFront Custom Domain Configuration Validation") -----
    //
    // Enabling BOTH distributions is the `throw new Error("...cannot have both enabled.")` under
    // "not more than 1"; enabling NEITHER is the `console.warn("...API-DRIVEN SOLUTION-ONLY
    // DEPLOYMENT.")` under "neither warning check", which is a supported topology.
    {
        id: "frontend-both",
        severity: "error",
        fieldPaths: ["app.useCloudFront.enabled", "app.useAlb.enabled"],
        appliesWhen: (c) => g(c, "app.useCloudFront.enabled") && g(c, "app.useAlb.enabled"),
        message:
            "Must choose either CloudFront or ALB for static website hosting (or neither) — both cannot be enabled.",
    },
    {
        id: "frontend-neither",
        severity: "warning",
        fieldPaths: ["app.useCloudFront.enabled", "app.useAlb.enabled"],
        appliesWhen: (c) => !g(c, "app.useCloudFront.enabled") && !g(c, "app.useAlb.enabled"),
        message:
            "Neither CloudFront nor ALB is enabled, so no VAMS front-end website is deployed. This is an API-driven, solution-only deployment — verify this is intended.",
    },
    {
        id: "cloudfront-domain-fields",
        severity: "error",
        fieldPaths: [
            "app.useCloudFront.customDomain.certificateArn",
            "app.useCloudFront.customDomain.domainHost",
        ],
        appliesWhen: (c) =>
            g(c, "app.useCloudFront.customDomain.enabled") &&
            (isUnset(g(c, "app.useCloudFront.customDomain.certificateArn")) ||
                isUnset(g(c, "app.useCloudFront.customDomain.domainHost"))),
        message:
            "CloudFront custom domain requires both a domain hostname and an ACM certificate ARN.",
    },
    {
        id: "cloudfront-cert-region",
        severity: "error",
        fieldPaths: ["app.useCloudFront.customDomain.certificateArn"],
        appliesWhen: (c) => {
            if (!g(c, "app.useCloudFront.customDomain.enabled")) return false;
            const cert = g(c, "app.useCloudFront.customDomain.certificateArn");
            const host = g(c, "app.useCloudFront.customDomain.domainHost");
            // Only checked once the required fields are present (config.ts: the custom-domain required-field checks run first).
            if (isUnset(cert) || isUnset(host)) return false;
            return !CERT_ARN_PATTERN.test(cert);
        },
        message:
            "CloudFront custom domain certificate ARN must be in us-east-1 (CloudFront requires us-east-1 regardless of deployment region).",
    },
    {
        id: "alb-domain-cert",
        severity: "error",
        fieldPaths: ["app.useAlb.certificateArn", "app.useAlb.domainHost"],
        appliesWhen: (c) =>
            g(c, "app.useAlb.enabled") &&
            (isUnset(g(c, "app.useAlb.certificateArn")) || isUnset(g(c, "app.useAlb.domainHost"))),
        message: "ALB deployment requires both a domain hostname and an ACM certificate ARN.",
    },
    {
        id: "alb-domain-bucket-name",
        severity: "error",
        fieldPaths: ["app.useAlb.domainHost"],
        appliesWhen: (c) => {
            const host = g(c, "app.useAlb.domainHost");
            return (
                g(c, "app.useAlb.enabled") &&
                !isUnset(host) &&
                !/^[a-z0-9][a-z0-9.-]{1,44}[a-z0-9]$/.test(String(host))
            );
        },
        message:
            "app.useAlb.domainHost names the ALB web app bucket and its '-webappaccesslogs' access-logs bucket, so it must be 3 to 46 characters of lowercase letters, digits, dots and hyphens, beginning and ending with a letter or digit.",
    },

    {
        id: "alb-certificate-arn",
        severity: "error",
        fieldPaths: ["app.useAlb.certificateArn"],
        appliesWhen: (c) => {
            const arn = g(c, "app.useAlb.certificateArn");
            if (!g(c, "app.useAlb.enabled") || isUnset(arn)) return false;
            const match = /^arn:(aws[a-z-]*):acm:([a-z0-9-]+):\d{12}:certificate\/[a-f0-9-]+$/.exec(
                String(arn)
            );
            if (!match) return true;
            const partition = g(c, "env.partition");
            const region = g(c, "env.region");
            return (
                (!isUnset(partition) && match[1] !== partition) ||
                (!isUnset(region) && match[2] !== region)
            );
        },
        message:
            "app.useAlb.certificateArn must be the ARN of an ACM certificate in the deployment's partition and Region. Replace any <...> placeholder from the configuration template with real values.",
    },

    // ----- VPC subnet masks (config.ts: validateSubnetSizing, #2581) -----
    // Mirrors the range, imported-VPC and ALB rules. The "subnets fit vpcCidrRange" rule is not
    // mirrored: getConfig() computes the layout from the enabled features and the zone count.
    {
        id: "vpc-subnet-mask-range",
        severity: "error",
        fieldPaths: [
            "app.useGlobalVpc.isolatedSubnetCidrMask",
            "app.useGlobalVpc.privateSubnetCidrMask",
            "app.useGlobalVpc.publicSubnetCidrMask",
        ],
        appliesWhen: (c) =>
            [
                "app.useGlobalVpc.isolatedSubnetCidrMask",
                "app.useGlobalVpc.privateSubnetCidrMask",
                "app.useGlobalVpc.publicSubnetCidrMask",
            ].some((path) => {
                const v = g(c, path);
                return (
                    v !== undefined &&
                    v !== null &&
                    (typeof v !== "number" || !Number.isInteger(v) || v < 16 || v > 28)
                );
            }),
        message:
            "Each subnet mask (isolatedSubnetCidrMask, privateSubnetCidrMask, publicSubnetCidrMask) must be a whole number from 16 to 28.",
    },
    {
        id: "vpc-subnet-mask-external-vpc",
        severity: "error",
        fieldPaths: [
            "app.useGlobalVpc.isolatedSubnetCidrMask",
            "app.useGlobalVpc.privateSubnetCidrMask",
            "app.useGlobalVpc.publicSubnetCidrMask",
        ],
        appliesWhen: (c) =>
            hasExternalVpc(c) &&
            [
                ["app.useGlobalVpc.isolatedSubnetCidrMask", 23],
                ["app.useGlobalVpc.privateSubnetCidrMask", 26],
                ["app.useGlobalVpc.publicSubnetCidrMask", 26],
            ].some(([path, dflt]) => {
                const v = g(c, path as string);
                return v !== undefined && v !== null && v !== dflt;
            }),
        message:
            "The subnet masks size the subnets of a VPC that VAMS creates and cannot be combined with an imported VPC (optionalExternalVpcId). Set them back to 23, 26 and 26, or size the subnets in the VPC you import.",
    },
    {
        id: "vpc-public-subnet-mask-alb",
        severity: "error",
        fieldPaths: ["app.useGlobalVpc.publicSubnetCidrMask"],
        appliesWhen: (c) => {
            const v = g(c, "app.useGlobalVpc.publicSubnetCidrMask");
            return (
                !!g(c, "app.useGlobalVpc.enabled") &&
                !!g(c, "app.useAlb.enabled") &&
                !!g(c, "app.useAlb.usePublicSubnet") &&
                typeof v === "number" &&
                v > 27
            );
        },
        message:
            "An Application Load Balancer in the public subnets needs subnets of /27 or larger. Use a publicSubnetCidrMask of 27 or lower.",
    },

    {
        id: "vpc-isolated-subnet-mask-alb",
        severity: "error",
        fieldPaths: ["app.useGlobalVpc.isolatedSubnetCidrMask"],
        appliesWhen: (c) => {
            const v = g(c, "app.useGlobalVpc.isolatedSubnetCidrMask");
            return (
                !!g(c, "app.useGlobalVpc.enabled") &&
                !!g(c, "app.useAlb.enabled") &&
                !g(c, "app.useAlb.usePublicSubnet") &&
                typeof v === "number" &&
                v > 27
            );
        },
        message:
            "An internal Application Load Balancer (usePublicSubnet false) is placed in the isolated subnets and needs subnets of /27 or larger. Use an isolatedSubnetCidrMask of 27 or lower.",
    },

    // ----- Stack name (config.ts: "app.baseStackName is required") -----
    // The builder has no CDK context or STACK_NAME environment to fall back to, so the field itself
    // must carry the value.
    {
        id: "base-stack-name",
        severity: "error",
        fieldPaths: ["app.baseStackName"],
        appliesWhen: (c) => isBlank(g(c, "app.baseStackName")),
        message:
            "app.baseStackName is required. It forms part of every stack name (for example vams-core-<baseStackName>-<region>).",
    },

    // ----- Admin identity
    // (config.ts: "Must specify an initial admin email address", "Only what Amazon Cognito itself
    // rejects") -----
    {
        id: "admin-email",
        severity: "error",
        fieldPaths: ["app.adminEmailAddress"],
        appliesWhen: (c) => isUnset(g(c, "app.adminEmailAddress")),
        message: "Must specify an initial admin email address.",
    },
    {
        id: "admin-userid",
        severity: "error",
        fieldPaths: ["app.adminUserId"],
        appliesWhen: (c) => isUnset(g(c, "app.adminUserId")),
        message: "Must specify an initial admin user ID.",
    },
    {
        id: "admin-userid-length",
        severity: "error",
        fieldPaths: ["app.adminUserId"],
        appliesWhen: (c) => {
            const userId = g(c, "app.adminUserId");
            return typeof userId === "string" && userId.length > COGNITO_USERNAME_MAX_LENGTH;
        },
        message: `app.adminUserId must be at most ${COGNITO_USERNAME_MAX_LENGTH} characters — the Amazon Cognito username limit. A longer value fails CreateUser mid-deploy, which rolls the whole core stack back.`,
    },
    {
        id: "admin-userid-whitespace",
        severity: "error",
        fieldPaths: ["app.adminUserId"],
        appliesWhen: (c) => {
            const userId = g(c, "app.adminUserId");
            return typeof userId === "string" && /\s/.test(userId);
        },
        message:
            "app.adminUserId cannot contain whitespace — Amazon Cognito does not accept it in a username.",
    },

    // ----- OpenSearch
    // (config.ts: "Error check when implementing openSearch", "OpenSearch provisioned only supports a
    // zone-aware domain", "OpenSearch provisioned shard count must be a positive integer",
    // "Error check for reindexOnDeploy") -----
    {
        id: "opensearch-one",
        severity: "error",
        fieldPaths: [
            "app.openSearch.useServerless.enabled",
            "app.openSearch.useProvisioned.enabled",
        ],
        appliesWhen: (c) =>
            g(c, "app.openSearch.useServerless.enabled") &&
            g(c, "app.openSearch.useProvisioned.enabled"),
        message: "Must enable at most one OpenSearch method (Serverless or Provisioned, not both).",
    },
    {
        id: "opensearch-provisioned-az-count",
        severity: "error",
        fieldPaths: [
            "app.openSearch.useProvisioned.enabled",
            "app.openSearch.useProvisioned.availabilityZoneCount",
        ],
        // config.ts: "OpenSearch provisioned only supports a zone-aware domain spread across 2 or 3
        // Availability Zones." 1 is the intuitive value for a low-cost development domain and the
        // form offers no hint that the minimum is 2.
        appliesWhen: (c) => {
            if (!g(c, "app.openSearch.useProvisioned.enabled")) return false;
            const count = g(c, "app.openSearch.useProvisioned.availabilityZoneCount");
            if (isAbsent(count)) return false; // backfilled to 2
            return count !== 2 && count !== 3;
        },
        message:
            "openSearch.useProvisioned.availabilityZoneCount must be either 2 or 3. Amazon OpenSearch Service supports only a zone-aware domain spread across 2 or 3 Availability Zones.",
    },
    {
        id: "opensearch-provisioned-shards",
        severity: "error",
        fieldPaths: [
            "app.openSearch.useProvisioned.enabled",
            "app.openSearch.useProvisioned.numberOfShards",
        ],
        // config.ts: "OpenSearch provisioned shard count must be a positive integer."
        appliesWhen: (c) => {
            if (!g(c, "app.openSearch.useProvisioned.enabled")) return false;
            const shards = g(c, "app.openSearch.useProvisioned.numberOfShards");
            if (isAbsent(shards)) return false; // backfilled to 1
            const count = Number(shards);
            return !Number.isInteger(count) || count < 1;
        },
        message:
            "openSearch.useProvisioned.numberOfShards must be an integer of 1 or greater. Changing it later requires re-creating the index (disable and re-enable OpenSearch, then reindex).",
    },
    {
        id: "reindex-requires-opensearch",
        severity: "error",
        fieldPaths: ["app.openSearch.reindexOnCdkDeploy"],
        appliesWhen: (c) =>
            g(c, "app.openSearch.reindexOnCdkDeploy") &&
            !g(c, "app.openSearch.useServerless.enabled") &&
            !g(c, "app.openSearch.useProvisioned.enabled"),
        message: "reindexOnCdkDeploy requires OpenSearch Serverless or Provisioned to be enabled.",
    },

    // ----- Vector reindex flag (config.ts: "Error check for the vector reindex flag") -----
    {
        id: "vector-reindex-requires-vector-search",
        severity: "error",
        fieldPaths: ["app.vectorSearch.reindexOnCdkDeploy", "app.vectorSearch.enabled"],
        appliesWhen: (c) =>
            g(c, "app.vectorSearch.reindexOnCdkDeploy") === true &&
            !g(c, "app.vectorSearch.enabled"),
        message:
            "app.vectorSearch.reindexOnCdkDeploy requires app.vectorSearch.enabled to be true.",
    },

    // ----- Auth providers (config.ts: "Check when implementing auth providers") -----
    {
        id: "auth-one",
        severity: "error",
        fieldPaths: [
            "app.authProvider.useCognito.enabled",
            "app.authProvider.useExternalOAuthIdp.enabled",
        ],
        appliesWhen: (c) =>
            g(c, "app.authProvider.useCognito.enabled") &&
            g(c, "app.authProvider.useExternalOAuthIdp.enabled"),
        message:
            "Must specify only one authentication method (Cognito or external OAuth, not both).",
    },
    {
        id: "oauth-fields",
        severity: "error",
        fieldPaths: ["app.authProvider.useExternalOAuthIdp.enabled"],
        appliesWhen: (c) =>
            g(c, "app.authProvider.useExternalOAuthIdp.enabled") && oauthFieldsMissing(c),
        message:
            "External OAuth IdP requires its provider URL, client ID, scope, token and authorization endpoints, JWT issuer URL and audience. The MFA scope, principal domain and discovery endpoint may be left null, but not empty or UNDEFINED.",
    },

    // ----- External OAuth claim settings (config.ts: "External OAuth claim settings, read only in
    // external OAuth mode"). Both are optional: an absent (null) value takes its default. -----
    {
        id: "oauth-user-id-claim",
        severity: "error",
        fieldPaths: ["app.authProvider.useExternalOAuthIdp.lambdaAuthorizorJWTUserIdClaim"],
        appliesWhen: (c) => {
            if (!g(c, "app.authProvider.useExternalOAuthIdp.enabled")) return false;
            const claim = g(
                c,
                "app.authProvider.useExternalOAuthIdp.lambdaAuthorizorJWTUserIdClaim"
            );
            if (isAbsent(claim)) return false;
            return (
                typeof claim !== "string" ||
                (claim !== "" && !EXTERNAL_OAUTH_USER_ID_CLAIM_PATTERN.test(claim))
            );
        },
        message:
            "JWT user ID claim must be empty (cognito:username, then username, then sub) or a token claim name of letters, digits, '_', ':', '.' and '-' that does not start with the reserved prefix 'vams:'.",
    },
    {
        id: "oauth-audience-claims",
        severity: "error",
        fieldPaths: ["app.authProvider.useExternalOAuthIdp.lambdaAuthorizorJWTAudienceClaims"],
        appliesWhen: (c) => {
            if (!g(c, "app.authProvider.useExternalOAuthIdp.enabled")) return false;
            const claims = g(
                c,
                "app.authProvider.useExternalOAuthIdp.lambdaAuthorizorJWTAudienceClaims"
            );
            if (isAbsent(claims)) return false;
            return (
                !Array.isArray(claims) ||
                claims.some(
                    (claim: unknown) =>
                        typeof claim !== "string" ||
                        !EXTERNAL_OAUTH_JWT_AUDIENCE_CLAIMS.includes(claim)
                ) ||
                new Set(claims).size !== claims.length
            );
        },
        message:
            'JWT audience claims must be a list (empty means the default, aud) of distinct claim names from "aud" and "client_id".',
    },

    // ----- Cognito federation: SAML or OIDC, or neither
    // (config.ts: "Cognito federation. useSaml and useOidc describe how the Cognito USER POOL
    // federates") -----
    {
        id: "cognito-federation-flags-ignored-without-cognito",
        severity: "warning",
        fieldPaths: [
            "app.authProvider.useCognito.enabled",
            "app.authProvider.useCognito.useSaml",
            "app.authProvider.useCognito.useOidc",
        ],
        appliesWhen: (c) =>
            !g(c, "app.authProvider.useCognito.enabled") &&
            (g(c, "app.authProvider.useCognito.useSaml") ||
                g(c, "app.authProvider.useCognito.useOidc")),
        message:
            "useCognito.useSaml and useCognito.useOidc are ignored when useCognito.enabled is false, " +
            "and getConfig() resolves both to false. Cognito federation federates the Cognito user " +
            "pool, so it needs that pool.",
    },
    {
        id: "saml-commercial-partition-only",
        severity: "error",
        fieldPaths: ["app.authProvider.useCognito.useSaml", "env.region"],
        appliesWhen: (c) =>
            g(c, "app.authProvider.useCognito.enabled") &&
            g(c, "app.authProvider.useCognito.useSaml") &&
            !isCommercialPartition(c),
        message:
            "useCognito.useSaml is supported only in the commercial partition. The Amazon Cognito hosted UI " +
            "used for SAML federation is unavailable in GovCloud, the EU Sovereign Cloud, and the ISO partitions.",
    },
    {
        id: "saml-requires-provider-settings",
        severity: "warning",
        fieldPaths: ["app.authProvider.useCognito.useSaml"],
        appliesWhen: (c) =>
            g(c, "app.authProvider.useCognito.enabled") &&
            g(c, "app.authProvider.useCognito.useSaml"),
        message:
            "SAML federation also needs provider settings in infra/config/saml-config.ts (provider name, " +
            "Cognito domain prefix, and the provider metadata). getConfig() rejects the shipped placeholder " +
            "values, and those settings are not part of config.json so they cannot be set here.",
    },

    {
        id: "saml-and-oidc-mutually-exclusive",
        severity: "error",
        fieldPaths: ["app.authProvider.useCognito.useSaml", "app.authProvider.useCognito.useOidc"],
        appliesWhen: (c) =>
            g(c, "app.authProvider.useCognito.enabled") &&
            g(c, "app.authProvider.useCognito.useOidc") &&
            g(c, "app.authProvider.useCognito.useSaml"),
        message:
            "useCognito.useSaml and useCognito.useOidc cannot both be enabled. Choose one federation " +
            "method, or neither for native Amazon Cognito sign-in.",
    },
    {
        id: "oidc-commercial-partition-only",
        severity: "error",
        fieldPaths: ["app.authProvider.useCognito.useOidc", "env.region"],
        appliesWhen: (c) =>
            g(c, "app.authProvider.useCognito.enabled") &&
            g(c, "app.authProvider.useCognito.useOidc") &&
            !isCommercialPartition(c),
        message:
            "useCognito.useOidc is supported only in the commercial partition. The Amazon Cognito hosted " +
            "UI used for OIDC federation is unavailable in GovCloud, the EU Sovereign Cloud, and the ISO " +
            "partitions.",
    },
    {
        id: "oidc-requires-provider-settings",
        severity: "warning",
        fieldPaths: ["app.authProvider.useCognito.useOidc"],
        appliesWhen: (c) =>
            g(c, "app.authProvider.useCognito.enabled") &&
            g(c, "app.authProvider.useCognito.useOidc"),
        message:
            "OIDC federation also needs provider settings in infra/config/oidc-config.ts (issuer URL, " +
            "client ID, and a Secrets Manager ARN for the client secret). getConfig() rejects the shipped " +
            "placeholder values, and those settings are not part of config.json so they cannot be set here.",
    },

    // ----- AWS Deadline Cloud partition availability
    // (config.ts: "AWS Deadline Cloud is offered only in the commercial partition") -----
    {
        id: "deadline-cloud-commercial-partition-only",
        severity: "error",
        fieldPaths: ["app.pipelines.deadlineCloudExecutionTypeEnabled", "env.region"],
        appliesWhen: (c) =>
            g(c, "app.pipelines.deadlineCloudExecutionTypeEnabled") && !isCommercialPartition(c),
        message:
            "AWS Deadline Cloud is offered only in the commercial partition. Set " +
            "app.pipelines.deadlineCloudExecutionTypeEnabled to false for this deployment Region.",
    },

    // ----- API type, throttling and endpoint type
    // (config.ts: "API Configuration Error Checks") -----
    //
    // The throttling fields live under `app.api.apiGatewayRest`, alongside the endpoint type and the
    // integration timeout — not directly under `app.api`, which holds only `apiType`.
    {
        id: "api-type-supported",
        severity: "error",
        fieldPaths: ["app.api.apiType"],
        // An absent apiType is backfilled to the default before config.ts checks it.
        appliesWhen: (c) => {
            const apiType = g(c, "app.api.apiType");
            if (isAbsent(apiType)) return false;
            return SUPPORTED_API_TYPES.indexOf(String(apiType)) === -1;
        },
        message: `app.api.apiType must be one of [${SUPPORTED_API_TYPES.join(", ")}].`,
    },
    {
        id: "api-rate-positive",
        severity: "error",
        fieldPaths: ["app.api.apiGatewayRest.globalRateLimit"],
        appliesWhen: (c) => Number(g(c, "app.api.apiGatewayRest.globalRateLimit")) <= 0,
        message: "app.api.apiGatewayRest.globalRateLimit must be a positive number greater than 0.",
    },
    {
        id: "api-burst-positive",
        severity: "error",
        fieldPaths: ["app.api.apiGatewayRest.globalBurstLimit"],
        appliesWhen: (c) => Number(g(c, "app.api.apiGatewayRest.globalBurstLimit")) <= 0,
        message:
            "app.api.apiGatewayRest.globalBurstLimit must be a positive number greater than 0.",
    },
    {
        id: "api-burst-ge-rate",
        severity: "error",
        fieldPaths: [
            "app.api.apiGatewayRest.globalBurstLimit",
            "app.api.apiGatewayRest.globalRateLimit",
        ],
        appliesWhen: (c) =>
            Number(g(c, "app.api.apiGatewayRest.globalBurstLimit")) <
            Number(g(c, "app.api.apiGatewayRest.globalRateLimit")),
        message:
            "app.api.apiGatewayRest.globalBurstLimit must be greater than or equal to globalRateLimit.",
    },
    {
        id: "api-endpoint-type-valid",
        severity: "error",
        fieldPaths: ["app.api.apiGatewayRest.endpointType"],
        // An absent endpointType is backfilled to "REGIONAL" before config.ts checks it.
        appliesWhen: (c) => {
            const type = g(c, "app.api.apiGatewayRest.endpointType");
            if (isAbsent(type)) return false;
            return type !== "REGIONAL" && type !== "PRIVATE";
        },
        message: "app.api.apiGatewayRest.endpointType must be 'REGIONAL' or 'PRIVATE'.",
    },

    // ----- PRIVATE API endpoint topology (config.ts: the `endpointType === "PRIVATE"` block) -----
    //
    // A PRIVATE API is reachable only from inside the VPC, so it needs the VPC, an execute-api
    // interface endpoint, and an ALB in non-public subnets to front it. Each condition is a separate
    // rule so the marker lands on the field the operator would change.
    {
        id: "api-private-requires-vpc",
        severity: "error",
        fieldPaths: ["app.api.apiGatewayRest.endpointType", "app.useGlobalVpc.enabled"],
        appliesWhen: (c) =>
            g(c, "app.api.apiGatewayRest.endpointType") === "PRIVATE" &&
            !g(c, "app.useGlobalVpc.enabled"),
        message:
            "app.api.apiGatewayRest.endpointType 'PRIVATE' requires app.useGlobalVpc.enabled to be true.",
    },
    {
        id: "api-private-requires-vpc-endpoint",
        severity: "error",
        fieldPaths: [
            "app.api.apiGatewayRest.endpointType",
            "app.useGlobalVpc.addVpcEndpoints",
            "app.api.apiGatewayRest.optionalExternalPrivateApigVPCEId",
        ],
        appliesWhen: (c) =>
            g(c, "app.api.apiGatewayRest.endpointType") === "PRIVATE" &&
            !g(c, "app.useGlobalVpc.addVpcEndpoints") &&
            isUnset(g(c, "app.api.apiGatewayRest.optionalExternalPrivateApigVPCEId")),
        message:
            "app.api.apiGatewayRest.endpointType 'PRIVATE' requires an execute-api interface VPC endpoint. Set app.useGlobalVpc.addVpcEndpoints to true to have VAMS create one, or supply app.api.apiGatewayRest.optionalExternalPrivateApigVPCEId with an existing endpoint id.",
    },
    {
        id: "api-private-incompatible-with-cloudfront",
        severity: "error",
        fieldPaths: ["app.api.apiGatewayRest.endpointType", "app.useCloudFront.enabled"],
        appliesWhen: (c) =>
            g(c, "app.api.apiGatewayRest.endpointType") === "PRIVATE" &&
            g(c, "app.useCloudFront.enabled"),
        message:
            "app.api.apiGatewayRest.endpointType 'PRIVATE' is incompatible with public CloudFront. Use ALB/VPC fronting instead.",
    },
    {
        id: "api-private-requires-alb",
        severity: "error",
        fieldPaths: ["app.api.apiGatewayRest.endpointType", "app.useAlb.enabled"],
        appliesWhen: (c) =>
            g(c, "app.api.apiGatewayRest.endpointType") === "PRIVATE" &&
            !g(c, "app.useAlb.enabled"),
        message:
            "app.api.apiGatewayRest.endpointType 'PRIVATE' requires app.useAlb.enabled to be true — a private API must be fronted by the ALB.",
    },
    {
        id: "api-private-requires-private-alb-subnets",
        severity: "error",
        fieldPaths: ["app.api.apiGatewayRest.endpointType", "app.useAlb.usePublicSubnet"],
        appliesWhen: (c) =>
            g(c, "app.api.apiGatewayRest.endpointType") === "PRIVATE" &&
            g(c, "app.useAlb.usePublicSubnet"),
        message:
            "app.api.apiGatewayRest.endpointType 'PRIVATE' requires app.useAlb.usePublicSubnet to be false. A public-subnet ALB would expose an internet-facing path to the private API.",
    },
    {
        id: "api-regional-vpce-unused-warn",
        severity: "warning",
        fieldPaths: [
            "app.api.apiGatewayRest.endpointType",
            "app.api.apiGatewayRest.optionalExternalPrivateApigVPCEId",
        ],
        appliesWhen: (c) =>
            g(c, "app.api.apiGatewayRest.endpointType") !== "PRIVATE" &&
            !isUnset(g(c, "app.api.apiGatewayRest.optionalExternalPrivateApigVPCEId")),
        message:
            "app.api.apiGatewayRest.optionalExternalPrivateApigVPCEId is set but will not be used. It applies only to a PRIVATE endpoint; a REGIONAL endpoint is public and does not route through a VPC endpoint.",
    },

    // ----- API integration timeout
    // (config.ts: "apiGatewayTimeoutTime must be a whole number of") -----
    {
        id: "api-timeout-range",
        severity: "error",
        fieldPaths: ["app.api.apiGatewayRest.apiGatewayTimeoutTime"],
        appliesWhen: (c) => {
            const t = g(c, "app.api.apiGatewayRest.apiGatewayTimeoutTime");
            if (t === undefined || t === null || t === "") return false;
            const n = Number(t);
            return !Number.isInteger(n) || n < 29 || n > 300;
        },
        message:
            "app.api.apiGatewayRest.apiGatewayTimeoutTime must be a whole number of seconds between 29 and 300.",
    },
    {
        id: "api-timeout-quota-notice",
        severity: "warning",
        fieldPaths: ["app.api.apiGatewayRest.apiGatewayTimeoutTime"],
        appliesWhen: (c) => Number(g(c, "app.api.apiGatewayRest.apiGatewayTimeoutTime")) > 29,
        message:
            "An integration timeout above 29 seconds requires an approved account-level increase to the Amazon API Gateway 'Integration timeout' quota (L-E5AE38E3) in the deployment Region. Request the increase before deploying, otherwise the deployment fails.",
    },

    // ----- REST API custom domain (config.ts: "REST API custom domain. A Regional custom domain name") -----
    {
        id: "api-custom-domain-fields",
        severity: "error",
        fieldPaths: [
            "app.api.apiGatewayRest.customDomain.domainHost",
            "app.api.apiGatewayRest.customDomain.certificateArn",
        ],
        appliesWhen: (c) =>
            !!g(c, "app.api.apiGatewayRest.customDomain.enabled") &&
            (isUnset(g(c, "app.api.apiGatewayRest.customDomain.domainHost")) ||
                isUnset(g(c, "app.api.apiGatewayRest.customDomain.certificateArn"))),
        message:
            "app.api.apiGatewayRest.customDomain.enabled requires app.api.apiGatewayRest.customDomain.domainHost and app.api.apiGatewayRest.customDomain.certificateArn.",
    },
    {
        id: "api-custom-domain-host-format",
        severity: "error",
        fieldPaths: ["app.api.apiGatewayRest.customDomain.domainHost"],
        appliesWhen: (c) => {
            if (!g(c, "app.api.apiGatewayRest.customDomain.enabled")) return false;
            const host = g(c, "app.api.apiGatewayRest.customDomain.domainHost");
            const cert = g(c, "app.api.apiGatewayRest.customDomain.certificateArn");
            // Checked once both required fields are present (config.ts checks them first).
            if (isUnset(host) || isUnset(cert)) return false;
            return typeof host !== "string" || !API_CUSTOM_DOMAIN_HOST_PATTERN.test(host);
        },
        message:
            "app.api.apiGatewayRest.customDomain.domainHost must be a lowercase host name with no scheme, port or path (for example api.example.com).",
    },
    // (config.ts: "the API custom domain needs a host of its own")
    {
        id: "api-custom-domain-host-conflict",
        severity: "error",
        fieldPaths: ["app.api.apiGatewayRest.customDomain.domainHost"],
        appliesWhen: (c) => {
            if (!g(c, "app.api.apiGatewayRest.customDomain.enabled")) return false;
            const host = g(c, "app.api.apiGatewayRest.customDomain.domainHost");
            const cert = g(c, "app.api.apiGatewayRest.customDomain.certificateArn");
            // Checked once the host has passed the checks before it (config.ts order).
            if (isUnset(host) || isUnset(cert)) return false;
            if (typeof host !== "string" || !API_CUSTOM_DOMAIN_HOST_PATTERN.test(host))
                return false;
            const webAppHosts = [
                g(c, "app.useCloudFront.enabled") && g(c, "app.useCloudFront.customDomain.enabled")
                    ? g(c, "app.useCloudFront.customDomain.domainHost")
                    : undefined,
                g(c, "app.useAlb.enabled") ? g(c, "app.useAlb.domainHost") : undefined,
            ];
            return webAppHosts.some(
                (webAppHost) =>
                    !isUnset(webAppHost) && String(webAppHost).toLowerCase() === host.toLowerCase()
            );
        },
        message:
            "app.api.apiGatewayRest.customDomain.domainHost must differ from the web application's host (app.useCloudFront.customDomain.domainHost or app.useAlb.domainHost).",
    },
    // (config.ts: "customDomain.optionalHostedZoneId must be")
    {
        id: "api-custom-domain-hosted-zone-id-format",
        severity: "error",
        fieldPaths: ["app.api.apiGatewayRest.customDomain.optionalHostedZoneId"],
        appliesWhen: (c) => {
            if (!g(c, "app.api.apiGatewayRest.customDomain.enabled")) return false;
            const host = g(c, "app.api.apiGatewayRest.customDomain.domainHost");
            const cert = g(c, "app.api.apiGatewayRest.customDomain.certificateArn");
            if (isUnset(host) || isUnset(cert)) return false;
            const zone = g(c, "app.api.apiGatewayRest.customDomain.optionalHostedZoneId");
            if (isUnset(zone)) return false;
            return typeof zone !== "string" || !ROUTE53_HOSTED_ZONE_ID_PATTERN.test(zone);
        },
        message:
            "app.api.apiGatewayRest.customDomain.optionalHostedZoneId must be an Amazon Route 53 hosted zone ID such as Z0123456789ABCDEFGHIJ (no /hostedzone/ prefix), or empty.",
    },
    {
        id: "api-custom-domain-private-endpoint",
        severity: "error",
        fieldPaths: [
            "app.api.apiGatewayRest.customDomain.enabled",
            "app.api.apiGatewayRest.endpointType",
        ],
        appliesWhen: (c) =>
            !!g(c, "app.api.apiGatewayRest.customDomain.enabled") &&
            g(c, "app.api.apiGatewayRest.endpointType") === "PRIVATE",
        message:
            "app.api.apiGatewayRest.customDomain.enabled is not supported with app.api.apiGatewayRest.endpointType 'PRIVATE'. The custom domain is a Regional (public) domain name; a private API is reached through its VPC endpoint.",
    },
    {
        id: "api-custom-domain-partition",
        severity: "error",
        fieldPaths: ["app.api.apiGatewayRest.customDomain.enabled", "env.region"],
        appliesWhen: (c) => {
            if (!g(c, "app.api.apiGatewayRest.customDomain.enabled")) return false;
            const partition = partitionForRegionName(g(c, "env.region"));
            return partition !== undefined && !API_CUSTOM_DOMAIN_PARTITIONS.includes(partition);
        },
        message:
            "app.api.apiGatewayRest.customDomain.enabled is supported in the aws and aws-us-gov partitions only. Set app.api.apiGatewayRest.customDomain.enabled to false for this Region.",
    },
    {
        id: "api-custom-domain-cert-region",
        severity: "error",
        fieldPaths: ["app.api.apiGatewayRest.customDomain.certificateArn", "env.region"],
        appliesWhen: (c) => {
            if (!g(c, "app.api.apiGatewayRest.customDomain.enabled")) return false;
            const host = g(c, "app.api.apiGatewayRest.customDomain.domainHost");
            const cert = g(c, "app.api.apiGatewayRest.customDomain.certificateArn");
            if (isUnset(host) || isUnset(cert)) return false;
            const match = typeof cert === "string" ? ACM_CERTIFICATE_ARN_PATTERN.exec(cert) : null;
            if (!match) return true;
            // The Region comparison needs env.region, which can also come from CDK context or the
            // environment at deploy time; with it unset only the ARN format is checked here.
            const region = g(c, "env.region");
            if (isUnset(region) || typeof region !== "string") return false;
            return match[1] !== partitionForRegionName(region) || match[2] !== region;
        },
        message:
            "app.api.apiGatewayRest.customDomain.certificateArn must be an ACM certificate ARN in the deployment Region. A Regional custom domain name uses a certificate from its own Region.",
    },

    // ----- Presigned URL timeout
    // (config.ts: "presignedUrlTimeoutSeconds should be a whole number of") -----
    {
        id: "presigned-url-timeout-range",
        severity: "warning",
        fieldPaths: ["app.authProvider.presignedUrlTimeoutSeconds"],
        appliesWhen: (c) => {
            const t = g(c, "app.authProvider.presignedUrlTimeoutSeconds");
            if (!t) return false; // getConfig() falls back to the environment variable or 86400
            const s = String(t);
            return !/^\d+$/.test(s) || Number(s) < 1 || Number(s) > 604800;
        },
        message:
            "app.authProvider.presignedUrlTimeoutSeconds should be a whole number of seconds between 1 and 604800 (7 days, the longest an Amazon S3 presigned URL can be signed for). With another value the presigned URLs VAMS returns for downloads, streams, uploads and exports fail.",
    },

    // ----- Cognito token timeout
    // (config.ts: "credTokenTimeoutSeconds should be a whole") -----
    {
        id: "cred-token-timeout-range",
        severity: "warning",
        fieldPaths: ["app.authProvider.useCognito.credTokenTimeoutSeconds"],
        // getConfig() warns only with Amazon Cognito enabled, the only case that builds the web app
        // client, and reads the value as the client does, as Number() does.
        appliesWhen: (c) => {
            if (!g(c, "app.authProvider.useCognito.enabled")) return false;
            const t = g(c, "app.authProvider.useCognito.credTokenTimeoutSeconds");
            if (!t) return false; // getConfig() falls back to the environment variable or 3600
            const n = Number(t);
            return !Number.isInteger(n) || n < 300 || n > 86400 || n % 60 !== 0;
        },
        message:
            "app.authProvider.useCognito.credTokenTimeoutSeconds should be a whole number of minutes, in seconds, from 300 to 86400: 5 minutes to 1 day (the Amazon Cognito limit), in whole minutes (the VAMS web app client sets the lifetimes in minutes). With another value the synthesis stops at the web app client.",
    },

    // ----- IP ranges (config.ts: "Validate IP ranges configuration") -----
    {
        // An unset value is backfilled to []; any other value that is not an array is rejected,
        // since the authorizer refuses every request for a list it cannot read as an array.
        id: "ip-ranges-array",
        severity: "error",
        fieldPaths: ["app.authProvider.authorizerOptions.allowedIpRanges"],
        appliesWhen: (c) => {
            const ranges = g(c, "app.authProvider.authorizerOptions.allowedIpRanges");
            return ranges !== undefined && ranges !== null && !Array.isArray(ranges);
        },
        message:
            "app.authProvider.authorizerOptions.allowedIpRanges must be an array of [min, max] IP address ranges ([] for no restriction).",
    },
    {
        id: "ip-range-shape",
        severity: "error",
        fieldPaths: ["app.authProvider.authorizerOptions.allowedIpRanges"],
        appliesWhen: (c) => {
            const ranges = g(c, "app.authProvider.authorizerOptions.allowedIpRanges");
            if (!Array.isArray(ranges)) return false;
            return ranges.some((r: unknown) => !Array.isArray(r) || r.length !== 2);
        },
        message: "Each IP range must be an array of exactly 2 IP addresses [min, max].",
    },
    {
        // IPv6 is supported: the authorizer compares numerically with Python's `ipaddress`, so an
        // IPv6 range is expressible and matches. An IPv4-only pattern here rejected a configuration
        // the deployment accepts.
        id: "ip-range-format",
        severity: "error",
        fieldPaths: ["app.authProvider.authorizerOptions.allowedIpRanges"],
        appliesWhen: (c) => {
            const ranges = g(c, "app.authProvider.authorizerOptions.allowedIpRanges");
            if (!Array.isArray(ranges)) return false;
            return ranges.some(
                (r: any) =>
                    Array.isArray(r) &&
                    r.length === 2 &&
                    (ipAddressFamily(r[0]) === undefined || ipAddressFamily(r[1]) === undefined)
            );
        },
        message:
            'Each allowed IP range endpoint must be an IPv4 or IPv6 literal, for example ["192.168.1.1", "192.168.1.255"] or ["2001:db8::", "2001:db8::ffff"]. A CIDR, a zone index, or a hostname is rejected.',
    },
    {
        // A mixed pair has no ordering, so the authorizer refuses to compare it and the entry admits
        // nobody. Rejecting it at authoring time is what stops a range that silently never matches.
        id: "ip-range-family",
        severity: "error",
        fieldPaths: ["app.authProvider.authorizerOptions.allowedIpRanges"],
        appliesWhen: (c) => {
            const ranges = g(c, "app.authProvider.authorizerOptions.allowedIpRanges");
            if (!Array.isArray(ranges)) return false;
            return ranges.some((r: any) => {
                if (!Array.isArray(r) || r.length !== 2) return false;
                const min = ipAddressFamily(r[0]);
                const max = ipAddressFamily(r[1]);
                return min !== undefined && max !== undefined && min !== max;
            });
        },
        message:
            "Both ends of an allowed IP range must be the same address family. A mixed IPv4/IPv6 pair has no ordering and is ignored by the authorizer, so the range would admit nobody.",
    },

    // ----- Garnet Framework (config.ts: "Garnet Framework Configuration Validation") -----
    {
        id: "garnet-endpoint",
        severity: "error",
        fieldPaths: ["app.addons.useGarnetFramework.garnetApiEndpoint"],
        appliesWhen: (c) =>
            g(c, "app.addons.useGarnetFramework.enabled") &&
            isUnset(g(c, "app.addons.useGarnetFramework.garnetApiEndpoint")),
        message: "Garnet Framework requires garnetApiEndpoint when enabled.",
    },
    {
        id: "garnet-token",
        severity: "error",
        fieldPaths: ["app.addons.useGarnetFramework.garnetApiToken"],
        appliesWhen: (c) =>
            g(c, "app.addons.useGarnetFramework.enabled") &&
            isUnset(g(c, "app.addons.useGarnetFramework.garnetApiToken")),
        message: "Garnet Framework requires garnetApiToken when enabled.",
    },
    {
        id: "garnet-sqs",
        severity: "error",
        fieldPaths: ["app.addons.useGarnetFramework.garnetIngestionQueueSqsUrl"],
        appliesWhen: (c) =>
            g(c, "app.addons.useGarnetFramework.enabled") &&
            isUnset(g(c, "app.addons.useGarnetFramework.garnetIngestionQueueSqsUrl")),
        message: "Garnet Framework requires garnetIngestionQueueSqsUrl when enabled.",
    },
    {
        id: "garnet-endpoint-url",
        severity: "error",
        fieldPaths: ["app.addons.useGarnetFramework.garnetApiEndpoint"],
        appliesWhen: (c) => {
            if (!g(c, "app.addons.useGarnetFramework.enabled")) return false;
            const endpoint = g(c, "app.addons.useGarnetFramework.garnetApiEndpoint");
            if (isUnset(endpoint)) return false; // covered by garnet-endpoint
            try {
                // eslint-disable-next-line no-new
                new URL(endpoint);
                return false;
            } catch {
                return true;
            }
        },
        message: "Garnet Framework garnetApiEndpoint must be a valid URL.",
    },
    {
        id: "garnet-sqs-format",
        severity: "error",
        fieldPaths: ["app.addons.useGarnetFramework.garnetIngestionQueueSqsUrl", "env.region"],
        appliesWhen: (c) => {
            if (!g(c, "app.addons.useGarnetFramework.enabled")) return false;
            const url = g(c, "app.addons.useGarnetFramework.garnetIngestionQueueSqsUrl");
            if (isUnset(url)) return false; // covered by garnet-sqs
            return !sqsUrlPattern(c).test(url);
        },
        message:
            "Garnet Framework garnetIngestionQueueSqsUrl must be a valid SQS URL for the deployment " +
            "partition (https://sqs.<region>.<dnsSuffix>/<account>/<queue>, e.g. amazonaws.com in the " +
            "commercial and GovCloud partitions, amazonaws.com.cn in China, amazonaws.eu in the EU Sovereign Cloud).",
    },

    // ----- Physna Sync (config.ts: "Physna Sync Configuration Validation") -----
    {
        id: "physna-tenant-uuid",
        severity: "error",
        fieldPaths: ["app.addons.usePhysnaSync.tenantId"],
        appliesWhen: (c) => {
            if (!g(c, "app.addons.usePhysnaSync.enabled")) return false;
            const tenant = g(c, "app.addons.usePhysnaSync.tenantId");
            return isUnset(tenant) || !UUID_PATTERN.test(tenant);
        },
        message: "Physna Sync requires tenantId to be a valid UUID when enabled.",
    },
    {
        id: "physna-apibaseendpoint-required",
        severity: "error",
        fieldPaths: ["app.addons.usePhysnaSync.apiBaseEndpoint"],
        appliesWhen: (c) =>
            g(c, "app.addons.usePhysnaSync.enabled") &&
            isUnset(g(c, "app.addons.usePhysnaSync.apiBaseEndpoint")),
        message: "Physna Sync requires apiBaseEndpoint when enabled.",
    },
    {
        id: "physna-apibaseendpoint-url",
        severity: "error",
        fieldPaths: ["app.addons.usePhysnaSync.apiBaseEndpoint"],
        appliesWhen: (c) => {
            if (!g(c, "app.addons.usePhysnaSync.enabled")) return false;
            const endpoint = g(c, "app.addons.usePhysnaSync.apiBaseEndpoint");
            if (isUnset(endpoint)) return false; // covered by physna-apibaseendpoint-required
            return !isValidUrl(endpoint);
        },
        message: "Physna Sync apiBaseEndpoint must be a valid URL.",
    },
    {
        id: "physna-apibaseendpoint-trailing-slash",
        severity: "error",
        fieldPaths: ["app.addons.usePhysnaSync.apiBaseEndpoint"],
        appliesWhen: (c) => {
            if (!g(c, "app.addons.usePhysnaSync.enabled")) return false;
            const endpoint = g(c, "app.addons.usePhysnaSync.apiBaseEndpoint");
            if (isUnset(endpoint) || !isValidUrl(endpoint)) return false; // ordered after the above
            return typeof endpoint === "string" && !endpoint.endsWith("/");
        },
        message: "Physna Sync apiBaseEndpoint must end with a trailing slash '/'.",
    },
    {
        id: "physna-authtokenendpoint-required",
        severity: "error",
        fieldPaths: ["app.addons.usePhysnaSync.authTokenEndpoint"],
        appliesWhen: (c) =>
            g(c, "app.addons.usePhysnaSync.enabled") &&
            isUnset(g(c, "app.addons.usePhysnaSync.authTokenEndpoint")),
        message: "Physna Sync requires authTokenEndpoint when enabled.",
    },
    {
        id: "physna-authtokenendpoint-url",
        severity: "error",
        fieldPaths: ["app.addons.usePhysnaSync.authTokenEndpoint"],
        appliesWhen: (c) => {
            if (!g(c, "app.addons.usePhysnaSync.enabled")) return false;
            const endpoint = g(c, "app.addons.usePhysnaSync.authTokenEndpoint");
            if (isUnset(endpoint)) return false; // covered by physna-authtokenendpoint-required
            return !isValidUrl(endpoint);
        },
        message: "Physna Sync authTokenEndpoint must be a valid URL.",
    },
    {
        id: "physna-authtype",
        severity: "error",
        fieldPaths: ["app.addons.usePhysnaSync.authType"],
        appliesWhen: (c) =>
            g(c, "app.addons.usePhysnaSync.enabled") &&
            g(c, "app.addons.usePhysnaSync.authType") !== "cognito",
        message: 'Physna Sync authType must be "cognito" (the only supported value).',
    },
    {
        id: "physna-credentials-required",
        severity: "error",
        fieldPaths: [
            "app.addons.usePhysnaSync.clientId",
            "app.addons.usePhysnaSync.clientSecret",
            "app.addons.usePhysnaSync.credentialsSecretArn",
        ],
        appliesWhen: (c) =>
            g(c, "app.addons.usePhysnaSync.enabled") &&
            !physnaHasSecretArn(c) &&
            !physnaHasInlineCreds(c),
        message:
            "Physna Sync requires credentials when enabled. Set both clientId and clientSecret, or credentialsSecretArn.",
    },
    {
        id: "physna-secretarn-format",
        severity: "error",
        fieldPaths: ["app.addons.usePhysnaSync.credentialsSecretArn"],
        appliesWhen: (c) => {
            if (!g(c, "app.addons.usePhysnaSync.enabled")) return false;
            if (!physnaHasSecretArn(c)) return false; // inline-credential path
            const arn = g(c, "app.addons.usePhysnaSync.credentialsSecretArn");
            return !SECRETSMANAGER_ARN_PATTERN.test(arn);
        },
        message: "Physna Sync credentialsSecretArn must be a valid AWS Secrets Manager secret ARN.",
    },

    // ===== Warnings (config.ts console.warn advisories) =====
    {
        id: "waf-disabled-warn",
        severity: "warning",
        fieldPaths: ["app.useWaf"],
        appliesWhen: (c) => !g(c, "app.useWaf"),
        message:
            "WAF is disabled. Ensure other firewall measures are in place to prevent illicit network access.",
    },
    {
        id: "alb-public-subnet-warn",
        severity: "warning",
        fieldPaths: ["app.useAlb.usePublicSubnet"],
        appliesWhen: (c) => g(c, "app.useAlb.enabled") && g(c, "app.useAlb.usePublicSubnet"),
        message:
            "ALB public subnets are enabled. This can expose your static website to the public internet — verify this is intended.",
    },
    {
        id: "vpc-no-endpoints-warn",
        severity: "warning",
        fieldPaths: ["app.useGlobalVpc.addVpcEndpoints"],
        appliesWhen: (c) =>
            g(c, "app.useGlobalVpc.enabled") && !g(c, "app.useGlobalVpc.addVpcEndpoints"),
        message:
            "Add VPC Endpoints is disabled. Ensure the VPC already has all required interface endpoints for VAMS to operate.",
    },
    {
        id: "vpc-all-lambdas-needs-ssm-endpoint-warn",
        severity: "warning",
        fieldPaths: ["app.useGlobalVpc.useForAllLambdas", "app.useGlobalVpc.addVpcEndpoints"],
        // config.ts: "requires an operator-managed SSM interface VPC endpoint". Every VAMS Lambda
        // resolves its resource names from SSM Parameter Store at cold start, so without that endpoint
        // an in-VPC deployment fails on the first request rather than at deploy.
        appliesWhen: (c) =>
            g(c, "app.useGlobalVpc.enabled") &&
            g(c, "app.useGlobalVpc.useForAllLambdas") &&
            !g(c, "app.useGlobalVpc.addVpcEndpoints"),
        message:
            "useGlobalVpc.useForAllLambdas with addVpcEndpoints=false requires an operator-managed SSM interface VPC endpoint (com.amazonaws.<region>.ssm). All VAMS Lambda functions resolve resource names from SSM Parameter Store at cold start and fail without it.",
    },
    {
        id: "auth-userpassword-warn",
        severity: "warning",
        fieldPaths: ["app.authProvider.useCognito.useUserPasswordAuthFlow"],
        appliesWhen: (c) =>
            g(c, "app.authProvider.useCognito.enabled") &&
            g(c, "app.authProvider.useCognito.useUserPasswordAuthFlow"),
        message:
            "Cognito USER_PASSWORD_AUTH flow is enabled (non-SRP). This may be flagged as a security finding in some environments.",
    },
    {
        id: "cognito-legacy-groups-attribute-unset-warn",
        severity: "warning",
        fieldPaths: ["app.authProvider.useCognito.retainLegacyGroupsAttribute"],
        // config.ts: "app.authProvider.useCognito.retainLegacyGroupsAttribute is not set, so it
        // defaults to true". getConfig() applies the default and warns only when Cognito is enabled.
        appliesWhen: (c) =>
            g(c, "app.authProvider.useCognito.enabled") &&
            g(c, "app.authProvider.useCognito.retainLegacyGroupsAttribute") == undefined,
        message:
            "useCognito.retainLegacyGroupsAttribute is not set, so it defaults to true and the user pool declares the custom:groups attribute. That is right only for a user pool first created before v2.6.6, which already declares it. A deployment created on v2.6.6 or later, and a new deployment, must set it to false, because Amazon Cognito rejects the attribute name: adding it to a user pool created without it fails the update, and creating a user pool with it fails.",
    },
    ...additionalTokenAudienceRules(
        "app.authProvider.useCognito",
        "cognito",
        "useCognito.enabled",
        "the web app client"
    ),
    ...additionalTokenAudienceRules(
        "app.authProvider.useExternalOAuthIdp",
        "external",
        "useExternalOAuthIdp.enabled",
        "lambdaAuthorizorJWTAudience"
    ),
    {
        id: "external-vpc-context-warn",
        severity: "warning",
        fieldPaths: ["app.useGlobalVpc.optionalExternalVpcId", "env.loadContextIgnoreVPCStacks"],
        appliesWhen: (c) => hasExternalVpc(c) && !g(c, "env.loadContextIgnoreVPCStacks"),
        message:
            "Importing an external VPC/subnets: if you hit VPC/subnet lookup errors, synthesize first with loadContextIgnoreVPCStacks enabled.",
    },
    {
        id: "garnet-no-opensearch-warn",
        severity: "warning",
        fieldPaths: ["app.addons.useGarnetFramework.enabled"],
        appliesWhen: (c) =>
            g(c, "app.addons.useGarnetFramework.enabled") &&
            !g(c, "app.openSearch.useServerless.enabled") &&
            !g(c, "app.openSearch.useProvisioned.enabled"),
        message:
            "Garnet Framework is enabled but OpenSearch is disabled. Garnet indexing works independently of VAMS search.",
    },

    // ----- OpenSearch Serverless generation + OCU bounds
    // (config.ts: "NEXTGEN collection groups require standby replicas" through "OCU bounds must be
    // non-negative integers") -----
    {
        id: "aoss-nextgen-not-in-govcloud",
        severity: "error",
        fieldPaths: [
            "app.openSearch.useServerless.enabled",
            "app.openSearch.useServerless.nextGen",
            "app.govCloud.enabled",
        ],
        appliesWhen: (c) =>
            g(c, "app.openSearch.useServerless.enabled") &&
            g(c, "app.openSearch.useServerless.nextGen") &&
            g(c, "app.govCloud.enabled"),
        message:
            "openSearch.useServerless.nextGen is not supported when app.govCloud.enabled is true (GovCloud and EU Sovereign Cloud). Set nextGen to false for these partitions.",
    },
    {
        id: "aoss-serverless-not-in-eusovereign",
        severity: "error",
        fieldPaths: ["app.openSearch.useServerless.enabled", "env.region"],
        // Keyed on the region's partition rather than app.govCloud.enabled: GovCloud supports
        // OpenSearch Serverless, only the EU Sovereign Cloud (aws-eusc) does not.
        appliesWhen: (c) =>
            g(c, "app.openSearch.useServerless.enabled") &&
            partitionForRegionName(g(c, "env.region")) === "aws-eusc",
        message:
            "openSearch.useServerless is not supported in the EU Sovereign Cloud (aws-eusc). Set useServerless.enabled to false and use openSearch.useProvisioned instead.",
    },
    {
        id: "aoss-nextgen-requires-standby-replicas",
        severity: "error",
        fieldPaths: [
            "app.openSearch.useServerless.enabled",
            "app.openSearch.useServerless.nextGen",
            "app.openSearch.useServerless.enableStandbyReplicas",
        ],
        appliesWhen: (c) =>
            g(c, "app.openSearch.useServerless.enabled") &&
            g(c, "app.openSearch.useServerless.nextGen") &&
            !g(c, "app.openSearch.useServerless.enableStandbyReplicas"),
        message:
            "openSearch.useServerless.nextGen requires enableStandbyReplicas to be true. NEXTGEN collection groups do not support disabled standby replicas.",
    },
    {
        id: "aoss-scale-to-zero-requires-nextgen",
        severity: "error",
        fieldPaths: [
            "app.openSearch.useServerless.enabled",
            "app.openSearch.useServerless.nextGen",
            "app.openSearch.useServerless.minIndexingOcu",
            "app.openSearch.useServerless.minSearchOcu",
        ],
        appliesWhen: (c) =>
            g(c, "app.openSearch.useServerless.enabled") &&
            !g(c, "app.openSearch.useServerless.nextGen") &&
            (g(c, "app.openSearch.useServerless.minIndexingOcu") === 0 ||
                g(c, "app.openSearch.useServerless.minSearchOcu") === 0),
        message:
            "A minimum OCU of 0 (scale-to-zero) requires next-gen Serverless. Set nextGen to true, or set minIndexingOcu and minSearchOcu to 1 or greater.",
    },
    {
        id: "aoss-ocu-values-allowed",
        severity: "error",
        fieldPaths: OCU_FIELD_PATHS,
        appliesWhen: (c) =>
            g(c, "app.openSearch.useServerless.enabled") &&
            OCU_FIELD_PATHS.some((p) => !isAllowedOcu(g(c, p))),
        message:
            "Each OpenSearch Serverless OCU value must be a non-negative integer and one of 0, 2, 4, 8, 16, or any multiple of 16.",
    },
    {
        id: "aoss-max-ocu-at-least-one",
        severity: "error",
        fieldPaths: [
            "app.openSearch.useServerless.enabled",
            "app.openSearch.useServerless.maxIndexingOcu",
            "app.openSearch.useServerless.maxSearchOcu",
        ],
        appliesWhen: (c) =>
            g(c, "app.openSearch.useServerless.enabled") &&
            (Number(g(c, "app.openSearch.useServerless.maxIndexingOcu")) < 1 ||
                Number(g(c, "app.openSearch.useServerless.maxSearchOcu")) < 1),
        message:
            "openSearch.useServerless.maxIndexingOcu and maxSearchOcu must each be 1 or greater — a maximum of 0 would leave the collection with no capacity.",
    },
    {
        id: "aoss-max-ocu-not-below-min",
        severity: "error",
        fieldPaths: OCU_FIELD_PATHS,
        appliesWhen: (c) =>
            g(c, "app.openSearch.useServerless.enabled") &&
            (Number(g(c, "app.openSearch.useServerless.maxIndexingOcu")) <
                Number(g(c, "app.openSearch.useServerless.minIndexingOcu")) ||
                Number(g(c, "app.openSearch.useServerless.maxSearchOcu")) <
                    Number(g(c, "app.openSearch.useServerless.minSearchOcu"))),
        message:
            "Each OpenSearch Serverless maximum OCU must be greater than or equal to its matching minimum (maxIndexingOcu >= minIndexingOcu, maxSearchOcu >= minSearchOcu).",
    },

    // ----- OpenSearch Serverless network access
    // (config.ts: "cannot use a public OpenSearch Serverless collection", "Public Serverless in
    // GovCloud/EU Sovereign Cloud is allowed but not recommended", "will deploy WITHOUT its
    // data-plane VPC endpoint") -----
    {
        id: "aoss-public-with-all-lambdas-in-vpc",
        severity: "error",
        fieldPaths: [
            "app.openSearch.useServerless.enabled",
            "app.openSearch.useServerless.allowPublic",
            "app.useGlobalVpc.useForAllLambdas",
        ],
        appliesWhen: (c) =>
            g(c, "app.openSearch.useServerless.enabled") &&
            g(c, "app.openSearch.useServerless.allowPublic") &&
            g(c, "app.useGlobalVpc.enabled") &&
            g(c, "app.useGlobalVpc.useForAllLambdas"),
        message:
            "A deployment that places all Lambdas behind the VPC (useGlobalVpc.enabled and useForAllLambdas both true) cannot use a public OpenSearch Serverless collection. Set openSearch.useServerless.allowPublic to false to place the collection behind a VPC endpoint.",
    },
    {
        id: "aoss-public-in-restricted-partition-warn",
        severity: "warning",
        fieldPaths: ["app.openSearch.useServerless.allowPublic", "app.govCloud.enabled"],
        appliesWhen: (c) =>
            g(c, "app.openSearch.useServerless.enabled") &&
            g(c, "app.openSearch.useServerless.allowPublic") &&
            g(c, "app.govCloud.enabled"),
        message:
            "A public OpenSearch Serverless collection (allowPublic=true) is not recommended for GovCloud or EU Sovereign Cloud deployments. Consider setting allowPublic to false.",
    },
    {
        id: "aoss-private-nextgen-deferred-endpoint-warn",
        severity: "warning",
        fieldPaths: [
            "app.openSearch.useServerless.allowPublic",
            "app.openSearch.useServerless.nextGen",
            "app.useGlobalVpc.addVpcEndpoints",
        ],
        // A private NEXTGEN collection is reached through a standard EC2 interface endpoint, which
        // VAMS creates only when addVpcEndpoints is true. Without it the deployment comes up with no
        // data-plane endpoint, no network access policy, and no index mappings, and nothing else says so.
        appliesWhen: (c) =>
            g(c, "app.openSearch.useServerless.enabled") &&
            !g(c, "app.openSearch.useServerless.allowPublic") &&
            g(c, "app.openSearch.useServerless.nextGen") &&
            !g(c, "app.useGlobalVpc.addVpcEndpoints"),
        message:
            "A private next-gen OpenSearch Serverless collection (allowPublic=false, nextGen=true) with useGlobalVpc.addVpcEndpoints=false deploys WITHOUT its data-plane VPC endpoint and network access policy, and index creation is skipped. Create the com.amazonaws.<region>.aoss-data interface endpoint and a matching network access policy naming it in SourceVPCEs, then set openSearch.useServerless.deployDeferredIndexSchema to true for one deployment and reindex.",
    },

    // ----- Marketplace container images (config.ts: "is enabled but ecrContainerImageURI is not set to a real image") -----
    ...(
        [
            [
                "rapidpipeline-ecs",
                "app.pipelines.useRapidPipeline.useEcs",
                "useRapidPipeline.useEcs",
            ],
            [
                "rapidpipeline-eks",
                "app.pipelines.useRapidPipeline.useEks",
                "useRapidPipeline.useEks",
            ],
            ["model-ops", "app.pipelines.useModelOps", "useModelOps"],
        ] as const
    ).map(([slug, base, label]) => ({
        id: `container-image-placeholder-${slug}`,
        severity: "error" as const,
        fieldPaths: [`${base}.ecrContainerImageURI`],
        appliesWhen: (c: ConfigShape) => {
            if (!g(c, `${base}.enabled`)) return false;
            const uri = String(g(c, `${base}.ecrContainerImageURI`) ?? "");
            return (
                isBlank(uri) ||
                ["<ACCOUNTID>", "<REGION>", "<ECR-REPOSITORY>", "<IMAGE-ID>", "<IMAGE-TAG>"].some(
                    (token) => uri.includes(token)
                )
            );
        },
        message: `${label} is enabled but ecrContainerImageURI is still empty or holds the template placeholder. Subscribe to the AWS Marketplace container and set the image URI, or disable the pipeline.`,
    })),

    // ----- Retired pipeline blocks (config.ts: "is not a supported configuration option") -----
    // Only a block whose enabled is exactly true fails; a disabled block, or one without enabled, is
    // ignored by getConfig() and passes here too.
    {
        id: "retired-pipeline-keys",
        severity: "error",
        fieldPaths: ["app.pipelines.useSystemGenAiMetadata.enabled"],
        appliesWhen: (c) =>
            g(c, "app.pipelines.useGenAiMetadata3dLabeling.enabled") === true ||
            g(c, "app.pipelines.useConversionCadMeshMetadataExtraction.enabled") === true,
        message:
            "An enabled app.pipelines.useGenAiMetadata3dLabeling or app.pipelines.useConversionCadMeshMetadataExtraction block is not a supported configuration option; the pipelines they configured are replaced by app.pipelines.useSystemGenAiMetadata. Set the block's enabled to false or remove it (see Update the solution, v2.6 to v2.7).",
    },

    // ----- System GenAI metadata pipeline
    // (config.ts: "pipelines.useSystemGenAiMetadata is enabled with useGenAiAnalysis but
    // bedrockModels.analysisModelId is empty",
    // "lambdaLimits.${field} must be a positive integer") -----
    // The analysis model is required by the GenAI layer only: an attributes-only pipeline
    // (useGenAiAnalysis false, the EU Sovereign preset) names none. useGenAiAnalysis is absent-as-true.
    {
        id: "system-genai-analysis-model-id",
        severity: "error",
        fieldPaths: [
            "app.pipelines.useSystemGenAiMetadata.bedrockModels.analysisModelId",
            "app.pipelines.useSystemGenAiMetadata.useGenAiAnalysis",
        ],
        appliesWhen: (c) =>
            !!g(c, "app.pipelines.useSystemGenAiMetadata.enabled") &&
            g(c, "app.pipelines.useSystemGenAiMetadata.useGenAiAnalysis") !== false &&
            isBlank(g(c, "app.pipelines.useSystemGenAiMetadata.bedrockModels.analysisModelId")),
        message:
            "useSystemGenAiMetadata with the GenAI analysis on requires bedrockModels.analysisModelId: a vision-capable model id or inference profile available in this partition and Region. Set useGenAiAnalysis to false for an attributes-only pipeline (the EU Sovereign Cloud preset ships that way because no model is verified there).",
    },
    // (config.ts validateSystemGenAiModelId: "is an ARN", "which is not an Amazon Bedrock model id",
    // "cross-Region inference-profile prefix exists only in the", "verify that this inference profile
    // exists in your") -----
    // One rule per field and outcome. The analysis and text models are checked while the GenAI layer is
    // on (the text model only when set); the embedding model whenever the pipeline is enabled and the id
    // is set, because the embedding function is granted it either way. The partition rules are keyed on
    // the partition the configured region resolves to; `env.partition` is derived at synth and is not
    // part of config.json.
    ...(
        [
            ["analysis", "analysisModelId", true],
            ["text", "textModelId", true],
            ["embedding", "embeddingModelId", false],
        ] as const
    ).flatMap(([name, field, needsGenAi]): Rule[] => {
        const path = `app.pipelines.useSystemGenAiMetadata.bedrockModels.${field}`;
        const checked = (c: ConfigShape): string | undefined => {
            if (!g(c, "app.pipelines.useSystemGenAiMetadata.enabled")) return undefined;
            if (
                needsGenAi &&
                g(c, "app.pipelines.useSystemGenAiMetadata.useGenAiAnalysis") === false
            )
                return undefined;
            const id = g(c, path);
            return typeof id === "string" && id.trim() !== "" ? id : undefined;
        };
        const issue = (c: ConfigShape) => {
            const id = checked(c);
            return id === undefined
                ? undefined
                : systemGenAiModelIdIssue(id, partitionForRegionName(g(c, "env.region")));
        };
        return [
            {
                id: `system-genai-${name}-model-arn`,
                severity: "error",
                fieldPaths: [path],
                appliesWhen: (c) => issue(c) === "arn",
                message: `pipelines.useSystemGenAiMetadata.bedrockModels.${field} is an ARN. Set the foundation-model id or the system-defined cross-Region inference-profile id instead: each function is granted the model it names, so an application inference profile, provisioned throughput or imported model ARN is not supported.`,
            },
            {
                id: `system-genai-${name}-model-format`,
                severity: "error",
                fieldPaths: [path],
                appliesWhen: (c) => issue(c) === "format",
                message: `pipelines.useSystemGenAiMetadata.bedrockModels.${field} is not an Amazon Bedrock model id: expected provider.model with an optional :version, in lower case letters, digits, '.', '-' and '_', optionally behind a cross-Region inference-profile prefix, at most ${BEDROCK_MODEL_ID_MAX_LENGTH} characters.`,
            },
            {
                id: `system-genai-${name}-model-prefix-partition`,
                severity: "error",
                fieldPaths: [path, "env.region"],
                appliesWhen: (c) => issue(c) === "foreign-prefix",
                message: `pipelines.useSystemGenAiMetadata.bedrockModels.${field} carries a cross-Region inference-profile prefix from another partition: "us-gov." exists only in AWS GovCloud (US); "global.", "eu.", "apac.", "au.", "jp.", "in." and "ca." only in the commercial partition; "us." in the commercial partition, and in AWS GovCloud (US) with a warning. Use a model id or inference profile offered in the configured Region's partition.`,
            },
            {
                id: `system-genai-${name}-model-prefix-unverified`,
                severity: "warning",
                fieldPaths: [path, "env.region"],
                // The commercial "us." prefix in a GovCloud Region is accepted, not rejected: some model
                // cards list the GovCloud source Regions under it.
                appliesWhen: (c) => issue(c) === "unverified-prefix",
                message: `pipelines.useSystemGenAiMetadata.bedrockModels.${field} carries the commercial "us." cross-Region inference-profile prefix in an AWS GovCloud (US) Region. Verify that this inference profile exists in your GovCloud account before deploying; the GovCloud preset names the "us-gov." form.`,
            },
        ];
    }),
    {
        id: "system-genai-text-model-type",
        severity: "error",
        fieldPaths: ["app.pipelines.useSystemGenAiMetadata.bedrockModels.textModelId"],
        // null is the cleared text field and is backfilled to empty (the analysis model answers).
        appliesWhen: (c) => {
            if (!g(c, "app.pipelines.useSystemGenAiMetadata.enabled")) return false;
            if (g(c, "app.pipelines.useSystemGenAiMetadata.useGenAiAnalysis") === false)
                return false;
            const value = g(c, "app.pipelines.useSystemGenAiMetadata.bedrockModels.textModelId");
            return !isAbsent(value) && typeof value !== "string";
        },
        message:
            "pipelines.useSystemGenAiMetadata.bedrockModels.textModelId must be a model id string, or empty to use the analysis model.",
    },
    {
        id: "system-genai-anthropic-use-case-form",
        severity: "warning",
        fieldPaths: [
            "app.pipelines.useSystemGenAiMetadata.bedrockModels.analysisModelId",
            "app.pipelines.useSystemGenAiMetadata.bedrockModels.textModelId",
        ],
        // The condition is the ids alone: a disabled pipeline with an Anthropic id warns too.
        appliesWhen: (c) =>
            ["analysisModelId", "textModelId"].some((field) =>
                String(
                    g(c, `app.pipelines.useSystemGenAiMetadata.bedrockModels.${field}`) ?? ""
                ).includes("anthropic.")
            ),
        message:
            "The analysis or text model is an Anthropic model. Anthropic requires a one-time use-case form per AWS organization before the first invocation; until it is submitted, executions end FAILED with BedrockAccessDenied while file attributes are still written.",
    },
    // (config.ts: "analysisModelSupportsImages must be true or false",
    // "inference.maxTokens must be an integer between", "inference.temperature must be a number between
    // 0 and 1, or null") -----
    // Checked whenever the pipeline is enabled. An absent value is backfilled with its default; an
    // explicit null temperature means "send no temperature" and is valid.
    {
        id: "system-genai-analysis-model-supports-images",
        severity: "error",
        fieldPaths: [
            "app.pipelines.useSystemGenAiMetadata.bedrockModels.analysisModelSupportsImages",
        ],
        appliesWhen: (c) => {
            if (!g(c, "app.pipelines.useSystemGenAiMetadata.enabled")) return false;
            const value = g(
                c,
                "app.pipelines.useSystemGenAiMetadata.bedrockModels.analysisModelSupportsImages"
            );
            return !isAbsent(value) && typeof value !== "boolean";
        },
        message:
            "pipelines.useSystemGenAiMetadata.bedrockModels.analysisModelSupportsImages must be true or false.",
    },
    {
        id: "system-genai-inference-max-tokens",
        severity: "error",
        fieldPaths: ["app.pipelines.useSystemGenAiMetadata.bedrockModels.inference.maxTokens"],
        appliesWhen: (c) => {
            if (!g(c, "app.pipelines.useSystemGenAiMetadata.enabled")) return false;
            const value = g(
                c,
                "app.pipelines.useSystemGenAiMetadata.bedrockModels.inference.maxTokens"
            );
            if (isAbsent(value)) return false;
            return (
                typeof value !== "number" ||
                !Number.isInteger(value) ||
                value < SYSTEM_GENAI_MIN_MAX_TOKENS ||
                value > SYSTEM_GENAI_MAX_MAX_TOKENS
            );
        },
        message: `pipelines.useSystemGenAiMetadata.bedrockModels.inference.maxTokens must be an integer between ${SYSTEM_GENAI_MIN_MAX_TOKENS} and ${SYSTEM_GENAI_MAX_MAX_TOKENS}.`,
    },
    {
        id: "system-genai-inference-temperature",
        severity: "error",
        fieldPaths: ["app.pipelines.useSystemGenAiMetadata.bedrockModels.inference.temperature"],
        // undefined is backfilled with the default; null is valid. A cleared number field is "".
        appliesWhen: (c) => {
            if (!g(c, "app.pipelines.useSystemGenAiMetadata.enabled")) return false;
            const value = g(
                c,
                "app.pipelines.useSystemGenAiMetadata.bedrockModels.inference.temperature"
            );
            if (value === undefined || value === null) return false;
            return typeof value !== "number" || !Number.isFinite(value) || value < 0 || value > 1;
        },
        message:
            "pipelines.useSystemGenAiMetadata.bedrockModels.inference.temperature must be a number between 0 and 1, or null in config.json to send no temperature (for a model that rejects the parameter).",
    },
    // (config.ts: "a model that refuses a temperature") ----- With the GenAI layer on, a number with an
    // analysis or text model in BEDROCK_MODELS_WITHOUT_TEMPERATURE fails every analysis request.
    // applyDerived() writes null over the preset's 0.2 or a cleared field when such a model is chosen,
    // so this catches any other number.
    {
        id: "system-genai-temperature-refused-by-model",
        severity: "error",
        fieldPaths: [
            "app.pipelines.useSystemGenAiMetadata.bedrockModels.inference.temperature",
            "app.pipelines.useSystemGenAiMetadata.bedrockModels.analysisModelId",
            "app.pipelines.useSystemGenAiMetadata.bedrockModels.textModelId",
        ],
        appliesWhen: (c) =>
            !!g(c, "app.pipelines.useSystemGenAiMetadata.enabled") &&
            g(c, "app.pipelines.useSystemGenAiMetadata.useGenAiAnalysis") !== false &&
            typeof g(
                c,
                "app.pipelines.useSystemGenAiMetadata.bedrockModels.inference.temperature"
            ) === "number" &&
            (bedrockModelRejectsTemperature(
                g(c, "app.pipelines.useSystemGenAiMetadata.bedrockModels.analysisModelId")
            ) ||
                bedrockModelRejectsTemperature(
                    g(c, "app.pipelines.useSystemGenAiMetadata.bedrockModels.textModelId")
                )),
        message:
            'The analysis or text model refuses a temperature (Amazon Bedrock answers "`temperature` is deprecated for this model", so every analysis request fails). Clear pipelines.useSystemGenAiMetadata.bedrockModels.inference.temperature (the builder then writes null) or set it to null in config.json.',
    },
    ...(
        [
            ["system-genai-max-input-file-size", "maxInputFileSizeMb"],
            ["system-genai-max-point-cloud-points", "maxPointCloudPoints"],
        ] as const
    ).map(
        ([id, field]): Rule => ({
            id,
            severity: "error",
            fieldPaths: [`app.pipelines.useSystemGenAiMetadata.lambdaLimits.${field}`],
            appliesWhen: (c) => {
                if (!g(c, "app.pipelines.useSystemGenAiMetadata.enabled")) return false;
                const value = g(c, `app.pipelines.useSystemGenAiMetadata.lambdaLimits.${field}`);
                if (isAbsent(value)) return false; // getConfig() fills an absent limit with its default
                return typeof value !== "number" || !Number.isInteger(value) || value <= 0;
            },
            message: `pipelines.useSystemGenAiMetadata.lambdaLimits.${field} must be a positive integer.`,
        })
    ),
    {
        id: "system-genai-bedrock-guardrail-pair",
        severity: "error",
        fieldPaths: [
            "app.pipelines.useSystemGenAiMetadata.bedrockGuardrail.guardrailIdentifier",
            "app.pipelines.useSystemGenAiMetadata.bedrockGuardrail.guardrailVersion",
        ],
        // Both fields name one guardrail; the check is not gated on the pipeline state.
        appliesWhen: (c) =>
            !isBlank(
                g(c, "app.pipelines.useSystemGenAiMetadata.bedrockGuardrail.guardrailIdentifier")
            ) !==
            !isBlank(
                g(c, "app.pipelines.useSystemGenAiMetadata.bedrockGuardrail.guardrailVersion")
            ),
        message:
            "pipelines.useSystemGenAiMetadata.bedrockGuardrail requires both guardrailIdentifier and guardrailVersion, or neither.",
    },
    // (config.ts: "guardrailIdentifier must be the guardrail's 12-character id", "guardrailVersion must
    // be "DRAFT" or a published version number", "is enabled without a bedrockGuardrail")
    {
        id: "system-genai-guardrail-identifier-format",
        severity: "error",
        fieldPaths: ["app.pipelines.useSystemGenAiMetadata.bedrockGuardrail.guardrailIdentifier"],
        // The IAM grant composes the guardrail ARN from the id, so an ARN or a name here is a malformed
        // resource and every analysis call is denied. Not gated on the pipeline state, like the pair rule.
        appliesWhen: (c) => {
            const id = g(
                c,
                "app.pipelines.useSystemGenAiMetadata.bedrockGuardrail.guardrailIdentifier"
            );
            return !isBlank(id) && !/^[a-z0-9]{12}$/.test(String(id));
        },
        message:
            'pipelines.useSystemGenAiMetadata.bedrockGuardrail.guardrailIdentifier must be the guardrail\'s 12-character id (lowercase letters and digits, for example "kb4v3hkqvi6f"), not its ARN or name.',
    },
    {
        id: "system-genai-guardrail-version-format",
        severity: "error",
        fieldPaths: ["app.pipelines.useSystemGenAiMetadata.bedrockGuardrail.guardrailVersion"],
        appliesWhen: (c) => {
            const version = g(
                c,
                "app.pipelines.useSystemGenAiMetadata.bedrockGuardrail.guardrailVersion"
            );
            return !isBlank(version) && !/^(DRAFT|[1-9][0-9]{0,7})$/.test(String(version));
        },
        message:
            'pipelines.useSystemGenAiMetadata.bedrockGuardrail.guardrailVersion must be "DRAFT" or a published version number (for example "1").',
    },
    // (config.ts: "create.promptAttackInputStrength must be one of", "create.piiFilter must be one of",
    // "create.enabled is true while guardrailIdentifier names an operator-owned guardrail")
    {
        id: "system-genai-guardrail-prompt-attack-strength",
        severity: "error",
        fieldPaths: [
            "app.pipelines.useSystemGenAiMetadata.bedrockGuardrail.create.promptAttackInputStrength",
        ],
        // getConfig() fills an absent value with LOW, so only a present value outside the set fails.
        appliesWhen: (c) => {
            const strength = g(
                c,
                "app.pipelines.useSystemGenAiMetadata.bedrockGuardrail.create.promptAttackInputStrength"
            );
            return !isAbsent(strength) && !["LOW", "MEDIUM", "HIGH"].includes(String(strength));
        },
        message:
            'pipelines.useSystemGenAiMetadata.bedrockGuardrail.create.promptAttackInputStrength must be "LOW", "MEDIUM" or "HIGH".',
    },
    {
        id: "system-genai-guardrail-pii-filter",
        severity: "error",
        fieldPaths: ["app.pipelines.useSystemGenAiMetadata.bedrockGuardrail.create.piiFilter"],
        appliesWhen: (c) => {
            const filter = g(
                c,
                "app.pipelines.useSystemGenAiMetadata.bedrockGuardrail.create.piiFilter"
            );
            return !isAbsent(filter) && !["off", "anonymize", "block"].includes(String(filter));
        },
        message:
            'pipelines.useSystemGenAiMetadata.bedrockGuardrail.create.piiFilter must be "off", "anonymize" or "block".',
    },
    {
        id: "system-genai-guardrail-create-and-identifier",
        severity: "error",
        fieldPaths: [
            "app.pipelines.useSystemGenAiMetadata.bedrockGuardrail.create.enabled",
            "app.pipelines.useSystemGenAiMetadata.bedrockGuardrail.guardrailIdentifier",
        ],
        // The analysis functions carry one guardrail identifier, so the created guardrail and an
        // operator-owned one are exclusive. Not gated on the pipeline state, like the pair rule.
        appliesWhen: (c) =>
            g(c, "app.pipelines.useSystemGenAiMetadata.bedrockGuardrail.create.enabled") === true &&
            !isBlank(
                g(c, "app.pipelines.useSystemGenAiMetadata.bedrockGuardrail.guardrailIdentifier")
            ),
        message:
            "pipelines.useSystemGenAiMetadata.bedrockGuardrail.create.enabled is true while guardrailIdentifier names an operator-owned guardrail. Turn the created guardrail off to use the operator-owned one, or clear guardrailIdentifier and guardrailVersion.",
    },
    // (config.ts: "Every Amazon Bedrock call the system GenAI metadata pipeline makes carries a guardrail")
    {
        id: "system-genai-guardrail-required",
        severity: "error",
        fieldPaths: [
            "app.pipelines.useSystemGenAiMetadata.enabled",
            "app.pipelines.useSystemGenAiMetadata.useGenAiAnalysis",
            "app.vectorSearch.enabled",
            "app.pipelines.useSystemGenAiMetadata.bedrockGuardrail.create.enabled",
            "app.pipelines.useSystemGenAiMetadata.bedrockGuardrail.guardrailIdentifier",
        ],
        // The analysis Converse calls (GenAI layer on) and the screen of the embedded text (vector search
        // on) both go through the guardrail, in every partition. getConfig() fills an absent
        // create.enabled with true when no guardrail is named and an absent useGenAiAnalysis with true.
        appliesWhen: (c) => {
            if (!g(c, "app.pipelines.useSystemGenAiMetadata.enabled")) return false;
            const analysis = g(c, "app.pipelines.useSystemGenAiMetadata.useGenAiAnalysis");
            const analysisOn = isAbsent(analysis) ? true : analysis === true;
            const vectorOn = g(c, "app.vectorSearch.enabled") === true;
            if (!analysisOn && !vectorOn) return false;
            return (
                g(c, "app.pipelines.useSystemGenAiMetadata.bedrockGuardrail.create.enabled") ===
                    false &&
                isBlank(
                    g(
                        c,
                        "app.pipelines.useSystemGenAiMetadata.bedrockGuardrail.guardrailIdentifier"
                    )
                )
            );
        },
        message:
            "pipelines.useSystemGenAiMetadata.bedrockGuardrail creates no guardrail and names none, while the GenAI analysis or vector search sends file content to Amazon Bedrock. Turn on bedrockGuardrail.create.enabled, or create a guardrail with a prompt-attack input filter in this account and Region and set bedrockGuardrail.guardrailIdentifier and guardrailVersion.",
    },

    // ----- Vector search (config.ts: "Vector search runs on Amazon DynamoDB vector search and an Amazon
    // Bedrock embedding model", "app.vectorSearch.enabled requires app.pipelines.useSystemGenAiMetadata.enabled",
    // "vectorSearch.indexingConcurrency must be an integer between") -----
    {
        id: "vector-search-partition",
        severity: "error",
        fieldPaths: ["app.vectorSearch.enabled", "env.region"],
        // An allow-list (config.ts VECTOR_SEARCH_PARTITIONS): the European Sovereign Cloud has no DynamoDB
        // vector search, and China and the ISO partitions are unverified. Silent while the region is unset.
        appliesWhen: (c) => {
            if (!g(c, "app.vectorSearch.enabled")) return false;
            const partition = partitionForRegionName(g(c, "env.region"));
            return partition !== undefined && !VECTOR_SEARCH_PARTITIONS.includes(partition);
        },
        message:
            "Vector search (DynamoDB vector search with an Amazon Bedrock embedding model) is supported only in the commercial (aws) and AWS GovCloud (US) (aws-us-gov) partitions. Set app.vectorSearch.enabled to false in this Region's partition.",
    },
    {
        id: "vector-search-govcloud-model-access",
        severity: "warning",
        fieldPaths: ["app.vectorSearch.enabled", "app.govCloud.enabled"],
        appliesWhen: (c) => !!g(c, "app.vectorSearch.enabled") && !!g(c, "app.govCloud.enabled"),
        message:
            "Vector search in a GovCloud deployment: Amazon Bedrock model access is a manual step in both the GovCloud account and its linked commercial account. Confirm the embedding and analysis models are enabled before the first execution.",
    },
    {
        id: "vector-search-requires-system-genai",
        severity: "error",
        fieldPaths: ["app.vectorSearch.enabled", "app.pipelines.useSystemGenAiMetadata.enabled"],
        appliesWhen: (c) =>
            !!g(c, "app.vectorSearch.enabled") &&
            !g(c, "app.pipelines.useSystemGenAiMetadata.enabled"),
        message:
            "app.vectorSearch.enabled requires app.pipelines.useSystemGenAiMetadata.enabled; the system GenAI metadata pipeline produces the embeddings the vector index holds.",
    },
    {
        id: "vector-search-trigger-required",
        severity: "error",
        fieldPaths: [
            "app.vectorSearch.enabled",
            "app.pipelines.useSystemGenAiMetadata.autoRegisterWithVAMS",
            "app.pipelines.useSystemGenAiMetadata.autoRegisterAutoTriggerOnFileUpload",
        ],
        appliesWhen: (c) => {
            if (!g(c, "app.vectorSearch.enabled")) return false;
            // getConfig() fills an absent autoRegisterWithVAMS with true and an absent trigger with false.
            const register = g(c, "app.pipelines.useSystemGenAiMetadata.autoRegisterWithVAMS");
            const registerOn = isAbsent(register) ? true : register === true;
            const triggerOn =
                g(c, "app.pipelines.useSystemGenAiMetadata.autoRegisterAutoTriggerOnFileUpload") ===
                true;
            return !(registerOn && triggerOn);
        },
        message:
            "app.vectorSearch.enabled requires app.pipelines.useSystemGenAiMetadata.autoRegisterWithVAMS and autoRegisterAutoTriggerOnFileUpload to be true; vectors are produced by the system workflow's upload trigger.",
    },
    // (config.ts: "bedrockModels.embeddingModelId is empty while app.vectorSearch.enabled is true",
    // "bedrockModels.embeddingDimensions must be an integer between 1 and") -----
    {
        id: "vector-search-embedding-model-id",
        severity: "error",
        fieldPaths: ["app.pipelines.useSystemGenAiMetadata.bedrockModels.embeddingModelId"],
        appliesWhen: (c) =>
            !!g(c, "app.vectorSearch.enabled") &&
            isBlank(g(c, "app.pipelines.useSystemGenAiMetadata.bedrockModels.embeddingModelId")),
        message:
            "pipelines.useSystemGenAiMetadata.bedrockModels.embeddingModelId is empty while app.vectorSearch.enabled is true. Set an embedding model id available in this partition and Region (for example amazon.titan-embed-text-v2:0).",
    },
    {
        id: "vector-search-embedding-dimensions",
        severity: "error",
        fieldPaths: ["app.pipelines.useSystemGenAiMetadata.bedrockModels.embeddingDimensions"],
        appliesWhen: (c) => {
            if (!g(c, "app.vectorSearch.enabled")) return false;
            const value = g(
                c,
                "app.pipelines.useSystemGenAiMetadata.bedrockModels.embeddingDimensions"
            );
            if (isAbsent(value)) return false; // filled with 1024 by getConfig()
            return (
                typeof value !== "number" || !Number.isInteger(value) || value < 1 || value > 4096
            );
        },
        message:
            "pipelines.useSystemGenAiMetadata.bedrockModels.embeddingDimensions must be an integer between 1 and 4096 (the vector index dimension).",
    },
    // (config.ts: "which is not a model of a supported embedding family", "Supported widths:") -----
    // The families and widths of the backend's embedding model table (fields/bedrockModelFormats.ts).
    // An absent id or width is backfilled with Titan Text Embeddings V2 at 1024, which is supported.
    {
        id: "vector-search-embedding-model-family",
        severity: "error",
        fieldPaths: ["app.pipelines.useSystemGenAiMetadata.bedrockModels.embeddingModelId"],
        appliesWhen: (c) => {
            if (!g(c, "app.vectorSearch.enabled")) return false;
            const id = g(c, "app.pipelines.useSystemGenAiMetadata.bedrockModels.embeddingModelId");
            if (isBlank(id) || typeof id !== "string") return false;
            return embeddingModelFamily(id) === undefined;
        },
        message: `pipelines.useSystemGenAiMetadata.bedrockModels.embeddingModelId is not a model of a supported embedding family. Supported families and widths: ${embeddingFamilySummary()}.`,
    },
    {
        id: "vector-search-embedding-dimensions-family",
        severity: "error",
        fieldPaths: [
            "app.pipelines.useSystemGenAiMetadata.bedrockModels.embeddingModelId",
            "app.pipelines.useSystemGenAiMetadata.bedrockModels.embeddingDimensions",
        ],
        appliesWhen: (c) => {
            if (!g(c, "app.vectorSearch.enabled")) return false;
            const rawId = g(
                c,
                "app.pipelines.useSystemGenAiMetadata.bedrockModels.embeddingModelId"
            );
            const id = isAbsent(rawId) ? "amazon.titan-embed-text-v2:0" : rawId;
            if (typeof id !== "string") return false;
            const family = embeddingModelFamily(id);
            if (family === undefined) return false;
            const rawWidth = g(
                c,
                "app.pipelines.useSystemGenAiMetadata.bedrockModels.embeddingDimensions"
            );
            const width = isAbsent(rawWidth) ? 1024 : rawWidth;
            // An out-of-range width is the range rule's finding.
            if (typeof width !== "number" || !Number.isInteger(width) || width < 1 || width > 4096)
                return false;
            return !family.dimensions.includes(width);
        },
        message: `pipelines.useSystemGenAiMetadata.bedrockModels.embeddingDimensions is a width the embedding model does not produce. Supported families and widths: ${embeddingFamilySummary()}.`,
    },
    {
        id: "vector-search-indexing-concurrency-range",
        severity: "error",
        fieldPaths: ["app.vectorSearch.indexingConcurrency"],
        appliesWhen: (c) => {
            if (!g(c, "app.vectorSearch.enabled")) return false;
            const value = g(c, "app.vectorSearch.indexingConcurrency");
            if (isAbsent(value)) return false; // filled with 5 by getConfig()
            return (
                typeof value !== "number" || !Number.isInteger(value) || value < 2 || value > 1000
            );
        },
        message:
            "vectorSearch.indexingConcurrency must be an integer between 2 and 1000 (Lambda SQS event-source MaximumConcurrency bound).",
    },
    // The Video SOP/BOM Extraction pipeline's id goes through the same getConfig() helper
    // (validateBedrockModelId), so the two rules above are restated for its path.
    {
        id: "video-sop-bom-bedrock-model-id-required",
        severity: "error",
        fieldPaths: ["app.pipelines.useGenAiVideoSopBom.bedrockModelId"],
        appliesWhen: (c) =>
            g(c, "app.pipelines.useGenAiVideoSopBom.enabled") &&
            isBlank(g(c, "app.pipelines.useGenAiVideoSopBom.bedrockModelId")),
        message:
            "useGenAiVideoSopBom requires a bedrockModelId available in this partition and Region; one model serves the pipeline's text and vision calls. The restricted-partition presets leave it empty because the commercial cross-Region inference profiles do not exist there.",
    },
    ...bedrockProfilePrefixRules(
        "video-sop-bom-bedrock-model-id",
        "useGenAiVideoSopBom.bedrockModelId",
        "app.pipelines.useGenAiVideoSopBom.bedrockModelId",
        (c) => !!g(c, "app.pipelines.useGenAiVideoSopBom.enabled")
    ),

    // ----- Video SOP/BOM Extraction partition and limits
    // (config.ts: "not validated outside the commercial and GovCloud partitions") -----
    //
    // The pipeline calls Amazon Transcribe and Amazon Bedrock from an isolated-subnet container through
    // VPC interface endpoints; where the Transcribe endpoint is unverified a missing one hangs a run
    // until its timeout rather than failing. Keyed on the partition the configured region resolves to,
    // and silent while the region is unset.
    {
        id: "video-sop-bom-commercial-or-govcloud-only",
        severity: "error",
        fieldPaths: ["app.pipelines.useGenAiVideoSopBom.enabled", "env.region"],
        appliesWhen: (c) => {
            if (!g(c, "app.pipelines.useGenAiVideoSopBom.enabled")) return false;
            const partition = partitionForRegionName(g(c, "env.region"));
            return partition !== undefined && partition !== "aws" && partition !== "aws-us-gov";
        },
        message:
            "useGenAiVideoSopBom is not validated outside the commercial and GovCloud partitions: Amazon Transcribe endpoint availability is unverified and the service-helper has no row for this partition; a missing endpoint hangs a run until its timeout. Set app.pipelines.useGenAiVideoSopBom.enabled to false for this deployment Region.",
    },
    // The two operator-set caps reach the pipeline's Lambdas as environment variables; a value outside
    // the range the pipeline can honour is refused at deploy time rather than at the first run. An
    // absent leaf is backfilled by getConfig(), so it is not reported here.
    {
        id: "video-sop-bom-max-video-files-range",
        severity: "error",
        fieldPaths: ["app.pipelines.useGenAiVideoSopBom.limits.maxVideoFiles"],
        appliesWhen: (c) => {
            if (!g(c, "app.pipelines.useGenAiVideoSopBom.enabled")) return false;
            const value = g(c, "app.pipelines.useGenAiVideoSopBom.limits.maxVideoFiles");
            if (isAbsent(value)) return false; // backfilled to 4
            return typeof value !== "number" || !Number.isInteger(value) || value < 1 || value > 4;
        },
        message:
            "useGenAiVideoSopBom.limits.maxVideoFiles must be an integer from 1 to 4 (videos per run).",
    },
    {
        id: "video-sop-bom-max-total-duration-range",
        severity: "error",
        fieldPaths: ["app.pipelines.useGenAiVideoSopBom.limits.maxTotalDurationMinutes"],
        appliesWhen: (c) => {
            if (!g(c, "app.pipelines.useGenAiVideoSopBom.enabled")) return false;
            const value = g(c, "app.pipelines.useGenAiVideoSopBom.limits.maxTotalDurationMinutes");
            if (isAbsent(value)) return false; // backfilled to 240
            return (
                typeof value !== "number" || !Number.isInteger(value) || value < 1 || value > 480
            );
        },
        message:
            "useGenAiVideoSopBom.limits.maxTotalDurationMinutes must be an integer from 1 to 480 (minutes of video per run; Amazon Transcribe accepts at most 28,800 seconds of audio per job).",
    },

    // ----- GenAI CAD STEP agent (config.ts: "GenAI CAD STEP agent pipeline. The AgentCore runtime
    // exists only in the commercial partition") -----
    {
        // config.ts: "GenAI CAD STEP agent internet research ... is always off in the GovCloud and EU
        // Sovereign partitions", whether or not the pipeline is enabled.
        id: "cad-step-agent-research-off-in-restricted-partitions",
        severity: "error",
        fieldPaths: ["app.pipelines.useGenAiCadStepAgent.allowInternetResearch", "env.region"],
        appliesWhen: (c) =>
            g(c, "app.pipelines.useGenAiCadStepAgent.allowInternetResearch") === true &&
            requiresGovCloudFlag(g(c, "env.region")),
        message:
            "pipelines.useGenAiCadStepAgent.allowInternetResearch must be false in the GovCloud, EU Sovereign and ISO partitions. Internet research sends the agent's search queries to third-party web search engines and fetches public web pages, outside AWS and outside the partition.",
    },
    {
        id: "cad-step-agent-runtime-value",
        severity: "error",
        fieldPaths: ["app.pipelines.useGenAiCadStepAgent.runtime"],
        appliesWhen: (c) =>
            !!g(c, "app.pipelines.useGenAiCadStepAgent.enabled") &&
            !["agentcore", "fargate"].includes(
                String(g(c, "app.pipelines.useGenAiCadStepAgent.runtime"))
            ),
        message: 'pipelines.useGenAiCadStepAgent.runtime must be "agentcore" or "fargate".',
    },
    {
        id: "cad-step-agent-agentcore-commercial-only",
        severity: "error",
        fieldPaths: ["app.pipelines.useGenAiCadStepAgent.runtime", "env.region"],
        appliesWhen: (c) =>
            !!g(c, "app.pipelines.useGenAiCadStepAgent.enabled") &&
            g(c, "app.pipelines.useGenAiCadStepAgent.runtime") === "agentcore" &&
            !isCommercialPartition(c),
        message:
            'pipelines.useGenAiCadStepAgent.runtime "agentcore" is offered only in the commercial (aws) partition. Set runtime to "fargate".',
    },
    {
        id: "cad-step-agent-agentcore-requires-codebuild",
        severity: "error",
        fieldPaths: [
            "app.pipelines.useGenAiCadStepAgent.runtime",
            "app.pipelines.useGenAiCadStepAgent.useCodeBuild",
        ],
        appliesWhen: (c) =>
            !!g(c, "app.pipelines.useGenAiCadStepAgent.enabled") &&
            g(c, "app.pipelines.useGenAiCadStepAgent.runtime") === "agentcore" &&
            g(c, "app.pipelines.useGenAiCadStepAgent.useCodeBuild") !== true,
        message:
            'pipelines.useGenAiCadStepAgent.runtime "agentcore" requires useCodeBuild to be true (the AgentCore Runtime pulls an arm64 image the CodeBuild project produces).',
    },
    {
        id: "cad-step-agent-bedrock-model-id-required",
        severity: "error",
        fieldPaths: ["app.pipelines.useGenAiCadStepAgent.bedrockModelId"],
        appliesWhen: (c) =>
            !!g(c, "app.pipelines.useGenAiCadStepAgent.enabled") &&
            isBlank(g(c, "app.pipelines.useGenAiCadStepAgent.bedrockModelId")),
        message:
            "useGenAiCadStepAgent requires a bedrockModelId available in this partition and Region.",
    },
    ...bedrockProfilePrefixRules(
        "cad-step-agent-bedrock-model-id",
        "useGenAiCadStepAgent.bedrockModelId",
        "app.pipelines.useGenAiCadStepAgent.bedrockModelId",
        (c) => !!g(c, "app.pipelines.useGenAiCadStepAgent.enabled")
    ),
    {
        id: "cad-step-agent-openai-secret-arn",
        severity: "error",
        fieldPaths: [
            "app.pipelines.useGenAiCadStepAgent.openAi.apiKeySecretArn",
            "app.pipelines.useGenAiCadStepAgent.openAi.modelId",
        ],
        appliesWhen: (c) => {
            if (!g(c, "app.pipelines.useGenAiCadStepAgent.enabled")) return false;
            const secret = String(
                g(c, "app.pipelines.useGenAiCadStepAgent.openAi.apiKeySecretArn") ?? ""
            );
            const model = String(g(c, "app.pipelines.useGenAiCadStepAgent.openAi.modelId") ?? "");
            if (isBlank(secret) && isBlank(model)) return false;
            return !/^arn:(aws|aws-us-gov|aws-cn|aws-eusc|aws-iso(-[a-z])?):secretsmanager:[a-z0-9-]+:[0-9]{12}:secret:.+$/.test(
                secret
            );
        },
        message:
            "useGenAiCadStepAgent.openAi.apiKeySecretArn must be an AWS Secrets Manager secret ARN when the OpenAI provider is configured.",
    },
    {
        id: "cad-step-agent-openai-model-id-required",
        severity: "error",
        fieldPaths: [
            "app.pipelines.useGenAiCadStepAgent.openAi.modelId",
            "app.pipelines.useGenAiCadStepAgent.openAi.apiKeySecretArn",
        ],
        appliesWhen: (c) =>
            !!g(c, "app.pipelines.useGenAiCadStepAgent.enabled") &&
            !isBlank(g(c, "app.pipelines.useGenAiCadStepAgent.openAi.apiKeySecretArn")) &&
            isBlank(g(c, "app.pipelines.useGenAiCadStepAgent.openAi.modelId")),
        message:
            "useGenAiCadStepAgent.openAi.modelId must be set when openAi.apiKeySecretArn is set.",
    },
    ...(
        [
            ["agentCore.warmSessionSlots", 0, 20],
            ["agentCore.idleRuntimeSessionTimeoutSeconds", 60, 28800],
            ["agentCore.maxLifetimeSeconds", 60, 28800],
            ["maxRunSeconds", 300, 6000],
        ] as const
    ).map(
        ([field, min, max]): Rule => ({
            id: `cad-step-agent-range-${field.replace(/\./g, "-")}`,
            severity: "error",
            fieldPaths: [`app.pipelines.useGenAiCadStepAgent.${field}`],
            appliesWhen: (c) => {
                if (!g(c, "app.pipelines.useGenAiCadStepAgent.enabled")) return false;
                const v = Number(g(c, `app.pipelines.useGenAiCadStepAgent.${field}`));
                return !Number.isInteger(v) || v < min || v > max;
            },
            message: `pipelines.useGenAiCadStepAgent.${field} must be an integer between ${min} and ${max}.`,
        })
    ),
    {
        id: "cad-step-agent-guardrail-pair",
        severity: "error",
        fieldPaths: [
            "app.pipelines.useGenAiCadStepAgent.bedrockGuardrail.guardrailId",
            "app.pipelines.useGenAiCadStepAgent.bedrockGuardrail.guardrailVersion",
        ],
        appliesWhen: (c) =>
            !!g(c, "app.pipelines.useGenAiCadStepAgent.enabled") &&
            isBlank(g(c, "app.pipelines.useGenAiCadStepAgent.bedrockGuardrail.guardrailId")) !==
                isBlank(
                    g(c, "app.pipelines.useGenAiCadStepAgent.bedrockGuardrail.guardrailVersion")
                ),
        message:
            "useGenAiCadStepAgent.bedrockGuardrail.guardrailId and guardrailVersion must be set together (an existing guardrail) or both left empty (the deployment creates one).",
    },
    {
        id: "cad-step-agent-guardrail-id-format",
        severity: "error",
        fieldPaths: ["app.pipelines.useGenAiCadStepAgent.bedrockGuardrail.guardrailId"],
        appliesWhen: (c) =>
            !!g(c, "app.pipelines.useGenAiCadStepAgent.enabled") &&
            !isBlank(g(c, "app.pipelines.useGenAiCadStepAgent.bedrockGuardrail.guardrailId")) &&
            !/^[a-z0-9]+$/.test(
                String(
                    g(c, "app.pipelines.useGenAiCadStepAgent.bedrockGuardrail.guardrailId")
                ).trim()
            ),
        message:
            "useGenAiCadStepAgent.bedrockGuardrail.guardrailId must be a guardrail id (lower-case letters and digits), not an ARN or a name.",
    },
    {
        id: "cad-step-agent-guardrail-version-format",
        severity: "error",
        fieldPaths: ["app.pipelines.useGenAiCadStepAgent.bedrockGuardrail.guardrailVersion"],
        appliesWhen: (c) =>
            !!g(c, "app.pipelines.useGenAiCadStepAgent.enabled") &&
            !isBlank(
                g(c, "app.pipelines.useGenAiCadStepAgent.bedrockGuardrail.guardrailVersion")
            ) &&
            !/^(DRAFT|[0-9]+)$/.test(
                String(
                    g(c, "app.pipelines.useGenAiCadStepAgent.bedrockGuardrail.guardrailVersion")
                ).trim()
            ),
        message:
            'useGenAiCadStepAgent.bedrockGuardrail.guardrailVersion must be a numbered guardrail version or "DRAFT".',
    },
    {
        id: "cad-step-agent-idle-exceeds-lifetime",
        severity: "error",
        fieldPaths: [
            "app.pipelines.useGenAiCadStepAgent.agentCore.idleRuntimeSessionTimeoutSeconds",
            "app.pipelines.useGenAiCadStepAgent.agentCore.maxLifetimeSeconds",
        ],
        appliesWhen: (c) =>
            !!g(c, "app.pipelines.useGenAiCadStepAgent.enabled") &&
            Number(
                g(
                    c,
                    "app.pipelines.useGenAiCadStepAgent.agentCore.idleRuntimeSessionTimeoutSeconds"
                )
            ) > Number(g(c, "app.pipelines.useGenAiCadStepAgent.agentCore.maxLifetimeSeconds")),
        message:
            "useGenAiCadStepAgent.agentCore.idleRuntimeSessionTimeoutSeconds cannot exceed maxLifetimeSeconds.",
    },
    {
        id: "cad-step-agent-run-exceeds-lifetime",
        severity: "error",
        fieldPaths: [
            "app.pipelines.useGenAiCadStepAgent.maxRunSeconds",
            "app.pipelines.useGenAiCadStepAgent.agentCore.maxLifetimeSeconds",
        ],
        appliesWhen: (c) =>
            !!g(c, "app.pipelines.useGenAiCadStepAgent.enabled") &&
            g(c, "app.pipelines.useGenAiCadStepAgent.runtime") === "agentcore" &&
            Number(g(c, "app.pipelines.useGenAiCadStepAgent.maxRunSeconds")) >
                Number(g(c, "app.pipelines.useGenAiCadStepAgent.agentCore.maxLifetimeSeconds")),
        message:
            "useGenAiCadStepAgent.maxRunSeconds cannot exceed agentCore.maxLifetimeSeconds when the runtime is agentcore.",
    },

    // ----- Physna outbound endpoints (outboundEndpoint.ts: "must use https, or the credentials VAMS sends to it travel in cleartext", "must name an external service") -----
    ...(
        [
            ["api-base", "app.addons.usePhysnaSync.apiBaseEndpoint", "apiBaseEndpoint"],
            ["auth-token", "app.addons.usePhysnaSync.authTokenEndpoint", "authTokenEndpoint"],
        ] as const
    ).map(([slug, path, label]) => ({
        id: `physna-endpoint-https-${slug}`,
        severity: "error" as const,
        fieldPaths: [path],
        appliesWhen: (c: ConfigShape) => {
            if (!g(c, "app.addons.usePhysnaSync.enabled")) return false;
            const value = String(g(c, path) ?? "");
            if (isBlank(value)) return false; // a separate required-field rule covers empty
            try {
                return new URL(value).protocol !== "https:";
            } catch {
                return false; // a malformed URL is reported by the parseability rule
            }
        },
        message: `usePhysnaSync.${label} must use https. The add-on sends the Physna OAuth client secret to it as HTTP Basic credentials, which plain http transmits in cleartext.`,
    })),
    ...(
        [
            ["api-base", "app.addons.usePhysnaSync.apiBaseEndpoint", "apiBaseEndpoint"],
            ["auth-token", "app.addons.usePhysnaSync.authTokenEndpoint", "authTokenEndpoint"],
        ] as const
    ).map(([slug, path, label]) => ({
        id: `physna-endpoint-private-host-${slug}`,
        severity: "error" as const,
        fieldPaths: [path],
        appliesWhen: (c: ConfigShape) => {
            if (!g(c, "app.addons.usePhysnaSync.enabled")) return false;
            const value = String(g(c, path) ?? "");
            if (isBlank(value)) return false;
            const host = urlHostname(value);
            return host !== undefined && isInternalHostname(host);
        },
        message: `usePhysnaSync.${label} ${INTERNAL_ENDPOINT_HOST_MESSAGE}`,
    })),

    // ----- Workflow execution queue
    // (config.ts resolveExecutionQueueConfig: "app.workflows.executionQueue.<key> is not a setting",
    // "enabled must be true or false (a JSON boolean)", "<key> must be a whole number of <min> or more",
    // "fairness must be one of perAsset, perWorkflow, none") -----
    {
        id: "execution-queue-unknown-key",
        severity: "error",
        fieldPaths: ["app.workflows.executionQueue"],
        appliesWhen: (c) => executionQueueUnknownKeys(c).length > 0,
        message: `app.workflows.executionQueue takes only ${EXECUTION_QUEUE_KEYS.join(", ")}.`,
        describe: (c) =>
            `app.workflows.executionQueue.${
                executionQueueUnknownKeys(c)[0]
            } is not a setting. Use ` + `${EXECUTION_QUEUE_KEYS.join(", ")}.`,
    },
    {
        id: "execution-queue-enabled-boolean",
        severity: "error",
        fieldPaths: ["app.workflows.executionQueue.enabled"],
        appliesWhen: (c) => {
            const value = g(c, "app.workflows.executionQueue.enabled");
            return value !== undefined && value !== null && typeof value !== "boolean";
        },
        message: "app.workflows.executionQueue.enabled must be true or false (a JSON boolean).",
    },
    ...(
        [
            ["maxInFlight", 0],
            ["systemMaxInFlight", 0],
            ["maxQueued", 1],
            ["maxQueueWaitHours", 1],
        ] as Array<[string, number]>
    ).map(([key, min]) => ({
        id: `execution-queue-${key}-range`,
        severity: "error" as const,
        fieldPaths: [`app.workflows.executionQueue.${key}`],
        appliesWhen: (c: ConfigShape) => {
            const value = g(c, `app.workflows.executionQueue.${key}`);
            if (value === undefined || value === null) return false;
            return typeof value !== "number" || !Number.isSafeInteger(value) || value < min;
        },
        message: `app.workflows.executionQueue.${key} must be a whole number of ${min} or more.`,
    })),
    {
        id: "execution-queue-fairness",
        severity: "error",
        fieldPaths: ["app.workflows.executionQueue.fairness"],
        appliesWhen: (c) => {
            const value = g(c, "app.workflows.executionQueue.fairness");
            if (value === undefined || value === null) return false;
            return !EXECUTION_QUEUE_FAIRNESS.includes(value as string);
        },
        message: `app.workflows.executionQueue.fairness must be one of ${EXECUTION_QUEUE_FAIRNESS.join(
            ", "
        )}.`,
    },

    // ----- Download as Zip
    // (config.ts: "app.pipelines.useZipDownloads.<key> must be a whole number of",
    // "app.pipelines.useZipDownloads.computeVcpu must be 4, 8 or 16", "is not an AWS Fargate memory size") -----
    {
        id: "zip-downloads-enabled-boolean",
        severity: "error",
        fieldPaths: ["app.pipelines.useZipDownloads.enabled"],
        appliesWhen: (c) => {
            const value = g(c, "app.pipelines.useZipDownloads.enabled");
            return value !== undefined && value !== null && typeof value !== "boolean";
        },
        message: "app.pipelines.useZipDownloads.enabled must be true or false.",
    },
    {
        id: "zip-downloads-use-codebuild-boolean",
        severity: "error",
        fieldPaths: ["app.pipelines.useZipDownloads.useCodeBuild"],
        appliesWhen: (c) => {
            const value = g(c, "app.pipelines.useZipDownloads.useCodeBuild");
            return value !== undefined && value !== null && typeof value !== "boolean";
        },
        message: "app.pipelines.useZipDownloads.useCodeBuild must be true or false.",
    },
    ...(
        [
            ["maxFilesPerRequest", 1, 1000000, "files"],
            ["maxTotalBytesPerRequest", 1, 5497558138880, "bytes"],
            ["maxActiveRequestsPerUser", 1, 100, "jobs"],
            ["computeVcpu", 4, 16, "vCPU"],
            ["computeMemoryGiB", 8, 120, "GiB"],
        ] as Array<[string, number, number, string]>
    ).map(([key, min, max, unit]) => ({
        id: `zip-downloads-${key}-range`,
        severity: "error" as const,
        fieldPaths: [`app.pipelines.useZipDownloads.${key}`],
        appliesWhen: (c: ConfigShape) => {
            const value = g(c, `app.pipelines.useZipDownloads.${key}`);
            if (value === undefined || value === null || value === "") return false;
            const n = Number(value);
            return !Number.isInteger(n) || n < min || n > max;
        },
        message: `app.pipelines.useZipDownloads.${key} must be a whole number of ${unit} between ${min} and ${max}.`,
    })),
    {
        id: "zip-downloads-compute-vcpu",
        severity: "error",
        fieldPaths: ["app.pipelines.useZipDownloads.computeVcpu"],
        appliesWhen: (c) => {
            const value = g(c, "app.pipelines.useZipDownloads.computeVcpu");
            if (value === undefined || value === null || value === "") return false;
            return ![4, 8, 16].includes(Number(value));
        },
        message: "app.pipelines.useZipDownloads.computeVcpu must be 4, 8 or 16.",
    },
    {
        id: "zip-downloads-compute-fargate-size",
        severity: "error",
        fieldPaths: [
            "app.pipelines.useZipDownloads.computeVcpu",
            "app.pipelines.useZipDownloads.computeMemoryGiB",
        ],
        appliesWhen: (c) => {
            const vcpu = Number(g(c, "app.pipelines.useZipDownloads.computeVcpu") ?? 16);
            const memoryGiB = Number(g(c, "app.pipelines.useZipDownloads.computeMemoryGiB") ?? 32);
            if (![4, 8, 16].includes(vcpu)) return false;
            return !isFargateCpuMemory(vcpu, memoryGiB);
        },
        message:
            "app.pipelines.useZipDownloads.computeMemoryGiB is not an AWS Fargate memory size for the vCPU: 4 vCPU " +
            "takes 8-30 GiB, 8 vCPU 16-60 GiB in 4 GiB steps, 16 vCPU 32-120 GiB in 8 GiB steps.",
    },
    // ----- Compliance default schema
    // (config.ts: "The default compliance schema holds one metadata rule against the GLOBAL
    // `defaultAsset` metadata schema") -----
    //
    // The seeded compliance schema's only rule references the GLOBAL `defaultAsset` metadata schema,
    // which is seeded by `autoLoadDefaultAssetSchema` alone. Without it the rule cannot be checked
    // (a tooling error, "Metadata schema not found"), so every evaluation under the schema ends in an
    // error with no verdict. Absence follows `getConfig()`'s backfills: a missing `metadataSchema`
    // BLOCK is every flag true, a missing flag inside a present block is false (the seeding construct
    // tests it for truthiness), and a missing `autoLoadDefaultSchema` (or `compliance` block) follows
    // `autoLoadDefaultAssetSchema`, so only an explicit `true` can break the rule.
    {
        id: "compliance-default-schema-requires-default-asset-metadata-schema",
        severity: "error",
        fieldPaths: [
            "app.compliance.autoLoadDefaultSchema",
            "app.metadataSchema.autoLoadDefaultAssetSchema",
        ],
        appliesWhen: (c) => {
            const autoLoadDefaultSchema = g(c, "app.compliance.autoLoadDefaultSchema");
            const seedsDefaultAssetSchema = isAbsent(g(c, "app.metadataSchema"))
                ? true
                : !!g(c, "app.metadataSchema.autoLoadDefaultAssetSchema");
            const seedsComplianceSchema = isAbsent(autoLoadDefaultSchema)
                ? seedsDefaultAssetSchema
                : !!autoLoadDefaultSchema;
            return seedsComplianceSchema && !seedsDefaultAssetSchema;
        },
        message:
            "app.compliance.autoLoadDefaultSchema is true but app.metadataSchema.autoLoadDefaultAssetSchema is false. The default compliance schema validates assets against the GLOBAL defaultAsset metadata schema, which only that flag seeds; without it every evaluation under the default schema ends in an error with no verdict (Metadata schema not found). Set autoLoadDefaultAssetSchema to true, or set autoLoadDefaultSchema to false.",
    },
];

/** The 3D thumbnail container deploys when the 3D pipeline or media previews is enabled. */
const containerDeploys = (c: ConfigShape): boolean =>
    !!g(c, "app.pipelines.usePreview3dThumbnail.enabled") ||
    !!g(c, "app.pipelines.useMediaPreviews.enabled");

// Nominal memory in GiB of the accelerated types the native CAD converter can use, mirroring
// NVIDIA_CAD_CONVERTER_MEMORY_GIB_BY_INSTANCE_TYPE in infra/config/config.ts. A g or p type missing here is
// accepted (config.ts warns). Keep the two tables in step.
const NATIVE_CAD_MEMORY_GIB_BY_INSTANCE_TYPE: Record<string, number> = {
    "g4dn.xlarge": 16,
    "g4dn.2xlarge": 32,
    "g4dn.4xlarge": 64,
    "g4dn.8xlarge": 128,
    "g4dn.12xlarge": 192,
    "g4dn.16xlarge": 256,
    "g5.xlarge": 16,
    "g5.2xlarge": 32,
    "g5.4xlarge": 64,
    "g5.8xlarge": 128,
    "g5.12xlarge": 192,
    "g5.16xlarge": 256,
    "g5.24xlarge": 384,
    "g5.48xlarge": 768,
    "g6.xlarge": 16,
    "g6.2xlarge": 32,
    "g6.4xlarge": 64,
    "g6.8xlarge": 128,
    "g6.12xlarge": 192,
    "g6.16xlarge": 256,
    "g6.24xlarge": 384,
    "g6.48xlarge": 768,
    "g6e.xlarge": 32,
    "g6e.2xlarge": 64,
    "g6e.4xlarge": 128,
    "g6e.8xlarge": 256,
    "g6e.12xlarge": 384,
    "g6e.16xlarge": 512,
    "g6e.24xlarge": 768,
    "g6e.48xlarge": 1536,
};

/** A reason the converter's GPU instance list cannot run the largest job, or undefined when it can. */
function nativeCadInstanceFitnessProblem(cfg: any): string | undefined {
    const base = "app.pipelines.useConversion3dBasic";
    if (g(cfg, `${base}.nvidiaCadConverter.enabled`) !== true) return undefined;
    if (g(cfg, `${base}.nvidiaCadConverter.cpuOnlyWithLicense`) === true) return undefined;
    if (g(cfg, `${base}.batchTier.enabled`) !== true) return undefined;
    const written = g(cfg, `${base}.nvidiaCadConverter.instanceTypes`);
    if (!Array.isArray(written) || written.length === 0) return undefined; // absent: the default list fits
    if (written.some((t: unknown) => typeof t !== "string")) return undefined; // the shape rule reports it
    // config.ts checks the families on the list as written, and the memory again on the list
    // its compute environment gets when the pipeline is on (a list short of memory as written
    // is short when reduced too).
    if (written.some((t: string) => !/^(g|p)\d/.test(t))) return "family";
    const types: string[] = g(cfg, `${base}.enabled`)
        ? (deployedGpuList(cfg, written) as string[])
        : written;
    const maxMemory = g(cfg, `${base}.batchTier.maxMemoryGiB`);
    const needed = (typeof maxMemory === "number" ? maxMemory : 120) / 0.9375;
    const fits = types.some((t: string) => {
        const memory = NATIVE_CAD_MEMORY_GIB_BY_INSTANCE_TYPE[t];
        return memory === undefined || memory >= needed;
    });
    return fits ? undefined : "memory";
}

export const RULES: Rule[] = [...CORE_RULES, ...ADDON_RULES];

/** Evaluate every rule against the config and return those that apply. */
export function evaluateRules(config: ConfigShape): Rule[] {
    return RULES.filter((rule) => {
        try {
            return rule.appliesWhen(config);
        } catch {
            // A predicate that throws on an unexpected shape should not crash the UI.
            return false;
        }
    }).map((rule) => {
        if (!rule.describe) return rule;
        try {
            return { ...rule, message: rule.describe(config) };
        } catch {
            // The static message still says what is wrong.
            return rule;
        }
    });
}
