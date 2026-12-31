/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { isNetworkFailure } from "../services/networkFailure";
import { fullJitterDelay } from "./retry";

/** The server's advertised client rate is used at this share, to leave room for other callers. */
export const RATE_SAFETY = 0.8;
export const DEFAULT_REQUESTS_PER_SECOND = 5;
/** API attempts after the first one when the server answers 429 or 503. */
export const MAX_API_RETRIES = 10;
/** Attempts after the first one for a transient 500, 502, 504 or network error. */
export const MAX_TRANSIENT_RETRIES = 4;
const MAX_SLOWDOWN = 8;

export interface PacerOptions {
    requestsPerSecond?: number;
    now?: () => number;
    sleep?: (ms: number) => Promise<void>;
}

/**
 * Spaces the queue's API calls at the server's `clientRequestsPerSecond`, shared with the other tabs
 * that are transferring. A 429 or 503 pauses every caller for the server's Retry-After and slows the
 * pace; each answered call speeds it up again. This is separate from the part retries: a rate-limited
 * API call is never a failed part.
 */
export class ApiPacer {
    private rate: number;
    private nextAt = 0;
    private pausedUntil = 0;
    private slowdown = 1;
    private divisor: () => number = () => 1;
    private now: () => number;
    private sleep: (ms: number) => Promise<void>;

    constructor(options: PacerOptions = {}) {
        this.rate = options.requestsPerSecond ?? DEFAULT_REQUESTS_PER_SECOND;
        this.now = options.now ?? (() => Date.now());
        this.sleep = options.sleep ?? ((ms) => new Promise((resolve) => setTimeout(resolve, ms)));
    }

    /** The server's rate, from /secure-config or the create response. Ignored when not a positive number. */
    setRate(requestsPerSecond: unknown): void {
        if (typeof requestsPerSecond === "number" && requestsPerSecond > 0) {
            this.rate = requestsPerSecond;
        }
    }

    /** How many tabs share the rate. */
    setDivisor(fn: () => number): void {
        this.divisor = fn;
    }

    get intervalMs(): number {
        const share = (this.rate * RATE_SAFETY) / Math.max(1, this.divisor());
        return (1000 / Math.max(0.1, share)) * this.slowdown;
    }

    /** Wait for this call's turn. */
    async take(): Promise<void> {
        for (;;) {
            const now = this.now();
            const wait = Math.max(this.nextAt, this.pausedUntil) - now;
            if (wait <= 0) {
                this.nextAt = Math.max(now, this.nextAt) + this.intervalMs;
                return;
            }
            await this.sleep(wait);
        }
    }

    /** The server answered normally. */
    success(): void {
        this.slowdown = Math.max(1, this.slowdown * 0.9);
    }

    /** The server limited the caller: pause everyone for `ms` and slow the pace. */
    limited(ms: number): void {
        this.pausedUntil = Math.max(this.pausedUntil, this.now() + ms);
        this.slowdown = Math.min(MAX_SLOWDOWN, this.slowdown * 2);
    }
}

function statusOf(error: unknown): number {
    return typeof (error as any)?.status === "number" ? (error as any).status : 0;
}

/**
 * Run an API call at the pacer's pace. A 429 or 503 waits for the server's Retry-After (at least a
 * jittered backoff) and asks again, up to MAX_API_RETRIES times; any other error passes through.
 */
/** Answers that are worth asking again for a call that is safe to repeat. Other 4xx answers are final. */
const TRANSIENT_STATUSES = [500, 502, 504];

export interface PacedCallOptions {
    sleep?: (ms: number) => Promise<void>;
    random?: () => number;
    /**
     * A bound for a call that must not keep a person waiting (the create of an upload session, while a
     * page says "Creating..."): at most this many calls in all, and at most this long spent waiting
     * between them. When either would be passed, the last error is thrown. The server's Retry-After
     * counts as waiting time, so an answer that asks for longer ends the call at once.
     */
    bound?: { maxAttempts: number; maxWaitMs: number };
}

export async function pacedCall<T>(
    pacer: ApiPacer,
    call: () => Promise<T>,
    options: PacedCallOptions = {}
): Promise<T> {
    const sleep = options.sleep ?? ((ms: number) => new Promise<void>((r) => setTimeout(r, ms)));
    let transient = 0;
    let waited = 0;
    /** Whether the bound (when set) lets another call follow a wait of `ms`. */
    const within = (attempt: number, ms: number) =>
        !options.bound ||
        (attempt < options.bound.maxAttempts && waited + ms <= options.bound.maxWaitMs);
    for (let attempt = 1; ; attempt++) {
        await pacer.take();
        try {
            const result = await call();
            pacer.success();
            return result;
        } catch (error) {
            const status = statusOf(error);
            // A transient server error or a dropped connection: every call of the queue can be repeated
            // (creates carry a client request id, registers and completes are idempotent). A few tries
            // with a jittered backoff, then the item ends Failed and resumable.
            if (TRANSIENT_STATUSES.includes(status) || (status === 0 && isNetworkFailure(error))) {
                transient += 1;
                if (transient > MAX_TRANSIENT_RETRIES) throw error;
                const backoff = fullJitterDelay(transient, options.random);
                if (!within(attempt, backoff)) throw error;
                waited += backoff;
                await sleep(backoff);
                continue;
            }
            if ((status !== 429 && status !== 503) || attempt > MAX_API_RETRIES) throw error;
            const retryAfter = Number((error as any)?.retryAfterMs) || 0;
            const wait = Math.max(retryAfter, fullJitterDelay(attempt, options.random));
            if (!within(attempt, wait)) throw error;
            waited += wait;
            pacer.limited(wait);
            await sleep(wait);
        }
    }
}
