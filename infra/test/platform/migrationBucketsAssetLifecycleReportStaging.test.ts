/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The `stagingPrefixAsset` finding of the v2.6 to v2.7 migration's `bucketsAndAssetLifecycleReport` step.
 *
 * Releases before 2.6.8 accepted the asset ID `temp-uploads` and a `bucketExistingKey` under `temp-uploads/`, so
 * such an asset's files can sit under the upload staging folder of the bucket the deployment created. From 2.8.0
 * a lifecycle rule on that bucket expires every object and version under `temp-uploads/`. The finding lists
 * exactly the asset rows (live and archived) whose files that rule reaches, so they can be moved before the
 * upgrade, and the step only reads. The real module runs against fake tables, S3, Lambda and CloudFormation
 * (fixtures/bucketsAssetLifecycleReportStagingHarness.py, standard library only).
 */

import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import { spawnSync } from "child_process";

const REPO_ROOT = path.join(__dirname, "..", "..", "..");
const UPGRADE_DIR = path.join(REPO_ROOT, "infra/deploymentDataMigration/v2.6_to_v2.7/upgrade");
const HARNESS = path.join(__dirname, "fixtures", "bucketsAssetLifecycleReportStagingHarness.py");

interface Line {
    kind: string;
    [field: string]: unknown;
}
interface Run {
    counts: Record<string, number>;
    errors: number;
    lines: Line[];
    exit: number;
    summary: string[];
    calls: string[];
    messages: string[];
}
let results: {
    found: Run;
    repeat: Run;
    lookupFails: Run;
    noClient: Run;
    databaseLayout: Run;
    clean: Run;
    unregisteredOnly: Run;
    noCreatedBucket: Run;
    predicate: Record<string, boolean>;
};

beforeAll(() => {
    const scratch = fs.mkdtempSync(path.join(os.tmpdir(), "lifecycle-report-staging-"));
    const run = spawnSync("python3", [HARNESS, UPGRADE_DIR, scratch], { encoding: "utf8" });
    fs.rmSync(scratch, { recursive: true, force: true });
    if (run.status !== 0) {
        throw new Error(`harness failed: ${run.stderr}`);
    }
    results = JSON.parse(run.stdout);
});

const staged = (run: Run) => run.lines.filter((l) => l.kind === "stagingPrefixAsset");
const ids = (run: Run) => staged(run).map((l) => `${l.databaseId}/${l.assetId}`);
const CREATED_BUCKET_IDS = [
    "db1/'temp-uploads'",
    "db1/'legacy-x'",
    "db1#deleted/'gone'",
    "db1/'lead'",
    "db1/'lead2'",
    "db2/'temp-uploads'",
    "db2#deleted/'temp-uploads'",
];
const UNREGISTERED_IDS = ["db3/'lost'", "db4/'temp-uploads'"];

describe("bucketsAndAssetLifecycleReport stagingPrefixAsset", () => {
    test("lists every asset in the created bucket whose files sit under temp-uploads/, live or archived", () => {
        expect(ids(results.found)).toEqual([...CREATED_BUCKET_IDS, ...UNREGISTERED_IDS]);
        expect(results.found.counts.stagingPrefixAsset).toBe(9);
        for (const line of staged(results.found).slice(0, CREATED_BUCKET_IDS.length)) {
            expect(line).toMatchObject({
                bucketId: "id-created",
                bucketName: "vams-assets",
                createdBucket: true,
            });
        }
    });

    test("lists a row whose bucketId has no registration, with bucketName and createdBucket null", () => {
        // It may be in the created bucket (an asset the v2.1 to v2.2 migration left without a bucketId)
        const byId = Object.fromEntries(
            staged(results.found).map((l) => [`${l.databaseId}/${l.assetId}`, l])
        );
        expect(byId["db3/'lost'"]).toEqual({
            kind: "stagingPrefixAsset",
            databaseId: "db3",
            assetId: "'lost'",
            bucketId: "id-missing",
            bucketName: null,
            createdBucket: null,
            location: "temp-uploads/lost/",
            storedLocation: true,
            archived: false,
        });
        // No bucketId and no stored location: the folder {assetId}/ at the bucket root
        expect(byId["db4/'temp-uploads'"]).toMatchObject({
            bucketId: "",
            bucketName: null,
            createdBucket: null,
            location: "temp-uploads/",
            storedLocation: false,
        });
        for (const id of ["db4/'elsewhere'", "db4/'no-location'"]) {
            expect(ids(results.found)).not.toContain(id);
        }
        // Rows with no registration need no CloudFormation read
        expect(ids(results.unregisteredOnly)).toEqual(["db3/'lost'"]);
        expect(
            results.unregisteredOnly.calls.filter((c) => c.startsWith("cloudformation"))
        ).toEqual([]);
        expect(results.unregisteredOnly.exit).toBe(2);
    });

    test("reports the key as Amazon S3 holds it, and marks archived rows and derived locations", () => {
        const byId = Object.fromEntries(
            staged(results.found).map((l) => [`${l.databaseId}/${l.assetId}`, l])
        );
        expect(byId["db1/'temp-uploads'"]).toMatchObject({
            location: "temp-uploads",
            storedLocation: true,
        });
        expect(byId["db1/'legacy-x'"]).toMatchObject({
            location: "temp-uploads/x/",
            archived: false,
        });
        expect(byId["db1#deleted/'gone'"]).toMatchObject({
            location: "temp-uploads/gone/",
            archived: true,
        });
        // A stored location with leading slashes names the same key: VAMS reads it without them
        expect(byId["db1/'lead'"]).toMatchObject({ location: "temp-uploads/lead/" });
        expect(byId["db1/'lead2'"]).toMatchObject({ location: "temp-uploads/lead2/" });
        // A row with no stored location is at the folder the registration's layout derives for it
        expect(byId["db2/'temp-uploads'"]).toMatchObject({
            location: "temp-uploads/",
            storedLocation: false,
        });
        expect(byId["db2#deleted/'temp-uploads'"]).toMatchObject({
            location: "temp-uploads/",
            storedLocation: false,
            archived: true,
        });
    });

    test("does not list a location the rule does not reach", () => {
        const listed = ids(results.found);
        // Another first folder, another case (Amazon S3 keys are case-sensitive), deeper in the path, a file
        // next to the folder, an asset ID in another case, a normal asset
        for (const id of ["x1", "x2", "x3", "x4", "Temp-Uploads", "plain"]) {
            expect(listed).not.toContain(`db1/'${id}'`);
        }
        expect(results.predicate).toEqual({
            "temp-uploads": true,
            "temp-uploads/": true,
            "temp-uploads/x": true,
            "/temp-uploads/x": true,
            "temp-uploadsX": false,
            "temp-uploads.glb": false,
            "Temp-Uploads/x": false,
            "TEMP-UPLOADS/x": false,
            "a/temp-uploads/x": false,
            "": false,
            "/": false,
            " temp-uploads/x": false,
            "temp-uploads\\x": false,
        });
    });

    test("does not list an asset in an external bucket or in the auxiliary bucket", () => {
        const buckets = staged(results.found).map((l) => l.bucketName);
        expect(buckets).not.toContain("ext-bucket");
        expect(buckets).not.toContain("vams-aux");
    });

    test("derives a {databaseId}/{assetId} row's folder under its database, and still lists a stored location", () => {
        expect(ids(results.databaseLayout)).toEqual(["db1/'onboarded'"]);
    });

    test("finds the created bucket by its AssetBucket logical id in the stack of the bucket registrations table", () => {
        expect(results.found.calls).toEqual(
            expect.arrayContaining([
                "cloudformation.describe_stack_resources",
                "cloudformation.list_stack_resources",
            ])
        );
        expect(results.found.errors).toBe(0);
        expect(results.found.summary.join("\n")).toContain(
            "move their files out before deploying 2.8.0"
        );
    });

    test("exits 2 when it lists such an asset and no read failed, 1 when a read failed, 0 when it lists none", () => {
        expect(results.found.exit).toBe(2);
        expect(results.databaseLayout.exit).toBe(2);
        expect(results.found.summary.join("\n")).toContain(
            "The step exits 2 when it lists such an asset and no read failed (exit 1 means a read failed)."
        );
        // A failed read wins over the listing
        expect(results.lookupFails.exit).toBe(1);
        expect(results.lookupFails.counts.stagingPrefixAsset).toBeGreaterThan(0);
        // Nothing under temp-uploads/: no listing, no warning, no CloudFormation read
        expect(results.clean.exit).toBe(0);
        expect(results.clean.errors).toBe(0);
        expect(staged(results.clean)).toEqual([]);
        expect(results.clean.summary.join("\n")).not.toContain("WARNING");
        expect(results.clean.calls.filter((c) => c.startsWith("cloudformation"))).toEqual([]);
    });

    test("says which buckets it found when the stack has no AssetBucket bucket", () => {
        const run = results.noCreatedBucket;
        expect(run.calls).toEqual(
            expect.arrayContaining([
                "cloudformation.describe_stack_resources",
                "cloudformation.list_stack_resources",
            ])
        );
        expect(run.errors).toBe(0);
        expect(run.exit).toBe(0);
        expect(staged(run)).toEqual([]);
        expect(run.messages).toEqual([
            "Info: the AWS CloudFormation stack that holds b has no bucket with an AssetBucket logical id, so " +
                "no registered asset is listed as in the bucket the deployment created. Buckets in that stack: " +
                "AccessLogsBucket83982689 (vams-logs), AssetAuxiliaryBucket81B76230 (vams-aux), " +
                "AssetsBucketA1B2C3D4 (vams-assets).",
        ]);
        // The info line is not printed when the created bucket is found
        expect(results.found.messages).toEqual([]);
    });

    test("when the created bucket cannot be found, lists every such asset with createdBucket null and fails", () => {
        for (const run of [results.lookupFails, results.noClient]) {
            expect(run.errors).toBe(1);
            expect(run.exit).toBe(1);
            expect(run.lines.find((l) => l.kind === "error")?.message).toContain(
                "Could not find the asset bucket the deployment created"
            );
            expect(ids(run)).toEqual([
                ...CREATED_BUCKET_IDS,
                "db3/'ext-a'",
                "db3/'temp-uploads'",
                "db3/'aux-a'",
                ...UNREGISTERED_IDS,
            ]);
            for (const line of staged(run)) {
                expect(line.createdBucket).toBeNull();
            }
        }
    });

    test("only reads, and a repeat gives the same report", () => {
        const reads = [
            "cloudformation.describe_stack_resources",
            "cloudformation.list_stack_resources",
            "dynamodb.scan",
            "lambda.get_function",
            "s3.head_object",
            "s3.list_objects_v2",
        ];
        for (const run of [
            results.found,
            results.lookupFails,
            results.noClient,
            results.databaseLayout,
            results.clean,
            results.unregisteredOnly,
            results.noCreatedBucket,
        ]) {
            expect(run.calls.length).toBeGreaterThan(0); // control: the fakes log what the step reads
            expect(run.calls.filter((call) => !reads.includes(call))).toEqual([]);
        }
        expect(results.repeat.lines).toEqual(results.found.lines);
    });
});
