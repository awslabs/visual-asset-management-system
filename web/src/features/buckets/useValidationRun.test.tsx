/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The validation run the page starts (#1735): a run is read again until it is passed or failed, a
 * newer run replaced it, or the bound passed; each ending is reported to the caller once, so the
 * page can confirm it with a toast. A refused run keeps the API's message; a 409 reads the
 * registration again. A run going that the page did not start (found on mount, on refresh, after a
 * 409, or the newer run that replaced one) is followed the same way, within the same bound, with no
 * outcome reported, and the polling stops when the hook unmounts.
 */

import { act, renderHook, waitFor } from "@testing-library/react";
import { useValidationRun, ValidationRunOutcome } from "./useValidationRun";
import { VALIDATION_TEXT } from "./constants";
import { PASSED_RUN } from "./bucketRegistrations.testdata";

jest.mock("../../services/APIService", () => ({
    fetchBucketRegistration: jest.fn(),
    validateBucketRegistration: jest.fn(),
}));

const api = jest.requireMock("../../services/APIService");

const ROW = {
    bucketId: "bbbbbbbb-2222-4222-8222-222222222222",
    bucketName: "scans",
    baseAssetsPrefix: "lidar/",
    source: "runtime",
    status: "pending",
};
const running = { runId: "run-1", state: "running", checks: [] };

beforeEach(() => {
    jest.clearAllMocks();
    // Drop answers a test queued and did not use, so none reaches the next test.
    api.fetchBucketRegistration.mockReset();
    api.validateBucketRegistration.mockReset();
    api.validateBucketRegistration.mockResolvedValue([
        true,
        { message: "Validation requested", bucketId: ROW.bucketId, runId: "run-1" },
    ]);
});

const kinds = (outcomes: jest.Mock) =>
    outcomes.mock.calls.map(([outcome]: [ValidationRunOutcome]) => outcome.kind);

/**
 * With jest's fake timers: moves the clock on by `ms`, running the hook's timers and the reads they
 * start, so a test decides exactly how many polling intervals pass (no real wait, no race).
 */
const advance = async (ms: number) => {
    await act(async () => {
        await jest.advanceTimersByTimeAsync(ms);
    });
};

/** A promise the test answers itself, for a read or a start that is still in flight. */
const deferred = <T,>() => {
    let resolve: (value: T) => void = () => undefined;
    const promise = new Promise<T>((done) => {
        resolve = done;
    });
    return { promise, resolve };
};

describe("useValidationRun", () => {
    it("reads the registration until the run it started finished, and reports start and end", async () => {
        api.fetchBucketRegistration
            .mockResolvedValueOnce([true, { ...ROW, validation: null }])
            .mockResolvedValueOnce([true, { ...ROW, validation: running }])
            .mockResolvedValueOnce([true, { ...ROW, validation: running }])
            .mockResolvedValue([true, { ...ROW, validation: PASSED_RUN }]);
        const outcomes = jest.fn();
        const { result } = renderHook(() => useValidationRun(ROW.bucketId, { intervalMs: 5 }));
        await waitFor(() => expect(api.fetchBucketRegistration).toHaveBeenCalledTimes(1));
        await act(async () => {
            await result.current.start(outcomes);
        });
        await waitFor(() => expect(result.current.validation?.state).toBe("passed"));
        expect(result.current.polling).toBe(false);
        expect(api.fetchBucketRegistration).toHaveBeenCalledTimes(4);
        expect(kinds(outcomes)).toEqual(["started", "finished"]);
    });

    it("stops at the bound and says the run is still going", async () => {
        api.fetchBucketRegistration.mockResolvedValue([true, { ...ROW, validation: running }]);
        const outcomes = jest.fn();
        const { result } = renderHook(() =>
            useValidationRun(ROW.bucketId, { intervalMs: 5, limitMs: 0, loadOnMount: false })
        );
        await act(async () => {
            await result.current.start(outcomes);
        });
        await waitFor(() => expect(result.current.note).toBe(VALIDATION_TEXT.stillRunning));
        expect(result.current.polling).toBe(false);
        expect(kinds(outcomes)).toEqual(["started", "stillRunning"]);
    });

    it("stops when a newer run replaced the one it started", async () => {
        api.fetchBucketRegistration.mockResolvedValue([
            true,
            { ...ROW, validation: { ...running, runId: "run-2" } },
        ]);
        const outcomes = jest.fn();
        const { result } = renderHook(() =>
            useValidationRun(ROW.bucketId, { intervalMs: 5, loadOnMount: false })
        );
        await act(async () => {
            await result.current.start(outcomes);
        });
        await waitFor(() => expect(result.current.note).toBe(VALIDATION_TEXT.replaced));
        expect(kinds(outcomes)).toEqual(["started", "replaced"]);
    });

    it("keeps the API's message when the run is refused, and reads nothing for a 403", async () => {
        api.validateBucketRegistration.mockResolvedValue([false, "Not Authorized", 403]);
        const outcomes = jest.fn();
        const { result } = renderHook(() => useValidationRun(ROW.bucketId, { loadOnMount: false }));
        await act(async () => {
            await result.current.start(outcomes);
        });
        expect(result.current.error).toBe("Not Authorized");
        expect(api.fetchBucketRegistration).not.toHaveBeenCalled();
        expect(outcomes).toHaveBeenCalledWith({ kind: "refused", message: "Not Authorized" });
        expect(result.current.following).toBe(false);
    });

    it("reads again after a 409 and keeps the message when no run is going", async () => {
        api.validateBucketRegistration.mockResolvedValue([
            false,
            "This registration is disconnected",
            409,
        ]);
        api.fetchBucketRegistration.mockResolvedValue([
            true,
            { ...ROW, status: "disconnected", validation: PASSED_RUN },
        ]);
        const { result } = renderHook(() => useValidationRun(ROW.bucketId, { loadOnMount: false }));
        await act(async () => {
            await result.current.start();
        });
        expect(api.fetchBucketRegistration).toHaveBeenCalledTimes(1);
        expect(result.current.error).toBe("This registration is disconnected");
        expect(result.current.following).toBe(false);
        expect(result.current.validation?.state).toBe("passed");
    });

    describe("a run started elsewhere", () => {
        const elsewhere = { runId: "run-x", state: "running", checks: [] };

        it("is followed from the first read until it passes, with no outcome", async () => {
            jest.useFakeTimers();
            try {
                const intervalMs = 60;
                api.fetchBucketRegistration
                    .mockResolvedValueOnce([true, { ...ROW, validation: elsewhere }])
                    .mockResolvedValueOnce([true, { ...ROW, validation: elsewhere }])
                    .mockResolvedValue([
                        true,
                        { ...ROW, validation: { ...PASSED_RUN, runId: "run-x" } },
                    ]);
                const { result } = renderHook(() => useValidationRun(ROW.bucketId, { intervalMs }));
                await advance(0);
                expect(result.current.following).toBe(true);
                expect(result.current.validation?.state).toBe("running");
                await advance(intervalMs);
                expect(result.current.validation?.state).toBe("running");
                await advance(intervalMs);
                expect(result.current.validation?.state).toBe("passed");
                expect(api.fetchBucketRegistration).toHaveBeenCalledTimes(3);
                expect(result.current.following).toBe(false);
                expect(result.current.polling).toBe(false);
                expect(result.current.note).toBeNull();
                expect(api.validateBucketRegistration).not.toHaveBeenCalled();
                // No read after the end: three more intervals pass without one.
                await advance(3 * intervalMs);
                expect(api.fetchBucketRegistration).toHaveBeenCalledTimes(3);
            } finally {
                jest.useRealTimers();
            }
        });

        it("is followed until it fails, and shows the failed run", async () => {
            api.fetchBucketRegistration
                .mockResolvedValueOnce([true, { ...ROW, validation: elsewhere }])
                .mockResolvedValue([
                    true,
                    {
                        ...ROW,
                        validation: {
                            runId: "run-x",
                            state: "failed",
                            checks: [{ check: "versioning", result: "fail", reason: "Off" }],
                        },
                    },
                ]);
            const { result } = renderHook(() => useValidationRun(ROW.bucketId, { intervalMs: 5 }));
            await waitFor(() => expect(result.current.validation?.state).toBe("failed"));
            expect(result.current.following).toBe(false);
            expect(result.current.validation?.checks?.[0]?.result).toBe("fail");
        });

        it("stops being read when the hook unmounts (the dialog closes) while it still runs", async () => {
            api.fetchBucketRegistration.mockResolvedValue([
                true,
                { ...ROW, validation: elsewhere },
            ]);
            const { result, unmount } = renderHook(() =>
                useValidationRun(ROW.bucketId, { intervalMs: 5 })
            );
            await waitFor(() => expect(result.current.following).toBe(true));
            await waitFor(() =>
                expect(api.fetchBucketRegistration.mock.calls.length).toBeGreaterThanOrEqual(3)
            );
            unmount();
            const reads = api.fetchBucketRegistration.mock.calls.length;
            await new Promise((resolve) => setTimeout(resolve, 40));
            expect(api.fetchBucketRegistration.mock.calls.length).toBe(reads);
        });

        it("is followed within the bound and then says it is still going", async () => {
            api.fetchBucketRegistration.mockResolvedValue([
                true,
                { ...ROW, validation: elsewhere },
            ]);
            const { result } = renderHook(() =>
                useValidationRun(ROW.bucketId, { intervalMs: 5, limitMs: 0 })
            );
            await waitFor(() => expect(result.current.note).toBe(VALIDATION_TEXT.stillRunning));
            expect(result.current.following).toBe(false);
        });

        it("is followed after a start the API refused because it is going; the message stays until it ends", async () => {
            api.fetchBucketRegistration
                .mockResolvedValueOnce([true, { ...ROW, validation: PASSED_RUN }])
                .mockResolvedValueOnce([true, { ...ROW, validation: elsewhere }])
                .mockResolvedValueOnce([true, { ...ROW, validation: elsewhere }])
                .mockResolvedValue([
                    true,
                    { ...ROW, validation: { ...PASSED_RUN, runId: "run-x" } },
                ]);
            api.validateBucketRegistration.mockResolvedValue([
                false,
                "A validation of this registration is already running",
                409,
            ]);
            const outcomes = jest.fn();
            const { result } = renderHook(() => useValidationRun(ROW.bucketId, { intervalMs: 20 }));
            await waitFor(() => expect(result.current.validation?.state).toBe("passed"));
            await act(async () => {
                await result.current.start(outcomes);
            });
            expect(kinds(outcomes)).toEqual(["refused"]);
            expect(result.current.following).toBe(true);
            expect(result.current.error).toBe(
                "A validation of this registration is already running"
            );
            await waitFor(() => expect(result.current.following).toBe(false));
            expect(result.current.validation?.runId).toBe("run-x");
            expect(result.current.validation?.state).toBe("passed");
            expect(result.current.error).toBeNull();
            expect(kinds(outcomes)).toEqual(["refused"]);
        });

        it("is followed when a refresh finds it, and once only", async () => {
            api.fetchBucketRegistration
                .mockResolvedValueOnce([true, { ...ROW, validation: PASSED_RUN }])
                .mockResolvedValue([true, { ...ROW, validation: elsewhere }]);
            const { result } = renderHook(() =>
                useValidationRun(ROW.bucketId, { intervalMs: 10_000 })
            );
            await waitFor(() => expect(result.current.validation?.state).toBe("passed"));
            expect(result.current.following).toBe(false);
            await act(async () => {
                await result.current.refresh();
            });
            expect(result.current.following).toBe(true);
            const reads = api.fetchBucketRegistration.mock.calls.length;
            await act(async () => {
                await result.current.refresh();
            });
            // The second refresh reads once and starts no second poll of the same run.
            expect(api.fetchBucketRegistration.mock.calls.length).toBe(reads + 1);
            expect(result.current.following).toBe(true);
        });

        it("is followed when it replaced the run this page started", async () => {
            api.fetchBucketRegistration
                .mockResolvedValueOnce([true, { ...ROW, validation: elsewhere }])
                .mockResolvedValue([
                    true,
                    { ...ROW, validation: { ...PASSED_RUN, runId: "run-x" } },
                ]);
            const outcomes = jest.fn();
            const { result } = renderHook(() =>
                useValidationRun(ROW.bucketId, { intervalMs: 5, loadOnMount: false })
            );
            await act(async () => {
                await result.current.start(outcomes);
            });
            await waitFor(() => expect(result.current.validation?.state).toBe("passed"));
            expect(result.current.note).toBe(VALIDATION_TEXT.replaced);
            expect(result.current.following).toBe(false);
            expect(kinds(outcomes)).toEqual(["started", "replaced"]);
        });
    });

    it("reports nothing once unmounted: closing the dialog stops the polling", async () => {
        jest.useFakeTimers();
        try {
            const intervalMs = 10_000;
            api.fetchBucketRegistration.mockResolvedValue([true, { ...ROW, validation: running }]);
            const outcomes = jest.fn();
            const { result, unmount } = renderHook(() =>
                useValidationRun(ROW.bucketId, { intervalMs, loadOnMount: false })
            );
            await act(async () => {
                await result.current.start(outcomes);
            });
            expect(api.fetchBucketRegistration).toHaveBeenCalledTimes(1);
            // Control: while mounted, the next interval reads again.
            await advance(intervalMs);
            expect(api.fetchBucketRegistration).toHaveBeenCalledTimes(2);
            unmount();
            // Three intervals pass after the unmount without a read.
            await advance(3 * intervalMs);
            expect(api.fetchBucketRegistration).toHaveBeenCalledTimes(2);
            expect(kinds(outcomes)).toEqual(["started"]);
        } finally {
            jest.useRealTimers();
        }
    });

    it("stops polling when a read of the run it follows is refused, and shows the API's message", async () => {
        jest.useFakeTimers();
        try {
            const intervalMs = 5_000;
            api.fetchBucketRegistration
                .mockResolvedValueOnce([true, { ...ROW, validation: running }])
                .mockResolvedValueOnce([false, "Not Authorized", 403])
                .mockResolvedValue([true, { ...ROW, validation: running }]);
            const outcomes = jest.fn();
            const { result } = renderHook(() =>
                useValidationRun(ROW.bucketId, { intervalMs, loadOnMount: false })
            );
            await act(async () => {
                await result.current.start(outcomes);
            });
            expect(result.current.polling).toBe(true);
            await advance(intervalMs);
            expect(result.current.error).toBe("Not Authorized");
            expect(result.current.polling).toBe(false);
            expect(result.current.following).toBe(false);
            await advance(3 * intervalMs);
            expect(api.fetchBucketRegistration).toHaveBeenCalledTimes(2);
            expect(kinds(outcomes)).toEqual(["started"]);
        } finally {
            jest.useRealTimers();
        }
    });

    it("drops the answer of a poll that a newer start made stale", async () => {
        const firstRead = deferred<unknown>();
        api.validateBucketRegistration
            .mockResolvedValueOnce([true, { runId: "run-1" }])
            .mockResolvedValueOnce([true, { runId: "run-2" }]);
        api.fetchBucketRegistration
            .mockReturnValueOnce(firstRead.promise)
            .mockResolvedValue([true, { ...ROW, validation: { ...PASSED_RUN, runId: "run-2" } }]);
        const first = jest.fn();
        const second = jest.fn();
        const { result } = renderHook(() =>
            useValidationRun(ROW.bucketId, { intervalMs: 5, loadOnMount: false })
        );
        let firstStart: Promise<void> = Promise.resolve();
        await act(async () => {
            firstStart = result.current.start(first);
            await Promise.resolve();
        });
        await waitFor(() => expect(api.fetchBucketRegistration).toHaveBeenCalledTimes(1));
        await act(async () => {
            await result.current.start(second);
        });
        await waitFor(() => expect(result.current.validation?.runId).toBe("run-2"));
        // The first run's read answers last: it finished, but its poll is stale and reports nothing.
        await act(async () => {
            firstRead.resolve([true, { ...ROW, validation: { ...PASSED_RUN, runId: "run-1" } }]);
            await firstStart;
        });
        expect(kinds(first)).toEqual(["started"]);
        expect(kinds(second)).toEqual(["started", "finished"]);
        expect(result.current.polling).toBe(false);
    });

    it("drops a poll answer and a start answer that arrive after the unmount", async () => {
        const read = deferred<unknown>();
        api.fetchBucketRegistration.mockReturnValueOnce(read.promise);
        const outcomes = jest.fn();
        const { result, unmount } = renderHook(() =>
            useValidationRun(ROW.bucketId, { intervalMs: 5, loadOnMount: false })
        );
        let started: Promise<void> = Promise.resolve();
        await act(async () => {
            started = result.current.start(outcomes);
            await Promise.resolve();
        });
        await waitFor(() => expect(api.fetchBucketRegistration).toHaveBeenCalledTimes(1));
        unmount();
        await act(async () => {
            read.resolve([true, { ...ROW, validation: { ...PASSED_RUN, runId: "run-1" } }]);
            await started;
        });
        expect(kinds(outcomes)).toEqual(["started"]);

        // A start whose answer comes after the unmount reports nothing and reads nothing.
        const answer = deferred<unknown>();
        api.validateBucketRegistration.mockReturnValueOnce(answer.promise);
        api.fetchBucketRegistration.mockClear();
        const late = jest.fn();
        const second = renderHook(() =>
            useValidationRun(ROW.bucketId, { intervalMs: 5, loadOnMount: false })
        );
        let pending: Promise<void> = Promise.resolve();
        await act(async () => {
            pending = second.result.current.start(late);
            await Promise.resolve();
        });
        second.unmount();
        await act(async () => {
            answer.resolve([true, { runId: "run-9" }]);
            await pending;
        });
        expect(late).not.toHaveBeenCalled();
        expect(api.fetchBucketRegistration).not.toHaveBeenCalled();
    });
});
