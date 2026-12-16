/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Every external asset bucket example sets `assetLayout` explicitly (#1979, requirement 1).
 *
 * A new registration without `assetLayout` takes `{databaseId}/{assetId}`, and the deployment refuses it on a
 * prefix that already holds objects. An example copied onto a bucket that holds data must therefore say which
 * layout it means. This reads every JSON code block of the documentation, and the shipped configuration and
 * templates, and fails on an `externalAssetBuckets` entry without `assetLayout`.
 */

import * as fs from "fs";
import * as path from "path";

const REPO_ROOT = path.join(__dirname, "..", "..", "..");
const DOCS = path.join(REPO_ROOT, "documentation", "docusaurus-site", "docs");
const CONFIG_DIR = path.join(REPO_ROOT, "infra", "config");

function markdownFiles(dir: string): string[] {
    return fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
        const full = path.join(dir, entry.name);
        if (entry.isDirectory()) return markdownFiles(full);
        return entry.name.endsWith(".md") || entry.name.endsWith(".mdx") ? [full] : [];
    });
}

/** The externalAssetBuckets entries of a parsed JSON value, wherever they sit in it. */
function externalEntries(value: unknown): Array<Record<string, unknown>> {
    if (Array.isArray(value)) return value.flatMap(externalEntries);
    if (!value || typeof value !== "object") return [];
    const record = value as Record<string, unknown>;
    const own = Array.isArray(record.externalAssetBuckets)
        ? (record.externalAssetBuckets as Array<Record<string, unknown>>).filter(
              (entry) => entry && typeof entry === "object"
          )
        : [];
    return own.concat(
        Object.entries(record)
            .filter(([key]) => key !== "externalAssetBuckets")
            .flatMap(([, child]) => externalEntries(child))
    );
}

function jsonBlocks(file: string): unknown[] {
    const text = fs.readFileSync(file, "utf8");
    const blocks: unknown[] = [];
    for (const match of text.matchAll(/```json\n([\s\S]*?)```/g)) {
        try {
            blocks.push(JSON.parse(match[1]));
        } catch {
            // A fragment that is not a whole JSON document (an excerpt with comments or ellipses) is not read.
        }
    }
    return blocks;
}

describe("external asset bucket examples set assetLayout", () => {
    const documented = markdownFiles(DOCS).flatMap((file) =>
        jsonBlocks(file).flatMap((block) =>
            externalEntries(block).map((entry) => ({ file: path.relative(REPO_ROOT, file), entry }))
        )
    );

    it("finds the documented examples", () => {
        expect(documented.length).toBeGreaterThanOrEqual(6);
    });

    it.each([
        "config.json",
        "config.template.commercial.json",
        "config.template.govcloud.json",
        "config.template.eusovereign.json",
    ])("%s sets it on every external entry", (name) => {
        const config = JSON.parse(fs.readFileSync(path.join(CONFIG_DIR, name), "utf8"));
        const missing = externalEntries(config).filter((entry) => !("assetLayout" in entry));
        expect(missing).toEqual([]);
    });

    it("every documented external entry sets it", () => {
        const missing = documented
            .filter(({ entry }) => !("assetLayout" in entry))
            .map(({ file, entry }) => `${file}: ${entry.bucketArn}`);
        expect(missing).toEqual([]);
    });
});
