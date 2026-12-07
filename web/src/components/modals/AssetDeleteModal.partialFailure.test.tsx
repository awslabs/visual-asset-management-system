/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * A multi-select delete or archive attempts every selected item. An item the API refuses does not
 * stop the ones after it, and the alert names each refused item with the API's message and says how
 * many were done (#1902). Closing after a partial result refreshes the list behind the dialog.
 */

import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import AssetDeleteModal from "./AssetDeleteModal";
import { ApiError, apiClient } from "../../services/apiClient";

jest.mock("../../utils/sessionManager", () => ({
    ensureValidSession: jest.fn(),
    logoutExpired: jest.fn(),
}));
jest.mock("../../utils/authTokenUtils", () => ({
    getDualAuthorizationHeader: jest.fn(),
}));
jest.mock("../../services/apiClient", () => ({
    ...jest.requireActual("../../services/apiClient"),
    apiClient: { del: jest.fn(), post: jest.fn(), get: jest.fn() },
}));

const files = [
    { name: "one.txt", relativePath: "/one.txt", isFolder: false },
    { name: "two.txt", relativePath: "/two.txt", isFolder: false },
    { name: "three.txt", relativePath: "/three.txt", isFolder: false },
];

const mount = (onSuccess = jest.fn(), onDismiss = jest.fn()) => {
    render(
        <AssetDeleteModal
            visible={true}
            onDismiss={onDismiss}
            onSuccess={onSuccess}
            mode="file"
            selectedFiles={files}
            databaseId="db1"
            assetId="a1"
        />
    );
    return { onSuccess, onDismiss };
};

const attemptedPaths = () =>
    [...(apiClient.del as jest.Mock).mock.calls, ...(apiClient.post as jest.Mock).mock.calls].map(
        (call) => JSON.stringify(call[1])
    );

describe("multi-select archive with one refusal", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        const refuseSecond = (_path: string, init: any) => {
            if (JSON.stringify(init).includes("two.txt")) {
                return Promise.reject(
                    new ApiError("two.txt is locked by a workflow", 400, {
                        message: "two.txt is locked by a workflow",
                    })
                );
            }
            return Promise.resolve({ message: "ok" });
        };
        (apiClient.del as jest.Mock).mockImplementation(refuseSecond);
        (apiClient.post as jest.Mock).mockImplementation(refuseSecond);
    });

    it("attempts the items after the refused one and names the refused item", async () => {
        const { onSuccess } = mount();
        fireEvent.click(screen.getByRole("button", { name: "Archive" }));

        await waitFor(() => expect(screen.getByText(/Not done:/)).toBeInTheDocument());
        const attempted = attemptedPaths().join(" ");
        expect(attempted).toContain("one.txt");
        expect(attempted).toContain("two.txt");
        expect(attempted).toContain("three.txt");
        const text = screen.getByText(/Not done:/).textContent || "";
        expect(text).toContain("2 of 3 files done");
        expect(text).toContain("two.txt");
        expect(text).toContain("two.txt is locked by a workflow");
        // The dialog stays open on the partial result.
        expect(onSuccess).not.toHaveBeenCalled();
    });

    it("refreshes the list behind the dialog when it is closed after a partial result", async () => {
        const { onSuccess, onDismiss } = mount();
        fireEvent.click(screen.getByRole("button", { name: "Archive" }));
        await waitFor(() => expect(screen.getByText(/Not done:/)).toBeInTheDocument());

        fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
        expect(onSuccess).toHaveBeenCalledWith("archive");
        expect(onDismiss).not.toHaveBeenCalled();
    });
});
