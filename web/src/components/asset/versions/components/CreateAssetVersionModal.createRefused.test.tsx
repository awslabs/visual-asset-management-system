/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * A create the API refuses says the version was not created and why, with no Retry: the dialog's
 * Retry reloads the file list and does not create.
 */
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { CreateAssetVersionModal } from "./CreateAssetVersionModal";
import * as AssetVersionService from "../../../../services/AssetVersionService";
import * as APIService from "../../../../services/APIService";

jest.mock("react-router", () => ({
    ...jest.requireActual("react-router"),
    useParams: () => ({ databaseId: "db1", assetId: "a1" }),
}));
jest.mock("../../../../services/APIService", () => ({
    fetchAssetS3Files: jest.fn(),
}));
jest.mock("../../../../services/AssetVersionService", () => ({
    createAssetVersion: jest.fn(),
    fetchAssetVersion: jest.fn(),
    fetchAssetVersions: jest.fn(() => new Promise(() => undefined)),
    fetchFileVersions: jest.fn(),
}));
jest.mock("./AvailableFilesContainer", () => ({ AvailableFilesContainer: () => null }));
jest.mock("./SelectedFilesContainer", () => ({ SelectedFilesContainer: () => null }));
jest.mock("./FileVersionsContainer", () => ({ FileVersionsContainer: () => null }));
jest.mock("./BaseVersionSelectionContainer", () => ({
    BaseVersionSelectionContainer: () => null,
}));

const FILES = [{ key: "a1/x.glb", relativePath: "/x.glb", isFolder: false, versionId: "v1" }];

async function createWithComment(onSuccess = jest.fn()) {
    render(<CreateAssetVersionModal visible={true} onDismiss={jest.fn()} onSuccess={onSuccess} />);
    await waitFor(() => expect(APIService.fetchAssetS3Files).toHaveBeenCalled());
    await userEvent.type(
        screen.getByPlaceholderText("Enter a comment for the version (required)"),
        "release"
    );
    await userEvent.click(screen.getByRole("button", { name: "Create Version" }));
    return onSuccess;
}

describe("CreateAssetVersionModal — a refused create", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        jest.spyOn(console, "log").mockImplementation(() => undefined);
        jest.spyOn(console, "error").mockImplementation(() => undefined);
        (APIService.fetchAssetS3Files as jest.Mock).mockResolvedValue([true, FILES]);
    });

    afterEach(() => {
        jest.restoreAllMocks();
    });

    it("says the version was not created and the API's reason, with no Retry", async () => {
        (AssetVersionService.createAssetVersion as jest.Mock).mockResolvedValue([
            false,
            "Not Authorized",
        ]);
        const onSuccess = await createWithComment();
        expect(
            await screen.findByText("Failed to create version: Not Authorized")
        ).toBeInTheDocument();
        expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
        expect(onSuccess).not.toHaveBeenCalled();
        // The file list is not reloaded by the refusal.
        const loads = (APIService.fetchAssetS3Files as jest.Mock).mock.calls.length;
        await new Promise((resolve) => setTimeout(resolve, 0));
        expect((APIService.fetchAssetS3Files as jest.Mock).mock.calls.length).toBe(loads);
    });

    it("[control] closes on a created version", async () => {
        (AssetVersionService.createAssetVersion as jest.Mock).mockResolvedValue([
            true,
            { success: true },
        ]);
        const onSuccess = await createWithComment();
        await waitFor(() => expect(onSuccess).toHaveBeenCalledTimes(1));
        expect(screen.queryByText(/Failed to create version/)).toBeNull();
    });
});
