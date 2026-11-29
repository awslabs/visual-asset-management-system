/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Per-registration asset layouts (#1979): the BEHAVIOUR of the S3 asset buckets table populator and the
 * one permission it gains.
 *
 * The populator's real inline Python is extracted from the synthesized template and run with `python3`
 * against the fake boto3 of fixtures/populatorRegistrationHarness.py (its `layout` case set):
 *
 * - a row the deployment creates gets the configured layout, or `{databaseId}/{assetId}` when the entry
 *   sets none, and records whether the entry set it (`layoutExplicit`);
 * - a stored row keeps its layout; a row from an earlier version (no layout) is stamped `{assetId}`;
 * - a layout set in the configuration that differs from the stored one is kept out and reported in
 *   `LayoutWarnings`; a difference that only comes from the default is not reported;
 * - a new row that would take the default layout on a prefix holding any object version or delete
 *   marker fails the deployment before any row is written, and a prefix that cannot be listed fails it
 *   too, naming `s3:ListBucketVersions`;
 * - the role gains `s3:ListBucketVersions` on the registered bucket ARNs only, with `s3:prefix`
 *   conditions except for a bucket registered at its root.
 */

import * as cdk from "aws-cdk-lib";
import * as dynamodb from "aws-cdk-lib/aws-dynamodb";
import * as s3 from "aws-cdk-lib/aws-s3";
import { Template } from "aws-cdk-lib/assertions";
import { execFileSync } from "child_process";
import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import { createPopulateS3AssetBucketsTableCustomResource } from "../../lib/nestedStacks/storage/customResources/populateS3AssetBucketsTable";
import { s3AssetBucketRecords, addS3AssetBucket } from "../../lib/helper/s3AssetBuckets";
import { newTestApp } from "../support/testApp";

interface Row {
    bucketId: string;
    sortKey: string;
    assetLayout: string | null;
    layoutExplicit: boolean | null;
    autoCreateAssets: boolean | null;
    autoCreateDatabases: boolean | null;
}

interface CaseResult {
    ok: boolean;
    error: string | null;
    data: Record<string, string> | null;
    rows: Row[];
    calls: { op: string; bucketId?: string }[];
    listCalls: Record<string, unknown>[];
}

const buildStack = (registrations: Array<[string, string]>) => {
    s3AssetBucketRecords.length = 0;
    const app = newTestApp();
    const stack = new cdk.Stack(app, "TestStack", {
        env: { account: "111111111111", region: "us-east-1" },
    });
    const table = new dynamodb.Table(stack, "S3AssetBucketsStorageTable", {
        partitionKey: { name: "bucketId", type: dynamodb.AttributeType.STRING },
        sortKey: { name: "bucketName:baseAssetsPrefix", type: dynamodb.AttributeType.STRING },
    });
    const buckets = new Map<string, s3.IBucket>();
    registrations.forEach(([arn, prefix]) => {
        let bucket = buckets.get(arn);
        if (!bucket) {
            bucket = s3.Bucket.fromBucketArn(stack, `Bucket${buckets.size}`, arn);
            buckets.set(arn, bucket);
        }
        addS3AssetBucket(bucket, prefix, "default");
    });
    createPopulateS3AssetBucketsTableCustomResource(stack, "PopulateS3AssetBucketsTable", table);
    return Template.fromStack(stack);
};

const inlineSource = (template: Template): string => {
    const functions = template.findResources("AWS::Lambda::Function");
    const sources = Object.values(functions)
        .map((fn) => fn.Properties?.Code?.ZipFile)
        .filter((code: unknown): code is string => typeof code === "string");
    const populator = sources.filter((code) => code.includes("verify_transfer_acceleration"));
    expect(populator).toHaveLength(1);
    return populator[0];
};

interface StatementJson {
    Action: string | string[];
    Effect: string;
    Resource: unknown;
    Condition?: Record<string, Record<string, unknown>>;
}

const listStatements = (template: Template): StatementJson[] =>
    Object.values(template.findResources("AWS::IAM::Policy"))
        .flatMap((policy) => policy.Properties.PolicyDocument.Statement as StatementJson[])
        .filter((statement) =>
            JSON.stringify(statement.Action ?? "").includes("s3:ListBucketVersions")
        );

let results: Record<string, CaseResult>;

beforeAll(() => {
    const template = buildStack([["arn:aws:s3:::vams-x", "/"]]);
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "populator-layout-"));
    const sourcePath = path.join(dir, "populator_inline.py");
    fs.writeFileSync(sourcePath, inlineSource(template));
    const harness = path.join(__dirname, "fixtures", "populatorRegistrationHarness.py");
    results = JSON.parse(
        execFileSync("python3", [harness, sourcePath, "layout"], { encoding: "utf8" })
    );
    fs.rmSync(dir, { recursive: true, force: true });
});

const rowOf = (result: CaseResult, bucketId: string) =>
    result.rows.find((row) => row.bucketId === bucketId);
const writes = (result: CaseResult) => result.calls.filter((call) => call.op === "write");

describe("the layout of a registration row", () => {
    test("a new row on an empty prefix takes the default layout, recorded as not explicit", () => {
        const result = results.freshEmptyDefault;
        expect(result.ok).toBe(true);
        expect(result.rows).toHaveLength(1);
        expect(result.rows[0]).toMatchObject({
            assetLayout: "{databaseId}/{assetId}",
            layoutExplicit: false,
            autoCreateAssets: true,
            autoCreateDatabases: false,
        });
        expect(result.listCalls).toEqual([
            { Bucket: "b", MaxKeys: 1, Prefix: "team1/", ExpectedBucketOwner: "111111111111" },
        ]);
    });

    test("an explicit layout is written as set and skips the check", () => {
        for (const [name, layout] of [
            ["freshNonEmptyExplicitAssetId", "{assetId}"],
            ["freshNonEmptyExplicitDatabase", "{databaseId}/{assetId}"],
        ]) {
            const result = results[name];
            expect(result.ok).toBe(true);
            expect(result.rows[0]).toMatchObject({ assetLayout: layout, layoutExplicit: true });
            expect(result.listCalls).toEqual([]);
        }
    });

    test("rows from an earlier version are stamped {assetId}, with no list call and no warning", () => {
        const result = results.upgradeStampsAssetId;
        expect(result.ok).toBe(true);
        expect(rowOf(result, "id-a")).toMatchObject({ assetLayout: "{assetId}" });
        expect(rowOf(result, "id-c")).toMatchObject({ assetLayout: "{assetId}" });
        expect(rowOf(result, "id-a")?.layoutExplicit).toBeNull();
        expect(result.listCalls).toEqual([]);
        expect(result.data?.LayoutWarnings).toBe("none");
    });

    test("a new entry on an empty prefix of an upgraded deployment gets the default", () => {
        const result = results.upgradeNewEmpty;
        expect(result.ok).toBe(true);
        expect(rowOf(result, "id-a")).toMatchObject({ assetLayout: "{assetId}" });
        const added = result.rows.find((row) => row.sortKey === "b:team2/");
        expect(added).toMatchObject({
            assetLayout: "{databaseId}/{assetId}",
            layoutExplicit: false,
        });
        expect(result.listCalls).toEqual([
            { Bucket: "b", MaxKeys: 1, Prefix: "team2/", ExpectedBucketOwner: "111111111111" },
        ]);
    });

    test("a returning retired registration keeps its stored layout and is not listed", () => {
        const result = results.retiredReturnsKeepsLayout;
        expect(result.ok).toBe(true);
        expect(rowOf(result, "id-r")).toMatchObject({ assetLayout: "{assetId}" });
        expect(result.listCalls).toEqual([]);
    });

    test("an explicit layout that differs from the stored one is kept out and reported", () => {
        const result = results.explicitDifferentWarns;
        expect(result.ok).toBe(true);
        expect(rowOf(result, "id-a")).toMatchObject({ assetLayout: "{assetId}" });
        expect(result.data?.LayoutWarnings).toBe(
            "b prefix team1/: stored layout {assetId} kept, configured {databaseId}/{assetId}"
        );
        expect(results.explicitSameQuiet.data?.LayoutWarnings).toBe("none");
    });

    test("the direct-write settings follow the configuration on each deployment", () => {
        const result = results.autoCreateSettingsFollowConfig;
        expect(result.ok).toBe(true);
        expect(rowOf(result, "id-a")).toMatchObject({
            assetLayout: "{databaseId}/{assetId}",
            autoCreateAssets: false,
            autoCreateDatabases: true,
        });
    });
});

describe("the non-empty prefix check", () => {
    test("a new default-layout row on a prefix that holds objects fails the deployment, naming every one", () => {
        const result = results.freshNonEmptyRefused;
        expect(result.ok).toBe(false);
        expect(result.error).toContain(
            "Asset bucket registration b prefix team1/ already holds objects, and no assetLayout is set for it."
        );
        expect(result.error).toContain(
            "Asset bucket registration c prefix / already holds objects"
        );
        // The setting is the external entry's, in app.assetBuckets.externalAssetBuckets (D5).
        expect(result.error).toContain(
            'Set assetLayout to "{assetId}" or "{databaseId}/{assetId}" on this bucket\'s entry in app.assetBuckets.externalAssetBuckets and deploy again.'
        );
        expect(result.error).not.toContain("app.assetBuckets.assetLayout");
        expect(writes(result)).toEqual([]);
        expect(result.rows).toEqual([]);
        // A root registration lists the whole bucket.
        expect(result.listCalls).toContainEqual({
            Bucket: "c",
            MaxKeys: 1,
            ExpectedBucketOwner: "111111111111",
        });
    });

    test("a prefix that holds only delete markers or noncurrent versions is not empty", () => {
        const result = results.freshArchivedOnlyRefused;
        expect(result.ok).toBe(false);
        expect(result.error).toContain("already holds objects");
        expect(result.rows).toEqual([]);
    });

    test("an update that adds a non-empty entry is refused before any row is written", () => {
        const result = results.upgradeNewNonEmptyRefused;
        expect(result.ok).toBe(false);
        expect(result.error).toContain("b prefix team2/ already holds objects");
        expect(writes(result)).toEqual([]);
        expect(result.rows).toHaveLength(1);
        expect(rowOf(result, "id-a")).toMatchObject({ assetLayout: "{assetId}" });
    });

    test("the rollback after a refusal is not checked", () => {
        const result = results.upgradeRollbackAfterRefusal;
        expect(result.ok).toBe(true);
        expect(result.listCalls).toEqual([]);
    });

    test("a prefix that cannot be listed fails closed, naming s3:ListBucketVersions", () => {
        const result = results.listDeniedFailsClosed;
        expect(result.ok).toBe(false);
        expect(result.error).toContain(
            "Could not list asset bucket b prefix team1/ (AccessDenied)"
        );
        expect(result.error).toContain("Allow s3:ListBucketVersions on the bucket");
        expect(result.error).toContain(
            "or set assetLayout on this bucket's entry in app.assetBuckets.externalAssetBuckets, and deploy again."
        );
        expect(result.rows).toEqual([]);
    });

    test("the bucket the deployment creates names app.assetBuckets.assetLayout (D5)", () => {
        const refused = results.createdNonEmptyRefused;
        expect(refused.ok).toBe(false);
        expect(refused.error).toContain(
            "Asset bucket registration vams-created prefix / already holds objects, and no assetLayout is set for it."
        );
        expect(refused.error).toContain(
            'Set app.assetBuckets.assetLayout to "{assetId}" or "{databaseId}/{assetId}" and deploy again.'
        );
        expect(refused.error).not.toContain("externalAssetBuckets");
        const unreadable = results.createdListDeniedFailsClosed;
        expect(unreadable.ok).toBe(false);
        expect(unreadable.error).toContain(
            "Could not list asset bucket vams-created prefix / (AccessDenied)"
        );
        expect(unreadable.error).toContain(
            "or set app.assetBuckets.assetLayout, and deploy again."
        );
        expect(unreadable.error).not.toContain("externalAssetBuckets");
        expect(unreadable.error).not.toContain("bucketAccountId");
    });

    test("a bucket in another account is listed with that account as the expected owner", () => {
        const result = results.crossAccountOwner;
        expect(result.ok).toBe(true);
        expect(result.listCalls).toEqual([
            { Bucket: "b", MaxKeys: 1, Prefix: "team1/", ExpectedBucketOwner: "222222222222" },
        ]);
    });

    test("a Delete never lists", () => {
        expect(results.deleteNeverLists.listCalls).toEqual([]);
    });
});

describe("the s3:ListBucketVersions statement", () => {
    test("is limited to the registered bucket ARNs with an s3:prefix condition per bucket", () => {
        const statements = listStatements(
            buildStack([
                ["arn:aws:s3:::team-bucket", "team1/"],
                ["arn:aws:s3:::team-bucket", "/team2"],
                ["arn:aws:s3:::other-bucket", "data/"],
            ])
        );
        expect(statements).toEqual([
            {
                Action: "s3:ListBucketVersions",
                Effect: "Allow",
                Resource: "arn:aws:s3:::team-bucket",
                Condition: { StringEquals: { "s3:prefix": ["team1/", "team2/"] } },
            },
            {
                Action: "s3:ListBucketVersions",
                Effect: "Allow",
                Resource: "arn:aws:s3:::other-bucket",
                Condition: { StringEquals: { "s3:prefix": ["data/"] } },
            },
        ]);
    });

    test("has no condition for a bucket registered at its root, which lists the whole bucket", () => {
        const statements = listStatements(
            buildStack([
                ["arn:aws:s3:::vams-created", "/"],
                ["arn:aws:s3:::vams-created", "extra/"],
                ["arn:aws:s3:::other-bucket", "data/"],
            ])
        );
        expect(statements).toEqual([
            {
                Action: "s3:ListBucketVersions",
                Effect: "Allow",
                Resource: "arn:aws:s3:::vams-created",
            },
            {
                Action: "s3:ListBucketVersions",
                Effect: "Allow",
                Resource: "arn:aws:s3:::other-bucket",
                Condition: { StringEquals: { "s3:prefix": ["data/"] } },
            },
        ]);
    });
});
