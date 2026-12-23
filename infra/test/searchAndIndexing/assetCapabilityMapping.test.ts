/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The asset search index gains `list_assetcapabilities` (#3001). The file index does not. The field is added to
 * an existing index by the idempotent put-mapping that runs on every deploy.
 */

import * as fs from "fs";
import * as path from "path";

const MODULE = "../../lib/nestedStacks/searchAndIndexing/constructs/schemaDeploy/deployschema";
const SOURCE = fs.readFileSync(
    path.join(
        __dirname,
        "..",
        "..",
        "lib/nestedStacks/searchAndIndexing/constructs/schemaDeploy/deployschema.ts"
    ),
    "utf8"
);

describe("the asset capability field in the search index mapping", () => {
    it("matches the list_* dynamic template definition on the asset index only", () => {
        const { getAssetCapabilityProperties } = jest.requireActual(MODULE);
        expect(getAssetCapabilityProperties("asset")).toEqual({
            list_assetcapabilities: { type: "text", fields: { keyword: { type: "keyword" } } },
        });
        expect(getAssetCapabilityProperties("file")).toEqual({});
    });

    it("is in the mapping of a new index", () => {
        expect(SOURCE).toMatch(/\.\.\.getAssetCapabilityProperties\(indexType\)/);
    });

    it("is sent with the value copy fields by the put-mapping on an existing index", () => {
        const existsBranch = SOURCE.slice(SOURCE.indexOf("if (exists_resp.body) {"));
        const putMapping = existsBranch.slice(0, existsBranch.indexOf("continue;"));
        expect(putMapping).toContain("getAssetCapabilityProperties(");
        expect(putMapping).toContain("getValueCopyProperties(");
    });
});
