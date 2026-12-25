/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Names and limits of the uploadSession workflow trigger (#2936, part of #1528). The API owns every
 * rule here and decides; the form repeats them only so it can say why before the request does.
 */

/** The trigger type: starts a workflow once when an upload session completes. */
export const UPLOAD_SESSION_TRIGGER_TYPE = "uploadSession";
/** The trigger type that starts a workflow as each file lands. */
export const FILE_UPLOAD_TRIGGER_TYPE = "fileUpload";

/** The deployment switch the uploadSession trigger exists under. */
export const UPLOAD_SESSION_TRIGGER_FEATURE = "UPLOADSESSIONS";

export const UPLOAD_SESSION_FILE_MATCH_MODES = ["any", "all"] as const;
export type UploadSessionFileMatchMode = (typeof UPLOAD_SESSION_FILE_MATCH_MODES)[number];

export const UPLOAD_SESSION_OUTCOMES = ["any", "completed", "completedWithSkips"] as const;
export type UploadSessionOutcome = (typeof UPLOAD_SESSION_OUTCOMES)[number];

/** The largest count or byte limit the API accepts (2^53 - 1, the largest integer JSON holds exactly). */
export const UPLOAD_SESSION_TRIGGER_MAX_LIMIT = 9007199254740991;

/** The characters the API takes in `assetNamePattern`: plain name characters with `*` and `?`. */
export const UPLOAD_SESSION_ASSET_NAME_PATTERN = /^[A-Za-z0-9 _.*?-]{1,256}$/;
export const UPLOAD_SESSION_ASSET_NAME_PATTERN_MAX_LENGTH = 256;

/** A trigger launches at most this many runs for one session; files beyond that are not launched. */
export const UPLOAD_SESSION_TRIGGER_MAX_RUNS = 100;

/**
 * The units the total-size limits are entered in. Binary multiples (1 KB = 1,024 bytes), as the Search
 * page's size filter and the file size display use; the API takes and stores bytes.
 */
export const UPLOAD_SESSION_SIZE_UNITS = [
    { unit: "B", bytes: 1 },
    { unit: "KB", bytes: 1024 },
    { unit: "MB", bytes: 1024 ** 2 },
    { unit: "GB", bytes: 1024 ** 3 },
    { unit: "TB", bytes: 1024 ** 4 },
] as const;
export type UploadSessionSizeUnit = (typeof UPLOAD_SESSION_SIZE_UNITS)[number]["unit"];
