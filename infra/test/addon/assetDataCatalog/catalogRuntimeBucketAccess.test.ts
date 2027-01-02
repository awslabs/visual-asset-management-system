/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The catalog's contribution to the access of buckets registered at run time (#3315).
 *
 * - tiers: a writing grant mode gets the catalog tag with its tier, the read-only modes get none, and
 *   `vams:assetBucketsWrite` (the core write tag) is never given for catalog work;
 * - the contribution reaches the access policy context only with `app.addons.useAssetDataCatalog.enabled`;
 * - no object statement reaches a key outside a `.vams-catalog/` folder, none grants `s3:DeleteObject`, the version
 *   delete is for the `write` tier alone, and the ACL condition is on PutObject statements only;
 * - the committed fixture `backend/tests/fixtures/catalogRuntimeBucketContribution.json` equals the contribution,
 *   so the backend test that builds the policy statements from it cannot drift from this file.
 */

import { Stack } from "aws-cdk-lib";
import { newTestApp } from "../../support/testApp";
import * as iam from "aws-cdk-lib/aws-iam";
import * as fs from "fs";
import * as path from "path";
import {
    CATALOG_RUNTIME_BUCKET_CONTRIBUTION,
    CATALOG_RUNTIME_TAG_KEY,
    catalogTierOfMode,
} from "../../../lib/nestedStacks/addon/assetDataCatalog/catalogRuntimeBucketAccess";
import {
    addonTagsOfGrantMode,
    enabledRuntimeBucketContributions,
} from "../../../common/addonRuntimeBucketAccess";
import {
    recordRuntimeBucketSwitch,
    runtimeBucketAccessTagsOf,
    tagRuntimeBucketAddonAccess,
    RUNTIME_BUCKET_WRITE_TAG_KEY,
} from "../../../lib/helper/security";

const FIXTURE = path.join(
    __dirname,
    "..",
    "..",
    "..",
    "..",
    "backend",
    "tests",
    "fixtures",
    "catalogRuntimeBucketContribution.json"
);

const ON = { app: { addons: { useAssetDataCatalog: { enabled: true } } } } as never;

describe("catalog run-time bucket contribution", () => {
    test.each([
        ["catalogStage", "stage"],
        ["catalogWrite", "write"],
        ["catalogRos2Stage", "ros2"],
    ])("mode %s has tier %s", (mode, tier) => {
        expect(catalogTierOfMode(mode)).toBe(tier);
    });

    test.each(["queryRead", "subscriberRead", "toString", "constructor", ""])(
        "read-only or unknown mode %p has no tier",
        (mode) => {
            expect(catalogTierOfMode(mode)).toBeUndefined();
        }
    );

    test("the core grant helper finds the tier through the registry", () => {
        expect(addonTagsOfGrantMode("catalogWrite")).toEqual([
            { tagKey: CATALOG_RUNTIME_TAG_KEY, tagValue: "write" },
        ]);
        expect(addonTagsOfGrantMode("queryRead")).toEqual([]);
        expect(addonTagsOfGrantMode("subscriberRead")).toEqual([]);
    });

    test("a tagged role lists the catalog tier beside the read tag and never the core write tag", () => {
        const app = newTestApp();
        const stack = new Stack(app, "Probe");
        const role = new iam.Role(stack, "Role", {
            assumedBy: new iam.ServicePrincipal("lambda.amazonaws.com"),
        });
        recordRuntimeBucketSwitch(app, {
            app: { assetBuckets: { runtimeRegistration: { enabled: true } } },
        } as never);
        tagRuntimeBucketAddonAccess(role, CATALOG_RUNTIME_TAG_KEY, "write");
        const tags = runtimeBucketAccessTagsOf(app).get(role.node.path) ?? {};
        expect(tags[CATALOG_RUNTIME_TAG_KEY]).toBe("write");
        expect(tags).not.toHaveProperty(RUNTIME_BUCKET_WRITE_TAG_KEY);
    });

    test("the contribution is in the context only while the add-on is on", () => {
        expect(
            enabledRuntimeBucketContributions({
                app: { addons: { useAssetDataCatalog: { enabled: false } } },
            } as never)
        ).toEqual([]);
        expect(enabledRuntimeBucketContributions(ON).map((c) => c.id)).toEqual(["Catalog"]);
    });

    test("statements stay inside catalog folders and keep the delete narrow", () => {
        const {
            objectStatements = [],
            bucketStatements = [],
            keyStatements = [],
        } = CATALOG_RUNTIME_BUCKET_CONTRIBUTION;
        expect(CATALOG_RUNTIME_BUCKET_CONTRIBUTION.tagKey).toBe("vams:assetBucketsCatalog");
        for (const statement of objectStatements) {
            for (const suffix of statement.resourceSuffixes) {
                expect(suffix).toMatch(
                    /^\*\/\.vams-catalog\/(tables\/\*|ros2\/\*|schema\.json|\*)$/
                );
            }
            expect(statement.actions).not.toContain("s3:DeleteObject");
            expect(statement.actions.some((a) => a.includes("*"))).toBe(false);
            if (statement.requireBucketOwnerFullControl) {
                expect(statement.actions.every((a) => a === "s3:PutObject")).toBe(true);
            }
            if (statement.actions.includes("s3:DeleteObjectVersion")) {
                expect(statement.tagValues).toEqual(["write"]);
            }
        }
        expect(
            objectStatements.filter((s) => s.actions.includes("s3:DeleteObjectVersion"))
        ).toHaveLength(1);
        expect(bucketStatements.flatMap((s) => s.actions).sort()).toEqual([
            "s3:GetBucketVersioning",
            "s3:GetEncryptionConfiguration",
        ]);
        expect(keyStatements.flatMap((s) => s.actions)).toEqual(["kms:GenerateDataKey*"]);
        // the schema tier writes the schema file only and the gate tier writes nothing
        const tiersOf = (suffix: string) =>
            objectStatements
                .filter((s) => s.resourceSuffixes.includes(suffix))
                .flatMap((s) => s.tagValues);
        expect(new Set(tiersOf("*/.vams-catalog/schema.json"))).toEqual(new Set(["schema"]));
        const writers = new Set(objectStatements.flatMap((s) => s.tagValues));
        expect(writers.has("gate")).toBe(false);
    });

    test("the backend fixture equals the contribution", () => {
        const [entry] = enabledRuntimeBucketContributions(ON);
        const expected = JSON.parse(JSON.stringify(entry));
        if (process.env.UPDATE_CATALOG_CONTRIBUTION_FIXTURE === "1") {
            fs.writeFileSync(FIXTURE, JSON.stringify(expected, null, 2) + "\n");
        }
        expect(JSON.parse(fs.readFileSync(FIXTURE, "utf8"))).toEqual(expected);
    });
});

/**
 * IAM resource matching, as S3 evaluates an object ARN pattern: `*` matches any run of characters, `/` included,
 * and `?` one character. Each contributed suffix, joined to a registration prefix, is tested against keys.
 */
function iamMatches(pattern: string, key: string): boolean {
    const source = pattern
        .split("")
        .map((ch) =>
            ch === "*" ? ".*" : ch === "?" ? "." : ch.replace(/[.+^${}()|[\]\\]/g, "\\$&")
        )
        .join("");
    return new RegExp(`^${source}$`).test(key);
}

describe("the catalog grant reaches only the reserved folder name", () => {
    const suffixes = (CATALOG_RUNTIME_BUCKET_CONTRIBUTION.objectStatements ?? []).flatMap(
        (s) => s.resourceSuffixes
    );

    test.each([
        "data/a1/catalog/x.parquet",
        "data/a1/sub/catalog/tables/t/part-0.parquet",
        "data/a1/catalog/schema.json",
        "data/a1/my.vams-catalog/x",
        "data/a1/.vams-catalog-old/x",
        "data/a1/x.parquet",
    ])("a user key %s is outside every catalog grant", (key) => {
        for (const suffix of suffixes) expect(iamMatches(`data/${suffix}`, key)).toBe(false);
    });

    test("a catalog key is inside the grant", () => {
        expect(
            suffixes.some((s) =>
                iamMatches(`data/${s}`, "data/a1/.vams-catalog/tables/t/r/part-0.parquet")
            )
        ).toBe(true);
        expect(
            suffixes.some((s) => iamMatches(`data/${s}`, "data/a1/.vams-catalog/schema.json"))
        ).toBe(true);
    });
});
