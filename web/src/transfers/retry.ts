/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * How long one part keeps being retried, counted from its first failure, before the file fails and
 * the user is asked to resume. About three minutes rides out a cut or a flaky link. Each wait stays
 * between RETRY_MIN_MS and RETRY_MAX_MS, so a part never retries more than once a second.
 */
export const PART_RETRY_WINDOW_MS = 180_000;
/** A hard stop on retries of one part, a backstop that the window normally reaches first. */
export const MAX_PART_RETRIES = 40;
export const RETRY_MIN_MS = 1_000;
export const RETRY_MAX_MS = 30_000;

/**
 * Full-jitter delay before retry number `attempt` (1 for the first retry): a uniform pick between the
 * floor and the exponential ceiling, so tabs and parts that failed together do not retry together.
 * `random` is injected for tests.
 */
export function fullJitterDelay(attempt: number, random: () => number = Math.random): number {
    const exponent = Math.min(Math.max(attempt, 1), 16);
    const ceiling = Math.min(RETRY_MAX_MS, RETRY_MIN_MS * 2 ** exponent);
    return Math.round(RETRY_MIN_MS + random() * (ceiling - RETRY_MIN_MS));
}

/** How a failed part PUT is handled. */
export type PartFailureKind =
    /** The connection failed or timed out. Retry. */
    | "network"
    /** S3 answered 5xx or SlowDown. Retry and slow down. */
    | "throttle"
    /** The URL was refused (403, expired). Ask for a fresh one, then retry. */
    | "urlRefused"
    /** The request itself is wrong (other 4xx). Do not retry. */
    | "fatal"
    /** The user paused or cancelled. */
    | "aborted";

export class PartUploadError extends Error {
    kind: PartFailureKind;
    status: number;
    constructor(kind: PartFailureKind, status: number) {
        // The message never names the URL: a presigned query string is a credential.
        super(`Part upload failed (${kind}${status ? `, HTTP ${status}` : ""})`);
        this.name = "PartUploadError";
        this.kind = kind;
        this.status = status;
    }
}

export function classifyStatus(status: number): PartFailureKind {
    if (status === 403) return "urlRefused";
    if (status === 408 || status === 429 || status >= 500) return "throttle";
    return "fatal";
}

export function isRetryable(kind: PartFailureKind): boolean {
    return kind === "network" || kind === "throttle" || kind === "urlRefused";
}

/** Remove a query string and fragment from any text before it reaches a log or the UI. */
export function stripQuery(text: string): string {
    return String(text).replace(/(https?:\/\/[^\s?#"']*)[?#][^\s"']*/gi, "$1");
}
