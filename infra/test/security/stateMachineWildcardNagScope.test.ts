/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Nag waivers for Step Functions, Batch, logs and Lambda wildcards are anchored to a concrete
 * partition, account and Region: a literal `*` in any of those segments matches none of them.
 */

import * as fs from "fs";
import * as path from "path";

describe("shared grant suppression and Step Functions wildcards", () => {
    test("an account or Region segment of `*` is not matched by any widened pattern", () => {
        const sources = [
            "../../lib/nestedStacks/apiLambda/apiBuilder2-nestedStack.ts",
            "../../lib/helper/security.ts",
        ].map((p) => fs.readFileSync(path.resolve(__dirname, p), "utf-8"));
        // The shared task-token waiver of security.ts (`arn:.*:states:.*:\*`) also covers the
        // account-wide pipeline sub-state-machine grants and is not part of this tightening.
        const regexes = sources
            .flatMap((s) => [...s.matchAll(/regex:\s*"\/(\^Resource::arn:[^"]+)\/g"/g)])
            .map((m) => m[1])
            .filter((r) => r !== "^Resource::arn:.*:states:.*:\\\\*$")
            .map((r) => new RegExp(r.replace(/\\\\/g, "\\")));
        expect(regexes.length).toBeGreaterThan(5);
        const wildcardArns = [
            "Resource::arn:aws:states:*:*:*",
            "Resource::arn:aws:states:*:*:execution:*",
            "Resource::arn:aws:states:*:*:stateMachine:*",
            "Resource::arn:aws:batch:*:*:job/*",
            "Resource::arn:aws:logs:*:*:log-group:*vams*",
            "Resource::arn:aws:lambda:*:*:function:vams-*",
            "Resource::arn:*:states:us-east-1:123456789012:execution:*",
        ];
        for (const arn of wildcardArns) {
            expect([arn, regexes.filter((r) => r.test(arn)).length]).toEqual([arn, 0]);
        }
        // Control: the same patterns still match the real forms, including an unset account.
        expect(
            regexes.some((r) => r.test("Resource::arn:aws:batch:us-east-1:undefined:job/*"))
        ).toBe(true);
        expect(
            regexes.some((r) =>
                r.test("Resource::arn:aws:states:us-east-1:undefined:execution:vams-*")
            )
        ).toBe(true);
    });
});
