/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Validate dialog of Bucket Management (#1735) on a registration whose latest run another
 * administrator, the CLI or an earlier dialog started: the dialog follows that run with the same
 * bounded reads as its own, shows its result when it ends (no toast: this dialog did not start it),
 * greys Run validation with the reason meanwhile, and stops reading when it closes.
 */

import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ValidateBucketDialog } from "./BucketDialogs";
import { BucketRegistration } from "../bucketRegistrations";
import { FAILED_RUN, PASSED_RUN, PENDING_ROW } from "../bucketRegistrations.testdata";

jest.mock("../../../services/APIService", () => ({
    fetchBucketRegistration: jest.fn(),
    validateBucketRegistration: jest.fn(),
    updateBucketRegistration: jest.fn(),
    deleteBucketRegistration: jest.fn(),
    fetchBucketAccessPolicy: jest.fn(),
}));

// Read again every 30 ms instead of every 5 s, so a run ends within the test.
jest.mock("../constants", () => ({
    ...jest.requireActual("../constants"),
    VALIDATION_POLL_INTERVAL_MS: 30,
}));

const mockToast = {
    success: jest.fn(),
    error: jest.fn(),
    info: jest.fn(),
    warning: jest.fn(),
    notify: jest.fn(),
    dismiss: jest.fn(),
    dismissAll: jest.fn(),
    toasts: [],
};
jest.mock("../../orchestration/components/ToastProvider", () => ({
    ...jest.requireActual("../../orchestration/components/ToastProvider"),
    useToast: () => mockToast,
}));

const api = jest.requireMock("../../../services/APIService");

const ELSEWHERE = {
    runId: "run-x",
    state: "running",
    current: true,
    startedAt: "2027-01-05T09:01:00Z",
    checks: [],
};
const REASON = "A validation run is going. Its result shows here when it ends.";

const renderDialog = (onClose = jest.fn()) =>
    render(
        <ValidateBucketDialog
            bucket={PENDING_ROW as unknown as BucketRegistration}
            onClose={onClose}
        />
    );

const expectRunGreyed = (dialog: HTMLElement) => {
    const button = within(dialog).getByTestId("run-validation-button");
    expect(button).toHaveAttribute("aria-disabled", "true");
    expect(button).toHaveAttribute("aria-description", REASON);
};

beforeEach(() => {
    jest.clearAllMocks();
    // Drop answers a test queued and did not use, so none reaches the next test.
    api.fetchBucketRegistration.mockReset();
    api.validateBucketRegistration.mockReset();
});

describe("Validate dialog on a run started elsewhere", () => {
    it("follows the run until it passes and shows its result, with Run validation greyed meanwhile", async () => {
        api.fetchBucketRegistration
            .mockResolvedValueOnce([true, { ...PENDING_ROW, validation: ELSEWHERE }])
            .mockResolvedValueOnce([true, { ...PENDING_ROW, validation: ELSEWHERE }])
            .mockResolvedValue([
                true,
                { ...PENDING_ROW, validation: { ...PASSED_RUN, runId: "run-x" } },
            ]);
        renderDialog();
        const dialog = await screen.findByRole("dialog");
        await waitFor(() =>
            expect(within(dialog).getByTestId("validation-state")).toHaveTextContent("Running")
        );
        expect(within(dialog).getByText("The run has not finished.")).toBeInTheDocument();
        expectRunGreyed(dialog);
        await waitFor(() =>
            expect(within(dialog).getByTestId("validation-state")).toHaveTextContent("Passed")
        );
        expect(within(dialog).getByText("Finished 2027-01-05 09:02:00 UTC.")).toBeInTheDocument();
        expect(within(dialog).getByText("Server access logging is off")).toBeInTheDocument();
        const button = within(dialog).getByTestId("run-validation-button");
        expect(button).not.toHaveAttribute("aria-disabled");
        expect(api.validateBucketRegistration).not.toHaveBeenCalled();
        // This dialog did not start the run: no toast.
        expect(mockToast.success).not.toHaveBeenCalled();
        expect(mockToast.info).not.toHaveBeenCalled();
    });

    it("follows the run until it fails and shows the failed checks", async () => {
        api.fetchBucketRegistration
            .mockResolvedValueOnce([true, { ...PENDING_ROW, validation: ELSEWHERE }])
            .mockResolvedValue([
                true,
                { ...PENDING_ROW, validation: { ...FAILED_RUN, runId: "run-x" } },
            ]);
        renderDialog();
        const dialog = await screen.findByRole("dialog");
        await waitFor(() =>
            expect(within(dialog).getByTestId("validation-state")).toHaveTextContent("Failed")
        );
        expect(within(dialog).getByText("The bucket is in another Region")).toBeInTheDocument();
        expect(within(dialog).getByTestId("run-validation-button")).not.toHaveAttribute(
            "aria-disabled"
        );
        expect(mockToast.warning).not.toHaveBeenCalled();
    });

    it("stops reading when the dialog closes while the run still goes", async () => {
        api.fetchBucketRegistration.mockResolvedValue([
            true,
            { ...PENDING_ROW, validation: ELSEWHERE },
        ]);
        const user = userEvent.setup();
        const onClose = jest.fn();
        const { unmount } = renderDialog(onClose);
        const dialog = await screen.findByRole("dialog");
        await waitFor(() =>
            expect(api.fetchBucketRegistration.mock.calls.length).toBeGreaterThanOrEqual(3)
        );
        expectRunGreyed(dialog);
        await user.click(within(dialog).getAllByRole("button", { name: "Close" })[0]);
        expect(onClose).toHaveBeenCalled();
        // The page unmounts the dialog on close.
        unmount();
        const reads = api.fetchBucketRegistration.mock.calls.length;
        await new Promise((resolve) => setTimeout(resolve, 120));
        expect(api.fetchBucketRegistration.mock.calls.length).toBe(reads);
    });

    it("follows a run that started after the dialog opened when the start is refused for it", async () => {
        api.fetchBucketRegistration
            .mockResolvedValueOnce([true, { ...PENDING_ROW, validation: PASSED_RUN }])
            .mockResolvedValueOnce([true, { ...PENDING_ROW, validation: ELSEWHERE }])
            .mockResolvedValueOnce([true, { ...PENDING_ROW, validation: ELSEWHERE }])
            .mockResolvedValue([
                true,
                { ...PENDING_ROW, validation: { ...FAILED_RUN, runId: "run-x" } },
            ]);
        api.validateBucketRegistration.mockResolvedValue([
            false,
            "A validation of this registration is already running",
            409,
        ]);
        const user = userEvent.setup();
        renderDialog();
        const dialog = await screen.findByRole("dialog");
        await waitFor(() =>
            expect(within(dialog).getByTestId("validation-state")).toHaveTextContent("Passed")
        );
        await user.click(within(dialog).getByTestId("run-validation-button"));
        await waitFor(() =>
            expect(within(dialog).getByTestId("validation-state")).toHaveTextContent("Running")
        );
        expect(within(dialog).getByTestId("validation-error")).toHaveTextContent(
            "A validation of this registration is already running"
        );
        expectRunGreyed(dialog);
        expect(mockToast.error).toHaveBeenCalledTimes(1);
        await waitFor(() =>
            expect(within(dialog).getByTestId("validation-state")).toHaveTextContent("Failed")
        );
        expect(within(dialog).queryByTestId("validation-error")).not.toBeInTheDocument();
        expect(api.validateBucketRegistration).toHaveBeenCalledTimes(1);
    });
});
