/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useMemo, useState } from "react";
import Dialog from "../../orchestration/components/Dialog";
import SearchInput from "../../orchestration/components/SearchInput";
import VirtualList from "../../orchestration/components/VirtualList";
import { FAILED_FILES_COPY } from "../../../transfers/copy";
import {
    FailedFileEntry,
    downloadText,
    failedFilesCsv,
    failedFilesText,
    filterFailedFiles,
} from "../failedFiles";

/** Row height of the list. Fixed, so thousands of files mount only the visible rows. */
const ROW_HEIGHT = 52;
const LIST_HEIGHT = 360;

const QUIET =
    "orch-outline rounded-md border border-border-input px-3 py-1.5 text-sm text-text-primary hover:bg-surface-hover focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-500";

/** The trigger a list of failed files shows under its first lines: "Show all N failed files". */
export const ShowAllFailedButton: React.FC<{
    count: number;
    onClick: () => void;
    /** Another label for the same list (the reserved-folder notice). */
    label?: string;
    testId?: string;
}> = ({ count, onClick, label, testId = "failed-files-show-all" }) => (
    <button
        type="button"
        onClick={onClick}
        data-testid={testId}
        className="self-start rounded px-0 py-0.5 text-xs font-semibold text-blue-700 underline-offset-2 hover:underline focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-500 dark:text-blue-300"
    >
        {label ?? FAILED_FILES_COPY.showAll(count)}
    </button>
);

/**
 * Every failed file of an upload with its reason: a filter over path and reason, the count, Copy list
 * and a CSV or text download. The list is windowed, so a large upload stays responsive. Used by the
 * Transfers panel and page rows, and by the upload forms through `entries`.
 */
const FailedFilesDialog: React.FC<{
    open: boolean;
    onOpenChange: (open: boolean) => void;
    entries: FailedFileEntry[];
    /** The dialog's title; the failed-files title when absent. The same list shows notices too. */
    title?: string;
    /** `info` for notices (stored files), so their reasons do not read as errors. */
    tone?: "error" | "info";
    /** The download's base file name, without extension. */
    fileBaseName?: string;
}> = ({
    open,
    onOpenChange,
    entries,
    fileBaseName = "failed-files",
    title = FAILED_FILES_COPY.title,
    tone = "error",
}) => {
    const [filter, setFilter] = useState("");
    const [copyNote, setCopyNote] = useState("");
    const shown = useMemo(() => filterFailedFiles(entries, filter), [entries, filter]);

    const copy = async () => {
        try {
            await navigator.clipboard.writeText(failedFilesText(shown));
            setCopyNote(FAILED_FILES_COPY.copied);
        } catch {
            setCopyNote(FAILED_FILES_COPY.copyFailed);
        }
    };

    return (
        <Dialog
            open={open}
            onOpenChange={(next) => {
                if (!next) {
                    setFilter("");
                    setCopyNote("");
                }
                onOpenChange(next);
            }}
            title={title}
            size="lg"
            footer={
                <button type="button" className={QUIET} onClick={() => onOpenChange(false)}>
                    {FAILED_FILES_COPY.close}
                </button>
            }
        >
            <div className="flex flex-col gap-3" data-testid="failed-files-dialog">
                <div className="flex flex-wrap items-center gap-2">
                    <SearchInput
                        value={filter}
                        onChange={(event) => setFilter(event.target.value)}
                        ariaLabel={FAILED_FILES_COPY.search}
                        placeholder={FAILED_FILES_COPY.searchPlaceholder}
                        className="w-72 max-w-full"
                    />
                    <span
                        className="text-sm text-text-secondary"
                        aria-live="polite"
                        data-testid="failed-files-count"
                    >
                        {FAILED_FILES_COPY.count(shown.length, entries.length)}
                    </span>
                    <div className="ml-auto flex flex-wrap gap-2">
                        <button type="button" className={QUIET} onClick={() => void copy()}>
                            {FAILED_FILES_COPY.copy}
                        </button>
                        <button
                            type="button"
                            className={QUIET}
                            onClick={() =>
                                downloadText(
                                    failedFilesCsv(shown),
                                    `${fileBaseName}.csv`,
                                    "text/csv;charset=utf-8"
                                )
                            }
                        >
                            {FAILED_FILES_COPY.downloadCsv}
                        </button>
                        <button
                            type="button"
                            className={QUIET}
                            onClick={() =>
                                downloadText(
                                    failedFilesText(shown) + "\n",
                                    `${fileBaseName}.txt`,
                                    "text/plain;charset=utf-8"
                                )
                            }
                        >
                            {FAILED_FILES_COPY.downloadText}
                        </button>
                    </div>
                </div>
                <p className="m-0 min-h-[1.25rem] text-xs text-text-secondary" role="status">
                    {copyNote}
                </p>
                {shown.length === 0 ? (
                    <p className="m-0 text-sm text-text-secondary">{FAILED_FILES_COPY.noMatch}</p>
                ) : (
                    <VirtualList
                        items={shown}
                        rowHeight={ROW_HEIGHT}
                        height={LIST_HEIGHT}
                        rowKey={(entry, index) => `${entry.path}-${index}`}
                        aria-label={title}
                        testId="failed-files-list"
                        className="orch-outline rounded-md border border-border-default"
                        renderRow={(entry) => (
                            <div
                                className="orch-outline flex h-full flex-col justify-center border-b border-border-default px-3"
                                data-testid="failed-files-row"
                            >
                                <span
                                    className="truncate text-sm text-text-primary"
                                    title={entry.path}
                                >
                                    {entry.path}
                                </span>
                                <span
                                    className={`truncate text-xs ${
                                        tone === "info" ? "text-text-secondary" : "text-vams-error"
                                    }`}
                                    title={entry.reason}
                                >
                                    {entry.reason}
                                </span>
                            </div>
                        )}
                    />
                )}
            </div>
        </Dialog>
    );
};

export default FailedFilesDialog;
