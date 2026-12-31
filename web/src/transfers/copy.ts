/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import Synonyms from "../synonyms";
import type { TransferItem, TransferState } from "./types";

export interface StateCopy {
    /** Short label for the status indicator. */
    label: string;
    /** One sentence naming the cause and what the user can do. */
    detail: string;
    indicator:
        | "pending"
        | "in-progress"
        | "loading"
        | "stopped"
        | "warning"
        | "error"
        | "success"
        | "info";
}

/** Copy for every state. Each names the cause and the action. */
export const STATE_COPY: Record<TransferState, StateCopy> = {
    queued: {
        label: "Queued",
        detail: "Waiting for a free upload slot. It starts on its own.",
        indicator: "pending",
    },
    preparing: {
        label: "Preparing",
        detail: "Registering the files with the server. Keep this tab open.",
        indicator: "loading",
    },
    active: {
        label: "Uploading",
        detail: "Sending files. You can leave this page; keep the tab open.",
        indicator: "in-progress",
    },
    retrying: {
        label: "Retrying",
        detail: "A part did not go through. It is being sent again after a short wait.",
        indicator: "warning",
    },
    paused: {
        label: "Paused",
        detail: "You paused this upload. Choose Resume to continue where it stopped.",
        indicator: "stopped",
    },
    offline: {
        label: "Offline",
        detail: "This device is offline. The upload continues when the connection returns.",
        indicator: "warning",
    },
    needsFiles: {
        label: "Needs files",
        detail: "This tab was reloaded, so the browser no longer has the files. Choose the same files again to continue.",
        indicator: "warning",
    },
    signInRequired: {
        label: "Sign in required",
        detail: "Your sign-in expired. Sign in again, then choose Resume. The upload keeps its place.",
        indicator: "warning",
    },
    finalizing: {
        label: "Finalizing",
        detail: `All files are sent. The server is adding them to the ${Synonyms.asset}.`,
        indicator: "loading",
    },
    succeeded: {
        label: "Complete",
        detail: `All files were added to the ${Synonyms.asset}.`,
        indicator: "success",
    },
    failed: {
        label: "Failed",
        detail: "Some files did not upload. Choose Resume to try them again, or cancel the upload.",
        indicator: "error",
    },
    cancelled: {
        label: "Cancelled",
        detail: `This upload was cancelled. Files already added stay in the ${Synonyms.asset}. Upload again to retry.`,
        indicator: "stopped",
    },
    expired: {
        label: "Expired",
        detail: "This upload session expired before it finished. Start the upload again.",
        indicator: "error",
    },
};

/** Text for reopening the files a transfer started from (Chromium, #2932). */
export const HANDLE_COPY = {
    action: "Allow access and continue",
    detail: "This tab was reloaded. This browser kept the folder or files you chose: allow access to continue the upload.",
    denied: "Access was not allowed. Choose Allow access and continue again and allow it, or choose the files again.",
    stale: "The saved files or folder could not be opened. They may have been moved or removed. Choose the files again.",
} as const;

/** The prompt after a reload stopped uploads (#1528, owner UAT): one action for every saved upload. */
export const RELOAD_COPY = {
    title: (count: number) =>
        count === 1
            ? "1 upload stopped when the page reloaded"
            : `${count} uploads stopped when the page reloaded`,
    access: "This browser kept the files you chose. Allow access once to continue every upload that has them.",
    choose: "Choose files to continue on each upload below. Files are matched by path and size.",
    continued: (count: number) =>
        count === 1 ? "1 upload continued on its own." : `${count} uploads continued on their own.`,
    close: "Close this message",
} as const;

/** Shown when another VAMS tab holds this tab's transfer storage back (#2932). */
export const STORAGE_BLOCKED_COPY = {
    header: "Close your other VAMS tabs",
    body: "Another VAMS tab is still using an older version of the browser storage for transfers. Uploads in this tab still run, but they cannot be resumed after a reload. Close the other VAMS tabs, then reload this one.",
} as const;

/** A file's path as the user reads it: the stored key starts with a slash, which is not shown. */
export function displayPath(relativeKey: string): string {
    return relativeKey.replace(/^\/+/, "");
}

/** What the server refused a file for, in words. `segment` names the reserved folder with `reservedPath`. */
export function refusalMessage(reason?: string, segment?: string): string {
    switch (reason) {
        case "reservedPath":
            // Below the asset a reserved folder name is allowed with a notice (#1528); a refusal means the
            // path would land in a system folder of the bucket, or names one where VAMS keeps its own data.
            return segment
                ? `The folder name '${segment}' is reserved for system data. Rename the folder or upload without it.`
                : "This file path is reserved for system data.";
        case "blockedFileType":
            return "This file type is not allowed.";
        case "previewExtension":
            return "This preview file type is not allowed.";
        case "extensionNotAllowed":
            return `The ${Synonyms.database} does not accept this file type.`;
        case "invalidPath":
        case "sharedLocation":
        case "nestedAssetPath":
            return "This file path is not allowed.";
        case "keyTooLong":
            return "This file path is too long.";
        case "sessionLimit":
            return "This upload is at its file limit. Upload the rest in a new upload.";
        default:
            return reason
                ? `The server refused this file (${reason}).`
                : "The server refused this file.";
    }
}

/** The detail line for an item: its own cause when it has one, else the state's copy. */
export function detailFor(item: TransferItem): string {
    return item.message || STATE_COPY[item.state].detail;
}

/** Title of the Transfers page (#/transfers) and its profile-menu entry. */
export const TRANSFERS_PAGE_TITLE = "Transfers";

/** Text of the Transfers page: its Uploads and Downloads segments. */
export const TRANSFERS_PAGE_COPY = {
    description:
        "Your uploads and downloads in this browser, and your Processed Download Queue. Keep this browser tab open while a transfer runs.",
    activeDownloadsTitle: "Active downloads",
    activeDownloadsHelp: "Downloads this browser tab is running.",
    processedHelp:
        "Downloads the server prepares for you, such as zip archives of files. Download each one when it is ready.",
    disabledTitle: "Transfers are not available",
    disabled: "Resumable uploads are not enabled for this deployment.",
    segmentsLabel: "Transfer types",
    uploadsLabel: "Uploads",
    downloadsLabel: "Downloads",
    uploadsEmptyTitle: "No uploads",
    downloadsEmptyTitle: "No downloads",
    uploadsEmpty: `Files you upload to the ${Synonyms.asset} appear here while they send and after they finish, until you dismiss them.`,
    downloadsEmpty:
        "Files downloaded straight from the browser are handled by the browser's own download list. Prepared archives are in the Processed Download Queue below.",
    downloadsLimited:
        "This list shows only downloads this tab started and tracks. Large streaming downloads are not tracked here yet.",
} as const;

/** The upload forms' "how files are added" option group (#1528, owner UAT). */
export const COMPLETION_MODE_COPY = {
    legend: "How files are added",
    holdUntilComplete: {
        label: "Use an upload session (recommended)",
        help: `Files are added to the ${Synonyms.asset} together when every file has uploaded. Nothing changes in the ${Synonyms.asset} until then.`,
    },
    autoMove: {
        label: `Add each file to the ${Synonyms.asset} as it finishes`,
        help: `Each file appears in the ${Synonyms.asset} as soon as it has uploaded, while the rest are still sending.`,
    },
} as const;

/** Words of the redesigned file-selection step and the review step (#1528, owner UAT 2026-12-30). */
export const UPLOAD_FORM_COPY = {
    selectFilesStep: "Select Files to Upload",
    stepHelp: "Optional. Add files or a folder, or continue without files.",
    dropAreaTitle: "Choose what to upload",
    learnMore: "Learn more",
    learnMoreHide: "Hide details",
    filesSection: "Selected files",
    moreOptions: "More options",
    moreOptionsSummary: "Overall preview image and preview file rules",
    showErrors: "Show errors",
    previous: "Previous",
    cancel: "Cancel",
    next: "Next",
    createAndUpload: `Create and Upload ${Synonyms.Asset}`,
    reviewTitle: "Review and upload",
    reviewHelp: "Check everything below. Choose Edit on a section to change it.",
    edit: "Edit",
    /** The file list opens collapsed above this many files. */
    listCollapsedAbove: 20,
    /** Rows of a review table per page (metadata fields, linked assets). */
    reviewPageSize: 10,
    reviewCount: (count: number) => `${count} ${count === 1 ? "item" : "items"}`,
} as const;

/** The action row above an upload form's file list: the count and size of the selection. */
export function selectionSummary(count: number, bytes: string): string {
    return `${count} ${count === 1 ? "file" : "files"}, ${bytes}`;
}

/** Words of the Transfers panel and its toasts. Entity names come from Synonyms (web/CLAUDE.md 9.4). */
export const PANEL_COPY = {
    title: "Transfers",
    close: "Close transfers",
    emptyTitle: "No transfers",
    emptyBody: `Files you upload to or download from the ${Synonyms.asset} appear here while they run.`,
    loadingTitle: "Loading transfers",
    errorTitle: "Transfers could not be loaded",
    errorBody: "Your transfers could not be read from this browser. Reload the page to try again.",
    retry: "Reload",
    aggregateLabel: "All transfers in progress",
    inProgress: (count: number) => `${count} in progress`,
    columns: {
        name: "Name",
        status: "Status",
        progress: "Progress",
        size: "Size",
        actions: "Actions",
    },
    uploadCount: (count: number) => `${count} uploads`,
    fileCount: (count: number) => `${count} ${count === 1 ? "file" : "files"}`,
    sentLabel: "Sent",
    offlineRate: "Offline",
    andMore: (count: number) => `and ${count} more`,
    showAll: (count: number) => `Show all ${count} on the ${TRANSFERS_PAGE_TITLE} page`,
    shownOf: (shown: number, total: number) => `Showing the ${shown} most recent of ${total}`,
    failedFallback: "Failed",
    noResume: "The server does not allow resuming this upload.",
    noCancel: "The server does not allow cancelling this upload.",
    noUploadAgain: `The server does not allow a new upload for this ${Synonyms.asset}.`,
    remote: {
        label: "Started on another device",
        detail: "This upload was started in the command line or in another browser. Choose the same files or folder to continue it; only the files the server is missing are sent.",
        choose: "Choose files to continue",
        chooseFolder: "Choose a folder to continue",
        expires: (when: string) => `Expires ${when}`,
        filesSent: (done: number, total: number) => `${done} of ${total} files on the server`,
        unreadable: "The files of this upload could not be read. Try again.",
    },
    startAgain: "Start again",
    chooseFiles: "Choose files",
    toast: {
        succeeded: "Upload complete",
        failed: "Upload failed",
        cancelled: "Upload cancelled",
        expired: "Upload expired",
    },
} as const;

/** Words of the full failed-files list (dialog), its actions and its trigger. */
export const FAILED_FILES_COPY = {
    title: "Files that did not upload",
    showAll: (count: number) => `Show all ${count} failed files`,
    count: (shown: number, total: number) =>
        shown === total
            ? `${total} ${total === 1 ? "file" : "files"}`
            : `${shown} of ${total} files`,
    search: "Search failed files",
    searchPlaceholder: "Filter by path or reason",
    noMatch: "No failed file matches the filter.",
    copy: "Copy list",
    copied: "List copied",
    copyFailed: "The list could not be copied. Download it instead.",
    downloadCsv: "Download CSV",
    downloadText: "Download text",
    close: "Close",
    columns: { path: "File", reason: "Reason" },
} as const;

/** Words of the failed row's actions (#1528, owner UAT). */
export const FAILED_ACTIONS_COPY = {
    retry: "Retry failed files",
    submit: "Submit with the failed files left out",
    abort: "Abort upload session",
    dismiss: "Dismiss",
    keep: "Keep the upload",
    cannotUndo: "This cannot be undone.",
} as const;

export type EndingAction = "submit" | "abort" | "dismiss";

/** Shown in the confirmation of an ending action while the server's file states are read. */
export const ENDING_CHECKING_COPY = `Checking which files are already in the ${Synonyms.asset}...`;

/** What the confirmation of an ending action says: the title, the sentences, the confirm button. */
export interface EndingCopy {
    title: string;
    lines: string[];
    confirm: string;
    danger: boolean;
}

function filesWord(count: number): string {
    return `${count} ${count === 1 ? "file" : "files"}`;
}

/**
 * The confirmation of Submit, Abort and Dismiss. It says plainly that this is an upload session, the
 * completion mode and so whether files already landed in the asset, what is discarded and, for the
 * ending actions, that it cannot be undone. Counts come from the item's own file states.
 */
export function endingCopy(action: EndingAction, item: TransferItem): EndingCopy {
    const total = item.files.length;
    const landed = item.files.filter((file) => file.state === "done").length;
    const staged = item.files.filter((file) => file.state === "uploaded").length;
    const failed = item.files.filter((file) => file.state === "failed").length;
    const held = item.completionMode === "holdUntilComplete";
    const kind = item.sessionId
        ? held
            ? `This is an upload session that adds its files to the ${Synonyms.asset} when the whole session completes.`
            : `This is an upload session that adds each file to the ${Synonyms.asset} as it finishes.`
        : `This upload has not started a session on the server yet, so nothing has been sent.`;
    const inAsset = held
        ? `Nothing has been added to the ${Synonyms.asset} yet.`
        : `${landed} of ${total} files are already in the ${Synonyms.asset} and stay there.`;
    const waiting = `${filesWord(staged)} still waiting ${staged === 1 ? "is" : "are"} added`;
    const closing = staged ? `${waiting}, and the session closes.` : "The session closes.";
    if (action === "submit") {
        return {
            title: FAILED_ACTIONS_COPY.submit,
            lines: [
                kind,
                held
                    ? `The ${filesWord(staged + landed)} that uploaded ${
                          staged + landed === 1 ? "is" : "are"
                      } added to the ${Synonyms.asset} now.`
                    : `${inAsset} ${closing}`,
                `The ${filesWord(failed)} that failed ${
                    failed === 1 ? "is" : "are"
                } left out, and any parts of ${
                    failed === 1 ? "it" : "them"
                } already sent are discarded.`,
                FAILED_ACTIONS_COPY.cannotUndo,
            ],
            confirm: "Submit",
            danger: false,
        };
    }
    if (action === "abort") {
        return {
            title: FAILED_ACTIONS_COPY.abort,
            lines: [
                kind,
                inAsset,
                held
                    ? `The ${filesWord(staged)} uploaded so far ${
                          staged === 1 ? "is" : "are"
                      } discarded, and nothing is added.`
                    : `The files not yet in the ${Synonyms.asset} are discarded.`,
                FAILED_ACTIONS_COPY.cannotUndo,
            ],
            confirm: "Abort upload",
            danger: true,
        };
    }
    return {
        title: "Dismiss this upload",
        lines: [
            "Dismiss only hides the row in this browser. It does not abort or complete the upload session on the server.",
            held
                ? `Nothing has been added to the ${Synonyms.asset}; the uploaded files stay staged until the session expires.`
                : `${landed} of ${total} files are already in the ${Synonyms.asset} and stay there.`,
            "To end the session, abort it or submit it instead.",
        ],
        confirm: "Dismiss",
        danger: false,
    };
}

/**
 * The name a row shows for its asset: the asset's name when it is known, else the id with the
 * Synonyms word, so a bare id never reads as the name.
 */
export function assetDisplayName(item: { assetLabel?: string; assetId: string }): string {
    return item.assetLabel || `${Synonyms.asset} ${item.assetId}`;
}
