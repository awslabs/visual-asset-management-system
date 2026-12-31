/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    UPLOAD_INCOMPLETE_DISMISSED_KEY,
    UPLOAD_INCOMPLETE_MAX_DISMISSED,
} from "../common/constants/transfers";
import { listUploadSessions } from "../services/UploadSessionService";
import { currentUserKey } from "./index";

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
    /** When the session ended, as the API reports it (cancelled, completed, last updated or expiry time). */
    endedAt?: string;
}

const MAX_DISMISSED = UPLOAD_INCOMPLETE_MAX_DISMISSED;

/**
 * The storage key for the signed-in user: dismissals are kept per user, so a second person on the same
 * browser does not inherit them. Empty when nobody is signed in, and then nothing is stored or read.
 */
function dismissedKey(): string {
    const user = currentUserKey();
    return user ? `${UPLOAD_INCOMPLETE_DISMISSED_KEY}.${encodeURIComponent(user)}` : "";
}

function readDismissed(): string[] {
    const key = dismissedKey();
    if (!key) return [];
    try {
        const parsed = JSON.parse(window.localStorage.getItem(key) || "[]");
        return Array.isArray(parsed) ? parsed.filter((id) => typeof id === "string") : [];
    } catch {
        return [];
    }
}

/** Whether the user dismissed the warning for this session id. Only session ids are stored. */
export function isUploadIncompleteDismissed(uploadId: string): boolean {
    return !!uploadId && readDismissed().includes(uploadId);
}

/** Remember, in this browser, that the user dismissed the warning for this session id. */
export function dismissUploadIncomplete(uploadId: string): void {
    const key = dismissedKey();
    if (!uploadId || !key) return;
    try {
        const ids = readDismissed().filter((id) => id !== uploadId);
        ids.push(uploadId);
        window.localStorage.setItem(key, JSON.stringify(ids.slice(-MAX_DISMISSED)));
    } catch {
        // Storage can be unavailable; the warning then returns on the next visit.
    }
}

/**
 * True when the asset's current version was created after the session ended, so files landed since:
 * the warning no longer applies. Both times come from the API (the session view and the asset record).
 * An unreadable time never hides the warning.
 */
export function filesLandedAfter(incomplete: UploadIncomplete, currentVersionAt?: string): boolean {
    const landed = Date.parse(currentVersionAt ?? "");
    const ended = Date.parse(incomplete.endedAt ?? "");
    return Number.isFinite(landed) && Number.isFinite(ended) && landed > ended;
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
        const answer = await listUploadSessions({ databaseId, assetId, pageSize: 1 });
        if (answer[0] === false) return null;
        const response = answer[1];
        const newest = Array.isArray(response?.sessions) ? response.sessions[0] : undefined;
        if (
            !newest ||
            !(INCOMPLETE_SESSION_STATUSES as readonly string[]).includes(newest.status)
        ) {
            return null;
        }
        return {
            uploadId: String(newest.uploadId ?? ""),
            status: newest.status as IncompleteStatus,
            cancelledReason: newest.cancelledReason,
            endedAt:
                newest.cancelledAt || newest.completedAt || newest.updatedAt || newest.expiresAt,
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
