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
    AssetNotSetForDataCatalog:
        "This asset is not set for Data Catalog, or lost it while the run was queued. Add the capability again. If its id cannot be used, ask an administrator.",
    DataCatalogFolderConflict:
        "The asset's catalog/ folder holds something Data Catalog does not own: a catalog/schema.json that is not valid, other files, or another asset. Fix or move it, then reprocess.",
    DataCatalogSchemaIncompatible:
        "Every table in this run was taken out of the catalog because the asset's data does not match the declared schema. Fix the data or catalog/schema.json, then reprocess.",
    DataCatalogBucketKeyNotConfigured:
        "The asset's bucket uses KMS encryption and its registration has no key. Ask an administrator to add the key, then reprocess.",
    DataCatalogAssetLocationNotSupported:
        "Data Catalog needs a folder location. The asset is a single file, its location changed after the run started, or its location is not supported. Reprocess, or ask an administrator.",
    DataCatalogCommitConflict:
        "Another change to the catalog kept this run from committing, or an object this run did not write is in its catalog folder. Nothing was written. Reprocess the asset; if it repeats, remove the foreign object.",
    DataCatalogCommitFailed:
        "The catalog build failed while committing and put back what it had changed. Reprocess the asset. If it repeats, or its file index is too large, ask an administrator.",
    DataCatalogAssetBucketCrossRegion:
        "This asset's bucket is in another AWS Region than the deployment. Use a bucket in the deployment's Region.",
    DataCatalogAssetBucketNotVersioned:
        "This asset's bucket does not have S3 versioning enabled. Enable versioning on the bucket, then reprocess.",
    DataCatalogTemplateValueInvalid:
        "The Data Catalog system template holds an invalid value. Ask an administrator to fix the template.",
    DataCatalogTableRegistrationFailed:
        "At least one table was not registered in the Glue database, or was taken out of the catalog for a reason other than its schema. The other tables are committed. Fix the cause and reprocess.",
    DataCatalogGlueCatalogAccessDenied:
        "Data Catalog cannot use this account's AWS Glue Data Catalog. Ask an administrator to grant the access.",
    DataCatalogAssetLocationShared:
        "Another asset is stored at this asset's location, which Data Catalog does not support.",
    DataCatalogRunFailed:
        "The last catalog build stopped on an unexpected error and did not finish. Reprocess the asset. If it repeats, ask an administrator to check the catalog pipeline's logs.",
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
        expect(Object.values(DATA_CATALOG_API_ROUTES)).toHaveLength(10);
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

    test("FAILURE_REASON_TEXT holds the fourteen codes and their texts", () => {
        expect(FAILURE_REASON_TEXT).toEqual(EXPECTED_FAILURE_REASON_TEXT);
    });

    test("the codes match catalogConstants.py", () => {
        const count = Array.from(
            PYTHON.matchAll(/^ERROR_[A-Z_]+\s*=\s*"([A-Z][A-Za-z]+)"/gm)
        ).length;
        expect(count).toBe(14);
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
