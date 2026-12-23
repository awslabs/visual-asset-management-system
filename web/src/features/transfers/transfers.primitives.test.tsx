/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { fireEvent, render, renderHook, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import {
    EmptyState,
    NoticeBanner,
    PILL_STYLES,
    ProgressBar,
    StatePill,
    TransferActions,
    TransferRow,
    formatBytes,
    formatEta,
    formatRate,
    percentOf,
} from ".";
import { STATE_COPY } from "../../transfers/copy";
import { buildSnapshot } from "../../transfers/store";
import type { TransferItem, TransferState } from "../../transfers/types";
import { useTransferToasts } from "./hooks";

const mockNotify = jest.fn();
jest.mock("../orchestration/components/ToastProvider", () => ({
    useToast: () => ({ notify: mockNotify }),
}));

function item(state: TransferState): TransferItem {
    return {
        id: "i1",
        userId: "u",
        databaseId: "db",
        assetId: "a1",
        assetLabel: "Scan",
        completionMode: "autoMove",
        state,
        createdAt: 1,
        files: [],
        canResume: true,
        canAbort: true,
    };
}

describe("format", () => {
    it("formats bytes, rates and time left", () => {
        expect(formatBytes(0)).toBe("0 B");
        expect(formatBytes(1536)).toBe("1.5 KB");
        expect(formatBytes(200 * 1024 * 1024)).toBe("200 MB");
        expect(formatRate(2 * 1024 * 1024)).toBe("2.0 MB/s");
        expect(formatEta(30)).toBe("30 s");
        expect(formatEta(61)).toBe("2 min");
        expect(formatEta(3600 + 60)).toBe("1 h 1 min");
        expect(formatEta(NaN)).toBe("");
        expect(percentOf(1, 4)).toBe(25);
        expect(percentOf(0, 0, true)).toBe(100);
    });
});

describe("StatePill", () => {
    it("has a style, a label and a mark for every state, never colour alone", () => {
        for (const state of Object.keys(STATE_COPY) as TransferState[]) {
            expect(PILL_STYLES[state]).toBeDefined();
            const { unmount } = render(<StatePill state={state} label={STATE_COPY[state].label} />);
            expect(screen.getByTestId("transfer-state-pill").textContent).toContain(
                STATE_COPY[state].label
            );
            unmount();
        }
    });
});

describe("StatePill marks", () => {
    it("draws the paused mark and the others from one SVG icon set, not text glyphs", () => {
        for (const state of [
            "paused",
            "failed",
            "succeeded",
            "cancelled",
            "expired",
            "needsFiles",
        ] as const) {
            const { unmount } = render(<StatePill state={state} label={STATE_COPY[state].label} />);
            const pill = screen.getByTestId("transfer-state-pill");
            expect(pill.querySelector("svg[data-mark]")).not.toBeNull();
            expect(pill.textContent).toBe(STATE_COPY[state].label);
            unmount();
        }
    });
});

describe("TransferActions overflow menu", () => {
    it("puts the rest in a menu labelled for the row, destructive item in the menu", async () => {
        const user = userEvent.setup();
        const cancel = jest.fn();
        render(
            <TransferActions
                actions={[{ key: "go", label: "Go", icon: "resume", onClick: jest.fn() }]}
                menuLabel="More actions for Scan"
                menu={[{ label: "Cancel", danger: true, onSelect: cancel }]}
            />
        );
        expect(screen.getAllByRole("button")).toHaveLength(2);
        screen.getByRole("button", { name: "More actions for Scan" }).focus();
        await user.keyboard("{Enter}");
        await user.click(await screen.findByRole("menuitem", { name: "Cancel" }));
        expect(cancel).toHaveBeenCalled();
    });
});

describe("ProgressBar", () => {
    it("is a determinate progressbar with a value, clamped to 0..100", () => {
        render(<ProgressBar value={140} label="Sent" valueText="all" />);
        const bar = screen.getByRole("progressbar", { name: "Sent" });
        expect(bar.getAttribute("aria-valuenow")).toBe("100");
    });

    it("is indeterminate without a value and turns its motion off for reduced motion", () => {
        render(<ProgressBar indeterminate label="Preparing" />);
        const bar = screen.getByRole("progressbar");
        expect(bar.hasAttribute("aria-valuenow")).toBe(false);
        expect(bar.innerHTML).toContain("motion-reduce:animate-none");
    });
});

describe("TransferActions", () => {
    it("runs enabled actions and names why a disabled one is off", () => {
        const go = jest.fn();
        render(
            <TransferActions
                actions={[
                    { key: "go", label: "Go", icon: "resume", onClick: go },
                    {
                        key: "no",
                        label: "No",
                        icon: "dismiss",
                        onClick: go,
                        disabled: true,
                        disabledReason: "Not allowed here.",
                    },
                ]}
            />
        );
        fireEvent.click(screen.getByRole("button", { name: "Go" }));
        expect(go).toHaveBeenCalledTimes(1);
        const off = screen.getByRole("button", { name: "No" });
        expect(off).toBeDisabled();
        expect(off.getAttribute("aria-describedby")).toBeTruthy();
        expect(screen.getByText("Not allowed here.")).toBeInTheDocument();
    });
});

describe("TransferRow, EmptyState, NoticeBanner", () => {
    it("shows the sentence as a line when the state needs the user", () => {
        render(
            <ul>
                <TransferRow
                    state="paused"
                    stateLabel="Paused"
                    stateDetail="You paused this."
                    detailShown
                    title="Scan"
                    caption="1 B"
                    actions={[]}
                />
            </ul>
        );
        expect(screen.getByText("You paused this.", { selector: "p" })).toBeInTheDocument();
    });

    it("renders a row with its pill, detail, progress and actions", () => {
        render(
            <ul>
                <TransferRow
                    state="active"
                    stateLabel="Uploading"
                    stateDetail="Sending."
                    title="Scan"
                    caption="40 B of 100 B · 2 files"
                    progress={{ percent: 40, label: "Sent", valueText: "40 percent" }}
                    actions={[{ key: "p", label: "Pause", icon: "pause", onClick: jest.fn() }]}
                />
            </ul>
        );
        expect(screen.getByTestId("transfer-row").getAttribute("data-transfer-state")).toBe(
            "active"
        );
        // Not a state that needs the user: the sentence is the pill's tooltip, not a line.
        expect(screen.queryByText("Sending.")).toBeNull();
        expect(screen.getByTestId("transfer-state-pill").getAttribute("title")).toBe("Sending.");
        expect(screen.getByText("40 B of 100 B · 2 files")).toBeInTheDocument();
        expect(screen.getByRole("progressbar").getAttribute("aria-valuenow")).toBe("40");
        // Icon button with an accessible name and a tooltip.
        expect(screen.getByRole("button", { name: "Pause" }).closest("span")).toHaveAttribute(
            "title",
            "Pause"
        );
    });

    it("announces the error state and leaves the empty state quiet", () => {
        const { rerender } = render(<EmptyState kind="empty" title="Nothing" />);
        expect(screen.queryByRole("alert")).toBeNull();
        rerender(<EmptyState kind="error" title="Broken" />);
        expect(screen.getByRole("alert")).toBeInTheDocument();
    });

    it("uses the orchestration Callout and dismisses", () => {
        const dismiss = jest.fn();
        render(
            <NoticeBanner tone="warning" title="Heads up" announce onDismiss={dismiss}>
                Body
            </NoticeBanner>
        );
        expect(screen.getByRole("alert").textContent).toContain("Heads up");
        fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));
        expect(dismiss).toHaveBeenCalled();
    });
});

describe("useTransferToasts", () => {
    beforeEach(() => mockNotify.mockClear());

    it("toasts when a watched transfer ends, not for one that was finished when it appeared", () => {
        const { rerender } = renderHook(({ s }) => useTransferToasts(s), {
            initialProps: { s: buildSnapshot([item("active"), { ...item("failed"), id: "old" }]) },
        });
        expect(mockNotify).not.toHaveBeenCalled();
        rerender({ s: buildSnapshot([item("succeeded"), { ...item("failed"), id: "old" }]) });
        expect(mockNotify).toHaveBeenCalledTimes(1);
        expect(mockNotify).toHaveBeenCalledWith("success", "Upload complete", {
            description: "Scan",
        });
        rerender({ s: buildSnapshot([item("succeeded"), { ...item("failed"), id: "old" }]) });
        expect(mockNotify).toHaveBeenCalledTimes(1);
    });

    it("toasts a failure as an error", () => {
        const { rerender } = renderHook(({ s }) => useTransferToasts(s), {
            initialProps: { s: buildSnapshot([item("finalizing")]) },
        });
        rerender({ s: buildSnapshot([item("failed")]) });
        expect(mockNotify).toHaveBeenCalledWith("error", "Upload failed", { description: "Scan" });
    });
});
