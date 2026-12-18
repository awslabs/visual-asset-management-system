/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Throughput item 7: the file-sync subscription drops the catalog's own object creations before they reach the
 * queue, by writer principal (`AWS:<role id>:<function name>`), and still delivers every user write, every removal,
 * the inferred `catalog/schema.json` and every message without a record principal.
 *
 * The policy is evaluated here with a small matcher of the four SNS operators it uses ($or, exists, anything-but
 * with a list, prefix and suffix) under SNS's array rule (a key under an array matches when any element matches),
 * against the shapes bucket sync publishes. The live re-run of the load test checks the delivery counts in AWS.
 */

import { ALL_TEMPLATES, SynthResult } from "../../support/templateSynth";
import { selfWriteFilterPolicy } from "../../../lib/nestedStacks/addon/assetDataCatalog/assetDataCatalogSelfWriteFilter";
import { assetDataCatalogSynth } from "./support/assetDataCatalogSynth";

jest.setTimeout(900_000);

const ADDON_STACK = /AssetDataCatalogBuilderNestedStack/;

type Json = any;

/** Values at a dotted path, walking into every array element. `undefined` when the path is absent. */
function valuesAt(body: Json, path: string[]): Json[] | undefined {
    let level: Json[] = [body];
    for (const key of path) {
        const next: Json[] = [];
        for (const value of level) {
            for (const item of Array.isArray(value) ? value : [value]) {
                if (item && typeof item === "object" && key in item) next.push(item[key]);
            }
        }
        if (next.length === 0) return undefined;
        level = next.flatMap((v) => (Array.isArray(v) ? v : [v]));
    }
    return level;
}

function matchesRule(values: Json[] | undefined, rules: Json[]): boolean {
    return rules.some((rule) => {
        if (rule && typeof rule === "object" && "exists" in rule) {
            return rule.exists === (values !== undefined);
        }
        if (values === undefined) return false;
        return values.some((value) => {
            if (rule && typeof rule === "object" && "anything-but" in rule) {
                return !(rule["anything-but"] as string[]).includes(value);
            }
            if (rule && typeof rule === "object" && "prefix" in rule) {
                return typeof value === "string" && value.startsWith(rule.prefix);
            }
            if (rule && typeof rule === "object" && "suffix" in rule) {
                return typeof value === "string" && value.endsWith(rule.suffix);
            }
            return value === rule;
        });
    });
}

function matches(policy: Json, body: Json, path: string[] = []): boolean {
    return Object.entries(policy).every(([key, value]) => {
        if (key === "$or") return (value as Json[]).some((branch) => matches(branch, body, path));
        if (Array.isArray(value)) return matchesRule(valuesAt(body, [...path, key]), value);
        return matches(value, body, [...path, key]);
    });
}

const CATALOG = [
    "AWS:AROACOMMIT:commit-fn",
    "AWS:AROAEXTRACT:extract-fn",
    "AWS:AROAPRUNE:prune-fn",
];
const policy = selfWriteFilterPolicy(CATALOG)!;

const record = (eventName: string, key: string, principalId?: string) => ({
    eventName,
    s3: { bucket: { name: "b" }, object: { key } },
    ...(principalId ? { userIdentity: { principalId } } : {}),
});
const message = (...records: Json[]) => ({ Records: records, ASSET_BUCKET_NAME: "b" });

describe("the self-write filter policy", () => {
    test.each([
        [
            "a staged part by the extract step",
            "AWS:AROAEXTRACT:extract-fn",
            "a1/catalog/tables/t/r1/part-x-00000.parquet",
        ],
        [
            "the file index by the commit step",
            "AWS:AROACOMMIT:commit-fn",
            "a1/catalog/tables/file_index/r1/part-00000.parquet",
        ],
        [
            "a restore copy by the prune function",
            "AWS:AROAPRUNE:prune-fn",
            "a1/catalog/tables/t/r2/part-x-00000.parquet",
        ],
    ])("drops %s", (_label, principal, key) => {
        expect(matches(policy, message(record("ObjectCreated:Put", key, principal)))).toBe(false);
    });

    test.each([
        [
            "a user's upload",
            message(record("ObjectCreated:Put", "a1/data/x.csv", "AWS:AROAUSER:alice")),
        ],
        [
            "a user's write under catalog/",
            message(
                record("ObjectCreated:Put", "a1/catalog/tables/byo/f.parquet", "AWS:AROAUSER:alice")
            ),
        ],
        [
            "a foreign write into a run folder",
            message(
                record(
                    "ObjectCreated:Copy",
                    "a1/catalog/tables/t/r1/part-x-00000.parquet",
                    "AWS:AROAOTHER:job"
                )
            ),
        ],
        [
            "the catalog's inferred schema",
            message(
                record("ObjectCreated:Put", "a1/catalog/schema.json", "AWS:AROACOMMIT:commit-fn")
            ),
        ],
        [
            "a removal by the prune function",
            message(
                record(
                    "ObjectRemoved:Delete",
                    "a1/catalog/tables/t/r0/part-x-00000.parquet",
                    "AWS:AROAPRUNE:prune-fn"
                )
            ),
        ],
        [
            "a record without a principal (an import record)",
            message(record("ObjectCreated:Put", "a1/data/x.csv")),
        ],
        [
            "a relayed DynamoDB stream record",
            { eventSource: "aws:dynamodb", eventName: "MODIFY", dynamodb: { Keys: {} } },
        ],
        [
            "a batch with one user write among self-writes",
            message(
                record(
                    "ObjectCreated:Put",
                    "a1/catalog/tables/t/r1/part-x-00000.parquet",
                    "AWS:AROAEXTRACT:extract-fn"
                ),
                record("ObjectCreated:Put", "a1/data/y.csv", "AWS:AROAUSER:alice")
            ),
        ],
    ])("delivers %s", (_label, body) => {
        expect(matches(policy, body)).toBe(true);
    });

    test("no writer gives no policy", () => {
        expect(selfWriteFilterPolicy([])).toBeUndefined();
    });
});

describe("the file-sync subscription", () => {
    const subscriptions = (s: SynthResult) =>
        s.ofType("AWS::SNS::Subscription").filter((r) => ADDON_STACK.test(r.stack));

    test.each(ALL_TEMPLATES)(
        "carries the body filter of the three writer functions on %s",
        (name) => {
            const s = assetDataCatalogSynth(name);
            const filtered = subscriptions(s).filter((r) => r.properties.FilterPolicy);
            expect(filtered).toHaveLength(1); // the file-sync one; the asset-sync one is unfiltered
            const [sub] = filtered;
            expect(sub.properties.FilterPolicyScope).toBe("MessageBody");
            const principals =
                sub.properties.FilterPolicy.$or[1].Records.userIdentity.principalId[0][
                    "anything-but"
                ];
            expect(principals).toHaveLength(3);
            for (const principal of principals) {
                const joined = principal["Fn::Join"];
                expect(joined[0]).toBe(":");
                expect(joined[1][0]).toBe("AWS");
                expect(JSON.stringify(joined[1][1])).toMatch(/RoleId/);
                expect(JSON.stringify(joined[1][2])).toMatch(/Ref|GetAtt/);
            }
            expect(JSON.stringify(sub.properties.FilterPolicy)).toContain("catalog/schema.json");
        }
    );

    test("pre-created roles set no filter", () => {
        const s = assetDataCatalogSynth("commercial", {
            mutate: (c: any) => {
                c.app.iamRoleConfig = {
                    ...(c.app.iamRoleConfig ?? {}),
                    useCustomVamsStackRoles: true,
                };
                c.iamRoleCustomizationJSON = { vamsStacks: { generateReportOnly: true } };
            },
            mutateKey: "selfWriteFilterPrecreated",
        });
        expect(subscriptions(s).filter((r) => r.properties.FilterPolicy)).toEqual([]);
    });
});
