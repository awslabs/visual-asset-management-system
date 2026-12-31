/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import UploadSection from "./UploadSection";
import { UPLOAD_FORM_COPY } from "../../../transfers/copy";

/**
 * The layout of the file-selection part of Create Asset and Add Files (#1528, owner UAT 2026-12-30), one
 * flow from top to bottom: a compact header, the action row, one notice area, the place to choose files,
 * "How files are added", the chosen files as a collapsible list under a summary, and the secondary options
 * in a collapsible "More options". It only places what the page hands it: no state, no rules. An empty slot
 * leaves nothing behind, and the list collapses by default above `UPLOAD_FORM_COPY.listCollapsedAbove`.
 */
const FileSelectionLayout: React.FC<{
    title?: string;
    help?: string;
    /** Page specific controls in the files box above the picker, for example the destination folder of Add Files. */
    lead?: React.ReactNode;
    actionBar: React.ReactNode;
    callouts: React.ReactNode;
    picker: React.ReactNode;
    howAdded: React.ReactNode;
    /** "How to add this folder": renders nothing unless the selection is a single folder. */
    folderChoice?: React.ReactNode;
    list: {
        count: number;
        summary: string;
        node: React.ReactNode;
        forceOpenKey?: number;
    };
    moreOptions?: { summary: string; node: React.ReactNode; hidden?: boolean };
}> = ({
    title,
    help,
    lead,
    actionBar,
    callouts,
    picker,
    howAdded,
    folderChoice,
    list,
    moreOptions,
}) => (
    <div className="orchestration-root" data-testid="file-selection">
        <div className="flex flex-col gap-4">
            {(title || help) && (
                <header className="flex flex-col gap-1">
                    {title && (
                        <h3 className="m-0 text-xl font-semibold text-text-primary">{title}</h3>
                    )}
                    {help && <p className="m-0 text-sm text-text-secondary">{help}</p>}
                </header>
            )}
            {actionBar}
            {callouts}
            {/* From 1024 px "How files are added" is a side panel beside the files box; below that it
                stacks under it. A panel with nothing in it (no upload sessions) takes no room. The files
                box holds the page's lead (Add Files: the destination folder) above the drop area, and the
                drop area fills the box's width. When "How to add this folder" shows (a single folder), it
                is its own box to the right of the drop area when the files box has room, and under it
                otherwise; when it does not show, nothing is left beside the drop area (owner UAT
                2026-12-31, round 3). */}
            <div className="flex flex-col gap-4 lg:flex-row lg:items-start">
                <div
                    className="orch-outline flex min-w-0 flex-col gap-4 rounded-lg border border-border-default bg-surface-container p-4 lg:flex-1"
                    data-testid="file-picker-panel"
                >
                    {lead}
                    {/* The folder box sits beside the drop area while the files box is wide enough for
                        both (20 rem for the drop area, 16 rem for the box); otherwise it wraps under the
                        drop area at full width. The width of the box decides, not the window, so the
                        wizard's step list and the side panel are accounted for. */}
                    <div className="flex flex-wrap items-start gap-4">
                        <div className="min-w-0 flex-[999_1_20rem]" data-testid="file-picker-main">
                            {picker}
                        </div>
                        <div
                            className="orch-outline box-border min-w-0 flex-[1_1_16rem] rounded-lg border border-border-default bg-surface-container p-4 [&:not(:has(*))]:hidden"
                            data-testid="folder-choice-panel"
                        >
                            {folderChoice}
                        </div>
                    </div>
                </div>
                <aside
                    className="orch-outline flex min-w-0 flex-col gap-4 rounded-lg border border-border-default bg-surface-container p-4 [&:not(:has(*))]:hidden lg:w-[22rem] lg:shrink-0"
                    data-testid="how-added-panel"
                >
                    {howAdded}
                </aside>
            </div>
            {/* Mounted when the first file is chosen, so the default (open or collapsed) follows that selection. */}
            {list.count > 0 && (
                <UploadSection
                    title={UPLOAD_FORM_COPY.filesSection}
                    testId="selected-files"
                    summary={list.summary}
                    defaultOpen={list.count <= UPLOAD_FORM_COPY.listCollapsedAbove}
                    forceOpenKey={list.forceOpenKey}
                >
                    {list.node}
                </UploadSection>
            )}
            {moreOptions && (
                <UploadSection
                    title={UPLOAD_FORM_COPY.moreOptions}
                    testId="more-options"
                    summary={moreOptions.summary}
                    hidden={moreOptions.hidden}
                    defaultOpen={false}
                >
                    {moreOptions.node}
                </UploadSection>
            )}
        </div>
    </div>
);

export default FileSelectionLayout;
