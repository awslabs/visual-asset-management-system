/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { DEFAULT_PREFERENCES, FIELD_MAPPINGS } from "./types";

describe("the Capabilities results column (#3001)", () => {
    it("is a column a user can choose but is in no default column list", () => {
        expect(FIELD_MAPPINGS.list_assetcapabilities.label).toBe("Capabilities");
        expect(DEFAULT_PREFERENCES.assetTableColumns).not.toContain("list_assetcapabilities");
        expect(DEFAULT_PREFERENCES.fileTableColumns).not.toContain("list_assetcapabilities");
    });
});
