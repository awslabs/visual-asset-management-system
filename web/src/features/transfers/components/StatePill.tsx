/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import type { TransferState } from "../../../transfers/types";

type Mark = "pulse" | "spinner" | "pause" | "dot" | "alert" | "check" | "cross" | "slash" | "clock";

interface PillStyle {
    tone: string;
    mark: Mark;
}

const BLUE = "bg-blue-100 text-blue-800 dark:bg-blue-900/30 dark:text-blue-300";
const YELLOW = "bg-yellow-100 text-yellow-800 dark:bg-yellow-900/30 dark:text-yellow-300";

/** Tone and mark per state; the colours are the ones of the orchestration `StatusBadge`. */
export const PILL_STYLES: Record<TransferState, PillStyle> = {
    queued: {
        tone: "bg-blue-50 text-blue-700 dark:bg-blue-900/20 dark:text-blue-300",
        mark: "pulse",
    },
    preparing: { tone: BLUE, mark: "spinner" },
    active: { tone: BLUE, mark: "spinner" },
    retrying: { tone: YELLOW, mark: "spinner" },
    paused: {
        tone: "bg-gray-100 text-gray-800 dark:bg-gray-800 dark:text-gray-200",
        mark: "pause",
    },
    offline: { tone: YELLOW, mark: "dot" },
    needsFiles: { tone: YELLOW, mark: "alert" },
    signInRequired: { tone: YELLOW, mark: "alert" },
    finalizing: { tone: BLUE, mark: "spinner" },
    succeeded: {
        tone: "bg-green-100 text-green-800 dark:bg-green-900/30 dark:text-green-300",
        mark: "check",
    },
    failed: { tone: "bg-red-100 text-red-800 dark:bg-red-900/30 dark:text-red-300", mark: "cross" },
    cancelled: {
        tone: "bg-orange-100 text-orange-800 dark:bg-orange-900/30 dark:text-orange-300",
        mark: "slash",
    },
    expired: {
        tone: "bg-red-100 text-red-800 dark:bg-red-900/30 dark:text-red-300",
        mark: "clock",
    },
};

const GLYPH: Partial<Record<Mark, string>> = {
    alert: "!",
    check: "✓",
    cross: "✕",
    slash: "⊘",
    clock: "⏱",
};

function MarkView({ mark }: { mark: Mark }) {
    if (mark === "spinner")
        return (
            <span
                aria-hidden="true"
                className="orch-outline inline-block h-3 w-3 rounded-full border-2 border-current border-r-transparent animate-spin motion-reduce:animate-none"
            />
        );
    if (mark === "pulse")
        return (
            <span
                aria-hidden="true"
                className="inline-block h-2 w-2 rounded-full bg-current animate-pulse motion-reduce:animate-none"
            />
        );
    if (mark === "dot")
        return <span aria-hidden="true" className="inline-block h-2 w-2 rounded-full bg-current" />;
    if (mark === "pause")
        return (
            <span aria-hidden="true" className="inline-flex gap-0.5">
                <span className="inline-block h-3 w-0.5 bg-current" />
                <span className="inline-block h-3 w-0.5 bg-current" />
            </span>
        );
    return <span aria-hidden="true">{GLYPH[mark]}</span>;
}

interface StatePillProps {
    state: TransferState;
    /** The state's label, from the transfers copy module. */
    label: string;
    /** The full sentence for the state, shown as the tooltip. */
    detail?: string;
    /** `sm` (12 px, rows of a list) or `md` (14 px, the orchestration `StatusBadge` size). */
    size?: "sm" | "md";
}

/** The state of a transfer as a pill: tint, mark and label, never colour alone. */
const StatePill: React.FC<StatePillProps> = ({ state, label, detail, size = "sm" }) => {
    const style = PILL_STYLES[state];
    return (
        <span
            data-testid="transfer-state-pill"
            title={detail}
            className={`inline-flex shrink-0 items-center whitespace-nowrap rounded-full font-medium ${
                size === "sm" ? "gap-1 px-2 py-0.5 text-xs" : "gap-1.5 px-2.5 py-1 text-sm"
            } ${style.tone}`}
        >
            <MarkView mark={style.mark} />
            <span>{label}</span>
        </span>
    );
};

export default StatePill;
