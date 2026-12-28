/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useState } from "react";
import { RESERVED_FOLDER_NAMES } from "../../../common/constants/transfers";
import { RESERVED_FOLDER_COPY, displayPath, reservedFolderNotice } from "../../../transfers/copy";
import Callout from "../../orchestration/components/Callout";
import FailedFilesDialog, { ShowAllFailedButton } from "./FailedFilesDialog";
import type { FailedFileEntry } from "../failedFiles";

/** The first folder of a path that is named like system data, or undefined. The file name is not a folder. */
export function reservedFolderOf(path: string): string | undefined {
    const folders = path.split("/").slice(0, -1);
    return folders.find((segment) => RESERVED_FOLDER_NAMES.includes(segment));
}

/** The selected paths that sit in such a folder, with the folder, for the notice and its list. */
export function reservedFolderEntries(paths: string[]): {
    segments: string[];
    entries: FailedFileEntry[];
} {
    const segments: string[] = [];
    const entries: FailedFileEntry[] = [];
    for (const path of paths) {
        const segment = reservedFolderOf(path);
        if (!segment) continue;
        segments.push(segment);
        entries.push({ path: displayPath(path), reason: RESERVED_FOLDER_COPY.reason(segment) });
    }
    return { segments, entries };
}

/**
 * The upload forms' notice before the upload starts (#1528): files in folders named like system data are
 * uploaded, but not indexed, searchable or started by workflow triggers. It describes the selection only;
 * the server decides, and the Transfers row shows what it returned. Nothing is blocked.
 */
const ReservedFolderNotice: React.FC<{ paths: string[] }> = ({ paths }) => {
    const [open, setOpen] = useState(false);
    const { segments, entries } = reservedFolderEntries(paths);
    if (!segments.length) return null;
    return (
        <div className="orchestration-root" data-testid="reserved-folder-notice">
            <Callout tone="info" title={RESERVED_FOLDER_COPY.title}>
                <div className="flex flex-col gap-1">
                    <p className="m-0">{reservedFolderNotice(segments)}</p>
                    <p className="m-0">{RESERVED_FOLDER_COPY.rename}</p>
                    <ShowAllFailedButton
                        count={segments.length}
                        onClick={() => setOpen(true)}
                        label={RESERVED_FOLDER_COPY.showAll(segments.length)}
                        testId="reserved-files-show-all"
                    />
                </div>
            </Callout>
            <FailedFilesDialog
                open={open}
                onOpenChange={setOpen}
                entries={entries}
                title={RESERVED_FOLDER_COPY.title}
                fileBaseName="reserved-folder-files"
                tone="info"
            />
        </div>
    );
};

export default ReservedFolderNotice;
