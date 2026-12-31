/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import type { TransferState } from "../../transfers/types";

/** Names and limits of the transfer queue (#1528), kept here with the app's other constants. */

/** The BroadcastChannel and IndexedDB database the tabs of one browser share. */
export const TRANSFERS_CHANNEL_NAME = "vams-transfers";
export const TRANSFERS_DB_NAME = "vams-transfers";

/** Concurrent part uploads in one tab: where it starts, and the floor and ceiling it adapts between. */
export const DEFAULT_STREAMS = 6;
export const MIN_STREAMS = 2;
export const MAX_STREAMS = 8;

/** More loose-file handles than this are not saved: the user chooses the files again (#2932). */
export const MAX_LOOSE_FILE_HANDLES = 100;
/** A saved file handle with no stored transfer is removed once it is older than this (#2932). */
export const ORPHAN_HANDLE_MS = 10 * 60_000;

/** Where the browser remembers the upload sessions whose "Upload incomplete" warning was dismissed (#2998). */
export const UPLOAD_INCOMPLETE_DISMISSED_KEY = "vams.uploadIncomplete.dismissed";
export const UPLOAD_INCOMPLETE_MAX_DISMISSED = 100;

/** Per-user key of the last "how files are added" choice of the upload forms (#1528, owner UAT). */
export const UPLOAD_COMPLETION_MODE_KEY = "vams.uploadCompletionMode";

/**
 * How long the create of an upload session may keep trying when the server answers 429, 503 or a
 * transient error: at most 3 calls and about 10 seconds of waiting, Retry-After included (#2998).
 */
export const SESSION_CREATE_BOUND = { maxAttempts: 3, maxWaitMs: 10_000 } as const;

/**
 * Rows the top-bar Transfers panel lists at most (owner UAT 2026-12-31): the uploads still running first,
 * then the most recently finished. The Transfers page lists every upload.
 */
export const TRANSFER_PANEL_MAX_ROWS = 50;

/** Web route of the Transfers page. */
export const TRANSFERS_PAGE_PATH = "/transfers";
/**
 * Query parameter of the Transfers page that opens a part of it (`#/transfers/?view=processed`): the
 * Processed Download Queue under Downloads. The old `#/zipdownloads/` page sends its visitors here.
 */
export const TRANSFERS_VIEW_PARAM = "view";
export const TRANSFERS_VIEW_PROCESSED = "processed";

/** Failed files a Transfers row names before it says "and N more". */
export const TRANSFER_ROW_FAILED_FILES_SHOWN = 3;

/** Window the panel averages byte progress over to show the speed and the time left. */
export const TRANSFER_SPEED_WINDOW_MS = 10_000;

/**
 * States whose explanation a row shows as its own line, because the user can or must act. The other
 * states rely on the pill; their full sentence is the pill's tooltip and the live region text.
 * A transfer interrupted by a reload is in `needsFiles`.
 */
export const TRANSFER_STATES_NEEDING_USER: readonly TransferState[] = [
    "retrying",
    "paused",
    "offline",
    "needsFiles",
    "signInRequired",
    "failed",
    "expired",
];

/** The session list is read again at most this often when a page or the panel asks for it (#1528). */
export const REMOTE_SESSIONS_MIN_REFRESH_MS = 30_000;
