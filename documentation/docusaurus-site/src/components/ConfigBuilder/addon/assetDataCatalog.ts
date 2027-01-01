/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The ConfigBuilder mirror of the Asset Data Catalog add-on block, `app.addons.useAssetDataCatalog`:
 * its form fields, its entry in the VPC-requiring features, the rules ported from
 * infra/config/addon/assetDataCatalogConfig.ts, its template defaults, and the paths edited only in
 * the downloaded config.json. `index.ts` joins each into the core tables.
 *
 * Each rule section names the check it mirrors by the `validateAssetDataCatalogConfig()` error or
 * warning text it ports; search assetDataCatalogConfig.ts for the quoted string to find it.
 */

import type { ConfigShape, DerivedChange, FieldMeta, Rule } from "../types";
import { getByPath, setByPath } from "../pathUtils";
import { g, isAbsent, partitionForRegionName } from "../ruleHelpers";
import type { VpcRequiringFeature } from "../ruleHelpers";

const BLOCK = "app.addons.useAssetDataCatalog";

/** Add-on paths with no field of their own: the named-interface block, which the sync test's walker records. */
export const ASSET_DATA_CATALOG_JSON_ONLY_PATHS: readonly string[] = [
    // The block is a named interface, which configBuilderSync.test.ts records as a path of its own;
    // `launcher`, `catalog` and `query` are inline type literals it walks into.
    "app.addons.useAssetDataCatalog",
    // The ROS 2 sub-switch objects and the numeric caps of the compute sub-switches are edited in the downloaded
    // config.json; their enabled flags have fields.
    "app.addons.useAssetDataCatalog.ros2",
    "app.addons.useAssetDataCatalog.ros2.healthStats",
    "app.addons.useAssetDataCatalog.ros2.cameraExtraction",
    "app.addons.useAssetDataCatalog.ros2.cameraExtraction.maxFramesPerRun",
    "app.addons.useAssetDataCatalog.ros2.cameraExtraction.maxPixelsPerFrame",
    "app.addons.useAssetDataCatalog.ros2.cameraExtraction.maxBytesPerRun",
    "app.addons.useAssetDataCatalog.ros2.cameraExtraction.maxSecondsPerRun",
    "app.addons.useAssetDataCatalog.ros2.pointCloudExtraction",
    "app.addons.useAssetDataCatalog.ros2.pointCloudExtraction.maxPointsPerCloud",
    "app.addons.useAssetDataCatalog.ros2.pointCloudExtraction.maxCloudsPerRun",
    "app.addons.useAssetDataCatalog.ros2.pointCloudExtraction.maxBytesPerRun",
    "app.addons.useAssetDataCatalog.ros2.pointCloudExtraction.maxSecondsPerRun",
    "app.addons.useAssetDataCatalog.ros2.conversion",
    "app.addons.useAssetDataCatalog.ros2.conversion.maxBytesPerRun",
    "app.addons.useAssetDataCatalog.ros2.conversion.maxSecondsPerRun",
    "app.addons.useAssetDataCatalog.ros2.rangeReads",
    "app.addons.useAssetDataCatalog.ros2.rangeReads.maxBagBytes",
    "app.addons.useAssetDataCatalog.ros2.rangeReads.maxSecondsPerRun",
];

/** The add-on block of the template JSONs (the commercial values; the restricted presets turn `enabled` off). */
export const ASSET_DATA_CATALOG_DEFAULTS: ConfigShape = {
    useAssetDataCatalog: {
        enabled: true,
        launcher: {
            maxConcurrency: 5,
            batchingWindowSeconds: 60,
            launchRate: { perAssetPerMinute: 6, perWorkflowPerMinute: 60 },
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
        ros2: {
            healthStats: { enabled: true },
            cameraExtraction: {
                enabled: false,
                maxFramesPerRun: 10000,
                maxPixelsPerFrame: 33177600,
                maxBytesPerRun: 10737418240,
                maxSecondsPerRun: 3600,
            },
            pointCloudExtraction: {
                enabled: false,
                maxPointsPerCloud: 20000000,
                maxCloudsPerRun: 1000,
                maxBytesPerRun: 10737418240,
                maxSecondsPerRun: 3600,
            },
            conversion: { enabled: false, maxBytesPerRun: 68719476736, maxSecondsPerRun: 7200 },
            rangeReads: { enabled: false, maxBagBytes: 1099511627776, maxSecondsPerRun: 7200 },
        },
    },
};

/**
 * Turns the add-on off in a restricted-partition preset (GovCloud, EU Sovereign): the presets turn it on
 * in the commercial partition only, and ship the ROS 2 health statistics off with it.
 * `getConfig()` treats a configuration with no block as off.
 */
export function applyAssetDataCatalogRestrictedPartitionDefaults(cfg: ConfigShape): void {
    const block = getByPath(cfg, BLOCK);
    if (block && typeof block === "object") {
        block.enabled = false;
        if (block.ros2?.healthStats) block.ros2.healthStats.enabled = false;
    }
}

const enabled = (c: ConfigShape): boolean => !!g(c, `${BLOCK}.enabled`);

/** The ROS 2 sub-switches that run compute (assetDataCatalogRos2Config.ts: `ROS2_COMPUTE_SWITCHES`). */
const ROS2_COMPUTE = ["cameraExtraction", "pointCloudExtraction", "conversion"] as const;
const ROS2_COMPUTE_LABELS: Record<(typeof ROS2_COMPUTE)[number], string> = {
    cameraExtraction: "camera extraction",
    pointCloudExtraction: "point-cloud extraction",
    conversion: "bag conversion",
};

/** Range checks: key, label, minimum, maximum (null: no fixed maximum), help. */
const RANGES: ReadonlyArray<{
    ruleId: string;
    key: string;
    label: string;
    min: number;
    max: number | null;
    help: string;
}> = [
    {
        ruleId: "data-catalog-launcher-max-concurrency",
        key: "launcher.maxConcurrency",
        label: "Data Catalog: launcher concurrency",
        min: 2,
        max: 1000,
        help: "Whole number from 2 to 1000. The most catalog runs that hold a concurrency slot at once; a launch with none free waits in the launcher queue. Also the launcher's SQS event source maximum concurrency.",
    },
    {
        ruleId: "data-catalog-launcher-batching-window",
        key: "launcher.batchingWindowSeconds",
        label: "Data Catalog: batching window (seconds)",
        min: 0,
        max: 900,
        help: "Whole number from 0 to 900. How long the first upload of an asset's waiting catalog run is delayed, so the uploads that follow join that one run. Each asset has at most one catalog run in flight and one waiting.",
    },
    {
        ruleId: "data-catalog-launcher-launch-rate-per-asset",
        key: "launcher.launchRate.perAssetPerMinute",
        label: "Data Catalog: launch limit per asset (per minute)",
        min: 0,
        max: 6000,
        help: "Whole number from 0 (unlimited) to 6000. Most catalog runs the launcher starts per minute for one asset. A launch over the limit waits and is tried again; nothing is dropped. Default 6.",
    },
    {
        ruleId: "data-catalog-launcher-launch-rate-per-workflow",
        key: "launcher.launchRate.perWorkflowPerMinute",
        label: "Data Catalog: launch limit for the workflow (per minute)",
        min: 0,
        max: 6000,
        help: "Whole number from 0 (unlimited) to 6000. Most catalog runs the launcher starts per minute for the whole workflow. A launch over the limit waits and is tried again; nothing is dropped. Default 60. It binds only when launcher concurrency is raised well above 5.",
    },
    {
        ruleId: "data-catalog-distributed-map-max-concurrency",
        key: "catalog.distributedMapMaxConcurrency",
        label: "Data Catalog: parallel file extractions",
        min: 1,
        max: 100,
        help: "Whole number from 1 to 100. Files one catalog run extracts in parallel.",
    },
    {
        ruleId: "data-catalog-max-lambda-extract-file-size",
        key: "catalog.maxLambdaExtractFileSizeMb",
        label: "Data Catalog: largest file extracted by Lambda (MB)",
        min: 1,
        max: 8192,
        help: "Whole number from 1 to 8192. Files above this size are skipped by the Lambda extractor, or go to the Fargate extractor when it is on.",
    },
    {
        ruleId: "data-catalog-reconcile-sweep-interval",
        key: "catalog.reconcileSweepIntervalHours",
        label: "Data Catalog: reconcile sweep interval (hours)",
        min: 1,
        max: 168,
        help: "Whole number from 1 to 168. How often the sweep compares the catalog with the asset buckets.",
    },
    {
        ruleId: "data-catalog-bytes-scanned-cutoff",
        key: "query.bytesScannedCutoffPerQuery",
        label: "Data Catalog: bytes scanned limit per query",
        min: 10000000,
        max: null,
        help: "Whole number of bytes, at least 10000000 (10 MB). A query scanning more is cancelled.",
    },
    {
        ruleId: "data-catalog-max-concurrent-queries",
        key: "query.maxConcurrentQueries",
        label: "Data Catalog: concurrent queries",
        min: 1,
        max: 200,
        help: "Whole number from 1 to 200. Queries the deployment runs at once. More than 20 can exceed the default Amazon Athena active DML query quota.",
    },
    {
        ruleId: "data-catalog-max-concurrent-queries-per-user",
        key: "query.maxConcurrentQueriesPerUser",
        label: "Data Catalog: concurrent queries per user",
        min: 1,
        max: null,
        help: "Whole number, at least 1 and at most the deployment's concurrent queries.",
    },
    {
        ruleId: "data-catalog-max-query-runtime",
        key: "query.maxQueryRuntimeSeconds",
        label: "Data Catalog: query runtime limit (seconds)",
        min: 30,
        max: 1800,
        help: "Whole number from 30 to 1800.",
    },
    {
        ruleId: "data-catalog-result-reuse-max-age",
        key: "query.resultReuseMaxAgeMinutes",
        label: "Data Catalog: result reuse age (minutes)",
        min: 0,
        max: 60,
        help: "Whole number from 0 to 60. 0 turns result reuse off.",
    },
    {
        ruleId: "data-catalog-results-retention",
        key: "query.resultsRetentionDays",
        label: "Data Catalog: results retention (days)",
        min: 1,
        max: null,
        help: "Whole number, at least 1. How long query results stay in the results bucket.",
    },
    {
        ruleId: "data-catalog-max-assets-per-database-query",
        key: "query.maxAssetsPerDatabaseQuery",
        label: "Data Catalog: assets per database query",
        min: 1,
        max: 5000,
        help: "Whole number from 1 to 5000. Assets one database-wide query may span.",
    },
    {
        ruleId: "data-catalog-max-bytes-scanned-per-user-per-hour",
        key: "query.maxBytesScannedPerUserPerHour",
        label: "Data Catalog: bytes scanned per user per hour",
        min: 0,
        max: null,
        help: "Whole number of bytes: 0 (off) or at least the bytes scanned limit per query.",
    },
];

/** The add-on's form fields, rendered at the end of the Add-ons section. */
export const ASSET_DATA_CATALOG_FIELDS: FieldMeta[] = [
    {
        path: `${BLOCK}.enabled`,
        label: "Asset Data Catalog",
        input: "boolean",
        section: "addons",
        advanced: true,
        help: "Query tabular and structured data in assets with Amazon Athena. On by default in the commercial partition; off in GovCloud and EU Sovereign, where it needs the operator's export-control review.",
    },
    ...RANGES.map(
        (r): FieldMeta => ({
            path: `${BLOCK}.${r.key}`,
            label: r.label,
            input: "number",
            section: "addons",
            advanced: true,
            min: r.min,
            help: r.help,
            visibleWhen: enabled,
        })
    ),
    {
        path: `${BLOCK}.catalog.useFargateExtractor`,
        label: "Data Catalog: Fargate extractor",
        input: "boolean",
        section: "addons",
        advanced: true,
        help: "The isolated batch compute (AWS Batch on Fargate). A ROS 2 compute sub-switch below turns it on and getConfig() sets this to true for it; it cannot be set to true by hand. Files above the Lambda size limit are skipped while it is off.",
        visibleWhen: enabled,
    },
    {
        path: `${BLOCK}.ros2.healthStats.enabled`,
        label: "Data Catalog: ROS 2 bag health statistics",
        input: "boolean",
        section: "addons",
        advanced: true,
        help: "Per-topic message count, rate, largest gap, out-of-order messages and clock jumps for ROS 2 and MCAP bags, computed during extraction at no extra compute. On by default in the commercial partition. Bags catalogued before it was on show statistics after a reprocess.",
        visibleWhen: enabled,
    },
    ...ROS2_COMPUTE.map(
        (name): FieldMeta => ({
            path: `${BLOCK}.ros2.${name}.enabled`,
            label: `Data Catalog: ROS 2 ${ROS2_COMPUTE_LABELS[name]}`,
            input: "boolean",
            section: "addons",
            advanced: true,
            help: `Runs on the isolated batch compute (AWS Batch on Fargate in the isolated subnets), which needs the global VPC, and bills only while a job runs. Off by default; not offered in the EU Sovereign partition. Its caps (ros2.${name}.*) are edited in the downloaded config.json.`,
            visibleWhen: enabled,
        })
    ),
    {
        path: `${BLOCK}.ros2.rangeReads.enabled`,
        label: "Data Catalog: ROS 2 range reads",
        input: "boolean",
        section: "addons",
        advanced: true,
        help: "Not available: ranged reads of bags above the whole-file download bound are not built yet. Leave this off. Its caps are edited in the downloaded config.json.",
        visibleWhen: enabled,
    },
    {
        path: `${BLOCK}.query.scopedCredentials`,
        label: "Data Catalog: query-scoped read access",
        input: "select",
        section: "addons",
        advanced: true,
        options: [
            { value: "enforce", label: "enforce: each query reads only its own tables' folders" },
            { value: "off", label: "off: queries read with the query function's whole grant" },
        ],
        help: "enforce (default) starts each Athena query with a session of the query function's own role narrowed to the folders, tables and results location of that query. With pre-created VAMS stack roles the default is off, because the role must trust itself and CDK cannot change a pre-created role's trust.",
        visibleWhen: enabled,
    },
    {
        path: `${BLOCK}.catalog.useCodeBuild`,
        label: "Data Catalog: build the image in CodeBuild",
        input: "boolean",
        section: "addons",
        advanced: true,
        help: "Build the catalog pipeline's container image in AWS CodeBuild instead of with local Docker.",
        visibleWhen: enabled,
    },
];

/** The add-on's entry in the enabled features that require a VPC (assetDataCatalogConfig.ts: `assetDataCatalogVpcRequiringFeatures`). */
export const ASSET_DATA_CATALOG_VPC_REQUIRING_FEATURES: VpcRequiringFeature[] = [
    {
        id: "vpc-required-asset-data-catalog-fargate-extractor",
        label: "addons.useAssetDataCatalog.catalog.useFargateExtractor",
        fieldPaths: [`${BLOCK}.catalog.useFargateExtractor`],
        appliesWhen: (c) => enabled(c) && !!g(c, `${BLOCK}.catalog.useFargateExtractor`),
    },
    // Each enabled ROS 2 compute sub-switch (assetDataCatalogRos2Config.ts: `assetDataCatalogRos2VpcRequiringFeatures`).
    ...ROS2_COMPUTE.map(
        (name): VpcRequiringFeature => ({
            id: `vpc-required-asset-data-catalog-ros2-${name}`,
            label: `addons.useAssetDataCatalog.ros2.${name}`,
            fieldPaths: [`${BLOCK}.ros2.${name}.enabled`],
            appliesWhen: (c) => enabled(c) && g(c, `${BLOCK}.ros2.${name}.enabled`) === true,
        })
    ),
];

/** True when a present value is not an integer in the range (an absent value is backfilled). */
function outOfRange(c: ConfigShape, key: string, min: number, max: number | null): boolean {
    const v = g(c, `${BLOCK}.${key}`);
    if (isAbsent(v)) return false;
    return typeof v !== "number" || !Number.isInteger(v) || v < min || (max !== null && v > max);
}

/** The value of a key when it is a number, else undefined. */
function num(c: ConfigShape, key: string): number | undefined {
    const v = g(c, `${BLOCK}.${key}`);
    return typeof v === "number" ? v : undefined;
}

export const ASSET_DATA_CATALOG_RULES: Rule[] = [
    // ----- ROS 2 compute sub-switches (assetDataCatalogRos2Config.ts: "while app.addons.useAssetDataCatalog.enabled is false") -----
    ...ROS2_COMPUTE.map(
        (name): Rule => ({
            id: `data-catalog-ros2-${name}-needs-addon`,
            severity: "error",
            fieldPaths: [`${BLOCK}.ros2.${name}.enabled`, `${BLOCK}.enabled`],
            appliesWhen: (c) => g(c, `${BLOCK}.ros2.${name}.enabled`) === true && !enabled(c),
            message: `addons.useAssetDataCatalog.ros2.${name}.enabled is true while addons.useAssetDataCatalog.enabled is false. A compute sub-switch needs the add-on. Set the sub-switch to false, or enable the add-on.`,
        })
    ),
    // ----- Held sub-switch (assetDataCatalogRos2Config.ts: "has no feature in this release") -----
    {
        id: "data-catalog-ros2-rangeReads-unavailable",
        severity: "error",
        fieldPaths: [`${BLOCK}.ros2.rangeReads.enabled`],
        appliesWhen: (c) => g(c, `${BLOCK}.ros2.rangeReads.enabled`) === true,
        message:
            "addons.useAssetDataCatalog.ros2.rangeReads.enabled is true, but rangeReads has no feature in this release (ranged reads of bags above the whole-file download bound are not built yet). Set it to false.",
    },
    // ----- ROS 2 compute sub-switches (assetDataCatalogRos2Config.ts: "availability in the aws-eusc partition is unverified") -----
    {
        id: "data-catalog-ros2-compute-eusovereign",
        severity: "error",
        fieldPaths: [...ROS2_COMPUTE.map((name) => `${BLOCK}.ros2.${name}.enabled`), "env.region"],
        appliesWhen: (c) =>
            enabled(c) &&
            partitionForRegionName(g(c, "env.region")) === "aws-eusc" &&
            ROS2_COMPUTE.some((name) => g(c, `${BLOCK}.ros2.${name}.enabled`) === true),
        message:
            "A ROS 2 compute sub-switch needs the isolated batch compute (AWS Batch on Fargate), whose availability in the aws-eusc partition is unverified. Set it to false.",
    },
    // ----- Fargate extractor (assetDataCatalogConfig.ts: "cannot be set to true by hand") -----
    {
        id: "data-catalog-fargate-extractor-by-hand",
        severity: "error",
        fieldPaths: [
            `${BLOCK}.catalog.useFargateExtractor`,
            ...ROS2_COMPUTE.map((name) => `${BLOCK}.ros2.${name}.enabled`),
        ],
        appliesWhen: (c) =>
            enabled(c) &&
            g(c, `${BLOCK}.catalog.useFargateExtractor`) === true &&
            !ROS2_COMPUTE.some((name) => g(c, `${BLOCK}.ros2.${name}.enabled`) === true),
        message:
            "addons.useAssetDataCatalog.catalog.useFargateExtractor cannot be set to true by hand. The isolated batch compute is turned on by a ROS 2 compute sub-switch (cameraExtraction, pointCloudExtraction, conversion or rangeReads). Set it to false, or enable one of them.",
    },
    // ----- Ranges (assetDataCatalogConfig.ts: "must be a whole number from ... to ...") -----
    ...RANGES.map((r): Rule => {
        const range = r.max === null ? `at least ${r.min}` : `from ${r.min} to ${r.max}`;
        let extra: (c: ConfigShape) => boolean = () => false;
        let tail = "";
        if (r.key === "query.maxConcurrentQueriesPerUser") {
            // assetDataCatalogConfig.ts: "must be at least 1 and at most query.maxConcurrentQueries"
            extra = (c) => {
                const user = num(c, r.key);
                const all = num(c, "query.maxConcurrentQueries") ?? 5;
                return user !== undefined && user > all;
            };
            tail = " and at most query.maxConcurrentQueries";
        } else if (r.key === "query.maxBytesScannedPerUserPerHour") {
            // assetDataCatalogConfig.ts: "must be 0 (off) or at least query.bytesScannedCutoffPerQuery"
            extra = (c) => {
                const hour = num(c, r.key);
                const cutoff = num(c, "query.bytesScannedCutoffPerQuery") ?? 10737418240;
                return hour !== undefined && hour !== 0 && hour < cutoff;
            };
            tail = ", and either 0 (off) or at least query.bytesScannedCutoffPerQuery";
        }
        return {
            id: r.ruleId,
            severity: "error",
            fieldPaths: [`${BLOCK}.${r.key}`],
            appliesWhen: (c) => enabled(c) && (outOfRange(c, r.key, r.min, r.max) || extra(c)),
            message: `addons.useAssetDataCatalog.${r.key} must be a whole number ${range}${tail}.`,
        };
    }),

    // ----- Warnings -----
    {
        // assetDataCatalogConfig.ts: "is above 20, the default Amazon Athena active DML query quota"
        id: "data-catalog-max-concurrent-queries-quota",
        severity: "warning",
        fieldPaths: [`${BLOCK}.query.maxConcurrentQueries`],
        appliesWhen: (c) => {
            const v = num(c, "query.maxConcurrentQueries");
            return enabled(c) && v !== undefined && v > 20;
        },
        message:
            "addons.useAssetDataCatalog.query.maxConcurrentQueries is above 20, the default Amazon Athena active DML query quota per account and Region. Queries over the quota fail until the quota is raised.",
    },
    {
        // assetDataCatalogConfig.ts: "must be at least 5 when app.govCloud.enabled is true"
        id: "data-catalog-restricted-launcher-min-concurrency",
        severity: "error",
        fieldPaths: [`${BLOCK}.launcher.maxConcurrency`, "app.govCloud.enabled"],
        appliesWhen: (c) => {
            const v = num(c, "launcher.maxConcurrency");
            return enabled(c) && g(c, "app.govCloud.enabled") === true && v !== undefined && v < 5;
        },
        message:
            "addons.useAssetDataCatalog.launcher.maxConcurrency must be at least 5 when app.govCloud.enabled is true: there it is the launcher function's reserved concurrency, and Lambda runs up to five pollers on an SQS source. The account's unreserved concurrency must stay at least 100 after the launcher's and asset sync's (5) reservations.",
    },
    {
        // assetDataCatalogConfig.ts: "is not available in the '...' partition"
        id: "data-catalog-partition",
        severity: "error",
        fieldPaths: [`${BLOCK}.enabled`, "env.region"],
        appliesWhen: (c) => {
            const partition = partitionForRegionName(g(c, "env.region"));
            return (
                enabled(c) &&
                partition !== undefined &&
                !["aws", "aws-us-gov", "aws-eusc"].includes(partition)
            );
        },
        message:
            "addons.useAssetDataCatalog is not available in this deployment Region's partition; it is offered in aws, aws-us-gov and aws-eusc. Set app.addons.useAssetDataCatalog.enabled to false.",
    },
    {
        // assetDataCatalogConfig.ts: "is enabled in aws-eusc. The add-on is synth-verified only"
        id: "data-catalog-synth-verified-eusc",
        severity: "warning",
        fieldPaths: [`${BLOCK}.enabled`, "env.region"],
        appliesWhen: (c) => enabled(c) && partitionForRegionName(g(c, "env.region")) === "aws-eusc",
        message:
            "addons.useAssetDataCatalog is enabled in aws-eusc. The add-on is synth-verified only in this partition; its services have not been validated there.",
    },
    {
        // assetDataCatalogConfig.ts: "is enabled in aws-us-gov. Athena database names ..."
        // Keys on the Region's partition, not on app.govCloud.enabled.
        id: "data-catalog-export-control-govcloud",
        severity: "warning",
        fieldPaths: [`${BLOCK}.enabled`, "env.region"],
        appliesWhen: (c) =>
            enabled(c) && partitionForRegionName(g(c, "env.region")) === "aws-us-gov",
        message:
            "addons.useAssetDataCatalog is enabled in aws-us-gov. Athena database names, partition values and query strings must not contain export-controlled data, and asset ids and folder names appear in AWS Glue table Locations.",
    },
];

/**
 * `getConfig()` backfills absent keys and derives one value: `catalog.useFargateExtractor` is true while a ROS 2
 * compute sub-switch is on (assetDataCatalogRos2Config.ts: `deriveFargateExtractor`).
 */
export function applyAssetDataCatalogDerived(
    input: ConfigShape,
    changes: DerivedChange[]
): ConfigShape {
    if (
        ROS2_COMPUTE.some((name) => g(input, `${BLOCK}.ros2.${name}.enabled`) === true) &&
        g(input, `${BLOCK}.catalog.useFargateExtractor`) !== true
    ) {
        changes.push({
            path: `${BLOCK}.catalog.useFargateExtractor`,
            to: true,
            reason: "A ROS 2 compute sub-switch runs on the isolated batch compute; getConfig() resolves this to true while one is on.",
        });
        return setByPath(input, `${BLOCK}.catalog.useFargateExtractor`, true);
    }
    return input;
}
