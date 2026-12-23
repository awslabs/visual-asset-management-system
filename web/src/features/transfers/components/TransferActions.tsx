/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";

export type TransferActionIcon =
    | "pause"
    | "resume"
    | "cancel"
    | "dismiss"
    | "files"
    | "folder"
    | "finish";

export interface TransferAction {
    key: string;
    /** The accessible name and the tooltip. */
    label: string;
    icon: TransferActionIcon;
    onClick: () => void;
    /** The accessible name when it must say more than the label. */
    ariaLabel?: string;
    disabled?: boolean;
    /** Why the action is off. Shown as the tooltip and read as the button's description. */
    disabledReason?: string;
    /** `primary` is the action the user is most likely to want: it keeps the accent colour. */
    tone?: "default" | "primary" | "danger";
}

const PATHS: Record<TransferActionIcon, React.ReactNode> = {
    pause: (
        <>
            <rect x="5.5" y="4" width="3" height="12" rx="1" />
            <rect x="11.5" y="4" width="3" height="12" rx="1" />
        </>
    ),
    resume: (
        <path d="M6 4.2v11.6a.8.8 0 0 0 1.2.7l9-5.8a.8.8 0 0 0 0-1.4l-9-5.8A.8.8 0 0 0 6 4.2z" />
    ),
    cancel: (
        <path d="M10 2a8 8 0 1 0 0 16 8 8 0 0 0 0-16zM7.2 6.1 10 8.9l2.8-2.8 1.1 1.1L11.1 10l2.8 2.8-1.1 1.1L10 11.1l-2.8 2.8-1.1-1.1L8.9 10 6.1 7.2z" />
    ),
    dismiss: (
        <path d="M5.3 4.2 10 8.9l4.7-4.7 1.1 1.1L11.1 10l4.7 4.7-1.1 1.1L10 11.1l-4.7 4.7-1.1-1.1L8.9 10 4.2 5.3z" />
    ),
    files: (
        <path d="M5 2h6l4 4v11a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V3a1 1 0 0 1 1-1zm5.5 1.5V7H14l-3.5-3.5zM9.2 9h1.6v2h2v1.6h-2v2H9.2v-2h-2V11h2V9z" />
    ),
    folder: (
        <path d="M2 5a1 1 0 0 1 1-1h4.2l1.6 1.8H17a1 1 0 0 1 1 1V15a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1V5z" />
    ),
    finish: (
        <path d="M10 2a8 8 0 1 0 0 16 8 8 0 0 0 0-16zm-1.2 11.2L5.6 10l1.1-1.1 2.1 2.1 4.5-4.5 1.1 1.1-5.6 5.6z" />
    ),
};

const TONE: Record<NonNullable<TransferAction["tone"]>, string> = {
    default:
        "text-text-secondary hover:bg-surface-hover hover:text-text-primary focus-visible:text-text-primary",
    primary:
        "text-blue-700 hover:bg-surface-hover dark:text-blue-300 hover:text-blue-800 dark:hover:text-blue-200",
    danger: "text-text-secondary hover:bg-red-50 hover:text-red-700 focus-visible:text-red-700 dark:hover:bg-red-900/20 dark:hover:text-red-300 dark:focus-visible:text-red-300",
};

const BUTTON =
    "inline-flex h-8 w-8 items-center justify-center rounded-md " +
    "disabled:opacity-50 disabled:cursor-not-allowed disabled:hover:bg-transparent " +
    "focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-500";

/**
 * The actions of one transfer row: quiet 32 px icon buttons, each with an accessible name and a
 * tooltip. A destructive action takes its colour only on hover and focus. A button that is off says why.
 */
const TransferActions: React.FC<{ actions: TransferAction[]; className?: string }> = ({
    actions,
    className = "",
}) => {
    if (actions.length === 0) return null;
    return (
        <div className={`flex shrink-0 items-center gap-0.5 ${className}`}>
            {actions.map((action) => {
                const reasonId = action.disabledReason ? `${action.key}-reason` : undefined;
                const tip =
                    action.disabled && action.disabledReason ? action.disabledReason : action.label;
                return (
                    <span key={action.key} className="inline-flex" title={tip}>
                        <button
                            type="button"
                            aria-label={action.ariaLabel ?? action.label}
                            aria-describedby={action.disabled ? reasonId : undefined}
                            disabled={action.disabled}
                            onClick={action.onClick}
                            data-action={action.key}
                            className={`${BUTTON} ${TONE[action.tone ?? "default"]}`}
                        >
                            <svg
                                width="20"
                                height="20"
                                viewBox="0 0 20 20"
                                fill="currentColor"
                                aria-hidden="true"
                                focusable="false"
                            >
                                {PATHS[action.icon]}
                            </svg>
                        </button>
                        {action.disabled && action.disabledReason && (
                            <span id={reasonId} className="sr-only">
                                {action.disabledReason}
                            </span>
                        )}
                    </span>
                );
            })}
        </div>
    );
};

export default TransferActions;
