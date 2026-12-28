/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    coverageSentence,
    excludedSentences,
    holdingSentence,
    holdingTotal,
    readAssetsExcluded,
    tableOptionLabel,
} from "./assetCoverage";

describe("assetCoverage", () => {
    test("coverageSentence says N of M, or N alone when M is unknown or smaller", () => {
        expect(coverageSentence(2, 3)).toBe("2 of 3 assets queried.");
        expect(coverageSentence(1, 1)).toBe("1 of 1 asset queried.");
        expect(coverageSentence(1200, 3000)).toBe("1,200 of 3,000 assets queried.");
        expect(coverageSentence(2, undefined)).toBe("2 assets queried.");
        expect(coverageSentence(5, 3)).toBe("5 assets queried.");
        expect(coverageSentence(undefined, 3)).toBeUndefined();
    });

    test("readAssetsExcluded takes counts only and ignores junk", () => {
        expect(readAssetsExcluded(undefined)).toBeUndefined();
        expect(readAssetsExcluded("x")).toBeUndefined();
        expect(
            readAssetsExcluded({
                schemaMismatch: 2,
                noSuchTable: -1,
                outOfTimeRange: "4",
                id: "a9",
            })
        ).toEqual({
            schemaMismatch: 2,
            noSuchTable: 0,
            outOfTimeRange: 0,
            unsupportedSource: 0,
            truncated: 0,
            tableNotRegistered: 0,
        });
    });

    test("excludedSentences names a reason only when its count is above zero, never an asset", () => {
        expect(excludedSentences(undefined)).toEqual([]);
        expect(excludedSentences({ schemaMismatch: 0, noSuchTable: 0, outOfTimeRange: 0 })).toEqual(
            []
        );
        const text = excludedSentences({ schemaMismatch: 1, outOfTimeRange: 12, noSuchTable: 2 });
        // noSuchTable (an older API's count of assets that never held the table) is never said.
        expect(text).toHaveLength(2);
        expect(text[0]).toMatch(/^1 asset left out because a column type differs/);
        expect(text[1]).toMatch(/^12 assets left out because no file overlaps/);
    });

    test("holdingTotal prefers the API's total, then included plus left out, then the table count", () => {
        expect(holdingTotal(2, { schemaMismatch: 1 }, 9, 4)).toBe(9);
        expect(
            holdingTotal(2, { schemaMismatch: 1, truncated: 3, outOfTimeRange: 0 }, undefined, 4)
        ).toBe(6);
        expect(holdingTotal(undefined, undefined, undefined, 4)).toBe(4);
        expect(holdingTotal(undefined, undefined, undefined, undefined)).toBeUndefined();
    });

    test("unsupported and truncated reasons have their own sentence", () => {
        const text = excludedSentences({ unsupportedSource: 1, truncated: 2 });
        expect(text[0]).toMatch(/reads folders/);
        expect(text[1]).toMatch(/too many for one query/);
    });

    test("holdingSentence", () => {
        expect(holdingSentence(undefined)).toBeUndefined();
        expect(holdingSentence(1)).toBe("1 asset you may read holds this table.");
        expect(holdingSentence(7)).toBe("7 assets you may read hold this table.");
    });
});

describe("noSuchTable is the normal case, not a loss", () => {
    test("3 of 10,000 assets hold the table: nothing is said about the other 9,997", () => {
        expect(excludedSentences({ noSuchTable: 9997 })).toEqual([]);
        expect(excludedSentences({ noSuchTable: 9997, schemaMismatch: 1 }).join(" ")).not.toMatch(
            /not there any more|9,997/
        );
    });

    test("M leaves noSuchTable out", () => {
        expect(holdingTotal(3, { noSuchTable: 9997 }, undefined, undefined)).toBe(3);
        expect(
            holdingTotal(3, { noSuchTable: 9997, outOfTimeRange: 2 }, undefined, undefined)
        ).toBe(5);
    });
});

describe("the Q1 contract of the database schema route", () => {
    test("tableNotRegistered is said and counted; it replaces noSuchTable", () => {
        expect(excludedSentences({ tableNotRegistered: 2 })).toEqual([
            "2 assets left out because the table is not there any more.",
        ]);
        expect(readAssetsExcluded({ tableNotRegistered: 2 })!.tableNotRegistered).toBe(2);
        expect(holdingTotal(5, { tableNotRegistered: 2 }, undefined, undefined)).toBe(7);
    });

    test("the select label and the field hint say the count, at least when the API cut it", () => {
        expect(tableOptionLabel("imu", 42)).toBe("imu (42 assets)");
        expect(tableOptionLabel("imu", 1)).toBe("imu (1 asset)");
        expect(tableOptionLabel("imu", 42, true)).toBe("imu (at least 42 assets)");
        expect(tableOptionLabel("file_index", undefined)).toBe("file_index");
        expect(holdingSentence(1, true)).toBe("At least 1 asset you may read hold this table.");
        expect(holdingSentence(3, true)).toBe("At least 3 assets you may read hold this table.");
    });
});
