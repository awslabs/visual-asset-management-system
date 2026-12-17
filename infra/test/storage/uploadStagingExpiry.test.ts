/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Staged uploads that were never finalized expire.
 *
 * An upload stages its files under `temp-uploads/` in the created asset bucket until it is
 * completed. A staged object whose completion failed or never came stays there, so the bucket's
 * lifecycle configuration removes it. The expiry outlives the 7 days an upload record is completable,
 * the bucket is versioned (the expiry writes a delete marker, so a noncurrent expiry and a delete
 * marker rule follow), and the prefix is the one the backend stages under.
 */

import * as fs from "fs";
import * as path from "path";
import * as Config from "../../config/config";
import { Resource, synthTemplate, TemplateName } from "../support/templateSynth";

const PREFIX = Config.UPLOAD_STAGING_PREFIX;
const BACKEND_PATTERNS = path.resolve(
    __dirname,
    "../../../backend/backend/common/s3PathPatterns.py"
);
const UPLOAD_RECORD_DAYS = 7;

const TEMPLATES: TemplateName[] = ["commercial", "govcloud", "eusovereign"];

function assetBucket(synth: ReturnType<typeof synthTemplate>): Resource {
    const buckets = synth
        .ofType("AWS::S3::Bucket")
        .filter(
            (b) => /StorageResourcesBuilder/.test(b.stack) && b.logicalId.startsWith("AssetBucket")
        );
    expect(buckets).toHaveLength(1);
    return buckets[0];
}

const rulesOf = (bucket: Resource): any[] => bucket.properties.LifecycleConfiguration?.Rules ?? [];

describe("upload staging expiry", () => {
    test("the prefix is the one the backend stages uploads under", () => {
        const source = fs.readFileSync(BACKEND_PATTERNS, "utf-8");
        expect(source).toContain(`TEMPORARY_UPLOAD_PREFIX = "${PREFIX}"`);
    });

    describe.each(TEMPLATES)("%s", (template) => {
        let bucket: Resource;

        beforeAll(() => {
            bucket = assetBucket(synthTemplate(template));
        });

        test("the bucket's own multipart abort rule is emitted (control)", () => {
            expect(
                rulesOf(bucket).some(
                    (rule: any) => rule.AbortIncompleteMultipartUpload?.DaysAfterInitiation === 7
                )
            ).toBe(true);
        });

        test("current staged objects expire well after the upload record does", () => {
            const expiry = rulesOf(bucket).filter(
                (rule: any) => rule.Prefix === PREFIX && rule.ExpirationInDays !== undefined
            );
            expect(expiry).toHaveLength(1);
            expect(expiry[0].Status).toBe("Enabled");
            expect(expiry[0].ExpirationInDays).toBeGreaterThanOrEqual(UPLOAD_RECORD_DAYS * 2);
            expect(expiry[0].NoncurrentVersionExpiration).toEqual({ NoncurrentDays: 1 });
        });

        test("expired delete markers under the prefix are removed", () => {
            const markers = rulesOf(bucket).filter(
                (rule: any) =>
                    rule.Prefix === PREFIX && rule.ExpiredObjectDeleteMarker !== undefined
            );
            expect(markers).toHaveLength(1);
            expect(markers[0].ExpiredObjectDeleteMarker).toBe(true);
        });

        test("no rule expires objects bucket-wide or under any other prefix on the asset bucket", () => {
            const expiring = rulesOf(bucket).filter(
                (rule: any) =>
                    rule.ExpirationInDays !== undefined ||
                    rule.NoncurrentVersionExpiration !== undefined ||
                    rule.ExpiredObjectDeleteMarker !== undefined
            );
            expect(expiring.length).toBeGreaterThan(0);
            expect(expiring.every((rule: any) => rule.Prefix === PREFIX)).toBe(true);
        });
    });
});
