/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { ApiPacer, MAX_API_RETRIES, MAX_TRANSIENT_RETRIES, RATE_SAFETY, pacedCall } from "./pacing";

function clock() {
    let now = 0;
    const slept: number[] = [];
    return {
        now: () => now,
        sleep: async (ms: number) => {
            slept.push(ms);
            now += ms;
        },
        slept,
    };
}

describe("ApiPacer", () => {
    it("spaces calls at the server's rate times the safety share", async () => {
        const c = clock();
        const pacer = new ApiPacer({ requestsPerSecond: 5, now: c.now, sleep: c.sleep });
        const start = c.now();
        for (let i = 0; i < 11; i++) await pacer.take();
        // 11 calls, 10 gaps of 1000 / (5 * 0.8) ms.
        expect(c.now() - start).toBeCloseTo(10 * (1000 / (5 * RATE_SAFETY)), 0);
    });

    it("uses the rate the server advertises and ignores a bad value", () => {
        const pacer = new ApiPacer({ requestsPerSecond: 5 });
        pacer.setRate(10);
        expect(pacer.intervalMs).toBeCloseTo(1000 / (10 * RATE_SAFETY));
        pacer.setRate("fast");
        pacer.setRate(0);
        expect(pacer.intervalMs).toBeCloseTo(1000 / (10 * RATE_SAFETY));
    });

    it("shares the rate between tabs", () => {
        const pacer = new ApiPacer({ requestsPerSecond: 5 });
        const alone = pacer.intervalMs;
        pacer.setDivisor(() => 2);
        expect(pacer.intervalMs).toBeCloseTo(alone * 2);
    });

    it("1,000 paced calls never exceed the server's rate in any second", async () => {
        const c = clock();
        const pacer = new ApiPacer({ requestsPerSecond: 5, now: c.now, sleep: c.sleep });
        const stamps: number[] = [];
        for (let i = 0; i < 1000; i++) {
            await pacer.take();
            stamps.push(c.now());
        }
        for (let i = 5; i < stamps.length; i++) {
            expect(stamps[i] - stamps[i - 5]).toBeGreaterThanOrEqual(1000);
        }
    });

    it("pauses every caller while the server limits the client", async () => {
        const c = clock();
        const pacer = new ApiPacer({ requestsPerSecond: 5, now: c.now, sleep: c.sleep });
        pacer.limited(10_000);
        const before = c.now();
        await pacer.take();
        expect(c.now() - before).toBeGreaterThanOrEqual(10_000);
    });

    it("slows the pace after a limit and recovers as calls succeed", () => {
        const pacer = new ApiPacer({ requestsPerSecond: 5 });
        const base = pacer.intervalMs;
        pacer.limited(0);
        expect(pacer.intervalMs).toBeGreaterThan(base);
        for (let i = 0; i < 40; i++) pacer.success();
        expect(pacer.intervalMs).toBeCloseTo(base);
    });
});

describe("pacedCall", () => {
    const rateLimited = (retryAfterMs?: number) =>
        Object.assign(new Error("Too many requests"), { status: 429, retryAfterMs });

    it("waits for Retry-After on a 429 and asks again, then succeeds", async () => {
        const c = clock();
        const pacer = new ApiPacer({ requestsPerSecond: 5, now: c.now, sleep: c.sleep });
        const call = jest.fn().mockRejectedValueOnce(rateLimited(7000)).mockResolvedValueOnce("ok");
        expect(await pacedCall(pacer, call, { sleep: c.sleep, random: () => 0 })).toBe("ok");
        expect(call).toHaveBeenCalledTimes(2);
        expect(c.slept.some((ms) => ms >= 7000)).toBe(true);
    });

    it("backs off with jitter when there is no Retry-After, and treats 503 the same", async () => {
        const c = clock();
        const pacer = new ApiPacer({ now: c.now, sleep: c.sleep });
        const call = jest
            .fn()
            .mockRejectedValueOnce(Object.assign(new Error("busy"), { status: 503 }))
            .mockResolvedValueOnce(1);
        await pacedCall(pacer, call, { sleep: c.sleep, random: () => 0.5 });
        expect(c.slept.some((ms) => ms >= 1000 && ms <= 30000)).toBe(true);
    });

    it("gives up after the retry budget and passes the 429 on", async () => {
        const c = clock();
        const pacer = new ApiPacer({ now: c.now, sleep: c.sleep });
        const call = jest.fn().mockRejectedValue(rateLimited(1000));
        await expect(
            pacedCall(pacer, call, { sleep: c.sleep, random: () => 0 })
        ).rejects.toMatchObject({ status: 429 });
        expect(call).toHaveBeenCalledTimes(MAX_API_RETRIES + 1);
    });

    it("does not retry other errors", async () => {
        const c = clock();
        const pacer = new ApiPacer({ now: c.now, sleep: c.sleep });
        const call = jest
            .fn()
            .mockRejectedValue(Object.assign(new Error("denied"), { status: 403 }));
        await expect(pacedCall(pacer, call, { sleep: c.sleep })).rejects.toMatchObject({
            status: 403,
        });
        expect(call).toHaveBeenCalledTimes(1);
    });
});

describe("pacedCall transient errors (S6-D12)", () => {
    const failure = (status: number) => Object.assign(new Error(`HTTP ${status}`), { status });

    it.each([500, 502, 504])(
        "asks again after a transient %i with a jittered backoff",
        async (status) => {
            const c = clock();
            const pacer = new ApiPacer({ now: c.now, sleep: c.sleep });
            const call = jest
                .fn()
                .mockRejectedValueOnce(failure(status))
                .mockResolvedValueOnce("ok");
            expect(await pacedCall(pacer, call, { sleep: c.sleep, random: () => 0.5 })).toBe("ok");
            expect(call).toHaveBeenCalledTimes(2);
            expect(c.slept.some((ms) => ms >= 1000 && ms <= 30000)).toBe(true);
        }
    );

    it("asks again after a dropped connection", async () => {
        const c = clock();
        const pacer = new ApiPacer({ now: c.now, sleep: c.sleep });
        const call = jest
            .fn()
            .mockRejectedValueOnce(new TypeError("Failed to fetch"))
            .mockResolvedValueOnce("ok");
        expect(await pacedCall(pacer, call, { sleep: c.sleep, random: () => 0 })).toBe("ok");
    });

    it.each([400, 401, 403, 404, 409, 410, 422])(
        "does not retry a final %i answer",
        async (status) => {
            const c = clock();
            const pacer = new ApiPacer({ now: c.now, sleep: c.sleep });
            const call = jest.fn().mockRejectedValue(failure(status));
            await expect(pacedCall(pacer, call, { sleep: c.sleep })).rejects.toMatchObject({
                status,
            });
            expect(call).toHaveBeenCalledTimes(1);
        }
    );

    it("gives up after a bounded number of tries and passes the error on, so the item can end resumable", async () => {
        const c = clock();
        const pacer = new ApiPacer({ now: c.now, sleep: c.sleep });
        const call = jest.fn().mockRejectedValue(failure(500));
        await expect(
            pacedCall(pacer, call, { sleep: c.sleep, random: () => 0 })
        ).rejects.toMatchObject({ status: 500 });
        expect(call).toHaveBeenCalledTimes(MAX_TRANSIENT_RETRIES + 1);
    });
});

describe("pacedCall with a bound (W6-D2)", () => {
    const bound = { maxAttempts: 3, maxWaitMs: 10_000 };
    const busy = (retryAfterMs?: number) =>
        Object.assign(new Error("busy"), { status: 503, retryAfterMs });

    it("gives up after the bounded number of calls, within the bounded wait", async () => {
        const c = clock();
        const pacer = new ApiPacer({ now: c.now, sleep: c.sleep });
        const call = jest.fn().mockRejectedValue(busy());
        await expect(
            pacedCall(pacer, call, { sleep: c.sleep, random: () => 1, bound })
        ).rejects.toMatchObject({ status: 503 });
        // Without the bound a 503 is asked again MAX_API_RETRIES times.
        expect(call).toHaveBeenCalledTimes(3);
        expect(c.slept.reduce((sum, ms) => sum + ms, 0)).toBeLessThanOrEqual(10_000 + 2_000);
    });

    it("ends at once when Retry-After asks for longer than the bound allows", async () => {
        const c = clock();
        const pacer = new ApiPacer({ now: c.now, sleep: c.sleep });
        const call = jest.fn().mockRejectedValue(busy(60_000));
        await expect(
            pacedCall(pacer, call, { sleep: c.sleep, random: () => 0, bound })
        ).rejects.toMatchObject({ status: 503 });
        expect(call).toHaveBeenCalledTimes(1);
        expect(c.slept.some((ms) => ms >= 60_000)).toBe(false);
    });

    it("honours a Retry-After that fits, and still succeeds on the last allowed call", async () => {
        const c = clock();
        const pacer = new ApiPacer({ now: c.now, sleep: c.sleep });
        const call = jest
            .fn()
            .mockRejectedValueOnce(busy(3000))
            .mockRejectedValueOnce(busy(3000))
            .mockResolvedValueOnce("created");
        expect(await pacedCall(pacer, call, { sleep: c.sleep, random: () => 0, bound })).toBe(
            "created"
        );
        expect(call).toHaveBeenCalledTimes(3);
        expect(c.slept.filter((ms) => ms >= 3000).length).toBeGreaterThanOrEqual(2);
    });

    it("bounds transient errors the same way", async () => {
        const c = clock();
        const pacer = new ApiPacer({ now: c.now, sleep: c.sleep });
        const call = jest
            .fn()
            .mockRejectedValue(Object.assign(new Error("bad gateway"), { status: 502 }));
        await expect(
            pacedCall(pacer, call, { sleep: c.sleep, random: () => 0, bound })
        ).rejects.toMatchObject({ status: 502 });
        expect(call).toHaveBeenCalledTimes(3);
    });
});
