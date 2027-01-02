/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import fs from "fs";
import path from "path";
import { FILE_INDEX_COLUMNS } from "./dslTypes";

const source = fs.readFileSync(
    path.join(
        __dirname,
        "../../../../infra/lib/nestedStacks/addon/assetDataCatalog/fileIndexColumns.ts"
    ),
    "utf8"
);

function extractColumns(text: string): { name: string; type: string }[] {
    const block = text.slice(
        text.indexOf("export const FILE_INDEX_COLUMNS"),
        text.indexOf("export const FILE_INDEX_PARTITION_KEYS")
    );
    return [...block.matchAll(/\{\s*name:\s*"([^"]+)",\s*type:\s*"([^"]+)"\s*\}/g)].map(
        (match) => ({
            name: match[1],
            type: match[2],
        })
    );
}

describe("FILE_INDEX_COLUMNS parity with the infra table definition", () => {
    const infra = extractColumns(source).filter(
        (c) => c.name !== "db_key" && c.name !== "asset_key"
    );

    it("finds the relative_key and version_id entries", () => {
        expect(infra.map((c) => c.name)).toEqual(
            expect.arrayContaining(["relative_key", "version_id"])
        );
        expect(infra.length).toBeGreaterThan(10);
    });
    it("has the same ordered name and type pairs", () => {
        expect(FILE_INDEX_COLUMNS.map((c) => ({ name: c.name, type: c.type }))).toEqual(infra);
    });
});
