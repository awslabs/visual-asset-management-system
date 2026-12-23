/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import type { TransferState } from "../../../transfers/types";
import ProgressBar, { ProgressTone } from "./ProgressBar";
import StatePill from "./StatePill";
import TransferActions, { TransferAction } from "./TransferActions";

interface TransferRowProps {
    state: TransferState;
    stateLabel: string;
    /** The target's name, with the count line under it. */
    title: string;
    subtitle?: string;
    /** One sentence naming the cause and the action. */
    detail?: string;
    /** Absent for a finished transfer. */
    progress?: {
        percent: number;
        indeterminate?: boolean;
        tone?: ProgressTone;
        label: string;
        /** "80 MB of 200 MB" */
        caption: string;
    };
    /** Content between the progress and the actions, for example the failed files. */
    children?: React.ReactNode;
    actions: TransferAction[];
    /** Extra data attributes for tests and styling hooks. */
    testId?: string;
}

/** One transfer in a list: title, state pill, detail, progress, extra content and actions. */
const TransferRow: React.FC<TransferRowProps> = ({
    state,
    stateLabel,
    title,
    subtitle,
    detail,
    progress,
    children,
    actions,
    testId = "transfer-row",
}) => (
    <li
        data-testid={testId}
        data-transfer-state={state}
        className="orch-outline list-none flex flex-col gap-2 px-4 py-3 border-b border-border-default last:border-b-0"
    >
        <div className="flex items-start justify-between gap-2">
            <div className="min-w-0">
                <p className="text-sm font-semibold text-text-primary truncate" title={title}>
                    {title}
                </p>
                {subtitle && <p className="text-xs text-text-secondary">{subtitle}</p>}
            </div>
            <StatePill state={state} label={stateLabel} />
        </div>
        {detail && <p className="text-xs text-text-secondary">{detail}</p>}
        {progress && (
            <div className="flex flex-col gap-1">
                <ProgressBar
                    value={progress.percent}
                    indeterminate={progress.indeterminate}
                    tone={progress.tone}
                    label={progress.label}
                    valueText={`${progress.percent} percent, ${progress.caption}`}
                />
                <p className="text-xs text-text-secondary">{progress.caption}</p>
            </div>
        )}
        {children}
        <TransferActions actions={actions} />
    </li>
);

export default TransferRow;
