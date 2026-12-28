/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useEffect, useState } from "react";
import Dialog from "../../orchestration/components/Dialog";
import { BusyButton } from "../../orchestration/components/BusyControls";
import { EndingAction, FAILED_ACTIONS_COPY, endingCopy } from "../../../transfers/copy";
import { getTransferEngine } from "../../../transfers";
import type { TransferItem } from "../../../transfers/types";

const KEEP =
    "px-4 py-2 bg-gray-200 text-gray-800 rounded hover:bg-gray-300 dark:bg-gray-700 dark:text-gray-200 dark:hover:bg-gray-600";
const DANGER =
    "px-4 py-2 bg-red-600 text-white rounded hover:bg-red-700 disabled:opacity-50 dark:bg-red-700 dark:hover:bg-red-600";
const PRIMARY = "px-4 py-2 bg-blue-600 text-white rounded hover:bg-blue-700 disabled:opacity-50";

/**
 * The confirmation of an action that ends or hides a failed upload. The text says whether the upload is
 * a session, its completion mode and what already landed, what is discarded, and that it cannot be undone.
 * A refusal (for example "Finishing up" while the server completes) shows on the row once it closes.
 */
const EndUploadDialog: React.FC<{
    action: EndingAction | null;
    item: TransferItem;
    onClose: () => void;
    onConfirm: (action: EndingAction) => Promise<void> | void;
}> = ({ action, item, onClose, onConfirm }) => {
    const [busy, setBusy] = useState(false);
    const text = action ? endingCopy(action, item) : null;
    // The counts in the text come from the server's file states, read when the dialog opens.
    useEffect(() => {
        if (action) void getTransferEngine().refreshFileStates(item.id);
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [action, item.id]);
    const run = async () => {
        if (!action) return;
        setBusy(true);
        try {
            await onConfirm(action);
        } finally {
            setBusy(false);
        }
    };
    return (
        <Dialog
            open={!!action}
            onOpenChange={(open) => {
                if (!open && !busy) onClose();
            }}
            title={text?.title ?? ""}
            busy={busy}
            footer={
                <>
                    <BusyButton busy={busy} onClick={onClose} className={KEEP}>
                        {FAILED_ACTIONS_COPY.keep}
                    </BusyButton>
                    <BusyButton
                        busy={busy}
                        busyLabel="Working..."
                        onClick={() => void run()}
                        className={text?.danger ? DANGER : PRIMARY}
                        data-testid="end-upload-confirm"
                    >
                        {text?.confirm}
                    </BusyButton>
                </>
            }
        >
            <div className="flex flex-col gap-2 text-sm" data-testid="end-upload-dialog">
                {text?.lines.map((line) => (
                    <p key={line} className="m-0">
                        {line}
                    </p>
                ))}
            </div>
        </Dialog>
    );
};

export default EndUploadDialog;
