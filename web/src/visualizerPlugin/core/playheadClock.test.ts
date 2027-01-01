/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    clampSpeed,
    createPlayheadClock,
    formatEpochNs,
    indexAtOrBefore,
    msToNs,
    nsToMs,
    parseEpochNs,
    secondsToNs,
    type PlayheadChange,
    type PlayheadScheduler,
    type PlayheadState,
} from "./playheadClock";

/** A scheduler the test steps by hand. */
function manualScheduler() {
    let pending: ((now: number) => void) | null = null;
    let now = 1000;
    const scheduler: PlayheadScheduler = {
        request: (cb) => {
            pending = cb;
            return 1;
        },
        cancel: () => {
            pending = null;
        },
    };
    return {
        scheduler,
        /** Advance wall time by `ms` and run the pending frame. */
        step(ms: number) {
            now += ms;
            const cb = pending;
            pending = null;
            cb?.(now);
        },
        get armed() {
            return pending !== null;
        },
    };
}

const SECOND = 1_000_000_000n;
const T0 = 1_766_000_000n * SECOND + 123_456_789n;
const range = { start: T0, end: T0 + 10n * SECOND };

describe("playhead clock", () => {
    it("holds nanoseconds beyond the double range without rounding", () => {
        const clock = createPlayheadClock({ initialRange: range });
        clock.seek(T0 + 1n);
        expect(clock.getState().time).toBe(T0 + 1n);
        expect(Number(T0) === Number(T0 + 1n)).toBe(true); // a double cannot tell them apart
        expect(clock.getState().time === T0 + 1n).toBe(true);
    });

    it("clamps a seek into the range and ignores a move to the same time", () => {
        const clock = createPlayheadClock({ initialRange: range });
        const seen: PlayheadChange[] = [];
        clock.subscribe((_s, c) => seen.push(c));
        clock.seek(range.end + 5n * SECOND, "a");
        expect(clock.getState().time).toBe(range.end);
        clock.seek(range.end, "a");
        clock.seek(range.start - 1n);
        expect(clock.getState().time).toBe(range.start);
        expect(seen.map((c) => c.reason)).toEqual(["seek", "seek"]);
        expect(seen[0].source).toBe("a");
    });

    it("moves monotonically at the chosen speed and stops at the end", () => {
        const m = manualScheduler();
        const clock = createPlayheadClock({ scheduler: m.scheduler, initialRange: range });
        const times: bigint[] = [];
        const reasons: string[] = [];
        clock.subscribe((s, c) => {
            times.push(s.time);
            reasons.push(c.reason);
        });
        clock.setSpeed(2);
        clock.play();
        m.step(0); // first frame sets the base
        m.step(100);
        m.step(100);
        expect(clock.getState().time).toBe(T0 + 400_000_000n);
        for (let i = 1; i < times.length; i++) expect(times[i] >= times[i - 1]).toBe(true);
        for (let i = 0; i < 100 && clock.getState().playing; i++) m.step(200);
        expect(clock.getState().time).toBe(range.end);
        expect(clock.getState().playing).toBe(false);
        expect(reasons[reasons.length - 1]).toBe("end");
        expect(m.armed).toBe(false);
    });

    it("does not jump after a long gap between frames", () => {
        const m = manualScheduler();
        const clock = createPlayheadClock({ scheduler: m.scheduler, initialRange: range });
        clock.play();
        m.step(0);
        m.step(60_000);
        expect(clock.getState().time).toBe(T0 + 250_000_000n);
    });

    it("clamps speed to 0.25 through 8 and ignores NaN", () => {
        const clock = createPlayheadClock({ initialRange: range });
        clock.setSpeed(100);
        expect(clock.getState().speed).toBe(8);
        clock.setSpeed(0.001);
        expect(clock.getState().speed).toBe(0.25);
        clock.setSpeed(Number.NaN);
        expect(clock.getState().speed).toBe(0.25);
        expect(clampSpeed(Number.POSITIVE_INFINITY)).toBe(1);
    });

    it("does not play without a range, and restarts from the start at the end", () => {
        const m = manualScheduler();
        const clock = createPlayheadClock({ scheduler: m.scheduler });
        clock.play();
        expect(clock.getState().playing).toBe(false);
        clock.setRange(range);
        expect(clock.getState().time).toBe(range.start);
        clock.seek(range.end);
        clock.play();
        expect(clock.getState().playing).toBe(true);
        expect(clock.getState().time).toBe(range.start);
    });

    it("pauses and stops its timer", () => {
        const m = manualScheduler();
        const clock = createPlayheadClock({ scheduler: m.scheduler, initialRange: range });
        clock.play();
        expect(m.armed).toBe(true);
        clock.pause();
        expect(clock.getState().playing).toBe(false);
        expect(m.armed).toBe(false);
    });

    it("moves the playhead into a new range and keeps the first range's start", () => {
        const clock = createPlayheadClock();
        clock.setRangeIfUnset(range);
        clock.setRangeIfUnset({ start: 0n, end: 1n });
        expect(clock.getState().range).toEqual(range);
        clock.seek(range.start + 8n * SECOND);
        clock.setRange({ start: range.start, end: range.start + 2n * SECOND });
        expect(clock.getState().time).toBe(range.start + 2n * SECOND);
        clock.setRange({ start: 5n, end: 1n }); // invalid: ignored
        expect(clock.getState().range?.end).toBe(range.start + 2n * SECOND);
    });

    it("unsubscribes, isolates a failing listener and stops after dispose", () => {
        const errors = jest.spyOn(console, "error").mockImplementation(() => undefined);
        const clock = createPlayheadClock({ initialRange: range });
        const good = jest.fn();
        clock.subscribe(() => {
            throw new Error("pane failed");
        });
        const off = clock.subscribe(good);
        clock.seek(range.start + SECOND);
        expect(good).toHaveBeenCalledTimes(1);
        off();
        clock.seek(range.start + 2n * SECOND);
        expect(good).toHaveBeenCalledTimes(1);
        const later = jest.fn();
        clock.subscribe(later);
        clock.dispose();
        clock.seek(range.start + 3n * SECOND);
        expect(later).not.toHaveBeenCalled();
        errors.mockRestore();
    });

    it("throttles ticks to the minimum interval", () => {
        const m = manualScheduler();
        const clock = createPlayheadClock({
            scheduler: m.scheduler,
            initialRange: range,
            minTickMs: 100,
        });
        const states: PlayheadState[] = [];
        clock.subscribe((s) => states.push(s));
        clock.play();
        m.step(0);
        for (let i = 0; i < 10; i++) m.step(16);
        const ticks = states.filter((s) => s.time !== range.start).length;
        expect(ticks).toBeLessThanOrEqual(2);
        expect(clock.getState().time).toBeGreaterThan(range.start);
    });
});

describe("playhead time helpers", () => {
    it("converts milliseconds and seconds", () => {
        expect(msToNs(1500)).toBe(1_500_000_000n);
        expect(nsToMs(1_500_999_999n)).toBe(1500);
        expect(secondsToNs(1.5)).toBe(1_500_000_000n);
    });

    it("parses integers and ISO text and refuses the rest", () => {
        expect(parseEpochNs("1766000000123456789")).toBe(1_766_000_000_123_456_789n);
        expect(parseEpochNs("2026-12-29T10:00:00.123456789Z")).toBe(
            BigInt(Date.parse("2026-12-29T10:00:00Z")) * 1_000_000n + 123_456_789n
        );
        expect(parseEpochNs("2026-12-29T10:00:00Z")).toBe(
            BigInt(Date.parse("2026-12-29T10:00:00Z")) * 1_000_000n
        );
        expect(parseEpochNs("2026-12-29T10:00:00.5+01:00")).toBe(
            BigInt(Date.parse("2026-12-29T09:00:00Z")) * 1_000_000n + 500_000_000n
        );
        for (const bad of ["", "abc", "-5", "1.5", "99999999999999999999", "2026-13-45T00:00:00Z"])
            expect(parseEpochNs(bad)).toBeNull();
    });

    it("round-trips text with nine fraction digits", () => {
        const text = "2026-12-29T10:00:00.123456789Z";
        expect(formatEpochNs(parseEpochNs(text) as bigint)).toBe(text);
    });

    it("finds the last entry at or before a time", () => {
        const times = [10n, 20n, 20n, 40n];
        expect(indexAtOrBefore(times, 5n)).toBe(-1);
        expect(indexAtOrBefore(times, 10n)).toBe(0);
        expect(indexAtOrBefore(times, 30n)).toBe(2);
        expect(indexAtOrBefore(times, 99n)).toBe(3);
        expect(indexAtOrBefore([], 1n)).toBe(-1);
    });
});
