/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";

export type ProgressTone = "active" | "success" | "error" | "paused";

interface ProgressBarProps {
    /** 0 to 100. Ignored when `indeterminate`. */
    value?: number;
    /** Work whose size is not known yet (preparing, finalizing). */
    indeterminate?: boolean;
    tone?: ProgressTone;
    /** The accessible name. */
    label: string;
    /** Spoken value text, for example "40 percent, 80 MB of 200 MB". */
    valueText?: string;
    /** `sm` is the 4 px bar of a row; `md` is the 8 px aggregate bar. */
    size?: "sm" | "md";
    className?: string;
}

const FILL: Record<ProgressTone, string> = {
    active: "bg-blue-600 dark:bg-blue-400",
    success: "bg-green-600 dark:bg-green-400",
    error: "bg-red-600 dark:bg-red-400",
    paused: "bg-gray-500 dark:bg-gray-400",
};

/**
 * The determinate, indeterminate and aggregate bar of the transfers surfaces: a 4 px (row) or 8 px (aggregate) track in the
 * orchestration module's colours. Motion is off under `prefers-reduced-motion`; the indeterminate bar
 * then shows a static full-width striped fill.
 */
const ProgressBar: React.FC<ProgressBarProps> = ({
    value = 0,
    indeterminate = false,
    tone = "active",
    label,
    valueText,
    size = "md",
    className = "",
}) => {
    const h = size === "sm" ? "h-1" : "h-2";
    const clamped = Math.max(0, Math.min(100, Math.round(value)));
    return (
        <div
            role="progressbar"
            aria-label={label}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={indeterminate ? undefined : clamped}
            aria-valuetext={indeterminate ? undefined : valueText}
            data-testid="transfer-progress"
            data-indeterminate={indeterminate ? "true" : undefined}
            className={`${h} w-full rounded-full bg-gray-200 dark:bg-gray-700 overflow-hidden relative ${className}`}
        >
            {indeterminate ? (
                <div
                    className={`${h} w-2/5 rounded-full ${FILL[tone]} animate-pulse motion-reduce:animate-none motion-reduce:w-full`}
                />
            ) : (
                <div
                    className={`${h} rounded-full ${FILL[tone]} transition-[width] duration-200 ease-out motion-reduce:transition-none`}
                    style={{ width: `${clamped}%` }}
                />
            )}
        </div>
    );
};

export default ProgressBar;
