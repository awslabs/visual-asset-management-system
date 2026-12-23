/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/** Names and limits of the transfer queue (#1528), kept here with the app's other constants. */

/** The BroadcastChannel and IndexedDB database the tabs of one browser share. */
export const TRANSFERS_CHANNEL_NAME = "vams-transfers";
export const TRANSFERS_DB_NAME = "vams-transfers";

/** Concurrent part uploads in one tab: where it starts, and the floor and ceiling it adapts between. */
export const DEFAULT_STREAMS = 6;
export const MIN_STREAMS = 2;
export const MAX_STREAMS = 8;

/** Failed files a Transfers row names before it says "and N more". */
export const TRANSFER_ROW_FAILED_FILES_SHOWN = 3;

/** Window the panel averages byte progress over to show the speed and the time left. */
export const TRANSFER_SPEED_WINDOW_MS = 10_000;
