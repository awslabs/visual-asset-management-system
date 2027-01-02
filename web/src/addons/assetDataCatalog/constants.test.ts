/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as fs from "fs";
import * as path from "path";
import { appCache } from "../../services/appCache";
import { addonFeaturesEnabled } from "../addonFeatures";
import {
    DATA_CATALOG_ASSETS_PER_STATEMENT,
    DATA_CATALOG_API_ROUTES,
    databaseQueryScopeText,
    FAILURE_REASON_TEXT,
    isAssetDataCatalogFeatureEnabled,
    nextPollDelayMs,
} from "./constants";

/** The codes the Python file declares and the keys the web holds, each side's extras. */
function catalogCodeDiff(pythonText: string, keys: string[]) {
    const python = Array.from(pythonText.matchAll(/^ERROR_[A-Z_]+\s*=\s*"([A-Z][A-Za-z]+)"/gm)).map(
        (m) => m[1]
    );
    return {
        onlyInPython: python.filter((c) => !keys.includes(c)),
        onlyInWeb: keys.filter((c) => !python.includes(c)),
    };
}

const PYTHON = fs.readFileSync(
    path.resolve(
        __dirname,
        "../../../../backendPipelines/system/assetDataCatalog/lambda/catalogConstants.py"
    ),
    "utf8"
);

describe("constants", () => {
    test("the route templates", () => {
        expect(Object.values(DATA_CATALOG_API_ROUTES).length).toBeGreaterThan(0);
        for (const route of Object.values(DATA_CATALOG_API_ROUTES)) {
            // The add-on's own routes, and the core job routes ROS 2 jobs start, list and cancel through.
            expect(route.startsWith("/addon/data-catalog/") || route.startsWith("/jobs")).toBe(
                true
            );
        }
        expect(Object.values(DATA_CATALOG_API_ROUTES).some((r) => r.includes("ros2-jobs"))).toBe(
            false
        );
    });

    test("poll delays", () => {
        expect([0, 1, 2, 3, 4, 5, 6].map(nextPollDelayMs)).toEqual([
            1000, 2000, 4000, 8000, 10000, 10000, 10000,
        ]);
    });

    test("the switch is read from the cached config", () => {
        jest.spyOn(appCache, "getItem").mockReturnValue({
            featuresEnabled: [addonFeaturesEnabled.ASSET_DATA_CATALOG_ADDON],
        });
        expect(isAssetDataCatalogFeatureEnabled()).toBe(true);
        jest.spyOn(appCache, "getItem").mockReturnValue({ featuresEnabled: [] });
        expect(isAssetDataCatalogFeatureEnabled()).toBe(false);
    });

    test("each failure text is its own sentence and names no code", () => {
        const texts = Object.values(FAILURE_REASON_TEXT);
        expect(new Set(texts).size).toBe(texts.length);
        for (const [code, text] of Object.entries(FAILURE_REASON_TEXT)) {
            expect(text).not.toContain(code);
        }
    });

    test("the codes match catalogConstants.py", () => {
        const count = Array.from(
            PYTHON.matchAll(/^ERROR_[A-Z_]+\s*=\s*"([A-Z][A-Za-z]+)"/gm)
        ).length;
        expect(count).toBeGreaterThan(0);
        expect(catalogCodeDiff(PYTHON, Object.keys(FAILURE_REASON_TEXT))).toEqual({
            onlyInPython: [],
            onlyInWeb: [],
        });
    });

    test("every code in catalogConstants.py has a non-empty text", () => {
        const codes = Array.from(PYTHON.matchAll(/^ERROR_[A-Z_]+\s*=\s*"([A-Z][A-Za-z]+)"/gm)).map(
            (m) => m[1]
        );
        for (const code of codes) {
            expect(FAILURE_REASON_TEXT[code]?.trim().length).toBeGreaterThan(20);
        }
    });

    test("catalogCodeDiff reports a code on one side only", () => {
        const keys = Object.keys(FAILURE_REASON_TEXT);
        expect(
            catalogCodeDiff(PYTHON + '\nERROR_PROBE = "DataCatalogProbeCode"\n', keys).onlyInPython
        ).toEqual(["DataCatalogProbeCode"]);
        expect(catalogCodeDiff(PYTHON, [...keys, "DataCatalogMissingProbe"]).onlyInWeb).toEqual([
            "DataCatalogMissingProbe",
        ]);
    });
});

describe("query across assets", () => {
    test("the assets-per-statement limit is the compiler's", () => {
        const compiler = fs.readFileSync(
            path.resolve(
                __dirname,
                "../../../../backend/backend/handlers/addon/assetDataCatalog/dataCatalogQueryCompiler.py"
            ),
            "utf8"
        );
        const match = /^MAX_UNION_BRANCHES_PER_STATEMENT\s*=\s*(\d+)/m.exec(compiler);
        expect(match).not.toBeNull();
        expect(Number(match![1])).toBe(DATA_CATALOG_ASSETS_PER_STATEMENT);
    });

    test("the database scope line follows the table list the API returned", () => {
        expect(databaseQueryScopeText(false)).toMatch(/not the data tables inside their files/);
        expect(databaseQueryScopeText(true)).not.toMatch(/not the data tables/);
        expect(databaseQueryScopeText(true)).toMatch(/one data table across every/);
    });
});
