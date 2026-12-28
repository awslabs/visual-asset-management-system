/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useState } from "react";
import FailedFilesDialog, {
    ShowAllFailedButton,
} from "../../features/transfers/components/FailedFilesDialog";
import {
    failedFilesOf,
    reservedFolderFilesOf,
    reservedFolderSegmentsOf,
} from "../../features/transfers/failedFiles";
import { RESERVED_FOLDER_COPY, reservedFolderNotice } from "../../transfers/copy";
import Alert from "@cloudscape-design/components/alert";
import Synonyms from "../../synonyms";
import { useTransferSnapshot } from "../../transfers";

/**
 * The notice the upload page shows after it handed its files to the transfer queue. It follows the
 * queue's own state for that upload, so it never says files are being sent after the upload ended.
 */
const QueuedTransferNotice: React.FC<{
    transferId: string;
    fileCount: number;
    assetLabel: string;
}> = ({ transferId, fileCount, assetLabel }) => {
    const snapshot = useTransferSnapshot();
    const item = snapshot.items.find((entry) => entry.id === transferId);
    const state = item?.state;
    const [listOpen, setListOpen] = useState(false);
    const failed = item?.state === "failed" && item.files ? failedFilesOf(item) : [];
    const reservedSegments = item?.files ? reservedFolderSegmentsOf(item) : [];
    const [reservedOpen, setReservedOpen] = useState(false);
    // What the server said about stored files in folders named like system data (#1528).
    const reservedNote = reservedSegments.length > 0 && item && (
        <div className="orchestration-root" style={{ marginTop: 8 }}>
            {reservedFolderNotice(reservedSegments)}{" "}
            <ShowAllFailedButton
                count={reservedSegments.length}
                onClick={() => setReservedOpen(true)}
                label={RESERVED_FOLDER_COPY.showAll(reservedSegments.length)}
                testId="reserved-files-show-all"
            />
            <FailedFilesDialog
                open={reservedOpen}
                onOpenChange={setReservedOpen}
                entries={reservedFolderFilesOf(item)}
                title={RESERVED_FOLDER_COPY.title}
                fileBaseName="reserved-folder-files"
                tone="info"
            />
        </div>
    );
    const files = fileCount === 1 ? "1 file" : `${fileCount} files`;
    const target = `${Synonyms.asset} ${assetLabel}`;
    if (state === "succeeded") {
        return (
            <Alert type="success" header="Upload complete">
                {files} added to {target}.{reservedNote}
            </Alert>
        );
    }
    if (state === "expired") {
        return (
            <Alert type="warning" header="Upload expired">
                The upload to {target} expired before it finished. Open Transfers in the top bar and
                select Start again, or add the files again.
            </Alert>
        );
    }
    if (state === "cancelled") {
        return (
            <Alert type="info" header="Upload cancelled">
                The upload to {target} was cancelled. Files already added stay.
            </Alert>
        );
    }
    if (state === "failed") {
        return (
            <Alert type="warning" header="Upload needs attention">
                Some files for {target} did not upload. Open Transfers in the top bar to retry,
                submit without them or abort.
                {failed.length > 0 && (
                    <div className="orchestration-root" style={{ marginTop: 8 }}>
                        <ShowAllFailedButton
                            count={failed.length}
                            onClick={() => setListOpen(true)}
                        />
                        <FailedFilesDialog
                            open={listOpen}
                            onOpenChange={setListOpen}
                            entries={failed}
                        />
                    </div>
                )}
            </Alert>
        );
    }
    return (
        <Alert type="info" header="Upload continues in the transfer queue">
            {fileCount === 1 ? "1 file is" : `${fileCount} files are`} being sent to {target}. You
            can leave this page. Follow progress, pause or cancel from Transfers in the top bar, and
            keep this browser tab open until it finishes.
        </Alert>
    );
};

export default QueuedTransferNotice;
