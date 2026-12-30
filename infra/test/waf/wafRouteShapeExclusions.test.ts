/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as cdk from "aws-cdk-lib";
import { Template } from "aws-cdk-lib/assertions";
import { readFileSync } from "fs";
import { join } from "path";
import { newTestApp } from "../support/testApp";
import {
    WAFScope,
    Wafv2BasicConstruct,
    WafPolicyConfig,
    WafScopedRuleExclusion,
    routeShapeRegex,
} from "../../lib/constructs/wafv2-basic-construct";

/**
 * Route-shape matcher of a scoped rule exclusion: the statements it generates and a request model
 * that evaluates them (label, AND / OR / NOT, method byte match, anchored regex on the URI path
 * after NONE, URL_DECODE and NORMALIZE_PATH).
 */

const SQLI_GROUP = "AWSManagedRulesSQLiRuleSet";
const BODY_RULE = "SQLi_BODY";
const BODY_LABEL = "awswaf:managed:aws:sql-database:SQLi_Body";
const REBLOCK = "FixtureRouteReblock";
const PREFIX_REBLOCK = "FixturePrefixReblock";

const shippedPolicy: WafPolicyConfig = JSON.parse(
    readFileSync(join(__dirname, "..", "..", "config", "policy", "wafPolicyConfig.json"), {
        encoding: "utf8",
    })
);

/** A customer policy that adds the SQL injection group in block mode to the shipped one. */
const sqliPolicy = (): WafPolicyConfig => {
    const policy: WafPolicyConfig = JSON.parse(JSON.stringify(shippedPolicy));
    const top = Math.max(...(policy.managedRuleGroups || []).map((g) => g.priority));
    policy.managedRuleGroups = [
        ...(policy.managedRuleGroups || []),
        {
            name: "AWS-AWSManagedRulesSQLiRuleSet",
            vendorName: "AWS",
            managedRuleGroupName: SQLI_GROUP,
            priority: top + 1,
            block: true,
        } as any,
    ];
    return policy;
};

const routes = (): WafScopedRuleExclusion => ({
    managedRuleGroupName: SQLI_GROUP,
    rules: [{ name: BODY_RULE, label: BODY_LABEL }],
    uriPathPrefixes: [],
    routes: [
        { method: "POST", segments: ["api", "addon", "x", "database", "*", "queries"] },
        {
            method: "POST",
            segments: ["api", "addon", "x", "database", "*", "assets", "*", "queries"],
        },
    ],
    reapplyRuleName: REBLOCK,
});

const synth = (
    scope: WAFScope,
    exclusions: WafScopedRuleExclusion[],
    policy: WafPolicyConfig = sqliPolicy()
): any => {
    const app = newTestApp();
    const stack = new cdk.Stack(app, "RouteShapeStack");
    new Wafv2BasicConstruct(stack, "Waf", {
        wafScope: scope,
        wafPolicy: policy,
        scopedRuleExclusions: exclusions,
    });
    const acls = Object.values(Template.fromStack(stack).findResources("AWS::WAFv2::WebACL"));
    expect(acls).toHaveLength(1);
    return acls[0];
};

const rulesOf = (acl: any): any[] => acl.Properties.Rules;
const ruleNamed = (acl: any, name: string): any => rulesOf(acl).find((r) => r.Name === name);

interface Req {
    method: string;
    path: string;
    labels: string[];
}

const urlDecode = (v: string): string =>
    v.replace(/%([0-9A-Fa-f]{2})/g, (_, h) => String.fromCharCode(parseInt(h, 16)));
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
const transform = (path: string, tts: Array<{ Priority: number; Type: string }>): string =>
    [...tts]
        .sort((a, b) => a.Priority - b.Priority)
        .reduce((v, { Type }) => {
            if (Type === "NONE") return v;
            if (Type === "URL_DECODE") return urlDecode(v);
            if (Type === "NORMALIZE_PATH") return normalizePath(v);
            throw new Error(`unmodelled transformation ${Type}`);
        }, path);

const matches = (s: any, r: Req): boolean => {
    if (s.AndStatement) return s.AndStatement.Statements.every((x: any) => matches(x, r));
    if (s.OrStatement) return s.OrStatement.Statements.some((x: any) => matches(x, r));
    if (s.NotStatement) return !matches(s.NotStatement.Statement, r);
    if (s.LabelMatchStatement) return r.labels.includes(s.LabelMatchStatement.Key);
    if (s.RegexMatchStatement) {
        const m = s.RegexMatchStatement;
        expect(m.FieldToMatch).toEqual({ UriPath: {} });
        return new RegExp(m.RegexString).test(transform(r.path, m.TextTransformations));
    }
    if (s.ByteMatchStatement) {
        const m = s.ByteMatchStatement;
        if (m.FieldToMatch.Method) return r.method === m.SearchString;
        const v = transform(r.path, m.TextTransformations);
        return m.PositionalConstraint === "EXACTLY"
            ? v === m.SearchString
            : v.startsWith(m.SearchString);
    }
    throw new Error(`unmodelled statement ${JSON.stringify(s)}`);
};

const reblocked = (acl: any, name: string, r: Req): boolean =>
    matches(ruleNamed(acl, name).Statement, r);

const BASE = "/api/addon/x/database/d";
const post = (path: string): Req => ({ method: "POST", path, labels: [BODY_LABEL] });

describe.each([WAFScope.CLOUDFRONT, WAFScope.REGIONAL])("route shapes in the %s ACL", (scope) => {
    const acl = synth(scope, [routes()]);

    test("compiles each shape to anchored expressions on both path forms and a method match", () => {
        expect(routeShapeRegex(["api", "a", "*", "q"])).toBe("^/api/a/[^/]+/q$");
        const json = JSON.stringify(ruleNamed(acl, REBLOCK).Statement);
        expect(json).toContain("^/api/addon/x/database/[^/]+/queries$");
        expect(json).toContain("^/api/addon/x/database/[^/]+/assets/[^/]+/queries$");
        expect(json).toContain('"FieldToMatch":{"Method":{}}');
        expect(json).toContain('"SearchString":"POST"');
        // Each shape: method, raw path, decoded and normalized path.
        expect((json.match(/RegexMatchStatement/g) || []).length).toBe(4);
    });

    test("keeps the rule name, metric name and priority after every other rule", () => {
        const rule = ruleNamed(acl, REBLOCK);
        expect(rule.VisibilityConfig.MetricName).toBe(REBLOCK);
        expect(rule.Action).toEqual({ Block: {} });
        rulesOf(acl)
            .filter((r) => r.Name !== REBLOCK)
            .forEach((o) => expect(rule.Priority).toBeGreaterThan(o.Priority));
    });

    test.each([
        [`${BASE}/queries`],
        [`${BASE}/assets/a/queries`],
        [`${BASE}/assets/a-1_B/queries`],
    ])("does not re-block POST %s", (path) => {
        expect(reblocked(acl, REBLOCK, post(path))).toBe(false);
    });

    test.each([
        ["another method", { method: "GET", path: `${BASE}/queries`, labels: [BODY_LABEL] }],
        ["a lower-case method", { method: "post", path: `${BASE}/queries`, labels: [BODY_LABEL] }],
        ["reprocess", post(`${BASE}/assets/a/reprocess`)],
        ["schema", post(`${BASE}/schema`)],
        ["status", post(`${BASE}/assets/a/status`)],
        ["a query id route", post("/api/addon/x/queries/q1")],
        ["results", post("/api/addon/x/queries/q1/results")],
        ["resolve", post("/api/addon/x/queries/q1/resolve")],
        ["a path below the shape", post(`${BASE}/queries/x`)],
        ["a skipped segment", post(`${BASE}/assets/queries`)],
        ["a dot segment", post(`${BASE}/queries/../assets/a/reprocess`)],
        ["a dot segment as the parameter", post(`${BASE}/../queries`)],
        ["an encoded slash in a parameter", post(`${BASE.replace("/d", "")}/a%2Fb/queries`)],
        ["an encoded slash then a route", post(`${BASE}%2Fassets/a/reprocess`)],
        ["a doubled slash", post(`${BASE}//queries`)],
        ["a trailing slash", post(`${BASE}/queries/`)],
        ["a case change in a literal", post(`${BASE}/Queries`)],
        ["a case change in the prefix", post("/api/addon/X/database/d/queries")],
        ["an empty parameter", post("/api/addon/x/database//queries")],
        ["a sibling prefix", post("/api/addon/xy/database/d/queries")],
        ["an encoded newline", post(`${BASE}/queries%0A`)],
        ["a different stage", post("/other/addon/x/database/d/queries")],
    ])("re-blocks %s", (_label, request) => {
        expect(reblocked(acl, REBLOCK, request as Req)).toBe(true);
    });

    test("does not touch a request that carries no relaxed label", () => {
        expect(reblocked(acl, REBLOCK, { method: "GET", path: "/api/x", labels: [] })).toBe(false);
    });

    test("counts the body rule in the group, as for a prefix exclusion", () => {
        const group = rulesOf(acl).find(
            (r) => r.Statement.ManagedRuleGroupStatement?.Name === SQLI_GROUP
        );
        expect(group.Statement.ManagedRuleGroupStatement.RuleActionOverrides).toEqual([
            { Name: BODY_RULE, ActionToUse: { Count: {} } },
        ]);
    });

    test("with a prefix exclusion on the same label, exempts both and keeps their rule names", () => {
        const prefix: WafScopedRuleExclusion = {
            managedRuleGroupName: SQLI_GROUP,
            rules: [{ name: BODY_RULE, label: BODY_LABEL }],
            uriPathPrefixes: ["/api/addon/p"],
            reapplyRuleName: PREFIX_REBLOCK,
        };
        const both = synth(scope, [routes(), prefix]);
        for (const name of [REBLOCK, PREFIX_REBLOCK]) {
            expect(reblocked(both, name, post(`${BASE}/queries`))).toBe(false);
            expect(reblocked(both, name, post("/api/addon/p/anything"))).toBe(false);
            expect(reblocked(both, name, post(`${BASE}/assets/a/reprocess`))).toBe(true);
        }
    });
});

describe("compatibility", () => {
    test.each([WAFScope.CLOUDFRONT, WAFScope.REGIONAL])(
        "under the shipped policy (no SQL injection group) a route exclusion changes nothing in the %s ACL",
        (scope) => {
            expect(synth(scope, [routes()], shippedPolicy)).toEqual(
                synth(scope, [], shippedPolicy)
            );
        }
    );

    test("a prefix-only exclusion renders as before", () => {
        const prefix: WafScopedRuleExclusion = {
            managedRuleGroupName: SQLI_GROUP,
            rules: [{ name: BODY_RULE, label: BODY_LABEL }],
            uriPathPrefixes: ["/api/addon/p"],
            reapplyRuleName: PREFIX_REBLOCK,
        };
        const statement = ruleNamed(synth(WAFScope.REGIONAL, [prefix]), PREFIX_REBLOCK).Statement;
        expect(JSON.stringify(statement)).not.toContain("RegexMatchStatement");
        expect(JSON.stringify(statement)).toContain('"PositionalConstraint":"STARTS_WITH"');
    });

    test("an exclusion with no prefix and no route stays inert", () => {
        const none = { ...routes(), routes: [] };
        expect(synth(WAFScope.REGIONAL, [none])).toEqual(synth(WAFScope.REGIONAL, []));
    });
});

describe("validation", () => {
    const withRoute =
        (route: any, extra: Partial<WafScopedRuleExclusion> = {}) =>
        () =>
            synth(WAFScope.REGIONAL, [{ ...routes(), routes: [route], ...extra }]);
    const ok = { method: "POST", segments: ["api", "addon", "x", "queries"] };

    test("accepts the base shape", () => {
        expect(withRoute(ok)).not.toThrow();
    });
    test("rejects an invalid method", () => {
        expect(withRoute({ ...ok, method: "FETCH" })).toThrow(/invalid method/);
        expect(withRoute({ ...ok, method: "post" })).toThrow(/invalid method/);
    });
    test("rejects an empty or too short shape", () => {
        expect(withRoute({ ...ok, segments: [] })).toThrow(/too short/);
        expect(withRoute({ ...ok, segments: ["api", "x"] })).toThrow(/too short/);
    });
    test("rejects a shape outside the stage", () => {
        expect(withRoute({ ...ok, segments: ["x", "addon", "queries"] })).toThrow(
            /does not start with the stage name/
        );
    });
    test("rejects a wildcard after the stage name or last", () => {
        expect(withRoute({ ...ok, segments: ["api", "*", "x", "queries"] })).toThrow(/wildcard/);
        expect(withRoute({ ...ok, segments: ["api", "addon", "x", "*"] })).toThrow(/wildcard/);
    });
    test.each([["a.b"], ["a/b"], ["a%2Fb"], ["a+"], ["(a)"], [""], ["**"], [".."], ["a b"]])(
        "rejects the segment %p",
        (segment) => {
            expect(withRoute({ ...ok, segments: ["api", "addon", segment, "queries"] })).toThrow(
                /neither "\*" nor a literal/
            );
        }
    );
    test("rejects a repeated shape", () => {
        expect(() =>
            synth(WAFScope.REGIONAL, [{ ...routes(), routes: [ok, { ...ok }] as any }])
        ).toThrow(/more than once/);
    });
    test("rejects prefixes mixed with routes", () => {
        expect(withRoute(ok, { uriPathPrefixes: ["/api/addon/p"] })).toThrow(
            /both uriPathPrefixes and routes/
        );
    });
});
