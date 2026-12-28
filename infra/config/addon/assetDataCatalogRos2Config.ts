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
 * (camera extraction, point-cloud extraction, conversion, range reads) are compute-heavy: each defaults off, has
 * numeric caps with a validated range, and needs the add-on's isolated batch compute (`catalog.useFargateExtractor`),
 * which `getConfig()` does not yet accept, so none of them can be switched on in this release.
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
    rangeReads: { enabled: false, maxBagBytes: 1024 * GIB, maxSecondsPerRun: 7200 },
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

// ============================================================================================
// Constants used only to check configuration
//
// Nothing here reaches synthesized infrastructure: the sub-switch names and the range each numeric cap may take.
// ============================================================================================

/** The sub-switches that run compute. Each one needs a VPC and the isolated batch compute. */
export const ROS2_COMPUTE_SWITCHES = [
    "cameraExtraction",
    "pointCloudExtraction",
    "conversion",
    "rangeReads",
] as const;

/** The numeric cap keys of each sub-switch with their inclusive range, shared by validation and the docs. */
export const ROS2_CAP_RANGES: Record<
    Ros2ComputeSwitch,
    Record<string, { min: number; max: number }>
> = {
    cameraExtraction: {
        maxFramesPerRun: { min: 1, max: 1_000_000 },
        maxPixelsPerFrame: { min: 1, max: 134_217_728 },
        maxBytesPerRun: { min: 1_048_576, max: 1024 * GIB },
        maxSecondsPerRun: { min: 60, max: 21_600 },
    },
    pointCloudExtraction: {
        maxPointsPerCloud: { min: 1, max: 500_000_000 },
        maxCloudsPerRun: { min: 1, max: 100_000 },
        maxBytesPerRun: { min: 1_048_576, max: 1024 * GIB },
        maxSecondsPerRun: { min: 60, max: 21_600 },
    },
    conversion: {
        maxBytesPerRun: { min: 1_048_576, max: 1024 * GIB },
        maxSecondsPerRun: { min: 60, max: 21_600 },
    },
    rangeReads: {
        maxBagBytes: { min: 64 * GIB, max: 16 * 1024 * GIB },
        maxSecondsPerRun: { min: 60, max: 21_600 },
    },
};

const ROS2_KEYS = Object.keys(ASSET_DATA_CATALOG_ROS2_DEFAULTS) as Array<
    keyof ConfigAssetDataCatalogRos2
>;

export type Ros2ComputeSwitch = (typeof ROS2_COMPUTE_SWITCHES)[number];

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
}

/** The compute sub-switches that are on, named as `getConfig()` reports a VPC requirement. */
export function assetDataCatalogRos2VpcRequiringFeatures(config: Config): string[] {
    const block = config.app.addons.useAssetDataCatalog;
    if (!block.enabled) return [];
    return ROS2_COMPUTE_SWITCHES.filter((name) => block.ros2[name]?.enabled === true).map(
        (name) => `addons.useAssetDataCatalog.ros2.${name}`
    );
}

/** The feature switches the add-on publishes for its ROS 2 sub-switches that are on. Empty while the add-on is off. */
export function assetDataCatalogRos2FeatureSwitches(config: Config): ADDON_APP_FEATURES[] {
    const block = config.app.addons.useAssetDataCatalog;
    if (!block.enabled) return [];
    return ROS2_KEYS.filter((name) => block.ros2[name]?.enabled === true).map(
        (name) => ROS2_FEATURE_SWITCHES[name]
    );
}

/**
 * The environment of the camera extractor's Batch job: the `ros2.cameraExtraction` caps under the names
 * `catalogCameraEntry.py` reads. The job definition that carries them is built by the isolated batch compute.
 */
export function assetDataCatalogRos2CameraEnvironment(config: Config): Record<string, string> {
    const camera = config.app.addons.useAssetDataCatalog.ros2.cameraExtraction;
    return {
        CATALOG_CAMERA_MAX_FRAMES: String(camera.maxFramesPerRun),
        CATALOG_CAMERA_MAX_PIXELS: String(camera.maxPixelsPerFrame),
        CATALOG_CAMERA_MAX_BYTES: String(camera.maxBytesPerRun),
        CATALOG_CAMERA_MAX_SECONDS: String(camera.maxSecondsPerRun),
    };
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
    if (block.catalog.useFargateExtractor !== true) {
        fail(
            `${prefix}.${on[0]}.enabled needs app.addons.useAssetDataCatalog.catalog.useFargateExtractor, ` +
                "which runs the isolated batch compute, and that flag is not supported in this release. " +
                `Set ${prefix}.${on[0]}.enabled to false.`
        );
    }
}
