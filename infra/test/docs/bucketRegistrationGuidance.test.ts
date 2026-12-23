/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Guidance text the run-time bucket registration (#1735) adds outside its own pages: the agent skill's
 * mutating categories, the MCP description budget rule and the ConfigBuilder helper comments. Each can
 * drift again with the next tool, budget or helper.
 */

import { read } from "./support/docsText";

describe("the agent skill's read-only mode", () => {
    test("lists the bucket registration actions as mutating, validation's test object included", () => {
        const skill = read("tools/VamsAgentSkill/SKILL.md");
        const step = skill.slice(skill.indexOf("### Step 3"), skill.indexOf("### Step 4"));
        expect(step).toContain("**Register / enable / disable / validate** (bucket registrations;");
        expect(step).toMatch(/a\s+validation writes a test object to the bucket/);
    });
});

describe("the MCP bucket registration description budget", () => {
    test.each([
        "tools/VamsMCP/CLAUDE.md",
        ".kiro/steering/CLI_DEVELOPMENT_WORKFLOW.md",
        "tools/VamsMCP/tests/test_agent_surface.py",
    ])("%s states the rule, not the change that prompted it", (rel) => {
        const text = read(rel);
        expect(text).toMatch(/MAX_BUCKET_REGISTRATION_TOTAL_CHARS|asset bucket registration tools/);
        expect(text).not.toMatch(/no room left when they were added/);
        expect(text).toMatch(/take no room from the other core tools/);
    });
});

describe("ConfigBuilder validation helper comments", () => {
    const source = read("documentation/docusaurus-site/src/components/ConfigBuilder/validation.ts");
    /** The block comment that ends right above `function <name>(`. */
    const docOf = (name: string): string => {
        const at = source.indexOf(`function ${name}(`);
        expect(at).toBeGreaterThan(0);
        const before = source.slice(0, at).trimEnd();
        expect(before.endsWith("*/")).toBe(true);
        return before.slice(before.lastIndexOf("/**"));
    };

    test("each documents the function under it", () => {
        expect(docOf("crossRegionExternalBuckets")).toContain("`crossRegionExternalBuckets`");
        expect(docOf("runtimeBucketOtherRegions")).toContain(
            "app.assetBuckets.runtimeRegistration.regions"
        );
    });
});
