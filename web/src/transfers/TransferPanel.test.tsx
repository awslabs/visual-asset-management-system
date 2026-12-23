/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import {
    colorBackgroundContainerContent,
    colorTextBodyDefault,
} from "@cloudscape-design/design-tokens";
import { STATE_COPY } from "./copy";
import { __resetDownloadQueueForTests, buildDownloadSnapshot, getDownloadQueue } from "./downloads";
import { buildSnapshot } from "./store";
import { TransferPanel, transferUtility } from "./TransferPanel";
import type { TransferItem, TransferState } from "./types";

let mockWebRouteAllowed = false;
jest.mock("../hooks/useWebRouteAllowed", () => ({
    useWebRouteAllowed: () => mockWebRouteAllowed,
}));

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

const mockHandleStore = {
    get: jest.fn(async () => undefined as any),
    remove: jest.fn(async () => undefined),
};

jest.mock("./index", () => {
    const { StreamScheduler: Scheduler } = jest.requireActual("./scheduler");
    const sharedScheduler = new Scheduler(2);
    return {
        getTransferEngine: () => mockEngine,
        getHandleStore: () => mockHandleStore,
        useTransferSnapshot: () => mockSnapshot,
        currentUserKey: () => "u",
        getStreamScheduler: () => sharedScheduler,
    };
});
jest.mock("../utils/sessionManager", () => ({ registerSignOutHook: jest.fn() }));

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
            expect(row.textContent).toContain(STATE_COPY[state].detail);
        }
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
    it("takes its colours from the Cloudscape design tokens, so it follows the dark theme", () => {
        mockSnapshot = buildSnapshot([item("active")]);
        render(<TransferPanel open onClose={() => undefined} />);
        const panel = screen.getByTestId("transfer-panel");
        expect(panel.style.background).toBe(colorBackgroundContainerContent);
        expect(panel.style.color).toBe(colorTextBodyDefault);
        // Not the unknown variable name that fell back to white (S6-D7).
        expect(panel.getAttribute("style")).not.toContain("--color-background-container-content,");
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

describe("TransferPanel saved file access (#2932)", () => {
    const record = (overrides: any = {}) => ({
        id: "i-needsFiles",
        userId: "u",
        createdAt: 1,
        directories: [],
        files: [],
        ...overrides,
    });
    const fileHandle = (name: string, size: number, perm = "granted") => ({
        kind: "file",
        name,
        queryPermission: jest.fn(async () => perm),
        requestPermission: jest.fn(async () => perm),
        getFile: jest.fn(async () => new File(["x".repeat(size)], name)),
    });

    beforeEach(() => {
        jest.clearAllMocks();
        mockHandleStore.get.mockResolvedValue(undefined);
    });

    it("offers nothing extra when no handles were saved", async () => {
        mockSnapshot = buildSnapshot([item("needsFiles")]);
        render(<TransferPanel open onClose={() => undefined} />);
        await Promise.resolve();
        expect(screen.queryByRole("button", { name: /Allow access/ })).toBeNull();
        expect(screen.getByRole("button", { name: "Choose files" })).toBeTruthy();
    });

    it("with a stored handle, the row does not also tell the user to choose the files again", async () => {
        mockHandleStore.get.mockResolvedValue(
            record({ files: [{ relativeKey: "a.bin", handle: fileHandle("a.bin", 100) }] })
        );
        mockSnapshot = buildSnapshot([item("needsFiles")]);
        render(<TransferPanel open onClose={() => undefined} />);
        await screen.findByRole("button", { name: /Allow access and continue/ });
        const row = document.querySelector('[data-transfer-state="needsFiles"]')!;
        expect(row.textContent).toContain("allow access to continue the upload");
        expect(row.textContent).not.toMatch(/Choose the same files again/);
        expect(row.textContent).not.toMatch(/without choosing them again/);
        // Choose files stays as the other way in.
        expect(screen.getByRole("button", { name: "Choose files" })).toBeTruthy();
    });

    it("without a stored handle, the row keeps the choose-again text", async () => {
        mockSnapshot = buildSnapshot([item("needsFiles")]);
        render(<TransferPanel open onClose={() => undefined} />);
        await Promise.resolve();
        const row = document.querySelector('[data-transfer-state="needsFiles"]')!;
        expect(row.textContent).toContain("Choose the same files again to continue");
        expect(row.textContent).not.toMatch(/Allow access/);
    });

    it("resumes with the saved files when access is granted", async () => {
        mockHandleStore.get.mockResolvedValue(
            record({ files: [{ relativeKey: "a.bin", handle: fileHandle("a.bin", 100) }] })
        );
        mockSnapshot = buildSnapshot([item("needsFiles")]);
        render(<TransferPanel open onClose={() => undefined} />);
        fireEvent.click(await screen.findByRole("button", { name: /Allow access and continue/ }));
        await waitFor(() => expect(mockEngine.reselect).toHaveBeenCalledTimes(1));
        const [id, sources] = mockEngine.reselect.mock.calls[0];
        expect(id).toBe("i-needsFiles");
        expect(sources[0]).toMatchObject({ relativeKey: "a.bin", sizeBytes: 100 });
    });

    it("says so and keeps the choose-again buttons when access is denied", async () => {
        mockHandleStore.get.mockResolvedValue(
            record({
                files: [{ relativeKey: "a.bin", handle: fileHandle("a.bin", 100, "denied") }],
            })
        );
        mockSnapshot = buildSnapshot([item("needsFiles")]);
        render(<TransferPanel open onClose={() => undefined} />);
        fireEvent.click(await screen.findByRole("button", { name: /Allow access and continue/ }));
        expect(await screen.findByText(/Access was not allowed/)).toBeTruthy();
        expect(mockEngine.reselect).not.toHaveBeenCalled();
        expect(screen.getByRole("button", { name: "Choose files" })).toBeTruthy();
    });

    it("forgets a stale handle and falls back to choosing the files", async () => {
        const gone = fileHandle("a.bin", 1);
        gone.getFile.mockRejectedValue(new DOMException("gone", "NotFoundError"));
        mockHandleStore.get.mockResolvedValue(
            record({ files: [{ relativeKey: "a.bin", handle: gone }] })
        );
        mockSnapshot = buildSnapshot([item("needsFiles")]);
        render(<TransferPanel open onClose={() => undefined} />);
        fireEvent.click(await screen.findByRole("button", { name: /Allow access and continue/ }));
        expect(await screen.findByText(/could not be opened/)).toBeTruthy();
        expect(mockHandleStore.remove).toHaveBeenCalledWith("i-needsFiles");
        expect(screen.queryByRole("button", { name: /Allow access/ })).toBeNull();
        expect(screen.getByRole("button", { name: "Choose files" })).toBeTruthy();
    });
});

describe("TransferPanel Open Transfers page link", () => {
    afterEach(() => {
        mockWebRouteAllowed = false;
    });

    it("shows the link only when the API's web-route answer allows /transfers", () => {
        mockSnapshot = buildSnapshot([item("active")]);
        mockWebRouteAllowed = true;
        const { unmount } = render(<TransferPanel open onClose={() => undefined} />);
        expect(screen.getByRole("link", { name: "Open Transfers page" })).toHaveAttribute(
            "href",
            "#/transfers/"
        );
        unmount();

        mockWebRouteAllowed = false;
        render(<TransferPanel open onClose={() => undefined} />);
        expect(screen.queryByRole("link", { name: "Open Transfers page" })).toBeNull();
    });

    it("keeps the panel and its rows working when the web route is not allowed", () => {
        mockWebRouteAllowed = false;
        mockSnapshot = buildSnapshot([item("paused")]);
        render(<TransferPanel open onClose={() => undefined} />);
        expect(screen.getByTestId("transfer-panel")).toBeInTheDocument();
        expect(screen.getByTestId("transfer-row")).toBeInTheDocument();
        fireEvent.click(screen.getByRole("button", { name: "Resume" }));
        expect(mockEngine.resume).toHaveBeenCalled();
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

describe("downloads in the panel and the Transfers button (#2938)", () => {
    beforeEach(() => {
        sessionStorage.clear();
        __resetDownloadQueueForTests();
        mockSnapshot = buildSnapshot([]);
    });

    const start = (name: string, retry?: () => void) =>
        getDownloadQueue().begin({
            databaseId: "db",
            assetId: "asset-1",
            fileName: name,
            sizeBytes: 100,
            retry,
        });

    it("lists a download beside the uploads, with its state and Cancel", async () => {
        mockSnapshot = buildSnapshot([item("active")]);
        const h = start("scene/big.bin");
        await h.acquire();
        h.progress(50, 100);
        render(<TransferPanel open onClose={() => undefined} />);
        const row = screen.getByTestId("download-row");
        expect(row.getAttribute("data-download-state")).toBe("active");
        expect(row.textContent).toContain("scene/big.bin");
        expect(screen.getAllByTestId("transfer-row")).toHaveLength(1);
        fireEvent.click(within(row).getByRole("button", { name: "Cancel" }));
        await waitFor(() =>
            expect(screen.getByTestId("download-row").getAttribute("data-download-state")).toBe(
                "cancelled"
            )
        );
        expect(h.cancelled).toBe(true);
    });

    it("offers Retry on a failed download and runs it again", async () => {
        const run = jest.fn();
        const h = start("a.bin", run);
        await h.acquire();
        h.fail("The connection was lost");
        render(<TransferPanel open onClose={() => undefined} />);
        expect(screen.getByText("The connection was lost")).toBeTruthy();
        fireEvent.click(screen.getByRole("button", { name: "Retry" }));
        expect(run).toHaveBeenCalledTimes(1);
    });

    it("says a fallback download cannot resume", async () => {
        const h = start("plain.bin");
        await h.acquire();
        h.notResumable();
        render(<TransferPanel open onClose={() => undefined} />);
        expect(screen.getByTestId("download-no-resume").textContent).toMatch(/cannot pick up/);
    });

    it("shows an interrupted download after a reload and lets the user dismiss it", async () => {
        const h = start("gone.bin");
        await h.acquire();
        h.progress(10, 100);
        __resetDownloadQueueForTests();
        render(<TransferPanel open onClose={() => undefined} />);
        // A new page session reads the stored row.
        getDownloadQueue().load();
        await waitFor(() =>
            expect(screen.getByTestId("download-row").getAttribute("data-download-state")).toBe(
                "interrupted"
            )
        );
        fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));
        await waitFor(() => expect(screen.queryByTestId("download-row")).toBeNull());
    });

    it("counts downloads in the Transfers button and weighs the percent by bytes", () => {
        const open = (state: any, done: number) => ({
            id: state + done,
            userId: "u",
            databaseId: "d",
            assetId: "a",
            fileName: "f",
            sizeBytes: 100,
            bytesDone: done,
            state,
            resumable: true,
            createdAt: 1,
            canRetry: false,
        });
        const downloads = buildDownloadSnapshot([open("active", 100)]);
        // Uploads hold one unfinished 100-byte file with 40 sent; the download is complete bytes-wise.
        const uploads = buildSnapshot([item("active")]);
        const utility = transferUtility(uploads, false, jest.fn(), downloads)!;
        expect(utility.ariaLabel).toContain("2 in progress");
        expect(utility.text).toBe("Transfers 70%");
        // Downloads alone still show the button.
        const alone = transferUtility(buildSnapshot([]), false, jest.fn(), downloads)!;
        expect(alone.text).toBe("Transfers 100%");
    });
});
