/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * `presignedUrlNetworkRestrictions.allowedIpRanges` entries that `aws:SourceIp` never matches
 * (#3054): private, loopback and link-local ranges, IPv4 and IPv6. `validatePresignedUrlRestrictions`
 * warns about each and refuses a list of nothing else, and the ConfigBuilder mirrors both
 * (its classifier is a transcription, compared here entry by entry).
 */

import {
    ConfigPresignedUrlNetworkRestrictions,
    noEffectIpRangeClass,
    validatePresignedUrlRestrictions,
} from "../../config/config";
import { noEffectIpRangeClass as builderNoEffectIpRangeClass } from "../../../documentation/docusaurus-site/src/components/ConfigBuilder/fields/presignedUrlFormats";
import { evaluateRules } from "../../../documentation/docusaurus-site/src/components/ConfigBuilder/validation";

const restrictions = (allowedIpRanges: string[]): ConfigPresignedUrlNetworkRestrictions => ({
    allowedIpRanges,
    allowedVpceIds: [],
});

const CONTEXT = "app.assetBuckets.presignedUrlNetworkRestrictions";

const CASES: Array<[string, string | undefined]> = [
    // IPv4 private (RFC 1918)
    ["10.0.0.0/8", "private"],
    ["10.20.30.0/24", "private"],
    ["172.16.0.0/12", "private"],
    ["172.31.255.255/32", "private"],
    ["192.168.0.0/16", "private"],
    ["192.168.1.0/24", "private"],
    // IPv4 loopback and link-local
    ["127.0.0.0/8", "loopback"],
    ["127.0.0.1/32", "loopback"],
    ["169.254.0.0/16", "link-local"],
    ["169.254.169.254/32", "link-local"],
    // IPv6 unique local (fc00::/7), link-local and loopback
    ["fc00::/7", "private"],
    ["fd12:3456:789a::/48", "private"],
    ["FD00::1/128", "private"],
    ["fe80::/10", "link-local"],
    ["fe80::1/64", "link-local"],
    ["::1/128", "loopback"],
    ["0:0:0:0:0:0:0:1/128", "loopback"],
    // public ranges and ranges only partly inside a block
    ["203.0.113.0/24", undefined],
    ["0.0.0.0/0", undefined],
    ["8.0.0.0/7", undefined], // covers 8.0.0.0-9.255.255.255, not 10/8
    ["10.0.0.0/7", undefined], // also covers 11.0.0.0/8
    ["172.32.0.0/16", undefined],
    ["172.15.0.0/16", undefined],
    ["192.169.0.0/16", undefined],
    ["169.255.0.0/16", undefined],
    ["2001:db8::/32", undefined],
    ["fc00::/6", undefined], // also covers f800::/7
    ["fec0::/10", undefined],
    ["::/0", undefined],
    ["::1/127", undefined], // also covers ::
    ["::2/128", undefined],
    // not a CIDR
    ["10.0.0.1", undefined],
    ["not-a-cidr/24", undefined],
];

describe("noEffectIpRangeClass", () => {
    test.each(CASES)("%s -> %s", (entry, expected) => {
        expect(noEffectIpRangeClass(entry)).toBe(expected);
    });

    test.each(CASES)("the ConfigBuilder copy classifies %s the same", (entry) => {
        expect(builderNoEffectIpRangeClass(entry)).toBe(noEffectIpRangeClass(entry));
    });
});

describe("validatePresignedUrlRestrictions with ranges aws:SourceIp never matches", () => {
    let warn: jest.SpyInstance;

    beforeEach(() => {
        warn = jest.spyOn(console, "warn").mockImplementation(() => undefined);
    });

    afterEach(() => {
        warn.mockRestore();
    });

    const warnings = () => warn.mock.calls.map((call) => String(call[0]));

    test("warns once for each private, loopback or link-local entry in a mixed list", () => {
        expect(() =>
            validatePresignedUrlRestrictions(
                restrictions([
                    "203.0.113.0/24",
                    "10.0.0.0/8",
                    "127.0.0.1/32",
                    "169.254.0.0/16",
                    "fd00::/8",
                    "fe80::/10",
                    "2001:db8::/32",
                ]),
                CONTEXT
            )
        ).not.toThrow();
        expect(warnings()).toEqual([
            expect.stringMatching(/'10\.0\.0\.0\/8' is a private range and has no effect/),
            expect.stringMatching(/'127\.0\.0\.1\/32' is a loopback range/),
            expect.stringMatching(/'169\.254\.0\.0\/16' is a link-local range/),
            expect.stringMatching(/'fd00::\/8' is a private range/),
            expect.stringMatching(/'fe80::\/10' is a link-local range/),
        ]);
        for (const message of warnings()) {
            expect(message).toMatch(
                /^Configuration Warning: app\.assetBuckets\.presignedUrlNetworkRestrictions/
            );
            expect(message).toMatch(/allowedVpceIds/);
        }
    });

    test.each([
        [["10.0.0.0/8"]],
        [["192.168.0.0/16", "172.16.0.0/12"]],
        [["fc00::/7"]],
        [["::1/128", "127.0.0.0/8"]],
        [["169.254.0.0/16", "fe80::/10"]],
    ])("refuses %j: every entry is such a range", (ranges) => {
        expect(() => validatePresignedUrlRestrictions(restrictions(ranges), CONTEXT)).toThrow(
            /Configuration Error: .*allowedIpRanges lists only private, loopback or link-local ranges.*deny every presigned URL.*allowedVpceIds/
        );
    });

    test("leaves a list of public ranges alone", () => {
        expect(() =>
            validatePresignedUrlRestrictions(
                restrictions(["203.0.113.0/24", "198.51.100.7/32", "2001:db8::/32"]),
                CONTEXT
            )
        ).not.toThrow();
        expect(warn).not.toHaveBeenCalled();
    });

    test("still reports a malformed entry before classifying the list", () => {
        expect(() =>
            validatePresignedUrlRestrictions(restrictions(["10.0.0.0/8", "10.0.0.1"]), CONTEXT)
        ).toThrow(/'10\.0\.0\.1' is not a valid IPv4/);
    });
});

describe("ConfigBuilder rules for ranges aws:SourceIp never matches", () => {
    const ids = (ranges: string[]) =>
        evaluateRules({
            app: {
                assetBuckets: {
                    presignedUrlNetworkRestrictions: {
                        allowedIpRanges: ranges,
                        allowedVpceIds: [],
                    },
                },
            },
        } as any)
            .map((rule) => rule.id)
            .filter((id) => id.startsWith("presigned-restrictions-ip-range-no-effect"));

    test("an all-private list is an error, as config.ts refuses it", () => {
        expect(ids(["10.0.0.0/8", "fe80::/10"])).toEqual([
            "presigned-restrictions-ip-range-no-effect-only",
        ]);
    });

    test("a mixed list is a warning, as config.ts warns", () => {
        expect(ids(["203.0.113.0/24", "192.168.0.0/16"])).toEqual([
            "presigned-restrictions-ip-range-no-effect-warn",
        ]);
    });

    test("public ranges and an empty list raise neither", () => {
        expect(ids(["203.0.113.0/24"])).toEqual([]);
        expect(ids([])).toEqual([]);
    });
});
