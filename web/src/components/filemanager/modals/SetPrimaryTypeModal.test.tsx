/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Set Primary Type is offered to every role that can open the asset, so a refused update must show
 * the API's reason in the dialog. The real `setPrimaryType` wrapper runs over a stubbed `apiClient`.
 */

import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { SetPrimaryTypeModal } from "./SetPrimaryTypeModal";
import type { FileTree } from "../types/FileManagerTypes";

const mockPut = jest.fn();
jest.mock("../../../services/apiClient", () => {
    const actual = jest.requireActual("../../../services/apiClient");
    return { ...actual, apiClient: { put: (...args: any[]) => mockPut(...args) } };
});

const file: FileTree = {
    name: "a.glb",
    displayName: "a.glb",
    relativePath: "/a.glb",
    keyPrefix: "a1/a.glb",
    level: 1,
    expanded: false,
    subTree: [],
    isFolder: false,
};

function renderModal(onSuccess = jest.fn(), onDismiss = jest.fn()) {
    render(
        <SetPrimaryTypeModal
            visible={true}
            onDismiss={onDismiss}
            selectedFiles={[file]}
            databaseId="db1"
            assetId="a1"
            onSuccess={onSuccess}
        />
    );
    return { onSuccess, onDismiss };
}

describe("SetPrimaryTypeModal — refused update", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        jest.spyOn(console, "log").mockImplementation(() => undefined);
    });

    afterEach(() => {
        jest.restoreAllMocks();
    });

    it("shows the API's reason and keeps the dialog open when the update is refused", async () => {
        mockPut.mockRejectedValue(Object.assign(new Error("Not Authorized"), { status: 403 }));
        const { onSuccess, onDismiss } = renderModal();

        fireEvent.click(screen.getByRole("button", { name: "Set Primary Type" }));

        expect(
            await screen.findByText("Failed to update primary type: a.glb: Not Authorized")
        ).toBeInTheDocument();
        expect(mockPut).toHaveBeenCalledWith("database/db1/assets/a1/setPrimaryFile", {
            body: { filePath: "/a.glb", primaryType: "", primaryTypeOther: null },
        });
        expect(onSuccess).not.toHaveBeenCalled();
        expect(onDismiss).not.toHaveBeenCalled();
    });

    it("[control] closes the dialog when the update succeeds", async () => {
        mockPut.mockResolvedValue({ success: true, message: "Primary type updated" });
        const { onSuccess, onDismiss } = renderModal();

        fireEvent.click(screen.getByRole("button", { name: "Set Primary Type" }));

        await screen.findByRole("button", { name: "Set Primary Type" });
        await new Promise((resolve) => setTimeout(resolve, 0));
        expect(onSuccess).toHaveBeenCalled();
        expect(onDismiss).toHaveBeenCalled();
    });
});
