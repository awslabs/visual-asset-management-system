/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as fs from "fs";
import * as path from "path";
import { appCache } from "../../services/appCache";
import { addonFeaturesEnabled } from "../addonFeatures";
import {
    DATA_CATALOG_API_ROUTES,
    FAILURE_REASON_TEXT,
    isAssetDataCatalogFeatureEnabled,
    nextPollDelayMs,
} from "./constants";

const EXPECTED_FAILURE_REASON_TEXT: Record<string, string> = {
    AssetNotSetForDataCatalog: "This asset is not set for Data Catalog.",
    DataCatalogFolderConflict:
        "The asset has a catalog/ folder without a valid catalog/schema.json.",
    DataCatalogSchemaIncompatible: "The asset's data does not match its catalog schema.",
    DataCatalogBucketKeyNotConfigured:
        "The asset's bucket is not configured for Data Catalog. Contact your administrator.",
    DataCatalogAssetLocationNotSupported:
        "This asset's storage location is not supported by Data Catalog.",
    DataCatalogCommitConflict:
        "The catalog changed while this build was committing. Reprocess the asset.",
    DataCatalogCommitFailed: "The catalog build failed while committing. Reprocess the asset.",
    DataCatalogAssetBucketCrossRegion:
        "This asset's bucket is in another AWS Region, which Data Catalog does not support.",
    DataCatalogAssetBucketNotVersioned:
        "This asset's bucket does not have S3 versioning enabled, which Data Catalog requires. Contact your administrator.",
    DataCatalogTemplateValueInvalid:
        "The Data Catalog system template holds an invalid value. Contact your administrator.",
    DataCatalogTableRegistrationFailed:
        "Some of this asset's tables could not be registered. The latest catalog report names them.",
    DataCatalogGlueCatalogAccessDenied:
        "Data Catalog cannot use this account's AWS Glue Data Catalog. Contact your administrator.",
    DataCatalogAssetLocationShared:
        "Another asset is stored at this asset's location, which Data Catalog does not support.",
};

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
        expect(Object.values(DATA_CATALOG_API_ROUTES)).toHaveLength(7);
        for (const route of Object.values(DATA_CATALOG_API_ROUTES)) {
            expect(route.startsWith("/addon/data-catalog/")).toBe(true);
        }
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

    test("FAILURE_REASON_TEXT holds the thirteen codes and their texts", () => {
        expect(FAILURE_REASON_TEXT).toEqual(EXPECTED_FAILURE_REASON_TEXT);
    });

    test("the codes match catalogConstants.py", () => {
        const count = Array.from(
            PYTHON.matchAll(/^ERROR_[A-Z_]+\s*=\s*"([A-Z][A-Za-z]+)"/gm)
        ).length;
        expect(count).toBe(13);
        expect(catalogCodeDiff(PYTHON, Object.keys(FAILURE_REASON_TEXT))).toEqual({
            onlyInPython: [],
            onlyInWeb: [],
        });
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
