/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { TRANSFER_STATES_NEEDING_USER } from "../common/constants/transfers";
import { STATE_COPY } from "./copy";
import { __resetDownloadQueueForTests, buildDownloadSnapshot, getDownloadQueue } from "./downloads";
import { buildSnapshot } from "./store";
import { TransferPanel, panelItems, transferUtility } from "./TransferPanel";
import { TRANSFER_PANEL_MAX_ROWS } from "../common/constants/transfers";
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
    refreshFileStates: jest.fn(),
    uploadAgain: jest.fn(),
    startAgain: jest.fn().mockResolvedValue("queued"),
    adoptRemote: jest.fn(),
};
const mockHandleStore = {
    get: jest.fn(async () => undefined as any),
    remove: jest.fn(async () => undefined),
};
let mockSnapshot = buildSnapshot([]);
let mockLoadState: "loading" | "ready" | "error" = "ready";

jest.mock("./index", () => {
    const { StreamScheduler: Scheduler } = jest.requireActual("./scheduler");
    const sharedScheduler = new Scheduler(2);
    return {
        refreshRemoteSessions: jest.fn().mockResolvedValue(undefined),
        getTransferEngine: () => mockEngine,
        useTransferSnapshot: () => mockSnapshot,
        getHandleStore: () => mockHandleStore,
        useTransfersLoadState: () => mockLoadState,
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

/** Opens a row's overflow menu with the keyboard, as a person does. */
async function openMenu(rowState?: string) {
    const row = rowState
        ? document.querySelector(`[data-transfer-state="${rowState}"]`)!
        : document.body;
    const trigger = within(row as HTMLElement).getByRole("button", {
        name: /^More actions for /,
    });
    trigger.focus();
    await userEvent.keyboard("{Enter}");
    return screen.findByRole("menu");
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

    it("enables Resume and Cancel only from the API flags", async () => {
        mockSnapshot = buildSnapshot([item("failed", { canResume: false, canAbort: false })]);
        render(<TransferPanel open onClose={() => undefined} />);
        const resume = screen.getByRole("button", { name: "Retry failed files" });
        expect(isDisabled(resume)).toBe(true);
        fireEvent.click(resume);
        expect(mockEngine.resume).not.toHaveBeenCalled();
        await openMenu();
        const cancel = screen.getByRole("menuitem", { name: "Abort upload session" });
        expect(isDisabled(cancel)).toBe(true);
        await userEvent.click(cancel);
        expect(mockEngine.cancel).not.toHaveBeenCalled();
    });

    it("calls the engine when the flags allow it, Cancel from the overflow menu", async () => {
        mockSnapshot = buildSnapshot([item("paused")]);
        render(<TransferPanel open onClose={() => undefined} />);
        fireEvent.click(screen.getByRole("button", { name: "Resume" }));
        expect(mockEngine.resume).toHaveBeenCalledWith("i-paused");
        // Cancel is not an icon button on the row.
        expect(screen.queryByRole("button", { name: "Cancel" })).toBeNull();
        await openMenu();
        await userEvent.click(screen.getByRole("menuitem", { name: "Cancel" }));
        // Cancelling ends the session, so it asks first.
        expect(mockEngine.cancel).not.toHaveBeenCalled();
        await userEvent.click(await screen.findByRole("button", { name: "Abort upload" }));
        expect(mockEngine.cancel).toHaveBeenCalledWith("i-paused");
    });

    it("closes only the menu, not the panel, when Escape is pressed inside a row menu", async () => {
        mockSnapshot = buildSnapshot([item("active")]);
        const onClose = jest.fn();
        render(<TransferPanel open onClose={onClose} />);
        await openMenu();
        await userEvent.keyboard("{Escape}");
        expect(screen.queryByRole("menu")).toBeNull();
        expect(onClose).not.toHaveBeenCalled();
        // With no menu open, Escape closes the panel.
        fireEvent.keyDown(document.body, { key: "Escape" });
        expect(onClose).toHaveBeenCalledTimes(1);
    });

    it("shows at most two icon actions per row, with the rest in a labelled menu", async () => {
        mockSnapshot = buildSnapshot(ALL_STATES.map((state) => item(state)));
        render(<TransferPanel open onClose={() => undefined} />);
        for (const state of ALL_STATES) {
            const row = document.querySelector(`[data-transfer-state="${state}"]`) as HTMLElement;
            const icons = within(row)
                .getAllByRole("button", { hidden: false })
                .filter((b) => b.getAttribute("data-action") !== "more");
            expect(icons.length).toBeLessThanOrEqual(2);
            const more = within(row).queryByRole("button", { name: /^More actions for / });
            if (more) expect(more.getAttribute("aria-label")).toBe("More actions for Asset One");
        }
    });

    it("offers the right menu items per state", async () => {
        const expected: Record<string, string[]> = {
            active: ["Cancel"],
            needsFiles: ["Choose a folder", "Cancel"],
            failed: ["Abort upload session", "Dismiss"],
        };
        for (const [state, labels] of Object.entries(expected)) {
            mockSnapshot = buildSnapshot([item(state as TransferState)]);
            const { unmount } = render(<TransferPanel open onClose={() => undefined} />);
            await openMenu();
            const items = screen.getAllByRole("menuitem").map((el) => el.textContent);
            expect(items).toEqual(labels);
            unmount();
        }
        // A finished row has Dismiss and no menu.
        mockSnapshot = buildSnapshot([item("succeeded")]);
        render(<TransferPanel open onClose={() => undefined} />);
        expect(screen.queryByRole("button", { name: /^More actions/ })).toBeNull();
    });

    it("offers Retry failed files and Submit with the failed files left out on a failed row", async () => {
        mockSnapshot = buildSnapshot([item("failed")]);
        render(<TransferPanel open onClose={() => undefined} />);
        await userEvent.click(screen.getByRole("button", { name: "Retry failed files" }));
        expect(mockEngine.resume).toHaveBeenCalledWith("i-failed");
        await userEvent.click(
            screen.getByRole("button", { name: "Submit with the failed files left out" })
        );
        const dialog = await screen.findByTestId("end-upload-dialog");
        expect(dialog.textContent).toContain("adds each file");
        expect(dialog.textContent).toContain("This cannot be undone.");
        expect(mockEngine.finishWithoutFailed).not.toHaveBeenCalled();
        await userEvent.click(screen.getByRole("button", { name: "Submit" }));
        expect(mockEngine.finishWithoutFailed).toHaveBeenCalledWith("i-failed");
    });

    it("hides Submit when the API does not allow resuming", () => {
        mockSnapshot = buildSnapshot([item("failed", { canResume: false })]);
        render(<TransferPanel open onClose={() => undefined} />);
        expect(
            screen.queryByRole("button", { name: "Submit with the failed files left out" })
        ).toBeNull();
    });

    it("asks before aborting the session and says what is discarded", async () => {
        mockSnapshot = buildSnapshot([item("failed", { completionMode: "holdUntilComplete" })]);
        render(<TransferPanel open onClose={() => undefined} />);
        await openMenu();
        await userEvent.click(screen.getByRole("menuitem", { name: "Abort upload session" }));
        const dialog = await screen.findByTestId("end-upload-dialog");
        expect(dialog.textContent).toContain("Nothing has been added");
        expect(mockEngine.cancel).not.toHaveBeenCalled();
        await userEvent.click(screen.getByRole("button", { name: "Abort upload" }));
        expect(mockEngine.cancel).toHaveBeenCalledWith("i-failed");
    });

    describe("confirmation counts come from the server's file states read on open (D10)", () => {
        // Six files: two finished on the server while this tab still shows them as sending, four failed.
        function sixFiles(mode: "autoMove" | "holdUntilComplete"): TransferItem {
            const files = Array.from({ length: 6 }, (_, index) => ({
                relativeKey: `f${index}.bin`,
                fileId: `F${index}`,
                sizeBytes: 10,
                lastModified: 1,
                state: (index < 2 ? "uploading" : "failed") as "uploading" | "failed",
                partsDone: 0,
                bytesDone: 0,
            }));
            return item("failed", { completionMode: mode, files });
        }

        function serverSays(target: TransferItem, state: "done" | "uploaded") {
            mockEngine.refreshFileStates.mockImplementation(async () => {
                await Promise.resolve();
                target.files[0].state = state;
                target.files[1].state = state;
            });
        }

        async function open(action: "submit" | "abort" | "dismiss") {
            if (action === "submit") {
                await userEvent.click(
                    screen.getByRole("button", { name: "Submit with the failed files left out" })
                );
            } else {
                await openMenu();
                await userEvent.click(
                    screen.getByRole("menuitem", {
                        name: action === "abort" ? "Abort upload session" : "Dismiss",
                    })
                );
            }
            const dialog = await screen.findByTestId("end-upload-dialog");
            await screen.findByText(/^(This is an upload session|Dismiss only hides)/);
            return dialog;
        }

        afterEach(() => mockEngine.refreshFileStates.mockReset());

        it.each([
            ["submit", "2 of 6 files are already in the asset"],
            ["abort", "2 of 6 files are already in the asset"],
            ["dismiss", "2 of 6 files are already in the asset"],
        ] as const)(
            "autoMove: the %s text counts the files the server finished",
            async (action, text) => {
                const target = sixFiles("autoMove");
                serverSays(target, "done");
                mockSnapshot = buildSnapshot([target]);
                render(<TransferPanel open onClose={() => undefined} />);
                const dialog = await open(action);
                expect(mockEngine.refreshFileStates).toHaveBeenCalledWith("i-failed");
                expect(dialog.textContent).toContain(text);
                expect(dialog.textContent).not.toContain("0 of 6");
            }
        );

        it.each([
            ["submit", "The 2 files that uploaded are added"],
            ["abort", "The 2 files uploaded so far are discarded"],
            ["dismiss", "Nothing has been added to the asset"],
        ] as const)("hold: the %s text counts the files the server holds", async (action, text) => {
            const target = sixFiles("holdUntilComplete");
            serverSays(target, "uploaded");
            mockSnapshot = buildSnapshot([target]);
            render(<TransferPanel open onClose={() => undefined} />);
            const dialog = await open(action);
            expect(dialog.textContent).toContain(text);
        });

        it("shows a checking line and does not act until the read has settled", async () => {
            const target = sixFiles("autoMove");
            let settle: () => void = () => undefined;
            mockEngine.refreshFileStates.mockImplementation(
                () => new Promise<void>((resolve) => (settle = resolve))
            );
            mockSnapshot = buildSnapshot([target]);
            render(<TransferPanel open onClose={() => undefined} />);
            await openMenu();
            await userEvent.click(screen.getByRole("menuitem", { name: "Abort upload session" }));
            const dialog = await screen.findByTestId("end-upload-dialog");
            expect(dialog.textContent).toContain("Checking which files are already in the");
            const confirm = screen.getByTestId("end-upload-confirm");
            expect(confirm).toBeDisabled();
            fireEvent.click(confirm);
            expect(mockEngine.cancel).not.toHaveBeenCalled();
            settle();
            await screen.findByText(/0 of 6 files are already in the/);
            expect(screen.getByTestId("end-upload-confirm")).not.toBeDisabled();
        });

        it("uses the local states when the read fails", async () => {
            const target = sixFiles("autoMove");
            mockEngine.refreshFileStates.mockRejectedValue(new Error("offline"));
            mockSnapshot = buildSnapshot([target]);
            render(<TransferPanel open onClose={() => undefined} />);
            const dialog = await open("abort");
            expect(dialog.textContent).toContain("0 of 6 files are already in the");
        });
    });

    it("says Dismiss only hides the row, and keeps the session when kept", async () => {
        mockSnapshot = buildSnapshot([item("failed")]);
        render(<TransferPanel open onClose={() => undefined} />);
        await openMenu();
        await userEvent.click(screen.getByRole("menuitem", { name: "Dismiss" }));
        const dialog = await screen.findByTestId("end-upload-dialog");
        expect(dialog.textContent).toContain("only hides the row");
        await userEvent.click(screen.getByRole("button", { name: "Keep the upload" }));
        expect(mockEngine.dismiss).not.toHaveBeenCalled();
    });

    it("opens the full list of failed files from the row", async () => {
        const files = Array.from({ length: 5 }, (_, index) => ({
            relativeKey: `/dir/f${index}.bin`,
            sizeBytes: 1,
            lastModified: 1,
            state: "failed" as const,
            partsDone: 0,
            bytesDone: 0,
            error: index === 4 ? "This file path is too long." : "Failed",
        }));
        mockSnapshot = buildSnapshot([item("failed", { files })]);
        render(<TransferPanel open onClose={() => undefined} />);
        expect(screen.getByText("and 2 more")).toBeInTheDocument();
        await userEvent.click(screen.getByRole("button", { name: "Show all 5 failed files" }));
        expect(await screen.findByTestId("failed-files-dialog")).toBeInTheDocument();
        expect(screen.getByTestId("failed-files-count").textContent).toBe("5 files");
        await userEvent.type(
            screen.getByRole("textbox", { name: "Search failed files" }),
            "too long"
        );
        expect(screen.getByTestId("failed-files-count").textContent).toBe("1 of 5 files");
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

describe("TransferPanel rate while offline", () => {
    afterEach(() => jest.useRealTimers());

    it("shows Offline and no speed or time left while an upload waits for the connection", () => {
        jest.useFakeTimers();
        const at = (done: number, state: TransferState) => {
            mockSnapshot = buildSnapshot([
                item(state, {
                    files: [
                        {
                            relativeKey: "a.bin",
                            sizeBytes: 100_000_000,
                            lastModified: 1,
                            state: "uploading",
                            partsDone: 0,
                            bytesDone: done,
                        },
                    ],
                }),
            ]);
        };
        at(10_000_000, "active");
        const view = render(<TransferPanel open onClose={() => undefined} />);
        jest.advanceTimersByTime(3000);
        at(40_000_000, "active");
        view.rerender(<TransferPanel open onClose={() => undefined} />);
        expect(screen.getByTestId("transfer-aggregate").textContent).toMatch(/left/);
        at(40_000_000, "offline");
        view.rerender(<TransferPanel open onClose={() => undefined} />);
        const text = screen.getByTestId("transfer-aggregate").textContent!;
        expect(text).toContain("Offline");
        expect(text).not.toMatch(/left|\/s/);
    });
});

describe("transferUtility", () => {
    it("is there with no transfers, so the Transfers page stays one click away", () => {
        const utility = transferUtility(buildSnapshot([]), false, jest.fn())!;
        expect(utility).not.toBeNull();
        expect(utility.text).toBe("Transfers");
        expect(utility.badge).toBe(false);
        expect(utility.ariaLabel).toBe("Transfers. Open the transfer list");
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

    it("names the reason on the row and starts a new session for that file from the menu", async () => {
        mockSnapshot = buildSnapshot([item("failed", { files: [changedFile] })]);
        render(<TransferPanel open onClose={() => undefined} />);
        expect(screen.getByTestId("transfer-failed-file").textContent).toContain(
            "This file changed since the upload started."
        );
        await openMenu();
        await userEvent.click(screen.getByRole("menuitem", { name: "Upload a.bin again" }));
        expect(mockEngine.uploadAgain).toHaveBeenCalledWith("i-failed", "a.bin");
    });

    it("is disabled from the API's canResume, not from anything the client works out", async () => {
        mockSnapshot = buildSnapshot([item("failed", { canResume: false, files: [changedFile] })]);
        render(<TransferPanel open onClose={() => undefined} />);
        await openMenu();
        const button = screen.getByRole("menuitem", { name: "Upload a.bin again" });
        expect(isDisabled(button)).toBe(true);
        await userEvent.click(button);
        expect(mockEngine.uploadAgain).not.toHaveBeenCalled();
    });

    it("is not offered for a file that failed for another reason", async () => {
        mockSnapshot = buildSnapshot([
            item("failed", {
                files: [{ ...changedFile, changed: false, error: "A part failed." }],
            }),
        ]);
        render(<TransferPanel open onClose={() => undefined} />);
        await openMenu();
        expect(screen.queryByRole("menuitem", { name: /Upload .* again/ })).toBeNull();
    });

    it("shows the path without its leading slash, in the text and the item's name", async () => {
        mockSnapshot = buildSnapshot([
            item("failed", { files: [{ ...changedFile, relativeKey: "/changed.bin" }] }),
        ]);
        render(<TransferPanel open onClose={() => undefined} />);
        expect(screen.getByTestId("transfer-failed-file").textContent).toMatch(/^changed\.bin: /);
        await openMenu();
        await userEvent.click(screen.getByRole("menuitem", { name: "Upload changed.bin again" }));
        // The engine still gets the stored key.
        expect(mockEngine.uploadAgain).toHaveBeenCalledWith("i-failed", "/changed.bin");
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

    it("offers the link with no transfers at all, the panel being the way to the page", () => {
        mockSnapshot = buildSnapshot([]);
        mockWebRouteAllowed = true;
        render(<TransferPanel open onClose={() => undefined} />);
        expect(screen.getByText("No transfers")).toBeInTheDocument();
        expect(screen.getByRole("link", { name: "Open Transfers page" })).toHaveAttribute(
            "href",
            "#/transfers/"
        );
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

describe("TransferPanel with hundreds of uploads (owner UAT 2026-12-31)", () => {
    afterEach(() => {
        mockWebRouteAllowed = false;
    });

    // 300 uploads, each to its own asset: 20 still running, 280 finished, created in order.
    const many = () =>
        Array.from({ length: 300 }, (_, i) =>
            item(i % 15 === 0 ? "active" : "succeeded", {
                id: `u${i}`,
                assetId: `asset-${i}`,
                assetLabel: `Asset ${i}`,
                createdAt: i,
            })
        );

    it("lists running uploads first, then the most recent finished, up to the cap", () => {
        const rows = panelItems(many());
        expect(rows).toHaveLength(TRANSFER_PANEL_MAX_ROWS);
        const running = rows.filter((r) => r.state === "active");
        expect(running).toHaveLength(20);
        expect(rows.slice(0, 20).every((r) => r.state === "active")).toBe(true);
        // Finished: newest first.
        const finished = rows.slice(20).map((r) => r.createdAt);
        expect(finished).toEqual([...finished].sort((a, b) => b - a));
        expect(finished[0]).toBe(299);
        // Below the cap nothing is dropped.
        expect(panelItems(many().slice(0, 10))).toHaveLength(10);
    });

    it("renders the capped rows with a Show all link, and the button still counts every upload", () => {
        mockSnapshot = buildSnapshot(many());
        mockWebRouteAllowed = true;
        const started = performance.now();
        render(<TransferPanel open onClose={() => undefined} />);
        const elapsed = performance.now() - started;
        expect(screen.getAllByTestId("transfer-row")).toHaveLength(TRANSFER_PANEL_MAX_ROWS);
        expect(
            screen.getByRole("link", { name: "Show all 300 on the Transfers page" })
        ).toHaveAttribute("href", "#/transfers/");
        // The top-bar button reads the whole snapshot.
        expect(mockSnapshot.items).toHaveLength(300);
        expect(mockSnapshot.activeCount).toBe(20);
        const utility = transferUtility(mockSnapshot, true, () => undefined)!;
        expect(utility.ariaLabel).toContain("20 in progress");
        // Generous bound for a slow CI runner; the uncapped list took several times longer.
        expect(elapsed).toBeLessThan(5000);
    });

    it("says how many it shows when the Transfers page is not allowed", () => {
        mockSnapshot = buildSnapshot(many());
        mockWebRouteAllowed = false;
        render(<TransferPanel open onClose={() => undefined} />);
        expect(screen.queryByRole("link")).toBeNull();
        expect(screen.getByTestId("transfer-panel-footer")).toHaveTextContent(
            "Showing the 50 most recent of 300"
        );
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
        mockLoadState = "ready";
    });

    it("offers nothing extra when no handles were saved", async () => {
        mockSnapshot = buildSnapshot([item("needsFiles")]);
        render(<TransferPanel open onClose={() => undefined} />);
        await Promise.resolve();
        expect(screen.queryByRole("button", { name: /Allow access/ })).toBeNull();
        expect(screen.getByRole("button", { name: "Choose files to continue" })).toBeTruthy();
    });

    it("with a stored handle, Allow access is the main action and the row does not tell the user to choose again", async () => {
        mockHandleStore.get.mockResolvedValue(
            record({ files: [{ relativeKey: "a.bin", handle: fileHandle("a.bin", 100) }] })
        );
        mockSnapshot = buildSnapshot([item("needsFiles")]);
        render(<TransferPanel open onClose={() => undefined} />);
        await screen.findByRole("button", { name: /Allow access and continue/ });
        const row = document.querySelector('[data-transfer-state="needsFiles"]')!;
        expect(row.textContent).toContain("allow access to continue the upload");
        expect(row.textContent).not.toMatch(/Choose the same files again/);
        // Choosing the files again moves into the menu; at most two icon buttons stay on the row.
        expect(screen.queryByRole("button", { name: "Choose files" })).toBeNull();
        await openMenu();
        expect(screen.getAllByRole("menuitem").map((el) => el.textContent)).toEqual([
            "Choose files",
            "Choose a folder",
            "Cancel",
        ]);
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

    it("says so and keeps the choose-again items when access is denied", async () => {
        mockHandleStore.get.mockResolvedValue(
            record({
                files: [{ relativeKey: "a.bin", handle: fileHandle("a.bin", 100, "denied") }],
            })
        );
        mockSnapshot = buildSnapshot([item("needsFiles")]);
        render(<TransferPanel open onClose={() => undefined} />);
        fireEvent.click(await screen.findByRole("button", { name: /Allow access and continue/ }));
        expect(await screen.findByText(/Access was not allowed/)).toBeTruthy();
        expect(screen.getByTestId("transfer-saved-note")).toHaveAttribute("aria-live", "polite");
        expect(mockEngine.reselect).not.toHaveBeenCalled();
        await openMenu();
        expect(screen.getByRole("menuitem", { name: "Choose files" })).toBeTruthy();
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
        expect(screen.getByRole("button", { name: "Choose files to continue" })).toBeTruthy();
    });
});

describe("downloads in the panel and the Transfers button (#2938)", () => {
    beforeEach(() => {
        sessionStorage.clear();
        __resetDownloadQueueForTests();
        mockSnapshot = buildSnapshot([]);
        mockLoadState = "ready";
    });

    const start = (name: string, retry?: () => void) =>
        getDownloadQueue().begin({
            databaseId: "db",
            assetId: "asset-1",
            fileName: name,
            sizeBytes: 100,
            retry,
        });

    it("lists a download beside the uploads; Cancel is in its menu and has no Pause", async () => {
        mockSnapshot = buildSnapshot([item("active")]);
        const h = start("scene/big.bin");
        await h.acquire();
        h.progress(50, 100);
        render(<TransferPanel open onClose={() => undefined} />);
        const row = screen.getByTestId("download-row");
        expect(row.getAttribute("data-download-state")).toBe("active");
        expect(row.textContent).toContain("scene/big.bin");
        expect(within(row).queryByRole("button", { name: "Pause" })).toBeNull();
        expect(screen.getAllByTestId("transfer-row")).toHaveLength(1);
        within(row)
            .getByRole("button", { name: /^More actions for / })
            .focus();
        await userEvent.keyboard("{Enter}");
        await userEvent.click(await screen.findByRole("menuitem", { name: "Cancel" }));
        await waitFor(() =>
            expect(screen.getByTestId("download-row").getAttribute("data-download-state")).toBe(
                "cancelled"
            )
        );
        expect(h.cancelled).toBe(true);
    });

    it("offers Retry on a failed download, shows the reason, and runs it again", async () => {
        const run = jest.fn();
        const h = start("a.bin", run);
        await h.acquire();
        h.fail("The connection was lost");
        render(<TransferPanel open onClose={() => undefined} />);
        expect(screen.getByText("The connection was lost", { selector: "p" })).toBeTruthy();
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
        // A new page session reads the stored row by itself: nothing here starts a download or calls
        // load(). The old code showed no row until a new download began (W6-D6).
        await waitFor(() =>
            expect(screen.getByTestId("download-row").getAttribute("data-download-state")).toBe(
                "interrupted"
            )
        );
        const row = screen.getByTestId("download-row");
        // The row names why and what to do, and has Dismiss as its only icon action.
        expect(row.textContent).toContain("Download the file again");
        expect(within(row).getAllByRole("button")).toHaveLength(1);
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

    it("shows the empty state only when there are no uploads and no downloads", async () => {
        const { rerender } = render(<TransferPanel open onClose={() => undefined} />);
        expect(screen.getByTestId("transfer-empty")).toBeTruthy();
        start("x.bin");
        rerender(<TransferPanel open onClose={() => undefined} />);
        await waitFor(() => expect(screen.queryByTestId("transfer-empty")).toBeNull());
    });
});

describe("TransferPanel session started elsewhere (S2-M2)", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        sessionStorage.clear();
        __resetDownloadQueueForTests();
    });

    const remoteItem = (over: Partial<TransferItem> = {}) =>
        item("needsFiles", {
            id: "remote-s9",
            files: [],
            expiresAt: Date.parse("2027-01-02T10:00:00Z"),
            remote: { fileCount: 5, filesDone: 2, totalBytes: 2048 },
            ...over,
        });

    it("reads Started on another device, with counts and expiry, and offers Choose files to continue", () => {
        mockSnapshot = buildSnapshot([remoteItem()]);
        render(<TransferPanel open onClose={() => undefined} />);
        const row = document.querySelector('[data-transfer-state="needsFiles"]')!;
        expect(row.textContent).toContain("Started on another device");
        expect(row.textContent).toContain("5 files");
        expect(row.textContent).toContain("2 of 5 files on the server");
        expect(row.textContent).toContain("Expires");
        expect(
            within(row as HTMLElement).getByRole("button", { name: "Choose files to continue" })
        ).toBeEnabled();
    });

    it("turns the choice off from the API's canResume and leaves Cancel to canAbort", async () => {
        mockSnapshot = buildSnapshot([remoteItem({ canResume: false, canAbort: true })]);
        render(<TransferPanel open onClose={() => undefined} />);
        const choose = screen.getByRole("button", { name: "Choose files to continue" });
        expect(isDisabled(choose)).toBe(true);
        await openMenu();
        await userEvent.click(screen.getByRole("menuitem", { name: "Cancel" }));
        await userEvent.click(await screen.findByRole("button", { name: "Abort upload" }));
        expect(mockEngine.cancel).toHaveBeenCalledWith("remote-s9");
    });

    it("reads the session's files, then matches the chosen file by its path", async () => {
        const row = remoteItem();
        mockSnapshot = buildSnapshot([row]);
        mockEngine.adoptRemote.mockResolvedValue({
            ...row,
            remote: undefined,
            files: [
                {
                    relativeKey: "dir/b.bin",
                    sizeBytes: 3,
                    lastModified: 0,
                    state: "pending",
                    partsDone: 0,
                    bytesDone: 0,
                },
            ],
        });
        const { container } = render(<TransferPanel open onClose={() => undefined} />);
        const input = container.querySelector('input[type="file"]:not([webkitdirectory])')!;
        const file = new File(["abc"], "b.bin");
        Object.defineProperty(file, "webkitRelativePath", { value: "dir/b.bin" });
        fireEvent.change(input, { target: { files: [file] } });
        await waitFor(() => expect(mockEngine.reselect).toHaveBeenCalled());
        const [id, sources] = mockEngine.reselect.mock.calls[0];
        expect(id).toBe("remote-s9");
        expect(sources.map((s: any) => s.relativeKey)).toEqual(["dir/b.bin"]);
    });
});

describe("TransferPanel expired row (S2-L10)", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        sessionStorage.clear();
        __resetDownloadQueueForTests();
    });

    it("offers Start again and Dismiss", async () => {
        mockSnapshot = buildSnapshot([item("expired", { canResume: false, canAbort: false })]);
        render(<TransferPanel open onClose={() => undefined} />);
        await userEvent.click(screen.getByRole("button", { name: "Start again" }));
        expect(mockEngine.startAgain).toHaveBeenCalledWith("i-expired");
        expect(screen.getByRole("button", { name: "Dismiss" })).toBeInTheDocument();
    });
});
