/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The run-time ingest stays inside the AWS limits at the largest configuration getConfig() accepts:
 * `maxBuckets` 250 (10 rule pairs), every other Region of the partition in `runtimeRegistration.regions`,
 * and a deployment name long enough that every rule name is 64 characters.
 *
 * - Each cross-Region forwarding role's trust policy stays under IAM's 2,048-character trust policy quota.
 *   It names the exact `events.amazonaws.com` principal, `aws:SourceAccount` and one `ArnLike`
 *   `aws:SourceArn` value that matches exactly the deployment's rule names in that Region (no `*`), so it
 *   does not grow with the number of rules.
 * - The rules reconcile's environment stays under Lambda's 4 KB for all variables: `RUNTIME_BUCKET_RULES`
 *   carries the inputs of the rule names (base, pair count, Regions), which the function rebuilds with the
 *   backend twin of `runtimeBucketRuleName`; both give the names of one shared list.
 * - The rules reconcile's role policy stays inside IAM's quotas (10,240 characters inline, 6,144 in each
 *   overflow managed policy CDK splits off): its rule grant names one exact rule-name pattern per Region,
 *   not one ARN per rule.
 * - The trust's rule-name pattern matches every rule of its deployment and no rule of another
 *   deployment, a deployment whose name continues this one's (`vams` and `vams-prod`) included.
 */

import * as fs from "fs";
import * as path from "path";
import { region_info } from "aws-cdk-lib";
import {
    ACCOUNT,
    SynthResult,
    actionsOf,
    handlerOf,
    resourcesOf,
    statementsOf,
    synthTemplate,
} from "../support/templateSynth";
import {
    IAM_INLINE_POLICY_LIMIT,
    IAM_MANAGED_POLICY_LIMIT,
    policyDocumentSize,
    resourceTypes,
    roleInlineSize,
} from "../support/iamPolicySize";
import {
    RuntimeBucketRuleKind,
    runtimeBucketRuleGroups,
    runtimeBucketRuleNameFromBase,
    runtimeBucketRuleNamePatterns,
    runtimeBucketRuleNames,
    runtimeBucketRulesEnvironment,
} from "../../lib/helper/runtimeBucketRules";

jest.setTimeout(1_800_000);

const RULES_HANDLER = "handlers.buckets.runtimeBucketRules.lambda_handler";
/** IAM: role trust policy length (quota L-C07B4B0D, default 2,048; whitespace excluded). */
const IAM_TRUST_POLICY_LIMIT = 2048;
/** Lambda: all environment variables of a function together (keys and values). */
const LAMBDA_ENVIRONMENT_LIMIT = 4096;
/** 40 characters: with `vams-`, a rule name base of 45, so every rule name is exactly 64 characters. */
const LONG_BASE_STACK_NAME = "t1-commercial-" + "l".repeat(26);
const KINDS: RuntimeBucketRuleKind[] = ["created", "deleted"];

const flat = (v: unknown): string => SynthResult.flatten(v);
/** An IAM string pattern (`*` any run, `?` one character) as a regular expression over the whole value. */
const iamPattern = (pattern: string): RegExp =>
    new RegExp(
        "^" +
            pattern
                .split("")
                .map((ch) =>
                    ch === "*" ? ".*" : ch === "?" ? "." : ch.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")
                )
                .join("") +
            "$"
    );
const configOf = (name: string, baseStackName: string, maxBuckets = 250): any => ({
    name,
    env: { region: "us-east-1" },
    app: {
        baseStackName,
        assetBuckets: { runtimeRegistration: { enabled: true, regions: [], maxBuckets } },
    },
});
const allNames = (config: any): string[] =>
    KINDS.flatMap((kind) => runtimeBucketRuleNames(config, kind));
const matchesAny = (patterns: string[], name: string): boolean =>
    patterns.some((p) => iamPattern(p).test(name));

describe("the rule-name pattern of the forwarding role's trust", () => {
    test("one pattern, with no '*', that matches every rule of its deployment", () => {
        for (const config of [
            configOf("vams", "prod-us-east-1"),
            configOf("vams", LONG_BASE_STACK_NAME),
            configOf("vams", "x".repeat(70)),
            configOf("vams", "prod-us-east-1", 1),
        ]) {
            const patterns = runtimeBucketRuleNamePatterns(config);
            expect(patterns).toHaveLength(1);
            expect(patterns[0]).not.toContain("*");
            for (const name of allNames(config)) {
                expect(matchesAny(patterns, name)).toBe(true);
            }
        }
    });

    test.each([
        ["vams", "prod-us-east-1", "vams", "prod-us-east-1-x"],
        ["vams", "us-east-1", "vams-prod", "us-east-1"],
        ["vams", "prod", "vams", "prod-rtBucketsCreated-0"],
        ["vams", "prod", "vams", "prod-rtBucketsX"],
        ["vams", "prod", "vams", "pro"],
        ["vams", "x".repeat(70), "vams", "x".repeat(69) + "y"],
    ])(
        "deployment %s-%s matches no rule of deployment %s-%s",
        (name, baseStackName, otherName, otherBaseStackName) => {
            const patterns = runtimeBucketRuleNamePatterns(configOf(name, baseStackName));
            const other = configOf(otherName, otherBaseStackName);
            for (const ruleName of allNames(other)) {
                expect(matchesAny(patterns, ruleName)).toBe(false);
            }
            // and the other way round
            const otherPatterns = runtimeBucketRuleNamePatterns(other);
            for (const ruleName of allNames(configOf(name, baseStackName))) {
                expect(matchesAny(otherPatterns, ruleName)).toBe(false);
            }
        }
    );
});

describe("the rule names are the backend's", () => {
    const cases = JSON.parse(
        fs.readFileSync(
            path.join(
                __dirname,
                "../../../backend/tests/handlers/buckets/fixtures/runtime_bucket_rule_names.json"
            ),
            "utf8"
        )
    ).names as Array<{
        ruleNameBase: string;
        kind: RuntimeBucketRuleKind;
        index: number;
        name: string;
    }>;

    test("runtimeBucketRuleNameFromBase gives every name of the shared list", () => {
        expect(cases.some((c) => c.ruleNameBase.length + 19 > 64)).toBe(true);
        for (const c of cases) {
            expect(runtimeBucketRuleNameFromBase(c.ruleNameBase, c.kind, c.index)).toBe(c.name);
        }
    });

    test("the environment's inputs rebuild the groups the CDK grants on", () => {
        const config = configOf("vams", "prod-us-east-1");
        config.app.assetBuckets.runtimeRegistration.regions = ["us-west-2", "eu-west-1"];
        const environment = runtimeBucketRulesEnvironment(config);
        expect(environment).toEqual({
            ruleNameBase: "vams-prod-us-east-1",
            pairs: 10,
            regions: ["us-east-1", "us-west-2", "eu-west-1"],
        });
        const rebuilt = environment.regions.map((region, i) => ({
            region,
            bucketRegions: i === 0 ? environment.regions : [region],
            created: Array.from({ length: environment.pairs }, (_, index) =>
                runtimeBucketRuleNameFromBase(environment.ruleNameBase, "created", index)
            ),
            deleted: Array.from({ length: environment.pairs }, (_, index) =>
                runtimeBucketRuleNameFromBase(environment.ruleNameBase, "deleted", index)
            ),
        }));
        expect(rebuilt).toEqual(runtimeBucketRuleGroups(config));
    });
});

describe("the largest configuration: maxBuckets 250, every other Region, 64-character rule names", () => {
    const OTHERS = region_info.RegionInfo.regions
        .filter((r) => r.partition === "aws" && r.name !== "us-east-1")
        .map((r) => r.name);
    let s: SynthResult;
    beforeAll(() => {
        s = synthTemplate("commercial", {
            mutate: (c) => {
                c.app.baseStackName = LONG_BASE_STACK_NAME;
                c.app.assetBuckets.runtimeRegistration = {
                    enabled: true,
                    regions: OTHERS,
                    maxBuckets: 250,
                };
            },
            mutateKey: "runtime-ingest-largest-configuration",
        });
    });

    test("every rule name is 64 characters", () => {
        const rules = s.where("AWS::Events::Rule", (r) =>
            /rtBuckets(Created|Deleted)-\d$/.test(flat(r.properties.Name))
        );
        expect(rules).toHaveLength((OTHERS.length + 1) * 20);
        for (const rule of rules) {
            expect(flat(rule.properties.Name)).toHaveLength(64);
        }
    });

    test("each cross-Region forwarding role's trust stays under IAM's trust policy quota", () => {
        const types = resourceTypes(s);
        const roles = s.where(
            "AWS::IAM::Role",
            (r) =>
                /-xregion-/.test(r.stack) &&
                r.logicalId.startsWith("RuntimeBucketEventsForwardRole")
        );
        expect(roles).toHaveLength(OTHERS.length);
        for (const role of roles) {
            const trust = role.properties.AssumeRolePolicyDocument;
            const size = policyDocumentSize(trust, "commercial", types);
            expect(size).toBeLessThan(IAM_TRUST_POLICY_LIMIT / 2);
            const [statement] = trust.Statement;
            expect(trust.Statement).toHaveLength(1);
            expect(statement.Principal).toEqual({ Service: "events.amazonaws.com" });
            expect(statement.Condition.StringEquals).toEqual({ "aws:SourceAccount": ACCOUNT });
            expect(Object.keys(statement.Condition).sort()).toEqual(["ArnLike", "StringEquals"]);
            const arns = [].concat(statement.Condition.ArnLike["aws:SourceArn"]).map(flat);
            expect(arns).toHaveLength(1);
            const region = role.stack.slice(role.stack.lastIndexOf(LONG_BASE_STACK_NAME) + 41);
            expect(arns[0]).toMatch(
                new RegExp(`^arn:\\$\\{AWS::Partition\\}:events:${region}:${ACCOUNT}:rule/`)
            );
            expect(arns[0]).not.toContain("*");
            const ruleNames = s
                .where("AWS::Events::Rule", (r) => r.stack === role.stack)
                .map((r) => flat(r.properties.Name));
            expect(ruleNames).toHaveLength(20);
            for (const name of ruleNames) {
                expect(
                    iamPattern(arns[0]).test(
                        `arn:\${AWS::Partition}:events:${region}:${ACCOUNT}:rule/${name}`
                    )
                ).toBe(true);
            }
        }
    });

    test("the rules reconcile's environment stays under Lambda's 4 KB", () => {
        const [fn] = s.where("AWS::Lambda::Function", (r) => handlerOf(r) === RULES_HANDLER);
        const variables = fn.properties.Environment.Variables as Record<string, unknown>;
        // A token (a table name, a Ref) counted at 200 characters, more than any it stands for.
        const size = Object.entries(variables).reduce(
            (sum, [key, value]) =>
                sum +
                key.length +
                (typeof value === "string"
                    ? value.length
                    : 200 * (flat(value).match(/\$\{/g) ?? [1]).length),
            0
        );
        expect(size).toBeLessThan(LAMBDA_ENVIRONMENT_LIMIT / 2);
        expect(JSON.parse(variables.RUNTIME_BUCKET_RULES as string)).toEqual({
            ruleNameBase: `vams-${LONG_BASE_STACK_NAME}`,
            pairs: 10,
            regions: ["us-east-1", ...OTHERS],
        });
    });

    test("the rules reconcile's role grants on one rule-name pattern per Region, inside IAM's policy quotas", () => {
        const [fn] = s.where("AWS::Lambda::Function", (r) => handlerOf(r) === RULES_HANDLER);
        const roleId = (fn.properties.Role["Fn::GetAtt"] as string[])[0];
        const size = roleInlineSize(s, roleId, fn.stack);
        expect(size.total).toBeLessThan(IAM_INLINE_POLICY_LIMIT * 0.9);
        // CDK moves statements past its inline estimate into an overflow managed policy; IAM allows
        // 6,144 characters in each, and one statement cannot be split across two.
        for (const [, managed] of size.managed) {
            expect(managed).toBeLessThan(IAM_MANAGED_POLICY_LIMIT * 0.9);
        }
        const events = statementsOf(s, fn).filter((st) =>
            actionsOf(st).some((a) => a.startsWith("events:"))
        );
        expect(events).toHaveLength(1);
        expect(actionsOf(events[0]).sort()).toEqual(["events:DescribeRule", "events:PutRule"]);
        const arns = resourcesOf(events[0]);
        expect(arns).toHaveLength(OTHERS.length + 1);
        const names = s
            .where("AWS::Events::Rule", (r) =>
                /rtBuckets(Created|Deleted)-\d$/.test(flat(r.properties.Name))
            )
            .map((r) => flat(r.properties.Name));
        for (const region of ["us-east-1", ...OTHERS]) {
            const inRegion = arns.filter((arn) =>
                arn.startsWith(`arn:\${AWS::Partition}:events:${region}:${ACCOUNT}:rule/`)
            );
            expect(inRegion).toHaveLength(1);
            expect(inRegion[0]).not.toContain("*");
            for (const name of new Set(names)) {
                expect(
                    iamPattern(inRegion[0]).test(
                        `arn:\${AWS::Partition}:events:${region}:${ACCOUNT}:rule/${name}`
                    )
                ).toBe(true);
            }
        }
    });
});
