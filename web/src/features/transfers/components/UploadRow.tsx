/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useRef } from "react";
import { TRANSFER_ROW_FAILED_FILES_SHOWN } from "../../../common/constants/transfers";
import { PANEL_COPY, STATE_COPY, detailFor, displayPath } from "../../../transfers/copy";
import { sourcesForItem } from "../../../transfers/handover";
import { getTransferEngine } from "../../../transfers";
import { itemBytes } from "../../../transfers/store";
import { TERMINAL_STATES, TransferItem } from "../../../transfers/types";
import { formatBytes, percentOf } from "../format";
import type { TransferAction } from "./TransferActions";
import TransferRow from "./TransferRow";

const RUNNING_LIKE = ["preparing", "active", "retrying", "offline", "queued"];
const INDETERMINATE = ["preparing", "finalizing"];

function actionsFor(item: TransferItem, pickFiles: () => void, pickFolder: () => void) {
    const engine = getTransferEngine();
    const terminal = TERMINAL_STATES.includes(item.state);
    const actions: TransferAction[] = [];
    if (RUNNING_LIKE.includes(item.state)) {
        actions.push({ key: "pause", label: "Pause", onClick: () => engine.pause(item.id) });
    }
    if (["paused", "failed", "signInRequired"].includes(item.state)) {
        actions.push({
            key: "resume",
            label: "Resume",
            tone: "primary",
            disabled: !item.canResume,
            disabledReason: item.canResume ? undefined : PANEL_COPY.noResume,
            onClick: () => void engine.resume(item.id),
        });
    }
    if (item.state === "needsFiles") {
        actions.push({ key: "files", label: "Choose files", tone: "primary", onClick: pickFiles });
        actions.push({ key: "folder", label: "Choose a folder", onClick: pickFolder });
    }
    if (item.state === "failed" && item.canResume) {
        actions.push({
            key: "finish",
            label: "Finish without failed files",
            onClick: () => void engine.finishWithoutFailed(item.id),
        });
    }
    if (!terminal || (item.state === "failed" && !!item.sessionId)) {
        const blocked = !!item.sessionId && !item.canAbort;
        actions.push({
            key: "cancel",
            label: "Cancel",
            tone: "danger",
            disabled: blocked,
            disabledReason: blocked ? PANEL_COPY.noCancel : undefined,
            onClick: () => void engine.cancel(item.id),
        });
    }
    if (terminal) {
        actions.push({ key: "dismiss", label: "Dismiss", onClick: () => engine.dismiss(item.id) });
    }
    return actions;
}

/** One upload of the queue as a row of the shared transfers list. Behaviour is the engine's. */
const UploadRow: React.FC<{ item: TransferItem }> = ({ item }) => {
    const input = useRef<HTMLInputElement>(null);
    const folderInput = useRef<HTMLInputElement>(null);
    const { total, done } = itemBytes(item);
    const percent = percentOf(done, total, item.state === "succeeded");
    const failedFiles = item.files.filter((file) => file.state === "failed");
    const terminal = TERMINAL_STATES.includes(item.state);

    const choose = (event: React.ChangeEvent<HTMLInputElement>) => {
        const chosen = Array.from(event.target.files ?? []);
        event.target.value = "";
        getTransferEngine().reselect(item.id, sourcesForItem(item, chosen));
    };

    return (
        <TransferRow
            state={item.state}
            stateLabel={STATE_COPY[item.state].label}
            title={item.assetLabel || item.assetId}
            subtitle={PANEL_COPY.fileCount(item.files.length)}
            detail={detailFor(item)}
            progress={
                terminal
                    ? undefined
                    : {
                          percent,
                          indeterminate: INDETERMINATE.includes(item.state),
                          tone: item.state === "paused" ? "paused" : "active",
                          label: `${PANEL_COPY.sentLabel}: ${item.assetLabel || item.assetId}`,
                          caption: `${formatBytes(done)} of ${formatBytes(total)}`,
                      }
            }
            actions={actionsFor(
                item,
                () => input.current?.click(),
                () => folderInput.current?.click()
            )}
        >
            {failedFiles.length > 0 && (
                <div className="flex flex-col gap-1 text-xs text-vams-error">
                    {failedFiles.slice(0, TRANSFER_ROW_FAILED_FILES_SHOWN).map((file) => (
                        <div
                            key={file.relativeKey}
                            data-testid="transfer-failed-file"
                            className="break-words"
                        >
                            {displayPath(file.relativeKey)}:{" "}
                            {file.error || PANEL_COPY.failedFallback}{" "}
                            {file.changed && (
                                <button
                                    type="button"
                                    disabled={!item.canResume}
                                    title={item.canResume ? undefined : PANEL_COPY.noUploadAgain}
                                    aria-label={`Upload ${displayPath(file.relativeKey)} again`}
                                    onClick={() =>
                                        void getTransferEngine().uploadAgain(
                                            item.id,
                                            file.relativeKey
                                        )
                                    }
                                    className="font-bold underline text-blue-700 dark:text-blue-300 disabled:opacity-50 disabled:cursor-not-allowed focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-500 rounded"
                                >
                                    Upload again
                                </button>
                            )}
                        </div>
                    ))}
                    {failedFiles.length > TRANSFER_ROW_FAILED_FILES_SHOWN && (
                        <div>
                            {PANEL_COPY.andMore(
                                failedFiles.length - TRANSFER_ROW_FAILED_FILES_SHOWN
                            )}
                        </div>
                    )}
                </div>
            )}
            <input
                ref={input}
                type="file"
                multiple
                hidden
                onChange={choose}
                aria-hidden="true"
                tabIndex={-1}
            />
            <input
                ref={folderInput}
                type="file"
                hidden
                onChange={choose}
                aria-hidden="true"
                tabIndex={-1}
                {...({ webkitdirectory: "" } as any)}
            />
        </TransferRow>
    );
};

export default UploadRow;
