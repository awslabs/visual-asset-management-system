/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * #2030: search page toasts are announced (an error assertively), and #1085: an error toast that
 * takes focus hands it back to the page when it hides itself.
 */

import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import ToastManager from "./ToastManager";
import { useToasts } from "../hooks/useToasts";

// Cloudscape moves focus to a new alert with CSS.escape, which jsdom does not provide.
beforeAll(() => {
    const g = globalThis as any;
    if (!g.CSS?.escape) {
        g.CSS = { ...(g.CSS ?? {}), escape: (value: string) => value.replace(/["\\]/g, "\\$&") };
    }
});

/** The search page's own wiring: useToasts (with its auto-hide timers) feeding ToastManager. */
const SearchToasts: React.FC = () => {
    const { toasts, showSuccess, showError, removeToast } = useToasts();
    return (
        <>
            <button onClick={() => showSuccess("Asset archived")}>raise-success</button>
            <button onClick={() => showError("Archive failed", "403 Forbidden")}>
                raise-error
            </button>
            <ToastManager toasts={toasts} onDismiss={removeToast} />
        </>
    );
};

const click = (element: HTMLElement) =>
    act(() => {
        element.focus();
        element.click();
    });

describe("ToastManager", () => {
    afterEach(() => {
        jest.useRealTimers();
    });

    it("delivers an error assertively with role=alert", () => {
        render(<SearchToasts />);
        click(screen.getByText("raise-error"));

        const toast = screen.getByRole("alert");
        expect(toast).toHaveTextContent("Archive failed");
        expect(toast).toHaveTextContent("403 Forbidden");
    });

    it("delivers a non-error politely with role=status", () => {
        render(<SearchToasts />);
        click(screen.getByText("raise-success"));

        expect(screen.queryByRole("alert")).not.toBeInTheDocument();
        expect(screen.getByRole("status")).toHaveTextContent("Asset archived");
    });

    it("keeps the dismiss control's accessible name", () => {
        render(<SearchToasts />);
        click(screen.getByText("raise-error"));
        fireEvent.click(screen.getByRole("button", { name: "Dismiss notification" }));
        expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    });

    it("returns focus to the control the user was on when a focused error toast hides itself", () => {
        jest.useFakeTimers();
        render(<SearchToasts />);
        click(screen.getByText("raise-success"));
        const raiseError = screen.getByText("raise-error");
        click(raiseError);

        // Cloudscape moves focus to an alert added while another toast is showing.
        act(() => {
            jest.advanceTimersByTime(600);
        });
        expect(screen.getByRole("alert")).toContainElement(document.activeElement as HTMLElement);

        // The 8 s error window elapses and the toast removes itself.
        act(() => {
            jest.advanceTimersByTime(8_000);
        });
        expect(screen.queryByRole("alert")).not.toBeInTheDocument();
        expect(document.activeElement).toBe(raiseError);
    });
});
