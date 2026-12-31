/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import type { PillState } from "./StatePill";
import type { ContextMenuItem } from "../../orchestration/components/ContextMenu";
import ProgressBar, { ProgressTone } from "./ProgressBar";
import StatePill from "./StatePill";
import TransferActions, { TransferAction } from "./TransferActions";

interface TransferRowProps {
    state: PillState;
    stateLabel: string;
    /** The full sentence for the state. It is the pill's tooltip, and the row's own line when `detailShown`. */
    stateDetail: string;
    /** Show the sentence as a muted line: only for states that need the user. */
    detailShown?: boolean;
    /** The target's name (one line, truncated with a tooltip). */
    title: string;
    /** "82 MB of 202 MB · 2 files": one line under the bar. */
    caption: string;
    /** Absent for a finished transfer. */
    progress?: {
        percent: number;
        indeterminate?: boolean;
        tone?: ProgressTone;
        label: string;
        valueText: string;
    };
    /** Content between the bar and the caption line, for example the failed files. */
    children?: React.ReactNode;
    /** Elements that draw nothing (hidden file inputs); kept out of the row's layout. */
    hiddenControls?: React.ReactNode;
    /** At most two icon buttons: the primary action and, when finished, Dismiss. */
    actions: TransferAction[];
    /** The overflow menu: every other action, Cancel last. */
    menu?: ContextMenuItem[];
    /** The name in "More actions for <name>"; the row title when absent. */
    menuName?: string;
    testId?: string;
    /** The attribute that carries the state for tests and styling hooks. */
    stateAttribute?: "data-transfer-state" | "data-download-state";
    /**
     * `compact` is the three-line row of the panel and of narrow screens. `wide` is the same row for a
     * page: at 1024 px and up its parts sit in the columns of `TRANSFER_WIDE_COLUMNS` on one line, and
     * below that it is the compact row.
     */
    variant?: "compact" | "wide";
}

/** The grid of a wide row and of its column header (shared so they line up). */
export const TRANSFER_WIDE_COLUMNS =
    "lg:grid lg:grid-cols-[minmax(160px,2fr)_132px_minmax(120px,3fr)_minmax(150px,1.2fr)_104px] lg:items-center lg:gap-x-4";

/**
 * One transfer in a list, three lines: name and state pill; a 4 px progress bar; the caption and the
 * quiet icon actions. A line of explanation appears only when the state needs the user. The wide
 * variant lays the same parts out as table columns on a large screen.
 */
const TransferRow: React.FC<TransferRowProps> = ({
    state,
    stateLabel,
    stateDetail,
    detailShown = false,
    title,
    caption,
    progress,
    children,
    hiddenControls,
    actions,
    menu,
    menuName,
    testId = "transfer-row",
    stateAttribute = "data-transfer-state",
    variant = "compact",
}) => {
    const wide = variant === "wide";
    return (
        <li
            data-testid={testId}
            {...{ [stateAttribute]: state }}
            className={`orch-outline list-none flex flex-col gap-1 px-4 py-1.5 border-b border-border-default last:border-b-0 ${
                wide ? `${TRANSFER_WIDE_COLUMNS} lg:py-2` : ""
            }`}
        >
            <div className={`flex items-center justify-between gap-2 ${wide ? "lg:contents" : ""}`}>
                <p
                    className={`min-w-0 truncate text-sm font-semibold text-text-primary ${
                        wide ? "lg:col-start-1 lg:row-start-1" : ""
                    }`}
                    title={title}
                >
                    {title}
                </p>
                <div
                    className={`flex shrink-0 items-center ${
                        wide ? "lg:col-start-2 lg:row-start-1" : ""
                    }`}
                >
                    <StatePill state={state} label={stateLabel} detail={stateDetail} />
                </div>
            </div>
            {progress && (
                <div className={wide ? "lg:col-start-3 lg:row-start-1" : ""}>
                    <ProgressBar
                        size="sm"
                        value={progress.percent}
                        indeterminate={progress.indeterminate}
                        tone={progress.tone}
                        label={progress.label}
                        valueText={progress.valueText}
                    />
                </div>
            )}
            {detailShown && (
                <p
                    className={`text-xs text-text-secondary ${
                        wide ? "lg:col-span-full lg:row-start-2" : ""
                    }`}
                >
                    {stateDetail}
                </p>
            )}
            {/* Only real content gets the line: a row passing several empty slots stays three lines tall. */}
            {React.Children.toArray(children).length > 0 && (
                <div className={wide ? "lg:col-span-full lg:row-start-3" : ""}>{children}</div>
            )}
            <div className={`flex items-center justify-between gap-2 ${wide ? "lg:contents" : ""}`}>
                <p
                    className={`min-w-0 truncate whitespace-nowrap text-xs text-text-secondary ${
                        wide ? "lg:col-start-4 lg:row-start-1" : ""
                    }`}
                    title={caption}
                >
                    {caption}
                </p>
                <div
                    className={`flex shrink-0 items-center ${
                        wide ? "lg:col-start-5 lg:row-start-1 lg:justify-self-end" : ""
                    }`}
                >
                    <TransferActions
                        actions={actions}
                        menu={menu}
                        menuLabel={`More actions for ${menuName ?? title}`}
                    />
                </div>
            </div>
            {hiddenControls}
        </li>
    );
};

export default TransferRow;
