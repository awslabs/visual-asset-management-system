/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Throughput item 7, round 2: no SNS filter policy on the add-on's subscriptions (SNS cannot require every record
 * of a message to be a self-write, so a policy cannot fail open), and the file subscriber gets the catalog's three
 * writer principals (`AWS:<role id>:<function name>`) for its early, record-by-record self-write skip. The
 * subscriber side is pinned by test_catalog_throughput_round2.py.
 */

import { ALL_TEMPLATES, Resource, SynthResult } from "../../support/templateSynth";
import { SELF_WRITER_PRINCIPALS_ENV } from "../../../lib/nestedStacks/addon/assetDataCatalog/assetDataCatalogSelfWriteFilter";
import { assetDataCatalogSynth } from "./support/assetDataCatalogSynth";

jest.setTimeout(900_000);

const ADDON_STACK = /AssetDataCatalogBuilderNestedStack/;
const inAddon = (r: Resource) => ADDON_STACK.test(r.stack);
const fileSync = (s: SynthResult): Resource => {
    const found = s
        .ofType("AWS::Lambda::Function")
        .filter(inAddon)
        .filter((r) =>
            String(r.properties.Handler ?? "").endsWith("assetDataCatalogFileSync.lambda_handler")
        );
    expect(found).toHaveLength(1);
    return found[0];
};
const principalsOf = (s: SynthResult): any =>
    fileSync(s).properties.Environment.Variables[SELF_WRITER_PRINCIPALS_ENV];

describe("the self-write skip", () => {
    test.each(ALL_TEMPLATES)("no add-on subscription carries a filter policy on %s", (name) => {
        const s = assetDataCatalogSynth(name);
        const subscriptions = s.ofType("AWS::SNS::Subscription").filter(inAddon);
        expect(subscriptions.length).toBeGreaterThanOrEqual(2);
        for (const sub of subscriptions) {
            expect(sub.properties.FilterPolicy).toBeUndefined();
            expect(sub.properties.FilterPolicyScope).toBeUndefined();
        }
    });

    test.each(ALL_TEMPLATES)(
        "the file subscriber gets the three writer principals on %s",
        (name) => {
            const joined = principalsOf(assetDataCatalogSynth(name))["Fn::Join"];
            expect(joined[0]).toBe(",");
            expect(joined[1]).toHaveLength(3);
            for (const principal of joined[1]) {
                const parts = principal["Fn::Join"];
                expect(parts[0]).toBe(":");
                expect(parts[1][0]).toBe("AWS");
                expect(JSON.stringify(parts[1][1])).toMatch(/RoleId/);
                expect(JSON.stringify(parts[1][2])).toMatch(/Ref|GetAtt/);
            }
        }
    );

    test("pre-created roles give an empty list, so nothing is skipped early", () => {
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
        expect(principalsOf(s)).toBe("");
    });
});
