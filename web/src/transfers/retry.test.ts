/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    PartUploadError,
    RETRY_MAX_MS,
    RETRY_MIN_MS,
    classifyStatus,
    fullJitterDelay,
    isRetryable,
    stripQuery,
} from "./retry";

describe("fullJitterDelay", () => {
    it("stays between 1 and 30 seconds for every attempt", () => {
        for (let attempt = 1; attempt <= 40; attempt++) {
            for (const random of [0, 0.5, 0.999999]) {
                const delay = fullJitterDelay(attempt, () => random);
                expect(delay).toBeGreaterThanOrEqual(RETRY_MIN_MS);
                expect(delay).toBeLessThanOrEqual(RETRY_MAX_MS);
            }
        }
    });

    it("spreads retries: the ceiling doubles and the pick is uniform below it", () => {
        expect(fullJitterDelay(1, () => 0.999999)).toBeLessThanOrEqual(2000);
        expect(fullJitterDelay(3, () => 0.999999)).toBeGreaterThan(7000);
        expect(fullJitterDelay(10, () => 0.999999)).toBeGreaterThan(29000);
        expect(fullJitterDelay(10, () => 0)).toBe(RETRY_MIN_MS);
        expect(fullJitterDelay(10, () => 0.5)).not.toBe(fullJitterDelay(10, () => 0.25));
    });
});

describe("failure classification", () => {
    it.each([
        [403, "urlRefused"],
        [429, "throttle"],
        [500, "throttle"],
        [503, "throttle"],
        [400, "fatal"],
        [404, "fatal"],
    ])("HTTP %i is %s", (status, kind) => {
        expect(classifyStatus(status)).toBe(kind);
    });

    it("retries network, throttle and refused-URL failures only", () => {
        expect(isRetryable("network")).toBe(true);
        expect(isRetryable("throttle")).toBe(true);
        expect(isRetryable("urlRefused")).toBe(true);
        expect(isRetryable("fatal")).toBe(false);
        expect(isRetryable("aborted")).toBe(false);
    });

    it("keeps the URL out of the error text", () => {
        expect(new PartUploadError("fatal", 400).message).not.toMatch(/http|Amz/);
    });

    it("strips query strings from text", () => {
        expect(stripQuery("PUT https://b.s3.amazonaws.com/k?X-Amz-Signature=abc failed")).toBe(
            "PUT https://b.s3.amazonaws.com/k failed"
        );
    });
});
