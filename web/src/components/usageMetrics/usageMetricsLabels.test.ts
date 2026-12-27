/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The usage views take their words from `common/constants/usageMetricsLabels` (#3103): a view that
 * writes its own English string again would drift from the one place a wording change is made.
 */

import { readFileSync } from "fs";
import { join } from "path";
import {
    USAGE_LABELS,
    USAGE_TEXT,
    favoriteCountSpoken,
    usageHiddenForArchived,
    usageSectionLabel,
    usageUnavailableForAsset,
} from "../../common/constants/usageMetricsLabels";
import Synonyms from "../../synonyms";

const VIEWS = [
    "AssetUsagePanel.tsx",
    "FileUsage.tsx",
    "FavoriteStarButton.tsx",
    "../list/list-definitions/DatabaseListDefinition.tsx",
];

describe("usage metrics labels", () => {
    it("builds the entity words from Synonyms", () => {
        expect(usageSectionLabel()).toBe(`${Synonyms.Asset} usage`);
        expect(usageUnavailableForAsset()).toContain(Synonyms.asset);
        expect(usageHiddenForArchived()).toContain(Synonyms.asset);
        expect(favoriteCountSpoken(1)).toBe("1 favorite");
        expect(favoriteCountSpoken(2)).toBe("2 favorites");
    });

    it("words the refusal toast like its neighbours ('<Noun> <verb> failed')", () => {
        expect(USAGE_TEXT.favoriteUpdateFailed).toMatch(/ failed$/);
    });

    it.each(VIEWS)("%s holds none of the label strings as string literals", (file) => {
        const source = readFileSync(join(__dirname, file), "utf8");
        const literals = [
            ...Object.values(USAGE_LABELS),
            USAGE_TEXT.loadingUsage,
            USAGE_TEXT.noneRecorded,
            USAGE_TEXT.favoriteUpdateFailed,
            USAGE_TEXT.favoriteCountNotAvailable,
        ];
        for (const text of literals) {
            expect(source).not.toContain(`"${text}"`);
        }
    });

    it.each(["AssetUsagePanel.tsx", "FileUsage.tsx", "FavoriteStarButton.tsx"])(
        "%s sets no inline layout style and no raw pixel gap",
        (file) => {
            const source = readFileSync(join(__dirname, file), "utf8");
            expect(source).not.toMatch(/style=\{\{/);
            expect(source).not.toMatch(/--vams-color-info/);
        }
    );
});
