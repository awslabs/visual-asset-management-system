/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { formatCompactNumber, formatFullNumber } from "./compactNumber";

describe("formatCompactNumber", () => {
    it.each([
        [0, "0"],
        [7, "7"],
        [999, "999"],
        [1000, "1k"],
        [1049, "1k"],
        [1050, "1.1k"],
        [5000, "5k"],
        [5500, "5.5k"],
        [999949, "999.9k"],
        [999950, "1M"],
        [999999, "1M"],
        [1000000, "1M"],
        [1250000, "1.3M"],
        [2500000, "2.5M"],
        [999949999, "999.9M"],
        [1000000000, "1B"],
        [7300000000, "7.3B"],
        [1000000000000, "1T"],
        [12340000000000, "12.3T"],
        [Number.MAX_SAFE_INTEGER, "9,007.2T"],
        [999949999999999000, "999,950T"],
    ])("shows %d as %s", (value, expected) => {
        expect(formatCompactNumber(value)).toBe(expected);
    });

    it("keeps the sign of a negative value", () => {
        expect(formatCompactNumber(-5500)).toBe("-5.5k");
        expect(formatCompactNumber(-12)).toBe("-12");
    });

    it("returns a value that is not a finite number as text", () => {
        expect(formatCompactNumber(Number.NaN)).toBe("NaN");
        expect(formatCompactNumber(Number.POSITIVE_INFINITY)).toBe("Infinity");
    });
});

describe("formatFullNumber", () => {
    it("groups the digits and never shortens", () => {
        expect(formatFullNumber(5500)).toBe((5500).toLocaleString());
        expect(formatFullNumber(Number.MAX_SAFE_INTEGER)).toBe(
            Number.MAX_SAFE_INTEGER.toLocaleString()
        );
        expect(formatFullNumber(Number.MAX_SAFE_INTEGER)).toMatch(/9.007.199.254.740.991/);
    });
});
