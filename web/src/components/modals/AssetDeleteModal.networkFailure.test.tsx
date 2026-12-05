/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Delete File dialog archives or permanently deletes through APIService. A request that got no
 * reply shows the shared message for a write whose outcome is unknown instead of the browser's
 * "Failed to fetch"; a refused call keeps the API's message.
 */

import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import createWrapper from "@cloudscape-design/components/test-utils/dom";
import AssetDeleteModal from "./AssetDeleteModal";
import { ApiError, apiClient } from "../../services/apiClient";
import { WRITE_OUTCOME_UNKNOWN_MESSAGE } from "../../services/networkFailure";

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

const file = { name: "f1.txt", relativePath: "/f1.txt", isFolder: false };

const mount = () =>
    render(
        <AssetDeleteModal
            visible={true}
            onDismiss={() => undefined}
            onSuccess={() => undefined}
            mode="file"
            selectedFiles={[file]}
            databaseId="db1"
            assetId="a1"
        />
    );

function present<T>(value: T | null | undefined, what: string): T {
    if (value === null || value === undefined) throw new Error(`no ${what}`);
    return value;
}

const content = () =>
    present(createWrapper(document.body).findModal(), "delete dialog").findContent();

const archive = () => fireEvent.click(screen.getByRole("button", { name: "Archive" }));

const deletePermanently = () => {
    present(content().findToggle(), "permanent delete toggle").findNativeInput().click();
    present(content().findInput(), "confirmation input").setInputValue("delete");
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
};

const alertText = async () => {
    await waitFor(() => expect(createWrapper(document.body).findAlert()).not.toBeNull());
    return present(createWrapper(document.body).findAlert(), "error alert")
        .findContent()
        .getElement().textContent;
};

describe("Delete File dialog request failures", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        jest.spyOn(console, "log").mockImplementation(() => undefined);
        jest.spyOn(console, "error").mockImplementation(() => undefined);
    });

    afterEach(() => jest.restoreAllMocks());

    it("says an archive that got no reply may have been carried out", async () => {
        (apiClient.del as jest.Mock).mockRejectedValue(new TypeError("Failed to fetch"));
        mount();
        archive();

        expect(await alertText()).toBe(WRITE_OUTCOME_UNKNOWN_MESSAGE);
        expect(apiClient.del).toHaveBeenCalledWith(
            "database/db1/assets/a1/archiveFile",
            expect.anything()
        );
    });

    it("says a permanent delete that got no reply may have been carried out", async () => {
        (apiClient.del as jest.Mock).mockRejectedValue(new TypeError("Failed to fetch"));
        mount();
        deletePermanently();

        expect(await alertText()).toBe(WRITE_OUTCOME_UNKNOWN_MESSAGE);
        expect(apiClient.del).toHaveBeenCalledWith(
            "database/db1/assets/a1/deleteFile",
            expect.anything()
        );
    });

    it("[control] keeps the API's message for a refused archive", async () => {
        (apiClient.del as jest.Mock).mockRejectedValue(new ApiError("Not Authorized", 403));
        mount();
        archive();

        expect(await alertText()).toBe("Not Authorized");
    });

    it("[control] keeps the API's message for a refused permanent delete", async () => {
        (apiClient.del as jest.Mock).mockRejectedValue(new ApiError("Not Authorized", 403));
        mount();
        deletePermanently();

        expect(await alertText()).toBe("Not Authorized");
    });

    it("[control] keeps the dialog's own wording for a failure with no message", async () => {
        (apiClient.del as jest.Mock).mockRejectedValue({});
        mount();
        archive();

        expect(await alertText()).toBe("Failed to archive file.");
    });
});
