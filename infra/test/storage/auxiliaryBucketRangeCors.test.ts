/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The asset auxiliary bucket allows the browser's streaming Range download (#2938, part of #1528).
 *
 * A prepared archive of the Processed Download Queue (Download as Zip) lives in the auxiliary bucket and
 * downloads through the transfer download queue with `Range` and `If-Match` requests, which read the
 * `ETag`, `Content-Range`, `Accept-Ranges` and `Content-Length` response headers. Without them exposed the
 * browser cannot read `Content-Range` and the stream fails. This test pins the rule in every shipped
 * template, with the same methods and origins it had (no new method, no wildcard exposed header).
 */

import { Resource, synthTemplate, TemplateName } from "../support/templateSynth";

const TEMPLATES: TemplateName[] = ["commercial", "govcloud", "eusovereign"];
const REQUIRED_EXPOSED = ["ETag", "Accept-Ranges", "Content-Range", "Content-Length"];

describe.each(TEMPLATES)("asset auxiliary bucket CORS: %s", (template) => {
    let rule: any;

    beforeAll(() => {
        const synth = synthTemplate(template);
        const buckets: Resource[] = synth
            .ofType("AWS::S3::Bucket")
            .filter(
                (b) =>
                    /StorageResourcesBuilder/.test(b.stack) &&
                    b.logicalId.startsWith("AssetAuxiliaryBucket")
            );
        expect(buckets).toHaveLength(1);
        const rules = buckets[0].properties.CorsConfiguration?.CorsRules ?? [];
        expect(rules).toHaveLength(1);
        rule = rules[0];
    });

    test("exposes the range response headers, Content-Range included", () => {
        expect(rule.ExposedHeaders).toEqual(expect.arrayContaining(REQUIRED_EXPOSED));
        expect(rule.ExposedHeaders).not.toContain("*");
    });

    test("allows Range and If-Match request headers, with the same methods as before", () => {
        const lower = (rule.AllowedHeaders ?? []).map((h: string) => h.toLowerCase());
        expect(lower.includes("*") || (lower.includes("range") && lower.includes("if-match"))).toBe(
            true
        );
        expect([...rule.AllowedMethods].sort()).toEqual(["GET", "HEAD", "POST", "PUT"]);
    });
});
