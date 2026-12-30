/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The catalog roles' tags for buckets registered at run time (#3315), read from the synthesized commercial
 * template with the add-on on and `app.assetBuckets.runtimeRegistration` on:
 * - the gate role carries tier `gate`, the resolve-schema role `schema`, the extract function `stage`, the commit
 *   function `write`, the prune function `write`;
 * - every catalog role keeps the read tag and none carries the core write tag because of the catalog;
 * - a catalog role that only reads (the query, service and subscriber roles) carries no catalog tag;
 * - with the add-on on, the bucket service's access policy context holds the catalog contribution; with the
 *   runtime-registration switch off, no role carries a catalog tag.
 */

import { Resource, SynthResult } from "../../support/templateSynth";
import { synthTemplate } from "../../support/templateSynth";
import { disableAssetDataCatalog, enableAssetDataCatalog } from "./support/assetDataCatalogSynth";

jest.setTimeout(900_000);

const CATALOG = "vams:assetBucketsCatalog";
const READ = "vams:assetBucketsRead";
const WRITE = "vams:assetBucketsWrite";

function synth(runtimeBuckets: boolean): SynthResult {
    return synthTemplate("commercial", {
        mutate: (c: any) => {
            enableAssetDataCatalog(c);
            c.app.assetBuckets.runtimeRegistration = {
                enabled: runtimeBuckets,
                regions: [],
                maxBuckets: 25,
            };
        },
        mutateKey: `assetDataCatalogRuntimeTags::${runtimeBuckets}`,
    });
}

const inAddon = (resources: Resource[]) =>
    resources.filter((r) => /AssetDataCatalogBuilderNestedStack/.test(r.stack));

const handlerOf = (fn: Resource): string =>
    fn.properties.Handler ?? fn.properties.ImageConfig?.Command?.[0] ?? "";

function roleOf(s: SynthResult, fn: Resource): Resource {
    const ref = fn.properties.Role?.["Fn::GetAtt"]?.[0];
    const role = s.ofType("AWS::IAM::Role").find((r) => r.logicalId === ref);
    expect(role).toBeDefined();
    return role as Resource;
}

function tagsOf(role: Resource): Record<string, string> {
    return Object.fromEntries(
        ((role.properties.Tags ?? []) as Array<{ Key: string; Value: unknown }>)
            .filter((t) => typeof t.Value === "string")
            .map((t) => [t.Key, t.Value as string])
    );
}

function functionRole(s: SynthResult, handler: string): Resource {
    const found = inAddon(s.ofType("AWS::Lambda::Function")).filter(
        (f) => handlerOf(f) === handler
    );
    expect(found).toHaveLength(1);
    return roleOf(s, found[0]);
}

describe("catalog roles and the run-time bucket tags", () => {
    const on = synth(true);

    test.each([
        ["catalogGate.lambda_handler", "gate"],
        ["resolveSchema.lambda_handler", "schema"],
        ["extractFile.lambda_handler", "stage"],
        ["commitCatalog.lambda_handler", "write"],
    ])("%s carries tier %s", (handler, tier) => {
        const tags = tagsOf(functionRole(on, handler));
        expect(tags[CATALOG]).toBe(tier);
        expect(tags[READ]).toBe("true");
        expect(tags).not.toHaveProperty(WRITE);
    });

    test("the prune function writes", () => {
        const roles = inAddon(on.ofType("AWS::IAM::Role")).filter((r) =>
            /prune/i.test(r.logicalId)
        );
        const tiers = roles.map((r) => tagsOf(r)[CATALOG]).filter(Boolean);
        expect(tiers).toEqual(["write"]);
    });

    test("only the pinned roles carry the catalog tag, and none is a read-only role", () => {
        const carrying = inAddon(on.ofType("AWS::IAM::Role"))
            .filter((r) => tagsOf(r)[CATALOG] !== undefined)
            .map((r) => `${r.logicalId.replace(/[0-9A-F]{8}$/, "")}=${tagsOf(r)[CATALOG]}`)
            .sort();
        expect(carrying).toHaveLength(5);
        const tiers = carrying.map((c) => c.split("=")[1]).sort();
        expect(tiers).toEqual(["gate", "schema", "stage", "write", "write"]);
        // every one of them also reads, and none carries the core write tag
        for (const role of inAddon(on.ofType("AWS::IAM::Role"))) {
            const tags = tagsOf(role);
            if (tags[CATALOG] !== undefined) {
                expect(tags[READ]).toBe("true");
                expect(tags).not.toHaveProperty(WRITE);
            }
        }
    });

    test("the bucket service's access policy context holds the contribution only with the add-on on", () => {
        const holders = (s: SynthResult) =>
            JSON.stringify(
                s
                    .ofType("AWS::Lambda::Function")
                    .map((f) => f.properties.Environment?.Variables ?? {})
                    .filter((v: any) => v.RUNTIME_BUCKET_ACCESS_POLICY_CONTEXT !== undefined)
            );
        expect(holders(on)).toContain("vams:assetBucketsCatalog");
        const off = synthTemplate("commercial", {
            mutate: (c: any) => {
                disableAssetDataCatalog(c);
                c.app.assetBuckets.runtimeRegistration = {
                    enabled: true,
                    regions: [],
                    maxBuckets: 25,
                };
            },
            mutateKey: "assetDataCatalogRuntimeTags::addonOff",
        });
        expect(holders(off)).not.toContain("vams:assetBucketsCatalog");
    });

    test("with the run-time registration switch off no role carries a catalog tag", () => {
        const off = synth(false);
        const tagged = off.ofType("AWS::IAM::Role").filter((r) => tagsOf(r)[CATALOG] !== undefined);
        expect(tagged).toEqual([]);
    });
});
