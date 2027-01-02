/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { createThrottledLoader, LruCache, type LoadState } from "./boundedLoading";

describe("LruCache", () => {
    it("holds at most the limit, drops the least recently used and reports each drop", () => {
        const dropped: string[] = [];
        const cache = new LruCache<number>(2, (key) => dropped.push(key));
        cache.set("a", 1);
        cache.set("b", 2);
        cache.get("a");
        cache.set("c", 3);
        expect(dropped).toEqual(["b"]);
        expect(cache.size).toBe(2);
        expect(cache.has("a") && cache.has("c")).toBe(true);
        cache.set("a", 9);
        expect(dropped).toEqual(["b", "a"]);
        cache.clear();
        expect(cache.size).toBe(0);
        expect(dropped).toHaveLength(4);
    });

    it("refuses a limit below 1", () => {
        expect(() => new LruCache<number>(0)).toThrow();
    });
});

describe("throttled loader", () => {
    beforeEach(() => jest.useFakeTimers());
    afterEach(() => jest.useRealTimers());

    const harness = (minIntervalMs = 500, cache?: Map<string, string>) => {
        const states: LoadState<string>[] = [];
        const started: {
            key: string;
            signal: AbortSignal;
            finish(v: string): void;
            fail(): void;
        }[] = [];
        const loader = createThrottledLoader<string>({
            minIntervalMs,
            now: () => Date.now(),
            cached: cache ? (key) => cache.get(key) : undefined,
            load: (key, signal) =>
                new Promise<string>((resolve, reject) => {
                    started.push({
                        key,
                        signal,
                        finish: resolve,
                        fail: () => reject(new Error("x")),
                    });
                }),
            describeFailure: () => "could not load",
            onChange: (s) => states.push(s),
        });
        return { loader, states, started };
    };
    const flush = async () => {
        await Promise.resolve();
        await Promise.resolve();
    };

    it("starts at most two loads a second while the playhead moves, and the newest request wins", () => {
        const { loader, started } = harness(500);
        loader.request("a");
        expect(started.map((s) => s.key)).toEqual(["a"]);
        for (const key of ["b", "c", "d", "e"]) loader.request(key);
        expect(started).toHaveLength(1);
        jest.advanceTimersByTime(499);
        expect(started).toHaveLength(1);
        jest.advanceTimersByTime(1);
        expect(started.map((s) => s.key)).toEqual(["a", "e"]);
        expect(started[0].signal.aborted).toBe(true);
        jest.advanceTimersByTime(5000);
        expect(started).toHaveLength(2);
    });

    it("cancels the load under way when the wanted key changes", () => {
        const { loader, started } = harness(0);
        loader.request("a");
        loader.request("b");
        expect(started[0].signal.aborted).toBe(true);
        expect(started[1].signal.aborted).toBe(false);
    });

    it("shows a ready value, ignores a result that was cancelled, and reports failures", async () => {
        const { loader, states, started } = harness(0);
        loader.request("a");
        loader.request("b");
        started[0].finish("late a");
        started[1].finish("b!");
        await flush();
        expect(states.filter((s) => s.phase === "ready")).toEqual([
            { phase: "ready", key: "b", value: "b!" },
        ]);
        loader.request("c");
        started[2].fail();
        await flush();
        expect(states[states.length - 1]).toEqual({
            phase: "failed",
            key: "c",
            message: "could not load",
        });
    });

    it("serves a cached value with no load and clears on null", () => {
        const cache = new Map([["a", "A"]]);
        const { loader, states, started } = harness(500, cache);
        loader.request("a");
        expect(started).toHaveLength(0);
        expect(states[states.length - 1]).toEqual({ phase: "ready", key: "a", value: "A" });
        loader.request(null);
        expect(states[states.length - 1]).toEqual({ phase: "idle" });
    });

    it("does nothing after dispose and aborts the load", () => {
        const { loader, states, started } = harness(0);
        loader.request("a");
        loader.dispose();
        expect(started[0].signal.aborted).toBe(true);
        const count = states.length;
        loader.request("b");
        expect(states).toHaveLength(count);
    });
});
