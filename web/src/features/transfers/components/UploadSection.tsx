/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useId, useState } from "react";

/**
 * A collapsible section of an upload or review step (#1528, owner UAT 2026-12-30): a header button with a
 * chevron, a title, a one-line summary that stays visible when the section is collapsed, and an optional
 * Edit action. `hidden` drops a section with nothing to show. The body stays mounted while collapsed (it is
 * only hidden), so a list or form inside keeps its state. Tailwind lane, theme colours.
 */
const UploadSection: React.FC<{
    title: string;
    summary?: string;
    defaultOpen?: boolean;
    hidden?: boolean;
    onEdit?: () => void;
    editLabel?: string;
    testId?: string;
    /** Opens the section from outside (for example "Show errors"); changes after mount are followed. */
    forceOpenKey?: number;
    children: React.ReactNode;
}> = ({
    title,
    summary,
    defaultOpen = true,
    hidden = false,
    onEdit,
    editLabel = "Edit",
    testId,
    forceOpenKey,
    children,
}) => {
    const [open, setOpen] = useState(defaultOpen);
    const [seenKey, setSeenKey] = useState(forceOpenKey);
    if (forceOpenKey !== seenKey) {
        setSeenKey(forceOpenKey);
        if (!open) setOpen(true);
    }
    const bodyId = useId();
    if (hidden) return null;
    return (
        <section className="orchestration-root" data-testid={testId} aria-label={title}>
            <div className="orch-outline rounded-lg border border-border-default bg-surface-container">
                <div className="flex items-center gap-2 px-4 py-2">
                    <button
                        type="button"
                        className="orch-outline flex min-w-0 flex-1 items-center gap-3 rounded-md bg-transparent py-1 text-left"
                        aria-expanded={open}
                        aria-controls={bodyId}
                        onClick={() => setOpen(!open)}
                        data-testid={testId ? `${testId}-toggle` : undefined}
                    >
                        <span
                            aria-hidden="true"
                            className={`inline-block text-xs text-text-secondary transition-transform ${
                                open ? "rotate-90" : ""
                            }`}
                        >
                            ▶
                        </span>
                        <span className="shrink-0 whitespace-nowrap text-base font-bold text-text-primary">
                            {title}
                        </span>
                        {summary && (
                            <span className="min-w-0 truncate text-sm text-text-secondary">
                                {summary}
                            </span>
                        )}
                    </button>
                    {onEdit && (
                        <button
                            type="button"
                            className="orch-outline rounded-md bg-transparent px-2 py-1 text-sm font-semibold text-vams-info hover:underline"
                            onClick={onEdit}
                            aria-label={`${editLabel} ${title}`}
                        >
                            {editLabel}
                        </button>
                    )}
                </div>
                <div
                    id={bodyId}
                    hidden={!open}
                    className="orch-outline border-t border-border-default px-4 py-4"
                >
                    {children}
                </div>
            </div>
        </section>
    );
};

export default UploadSection;
