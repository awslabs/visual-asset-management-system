/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Tailwind class strings the Bucket Management surfaces share, beside the kit's own
 * (`features/orchestration/components/controlStyles.ts`). They follow the orchestration forms and
 * tables (PipelineForm fields, DataTable cells, StatusBadge pills, CollapsibleSection cards) so the
 * page reads as one site with the Pipelines, Workflows and Executions pages. Colours come from the
 * theme tokens (`tailwind.config.js`); the tone pills use the same palette pairs as `StatusBadge`
 * and `Callout`, which carry their own dark variants.
 */

import { BUCKET_CARD_LAYOUT_BELOW_PX, type BucketTone } from "../constants";

/** A text field or textarea of a form (the PipelineForm field look, with a visible focus ring). */
export const fieldInput =
    "orch-outline w-full px-3 py-2 text-sm border border-border-input rounded bg-surface-input " +
    "text-text-primary placeholder:text-text-secondary focus:outline-none focus:ring-2 " +
    "focus:ring-blue-500 disabled:opacity-50 aria-[invalid=true]:border-red-500";

/** A form field's label, description, constraint and error lines. */
export const fieldLabel = "block text-sm font-medium text-text-primary mb-1";
/** A label on one line with an information control after it (the line keeps `fieldLabel`'s margin). */
export const fieldLabelInline = "block text-sm font-medium text-text-primary";
export const fieldDescription = "text-sm text-text-secondary mt-1";
export const fieldError = "text-sm text-vams-error mt-1";

/** A checkbox or radio in a form. */
export const choiceInput =
    "mt-0.5 h-4 w-4 shrink-0 accent-blue-600 focus:outline-none focus:ring-2 focus:ring-blue-500";

/** A bordered card on the page (the CollapsibleSection and DataTable outline). */
export const card = "orch-outline rounded-lg border border-border-default bg-surface-container";

/** A card's header row and body. */
export const cardHeader =
    "orch-outline flex flex-wrap items-center justify-between gap-3 border-b border-border-default " +
    "bg-surface-secondary px-4 py-3";
export const cardBody = "space-y-4 p-4";

/** A section title inside a card or a step, and its one-line description. */
export const sectionTitle = "text-sm font-semibold text-text-primary";
export const sectionDescription = "mt-0.5 text-xs text-text-secondary";

/**
 * The count after the page title: the title's size, in the colour and normal weight of a Cloudscape
 * Header counter (the Databases page), whose token `--vams-text-counter` aliases in theme.css.
 */
export const titleCounter = "font-normal text-text-counter";

/** The page description under the title, and the small secondary lines of a cell. */
export const pageDescription = "text-sm text-text-secondary";
export const cellSecondary = "text-xs text-text-secondary";

/** Text that may hold a long name, a prefix or an ARN: it breaks anywhere rather than widening. */
export const breakAnywhere = "[overflow-wrap:anywhere]";

/** A monospace value (a prefix, a layout, an id). */
export const mono = "font-mono text-xs";

/** A code block of generated policy text. */
export const codeBlock =
    "orch-outline max-h-80 overflow-auto rounded-md border border-border-default bg-surface-secondary " +
    "p-3 font-mono text-xs leading-5 text-text-primary whitespace-pre-wrap [overflow-wrap:anywhere]";

/** A small secondary button (copy). Same colours as `btnSecondary`, one step smaller. */
export const btnSmall =
    "orch-outline inline-flex items-center justify-center gap-1.5 px-3 py-1 text-xs font-bold " +
    "rounded-lg border border-border-input bg-surface text-text-primary hover:bg-surface-hover " +
    "focus:outline-none focus:ring-2 focus:ring-blue-500";

/** A text button that reads as a link (Clear filters). */
export const linkButton =
    "px-2 py-1 text-sm text-blue-600 dark:text-blue-400 hover:underline focus:outline-none " +
    "focus:ring-2 focus:ring-blue-500 rounded";

/** The kebab trigger of a table row (the Executions row look). */
export const rowActionsTrigger =
    "bg-transparent border-0 px-2 py-1 rounded text-lg leading-none text-text-secondary " +
    "hover:text-gray-900 hover:bg-gray-100 dark:hover:text-gray-100 dark:hover:bg-gray-700 " +
    "cursor-pointer focus:outline-none focus:ring-2 focus:ring-blue-500";

/** A neutral chip (a row's settings). */
export const chip =
    "orch-outline inline-flex items-center rounded border border-border-default bg-surface-secondary " +
    "px-2 py-0.5 text-xs font-medium text-text-secondary whitespace-nowrap";

/** The pill of a status or a check result, by tone (the StatusBadge geometry and palette). */
export const tonePill =
    "inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-sm font-medium whitespace-nowrap";

export const TONE_CLASSES: Record<BucketTone, string> = {
    success: "bg-green-100 text-green-800 dark:bg-green-900/30 dark:text-green-300",
    pending: "bg-blue-50 text-blue-700 dark:bg-blue-900/20 dark:text-blue-300",
    running: "bg-blue-100 text-blue-800 dark:bg-blue-900/30 dark:text-blue-300",
    stopped: "bg-gray-100 text-gray-800 dark:bg-gray-800 dark:text-gray-200",
    warning: "bg-yellow-100 text-yellow-900 dark:bg-yellow-900/30 dark:text-yellow-200",
    error: "bg-red-100 text-red-800 dark:bg-red-900/30 dark:text-red-300",
    info: "bg-surface-secondary text-text-secondary",
};

/** The moving mark of a tone that is under way: a spinner (running) or a dot (pending). */
export const TONE_MARKS: Partial<Record<BucketTone, "spinner" | "dot">> = {
    running: "spinner",
    pending: "dot",
};

/** The symbol before a tone's label; hidden from assistive technology (the label says it). */
export const TONE_ICONS: Partial<Record<BucketTone, string>> = {
    success: "✓",
    error: "✕",
    warning: "!",
    stopped: "⊘",
};

/**
 * The filter row's classes at a content width: stacked (the search row, then the filters in two equal
 * halves) where the list shows cards, one row where it shows a table, and by the viewport (`sm`)
 * before the width is measured.
 */
export const filterRowClasses = (width: number | null) => {
    if (width === null) {
        return {
            row: "flex flex-wrap items-center justify-between gap-2",
            search: "flex w-full items-center gap-2 sm:w-auto sm:flex-wrap",
            searchInput: "min-w-0 flex-1 sm:w-64 sm:flex-none",
            filters:
                "grid w-full grid-cols-2 items-center gap-2 [&>select]:w-full sm:flex sm:w-auto sm:flex-wrap sm:justify-end sm:[&>select]:w-auto",
        };
    }
    if (width < BUCKET_CARD_LAYOUT_BELOW_PX) {
        return {
            row: "flex flex-col gap-2",
            search: "flex w-full items-center gap-2",
            searchInput: "min-w-0 flex-1",
            filters: "grid w-full grid-cols-2 items-center gap-2 [&>select]:w-full",
        };
    }
    return {
        row: "flex flex-wrap items-center justify-between gap-2",
        search: "flex items-center gap-2",
        searchInput: "w-64 flex-none",
        filters: "flex flex-wrap items-center justify-end gap-2 [&>select]:w-auto",
    };
};
