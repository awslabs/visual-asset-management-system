/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { TRANSFER_STATES_NEEDING_USER } from "../common/constants/transfers";
import { STATE_COPY } from "./copy";
import { buildSnapshot } from "./store";
import { TransferPanel, transferUtility } from "./TransferPanel";
import type { TransferItem, TransferState } from "./types";

const mockEngine = {
    pause: jest.fn(),
    resume: jest.fn(),
    cancel: jest.fn(),
    dismiss: jest.fn(),
    reselect: jest.fn(),
    finishWithoutFailed: jest.fn(),
    uploadAgain: jest.fn(),
};
let mockSnapshot = buildSnapshot([]);
let mockLoadState: "loading" | "ready" | "error" = "ready";

jest.mock("./index", () => ({
    getTransferEngine: () => mockEngine,
    useTransferSnapshot: () => mockSnapshot,
    useTransfersLoadState: () => mockLoadState,
}));

function item(state: TransferState, overrides: Partial<TransferItem> = {}): TransferItem {
    return {
        id: `i-${state}`,
        userId: "u",
        sessionId: "s",
        databaseId: "db",
        assetId: "asset-1",
        assetLabel: "Asset One",
        completionMode: "autoMove",
        state,
        createdAt: 1,
        files: [
            {
                relativeKey: "a.bin",
                sizeBytes: 100,
                lastModified: 1,
                state: "uploading",
                partsDone: 0,
                bytesDone: 40,
            },
        ],
        canResume: true,
        canAbort: true,
        ...overrides,
    };
}

const isDisabled = (button: HTMLElement) =>
    button.hasAttribute("disabled") || button.getAttribute("aria-disabled") === "true";

const ALL_STATES = Object.keys(STATE_COPY) as TransferState[];

describe("state copy", () => {
    it.each(ALL_STATES)("%s names what happened and what to do", (state) => {
        const copy = STATE_COPY[state];
        expect(copy.label.length).toBeGreaterThan(2);
        expect(copy.detail.length).toBeGreaterThan(20);
    });

    it("covers exactly the thirteen states", () => {
        expect(ALL_STATES).toHaveLength(13);
    });
});

describe("TransferPanel", () => {
    beforeEach(() => jest.clearAllMocks());

    it("renders every state's label and detail", () => {
        mockSnapshot = buildSnapshot(ALL_STATES.map((state) => item(state)));
        render(<TransferPanel open onClose={() => undefined} />);
        for (const state of ALL_STATES) {
            const row = document.querySelector(`[data-transfer-state="${state}"]`)!;
            expect(row.textContent).toContain(STATE_COPY[state].label);
            // Every state keeps its full sentence as the pill's tooltip.
            expect(
                row.querySelector('[data-testid="transfer-state-pill"]')!.getAttribute("title")
            ).toBe(STATE_COPY[state].detail);
            // The states that need the user also show it as a line; the others rely on the pill.
            const shown = row.textContent!.includes(STATE_COPY[state].detail);
            expect(shown).toBe(TRANSFER_STATES_NEEDING_USER.includes(state));
        }
    });

    it("puts the sentence of every state in the live region text", () => {
        mockSnapshot = buildSnapshot(ALL_STATES.map((state) => item(state, { id: `i-${state}` })));
        render(<TransferPanel open={false} onClose={() => undefined} />);
        const live = document.querySelector("[hidden]")!.textContent!;
        for (const state of ALL_STATES) expect(live).toContain(STATE_COPY[state].detail);
    });

    it("groups uploads to one target under a header, and only then", () => {
        mockSnapshot = buildSnapshot([
            item("active", { id: "a1", assetId: "same" }),
            item("paused", { id: "a2", assetId: "same" }),
            item("active", { id: "b1", assetId: "other" }),
        ]);
        render(<TransferPanel open onClose={() => undefined} />);
        const headers = screen.getAllByTestId("transfer-group-header");
        expect(headers).toHaveLength(1);
        expect(headers[0].textContent).toContain("2 uploads");
        expect(screen.getAllByTestId("transfer-row")).toHaveLength(3);
    });

    it("enables Resume and Cancel only from the API flags", () => {
        mockSnapshot = buildSnapshot([item("failed", { canResume: false, canAbort: false })]);
        render(<TransferPanel open onClose={() => undefined} />);
        const resume = screen.getByRole("button", { name: "Resume" });
        const cancel = screen.getByRole("button", { name: "Cancel" });
        expect(isDisabled(resume)).toBe(true);
        expect(isDisabled(cancel)).toBe(true);
        fireEvent.click(resume);
        fireEvent.click(cancel);
        expect(mockEngine.resume).not.toHaveBeenCalled();
        expect(mockEngine.cancel).not.toHaveBeenCalled();
    });

    it("calls the mockEngine when the flags allow it", () => {
        mockSnapshot = buildSnapshot([item("paused")]);
        render(<TransferPanel open onClose={() => undefined} />);
        fireEvent.click(screen.getByRole("button", { name: "Resume" }));
        fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
        expect(mockEngine.resume).toHaveBeenCalledWith("i-paused");
        expect(mockEngine.cancel).toHaveBeenCalledWith("i-paused");
    });

    it("closes on Escape and has a polite live region", () => {
        mockSnapshot = buildSnapshot([item("active")]);
        const onClose = jest.fn();
        const { container } = render(<TransferPanel open onClose={onClose} />);
        fireEvent.keyDown(document, { key: "Escape" });
        expect(onClose).toHaveBeenCalled();
        expect(container.ownerDocument.querySelector('[aria-live="polite"]')).toBeTruthy();
    });

    it("renders nothing visible when closed", () => {
        mockSnapshot = buildSnapshot([item("active")]);
        render(<TransferPanel open={false} onClose={() => undefined} />);
        expect(screen.queryByTestId("transfer-panel")).toBeNull();
    });
});

describe("transferUtility", () => {
    it("is absent with no transfers", () => {
        expect(transferUtility(buildSnapshot([]), false, jest.fn())).toBeNull();
    });

    it("shows the count in the label and flags items that need the user", () => {
        const utility = transferUtility(buildSnapshot([item("signInRequired")]), false, jest.fn())!;
        expect(utility.text).toMatch(/^Transfers \d+%$/);
        expect(utility.badge).toBe(true);
        expect(utility.ariaLabel).toContain("1 in progress");
    });
});

describe("mockSnapshot totals", () => {
    it("counts unfinished items and their aggregate progress", () => {
        const s = buildSnapshot([item("active"), item("succeeded")]);
        expect(s.activeCount).toBe(1);
        expect(s.aggregatePercent).toBe(40);
    });
});

describe("TransferPanel theme and focus", () => {
    beforeEach(() => {
        mockLoadState = "ready";
    });

    it("takes its colours from the VAMS theme classes, so it follows the dark theme", () => {
        mockSnapshot = buildSnapshot([item("active")]);
        render(<TransferPanel open onClose={() => undefined} />);
        const panel = screen.getByTestId("transfer-panel");
        // Tailwind classes bound to the theme variables; no inline colour.
        expect(panel.className).toContain("bg-surface-container");
        expect(panel.className).toContain("text-text-primary");
        expect(panel.className).toContain("orchestration-root");
        expect(panel.getAttribute("style")).toBeNull();
    });

    it("returns focus to the Transfers button when the panel closes", () => {
        mockSnapshot = buildSnapshot([item("active")]);
        function Host() {
            const [open, setOpen] = React.useState(false);
            return (
                <>
                    <button aria-label="Transfers, 1 in progress" onClick={() => setOpen(true)}>
                        Transfers
                    </button>
                    <TransferPanel open={open} onClose={() => setOpen(false)} />
                </>
            );
        }
        render(<Host />);
        const button = screen.getByRole("button", { name: /^Transfers/ });
        button.focus();
        fireEvent.click(button);
        expect(screen.getByTestId("transfer-panel")).toBeInTheDocument();
        fireEvent.keyDown(document, { key: "Escape" });
        expect(screen.queryByTestId("transfer-panel")).toBeNull();
        expect(document.activeElement).toBe(button);
    });
});

describe("TransferPanel Upload again", () => {
    beforeEach(() => jest.clearAllMocks());

    const changedFile = {
        relativeKey: "a.bin",
        sizeBytes: 100,
        lastModified: 1,
        state: "failed" as const,
        partsDone: 0,
        bytesDone: 0,
        changed: true,
        error: "This file changed since the upload started.",
    };

    it("names the reason on the row and starts a new session for that file", () => {
        mockSnapshot = buildSnapshot([item("failed", { files: [changedFile] })]);
        render(<TransferPanel open onClose={() => undefined} />);
        expect(screen.getByTestId("transfer-failed-file").textContent).toContain(
            "This file changed since the upload started."
        );
        fireEvent.click(screen.getByRole("button", { name: "Upload a.bin again" }));
        expect(mockEngine.uploadAgain).toHaveBeenCalledWith("i-failed", "a.bin");
    });

    it("is disabled from the API's canResume, not from anything the client works out", () => {
        mockSnapshot = buildSnapshot([item("failed", { canResume: false, files: [changedFile] })]);
        render(<TransferPanel open onClose={() => undefined} />);
        const button = screen.getByRole("button", { name: "Upload a.bin again" });
        expect(isDisabled(button)).toBe(true);
        fireEvent.click(button);
        expect(mockEngine.uploadAgain).not.toHaveBeenCalled();
    });

    it("is not offered for a file that failed for another reason", () => {
        mockSnapshot = buildSnapshot([
            item("failed", {
                files: [{ ...changedFile, changed: false, error: "A part failed." }],
            }),
        ]);
        render(<TransferPanel open onClose={() => undefined} />);
        expect(screen.queryByRole("button", { name: /Upload .* again/ })).toBeNull();
    });

    it("shows the path without its leading slash, in the text and the button's name", () => {
        mockSnapshot = buildSnapshot([
            item("failed", { files: [{ ...changedFile, relativeKey: "/changed.bin" }] }),
        ]);
        render(<TransferPanel open onClose={() => undefined} />);
        expect(screen.getByTestId("transfer-failed-file").textContent).toMatch(/^changed\.bin: /);
        fireEvent.click(screen.getByRole("button", { name: "Upload changed.bin again" }));
        // The engine still gets the stored key.
        expect(mockEngine.uploadAgain).toHaveBeenCalledWith("i-failed", "/changed.bin");
    });
});

describe("TransferPanel live region", () => {
    it("is announced to screen readers but never drawn on the page (W4R2-D3)", () => {
        mockSnapshot = buildSnapshot([
            item("active"),
            item("needsFiles", { id: "i2", assetLabel: "Two" }),
        ]);
        // The panel is closed, as on every other page: only the live region renders.
        const { container } = render(<TransferPanel open={false} onClose={() => undefined} />);
        const strip = screen.getByText(/Asset One: Uploading/);
        expect(strip.hasAttribute("hidden")).toBe(true);
        expect(strip.textContent).toContain("Two: Needs files");
        // The announcer Cloudscape reads from is present.
        expect(container.ownerDocument.querySelector('[aria-live="polite"]')).toBeTruthy();
        // Nothing the user can see: no visible node carries the summary.
        const visible = Array.from(container.ownerDocument.body.querySelectorAll("*")).filter(
            (node) =>
                !node.closest("[hidden]") &&
                !node.closest("[aria-live]") &&
                Array.from(node.childNodes).some(
                    (child) =>
                        child.nodeType === Node.TEXT_NODE &&
                        (child.textContent ?? "").includes("Asset One: Uploading")
                )
        );
        expect(visible).toHaveLength(0);
    });
});

describe("TransferPanel states", () => {
    beforeEach(() => {
        mockLoadState = "ready";
    });

    it("shows the empty state with the Synonyms word", () => {
        mockSnapshot = buildSnapshot([]);
        render(<TransferPanel open onClose={() => undefined} />);
        expect(screen.getByTestId("transfer-empty").textContent).toContain("No transfers");
    });

    it("shows a loading state and an error state with an alert role", () => {
        mockSnapshot = buildSnapshot([]);
        mockLoadState = "loading";
        const { rerender } = render(<TransferPanel open onClose={() => undefined} />);
        expect(screen.getByRole("status").textContent).toContain("Loading transfers");
        mockLoadState = "error";
        rerender(<TransferPanel open onClose={() => undefined} />);
        expect(screen.getByRole("alert").textContent).toContain("could not be loaded");
    });

    it("shows the aggregate bar with a progressbar role while something is in progress", () => {
        mockSnapshot = buildSnapshot([item("active"), item("paused", { id: "p" })]);
        render(<TransferPanel open onClose={() => undefined} />);
        const bars = screen.getAllByRole("progressbar");
        // One aggregate bar and one per unfinished row.
        expect(bars).toHaveLength(3);
        expect(screen.getByTestId("transfer-aggregate").textContent).toContain("%");
    });

    it("gives a finished row no progress bar and a Dismiss action", () => {
        mockSnapshot = buildSnapshot([item("succeeded")]);
        render(<TransferPanel open onClose={() => undefined} />);
        expect(screen.queryByRole("progressbar")).toBeNull();
        fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));
        expect(mockEngine.dismiss).toHaveBeenCalledWith("i-succeeded");
    });
});
