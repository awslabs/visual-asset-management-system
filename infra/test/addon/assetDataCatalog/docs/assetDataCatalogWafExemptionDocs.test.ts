/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Asset Data Catalog resources page explains the add-on's AWS WAF exemption for database queries, and
 * nothing else ties it to the exclusion the add-on contributes to both web ACLs: the rules it relaxes, their
 * group, the re-block rule and the path prefix. Each assertion derives the expected value from
 * `buildAssetDataCatalogWafRuleExclusions()` or the shipped policy and reads it back out of the page, so a page
 * that drifts fails here instead of shipping.
 *
 * Durable (root CLAUDE.md Rule 13): the relaxed rules and the prefix can change with the next route or rule.
 */

import { readFileSync } from "fs";
import { join } from "path";
import * as Config from "../../../../config/config";
import { WafPolicyConfig } from "../../../../lib/constructs/wafv2-basic-construct";
import { buildAssetDataCatalogWafRuleExclusions } from "../../../../lib/nestedStacks/addon/assetDataCatalog/assetDataCatalogWafExclusions";
import { page, sectionOf } from "../../../docs/support/docsText";
import { pageDir as PAGE_DIR } from "./placement";

const RESOURCES = `${PAGE_DIR}/resources.md`;
const SECTION = "## AWS WAF exemption for database queries";

const shippedPolicy: WafPolicyConfig = JSON.parse(
    readFileSync(
        join(__dirname, "..", "..", "..", "..", "config", "policy", "wafPolicyConfig.json"),
        { encoding: "utf8" }
    )
);

function exclusionsFor(enabled: boolean) {
    const config = {
        app: { addons: { useAssetDataCatalog: { enabled } } },
    } as unknown as Config.Config;
    return buildAssetDataCatalogWafRuleExclusions(config);
}

const exemptionSection = (): string => sectionOf(page(RESOURCES), SECTION);

describe("Asset Data Catalog AWS WAF exemption documentation matches the exclusion", () => {
    test("the exclusion exists only with the add-on on, and the page has the section (control)", () => {
        expect(exclusionsFor(false)).toEqual([]);
        expect(exclusionsFor(true)).toHaveLength(1);
        expect(exemptionSection()).not.toBe("");
    });

    test("the resources page names every rule the exemption relaxes, its group, its re-block rule and its path prefix", () => {
        const [exclusion] = exclusionsFor(true);
        const text = exemptionSection();
        const names = [
            exclusion.managedRuleGroupName,
            ...exclusion.rules.map((r) => r.name),
            exclusion.reapplyRuleName,
            ...exclusion.uriPathPrefixes,
            // Each route shape, written as the API documents it: `{databaseId}` then `{assetId}`.
            ...(exclusion.routes || []).map((route) => {
                const params = ["{databaseId}", "{assetId}"];
                let next = 0;
                return `/${route.segments
                    .map((segment) => (segment === "*" ? params[next++] : segment))
                    .join("/")}`;
            }),
        ];
        expect(names.filter((n) => !text.includes(`\`${n}\``))).toEqual([]);
    });

    test("the resources page says the shipped policy carries no SQL-injection group and that the exemption is in both web ACLs", () => {
        const groups = (shippedPolicy.managedRuleGroups || []).map((g) => g.managedRuleGroupName);
        expect(groups).not.toContain("AWSManagedRulesSQLiRuleSet");
        const text = exemptionSection();
        expect(text).toContain("carries no SQL injection managed rule group");
        expect(text).toContain("in both web ACLs");
    });
});
