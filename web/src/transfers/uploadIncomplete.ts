/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { apiClient } from "../services/apiClient";

/** Session states that end without every file in the asset. The API reports them; the client never derives them. */
export const INCOMPLETE_SESSION_STATUSES = [
    "CANCELLED",
    "EXPIRING",
    "EXPIRED",
    "FAILED",
    "COMPLETED_WITH_ERRORS",
] as const;

export type IncompleteStatus = (typeof INCOMPLETE_SESSION_STATUSES)[number];

export interface UploadIncomplete {
    uploadId: string;
    status: IncompleteStatus;
    /** Set by the API when the requester cancelled the session. */
    cancelledReason?: string;
}

/**
 * The newest upload session the caller started for an asset, when it ended without all of its files.
 * Reads `GET /uploads/sessions` (the caller's own sessions, newest first), so another user's sessions
 * never show. Answers `null` when the newest session is open, completing or completed, when there is
 * none, and when the call is refused or fails: the indication is advisory and the page never depends on it.
 */
export async function fetchUploadIncomplete(
    databaseId: string,
    assetId: string
): Promise<UploadIncomplete | null> {
    if (!databaseId || !assetId) return null;
    try {
        const response = await apiClient.get("uploads/sessions", {
            queryStringParameters: { databaseId, assetId, pageSize: "1" },
        });
        const newest = Array.isArray(response?.sessions) ? response.sessions[0] : undefined;
        if (
            !newest ||
            !(INCOMPLETE_SESSION_STATUSES as readonly string[]).includes(newest.status)
        ) {
            return null;
        }
        return {
            uploadId: String(newest.uploadId ?? ""),
            status: newest.status,
            cancelledReason: newest.cancelledReason,
        };
    } catch {
        return null;
    }
}

/** The sentence under the "Upload incomplete" header, by the API's session status. */
export function uploadIncompleteText(incomplete: UploadIncomplete, noun: string): string {
    switch (incomplete.status) {
        case "CANCELLED":
            return `An upload to this ${noun} was cancelled before it finished, so files may be missing. Add the missing files from the File Manager.`;
        case "EXPIRING":
        case "EXPIRED":
            return `An upload to this ${noun} expired before it finished, so files may be missing. Add the missing files from the File Manager.`;
        case "COMPLETED_WITH_ERRORS":
            return `An upload to this ${noun} finished with errors, so some files are missing. Add them again from the File Manager.`;
        default:
            return `An upload to this ${noun} failed, so files may be missing. Add the missing files from the File Manager.`;
    }
}
