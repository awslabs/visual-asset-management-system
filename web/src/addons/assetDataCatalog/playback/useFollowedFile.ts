/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { useEffect, useRef, useState } from "react";
import type { PlayheadClock } from "../../../visualizerPlugin/core/playheadClock";
import {
    createThrottledLoader,
    LruCache,
    type LoadState,
    type ThrottledLoader,
} from "./boundedLoading";
import { frameAtOrBefore, type TimedFile, type TopicFiles } from "./playbackIndex";

export interface FollowedFile<T> {
    /** The file nearest at or before the playhead, or null when every file is later. */
    frame: TimedFile | null;
    state: LoadState<T>;
}

export interface FollowOptions<T> {
    /** At most one load starts per this many milliseconds. */
    minIntervalMs: number;
    /** How many loaded values are kept; the least recently used is dropped (and released). */
    cacheLimit: number;
    load(path: string, signal: AbortSignal): Promise<T>;
    release?(value: T): void;
    describeFailure?(error: unknown): string;
}

/**
 * Follows the shared playhead for one topic's files: finds the file at or before the playhead,
 * loads it through a throttled loader (a newer playhead cancels the load under way) and keeps a
 * bounded cache. A pane re-renders only when its frame or its load state changes, not on each tick.
 */
export function useFollowedFile<T>(
    clock: PlayheadClock,
    topic: TopicFiles | undefined,
    options: FollowOptions<T>
): FollowedFile<T> {
    const [frame, setFrame] = useState<TimedFile | null>(null);
    const [state, setState] = useState<LoadState<T>>({ phase: "idle" });
    const optionsRef = useRef(options);
    optionsRef.current = options;

    useEffect(() => {
        setFrame(null);
        setState({ phase: "idle" });
        if (!topic) return undefined;
        const cache = new LruCache<T>(optionsRef.current.cacheLimit, (_key, value) =>
            optionsRef.current.release?.(value)
        );
        const loader: ThrottledLoader = createThrottledLoader<T>({
            minIntervalMs: optionsRef.current.minIntervalMs,
            cached: (key) => cache.get(key),
            load: async (key, signal) => {
                const value = await optionsRef.current.load(key, signal);
                if (signal.aborted) {
                    optionsRef.current.release?.(value);
                    throw new DOMException("The operation was aborted", "AbortError");
                }
                cache.set(key, value);
                return value;
            },
            describeFailure: (error) =>
                optionsRef.current.describeFailure?.(error) ?? "The file could not be loaded.",
            onChange: setState,
        });
        let lastPath: string | null | undefined;
        const follow = (time: bigint) => {
            const hit = frameAtOrBefore(topic, time);
            const path = hit ? hit.path : null;
            if (path === lastPath) return;
            lastPath = path;
            setFrame(hit);
            loader.request(path);
        };
        follow(clock.getState().time);
        const off = clock.subscribe((next) => follow(next.time));
        return () => {
            off();
            loader.dispose();
            cache.clear();
        };
    }, [clock, topic]);

    return { frame, state };
}
