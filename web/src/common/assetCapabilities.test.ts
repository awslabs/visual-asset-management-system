/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    normalizeAssetCapabilities,
    readAssetCapabilities,
    sameCapabilityIds,
    sortedCapabilityIds,
} from "./assetCapabilities";

const entry = {
    id: "probeCap",
    kind: "optIn" as const,
    label: "Probe",
    description: "A synthetic capability",
    filesConsidered: ["*.txt"],
    produces: ["a.json"],
    removalEffect: "Outputs stay.",
    available: true,
};

describe("normalizeAssetCapabilities", () => {
    test.each([
        undefined,
        null,
        "x",
        3,
        {},
        [{}],
        [null],
        [{ id: "a" }],
        [{ ...entry, kind: "x" }],
    ])("yields nothing for %p", (value) => {
        expect(normalizeAssetCapabilities(value)).toEqual([]);
    });

    test("a full entry round-trips", () => {
        expect(normalizeAssetCapabilities([entry])).toEqual([entry]);
    });

    test("available is true only when the API says so", () => {
        expect(normalizeAssetCapabilities([{ ...entry, available: "yes" }])[0].available).toBe(
            false
        );
        expect(normalizeAssetCapabilities([{ ...entry, available: undefined }])[0].available).toBe(
            false
        );
    });

    test("drops a malformed entry and keeps the good ones", () => {
        expect(normalizeAssetCapabilities([{}, entry])).toEqual([entry]);
    });
});

describe("readAssetCapabilities", () => {
    test("reads the registry of a runtime config", () => {
        expect(readAssetCapabilities({ assetCapabilities: [entry] })).toEqual([entry]);
    });
    test("reads nothing from a missing config", () => {
        expect(readAssetCapabilities(null)).toEqual([]);
        expect(readAssetCapabilities(undefined)).toEqual([]);
        expect(readAssetCapabilities({})).toEqual([]);
    });
});

describe("id lists", () => {
    test("sortedCapabilityIds copies, sorts and ignores non-strings", () => {
        const input = ["b", "a"];
        expect(sortedCapabilityIds(input)).toEqual(["a", "b"]);
        expect(input).toEqual(["b", "a"]);
        expect(sortedCapabilityIds(undefined)).toEqual([]);
        expect(sortedCapabilityIds(["a", 1, null])).toEqual(["a"]);
    });
    test("sameCapabilityIds ignores order and treats absent as empty", () => {
        expect(sameCapabilityIds(["a", "b"], ["b", "a"])).toBe(true);
        expect(sameCapabilityIds(undefined, [])).toBe(true);
        expect(sameCapabilityIds(["a"], [])).toBe(false);
    });
});
