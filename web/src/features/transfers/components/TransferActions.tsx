/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";

export interface TransferAction {
    key: string;
    label: string;
    onClick: () => void;
    /** The accessible name when it must say more than the label ("Upload a.bin again"). */
    ariaLabel?: string;
    disabled?: boolean;
    /** Why the action is off. Shown as a tooltip and read as the button's description. */
    disabledReason?: string;
    /** `primary` is the one action the user most likely wants; `danger` cancels work. */
    tone?: "default" | "primary" | "danger";
}

const TONE: Record<NonNullable<TransferAction["tone"]>, string> = {
    default:
        "orch-outline border border-border-input bg-surface text-text-primary hover:bg-surface-hover",
    primary: "bg-blue-600 text-white hover:bg-blue-700",
    danger: "orch-outline border border-red-300 bg-surface text-red-700 hover:bg-red-50 dark:border-red-700 dark:text-red-300 dark:hover:bg-red-900/20",
};

const BUTTON =
    "inline-flex items-center justify-center px-3 py-1 text-sm font-bold rounded-lg " +
    "disabled:opacity-50 disabled:cursor-not-allowed " +
    "focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-500";

/** The actions of one transfer row: compact buttons in the orchestration module's button language. */
const TransferActions: React.FC<{ actions: TransferAction[]; className?: string }> = ({
    actions,
    className = "",
}) => {
    if (actions.length === 0) return null;
    return (
        <div className={`flex flex-wrap items-center gap-2 ${className}`}>
            {actions.map((action) => {
                const reasonId = action.disabledReason ? `${action.key}-reason` : undefined;
                return (
                    <span
                        key={action.key}
                        title={action.disabled ? action.disabledReason : undefined}
                    >
                        <button
                            type="button"
                            aria-label={action.ariaLabel}
                            aria-describedby={action.disabled ? reasonId : undefined}
                            disabled={action.disabled}
                            onClick={action.onClick}
                            className={`${BUTTON} ${TONE[action.tone ?? "default"]}`}
                        >
                            {action.label}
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
