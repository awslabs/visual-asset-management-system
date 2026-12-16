/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import Synonyms from "../../../synonyms";
import type { NlpSearchWarning } from "../types";

/**
 * Natural-language warnings that only say a search window filled. The page states them itself (the
 * count's "+" and the line under the results), so they raise no Search notice; every other code is
 * rare and is shown in the Search notice above the results with the text nlpWarningText gives it.
 */
export const NLP_WINDOW_WARNING_CODES = new Set(["truncated:window", "segments:window_full"]);

/**
 * What the search page tells the user for each rare warning code. The API's `message` is written for
 * API and CLI callers, so the page shows this text instead. Each text is generic: none names a database,
 * a field or a number from the response, so it can't say whether a database the user named exists.
 */
const RARE_WARNING_TEXT: Record<string, () => string> = {
    "databases:none_accessible": () =>
        `You don't have access to any ${Synonyms.database} this search covers. Ask your administrator for access.`,
    // Sent only for a search that asked for no metadata, tag or location filter: a search that did
    // and could not have it applied fails with a 503 instead, shown as "Search failed".
    "opensearch:enrichment_failed": () =>
        "Some result details couldn't be loaded. The matches are still shown.",
    // Sent without OpenSearch when a hit's location could not be read from the metadata table (#1738)
    "location:unavailable": () => "Some locations couldn't be loaded. The matches are still shown.",
    "opensearch:fields_ignored": () =>
        "Some filters aren't available for natural-language search in this deployment and weren't applied.",
    "truncated:targets": () =>
        `Not every ${Synonyms.database} you can access was searched. Choose a ${Synonyms.database} in the filters to search it fully.`,
    // A keyword answer's: the time bound stopped the permission checks before the page was full.
    "truncated:time": () =>
        "The search ran out of time before every match on this page was checked, so it may show fewer results than match. Try again, or narrow the search.",
};

/** The warning an answer carries when none of the databases it covers is one the user can access. */
export const NO_ACCESSIBLE_DATABASE_CODE = "databases:none_accessible";

/**
 * The codes a keyword (`POST /search`) answer sends. `truncated:time`: the search's time bound stopped the
 * per-hit permission checks before the page was full, so the page lists fewer records than match and the
 * total is a minimum (#1590). A keyword answer shows only these in the Search notice.
 */
export const KEYWORD_WARNING_CODES = new Set(["truncated:time"]);

/** The Search notice lines of a keyword answer: each keyword warning's text, once each, in the API's order. */
export function keywordWarningTexts(warnings: NlpSearchWarning[] | null | undefined): string[] {
    const texts = (warnings ?? [])
        .filter((w) => KEYWORD_WARNING_CODES.has(w.code))
        .map(nlpWarningText)
        .filter((text) => text.length > 0);
    return Array.from(new Set(texts));
}

/**
 * True when a natural-language answer searched no database: its warnings carry
 * NO_ACCESSIBLE_DATABASE_CODE. The results area then says the search covered no database the user can
 * access, as the Search notice does, rather than reporting no matches and offering to clear filters.
 */
export function nlpSearchedNoDatabase(warnings: NlpSearchWarning[] | null | undefined): boolean {
    return (warnings ?? []).some((w) => w.code === NO_ACCESSIBLE_DATABASE_CODE);
}

/** The text the page shows for one warning; a code it does not know shows the API's message. */
export function nlpWarningText(warning: NlpSearchWarning): string {
    const text = RARE_WARNING_TEXT[warning.code];
    return text ? text() : (warning.message ?? "").trim();
}

/**
 * The lines of the Search notice above a natural-language answer: each rare warning's text, in the
 * order the API sent them, once each. Empty when there is nothing to show (no rare warning, or only
 * unknown codes without a message).
 */
export function rareNlpWarningTexts(warnings: NlpSearchWarning[] | null | undefined): string[] {
    const texts = (warnings ?? [])
        .filter((w) => !NLP_WINDOW_WARNING_CODES.has(w.code))
        .map(nlpWarningText)
        .filter((text) => text.length > 0);
    return Array.from(new Set(texts));
}

/**
 * The Search notice as one string, for the screen-reader announcement that follows the count: the
 * lines of rareNlpWarningTexts joined by spaces. Empty when there is no notice.
 */
export function rareNlpWarningText(warnings: NlpSearchWarning[] | null | undefined): string {
    return rareNlpWarningTexts(warnings).join(" ");
}
