/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useRef, useState } from "react";
import {
    TRANSFER_ROW_FAILED_FILES_SHOWN,
    TRANSFER_STATES_NEEDING_USER,
} from "../../../common/constants/transfers";
import {
    EndingAction,
    FAILED_ACTIONS_COPY,
    HANDLE_COPY,
    RESERVED_FOLDER_COPY,
    reservedFolderNotice,
    PANEL_COPY,
    STATE_COPY,
    assetDisplayName,
    detailFor,
    displayPath,
} from "../../../transfers/copy";
import { pickFolderFiles, sourcesForItem } from "../../../transfers/handover";
import { getTransferEngine } from "../../../transfers";
import { itemBytes } from "../../../transfers/store";
import { TERMINAL_STATES, TransferItem } from "../../../transfers/types";
import { formatBytes, percentOf } from "../format";
import { SavedAccess, useSavedAccess } from "../useSavedAccess";
import type { ContextMenuItem } from "../../orchestration/components/ContextMenu";
import type { TransferAction } from "./TransferActions";
import TransferRow from "./TransferRow";
import EndUploadDialog from "./EndUploadDialog";
import FailedFilesDialog, { ShowAllFailedButton } from "./FailedFilesDialog";
import { failedFilesOf, reservedFolderFilesOf, reservedFolderSegmentsOf } from "../failedFiles";

const RUNNING_LIKE = ["preparing", "active", "retrying", "offline", "queued"];
const INDETERMINATE = ["preparing", "finalizing"];

/**
 * What a row offers: at most two icon buttons (the state's primary action and, for a finished row,
 * Dismiss) and an overflow menu with the rest, Cancel last.
 */
function actionsFor(
    item: TransferItem,
    pickFiles: () => void,
    pickFolder: () => void,
    saved: SavedAccess,
    startAgain: () => void,
    confirm: (action: EndingAction) => void
) {
    const engine = getTransferEngine();
    const terminal = TERMINAL_STATES.includes(item.state);
    const actions: TransferAction[] = [];
    const menu: ContextMenuItem[] = [];
    if (RUNNING_LIKE.includes(item.state)) {
        actions.push({
            key: "pause",
            label: "Pause",
            icon: "pause",
            onClick: () => engine.pause(item.id),
        });
    }
    if (["paused", "failed", "signInRequired"].includes(item.state)) {
        actions.push({
            key: "resume",
            label: item.state === "failed" ? FAILED_ACTIONS_COPY.retry : "Resume",
            icon: "resume",
            tone: "primary",
            disabled: !item.canResume,
            disabledReason: item.canResume ? undefined : PANEL_COPY.noResume,
            onClick: () => void engine.resume(item.id),
        });
    }
    if (item.state === "needsFiles") {
        // With saved file access the main action reopens the files; choosing them again moves to the menu.
        if (saved.available) {
            actions.push({
                key: "allow",
                label: HANDLE_COPY.action,
                icon: "resume",
                tone: "primary",
                onClick: () => void saved.continueWithSavedAccess(),
            });
            menu.push({ label: "Choose files", onSelect: pickFiles });
        } else {
            actions.push({
                key: "files",
                label: PANEL_COPY.remote.choose,
                icon: "files",
                tone: "primary",
                disabled: !!item.remote && !item.canResume,
                disabledReason: item.remote && !item.canResume ? PANEL_COPY.noResume : undefined,
                onClick: pickFiles,
            });
        }
        menu.push({
            label: item.remote ? PANEL_COPY.remote.chooseFolder : "Choose a folder",
            disabled: !!item.remote && !item.canResume,
            disabledReason: item.remote && !item.canResume ? PANEL_COPY.noResume : undefined,
            onSelect: pickFolder,
        });
    }
    if (item.state === "expired") {
        actions.push({
            key: "start-again",
            label: PANEL_COPY.startAgain,
            icon: "resume",
            tone: "primary",
            onClick: startAgain,
        });
    }
    // Shown from the API's canResume only: the server decides whether the session may still complete.
    if (item.state === "failed" && item.canResume) {
        actions.push({
            key: "submit",
            label: FAILED_ACTIONS_COPY.submit,
            icon: "submit",
            onClick: () => confirm("submit"),
        });
    }
    for (const file of item.files
        .filter((entry) => entry.state === "failed" && entry.changed)
        .slice(0, TRANSFER_ROW_FAILED_FILES_SHOWN)) {
        menu.push({
            label: `Upload ${displayPath(file.relativeKey)} again`,
            disabled: !item.canResume,
            disabledReason: item.canResume ? undefined : PANEL_COPY.noUploadAgain,
            onSelect: () => void engine.uploadAgain(item.id, file.relativeKey),
        });
    }
    if (!terminal || (item.state === "failed" && !!item.sessionId)) {
        const blocked = !!item.sessionId && !item.canAbort;
        menu.push({
            label: item.state === "failed" ? FAILED_ACTIONS_COPY.abort : "Cancel",
            danger: true,
            disabled: blocked,
            disabledReason: blocked ? PANEL_COPY.noCancel : undefined,
            onSelect: () => confirm("abort"),
        });
    }
    if (item.state === "failed") {
        // A failed upload may still hold a session: Dismiss only hides the row, so it asks first and says so.
        menu.push({ label: FAILED_ACTIONS_COPY.dismiss, onSelect: () => confirm("dismiss") });
    } else if (terminal) {
        actions.push({
            key: "dismiss",
            label: "Dismiss",
            icon: "dismiss",
            onClick: () => engine.dismiss(item.id),
        });
    }
    return { actions, menu };
}

/** The first file's name, with the rest counted: the row's title when a header already names the target. */
function filesTitle(item: TransferItem): string {
    const first = item.files[0] ? displayPath(item.files[0].relativeKey) : item.id;
    return item.files.length > 1 ? `${first} ${PANEL_COPY.andMore(item.files.length - 1)}` : first;
}

/** One upload of the queue as a row of the shared transfers list. Behaviour is the engine's. */
const UploadRow: React.FC<{
    item: TransferItem;
    grouped?: boolean;
    variant?: "compact" | "wide";
}> = ({ item, grouped = false, variant = "compact" }) => {
    const input = useRef<HTMLInputElement>(null);
    const folderInput = useRef<HTMLInputElement>(null);
    const { total, done } = itemBytes(item);
    const percent = percentOf(done, total, item.state === "succeeded");
    const failedFiles = item.files.filter((file) => file.state === "failed");
    const terminal = TERMINAL_STATES.includes(item.state);
    const name = assetDisplayName(item);
    const remote = item.remote;
    const expiry = item.expiresAt
        ? PANEL_COPY.remote.expires(
              new Date(item.expiresAt).toLocaleString(undefined, {
                  dateStyle: "medium",
                  timeStyle: "short",
              })
          )
        : "";
    const caption = remote
        ? [PANEL_COPY.fileCount(remote.fileCount), formatBytes(remote.totalBytes)].join(" · ")
        : terminal
        ? `${formatBytes(total)} · ${PANEL_COPY.fileCount(item.files.length)}`
        : `${formatBytes(done)} of ${formatBytes(total)} · ${PANEL_COPY.fileCount(
              item.files.length
          )}`;

    const [ending, setEnding] = useState<EndingAction | null>(null);
    const [allFailedOpen, setAllFailedOpen] = useState(false);
    const [reservedOpen, setReservedOpen] = useState(false);
    const reservedSegments = reservedFolderSegmentsOf(item);

    /** The confirmed ending action, run through the engine. A refusal shows on the row afterwards. */
    const runEnding = async (action: EndingAction) => {
        const engine = getTransferEngine();
        setEnding(null);
        if (action === "submit") await engine.finishWithoutFailed(item.id);
        else if (action === "abort") await engine.cancel(item.id);
        else engine.dismiss(item.id);
    };

    const saved = useSavedAccess(item);

    /** Chromium reads a folder through its directory picker; the other browsers use the hidden input. */
    const pickFolder = async () => {
        const chosen = await pickFolderFiles();
        if (chosen === undefined) folderInput.current?.click();
        else if (chosen.length) await continueWithChosen(chosen);
    };

    /** An expired row: a new session from the files this tab holds, else the user chooses them. */
    async function startAgain() {
        const answer = await getTransferEngine().startAgain(item.id);
        if (answer === "needsFiles") input.current?.click();
    }

    /** Files the user chose. A session held elsewhere has its file list read first, so they can be matched. */
    async function continueWithChosen(chosen: File[]) {
        const engine = getTransferEngine();
        if (item.state === "expired") {
            await engine.startAgain(item.id, sourcesForItem(item, chosen));
            return;
        }
        const current = item.remote ? await engine.adoptRemote(item.id) : item;
        if (current) engine.reselect(item.id, sourcesForItem(current, chosen));
    }

    const rowActions = actionsFor(
        item,
        () => input.current?.click(),
        () => void pickFolder(),
        saved,
        () => void startAgain(),
        setEnding
    );

    const choose = (event: React.ChangeEvent<HTMLInputElement>) => {
        const chosen = Array.from(event.target.files ?? []);
        event.target.value = "";
        void continueWithChosen(chosen);
    };

    return (
        <TransferRow
            state={item.state}
            stateLabel={remote ? PANEL_COPY.remote.label : STATE_COPY[item.state].label}
            stateDetail={
                remote && !item.message
                    ? [
                          PANEL_COPY.remote.detail,
                          `${PANEL_COPY.remote.filesSent(remote.filesDone, remote.fileCount)}.`,
                          expiry ? `${expiry}.` : "",
                      ]
                          .filter(Boolean)
                          .join(" ")
                    : saved.available && !item.message
                    ? HANDLE_COPY.detail
                    : detailFor(item)
            }
            detailShown={TRANSFER_STATES_NEEDING_USER.includes(item.state)}
            title={grouped ? filesTitle(item) : name}
            caption={caption}
            progress={
                terminal || remote
                    ? undefined
                    : {
                          percent,
                          indeterminate: INDETERMINATE.includes(item.state),
                          tone: item.state === "paused" ? "paused" : "active",
                          label: `${PANEL_COPY.sentLabel}: ${name}`,
                          valueText: `${percent} percent, ${formatBytes(done)} of ${formatBytes(
                              total
                          )}`,
                      }
            }
            actions={rowActions.actions}
            menu={rowActions.menu}
            menuName={name}
            variant={variant}
            hiddenControls={
                <>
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
                    <EndUploadDialog
                        action={ending}
                        item={item}
                        onClose={() => setEnding(null)}
                        onConfirm={runEnding}
                    />
                    {failedFiles.length > 0 && (
                        <FailedFilesDialog
                            open={allFailedOpen}
                            onOpenChange={setAllFailedOpen}
                            entries={failedFilesOf(item)}
                        />
                    )}
                    {reservedSegments.length > 0 && (
                        <FailedFilesDialog
                            open={reservedOpen}
                            onOpenChange={setReservedOpen}
                            entries={reservedFolderFilesOf(item)}
                            title={RESERVED_FOLDER_COPY.title}
                            fileBaseName="reserved-folder-files"
                            tone="info"
                        />
                    )}
                </>
            }
        >
            {failedFiles.length > 0 ? (
                <div className="flex flex-col gap-1 text-xs text-vams-error">
                    {failedFiles.slice(0, TRANSFER_ROW_FAILED_FILES_SHOWN).map((file) => (
                        <div
                            key={file.relativeKey}
                            data-testid="transfer-failed-file"
                            className="break-words"
                        >
                            {displayPath(file.relativeKey)}:{" "}
                            {file.error || PANEL_COPY.failedFallback}
                        </div>
                    ))}
                    {failedFiles.length > TRANSFER_ROW_FAILED_FILES_SHOWN && (
                        <div>
                            {PANEL_COPY.andMore(
                                failedFiles.length - TRANSFER_ROW_FAILED_FILES_SHOWN
                            )}
                        </div>
                    )}
                    {/* The whole list stays reachable from the row after any toast is gone. */}
                    <ShowAllFailedButton
                        count={failedFiles.length}
                        onClick={() => setAllFailedOpen(true)}
                    />
                </div>
            ) : item.state === "succeeded" && (item.filesNotLaunchedByTriggers ?? 0) > 0 ? (
                <p
                    data-testid="transfer-files-not-launched"
                    className="text-xs text-text-secondary"
                >
                    {PANEL_COPY.filesNotLaunched(item.filesNotLaunchedByTriggers ?? 0)}
                </p>
            ) : item.state === "needsFiles" ? (
                <p
                    aria-live="polite"
                    data-testid="transfer-saved-note"
                    className="text-xs text-vams-warning empty:hidden"
                >
                    {saved.note}
                </p>
            ) : null}
            {/* Stored files the server said are not indexed or auto-processed (#1528): information, not an error. */}
            {reservedSegments.length > 0 && (
                <div
                    className="flex flex-col gap-1 text-xs text-text-secondary"
                    data-testid="transfer-reserved-notice"
                >
                    <p className="m-0 break-words">{reservedFolderNotice(reservedSegments)}</p>
                    <ShowAllFailedButton
                        count={reservedSegments.length}
                        onClick={() => setReservedOpen(true)}
                        label={RESERVED_FOLDER_COPY.showAll(reservedSegments.length)}
                        testId="reserved-files-show-all"
                    />
                </div>
            )}
        </TransferRow>
    );
};

export default UploadRow;
