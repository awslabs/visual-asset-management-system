/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The ROS 2 sub-switches of the Asset Data Catalog add-on, `app.addons.useAssetDataCatalog.ros2`: their
 * interface, defaults, the features that require a VPC, the feature switches each one publishes, and their
 * validation. `assetDataCatalogConfig.ts` composes these into the add-on block. ConfigBuilder mirrors the block in
 * documentation/docusaurus-site/src/components/ConfigBuilder/addon/assetDataCatalog.ts.
 *
 * `healthStats` runs inside the existing extraction and adds no compute, so it defaults on. The other four
 * (camera extraction, point-cloud extraction, conversion and range reads) are compute-heavy: each defaults off, has
 * numeric caps with a validated range, and runs on the add-on's isolated batch compute (AWS Batch on Fargate in the
 * isolated subnets). Any compute sub-switch that is on turns that compute on: `getConfig()` sets
 * `catalog.useFargateExtractor` to true for it (`deriveFargateExtractor`), and refuses a hand-set true while every
 * compute sub-switch is off. The batch compute is not offered in `aws-eusc`, where Batch on Fargate is unverified.
 */
import type { Config } from "../config";
import { ADDON_APP_FEATURES } from "../../common/addonAppFeatures";

// ============================================================================================
// Constants that shape the deployment
//
// The defaults `getConfig()` fills in and the feature switch each sub-switch publishes.
// ============================================================================================

const GIB = 1024 * 1024 * 1024;

/** Defaults, each applied when its own key is absent. Health statistics are on; every compute sub-switch is off. */
export const ASSET_DATA_CATALOG_ROS2_DEFAULTS: ConfigAssetDataCatalogRos2 = {
    healthStats: { enabled: true },
    cameraExtraction: {
        enabled: false,
        maxFramesPerRun: 10_000,
        maxPixelsPerFrame: 33_177_600,
        maxBytesPerRun: 10 * GIB,
        maxSecondsPerRun: 3600,
    },
    pointCloudExtraction: {
        enabled: false,
        maxPointsPerCloud: 20_000_000,
        maxCloudsPerRun: 1000,
        maxBytesPerRun: 10 * GIB,
        maxSecondsPerRun: 3600,
    },
    conversion: { enabled: false, maxBytesPerRun: 64 * GIB, maxSecondsPerRun: 7200 },
    rangeReads: { enabled: false, maxBagBytes: 256 * GIB, maxSecondsPerRun: 6000 },
};

/**
 * The feature switch each sub-switch publishes while it is on (and the add-on is on). The web and the CLI show a
 * control only when its switch is published.
 */
export const ROS2_FEATURE_SWITCHES: Record<keyof ConfigAssetDataCatalogRos2, ADDON_APP_FEATURES> = {
    healthStats: ADDON_APP_FEATURES.ASSET_DATA_CATALOG_ROS2_HEALTH_STATS,
    cameraExtraction: ADDON_APP_FEATURES.ASSET_DATA_CATALOG_ROS2_CAMERA,
    pointCloudExtraction: ADDON_APP_FEATURES.ASSET_DATA_CATALOG_ROS2_POINT_CLOUD,
    conversion: ADDON_APP_FEATURES.ASSET_DATA_CATALOG_ROS2_CONVERSION,
    rangeReads: ADDON_APP_FEATURES.ASSET_DATA_CATALOG_ROS2_RANGE_READS,
};

/**
 * The environment variable of each cap of each compute sub-switch, read by the batch job
 * (`backendPipelines/system/assetDataCatalog/lambda/ros2Job.py`, `CAP_ENVIRONMENT`). The job refuses a request
 * that asks for more than these deployment caps and treats an absent variable as "this kind is off".
 */
export const ROS2_JOB_ENVIRONMENT: Record<Ros2JobSwitch, Record<string, string>> = {
    cameraExtraction: {
        maxFramesPerRun: "CATALOG_ROS2_CAMERA_MAX_FRAMES",
        maxPixelsPerFrame: "CATALOG_ROS2_CAMERA_MAX_PIXELS",
        maxBytesPerRun: "CATALOG_ROS2_CAMERA_MAX_BYTES",
        maxSecondsPerRun: "CATALOG_ROS2_CAMERA_MAX_SECONDS",
    },
    pointCloudExtraction: {
        maxPointsPerCloud: "CATALOG_ROS2_POINTCLOUD_MAX_POINTS",
        maxCloudsPerRun: "CATALOG_ROS2_POINTCLOUD_MAX_CLOUDS",
        maxBytesPerRun: "CATALOG_ROS2_POINTCLOUD_MAX_BYTES",
        maxSecondsPerRun: "CATALOG_ROS2_POINTCLOUD_MAX_SECONDS",
    },
    conversion: {
        maxBytesPerRun: "CATALOG_ROS2_CONVERSION_MAX_BYTES",
        maxSecondsPerRun: "CATALOG_ROS2_CONVERSION_MAX_SECONDS",
    },
};

/** The job `kind` each compute sub-switch runs, as `ros2Job.py` names it. */
export const ROS2_JOB_KINDS: Record<Ros2JobSwitch, string> = {
    cameraExtraction: "camera",
    pointCloudExtraction: "pointCloud",
    conversion: "conversion",
};

// ============================================================================================
// Constants used only to check configuration
//
// Nothing here reaches synthesized infrastructure: the sub-switch names and the range each numeric cap may take.
// ============================================================================================

/** The sub-switches that run a job of the ROS 2 batch job definition (`ros2Job.py`), one job kind each. */
export const ROS2_JOB_SWITCHES = [
    "cameraExtraction",
    "pointCloudExtraction",
    "conversion",
] as const;

/**
 * The sub-switches that run compute. Each one needs a VPC and the isolated batch compute. `rangeReads` is one of
 * them but runs no job of the ROS 2 job definition: it lets the catalog's own Fargate extractor read a bag above the
 * whole-file bound by S3 range (`catalogExtract.py`, `fargate_limits`), so it turns the batch compute on and
 * publishes its feature switch, and its two values reach the functions and the extractor through
 * `assetDataCatalogRangeReadsEnvironment`.
 */
export const ROS2_COMPUTE_SWITCHES = [...ROS2_JOB_SWITCHES, "rangeReads"] as const;

/**
 * The largest `maxBytesPerRun` of a compute sub-switch. A job's task has 200 GiB of storage: it downloads at most
 * 100 GiB of source (`SOURCE_DOWNLOAD_LIMIT` in `ros2Job.py`) and conversion writes at most 80 GiB (`OUTPUT_DISK_LIMIT`
 * in `ros2Conversion.py`), so a larger cap could never be reached and would only promise what the disk cannot hold.
 */
export const ROS2_MAX_BYTES_PER_RUN = 100 * GIB;

/** The numeric cap keys of each sub-switch with their inclusive range, shared by validation and the docs. */
export const ROS2_CAP_RANGES: Record<
    Ros2ComputeSwitch,
    Record<string, { min: number; max: number }>
> = {
    cameraExtraction: {
        maxFramesPerRun: { min: 1, max: 1_000_000 },
        maxPixelsPerFrame: { min: 1, max: 134_217_728 },
        maxBytesPerRun: { min: 1_048_576, max: ROS2_MAX_BYTES_PER_RUN },
        maxSecondsPerRun: { min: 60, max: 21_600 },
    },
    pointCloudExtraction: {
        maxPointsPerCloud: { min: 1, max: 100_000_000 },
        maxCloudsPerRun: { min: 1, max: 100_000 },
        maxBytesPerRun: { min: 1_048_576, max: ROS2_MAX_BYTES_PER_RUN },
        maxSecondsPerRun: { min: 60, max: 21_600 },
    },
    conversion: {
        maxBytesPerRun: { min: 1_048_576, max: ROS2_MAX_BYTES_PER_RUN },
        maxSecondsPerRun: { min: 60, max: 21_600 },
    },
    // Largest bag: above the 64 GiB whole-file bound and at most 512 GiB, which the extractor's 6,000 s item
    // deadline reads only at about 90 MiB/s and which its 200 GiB ephemeral storage (holding only the Parquet parts
    // of a ranged item, at most 150 GiB) can follow. The time is the extractor item deadline
    // (`FARGATE_ITEM_SECONDS` in `catalogExtract.py`), inside the 6,300 s job attempt the state machine's 20,700 s
    // timeout is built on: a longer time would need that timeout changed.
    rangeReads: {
        maxBagBytes: { min: 64 * GIB, max: 512 * GIB },
        maxSecondsPerRun: { min: 60, max: 6000 },
    },
};

const ROS2_KEYS = Object.keys(ASSET_DATA_CATALOG_ROS2_DEFAULTS) as Array<
    keyof ConfigAssetDataCatalogRos2
>;

export type Ros2ComputeSwitch = (typeof ROS2_COMPUTE_SWITCHES)[number];
export type Ros2JobSwitch = (typeof ROS2_JOB_SWITCHES)[number];

/** `ros2.healthStats`. */
export interface ConfigRos2HealthStats {
    enabled: boolean;
}

/** `ros2.cameraExtraction`: camera topics to an image set. Caps bound the work one run does on a hostile bag. */
export interface ConfigRos2CameraExtraction {
    enabled: boolean;
    /** Most frames one run decodes and writes. */
    maxFramesPerRun: number;
    /** Most pixels (width times height) of one frame; a larger frame is skipped, never decoded. */
    maxPixelsPerFrame: number;
    /** Most decoded bytes one run handles. */
    maxBytesPerRun: number;
    /** Wall-clock seconds one run may take. */
    maxSecondsPerRun: number;
}

/** `ros2.pointCloudExtraction`: PointCloud2 topics to a point cloud. */
export interface ConfigRos2PointCloudExtraction {
    enabled: boolean;
    /** Most points of one cloud; a larger message is skipped. */
    maxPointsPerCloud: number;
    /** Most clouds one run writes. */
    maxCloudsPerRun: number;
    /** Most decoded bytes one run handles. */
    maxBytesPerRun: number;
    /** Wall-clock seconds one run may take. */
    maxSecondsPerRun: number;
}

/** `ros2.conversion`: `.db3` and `.mcap` conversion, split and merge. */
export interface ConfigRos2Conversion {
    enabled: boolean;
    /** Most input bytes one run reads. */
    maxBytesPerRun: number;
    /** Wall-clock seconds one run may take. */
    maxSecondsPerRun: number;
}

/** `ros2.rangeReads`: bags above the whole-file download bound, read by S3 range. */
export interface ConfigRos2RangeReads {
    enabled: boolean;
    /** Largest bag, in bytes, a ranged read accepts. */
    maxBagBytes: number;
    /** Wall-clock seconds one run may take. */
    maxSecondsPerRun: number;
}

/** `app.addons.useAssetDataCatalog.ros2`. */
export interface ConfigAssetDataCatalogRos2 {
    healthStats: ConfigRos2HealthStats;
    cameraExtraction: ConfigRos2CameraExtraction;
    pointCloudExtraction: ConfigRos2PointCloudExtraction;
    conversion: ConfigRos2Conversion;
    rangeReads: ConfigRos2RangeReads;
}

/**
 * Fills the `ros2` object of the add-on block: an absent object or key takes its default, a given value is kept.
 * `block` is `app.addons.useAssetDataCatalog`.
 */
export function applyAssetDataCatalogRos2Defaults(block: { ros2?: unknown }): void {
    const given = (block.ros2 ?? {}) as Record<string, unknown>;
    // Unknown keys stay, so validation names them.
    const filled: Record<string, unknown> = { ...given };
    for (const key of ROS2_KEYS) {
        const defaults = ASSET_DATA_CATALOG_ROS2_DEFAULTS[key] as unknown as Record<
            string,
            unknown
        >;
        const own = given[key];
        const target: Record<string, unknown> =
            own !== null && typeof own === "object" ? { ...(own as Record<string, unknown>) } : {};
        for (const leaf of Object.keys(defaults)) {
            if (target[leaf] == undefined) target[leaf] = defaults[leaf];
        }
        filled[key] = own !== undefined && (own === null || typeof own !== "object") ? own : target;
    }
    block.ros2 = filled;
    deriveFargateExtractor(block as unknown as DerivableBlock);
}

/** The part of the add-on block `deriveFargateExtractor` reads and sets. */
interface DerivableBlock {
    ros2: Record<string, { enabled?: unknown } | undefined>;
    catalog?: { useFargateExtractor?: unknown };
}

/**
 * The isolated batch compute runs while at least one compute sub-switch is on, so the catalog's
 * `useFargateExtractor` is derived from them: true when one is on. A value the operator set stays untouched
 * while every compute sub-switch is off, so validation can refuse it.
 */
function deriveFargateExtractor(block: DerivableBlock): void {
    if (!block.catalog) return;
    if (ROS2_COMPUTE_SWITCHES.some((name) => block.ros2[name]?.enabled === true)) {
        block.catalog.useFargateExtractor = true;
    }
}

/** The compute sub-switches that are on, named as `getConfig()` reports a VPC requirement. */
export function assetDataCatalogRos2VpcRequiringFeatures(config: Config): string[] {
    const block = config.app.addons.useAssetDataCatalog;
    if (!block.enabled) return [];
    return ROS2_COMPUTE_SWITCHES.filter((name) => block.ros2[name]?.enabled === true).map(
        (name) => `addons.useAssetDataCatalog.ros2.${name}`
    );
}

/**
 * The environment of the ROS 2 batch job definition: the kinds that are on and each one's deployment caps. Empty
 * while every compute sub-switch is off. A kind whose sub-switch is off has no variables, so the job refuses it.
 */
export function assetDataCatalogRos2JobEnvironment(config: Config): Record<string, string> {
    const block = config.app.addons.useAssetDataCatalog;
    const ros2 = block.ros2 as unknown as Record<string, Record<string, unknown>>;
    const kinds = ROS2_JOB_SWITCHES.filter((name) => ros2[name]?.enabled === true);
    if (!block.enabled || kinds.length === 0) return {};
    const environment: Record<string, string> = {
        CATALOG_ROS2_ENABLED_KINDS: kinds.map((name) => ROS2_JOB_KINDS[name]).join(","),
    };
    for (const name of kinds) {
        for (const [key, variable] of Object.entries(ROS2_JOB_ENVIRONMENT[name])) {
            environment[variable] = String(ros2[name][key]);
        }
    }
    return environment;
}

/**
 * The two values the catalog functions and the Fargate extractor read while `ros2.rangeReads` is on
 * (`DATA_CATALOG_ROS2_RANGE_READS_MAX_BAG_BYTES` and `..._MAX_SECONDS`): the failed-file markers see the bound (a
 * marker made under another bound is stale) and the extractor reads a bag above 64 GiB by range up to it. Empty
 * while the sub-switch or the add-on is off, so a deployment that never sets them keeps its environment.
 */
export function assetDataCatalogRangeReadsEnvironment(config: Config): Record<string, string> {
    const block = config.app.addons.useAssetDataCatalog;
    const range = block.ros2?.rangeReads;
    if (!block.enabled || range?.enabled !== true) return {};
    return {
        DATA_CATALOG_ROS2_RANGE_READS_MAX_BAG_BYTES: String(range.maxBagBytes),
        DATA_CATALOG_ROS2_RANGE_READS_MAX_SECONDS: String(range.maxSecondsPerRun),
    };
}

/** The wall-clock limit, in seconds, of one ROS 2 batch job attempt: the largest cap of the kinds that are on. */
export function assetDataCatalogRos2AttemptSeconds(config: Config): number {
    const block = config.app.addons.useAssetDataCatalog;
    const ros2 = block.ros2 as unknown as Record<string, Record<string, unknown>>;
    return Math.max(
        0,
        ...ROS2_JOB_SWITCHES.filter((name) => ros2[name]?.enabled === true).map((name) =>
            Number(ros2[name].maxSecondsPerRun)
        )
    );
}

/** The feature switches the add-on publishes for its ROS 2 sub-switches that are on. Empty while the add-on is off. */
export function assetDataCatalogRos2FeatureSwitches(config: Config): ADDON_APP_FEATURES[] {
    const block = config.app.addons.useAssetDataCatalog;
    if (!block.enabled) return [];
    const switches = ROS2_KEYS.filter((name) => block.ros2[name]?.enabled === true).map(
        (name) => ROS2_FEATURE_SWITCHES[name]
    );
    // The job routes (the launcher) are deployed while any compute sub-switch is on.
    if (ROS2_COMPUTE_SWITCHES.some((name) => block.ros2[name]?.enabled === true)) {
        switches.push(ADDON_APP_FEATURES.ASSET_DATA_CATALOG_ROS2_JOBS);
    }
    return switches;
}

function fail(message: string): never {
    throw new Error(`Configuration Error: ${message}`);
}

/**
 * Validates the `ros2` object. Runs even while the add-on is off, because a compute sub-switch that is on under an
 * add-on that is off is a mistake the operator must hear about; every other check needs the add-on on.
 */
export function validateAssetDataCatalogRos2Config(config: Config): void {
    const block = config.app.addons.useAssetDataCatalog;
    const ros2 = block.ros2 as unknown as Record<string, Record<string, unknown>> | undefined;
    const prefix = "app.addons.useAssetDataCatalog.ros2";
    // getConfig() fills an absent object in before it validates, so an absent one has nothing to check.
    if (ros2 === undefined) return;
    if (ros2 === null || typeof ros2 !== "object" || Array.isArray(ros2)) {
        fail(`${prefix} must be an object. Received: ${JSON.stringify(ros2)}`);
    }
    for (const unknown of Object.keys(ros2).filter((k) => !ROS2_KEYS.includes(k as never))) {
        fail(`${prefix}.${unknown} is not a known sub-switch. Known: ${ROS2_KEYS.join(", ")}.`);
    }
    for (const name of ROS2_KEYS) {
        const entry = ros2[name];
        if (entry === null || typeof entry !== "object" || Array.isArray(entry)) {
            fail(`${prefix}.${name} must be an object. Received: ${JSON.stringify(entry)}`);
        }
        if (typeof entry.enabled !== "boolean") {
            fail(
                `${prefix}.${name}.enabled must be true or false (a JSON boolean). ` +
                    `Received: ${JSON.stringify(entry.enabled)}`
            );
        }
    }
    for (const name of ROS2_COMPUTE_SWITCHES) {
        const entry = ros2[name];
        for (const [key, range] of Object.entries(ROS2_CAP_RANGES[name])) {
            const value = entry[key];
            if (
                typeof value !== "number" ||
                !Number.isInteger(value) ||
                value < range.min ||
                value > range.max
            ) {
                fail(
                    `${prefix}.${name}.${key} must be a whole number from ${range.min} to ` +
                        `${range.max}. Received: ${JSON.stringify(value)}`
                );
            }
        }
    }

    const on = ROS2_COMPUTE_SWITCHES.filter((name) => ros2[name].enabled === true);
    if (on.length === 0) return;
    if (!block.enabled) {
        fail(
            `${prefix}.${on[0]}.enabled is true while app.addons.useAssetDataCatalog.enabled is false. ` +
                "A compute sub-switch needs the add-on. Set the sub-switch to false, or enable the add-on."
        );
    }
    if (config.env.partition === "aws-eusc") {
        fail(
            `${prefix}.${on[0]}.enabled needs the isolated batch compute (AWS Batch on Fargate), whose ` +
                "availability in the aws-eusc partition is unverified. Set it to false."
        );
    }
}
