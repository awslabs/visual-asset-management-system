/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { DEFAULT_STREAMS, MAX_STREAMS, MIN_STREAMS } from "../common/constants/transfers";

export { DEFAULT_STREAMS, MAX_STREAMS, MIN_STREAMS };
/** Consecutive successful parts that earn one more stream. */
export const GROW_AFTER_SUCCESSES = 8;

type Waiter = { resolve: (release: () => void) => void };

/**
 * One scheduler for every part PUT in the tab. It holds a number of streams that grows by one after a
 * run of successes and halves after a throttling or network failure (AIMD), between MIN_STREAMS and
 * MAX_STREAMS. Waiters are served in order, so earlier transfers finish first. `setCeiling()` lets the
 * cross-tab coordinator lower the number this tab may use without changing what it has learned.
 */
export class StreamScheduler {
    private learned: number;
    private running = 0;
    private waiters: Waiter[] = [];
    private successes = 0;
    private paused = false;
    private ceilingFn: () => number = () => MAX_STREAMS;
    private listeners = new Set<() => void>();

    constructor(initial: number = DEFAULT_STREAMS) {
        this.learned = clamp(initial);
    }

    /** The streams this tab may run now. */
    get limit(): number {
        return Math.max(1, Math.min(this.learned, this.ceilingFn()));
    }

    get learnedLimit(): number {
        return this.learned;
    }

    get inFlight(): number {
        return this.running;
    }

    get waiting(): number {
        return this.waiters.length;
    }

    setCeiling(fn: () => number): void {
        this.ceilingFn = fn;
        this.pump();
    }

    /** Stop handing out streams (offline, signed out). Running parts finish. */
    setPaused(value: boolean): void {
        this.paused = value;
        if (!value) this.pump();
    }

    onChange(listener: () => void): () => void {
        this.listeners.add(listener);
        return () => this.listeners.delete(listener);
    }

    /** Wait for a stream. Call the returned function exactly once when the part is done. */
    acquire(signal?: AbortSignal): Promise<() => void> {
        return new Promise((resolve, reject) => {
            if (signal?.aborted) {
                reject(abortError());
                return;
            }
            const onAbort = () => {
                const index = this.waiters.indexOf(waiter);
                if (index >= 0) this.waiters.splice(index, 1);
                reject(abortError());
            };
            const waiter: Waiter = {
                resolve: (release) => {
                    signal?.removeEventListener("abort", onAbort);
                    resolve(release);
                },
            };
            signal?.addEventListener("abort", onAbort, { once: true });
            this.waiters.push(waiter);
            this.pump();
        });
    }

    reportSuccess(): void {
        this.successes += 1;
        if (this.successes >= GROW_AFTER_SUCCESSES) {
            this.successes = 0;
            if (this.learned < MAX_STREAMS) {
                this.learned += 1;
                this.emit();
            }
        }
    }

    /** A throttle or network failure: cut the learned number in half. */
    reportFailure(): void {
        this.successes = 0;
        const next = clamp(Math.floor(this.learned / 2));
        if (next !== this.learned) {
            this.learned = next;
            this.emit();
        }
    }

    /** Re-run the hand-out after a ceiling or pause change made from outside. */
    kick(): void {
        this.pump();
    }

    private pump(): void {
        while (!this.paused && this.waiters.length > 0 && this.running < this.limit) {
            const waiter = this.waiters.shift()!;
            this.running += 1;
            let released = false;
            waiter.resolve(() => {
                if (released) return;
                released = true;
                this.running -= 1;
                this.emit();
                this.pump();
            });
        }
    }

    private emit(): void {
        this.listeners.forEach((listener) => listener());
    }
}

function clamp(value: number): number {
    return Math.min(MAX_STREAMS, Math.max(MIN_STREAMS, Math.round(value)));
}

export function abortError(): Error {
    const error = new Error("Aborted");
    error.name = "AbortError";
    return error;
}
