/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The API decides every save, and a role whose rule reads the asset's name, type or tags is offered
 * Edit on the unscoped answer (#2451, #943), so a refused save must show the API's reason in the Edit
 * dialog and keep it open. A 403 leads with what it means for the role; a
 * request the AWS WAF web ACL blocked (also a 403) and other refusals show the API's text alone. The
 * real `updateAsset` wrapper and the real `ApiError` run over a stubbed `apiClient.put`.
 */

import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import createWrapper from "@cloudscape-design/components/test-utils/dom";
import { MemoryRouter } from "react-router-dom";
import { UpdateAsset } from "./UpdateAsset";
import { ApiError } from "../../services/apiClient";
import Synonyms from "../../synonyms";

const mockPut = jest.fn();
jest.mock("../../services/apiClient", () => {
    const actual = jest.requireActual("../../services/apiClient");
    return { ...actual, apiClient: { put: (...args: any[]) => mockPut(...args) } };
});
jest.mock("../../services/APIService", () => ({
    ...jest.requireActual("../../services/APIService"),
    fetchTagsForAsset: jest.fn(() => Promise.resolve([])),
    fetchTagTypesForAsset: jest.fn(() => Promise.resolve([])),
}));
// The compliance schema field is not offered, so the dialog sends only the asset save.
jest.mock("../../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: () => ({ loading: false, failed: false, can: () => false }),
}));

const asset = {
    assetId: "asset1",
    assetName: "model",
    databaseId: "db1",
    description: "a model",
    isDistributable: true,
    tags: [],
};

function mount() {
    const onComplete = jest.fn();
    const onClose = jest.fn();
    render(
        <MemoryRouter>
            <UpdateAsset asset={asset} isOpen={true} onClose={onClose} onComplete={onComplete} />
        </MemoryRouter>
    );
    return { onComplete, onClose };
}

function editDescriptionAndSave(value: string) {
    const field = createWrapper()
        .findAllFormFields()
        .find((f) => f.findLabel()?.getElement().textContent === `${Synonyms.Asset} Description`);
    const input = field?.findControl()?.findInput();
    if (!input) throw new Error("no description input");
    act(() => {
        input.setInputValue(value);
    });
    fireEvent.click(screen.getByRole("button", { name: `Update ${Synonyms.Asset}` }));
}

describe("Edit dialog: a save the API refuses", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        jest.spyOn(console, "log").mockImplementation(() => undefined);
    });

    afterEach(() => jest.restoreAllMocks());

    it("leads a 403 with the role sentence, then the API's reason, and keeps the dialog open", async () => {
        mockPut.mockRejectedValue(
            new ApiError("Not Authorized", 403, { message: "Not Authorized" })
        );
        const { onComplete, onClose } = mount();

        editDescriptionAndSave("a revised model");

        expect(
            await screen.findByText(
                `Your role does not allow editing this ${Synonyms.asset}. Not Authorized`
            )
        ).toBeInTheDocument();
        expect(mockPut).toHaveBeenCalledWith(
            "database/db1/assets/asset1",
            expect.objectContaining({
                body: expect.objectContaining({ description: "a revised model" }),
            })
        );
        expect(screen.queryByText("Update complete")).not.toBeInTheDocument();
        expect(onComplete).not.toHaveBeenCalled();
        expect(onClose).not.toHaveBeenCalled();
    });

    it("shows a WAF block's message alone, without the role sentence", async () => {
        const blocked = "Request blocked by the deployment's AWS WAF web ACL (request ID r-1)";
        mockPut.mockRejectedValue(
            new ApiError(blocked, 403, { message: blocked, blockedBy: "waf", requestId: "r-1" })
        );
        const { onComplete } = mount();

        editDescriptionAndSave("a revised model");

        expect(await screen.findByText(blocked)).toBeInTheDocument();
        expect(screen.queryByText(/does not allow editing/)).not.toBeInTheDocument();
        expect(onComplete).not.toHaveBeenCalled();
    });

    it("shows another refusal's message alone", async () => {
        const invalid = "Asset name contains invalid characters";
        mockPut.mockRejectedValue(new ApiError(invalid, 400, { message: invalid }));
        const { onComplete } = mount();

        editDescriptionAndSave("a revised model");

        expect(await screen.findByText(invalid)).toBeInTheDocument();
        expect(screen.queryByText(/does not allow editing/)).not.toBeInTheDocument();
        expect(onComplete).not.toHaveBeenCalled();
    });

    it("[control] completes when the save is accepted", async () => {
        mockPut.mockResolvedValue({ message: "Asset updated successfully" });
        const { onComplete } = mount();

        editDescriptionAndSave("a revised model");

        await waitFor(() => expect(onComplete).toHaveBeenCalled());
        expect(screen.queryByText("Not Authorized")).not.toBeInTheDocument();
    });
});
