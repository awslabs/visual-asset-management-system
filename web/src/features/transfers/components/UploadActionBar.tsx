/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import Button from "@cloudscape-design/components/button";

/**
 * The action row of an upload form, above its file list (#1528, owner UAT): the selection's summary on the
 * left, then Cancel, Previous (wizard steps) and the main action on the right, in that order. The buttons
 * are the Cloudscape buttons the wizard's own footer uses, with the same variants (Cancel is the link
 * button, Previous the normal one, the main action the primary one), so they look the same as the rest of
 * the page in both themes. The row sits above the list, so the action never moves down as files are added.
 * It does not stick on scroll: the app's root style (`overflow-x: hidden` on html and body in
 * styles/index.scss) makes body a scroll container that never scrolls, so `position: sticky` has no effect
 * below it. A disabled main action says why.
 */
const UploadActionBar: React.FC<{
    summary: string;
    cancelLabel?: string;
    onCancel: () => void;
    /** Wizard steps only: goes back one step. Omitted on a single-page form. */
    onPrevious?: () => void;
    previousLabel?: string;
    /** Wizard steps that offer it: jumps ahead to the next required step; a link action beside Cancel. */
    skipLabel?: string;
    onSkip?: () => void;
    primaryLabel: string;
    onPrimary: () => void;
    primaryDisabled?: boolean;
    blockedReason?: string;
}> = ({
    summary,
    cancelLabel = "Cancel",
    onCancel,
    onPrevious,
    previousLabel = "Previous",
    skipLabel,
    onSkip,
    primaryLabel,
    onPrimary,
    primaryDisabled = false,
    blockedReason,
}) => {
    const reasonId = "upload-action-bar-reason";
    return (
        <div className="orchestration-root">
            <div
                className="orch-outline flex flex-wrap items-center gap-x-4 gap-y-2 rounded-lg border border-border-default bg-surface-container px-4 py-2"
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
                {/* Wide: one row, right aligned. Narrow (under 640 px): Cancel and Previous share the
                    first line and the main action is last, on a line of its own at full width, the
                    same in every theme. */}
                <div className="flex flex-wrap items-center gap-2 max-sm:w-full sm:ml-auto">
                    <Button variant="link" onClick={onCancel} data-testid="upload-action-cancel">
                        {cancelLabel}
                    </Button>
                    {onSkip && skipLabel && (
                        <Button variant="link" onClick={onSkip} data-testid="upload-action-skip">
                            {skipLabel}
                        </Button>
                    )}
                    {onPrevious && (
                        <Button onClick={onPrevious} data-testid="upload-action-previous">
                            {previousLabel}
                        </Button>
                    )}
                    <div className="max-sm:w-full max-sm:[&>button]:w-full">
                        <Button
                            variant="primary"
                            onClick={onPrimary}
                            disabled={primaryDisabled}
                            ariaDescribedby={
                                primaryDisabled && blockedReason ? reasonId : undefined
                            }
                            data-testid="upload-action-primary"
                        >
                            {primaryLabel}
                        </Button>
                    </div>
                </div>
            </div>
        </div>
    );
};

export default UploadActionBar;
