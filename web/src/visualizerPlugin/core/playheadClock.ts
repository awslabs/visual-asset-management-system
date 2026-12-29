/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The shared playhead contract (#3274): one clock, keyed on epoch nanoseconds, that the panes of a
 * page (time-series chart, image set, point cloud) follow and publish to.
 *
 * Rules of the contract:
 * - It is a plain in-memory object. It makes no network request and stores nothing beyond the
 *   page (no local storage, no URL).
 * - Time is an epoch nanosecond count held as a `bigint`: a nanosecond epoch count does not fit in
 *   a double (2^53 is about 9.0e15; the epoch is about 1.8e18 nanoseconds).
 * - The clock carries no permission and no data. A pane loads its data through the existing
 *   authorized routes for the time it is told, and a pane that cannot says so itself.
 * - A viewer that does not use the clock is unaffected: nothing in the viewer host requires one.
 * - A listener that throws does not stop the other listeners.
 */

/** Nanoseconds since 1970-01-01T00:00:00Z. */
export type EpochNs = bigint;

export const NS_PER_MS = 1_000_000n;
export const NS_PER_SECOND = 1_000_000_000n;

/** The slowest and fastest playback speed (1 is real time). */
export const MIN_SPEED = 0.25;
export const MAX_SPEED = 8;
/** The speeds a speed control offers. */
export const SPEED_STEPS: readonly number[] = [0.25, 0.5, 1, 2, 4, 8];

/** A longest step of one tick, so a tab that slept does not jump the playhead. */
const MAX_TICK_MS = 250;

export interface PlayheadRange {
    start: EpochNs;
    end: EpochNs;
}

export interface PlayheadState {
    /** The playhead. Always inside `range` when there is one. */
    time: EpochNs;
    /** The span of the recording; null until a pane or the host sets it. */
    range: PlayheadRange | null;
    playing: boolean;
    /** 0.25 to 8; 1 is real time. */
    speed: number;
}

export type PlayheadChangeReason = "seek" | "tick" | "play" | "pause" | "end" | "speed" | "range";

export interface PlayheadChange {
    reason: PlayheadChangeReason;
    /** The id the publisher gave, so a pane can ignore its own echo. */
    source?: string;
}

export type PlayheadListener = (state: PlayheadState, change: PlayheadChange) => void;

export interface PlayheadClock {
    getState(): PlayheadState;
    /** Calls the listener after each change; returns the function that stops it. */
    subscribe(listener: PlayheadListener): () => void;
    /** Moves the playhead (clamped into the range). A move to the same time publishes nothing. */
    seek(time: EpochNs, source?: string): void;
    /** Sets the span; the playhead moves into it. The first range puts the playhead at its start. */
    setRange(range: PlayheadRange, source?: string): void;
    /** Sets the range only when none is set yet (a pane that learns the data extent first). */
    setRangeIfUnset(range: PlayheadRange, source?: string): void;
    /** Starts playing; does nothing without a range. At the range end it starts from the start. */
    play(source?: string): void;
    pause(source?: string): void;
    /** Sets the speed, clamped to 0.25 to 8; a value that is not a number is ignored. */
    setSpeed(speed: number, source?: string): void;
    /** Stops the timer and drops every listener. */
    dispose(): void;
}

export interface PlayheadScheduler {
    request(callback: (nowMs: number) => void): unknown;
    cancel(handle: unknown): void;
}

export interface PlayheadClockOptions {
    scheduler?: PlayheadScheduler;
    /** The least time between two ticks (a host that respects reduced motion raises it). */
    minTickMs?: number;
    initialRange?: PlayheadRange;
}

const defaultScheduler = (): PlayheadScheduler => {
    if (typeof requestAnimationFrame === "function") {
        return {
            request: (cb) => requestAnimationFrame(cb),
            cancel: (handle) => cancelAnimationFrame(handle as number),
        };
    }
    return {
        request: (cb) => setTimeout(() => cb(Date.now()), 16),
        cancel: (handle) => clearTimeout(handle as ReturnType<typeof setTimeout>),
    };
};

export function clampSpeed(speed: number): number {
    if (!Number.isFinite(speed)) return 1;
    return Math.min(MAX_SPEED, Math.max(MIN_SPEED, speed));
}

export function clampToRange(time: EpochNs, range: PlayheadRange | null): EpochNs {
    if (!range) return time < 0n ? 0n : time;
    if (time < range.start) return range.start;
    if (time > range.end) return range.end;
    return time;
}

const validRange = (range: PlayheadRange): boolean =>
    typeof range.start === "bigint" && typeof range.end === "bigint" && range.end >= range.start;

export function createPlayheadClock(options: PlayheadClockOptions = {}): PlayheadClock {
    const scheduler = options.scheduler ?? defaultScheduler();
    const minTickMs = Math.max(0, options.minTickMs ?? 0);
    const listeners = new Set<PlayheadListener>();
    let disposed = false;
    let handle: unknown = null;
    let lastTickMs: number | null = null;
    let sinceNotifyMs = 0;
    let state: PlayheadState = {
        time:
            options.initialRange && validRange(options.initialRange)
                ? options.initialRange.start
                : 0n,
        range:
            options.initialRange && validRange(options.initialRange)
                ? { ...options.initialRange }
                : null,
        playing: false,
        speed: 1,
    };

    const publish = (next: PlayheadState, change: PlayheadChange): void => {
        state = next;
        for (const listener of Array.from(listeners)) {
            try {
                listener(state, change);
            } catch (error) {
                // One failing pane must not stop the others.
                console.error("Playhead listener failed", error);
            }
        }
    };

    const stopTimer = (): void => {
        if (handle !== null) scheduler.cancel(handle);
        handle = null;
        lastTickMs = null;
        sinceNotifyMs = 0;
    };

    const tick = (nowMs: number): void => {
        handle = null;
        if (disposed || !state.playing || !state.range) return;
        const elapsed =
            lastTickMs === null ? 0 : Math.min(Math.max(nowMs - lastTickMs, 0), MAX_TICK_MS);
        lastTickMs = nowMs;
        sinceNotifyMs += elapsed;
        if (sinceNotifyMs >= minTickMs && sinceNotifyMs > 0) {
            const stepNs = BigInt(Math.round(sinceNotifyMs * state.speed * Number(NS_PER_MS)));
            sinceNotifyMs = 0;
            const next = state.time + stepNs;
            if (next >= state.range.end) {
                stopTimer();
                publish({ ...state, time: state.range.end, playing: false }, { reason: "end" });
                return;
            }
            publish({ ...state, time: next }, { reason: "tick" });
        }
        if (!disposed && state.playing) handle = scheduler.request(tick);
    };

    const startTimer = (): void => {
        if (handle !== null) return;
        lastTickMs = null;
        sinceNotifyMs = 0;
        handle = scheduler.request(tick);
    };

    const applyRange = (range: PlayheadRange, source?: string): void => {
        if (disposed || !validRange(range)) return;
        const first = state.range === null;
        const next = { start: range.start, end: range.end };
        const time = first ? next.start : clampToRange(state.time, next);
        const playing = state.playing && time < next.end;
        if (!playing) stopTimer();
        publish({ ...state, range: next, time, playing }, { reason: "range", source });
    };

    return {
        getState: () => state,
        subscribe(listener) {
            if (disposed) return () => undefined;
            listeners.add(listener);
            return () => {
                listeners.delete(listener);
            };
        },
        seek(time, source) {
            if (disposed || typeof time !== "bigint") return;
            const next = clampToRange(time, state.range);
            if (next === state.time) return;
            publish({ ...state, time: next }, { reason: "seek", source });
        },
        setRange: applyRange,
        setRangeIfUnset(range, source) {
            if (state.range === null) applyRange(range, source);
        },
        play(source) {
            if (disposed || state.playing || !state.range) return;
            const time = state.time >= state.range.end ? state.range.start : state.time;
            publish({ ...state, time, playing: true }, { reason: "play", source });
            startTimer();
        },
        pause(source) {
            if (disposed || !state.playing) return;
            stopTimer();
            publish({ ...state, playing: false }, { reason: "pause", source });
        },
        setSpeed(speed, source) {
            if (disposed || typeof speed !== "number" || Number.isNaN(speed)) return;
            const next = clampSpeed(speed);
            if (next === state.speed) return;
            publish({ ...state, speed: next }, { reason: "speed", source });
        },
        dispose() {
            disposed = true;
            stopTimer();
            listeners.clear();
        },
    };
}

/** Epoch milliseconds (a Date value) to nanoseconds. */
export function msToNs(ms: number): EpochNs {
    return BigInt(Math.round(ms)) * NS_PER_MS;
}

/** Nanoseconds to epoch milliseconds (a double; the sub-millisecond part is dropped). */
export function nsToMs(ns: EpochNs): number {
    return Number(ns / NS_PER_MS);
}

/** Epoch seconds as a double (the unit of the time-series chart's x axis) to nanoseconds. */
export function secondsToNs(seconds: number): EpochNs {
    return BigInt(Math.round(seconds * 1000)) * NS_PER_MS;
}

/** Nanoseconds to epoch seconds as a double, for drawing only. */
export function nsToSeconds(ns: EpochNs): number {
    return Number(ns) / 1e9;
}

/**
 * A nanosecond count from text: a plain integer ("1700000000123456789") or an ISO-8601 time
 * ("2026-12-29T10:00:00.123456789Z"; up to nine fraction digits, a missing zone means UTC).
 * Returns null for anything else.
 */
export function parseEpochNs(text: string): EpochNs | null {
    const value = text.trim();
    if (/^\d{1,19}$/.test(value)) return BigInt(value);
    const match =
        /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?(Z|[+-]\d{2}:\d{2})?$/.exec(value);
    if (!match) return null;
    const ms = Date.parse(`${match[1]}${match[3] ?? "Z"}`);
    if (Number.isNaN(ms)) return null;
    const fraction = (match[2] ?? "").padEnd(9, "0");
    return BigInt(ms) * NS_PER_MS + BigInt(fraction);
}

/** The ISO-8601 UTC text of a nanosecond count, with nine fraction digits. */
export function formatEpochNs(ns: EpochNs): string {
    const ms = Number(ns / NS_PER_MS);
    const rest = ns - BigInt(ms) * NS_PER_MS;
    const iso = new Date(ms).toISOString();
    const fraction = iso.slice(20, 23) + String(rest < 0n ? 0n : rest).padStart(6, "0");
    return `${iso.slice(0, 19)}.${fraction}Z`;
}

/**
 * The index of the last time at or before `time` in an ascending list, or -1 when every entry is
 * later (the image set and point cloud panes use it: "the frame nearest at or before the playhead").
 */
export function indexAtOrBefore(times: readonly EpochNs[], time: EpochNs): number {
    let low = 0;
    let high = times.length - 1;
    let found = -1;
    while (low <= high) {
        const mid = (low + high) >> 1;
        if (times[mid] <= time) {
            found = mid;
            low = mid + 1;
        } else {
            high = mid - 1;
        }
    }
    return found;
}
