/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Configuration of the Asset Data Catalog add-on, `app.addons.useAssetDataCatalog`: its interface, the
 * defaults `getConfig()` fills in, the features that require a VPC, and its validation. `addonConfig.ts`
 * calls these from `getConfig()`. ConfigBuilder mirrors the block in
 * documentation/docusaurus-site/src/components/ConfigBuilder/addon/assetDataCatalog.ts.
 */
import type { Config } from "../config";
import type { ConfigAssetDataCatalogRos2 } from "./assetDataCatalogRos2Config";
import {
    applyAssetDataCatalogRos2Defaults,
    assetDataCatalogRos2VpcRequiringFeatures,
    ROS2_COMPUTE_SWITCHES,
    validateAssetDataCatalogRos2Config,
} from "./assetDataCatalogRos2Config";

// ============================================================================================
// Constants that shape the deployment
//
// Every value here is a default the add-on stack reads once the stack exists; no code reads them yet.
// ============================================================================================

/**
 * The launch limits of the catalog workflow when `launcher.launchRate` is absent: the most runs the launcher starts
 * per minute for one asset and for the whole workflow (0 is unlimited, as for the other shipped workflows).
 *
 * With the shipped `launcher.maxConcurrency` of 5 the slot rows hold at most 5 runs at once, so these limits do not
 * bind there. They bind a deployment that raises `maxConcurrency` (up to 1000): 60 runs a minute is one run per
 * second, about 600 concurrent extraction functions at one minute per run (the distributed map runs 10 at a time),
 * which stays inside Lambda's default account concurrency of 1,000. 6 per asset per minute is above the one run
 * a minute the 60 s upload batching window produces and below a reprocess loop. See
 * planning/feature-3000-workflow-execution-queue/specs/2026-12-31-catalog-launch-limits.md.
 */
export const ASSET_DATA_CATALOG_DEFAULT_LAUNCH_RATE = {
    perAssetPerMinute: 6,
    perWorkflowPerMinute: 60,
};

/** The largest launch limit; equals `MAX_LAUNCH_RATE` in config.ts and the backend's `launchThrottle.MAX_LAUNCH_RATE`. */
const MAX_CATALOG_LAUNCH_RATE = 6000;

/**
 * Defaults for `app.addons.useAssetDataCatalog`, each applied when its own field is absent. `enabled`
 * is not listed: it is false when absent, so a configuration with no block deploys none of the add-on.
 * The shipped `config.json` and every template set it to false; an operator turns the add-on on.
 */
const ASSET_DATA_CATALOG_DEFAULTS: Omit<ConfigAssetDataCatalog, "enabled" | "ros2"> = {
    launcher: {
        maxConcurrency: 5,
        batchingWindowSeconds: 60,
        launchRate: { ...ASSET_DATA_CATALOG_DEFAULT_LAUNCH_RATE },
    },
    catalog: {
        distributedMapMaxConcurrency: 10,
        maxLambdaExtractFileSizeMb: 2048,
        useFargateExtractor: false,
        reconcileSweepIntervalHours: 24,
        useCodeBuild: false,
    },
    query: {
        bytesScannedCutoffPerQuery: 10737418240,
        maxConcurrentQueries: 5,
        maxConcurrentQueriesPerUser: 2,
        maxQueryRuntimeSeconds: 600,
        resultReuseMaxAgeMinutes: 0,
        resultsRetentionDays: 7,
        maxAssetsPerDatabaseQuery: 5000,
        maxBytesScannedPerUserPerHour: 107374182400,
        scopedCredentials: "enforce",
    },
};

// ============================================================================================
// Constants used only to check configuration
//
// Nothing here reaches synthesized infrastructure. Each one exists so getConfig() can reject a bad
// value at synth, where the error names the offending field.
// ============================================================================================

/**
 * The partitions the add-on may be enabled in. An explicit `enabled: true` elsewhere (aws-cn, the ISO
 * partitions) is refused until support there is confirmed.
 */
export const ASSET_DATA_CATALOG_PARTITIONS = ["aws", "aws-us-gov", "aws-eusc"];

/** The values of `query.scopedCredentials`. */
export const SCOPED_CREDENTIALS_MODES = ["enforce", "off"];

/** The smallest `query.bytesScannedCutoffPerQuery`: Athena bills a minimum of 10 MB per query. */
const MIN_BYTES_SCANNED_CUTOFF = 10_000_000;

/** More concurrent queries than this exceed the default Athena DML active-query quota. */
const ATHENA_DML_QUOTA_WARNING_THRESHOLD = 20;

/**
 * With `app.govCloud.enabled` the launcher's `maxConcurrency` is the function's reserved concurrency, which must
 * cover Lambda's five SQS pollers.
 */
export const RESTRICTED_MIN_LAUNCHER_CONCURRENCY = 5;
/** The asset-sync function's reserved concurrency with `app.govCloud.enabled` (the builder's ASSET_SYNC_MAX_CONCURRENCY). */
export const RESTRICTED_ASSET_SYNC_RESERVED_CONCURRENCY = 5;

/** `app.addons.useAssetDataCatalog`. */
export interface ConfigAssetDataCatalog {
    enabled: boolean;
    launcher: {
        maxConcurrency: number;
        /**
         * Seconds the first upload of an asset's waiting catalog run is delayed, so a stream of uploads joins that
         * one run (per-asset micro-batching). 0 to 900 (the SQS message delay bound).
         */
        batchingWindowSeconds: number;
        /**
         * Launch limits of the catalog workflow, in runs per minute: one asset, and the whole workflow. 0 is
         * unlimited. The launcher takes each launch against them just before it calls executeWorkflow; a launch over
         * a limit waits and is tried again (like a launch that finds no free slot), it is never dropped. Sent to the
         * workflow's registration on every deploy, so the stored `systemConfig.launchRate` is this value.
         */
        launchRate: { perAssetPerMinute: number; perWorkflowPerMinute: number };
    };
    catalog: {
        distributedMapMaxConcurrency: number;
        maxLambdaExtractFileSizeMb: number;
        useFargateExtractor: boolean;
        reconcileSweepIntervalHours: number;
        /** Build the catalog container image in AWS CodeBuild instead of with local Docker. */
        useCodeBuild: boolean;
    };
    query: {
        bytesScannedCutoffPerQuery: number;
        maxConcurrentQueries: number;
        maxConcurrentQueriesPerUser: number;
        maxQueryRuntimeSeconds: number;
        resultReuseMaxAgeMinutes: number;
        resultsRetentionDays: number;
        maxAssetsPerDatabaseQuery: number;
        maxBytesScannedPerUserPerHour: number;
        /**
         * `enforce` (default): the query function starts each Athena query with a session of its own role
         * narrowed to the S3 prefixes, Glue tables and results location of that statement. `off`: it starts with
         * the role's own credentials. Defaults to `off` with pre-created VAMS stack roles, whose trust policy CDK
         * cannot change (the role must trust itself; see the configuration reference).
         */
        scopedCredentials: "enforce" | "off";
    };
    /** ROS 2 sub-switches and their caps (`assetDataCatalogRos2Config.ts`). */
    ros2: ConfigAssetDataCatalogRos2;
}

/** Fills in the add-on block: absent objects and keys take their defaults, a given value is kept. */
export function applyAssetDataCatalogDefaults(config: Config): void {
    const addons = config.app.addons;
    if (addons.useAssetDataCatalog == undefined) {
        addons.useAssetDataCatalog = {} as ConfigAssetDataCatalog;
    }
    const block = addons.useAssetDataCatalog;
    if (block.enabled == undefined) {
        block.enabled = false;
    }
    // With pre-created VAMS stack roles CDK cannot add the self-trust statement, so an unset mode is `off`.
    const preCreatedRoles = config.app.iamRoleConfig?.useCustomVamsStackRoles === true;
    const givenQuery = block.query as Record<string, unknown> | undefined;
    if (preCreatedRoles && (givenQuery == undefined || givenQuery.scopedCredentials == undefined)) {
        block.query = { ...(givenQuery ?? {}), scopedCredentials: "off" } as typeof block.query;
    }
    for (const group of ["launcher", "catalog", "query"] as const) {
        const given = block[group] as Record<string, unknown> | undefined;
        const filled: Record<string, unknown> = given == undefined ? {} : given;
        const defaults = ASSET_DATA_CATALOG_DEFAULTS[group] as Record<string, unknown>;
        for (const key of Object.keys(defaults)) {
            if (filled[key] == undefined) {
                filled[key] =
                    typeof defaults[key] === "object"
                        ? { ...(defaults[key] as object) }
                        : defaults[key];
            } else if (
                typeof defaults[key] === "object" &&
                typeof filled[key] === "object" &&
                filled[key] !== null &&
                !Array.isArray(filled[key])
            ) {
                // A nested block with one field set keeps the default of the other.
                filled[key] = { ...(defaults[key] as object), ...(filled[key] as object) };
            }
        }
        (block as unknown as Record<string, unknown>)[group] = filled;
    }
    applyAssetDataCatalogRos2Defaults(block);
}

/** The enabled add-on features that require a VPC, named as getConfig() reports them. */
export function assetDataCatalogVpcRequiringFeatures(config: Config): string[] {
    const block = config.app.addons.useAssetDataCatalog;
    return [
        ...(block.enabled && block.catalog.useFargateExtractor
            ? ["addons.useAssetDataCatalog.catalog.useFargateExtractor"]
            : []),
        ...assetDataCatalogRos2VpcRequiringFeatures(config),
    ];
}

/** Throws unless `value` is an integer in `[min, max]`. */
function integerInRange(key: string, value: unknown, min: number, max: number): void {
    if (typeof value !== "number" || !Number.isInteger(value) || value < min || value > max) {
        throw new Error(
            `Configuration Error: app.addons.useAssetDataCatalog.${key} must be a whole number ` +
                `from ${min} to ${max}. Received: ${JSON.stringify(value)}`
        );
    }
}

/** Throws unless `value` is an integer. */
function integerValue(key: string, value: unknown): void {
    if (typeof value !== "number" || !Number.isInteger(value)) {
        throw new Error(
            `Configuration Error: app.addons.useAssetDataCatalog.${key} must be a whole number. ` +
                `Received: ${JSON.stringify(value)}`
        );
    }
}

/** Validates the add-on block. Does nothing while the add-on is off. */
export function validateAssetDataCatalogConfig(config: Config): void {
    const block = config.app.addons.useAssetDataCatalog;
    if (typeof block.enabled !== "boolean") {
        throw new Error(
            "Configuration Error: app.addons.useAssetDataCatalog.enabled must be true or false " +
                `(a JSON boolean). Received: ${JSON.stringify(block.enabled)}`
        );
    }
    // Before the early return: a compute sub-switch that is on under an add-on that is off is refused.
    validateAssetDataCatalogRos2Config(config);
    if (!block.enabled) return;
    if (!ASSET_DATA_CATALOG_PARTITIONS.includes(config.env.partition)) {
        throw new Error(
            `Configuration Error: app.addons.useAssetDataCatalog is not available in the '${config.env.partition}' ` +
                `partition. It is offered in ${ASSET_DATA_CATALOG_PARTITIONS.join(", ")}. ` +
                "Set app.addons.useAssetDataCatalog.enabled to false."
        );
    }
    const { launcher, catalog, query } = block;
    if (typeof catalog.useFargateExtractor !== "boolean") {
        throw new Error(
            "Configuration Error: app.addons.useAssetDataCatalog.catalog.useFargateExtractor must be " +
                `true or false (a JSON boolean). Received: ${JSON.stringify(
                    catalog.useFargateExtractor
                )}`
        );
    }

    // The isolated batch compute is turned on by a ROS 2 compute sub-switch (`deriveFargateExtractor`), never by
    // this flag alone: a true here with every compute sub-switch off was set by hand.
    if (
        catalog.useFargateExtractor &&
        !ROS2_COMPUTE_SWITCHES.some((name) => block.ros2[name]?.enabled === true)
    ) {
        throw new Error(
            "Configuration Error: app.addons.useAssetDataCatalog.catalog.useFargateExtractor cannot be set " +
                "to true by hand. The isolated batch compute is turned on by a ROS 2 compute sub-switch " +
                "(app.addons.useAssetDataCatalog.ros2.cameraExtraction, pointCloudExtraction, " +
                "conversion or rangeReads). Set it to false, or enable one of them."
        );
    }

    if (typeof catalog.useCodeBuild !== "boolean") {
        throw new Error(
            "Configuration Error: app.addons.useAssetDataCatalog.catalog.useCodeBuild must be " +
                `true or false (a JSON boolean). Received: ${JSON.stringify(catalog.useCodeBuild)}`
        );
    }

    // Each range first, so an out-of-range value's message names its own key.
    integerInRange("launcher.maxConcurrency", launcher.maxConcurrency, 2, 1000);
    integerInRange("launcher.batchingWindowSeconds", launcher.batchingWindowSeconds, 0, 900);
    const launchRate = launcher.launchRate as unknown as Record<string, unknown> | null;
    if (typeof launchRate !== "object" || launchRate === null || Array.isArray(launchRate)) {
        throw new Error(
            "Configuration Error: app.addons.useAssetDataCatalog.launcher.launchRate must be an object with " +
                `perAssetPerMinute and perWorkflowPerMinute. Received: ${JSON.stringify(
                    launchRate
                )}`
        );
    }
    for (const key of Object.keys(launchRate)) {
        if (key !== "perAssetPerMinute" && key !== "perWorkflowPerMinute") {
            throw new Error(
                `Configuration Error: app.addons.useAssetDataCatalog.launcher.launchRate.${key} is not a launch ` +
                    "limit. Use perAssetPerMinute and perWorkflowPerMinute."
            );
        }
    }
    integerInRange(
        "launcher.launchRate.perAssetPerMinute",
        launchRate.perAssetPerMinute,
        0,
        MAX_CATALOG_LAUNCH_RATE
    );
    integerInRange(
        "launcher.launchRate.perWorkflowPerMinute",
        launchRate.perWorkflowPerMinute,
        0,
        MAX_CATALOG_LAUNCH_RATE
    );
    integerInRange(
        "catalog.distributedMapMaxConcurrency",
        catalog.distributedMapMaxConcurrency,
        1,
        100
    );
    integerInRange(
        "catalog.maxLambdaExtractFileSizeMb",
        catalog.maxLambdaExtractFileSizeMb,
        1,
        8192
    );
    integerInRange(
        "catalog.reconcileSweepIntervalHours",
        catalog.reconcileSweepIntervalHours,
        1,
        168
    );
    integerInRange("query.maxConcurrentQueries", query.maxConcurrentQueries, 1, 200);
    // At most 1,800 s, so a scoped session (runtime + 300 s, at most the one-hour limit of a role assuming itself)
    // always outlives the query.
    integerInRange("query.maxQueryRuntimeSeconds", query.maxQueryRuntimeSeconds, 30, 1800);
    if (!SCOPED_CREDENTIALS_MODES.includes(query.scopedCredentials as string)) {
        throw new Error(
            "Configuration Error: app.addons.useAssetDataCatalog.query.scopedCredentials must be enforce or off. " +
                `Received: ${JSON.stringify(query.scopedCredentials)}`
        );
    }
    if (query.scopedCredentials === "off") {
        console.warn(
            "Configuration Warning: app.addons.useAssetDataCatalog.query.scopedCredentials is off, so Athena " +
                "reads with the query function role's own grant (every asset bucket's base prefix) rather than " +
                "the prefixes of each query. The page filter still decides what a caller sees."
        );
    } else if (config.app.iamRoleConfig?.useCustomVamsStackRoles === true) {
        console.warn(
            "Configuration Warning: app.addons.useAssetDataCatalog.query.scopedCredentials is enforce with " +
                "pre-created VAMS stack roles. Add the query function role's own ARN to its trust policy and allow " +
                "it sts:AssumeRole on itself before deploying, or every query start answers 503."
        );
    }
    integerInRange("query.resultReuseMaxAgeMinutes", query.resultReuseMaxAgeMinutes, 0, 60);
    integerInRange("query.maxAssetsPerDatabaseQuery", query.maxAssetsPerDatabaseQuery, 1, 5000);

    // With app.govCloud.enabled (the GovCloud and EU Sovereign templates) the launcher and asset-sync queue mappings
    // carry no ScalingConfig; each function's reserved concurrency is the cap instead. Lambda polls an SQS source
    // with up to five pollers, so a reservation below that throttles them.
    if (config.app.govCloud?.enabled === true) {
        if (launcher.maxConcurrency < RESTRICTED_MIN_LAUNCHER_CONCURRENCY) {
            throw new Error(
                `Configuration Error: app.addons.useAssetDataCatalog.launcher.maxConcurrency must be at least ${RESTRICTED_MIN_LAUNCHER_CONCURRENCY} when app.govCloud.enabled is true. There the launcher's concurrency is the function's reserved concurrency, and Lambda runs up to five pollers on an SQS source, so a lower value throttles them and moves launch messages toward the dead-letter queue. Received: ${launcher.maxConcurrency}`
            );
        }
        console.warn(
            `Configuration Warning: app.govCloud.enabled is true, so the Asset Data Catalog reserves Lambda concurrency: ${launcher.maxConcurrency} for the launcher and ${RESTRICTED_ASSET_SYNC_RESERVED_CONCURRENCY} for asset sync. The account's unreserved concurrency in the Region must stay at least 100 after these reservations (Lambda's floor), or the deploy fails; check the account's concurrency quota before deploying.`
        );
    }

    // The four integer keys with no fixed upper bound, then their cross-field rules.
    integerValue("query.bytesScannedCutoffPerQuery", query.bytesScannedCutoffPerQuery);
    integerValue("query.maxConcurrentQueriesPerUser", query.maxConcurrentQueriesPerUser);
    integerValue("query.resultsRetentionDays", query.resultsRetentionDays);
    integerValue("query.maxBytesScannedPerUserPerHour", query.maxBytesScannedPerUserPerHour);

    if (query.bytesScannedCutoffPerQuery < MIN_BYTES_SCANNED_CUTOFF) {
        throw new Error(
            "Configuration Error: app.addons.useAssetDataCatalog.query.bytesScannedCutoffPerQuery must " +
                `be at least ${MIN_BYTES_SCANNED_CUTOFF} bytes (10 MB). ` +
                `Received: ${query.bytesScannedCutoffPerQuery}`
        );
    }
    if (
        query.maxConcurrentQueriesPerUser < 1 ||
        query.maxConcurrentQueriesPerUser > query.maxConcurrentQueries
    ) {
        throw new Error(
            "Configuration Error: app.addons.useAssetDataCatalog.query.maxConcurrentQueriesPerUser must " +
                `be at least 1 and at most query.maxConcurrentQueries (${query.maxConcurrentQueries}). ` +
                `Received: ${query.maxConcurrentQueriesPerUser}`
        );
    }
    if (query.resultsRetentionDays < 1) {
        throw new Error(
            "Configuration Error: app.addons.useAssetDataCatalog.query.resultsRetentionDays must be at " +
                `least 1. Received: ${query.resultsRetentionDays}`
        );
    }
    if (query.resultsRetentionDays * 1440 < query.resultReuseMaxAgeMinutes) {
        throw new Error(
            "Configuration Error: app.addons.useAssetDataCatalog.query.resultReuseMaxAgeMinutes " +
                `(${query.resultReuseMaxAgeMinutes}) must not exceed query.resultsRetentionDays ` +
                `(${query.resultsRetentionDays}) in minutes.`
        );
    }
    if (
        query.maxBytesScannedPerUserPerHour !== 0 &&
        query.maxBytesScannedPerUserPerHour < query.bytesScannedCutoffPerQuery
    ) {
        throw new Error(
            "Configuration Error: app.addons.useAssetDataCatalog.query.maxBytesScannedPerUserPerHour " +
                "must be 0 (off) or at least query.bytesScannedCutoffPerQuery " +
                `(${query.bytesScannedCutoffPerQuery}). Received: ${query.maxBytesScannedPerUserPerHour}`
        );
    }

    if (query.maxConcurrentQueries > ATHENA_DML_QUOTA_WARNING_THRESHOLD) {
        console.warn(
            `Configuration Warning: app.addons.useAssetDataCatalog.query.maxConcurrentQueries ` +
                `(${query.maxConcurrentQueries}) is above ${ATHENA_DML_QUOTA_WARNING_THRESHOLD}, the default ` +
                "Amazon Athena active DML query quota per account and Region. Queries over the quota fail " +
                "until the quota is raised."
        );
    }
    if (config.env.partition === "aws-eusc") {
        console.warn(
            "Configuration Warning: app.addons.useAssetDataCatalog is enabled in aws-eusc. The add-on is " +
                "synth-verified only in this partition; its services have not been validated there."
        );
    }
    if (config.env.partition === "aws-us-gov") {
        console.warn(
            "Configuration Warning: app.addons.useAssetDataCatalog is enabled in aws-us-gov. Athena " +
                "database names, partition values and query strings must not contain export-controlled " +
                "data, and asset ids and folder names appear in AWS Glue table Locations."
        );
    }
}
