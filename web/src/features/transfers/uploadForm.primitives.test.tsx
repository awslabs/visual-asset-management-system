/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import CompletionModeChoice from "./components/CompletionModeChoice";
import UploadActionBar from "./components/UploadActionBar";
import UploadCallouts from "./components/UploadCallouts";
import UploadSection from "./components/UploadSection";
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

describe("UploadActionBar order", () => {
    it("puts Cancel, Previous and the main action in that order, each doing its own thing", () => {
        const calls: string[] = [];
        render(
            <UploadActionBar
                summary="1 file, 1 B"
                onCancel={() => calls.push("cancel")}
                onPrevious={() => calls.push("previous")}
                primaryLabel="Next"
                onPrimary={() => calls.push("next")}
            />
        );
        const buttons = screen.getAllByRole("button");
        expect(buttons.map((b) => b.textContent)).toEqual(["Cancel", "Previous", "Next"]);
        buttons.forEach((b) => fireEvent.click(b));
        expect(calls).toEqual(["cancel", "previous", "next"]);
    });

    it("has no Previous on a single-page form", () => {
        render(
            <UploadActionBar
                summary=""
                onCancel={jest.fn()}
                primaryLabel="Go"
                onPrimary={jest.fn()}
            />
        );
        expect(screen.queryByRole("button", { name: "Previous" })).toBeNull();
    });
});

describe("CompletionModeChoice, compact", () => {
    beforeEach(() => {
        window.localStorage.clear();
        mockSessions = true;
    });

    it("states the chosen option in one line and both under Learn more", () => {
        render(<CompletionModeChoice />);
        expect(screen.queryByTestId("completion-mode-details")).toBeNull();
        fireEvent.click(screen.getByTestId("completion-mode-learn-more"));
        const details = screen.getByTestId("completion-mode-details");
        expect(details).toHaveTextContent(/together when every file has uploaded/);
        expect(details).toHaveTextContent(/as soon as it has uploaded/);
        fireEvent.click(screen.getByTestId("completion-mode-learn-more"));
        expect(screen.queryByTestId("completion-mode-details")).toBeNull();
    });
});

describe("UploadSection", () => {
    it("toggles, keeps its body mounted while collapsed and can be opened from outside", () => {
        const { rerender } = render(
            <UploadSection title="Files" testId="s" defaultOpen={false} forceOpenKey={0}>
                <span>body</span>
            </UploadSection>
        );
        const toggle = screen.getByTestId("s-toggle");
        expect(toggle).toHaveAttribute("aria-expanded", "false");
        expect(screen.getByText("body")).not.toBeVisible();
        fireEvent.click(toggle);
        expect(toggle).toHaveAttribute("aria-expanded", "true");
        fireEvent.click(toggle);
        rerender(
            <UploadSection title="Files" testId="s" defaultOpen={false} forceOpenKey={1}>
                <span>body</span>
            </UploadSection>
        );
        expect(screen.getByTestId("s-toggle")).toHaveAttribute("aria-expanded", "true");
    });

    it("renders nothing when hidden", () => {
        const { container } = render(
            <UploadSection title="Files" hidden>
                <span>body</span>
            </UploadSection>
        );
        expect(container).toBeEmptyDOMElement();
    });
});

describe("UploadCallouts", () => {
    it("renders nothing without items, lists errors first, and runs an action", () => {
        const { container, rerender } = render(<UploadCallouts items={[]} />);
        expect(container).toBeEmptyDOMElement();
        const act = jest.fn();
        rerender(
            <UploadCallouts
                items={[
                    { id: "i", kind: "info", body: "note" },
                    {
                        id: "e",
                        kind: "error",
                        body: "bad",
                        action: { label: "Show errors", onClick: act },
                    },
                ]}
            />
        );
        const kinds = screen.getAllByRole("listitem").map((li) => li.getAttribute("data-kind"));
        expect(kinds).toEqual(["error", "info"]);
        fireEvent.click(screen.getByRole("button", { name: "Show errors" }));
        expect(act).toHaveBeenCalled();
    });
});
