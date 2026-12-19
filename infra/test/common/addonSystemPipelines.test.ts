/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as fs from "fs";
import * as path from "path";
import {
    SYSTEM_ASSET_DATA_CATALOG_CATALOG_PIPELINE_ID,
    SYSTEM_ASSET_DATA_CATALOG_CATALOG_TEMPLATE_ID,
    SYSTEM_ASSET_DATA_CATALOG_CATALOG_WORKFLOW_ID,
    SYSTEM_WORKFLOW_DATABASE_ID as ADDON_SYSTEM_WORKFLOW_DATABASE_ID,
} from "../../common/addonSystemPipelines";
import { SYSTEM_WORKFLOW_DATABASE_ID } from "../../common/systemPipelines";

describe("add-on system pipeline id constants", () => {
    test("carry the ids the spec fixes", () => {
        expect(SYSTEM_ASSET_DATA_CATALOG_CATALOG_PIPELINE_ID).toBe("system-asset-data-catalog");
        expect(SYSTEM_ASSET_DATA_CATALOG_CATALOG_WORKFLOW_ID).toBe("system-asset-data-catalog");
        expect(SYSTEM_ASSET_DATA_CATALOG_CATALOG_TEMPLATE_ID).toBe(
            "system-asset-data-catalog-default"
        );
    });

    test("reuse the core workflow database id", () => {
        expect(ADDON_SYSTEM_WORKFLOW_DATABASE_ID).toBe(SYSTEM_WORKFLOW_DATABASE_ID);
        expect(SYSTEM_WORKFLOW_DATABASE_ID).toBe("GLOBAL");
    });

    test("the backend declares the same ids", () => {
        const py = fs.readFileSync(
            path.join(
                __dirname,
                "..",
                "..",
                "..",
                "backend",
                "backend",
                "common",
                "addonConstants.py"
            ),
            "utf8"
        );
        for (const [name, value] of Object.entries({
            SYSTEM_ASSET_DATA_CATALOG_CATALOG_PIPELINE_ID,
            SYSTEM_ASSET_DATA_CATALOG_CATALOG_WORKFLOW_ID,
            SYSTEM_ASSET_DATA_CATALOG_CATALOG_TEMPLATE_ID,
        })) {
            expect(new RegExp(`^${name} = "([^"]+)"$`, "m").exec(py)?.[1]).toBe(value);
        }
    });
});
