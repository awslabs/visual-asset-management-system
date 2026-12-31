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
    /** Page specific controls above the picker, for example the destination folder of Add Files. */
    lead?: React.ReactNode;
    actionBar: React.ReactNode;
    callouts: React.ReactNode;
    picker: React.ReactNode;
    howAdded: React.ReactNode;
    list: {
        count: number;
        summary: string;
        node: React.ReactNode;
        forceOpenKey?: number;
    };
    moreOptions?: { summary: string; node: React.ReactNode; hidden?: boolean };
}> = ({ title, help, lead, actionBar, callouts, picker, howAdded, list, moreOptions }) => (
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
            {lead}
            {/* From 1024 px "How files are added" is a side panel beside the picker; below that it stacks
                under the picker. A panel with nothing in it (no upload sessions) takes no room. */}
            <div className="flex flex-col gap-4 lg:flex-row lg:items-start">
                <div
                    className="orch-outline min-w-0 rounded-lg border border-border-default bg-surface-container p-4 lg:flex-1"
                    data-testid="file-picker-panel"
                >
                    {picker}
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
