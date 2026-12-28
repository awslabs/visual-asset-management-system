/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import ContextMenu, { ContextMenuItem } from "../../orchestration/components/ContextMenu";
import RowActionsButton from "../../orchestration/components/RowActionsButton";

/** The icon actions a row may show: its primary action and, for a finished row, Dismiss. */
export type TransferActionIcon = "pause" | "resume" | "dismiss" | "files" | "download" | "submit";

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
    dismiss: (
        <path d="M5.3 4.2 10 8.9l4.7-4.7 1.1 1.1L11.1 10l4.7 4.7-1.1 1.1L10 11.1l-4.7 4.7-1.1-1.1L8.9 10 4.2 5.3z" />
    ),
    download: (
        <path d="M9.2 3h1.6v7.1l2.3-2.3 1.1 1.1L10 13.3 5.8 8.9l1.1-1.1 2.3 2.3V3zM4 15h12v1.6H4V15z" />
    ),
    submit: <path d="M8.2 13.6 4.6 10l-1.1 1.1 4.7 4.7 9-9-1.1-1.1z" />,
    files: (
        <path d="M5 2h6l4 4v11a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V3a1 1 0 0 1 1-1zm5.5 1.5V7H14l-3.5-3.5zM9.2 9h1.6v2h2v1.6h-2v2H9.2v-2h-2V11h2V9z" />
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
 * The actions of one transfer row: at most two quiet 32 px icon buttons (the state's primary action and,
 * for a finished row, Dismiss), then an overflow menu (the orchestration kebab) for everything else.
 * Each button has an accessible name and a tooltip; a button that is off says why. Cancel lives in the
 * menu, in the destructive style.
 */
const TransferActions: React.FC<{
    actions: TransferAction[];
    /** Everything else a row can do, with Cancel last and in the destructive style. */
    menu?: ContextMenuItem[];
    /** The overflow button's accessible name: "More actions for <name>". */
    menuLabel?: string;
    className?: string;
}> = ({ actions, menu = [], menuLabel = "More actions", className = "" }) => {
    if (actions.length === 0 && menu.length === 0) return null;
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
            {menu.length > 0 && (
                <ContextMenu
                    items={menu}
                    trigger={
                        <RowActionsButton
                            orientation="horizontal"
                            aria-label={menuLabel}
                            title={menuLabel}
                            data-action="more"
                            className={`${BUTTON} text-base ${TONE.default}`}
                        />
                    }
                />
            )}
        </div>
    );
};

export default TransferActions;
