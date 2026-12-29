/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Delete dialog of Bucket Management (#1735): it sends one request however often Delete is pressed
 * while that request runs, Enter in the bucket name field deletes once the name is typed (and does nothing
 * before), and a wrong name sends nothing. The API decides the delete; the dialog only asks it once.
 */

import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { DeleteBucketDialog } from "./BucketDialogs";
import { BucketRegistration } from "../bucketRegistrations";
import { PENDING_ROW } from "../bucketRegistrations.testdata";

jest.mock("../../../services/APIService", () => ({
    fetchBucketRegistration: jest.fn(),
    validateBucketRegistration: jest.fn(),
    updateBucketRegistration: jest.fn(),
    deleteBucketRegistration: jest.fn(),
    fetchBucketAccessPolicy: jest.fn(),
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
const ROW = PENDING_ROW as unknown as BucketRegistration;

const renderDialog = () => {
    const onDone = jest.fn();
    render(<DeleteBucketDialog bucket={ROW} onClose={jest.fn()} onDone={onDone} />);
    return onDone;
};

beforeEach(() => jest.clearAllMocks());

describe("the Delete dialog", () => {
    it("sends one request for a second press of Delete while the first runs", async () => {
        let answer: (value: unknown) => void = () => undefined;
        api.deleteBucketRegistration.mockReturnValue(
            new Promise((resolve) => {
                answer = resolve;
            })
        );
        const onDone = renderDialog();
        const user = userEvent.setup();
        await user.type(screen.getByTestId("delete-bucket-confirm-input"), ROW.bucketName);
        const confirm = screen.getByTestId("confirm-delete-bucket-button");
        await user.click(confirm);
        await user.click(confirm);
        expect(confirm).toHaveAttribute("aria-disabled", "true");
        expect(confirm).toHaveTextContent("Deleting...");
        // Enter in the field while the request runs sends nothing either.
        await user.type(screen.getByTestId("delete-bucket-confirm-input"), "{Enter}");
        answer([true, { action: "removed", bucketId: ROW.bucketId }]);
        await waitFor(() => expect(onDone).toHaveBeenCalledWith({ removed: true }));
        expect(api.deleteBucketRegistration).toHaveBeenCalledTimes(1);
        expect(api.deleteBucketRegistration).toHaveBeenCalledWith({ bucketId: ROW.bucketId });
    });

    it("deletes on Enter in the name field once the name is typed, and not before", async () => {
        api.deleteBucketRegistration.mockResolvedValue([
            true,
            { action: "removed", bucketId: ROW.bucketId },
        ]);
        const onDone = renderDialog();
        const user = userEvent.setup();
        const field = screen.getByTestId("delete-bucket-confirm-input");
        await user.type(field, `${ROW.bucketName.slice(0, -1)}{Enter}`);
        expect(api.deleteBucketRegistration).not.toHaveBeenCalled();
        await user.type(field, `${ROW.bucketName.slice(-1)}{Enter}`);
        await waitFor(() => expect(api.deleteBucketRegistration).toHaveBeenCalledTimes(1));
        await waitFor(() => expect(onDone).toHaveBeenCalledWith({ removed: true }));
        expect(mockToast.success).toHaveBeenCalledWith("Bucket removed", {
            description: "scans/lidar/",
        });
    });
});
