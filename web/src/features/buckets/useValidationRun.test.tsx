/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The validation run the page starts (#1735): a run is read again until it is passed or failed, a
 * newer run replaced it, or the bound passed; each ending is reported to the caller once, so the
 * page can confirm it with a toast. A refused run keeps the API's message and reads nothing.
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
    api.validateBucketRegistration.mockResolvedValue([
        true,
        { message: "Validation requested", bucketId: ROW.bucketId, runId: "run-1" },
    ]);
});

const kinds = (outcomes: jest.Mock) =>
    outcomes.mock.calls.map(([outcome]: [ValidationRunOutcome]) => outcome.kind);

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

    it("keeps the API's message when the run is refused, and reads nothing", async () => {
        api.validateBucketRegistration.mockResolvedValue([
            false,
            "A validation run is already running",
            409,
        ]);
        const outcomes = jest.fn();
        const { result } = renderHook(() => useValidationRun(ROW.bucketId, { loadOnMount: false }));
        await act(async () => {
            await result.current.start(outcomes);
        });
        expect(result.current.error).toBe("A validation run is already running");
        expect(api.fetchBucketRegistration).not.toHaveBeenCalled();
        expect(outcomes).toHaveBeenCalledWith({
            kind: "refused",
            message: "A validation run is already running",
        });
    });

    it("reports nothing once unmounted: closing the dialog stops the polling", async () => {
        api.fetchBucketRegistration.mockResolvedValue([true, { ...ROW, validation: running }]);
        const outcomes = jest.fn();
        const { result, unmount } = renderHook(() =>
            useValidationRun(ROW.bucketId, { intervalMs: 10_000, loadOnMount: false })
        );
        await act(async () => {
            await result.current.start(outcomes);
        });
        const reads = api.fetchBucketRegistration.mock.calls.length;
        unmount();
        await new Promise((resolve) => setTimeout(resolve, 20));
        expect(api.fetchBucketRegistration.mock.calls.length).toBe(reads);
        expect(kinds(outcomes)).toEqual(["started"]);
    });
});
