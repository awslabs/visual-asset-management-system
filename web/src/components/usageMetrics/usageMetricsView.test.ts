/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    EM_DASH,
    formatMetricCount,
    formatMetricDate,
    metricCount,
    metricLastBy,
    usageMetricsEnabled,
    withDatabaseUsageFields,
} from "./usageMetricsView";

describe("usageMetricsEnabled", () => {
    it("is on only when the USAGEMETRICS switch is listed", () => {
        expect(usageMetricsEnabled({ featuresEnabled: ["USAGEMETRICS", "LOCATIONSERVICES"] })).toBe(
            true
        );
        expect(usageMetricsEnabled({ featuresEnabled: ["LOCATIONSERVICES"] })).toBe(false);
        expect(usageMetricsEnabled({})).toBe(false);
        expect(usageMetricsEnabled({ featuresEnabled: "USAGEMETRICS" })).toBe(false);
        expect(usageMetricsEnabled(null)).toBe(false);
    });
});

describe("unreadable metrics are never zero", () => {
    it("returns null counts and a dash for missing metrics", () => {
        expect(metricCount(null, "dl")).toBeNull();
        expect(metricCount(undefined, "dl")).toBeNull();
        expect(metricCount({}, "dl")).toBeNull();
        expect(formatMetricCount(null)).toBe(EM_DASH);
        expect(formatMetricCount(0)).toBe("0");
        expect(formatMetricDate(null)).toBe(EM_DASH);
    });

    it("flattens a database row with null metrics to null fields", () => {
        const [row] = withDatabaseUsageFields([{ databaseId: "d", metrics: null }]);
        expect(row).toMatchObject({
            usageDownloads: null,
            usageUploads: null,
            usageFavorites: null,
            usageViewerDownloads: null,
            usageLastViewed: null,
        });
    });

    it("flattens counts and dates, and a real zero stays zero", () => {
        const [row] = withDatabaseUsageFields([
            {
                metrics: {
                    dl: { count: 7, lastAt: "2026-12-26T10:00:00.000Z" },
                    dlViewer: { count: 0 },
                    ul: { count: 2, lastAt: "2026-12-20T08:00:00.000Z" },
                    fav: { count: 4 },
                },
            },
        ]);
        expect(row.usageDownloads).toBe(7);
        expect(row.usageViewerDownloads).toBe(0);
        expect(row.usageFavorites).toBe(4);
        expect(row.usageLastDownload).toBe("2026-12-26T10:00:00.000Z");
        expect(row.usageLastViewed).toBeNull();
    });
});

describe("the actor", () => {
    it("is shown only when the API sent it", () => {
        expect(metricLastBy({ dl: { count: 1, lastAt: "x" } }, "dl")).toBeNull();
        expect(metricLastBy({ dl: { count: 1, lastAt: "x", lastBy: "alice" } }, "dl")).toBe(
            "alice"
        );
    });
});
