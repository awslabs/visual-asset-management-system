/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/** A least-recently-used map that holds at most `limit` entries and tells the owner what it drops. */
export class LruCache<V> {
    private readonly entries = new Map<string, V>();

    constructor(
        private readonly limit: number,
        private readonly onEvict?: (key: string, value: V) => void
    ) {
        if (!Number.isInteger(limit) || limit < 1)
            throw new Error("The cache limit must be 1 or more.");
    }

    get size(): number {
        return this.entries.size;
    }

    has(key: string): boolean {
        return this.entries.has(key);
    }

    get(key: string): V | undefined {
        const value = this.entries.get(key);
        if (value === undefined) return undefined;
        this.entries.delete(key);
        this.entries.set(key, value);
        return value;
    }

    set(key: string, value: V): void {
        const previous = this.entries.get(key);
        if (previous !== undefined && previous !== value) this.onEvict?.(key, previous);
        this.entries.delete(key);
        this.entries.set(key, value);
        while (this.entries.size > this.limit) {
            const oldest = this.entries.keys().next().value as string;
            const dropped = this.entries.get(oldest) as V;
            this.entries.delete(oldest);
            this.onEvict?.(oldest, dropped);
        }
    }

    clear(): void {
        for (const [key, value] of Array.from(this.entries.entries())) this.onEvict?.(key, value);
        this.entries.clear();
    }
}

export type LoadState<T> =
    | { phase: "idle" }
    | { phase: "loading"; key: string }
    | { phase: "ready"; key: string; value: T }
    | { phase: "failed"; key: string; message: string };

export interface ThrottledLoaderOptions<T> {
    /** Starts at most one load per this many milliseconds (a load that is wanted later waits). */
    minIntervalMs: number;
    load(key: string, signal: AbortSignal): Promise<T>;
    /** Turns a failure into the text the pane shows. */
    describeFailure?(error: unknown): string;
    onChange(state: LoadState<T>): void;
    /** A value already held for the key (an in-memory cache), or undefined. */
    cached?(key: string): T | undefined;
    now?(): number;
}

export interface ThrottledLoader {
    /** The key the playhead now wants; null clears. The newest request wins. */
    request(key: string | null): void;
    dispose(): void;
}

/**
 * Loads the one thing the playhead wants now. A newer request cancels the load under way and
 * replaces any request that is waiting, and a load starts at most once per `minIntervalMs`, so
 * scrubbing or playing never queues work. A value the cache holds is shown at once and costs no load.
 */
export function createThrottledLoader<T>(options: ThrottledLoaderOptions<T>): ThrottledLoader {
    const now = options.now ?? (() => Date.now());
    let wanted: string | null = null;
    let shown: string | null = null;
    let controller: AbortController | null = null;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let lastStart = Number.NEGATIVE_INFINITY;
    let disposed = false;

    const cancelTimer = () => {
        if (timer !== null) clearTimeout(timer);
        timer = null;
    };

    const start = (key: string) => {
        controller?.abort();
        const mine = new AbortController();
        controller = mine;
        lastStart = now();
        options.onChange({ phase: "loading", key });
        options
            .load(key, mine.signal)
            .then((value) => {
                if (disposed || mine.signal.aborted) return;
                shown = key;
                options.onChange({ phase: "ready", key, value });
            })
            .catch((error: unknown) => {
                if (disposed || mine.signal.aborted) return;
                shown = key;
                options.onChange({
                    phase: "failed",
                    key,
                    message: options.describeFailure?.(error) ?? "The file could not be loaded.",
                });
            });
    };

    return {
        request(key) {
            if (disposed) return;
            if (key === wanted) return;
            wanted = key;
            cancelTimer();
            if (key === null) {
                controller?.abort();
                controller = null;
                shown = null;
                options.onChange({ phase: "idle" });
                return;
            }
            const held = options.cached?.(key);
            if (held !== undefined) {
                controller?.abort();
                controller = null;
                shown = key;
                options.onChange({ phase: "ready", key, value: held });
                return;
            }
            // A load for a key that is not the wanted one is useless now.
            if (controller && shown !== key) {
                controller.abort();
                controller = null;
            }
            const wait = Math.max(0, lastStart + options.minIntervalMs - now());
            if (wait === 0) {
                start(key);
            } else {
                timer = setTimeout(() => {
                    timer = null;
                    if (!disposed && wanted === key) start(key);
                }, wait);
            }
        },
        dispose() {
            disposed = true;
            cancelTimer();
            controller?.abort();
            controller = null;
        },
    };
}
