/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Documentation contract for the draw.io diagrams (documentation/CLAUDE.md, Writing Style item 10).
 * Each diagram is keyed by a file name and has three parts that must stay together:
 *
 * - its draw.io source, `documentation/diagrams/source/drawio/<key>.drawio`, saved as uncompressed XML;
 * - one PNG with identical bytes in `documentation/diagrams/`, `documentation/docusaurus-site/static/img/`
 *   and `documentation/docusaurus-site/docs/assets/images/diagrams/`;
 * - an embed, `![...](/img/<key>.png)`, in the page that illustrates it.
 *
 * Every string assertion is a substring match, which an empty file would satisfy, so each file is also
 * checked for a minimum size.
 */

import * as fs from "fs";
import * as path from "path";

const REPO = path.join(__dirname, "..", "..", "..");
const DOCUMENTATION = path.join(REPO, "documentation");
const DOCS = path.join(DOCUMENTATION, "docusaurus-site", "docs");

/** Diagram key -> the page (under docusaurus-site/docs) that embeds it. */
const EMBEDS: Record<string, string> = {
    assetLayouts_locationResolution: "concepts/assets.md",
    compliance_evaluationFlow: "concepts/compliance.md",
    zipDownloads_flow: "pipelines/zip-archive.md",
    largeObjectCopy_stateMachines: "architecture/aws-resources.md",
    workflowExecutionLocks: "api/workflows.md",
    auditLogSearch_flow: "developer/audit-logging.md",
    pipelinesWorkflows_creation: "concepts/pipelines-and-workflows.md",
    addon_lane_buildAndGate: "developer/addons-overview.md",
    pipeline_usecase_imageTo3d: "pipelines/image-to-3d.md",
    pipeline_usecase_mediaPreviews: "pipelines/3d-thumbnail.md",
    mcp_remoteServer_flow: "mcp/remote-mcp-server.md",
    security_authFlow: "architecture/security.md",
};

const PNG_COPIES = [
    path.join(DOCUMENTATION, "diagrams"),
    path.join(DOCUMENTATION, "docusaurus-site", "static", "img"),
    path.join(DOCUMENTATION, "docusaurus-site", "docs", "assets", "images", "diagrams"),
];

const PNG_SIGNATURE = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);

describe("docs diagrams: source, three PNG copies and embed", () => {
    it("lists the diagrams under test", () => {
        expect(Object.keys(EMBEDS).length).toBeGreaterThanOrEqual(12);
    });

    describe.each(Object.entries(EMBEDS))("%s", (key, page) => {
        it("has an uncompressed draw.io source", () => {
            const file = path.join(DOCUMENTATION, "diagrams", "source", "drawio", `${key}.drawio`);
            expect(fs.existsSync(file)).toBe(true);
            const xml = fs.readFileSync(file, "utf8");
            expect(xml.length).toBeGreaterThan(2000);
            expect(xml).toContain("<mxGraphModel");
        });

        it("has one PNG with identical bytes in all three places", () => {
            const copies = PNG_COPIES.map((dir) => path.join(dir, `${key}.png`));
            for (const copy of copies) {
                expect(fs.existsSync(copy)).toBe(true);
            }
            const first = fs.readFileSync(copies[0]);
            expect(first.length).toBeGreaterThan(10000);
            expect(first.subarray(0, 8).equals(PNG_SIGNATURE)).toBe(true);
            for (const copy of copies.slice(1)) {
                expect(fs.readFileSync(copy).equals(first)).toBe(true);
            }
        });

        it("is embedded as /img/<key>.png in its page", () => {
            const text = fs.readFileSync(path.join(DOCS, page), "utf8");
            expect(text).toMatch(new RegExp(`!\\[[^\\]]+\\]\\(/img/${key}\\.png\\)`));
        });
    });

    it("no longer ships the 2020 security diagram", () => {
        for (const dir of PNG_COPIES) {
            expect(fs.existsSync(path.join(dir, "security.jpeg"))).toBe(false);
        }
        const security = fs.readFileSync(path.join(DOCS, "architecture", "security.md"), "utf8");
        expect(security).not.toContain("security.jpeg");
    });
});
