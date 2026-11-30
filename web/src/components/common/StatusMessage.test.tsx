/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * #2030: the asset page's status message is announced to assistive technology, and a message shown
 * without `autoDismiss` stays until the user dismisses it.
 */

import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { StatusMessageProvider, useStatusMessage } from "./StatusMessage";

const Shower: React.FC<{ type: "success" | "error"; autoDismiss?: boolean }> = ({
    type,
    autoDismiss,
}) => {
    const { showMessage } = useStatusMessage();
    return (
        <button
            onClick={() =>
                showMessage({
                    type,
                    message: <span>Please check your inbox and confirm the subscription.</span>,
                    dismissible: true,
                    autoDismiss,
                })
            }
        >
            show
        </button>
    );
};

const renderShower = (type: "success" | "error", autoDismiss?: boolean) =>
    render(
        <StatusMessageProvider>
            <Shower type={type} autoDismiss={autoDismiss} />
        </StatusMessageProvider>
    );

const liveText = (politeness: "polite" | "assertive") =>
    Array.from(document.querySelectorAll(`[aria-live="${politeness}"]`))
        .map((element) => element.textContent ?? "")
        .join(" ");

describe("StatusMessageProvider", () => {
    afterEach(() => {
        jest.useRealTimers();
    });

    it("keeps a message shown without autoDismiss until the user dismisses it", () => {
        jest.useFakeTimers();
        renderShower("success");
        act(() => {
            fireEvent.click(screen.getByText("show"));
        });

        act(() => {
            jest.advanceTimersByTime(60_000);
        });
        expect(
            screen.getByText(/check your inbox and confirm/i, { selector: "span" })
        ).toBeInTheDocument();

        fireEvent.click(screen.getByRole("button", { name: "Dismiss message" }));
        expect(
            screen.queryByText(/check your inbox and confirm/i, { selector: "span" })
        ).not.toBeInTheDocument();
    });

    it("still removes a message shown with autoDismiss after 5 seconds", () => {
        jest.useFakeTimers();
        renderShower("success", true);
        act(() => {
            fireEvent.click(screen.getByText("show"));
        });
        act(() => {
            jest.advanceTimersByTime(5_000);
        });
        expect(
            screen.queryByText(/check your inbox and confirm/i, { selector: "span" })
        ).not.toBeInTheDocument();
    });

    it("announces a success politely", () => {
        jest.useFakeTimers();
        renderShower("success");
        act(() => {
            fireEvent.click(screen.getByText("show"));
        });
        act(() => {
            jest.advanceTimersByTime(1_500);
        });
        expect(liveText("polite")).toMatch(/check your inbox and confirm/i);
    });

    it("announces an error assertively", () => {
        jest.useFakeTimers();
        renderShower("error");
        act(() => {
            fireEvent.click(screen.getByText("show"));
        });
        act(() => {
            jest.advanceTimersByTime(1_500);
        });
        expect(liveText("assertive")).toMatch(/check your inbox and confirm/i);
    });
});
