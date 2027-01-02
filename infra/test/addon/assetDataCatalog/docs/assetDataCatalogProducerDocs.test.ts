/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Asset Data Catalog external producers page states limits and rules that live in code. Each assertion
 * reads the value from its source file and looks for it on the page, so a page that drifts from the code
 * fails here instead of shipping. A control in each test shows the parse found the value it is checking.
 *
 * Durable (root CLAUDE.md Rule 13): the constants can change with the next release.
 */

import {
    read,
    page,
    paragraphsWith,
    sidebarCategoryItems,
    SIDEBARS,
} from "../../../docs/support/docsText";
import { pageDir as PAGE_DIR } from "./placement";

const PRODUCERS = `${PAGE_DIR}/external-producers.md`;
const USER_GUIDE = `${PAGE_DIR}/user-guide.md`;
const HANDLER_DIR = "backend/backend/handlers/addon/assetDataCatalog";

const producers = (): string => page(PRODUCERS);
const num = (source: string, name: string): number =>
    Number(new RegExp(`^${name}\\s*=\\s*([0-9_]+)`, "m").exec(source)?.[1]?.replace(/_/g, ""));
const str = (source: string, name: string): string =>
    new RegExp(`^${name}\\s*=\\s*"([^"]*)"`, "m").exec(source)?.[1] ?? "";

describe("Asset Data Catalog external producers page matches the code", () => {
    it("states the batching and the repair burst rule from the code constants", () => {
        const source = read(`${HANDLER_DIR}/dataCatalogLaunches.py`);
        const threshold = num(source, "DATA_CATALOG_BURST_COALESCE_THRESHOLD");
        const window = num(source, "DATA_CATALOG_BURST_WINDOW_SECONDS");
        const batching = num(source, "DEFAULT_BATCHING_WINDOW_SECONDS");
        expect([threshold, window, batching]).toEqual([20, 60, 60]);
        const text = producers();
        expect(text).toContain(`more than ${threshold} of them in a ${window} s window`);
        expect(text).toContain(`\`launcher.batchingWindowSeconds\` (${batching} s by default)`);
        expect(text).toContain("at most one run in flight and one waiting");
    });

    it("states the upload and key limits", () => {
        const uploadLimit = num(
            read("backend/backend/models/assetsV3.py"),
            "MAX_FILES_PER_UPLOAD_REQUEST"
        );
        const keyLimit = num(
            read("backend/backend/common/validators.py"),
            "MAX_S3_OBJECT_KEY_BYTES"
        );
        expect([uploadLimit, keyLimit]).toEqual([1000, 1024]);
        const text = producers();
        expect(text).toContain("1,000 files per request");
        expect(text).toContain("1,024 UTF-8 bytes");

        const patterns = read("backend/backend/common/s3PathPatterns.py");
        expect(patterns).toContain(
            'UPLOAD_STAGING_KEY_OVERHEAD_BYTES = len(TEMPORARY_UPLOAD_PREFIX.encode("utf-8")) + UPLOAD_STAGING_TAG_LENGTH + 1'
        );
        const prefix = str(patterns, "TEMPORARY_UPLOAD_PREFIX");
        const tag = num(patterns, "UPLOAD_STAGING_TAG_LENGTH");
        expect([prefix, tag]).toEqual(["temp-uploads/", 12]);
        const overhead = Buffer.byteLength(prefix, "utf8") + tag + 1;
        expect(overhead).toBe(26);
        expect(text).toContain(
            `${(keyLimit - overhead).toLocaleString("en-US")} UTF-8 bytes less the bucket's prefix`
        );
    });

    it("says which files are not cataloged and where the root comes from", () => {
        const text = producers();
        expect(text).toContain("{databaseId}/{assetId}"); // control: the brace text is searchable
        expect(text).toContain("assetLocation.Key");
        expect(text).toContain("empty folder name");
        expect(text).toContain("single file");
        expect(text).not.toContain("{baseAssetsPrefix}{assetId}");
        const sentence = text
            .split(/(?<=\.)\s/)
            .filter((s) => s.includes("{databaseId}/{assetId}") && s.includes("_"));
        expect(sentence.length).toBeGreaterThan(0);
    });

    it("does not say a leading underscore in a root is refused, as the code reads it", () => {
        const source = read("backend/backend/common/addonAssetCapabilities.py");
        expect(source).toMatch(/^HIDDEN_ROOT_SEGMENTS_SUPPORTED\s*=\s*True/m);
        expect(producers()).not.toMatch(/database whose id starts with `_`/);
    });

    it("names the migration step that indexes existing assets", () => {
        expect(
            read("documentation/docusaurus-site/docs/deployment/update-the-solution.md")
        ).toContain("--steps assetLocationIndex");
        expect(producers()).toContain("assetLocationIndex");
    });

    it("names every reserved folder", () => {
        const source = read("backend/backend/common/s3PathPatterns.py");
        const block =
            /RESERVED_S3_PREFIX_FOLDERS[^=]*=\s*frozenset\(\s*\{([\s\S]*?)\}/.exec(source)?.[1] ??
            "";
        const names = Array.from(block.matchAll(/"([^"]+)"/g), (m) => m[1]);
        expect(names).toHaveLength(8);
        for (const name of names) expect(producers()).toContain(`\`${name}\``);
    });

    it("names the catalog workflow id", () => {
        const id = str(
            read("backend/backend/common/addonConstants.py"),
            "SYSTEM_ASSET_DATA_CATALOG_CATALOG_WORKFLOW_ID"
        );
        expect(id).toBe("system-asset-data-catalog");
        expect(producers()).toContain(id);
    });

    it("states the configuration defaults", () => {
        const config = JSON.parse(read("infra/config/config.template.commercial.json"));
        const catalog = config.app.addons.useAssetDataCatalog;
        const lambdaMb: number = catalog.catalog.maxLambdaExtractFileSizeMb;
        const concurrency: number = catalog.launcher.maxConcurrency;
        expect(Number.isFinite(lambdaMb) && Number.isFinite(concurrency)).toBe(true);
        const text = producers();
        expect(text).toContain(`${lambdaMb.toLocaleString("en-US")} MB`);
        expect(text).toMatch(
            new RegExp(
                `\`launcher.maxConcurrency\`, ${concurrency.toLocaleString("en-US")} by default`
            )
        );
    });

    it("is listed in the Asset Data Catalog sidebar category", () => {
        const items = sidebarCategoryItems("Add-ons", read(SIDEBARS));
        expect(items).toContain("developer/addon/asset-data-catalog/overview"); // control: found the add-on's category
        expect(items).toContain("developer/addon/asset-data-catalog/external-producers");
    });

    it("says how catalog runs are observed", () => {
        const trigger = str(
            read(`${HANDLER_DIR}/catalogLaunch.py`),
            "ASSET_DATA_CATALOG_SYSTEM_TRIGGER"
        );
        expect(trigger).toBe("System-AssetDataCatalog");
        for (const text of [producers(), page(USER_GUIDE)]) {
            expect(text).toContain(trigger);
            expect(text).toContain("--include-system");
            expect(text).toContain("vamscli data-catalog reprocess");
        }
    });

    it("says a whole-asset zip includes .vams-catalog/", () => {
        const found = paragraphsWith(page(USER_GUIDE), "Download as Zip").filter((p) =>
            p.includes(".vams-catalog/")
        );
        expect(found.length).toBeGreaterThan(0);
    });

    it("states the reprocess marker window from the service constant", () => {
        const source = read(`${HANDLER_DIR}/dataCatalogState.py`);
        const seconds =
            num(source, "LAUNCHER_VISIBILITY_TIMEOUT_SECONDS") *
                num(source, "LAUNCHER_MAX_RECEIVE_COUNT") +
            num(source, "REPROCESS_MARKER_MARGIN_SECONDS");
        expect(seconds).toBe(5700);
        expect(producers()).toContain(`${seconds.toLocaleString("en-US")} seconds`);
    });
});
