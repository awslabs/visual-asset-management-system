/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * An external asset bucket registration's `baseAssetsPrefix` goes verbatim into IAM resource ARNs (the catalog
 * folder and schema-file grants, the bucket object grants). `getConfig()` (through
 * `validateExternalAssetBuckets()`) rejects a prefix with an IAM wildcard (`*`, `?`), a policy variable (`${`)
 * or a control character, naming `baseAssetsPrefix`, instead of leaving a wildcard to a cdk-nag IAM5 failure at
 * synth and letting a policy variable into the grant (#2530, P10a review round 3 L1). The ConfigBuilder carries
 * the same rule.
 */

import * as fs from "fs";
import * as path from "path";
import {
    ConfigPublicAssetS3Buckets,
    REGISTRATION_PREFIX_FORBIDDEN,
    validateExternalAssetBuckets,
} from "../../config/config";
import { makeDefaultConfig } from "../../../documentation/docusaurus-site/src/components/ConfigBuilder/defaults";
import { evaluateRules } from "../../../documentation/docusaurus-site/src/components/ConfigBuilder/validation";

const ARN = "arn:aws:s3:::my-bucket";

const entry = (baseAssetsPrefix: unknown): ConfigPublicAssetS3Buckets =>
    ({
        bucketArn: ARN,
        baseAssetsPrefix,
        defaultSyncDatabaseId: "db",
    } as unknown as ConfigPublicAssetS3Buckets);

const REJECTED: [string, unknown][] = [
    ["a wildcard folder", "assets/*/"],
    ["a trailing wildcard", "assets/team-a*/"],
    ["a single-character wildcard", "a?b/"],
    ["an IAM policy variable", "${aws:username}/"],
    ["a policy-variable escape", "team/${*}/"],
    ["a nested policy variable", "a/${aws:PrincipalTag/team}/"],
    ["a newline", "assets/\n/"],
    ["a tab", "assets\t/"],
    ["a DEL character", "assets\u007f/"],
    ["a number", 42],
    ["an object", { prefix: "a/" }],
];

const ACCEPTED: [string, unknown][] = [
    ["the bucket root", "/"],
    ["an empty prefix", ""],
    ["an unset prefix", undefined],
    ["a nested prefix", "assets/team-a/"],
    ["a leading slash", "/raw/2024/"],
    ["regex and URL characters", "data.v1+(x)=y@z/"],
    ["a space and non-ASCII", "my folder/ü/"],
    ["a dollar sign without a brace", "cost$/"],
    ["a closing brace alone", "a}b/"],
];

describe("getConfig() asset bucket registration prefix", () => {
    test.each(REJECTED)("rejects %s", (_label, prefix) => {
        expect(() => validateExternalAssetBuckets([entry(prefix)], "aws", "123456789012")).toThrow(
            `Configuration Error: external bucket ${ARN} baseAssetsPrefix ${String(
                JSON.stringify(prefix)
            )} is not valid.`
        );
    });

    test("names the rule in the error", () => {
        expect(() => validateExternalAssetBuckets([entry("a*/")], "aws", "123456789012")).toThrow(
            "It is used in IAM resource ARNs, so it may not contain '*', '?', '${' (an IAM policy variable) or a control character."
        );
    });

    test.each(ACCEPTED)("accepts %s", (_label, prefix) => {
        expect(() =>
            validateExternalAssetBuckets([entry(prefix)], "aws", "123456789012")
        ).not.toThrow();
    });
});

describe("ConfigBuilder mirrors the registration prefix rule", () => {
    const raised = (prefix: unknown): boolean => {
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        const cfg: any = makeDefaultConfig("commercial");
        cfg.app.assetBuckets.externalAssetBuckets = [entry(prefix)];
        return evaluateRules(cfg).some(
            (issue) => issue.id === "externalbucket-prefix-iam-characters"
        );
    };

    test("carries the same pattern as config.ts", () => {
        const source = fs.readFileSync(
            path.resolve(
                __dirname,
                "../../../documentation/docusaurus-site/src/components/ConfigBuilder/validation.ts"
            ),
            "utf-8"
        );
        expect(source).toContain(`/${REGISTRATION_PREFIX_FORBIDDEN.source}/`);
    });

    test.each(REJECTED.filter(([, prefix]) => typeof prefix === "string"))(
        "raises the rule for %s",
        (_label, prefix) => {
            expect(raised(prefix)).toBe(true);
        }
    );

    test.each(ACCEPTED)("does not raise it for %s", (_label, prefix) => {
        expect(raised(prefix)).toBe(false);
    });
});
