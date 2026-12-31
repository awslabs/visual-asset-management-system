/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The asset bucket VAMS creates allows the browser's streaming Range download (#2938).
 *
 * The web app downloads with `Range` and `If-Match` request headers and reads the `ETag`,
 * `Content-Range`, `Accept-Ranges` and `Content-Length` response headers. S3 matches the request's
 * `Access-Control-Request-Headers` against `AllowedHeaders`, so the wildcard entry covers both
 * request headers. This test pins that rule (and GET and HEAD) in every shipped template, so a later
 * narrowing of the bucket's CORS rule cannot silently turn the resumable download off.
 * Imported buckets are not changed by VAMS; the web app detects a refusal with a probe request and
 * keeps the whole-file download.
 */

import { Resource, synthTemplate, TemplateName } from "../support/templateSynth";

const TEMPLATES: TemplateName[] = ["commercial", "govcloud", "eusovereign"];
const REQUIRED_EXPOSED = ["ETag", "Accept-Ranges", "Content-Range", "Content-Length"];

describe.each(TEMPLATES)("asset bucket CORS: %s", (template) => {
    let rule: any;

    beforeAll(() => {
        const synth = synthTemplate(template);
        const buckets: Resource[] = synth
            .ofType("AWS::S3::Bucket")
            .filter(
                (b) =>
                    /StorageResourcesBuilder/.test(b.stack) && b.logicalId.startsWith("AssetBucket")
            );
        expect(buckets).toHaveLength(1);
        const rules = buckets[0].properties.CorsConfiguration?.CorsRules ?? [];
        expect(rules).toHaveLength(1);
        rule = rules[0];
    });

    test("allows Range and If-Match request headers", () => {
        const allowed: string[] = rule.AllowedHeaders ?? [];
        const lower = allowed.map((h) => h.toLowerCase());
        expect(lower.includes("*") || (lower.includes("range") && lower.includes("if-match"))).toBe(
            true
        );
    });

    test("allows GET and HEAD", () => {
        expect(rule.AllowedMethods).toEqual(expect.arrayContaining(["GET", "HEAD"]));
    });

    test("exposes the range response headers", () => {
        expect(rule.ExposedHeaders).toEqual(expect.arrayContaining(REQUIRED_EXPOSED));
    });
});
