/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

export const featuresEnabled = {
    LOCATIONSERVICES: "LOCATIONSERVICES",
    NOOPENSEARCH: "NOOPENSEARCH",
    ALLOWUNSAFEEVAL: "ALLOWUNSAFEEVAL",
    VECTORSEARCH: "VECTORSEARCH",
    // Download as Zip (prepared archive downloads); present only when app.pipelines.useZipDownloads.enabled
    ZIPDOWNLOADS: "ZIPDOWNLOADS",
    // Audit Log Search (the /audit API, page, CLI commands and MCP tools); present unless
    // app.auditLogging.search.enabled is false (off in the EU Sovereign template)
    AUDITLOGSEARCH: "AUDITLOGSEARCH",
    // Usage metrics and favorites (download, viewer, upload, workflow and favorite counts, the favorite
    // star); present unless app.usageMetrics.enabled is false. The API still enforces every call.
    USAGEMETRICS: "USAGEMETRICS",
    // Run-time bucket registration (POST /buckets/register and the /buckets/{bucketId} routes);
    // present only when app.assetBuckets.runtimeRegistration.enabled. The Bucket Management page
    // lists buckets without it, read-only.
    RUNTIMEBUCKETS: "RUNTIMEBUCKETS",
};

/**
 * Coerce a feature-switch value into a string array so consumers can safely call
 * `.includes(...)`. The secure-config API is expected to return an array, but a
 * malformed or legacy response (boolean, undefined, comma-separated string) must
 * not crash the pages that read it. Returns an empty array for any non-array,
 * except a non-empty string which is split on commas.
 */
export function normalizeFeaturesEnabled(value: any): string[] {
    if (Array.isArray(value)) {
        return value.filter((v): v is string => typeof v === "string");
    }
    if (typeof value === "string" && value.trim() !== "") {
        return value
            .split(",")
            .map((v) => v.trim())
            .filter((v) => v !== "");
    }
    return [];
}
