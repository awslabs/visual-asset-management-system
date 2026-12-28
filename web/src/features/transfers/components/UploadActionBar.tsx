/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";

const SECONDARY =
    "orch-outline rounded-lg border border-border-input bg-surface-container px-4 py-1.5 text-sm font-bold text-text-primary hover:bg-surface-hover focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-500";
const PRIMARY =
    "rounded-lg bg-blue-600 px-4 py-1.5 text-sm font-bold text-white hover:bg-blue-700 disabled:cursor-not-allowed disabled:opacity-50 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-500 focus-visible:ring-offset-2";

/**
 * The action row of an upload form, above its file list (#1528, owner UAT): the selection's count and size
 * on the left, Cancel and the main action on the right. It sits above the list, so the action never moves
 * down as files are added. It does not stick on scroll: the app's root style (`overflow-x: hidden` on html
 * and body in styles/index.scss) makes body a scroll container that never scrolls, so `position: sticky`
 * has no effect below it. A disabled main action says why.
 */
const UploadActionBar: React.FC<{
    summary: string;
    cancelLabel?: string;
    onCancel: () => void;
    primaryLabel: string;
    onPrimary: () => void;
    primaryDisabled?: boolean;
    blockedReason?: string;
}> = ({
    summary,
    cancelLabel = "Cancel",
    onCancel,
    primaryLabel,
    onPrimary,
    primaryDisabled = false,
    blockedReason,
}) => {
    const reasonId = "upload-action-bar-reason";
    return (
        <div className="orchestration-root">
            <div
                className="orch-outline flex flex-wrap items-center gap-x-4 gap-y-2 rounded-lg border border-border-default bg-surface-container px-4 py-2 shadow-sm"
                data-testid="upload-action-bar"
            >
                <span
                    className="text-sm font-semibold text-text-primary"
                    aria-live="polite"
                    data-testid="upload-action-summary"
                >
                    {summary}
                </span>
                {primaryDisabled && blockedReason && (
                    <span id={reasonId} className="text-xs text-vams-error">
                        {blockedReason}
                    </span>
                )}
                <div className="ml-auto flex items-center gap-2">
                    <button type="button" className={SECONDARY} onClick={onCancel}>
                        {cancelLabel}
                    </button>
                    <button
                        type="button"
                        className={PRIMARY}
                        onClick={onPrimary}
                        disabled={primaryDisabled}
                        aria-describedby={primaryDisabled && blockedReason ? reasonId : undefined}
                    >
                        {primaryLabel}
                    </button>
                </div>
            </div>
        </div>
    );
};

export default UploadActionBar;
