/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The search indexes gain the lower-cased value copy fields (#1302): `txt_md_values` on both indexes and
 * `txt_ab_values` on the file index, plain keyword arrays that the indexers fill
 * (backend common/indexing/valueCopies.py) and keyword search matches ignoring case. A flat_object `_value`
 * cannot be searched ignoring case on OpenSearch 3.x. The fields are only added: no existing field changes type,
 * and an index created by an earlier release gets them through an idempotent put-mapping on every deploy.
 */

import * as fs from "fs";
import * as path from "path";

const SOURCE = fs.readFileSync(
    path.join(
        __dirname,
        "..",
        "..",
        "lib/nestedStacks/searchAndIndexing/constructs/schemaDeploy/deployschema.ts"
    ),
    "utf8"
);

describe("the value copy fields in the search index mapping", () => {
    it("are plain keyword fields with ignore_above, one extra on the file index", () => {
        const { getValueCopyProperties, VALUE_COPY_IGNORE_ABOVE } = jest.requireActual(
            "../../lib/nestedStacks/searchAndIndexing/constructs/schemaDeploy/deployschema"
        );
        expect(getValueCopyProperties("asset")).toEqual({
            txt_md_values: { type: "keyword", ignore_above: VALUE_COPY_IGNORE_ABOVE },
        });
        expect(Object.keys(getValueCopyProperties("file"))).toEqual([
            "txt_md_values",
            "txt_ab_values",
        ]);
        // Lucene refuses a term over 32,766 bytes and a character is up to 4 bytes
        expect(VALUE_COPY_IGNORE_ABOVE * 4).toBeLessThanOrEqual(32766);
    });

    it("are in the mapping of a new index, spread beside the existing fields", () => {
        expect(SOURCE).toMatch(
            /geo_MD_location:\s*\{\s*type:\s*"geo_shape",?\s*\},\s*\.\.\.getValueCopyProperties\(indexType\)/
        );
    });

    it("are added to an existing index by an idempotent put-mapping that never fails the deploy", () => {
        const existsBranch = SOURCE.slice(SOURCE.indexOf("if (exists_resp.body) {"));
        const branch = existsBranch.slice(0, existsBranch.indexOf("continue;"));
        expect(branch).toContain("client.indices.putMapping");
        expect(branch).toContain("getValueCopyProperties(indexInfo.type");
        // only the new properties are sent, never a changed existing field
        expect(branch).not.toMatch(/MD_|AB_|str_|geo_MD_location/);
        expect(branch).toContain("catch (mappingError)");
        expect(branch).toContain('status: "EXISTS"');
    });

    it("leave the existing field types untouched", () => {
        expect(SOURCE).toContain('MD_: {\n                    type: "flat_object",');
        expect(SOURCE).toContain('AB_: { type: "flat_object" }');
    });
});
