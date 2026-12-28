/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import CompletionModeChoice from "./components/CompletionModeChoice";
import UploadActionBar from "./components/UploadActionBar";
import { readCompletionMode } from "../../transfers/completionPreference";

let mockSessions = true;
let mockUser = "user-1";
jest.mock("../../transfers", () => ({
    uploadSessionsEnabled: () => mockSessions,
    currentUserKey: () => mockUser,
}));
jest.mock("../../transfers/index", () => ({
    uploadSessionsEnabled: () => mockSessions,
    currentUserKey: () => mockUser,
}));

describe("CompletionModeChoice", () => {
    beforeEach(() => {
        window.localStorage.clear();
        mockSessions = true;
        mockUser = "user-1";
    });

    it("defaults to the upload session and explains both choices", () => {
        render(<CompletionModeChoice />);
        const session = screen.getByRole("radio", { name: /Use an upload session/ });
        expect(session).toBeChecked();
        expect(screen.getByRole("radio", { name: /as it finishes/ })).not.toBeChecked();
        expect(screen.getByRole("group", { name: "How files are added" })).toBeInTheDocument();
        expect(screen.getByText(/together when every file has uploaded/)).toBeInTheDocument();
    });

    it("keeps the choice per user", () => {
        const onChange = jest.fn();
        render(<CompletionModeChoice onChange={onChange} />);
        fireEvent.click(screen.getByRole("radio", { name: /as it finishes/ }));
        expect(onChange).toHaveBeenCalledWith("autoMove");
        expect(readCompletionMode()).toBe("autoMove");
        mockUser = "user-2";
        expect(readCompletionMode()).toBe("holdUntilComplete");
    });

    it("is not shown where uploads do not use sessions", () => {
        mockSessions = false;
        const { container } = render(<CompletionModeChoice />);
        expect(container).toBeEmptyDOMElement();
    });
});

describe("UploadActionBar", () => {
    it("shows the summary and says why the main action is off", () => {
        const onPrimary = jest.fn();
        const onCancel = jest.fn();
        render(
            <UploadActionBar
                summary="3 files, 2.0 MB"
                onCancel={onCancel}
                primaryLabel="Finalize and Upload"
                onPrimary={onPrimary}
                primaryDisabled
                blockedReason="Two files have the same path."
            />
        );
        expect(screen.getByTestId("upload-action-summary")).toHaveTextContent("3 files, 2.0 MB");
        const primary = screen.getByRole("button", { name: "Finalize and Upload" });
        expect(primary).toBeDisabled();
        expect(primary).toHaveAccessibleDescription("Two files have the same path.");
        fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
        expect(onCancel).toHaveBeenCalled();
    });
});
