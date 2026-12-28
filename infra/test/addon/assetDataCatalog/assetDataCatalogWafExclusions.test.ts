/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Asset Data Catalog add-on's web ACL rule exclusion.
 *
 * The database routes take JSON queries whose literals are caller text, so an operator who adds the
 * SQL injection managed group in block mode would block valid queries on `SQLi_BODY` and
 * `SQLiExtendedPatterns_BODY`. With the add-on on, those two rules count under `/api/addon/data-catalog/database`
 * and one VAMS rule blocks their labels on every other path, in both web ACLs. The shipped policy carries no
 * such group, so the exclusion is inert there. Pinned here:
 *   * the module returns the exact exclusion with the add-on on and none with it off, and the aggregator carries
 *     it beside EDH's;
 *   * under the shipped policy both ACLs equal the add-on-off ACLs (no re-block rule);
 *   * under a policy that blocks the SQL injection group both ACLs count the two rules and re-block both labels
 *     everywhere except at or below the prefix (checked against a model of the rule's evaluation);
 *   * the labels are the ones `AWS_MANAGED_RULE_LABELS` lists.
 * The request model below is this file's own copy; it is not exported.
 */

import { readFileSync } from "fs";
import { join } from "path";
import * as cdk from "aws-cdk-lib";
import { Template } from "aws-cdk-lib/assertions";
import { buildApiOriginVerifyStack } from "../../../lib/apiOriginVerify-stack";
import { buildWafStacks } from "../../../lib/cf-waf-stack";
import {
    AWS_MANAGED_RULE_LABELS,
    WafPolicyConfig,
} from "../../../lib/constructs/wafv2-basic-construct";
import { addonWafRuleExclusions } from "../../../lib/nestedStacks/addon/addonWafExclusions";
import { buildAssetDataCatalogWafRuleExclusions } from "../../../lib/nestedStacks/addon/assetDataCatalog/assetDataCatalogWafExclusions";
import { buildTemplateConfig } from "../../support/templateSynth";
import { newTestApp } from "../../support/testApp";
import { disableAssetDataCatalog, enableAssetDataCatalog } from "./support/assetDataCatalogSynth";

jest.setTimeout(300_000);

const SQLI_GROUP = "AWSManagedRulesSQLiRuleSet";
const REBLOCK = "AssetDataCatalogSqliBodyReblock";
const PREFIX = "/api/addon/data-catalog/database";
const ROUTES = [
    { method: "POST", segments: ["api", "addon", "data-catalog", "database", "*", "queries"] },
    {
        method: "POST",
        segments: ["api", "addon", "data-catalog", "database", "*", "assets", "*", "queries"],
    },
];
const LABELS = [
    "awswaf:managed:aws:sql-database:SQLi_Body",
    "awswaf:managed:aws:sql-database:SQLiExtendedPatterns_Body",
];

const shippedPolicy: WafPolicyConfig = JSON.parse(
    readFileSync(join(__dirname, "..", "..", "..", "config", "policy", "wafPolicyConfig.json"), {
        encoding: "utf8",
    })
);

/** The shipped policy plus the SQL injection group in block mode. */
const withSqli = (policy: WafPolicyConfig): WafPolicyConfig => {
    const copy: WafPolicyConfig = JSON.parse(JSON.stringify(policy));
    copy.managedRuleGroups = [
        ...(copy.managedRuleGroups || []),
        {
            name: `AWS-${SQLI_GROUP}`,
            vendorName: "AWS",
            managedRuleGroupName: SQLI_GROUP,
            priority: 90,
            block: true,
        } as any,
    ];
    return copy;
};

const configFor = (policy: WafPolicyConfig, enabled: boolean, cloudFront = true) => {
    const config = buildTemplateConfig("commercial", (c: any) => {
        (enabled ? enableAssetDataCatalog : disableAssetDataCatalog)(c);
        c.app.useCloudFront.enabled = cloudFront;
        c.app.useAlb.enabled = false;
    });
    config.wafPolicyJSON = JSON.parse(JSON.stringify(policy));
    return config;
};

/** Both ACLs of one build: regional and (with CloudFront) edge. */
const aclsOf = (policy: WafPolicyConfig, enabled: boolean): any[] => {
    const app = newTestApp();
    const config = configFor(policy, enabled);
    const originVerify = buildApiOriginVerifyStack(app, config);
    // eslint-disable-next-line @typescript-eslint/no-non-null-assertion
    const stacks = buildWafStacks(app, config, originVerify)!;
    return [stacks.regional, stacks.cloudfront as cdk.Stack].map((stack) => {
        const found = Object.values(Template.fromStack(stack).findResources("AWS::WAFv2::WebACL"));
        expect(found).toHaveLength(1);
        return found[0];
    });
};

const rulesOf = (acl: any): any[] => acl.Properties.Rules;

interface ModelRequest {
    path: string;
    labels: string[];
    method?: string;
}

const urlDecode = (value: string): string =>
    value.replace(/%([0-9A-Fa-f]{2})/g, (_, hex) => String.fromCharCode(parseInt(hex, 16)));

const normalizePath = (value: string): string => {
    const segments = value.replace(/\/{2,}/g, "/").split("/");
    const out: string[] = [];
    segments.forEach((segment, index) => {
        const last = index === segments.length - 1;
        if (segment === "." && index > 0) {
            if (last) out.push("");
        } else if (segment === ".." && out.length > 1) {
            out.pop();
            if (last) out.push("");
        } else {
            out.push(segment);
        }
    });
    return out.join("/");
};

const transformPath = (path: string, transforms: Array<{ Priority: number; Type: string }>) =>
    [...transforms]
        .sort((a, b) => a.Priority - b.Priority)
        .reduce((value, { Type }) => {
            if (Type === "NONE") return value;
            if (Type === "URL_DECODE") return urlDecode(value);
            if (Type === "NORMALIZE_PATH") return normalizePath(value);
            throw new Error(`unmodelled text transformation ${Type}`);
        }, path);

const modelMatches = (statement: any, request: ModelRequest): boolean => {
    if (statement.AndStatement) {
        return statement.AndStatement.Statements.every((s: any) => modelMatches(s, request));
    }
    if (statement.OrStatement) {
        return statement.OrStatement.Statements.some((s: any) => modelMatches(s, request));
    }
    if (statement.NotStatement) return !modelMatches(statement.NotStatement.Statement, request);
    if (statement.LabelMatchStatement) {
        return request.labels.includes(statement.LabelMatchStatement.Key);
    }
    if (statement.RegexMatchStatement) {
        const match = statement.RegexMatchStatement;
        return new RegExp(match.RegexString).test(
            transformPath(request.path, match.TextTransformations)
        );
    }
    if (statement.ByteMatchStatement) {
        const match = statement.ByteMatchStatement;
        if (match.FieldToMatch.Method) return (request.method ?? "POST") === match.SearchString;
        const value = transformPath(request.path, match.TextTransformations);
        if (match.PositionalConstraint === "EXACTLY") return value === match.SearchString;
        if (match.PositionalConstraint === "STARTS_WITH") {
            return value.startsWith(match.SearchString);
        }
    }
    throw new Error(`unmodelled statement ${JSON.stringify(statement)}`);
};

/** The name of the first blocking non-rate rule that matches the request. */
const reblockedBy = (acl: any, request: ModelRequest): string | undefined =>
    [...rulesOf(acl)]
        .filter((r) => r.Action?.Block && !r.Statement.RateBasedStatement)
        .sort((a, b) => a.Priority - b.Priority)
        .find((r) => modelMatches(r.Statement, request))?.Name;

describe("the exclusion module", () => {
    test("returns no exclusion with the add-on off", () => {
        expect(buildAssetDataCatalogWafRuleExclusions(configFor(shippedPolicy, false))).toEqual([]);
    });

    test("returns the exclusion with the add-on on", () => {
        const exclusions = buildAssetDataCatalogWafRuleExclusions(configFor(shippedPolicy, true));
        expect(exclusions).toEqual([
            {
                managedRuleGroupName: SQLI_GROUP,
                rules: [
                    { name: "SQLi_BODY", label: LABELS[0] },
                    { name: "SQLiExtendedPatterns_BODY", label: LABELS[1] },
                ],
                uriPathPrefixes: [],
                routes: ROUTES,
                reapplyRuleName: REBLOCK,
            },
        ]);
        expect(exclusions[0]).not.toHaveProperty("unrelaxedRules");
    });

    test("the labels are the AWS_MANAGED_RULE_LABELS entries", () => {
        expect(AWS_MANAGED_RULE_LABELS[SQLI_GROUP].SQLi_BODY).toBe(LABELS[0]);
        expect(AWS_MANAGED_RULE_LABELS[SQLI_GROUP].SQLiExtendedPatterns_BODY).toBe(LABELS[1]);
    });

    test("the aggregator carries the exclusion with the add-on on and not with it off", () => {
        const on = addonWafRuleExclusions(configFor(shippedPolicy, true));
        expect(on).toContainEqual(
            buildAssetDataCatalogWafRuleExclusions(configFor(shippedPolicy, true))[0]
        );
        const off = addonWafRuleExclusions(configFor(shippedPolicy, false));
        expect(off.some((e) => e.reapplyRuleName === REBLOCK)).toBe(false);
    });
});

describe("under the shipped policy", () => {
    test("is inert: neither web ACL has the re-block rule and both equal the add-on-off ACLs", () => {
        const on = aclsOf(shippedPolicy, true);
        const off = aclsOf(shippedPolicy, false);
        for (let i = 0; i < 2; i += 1) {
            expect(rulesOf(on[i]).some((r) => r.Name === REBLOCK)).toBe(false);
            expect(rulesOf(on[i])).toEqual(rulesOf(off[i]));
        }
    });
});

describe("under a policy that blocks the SQL injection group", () => {
    const acls = aclsOf(withSqli(shippedPolicy), true);

    test.each([0, 1])("web ACL %i counts the two body rules and re-blocks them", (i) => {
        const acl = acls[i];
        const group = rulesOf(acl).find(
            (r) => r.Statement.ManagedRuleGroupStatement?.Name === SQLI_GROUP
        );
        const overrides = group.Statement.ManagedRuleGroupStatement.RuleActionOverrides;
        expect(overrides).toEqual(
            expect.arrayContaining([
                { Name: "SQLi_BODY", ActionToUse: { Count: {} } },
                { Name: "SQLiExtendedPatterns_BODY", ActionToUse: { Count: {} } },
            ])
        );
        const reblock = rulesOf(acl).find((r) => r.Name === REBLOCK);
        expect(reblock.Action).toEqual({ Block: {} });
        const lastBlockPriority = Math.max(...rulesOf(acl).map((r) => r.Priority));
        expect(reblock.Priority).toBe(lastBlockPriority);
    });

    test.each([0, 1])(
        "web ACL %i leaves only the two query-start routes outside the re-block",
        (i) => {
            for (const label of LABELS) {
                expect(
                    reblockedBy(acls[i], {
                        path: "/api/addon/data-catalog/queries/x/resolve",
                        labels: [label],
                    })
                ).toBe(REBLOCK);
                expect(
                    reblockedBy(acls[i], {
                        path: "/api/addon/data-catalog/queries/x",
                        labels: [label],
                    })
                ).toBe(REBLOCK);
                expect(reblockedBy(acls[i], { path: "/api/assets", labels: [label] })).toBe(
                    REBLOCK
                );
                expect(
                    reblockedBy(acls[i], { path: `${PREFIX}/d/queries`, labels: [label] })
                ).toBeUndefined();
                expect(
                    reblockedBy(acls[i], { path: `${PREFIX}/d/assets/a/queries`, labels: [label] })
                ).toBeUndefined();
                // The other routes under the old prefix are re-blocked: reprocess, the reads, and any
                // method other than POST on a query-start route.
                for (const path of [
                    `${PREFIX}/d/assets/a/reprocess`,
                    `${PREFIX}/d/assets/a/status`,
                    `${PREFIX}/d/assets/a/schema`,
                    `${PREFIX}/d/schema`,
                    `${PREFIX}/d/queries/x`,
                    `${PREFIX}/d/assets/queries`,
                    `${PREFIX}/d/queries/`,
                    `${PREFIX}//d/queries/x`,
                    `${PREFIX}/d%2Fassets/a/reprocess`,
                    `${PREFIX}/d/Queries`,
                    `${PREFIX}/d/queries/../assets/a/reprocess`,
                ]) {
                    expect({ path, by: reblockedBy(acls[i], { path, labels: [label] }) }).toEqual({
                        path,
                        by: REBLOCK,
                    });
                }
                for (const method of ["GET", "PUT", "DELETE"]) {
                    expect(
                        reblockedBy(acls[i], {
                            path: `${PREFIX}/d/queries`,
                            labels: [label],
                            method,
                        })
                    ).toBe(REBLOCK);
                }
                // A sibling that merely starts with the prefix, and a dot-segment escape, are re-blocked.
                expect(
                    reblockedBy(acls[i], { path: `${PREFIX}X/d/queries`, labels: [label] })
                ).toBe(REBLOCK);
                expect(
                    reblockedBy(acls[i], { path: `${PREFIX}/../../assets`, labels: [label] })
                ).toBe(REBLOCK);
            }
        }
    );
});
