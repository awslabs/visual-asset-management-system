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
/** The states of a transfer row: an upload's, plus a download's "interrupted" (#2938). */
export type PillState = TransferState | "interrupted" | "handedOff";

export const PILL_STYLES: Record<PillState, PillStyle> = {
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
    handedOff: {
        tone: "bg-sky-100 text-sky-800 dark:bg-sky-900/30 dark:text-sky-300",
        mark: "dot",
    },
    interrupted: {
        tone: "bg-orange-100 text-orange-800 dark:bg-orange-900/30 dark:text-orange-300",
        mark: "alert",
    },
    expired: {
        tone: "bg-red-100 text-red-800 dark:bg-red-900/30 dark:text-red-300",
        mark: "clock",
    },
};

/** One icon set for every pill: 12 px inline SVGs painted in the pill's own colour. */
const ICONS: Partial<Record<Mark, React.ReactNode>> = {
    pause: (
        <>
            <rect x="3" y="2" width="2.5" height="8" rx="0.8" />
            <rect x="6.5" y="2" width="2.5" height="8" rx="0.8" />
        </>
    ),
    alert: <path d="M5.2 2h1.6l-.3 5H5.5L5.2 2zM6 8.2a.9.9 0 1 1 0 1.8.9.9 0 0 1 0-1.8z" />,
    check: <path d="M2.2 6.3 3.3 5.2l1.7 1.7 3.7-3.7 1.1 1.1L5 9.1 2.2 6.3z" />,
    cross: <path d="M3 2.1 6 5l3-2.9L9.9 3 7 6l2.9 3L9 9.9 6 7 3 9.9 2.1 9 5 6 2.1 3 3 2.1z" />,
    slash: (
        <path d="M6 1.5a4.5 4.5 0 1 0 0 9 4.5 4.5 0 0 0 0-9zm-3 4.5a3 3 0 0 1 4.9-2.3L3.7 7.9A3 3 0 0 1 3 6zm3 3a3 3 0 0 1-1.9-.7l4.2-4.2A3 3 0 0 1 6 9z" />
    ),
    clock: (
        <path d="M6 1.5a4.5 4.5 0 1 0 0 9 4.5 4.5 0 0 0 0-9zm.6 2v2.4l1.7 1-.5.8-2.2-1.3V3.5h1z" />
    ),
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
    return (
        <svg
            width="12"
            height="12"
            viewBox="0 0 12 12"
            fill="currentColor"
            aria-hidden="true"
            focusable="false"
            data-mark={mark}
        >
            {ICONS[mark]}
        </svg>
    );
}

interface StatePillProps {
    state: PillState;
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
