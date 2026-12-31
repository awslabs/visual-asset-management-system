/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    DEFAULT_STREAMS,
    GROW_AFTER_SUCCESSES,
    MAX_STREAMS,
    MIN_STREAMS,
    StreamScheduler,
} from "./scheduler";

describe("StreamScheduler", () => {
    it("runs 6 streams by default and queues the rest in order", async () => {
        const scheduler = new StreamScheduler();
        expect(scheduler.limit).toBe(DEFAULT_STREAMS);
        const order: number[] = [];
        const releases: (() => void)[] = [];
        const jobs = Array.from({ length: 8 }, (_v, i) =>
            scheduler.acquire().then((release) => {
                order.push(i);
                releases.push(release);
            })
        );
        await Promise.resolve();
        await Promise.resolve();
        expect(scheduler.inFlight).toBe(6);
        expect(scheduler.waiting).toBe(2);
        releases[0]();
        await Promise.resolve();
        await Promise.resolve();
        expect(order).toEqual([0, 1, 2, 3, 4, 5, 6]);
        releases.slice(1).forEach((release) => release());
        await Promise.all(jobs);
        releases.forEach((release) => release());
    });

    it("grows by one after a run of successes, up to 8", () => {
        const scheduler = new StreamScheduler();
        for (let i = 0; i < GROW_AFTER_SUCCESSES * 5; i++) scheduler.reportSuccess();
        expect(scheduler.learnedLimit).toBe(MAX_STREAMS);
    });

    it("halves on failure, down to 2, and a failure restarts the run of successes", () => {
        const scheduler = new StreamScheduler();
        scheduler.reportFailure();
        expect(scheduler.learnedLimit).toBe(3);
        scheduler.reportFailure();
        expect(scheduler.learnedLimit).toBe(MIN_STREAMS);
        for (let i = 0; i < GROW_AFTER_SUCCESSES - 1; i++) scheduler.reportSuccess();
        scheduler.reportFailure();
        scheduler.reportSuccess();
        expect(scheduler.learnedLimit).toBe(MIN_STREAMS);
    });

    it("never exceeds the cross-tab ceiling", async () => {
        const scheduler = new StreamScheduler();
        scheduler.setCeiling(() => 2);
        expect(scheduler.limit).toBe(2);
        const releases: (() => void)[] = [];
        for (let i = 0; i < 4; i++) void scheduler.acquire().then((r) => releases.push(r));
        await Promise.resolve();
        await Promise.resolve();
        expect(scheduler.inFlight).toBe(2);
        releases.forEach((release) => release());
    });

    it("hands out nothing while paused and continues when resumed", async () => {
        const scheduler = new StreamScheduler();
        scheduler.setPaused(true);
        let got = false;
        void scheduler.acquire().then(() => (got = true));
        await Promise.resolve();
        expect(got).toBe(false);
        scheduler.setPaused(false);
        await Promise.resolve();
        await Promise.resolve();
        expect(got).toBe(true);
    });

    it("rejects a waiter whose signal aborts", async () => {
        const scheduler = new StreamScheduler();
        scheduler.setPaused(true);
        const controller = new AbortController();
        const pending = scheduler.acquire(controller.signal);
        controller.abort();
        await expect(pending).rejects.toMatchObject({ name: "AbortError" });
        expect(scheduler.waiting).toBe(0);
    });
});
