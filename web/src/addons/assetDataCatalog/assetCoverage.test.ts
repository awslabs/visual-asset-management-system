/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    coverageSentence,
    excludedSentences,
    holdingSentence,
    readAssetsExcluded,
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
        ).toEqual({ schemaMismatch: 2, noSuchTable: 0, outOfTimeRange: 0 });
    });

    test("excludedSentences names a reason only when its count is above zero, never an asset", () => {
        expect(excludedSentences(undefined)).toEqual([]);
        expect(excludedSentences({ schemaMismatch: 0, noSuchTable: 0, outOfTimeRange: 0 })).toEqual(
            []
        );
        const text = excludedSentences({ schemaMismatch: 1, outOfTimeRange: 12, noSuchTable: 2 });
        expect(text).toHaveLength(3);
        expect(text[0]).toMatch(/^1 asset left out because a column type differs/);
        expect(text[1]).toMatch(/^12 assets left out because no file overlaps/);
    });

    test("holdingSentence", () => {
        expect(holdingSentence(undefined)).toBeUndefined();
        expect(holdingSentence(1)).toBe("1 asset you may read holds this table.");
        expect(holdingSentence(7)).toBe("7 assets you may read hold this table.");
    });
});
