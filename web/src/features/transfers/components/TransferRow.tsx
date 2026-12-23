/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import type { TransferState } from "../../../transfers/types";
import type { ContextMenuItem } from "../../orchestration/components/ContextMenu";
import ProgressBar, { ProgressTone } from "./ProgressBar";
import StatePill from "./StatePill";
import TransferActions, { TransferAction } from "./TransferActions";

interface TransferRowProps {
    state: TransferState;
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
    /** At most two icon buttons: the primary action and, when finished, Dismiss. */
    actions: TransferAction[];
    /** The overflow menu: every other action, Cancel last. */
    menu?: ContextMenuItem[];
    /** The name in "More actions for <name>"; the row title when absent. */
    menuName?: string;
    testId?: string;
}

/**
 * One transfer in a list, three lines: name and state pill; a 4 px progress bar; the caption and the
 * quiet icon actions. A line of explanation appears only when the state needs the user.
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
    actions,
    menu,
    menuName,
    testId = "transfer-row",
}) => (
    <li
        data-testid={testId}
        data-transfer-state={state}
        className="orch-outline list-none flex flex-col gap-1 px-4 py-1.5 border-b border-border-default last:border-b-0"
    >
        <div className="flex items-center justify-between gap-2">
            <p className="min-w-0 truncate text-sm font-semibold text-text-primary" title={title}>
                {title}
            </p>
            <StatePill state={state} label={stateLabel} detail={stateDetail} />
        </div>
        {progress && (
            <ProgressBar
                size="sm"
                value={progress.percent}
                indeterminate={progress.indeterminate}
                tone={progress.tone}
                label={progress.label}
                valueText={progress.valueText}
            />
        )}
        {detailShown && <p className="text-xs text-text-secondary">{stateDetail}</p>}
        {children}
        <div className="flex items-center justify-between gap-2">
            <p
                className="min-w-0 truncate whitespace-nowrap text-xs text-text-secondary"
                title={caption}
            >
                {caption}
            </p>
            <TransferActions
                actions={actions}
                menu={menu}
                menuLabel={`More actions for ${menuName ?? title}`}
            />
        </div>
    </li>
);

export default TransferRow;
