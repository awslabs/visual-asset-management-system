/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The query function's job-kind call path trusts the claims in the invoke payload, so `lambda:InvokeFunction` on
 * that function equals acting as any user. Outside the add-on's own stack, only the jobs service role holds an
 * invoke grant on a function of the add-on (its cross-stack reference names the add-on nested stack).
 */

import { assetDataCatalogSynth } from "./support/assetDataCatalogSynth";

jest.setTimeout(900_000);

const ADDON_STACK = /AssetDataCatalogBuilderNestedStack/;

describe("who outside the add-on may invoke an add-on function", () => {
    test.each(["commercial", "govcloud", "eusovereign"] as const)(
        "%s: only the jobs service role",
        (name) => {
            const s = assetDataCatalogSynth(name);
            const holders = new Set<string>();
            for (const policy of s.ofType("AWS::IAM::Policy")) {
                if (ADDON_STACK.test(policy.stack)) continue;
                for (const st of policy.properties.PolicyDocument.Statement as any[]) {
                    const actions = ([] as string[]).concat(st.Action);
                    if (!actions.includes("lambda:InvokeFunction")) continue;
                    if (!ADDON_STACK.test(JSON.stringify(st.Resource ?? ""))) continue;
                    for (const role of policy.properties.Roles ?? []) {
                        holders.add(JSON.stringify(role));
                    }
                }
            }
            expect(holders.size).toBeGreaterThan(0);
            for (const holder of holders) expect(holder).toMatch(/jobsService/);
        }
    );
});
