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
import { buildCrossRegionBucketNotificationStacks } from "../../lib/crossRegionBucketNotifications-stack";
import * as Service from "../../lib/helper/service-helper";
import { buildTemplateConfig } from "../support/templateSynth";
import { newTestApp } from "../support/testApp";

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
    ])("%s states the rule", (rel) => {
        const text = read(rel);
        expect(text).toMatch(/MAX_BUCKET_REGISTRATION_TOTAL_CHARS|asset bucket registration tools/);
        expect(text).toMatch(/take no room from the other core tools/);
    });

    // TEMPORARY-TEST: pins the removal of the sentence that described the change instead of the rule
    test.each([
        "tools/VamsMCP/CLAUDE.md",
        ".kiro/steering/CLI_DEVELOPMENT_WORKFLOW.md",
        "tools/VamsMCP/tests/test_agent_surface.py",
    ])("%s no longer says why the budget was added", (rel) => {
        expect(read(rel)).not.toMatch(/no room left when they were added/);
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

describe("the per-Region stacks the app stops defining", () => {
    // `cdk deploy --all` and `cdk destroy --all` act only on stacks the app defines, so a stack of a Region
    // that run-time registration no longer lists stays deployed until an administrator deletes it.
    const name = "<name>-xregion-<baseStackName>-<region>-<listed Region>";
    const deleteCommand = new RegExp(
        String.raw`aws cloudformation delete-stack --region <listed Region>[\s\\]+--stack-name ` +
            name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")
    );

    test("are named as the app names them", () => {
        // A regions cell: run-time registration on with two other Regions. getConfig() appends the
        // deployment Region to baseStackName, so the documented `<baseStackName>-<region>` is the
        // configured base name, a hyphen and the deployment Region.
        const others = ["us-west-2", "eu-west-1"];
        const base = "prod";
        const config = buildTemplateConfig("commercial", (c) => {
            c.app.assetBuckets.runtimeRegistration = {
                enabled: true,
                regions: others,
                maxBuckets: 30,
            };
        });
        config.app.baseStackName = `${base}-${config.env.region}`;
        Service.SetConfig(config);
        const app = newTestApp();
        const { stacks } = buildCrossRegionBucketNotificationStacks(app, config);
        const assembly = app.synth();
        const synthesized = stacks.map(
            (stack) => assembly.getStackArtifact(stack.artifactId).stackName
        );
        const documented = others.map((listed) =>
            name
                .replace("<name>", config.name)
                .replace("<baseStackName>", base)
                .replace("<region>", config.env.region)
                .replace("<listed Region>", listed)
        );
        expect(synthesized.sort()).toEqual(documented.sort());
        expect(stacks.map((stack) => stack.region).sort()).toEqual([...others].sort());
    });

    test("the external bucket guide says how to delete them after turning the switch off or removing a Region", () => {
        const guide = read("documentation/docusaurus-site/docs/deployment/external-s3-setup.md");
        const start = guide.indexOf("**Turning run-time registration off.**");
        expect(start).toBeGreaterThan(0);
        const section = guide.slice(start, guide.indexOf("## Verification", start));
        expect(section).toContain("`cdk deploy --all` deletes no stack that has left the app");
        expect(section).toMatch(deleteCommand);
        expect(section).toContain("**Removing a Region from `regions`.**");
        expect(section).toMatch(
            /also holds a bucket of `app\.assetBuckets\.externalAssetBuckets` keeps its stack/
        );
    });

    test("the uninstall page says `cdk destroy --all` leaves them in place", () => {
        const page = read("documentation/docusaurus-site/docs/deployment/uninstall.md");
        expect(page).toMatch(
            /the configuration no longer defines \(run-time registration turned off, or its Region removed from `regions`\) is not part of the app, so `--all` leaves it in place/
        );
        expect(page).toContain(
            "`aws cloudformation delete-stack --region <listed Region> --stack-name " + name + "`"
        );
    });

    test("the configuration reference row for regions points to the deletion", () => {
        const row = read("documentation/docusaurus-site/docs/deployment/configuration-reference.md")
            .split("\n")
            .find((line) => line.startsWith("| `app.assetBuckets.runtimeRegistration.regions`"));
        expect(row).toContain(
            "Turning `enabled` off or removing a Region leaves that Region's stack deployed"
        );
    });
});
