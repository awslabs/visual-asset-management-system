/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The validation report and the run the page starts (#1735): a run is read again
 * until it is passed or failed, a newer run replaced it, or the bound passed; the report shows each
 * check with the API's result and fixed reason. Edit sends only the changed settings and Disable
 * shows the API's refusal.
 */

import React from "react";
import { act, render, renderHook, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import ValidationPanel from "./ValidationPanel";
import {
    useValidationRun,
    VALIDATION_REPLACED,
    VALIDATION_STILL_RUNNING,
} from "./useValidationRun";
import { DisableBucketModal, EditBucketModal } from "./BucketModals";

jest.mock("../../services/APIService", () => ({
    fetchBucketRegistration: jest.fn(),
    validateBucketRegistration: jest.fn(),
    updateBucketRegistration: jest.fn(),
    deleteBucketRegistration: jest.fn(),
    fetchAllDatabases: jest.fn(),
}));

const api = jest.requireMock("../../services/APIService");

const ROW = {
    bucketId: "bbbbbbbb-2222-4222-8222-222222222222",
    bucketName: "scans",
    baseAssetsPrefix: "lidar/",
    source: "runtime",
    status: "pending",
    assetLayout: "{databaseId}/{assetId}",
    defaultSyncDatabaseId: "lidar",
};

const running = { runId: "run-1", state: "running", checks: [] };
const passed = {
    runId: "run-1",
    state: "passed",
    current: true,
    finishedAt: "2027-01-05T09:02:00Z",
    checks: [
        { check: "versioning", result: "pass", reason: null },
        { check: "accessLogging", result: "warn", reason: "Server access logging is off" },
        { check: "bucketPolicy", result: "pass", reason: null },
    ],
};

beforeEach(() => {
    jest.clearAllMocks();
    api.fetchAllDatabases.mockResolvedValue([]);
    api.validateBucketRegistration.mockResolvedValue([
        true,
        { message: "Validation requested", bucketId: ROW.bucketId, runId: "run-1" },
    ]);
});

describe("useValidationRun", () => {
    it("reads the registration until the run it started finished", async () => {
        api.fetchBucketRegistration
            .mockResolvedValueOnce([true, { ...ROW, validation: null }])
            .mockResolvedValueOnce([true, { ...ROW, validation: running }])
            .mockResolvedValueOnce([true, { ...ROW, validation: running }])
            .mockResolvedValue([true, { ...ROW, validation: passed }]);
        const { result } = renderHook(() => useValidationRun(ROW.bucketId, { intervalMs: 5 }));
        await waitFor(() => expect(api.fetchBucketRegistration).toHaveBeenCalledTimes(1));
        await act(async () => {
            await result.current.start();
        });
        await waitFor(() => expect(result.current.validation?.state).toBe("passed"));
        expect(result.current.polling).toBe(false);
        expect(api.fetchBucketRegistration).toHaveBeenCalledTimes(4);
    });

    it("stops at the bound and says the run is still going", async () => {
        api.fetchBucketRegistration.mockResolvedValue([true, { ...ROW, validation: running }]);
        const { result } = renderHook(() =>
            useValidationRun(ROW.bucketId, { intervalMs: 5, limitMs: 0, loadOnMount: false })
        );
        await act(async () => {
            await result.current.start();
        });
        await waitFor(() => expect(result.current.note).toBe(VALIDATION_STILL_RUNNING));
        expect(result.current.polling).toBe(false);
    });

    it("stops when a newer run replaced the one it started", async () => {
        api.fetchBucketRegistration.mockResolvedValue([
            true,
            { ...ROW, validation: { ...running, runId: "run-2" } },
        ]);
        const { result } = renderHook(() =>
            useValidationRun(ROW.bucketId, { intervalMs: 5, loadOnMount: false })
        );
        await act(async () => {
            await result.current.start();
        });
        await waitFor(() => expect(result.current.note).toBe(VALIDATION_REPLACED));
    });

    it("keeps the API's message when the run is refused", async () => {
        api.validateBucketRegistration.mockResolvedValue([
            false,
            "A validation run is already running",
            409,
        ]);
        const { result } = renderHook(() => useValidationRun(ROW.bucketId, { loadOnMount: false }));
        await act(async () => {
            await result.current.start();
        });
        expect(result.current.error).toBe("A validation run is already running");
        expect(api.fetchBucketRegistration).not.toHaveBeenCalled();
    });
});

describe("ValidationPanel", () => {
    const run = (patch: any = {}) => ({
        bucket: null,
        validation: passed,
        polling: false,
        starting: false,
        error: null,
        note: null,
        start: jest.fn(),
        refresh: jest.fn(),
        ...patch,
    });

    it("shows each check with its result and the API's reason", () => {
        render(<ValidationPanel run={run()} />);
        expect(screen.getByText("Versioning")).toBeInTheDocument();
        expect(screen.getByText("Access logging")).toBeInTheDocument();
        // Every check the API runs has a label; no raw id is shown.
        expect(screen.getByText("Bucket policy")).toBeInTheDocument();
        expect(screen.queryByText("bucketPolicy")).not.toBeInTheDocument();
        expect(screen.getByText("Server access logging is off")).toBeInTheDocument();
        expect(screen.getByText("Warning")).toBeInTheDocument();
        expect(screen.queryByTestId("validation-stale")).not.toBeInTheDocument();
    });

    it("says a run of older settings no longer enables the bucket", () => {
        render(<ValidationPanel run={run({ validation: { ...passed, current: false } })} />);
        expect(screen.getByTestId("validation-stale")).toBeInTheDocument();
    });

    it("greys Run validation with the reason it is given", () => {
        render(
            <ValidationPanel
                run={run()}
                runDisabledReason="Your role does not allow validating buckets."
            />
        );
        expect(screen.getByTestId("run-validation-button")).toHaveAttribute(
            "aria-disabled",
            "true"
        );
    });
});

describe("Edit and Disable", () => {
    it("sends only the changed settings", async () => {
        api.updateBucketRegistration.mockResolvedValue([
            true,
            { message: "Bucket registration changed", bucket: ROW },
        ]);
        const onDone = jest.fn();
        const user = userEvent.setup();
        render(<EditBucketModal bucket={ROW} onDismiss={jest.fn()} onDone={onDone} />);
        expect(screen.getByTestId("save-bucket-settings-button")).toHaveAttribute(
            "aria-disabled",
            "true"
        );
        await user.click(screen.getByText("Tag the file versions bucket sync records"));
        await user.click(screen.getByTestId("save-bucket-settings-button"));
        await waitFor(() =>
            expect(api.updateBucketRegistration).toHaveBeenCalledWith({
                bucketId: ROW.bucketId,
                tagSyncedObjects: false,
            })
        );
        expect(onDone).toHaveBeenCalledWith("Bucket registration changed");
    });

    it("shows the API's refusal of a disable", async () => {
        api.updateBucketRegistration.mockResolvedValue([false, "Not Authorized", 403]);
        const user = userEvent.setup();
        render(
            <DisableBucketModal
                bucket={{ ...ROW, status: "active" }}
                onDismiss={jest.fn()}
                onDone={jest.fn()}
            />
        );
        // The dialog says what happens to files written to the bucket while it is disabled.
        expect(screen.getByTestId("disable-bucket-files-note")).toHaveTextContent(
            "Files written to the bucket while it is disabled are not added to VAMS and stay in the bucket; enabling it again does not add them."
        );
        await user.click(screen.getByTestId("confirm-disable-bucket-button"));
        expect(await screen.findByTestId("disable-bucket-error")).toHaveTextContent(
            "Not Authorized"
        );
        expect(api.updateBucketRegistration).toHaveBeenCalledWith({
            bucketId: ROW.bucketId,
            status: "disabled",
        });
    });
});
