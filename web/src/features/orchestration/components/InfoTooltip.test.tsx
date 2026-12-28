/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * A long explanation (the workflow builder's Job Name help) is taller than the room above its icon on
 * a phone-width screen. The tooltip body is held to the height Radix measures on the side it opens and
 * scrolls, so its first lines are never above the top of the viewport. jsdom does no layout, so these
 * tests pin the bound itself; the live check is the narrow-viewport smoke.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import InfoTooltip from "./InfoTooltip";

async function openTooltip(text: React.ReactNode) {
    render(<InfoTooltip text={text} label="About this field" />);
    await userEvent.hover(screen.getByLabelText("About this field"));
    // role="tooltip" is Radix's visually hidden copy of the content for screen readers; the body on
    // screen is the one outside it.
    const a11yCopy = await screen.findByRole("tooltip");
    const bodies = screen
        .getAllByTestId("info-tooltip-body")
        .filter((el) => !a11yCopy.contains(el));
    expect(bodies).toHaveLength(1);
    return bodies[0];
}

describe("InfoTooltip body height", () => {
    it("is bounded by the height available on the side it opens", async () => {
        const body = await openTooltip("explanation text");
        expect(body.style.maxHeight).toContain("var(--radix-tooltip-content-available-height)");
        expect(body.className).toContain("overflow-y-auto");
    });

    it("holds the whole explanation inside the bounded body", async () => {
        const long = (
            <>
                <p>first paragraph</p>
                <p>last paragraph</p>
            </>
        );
        const body = await openTooltip(long);
        expect(body.textContent).toBe("first paragraphlast paragraph");
    });

    describe("a long explanation", () => {
        const sizes = (scrollHeight: number, clientHeight: number) => {
            Object.defineProperty(HTMLElement.prototype, "scrollHeight", {
                configurable: true,
                get: () => scrollHeight,
            });
            Object.defineProperty(HTMLElement.prototype, "clientHeight", {
                configurable: true,
                get: () => clientHeight,
            });
        };
        afterEach(() => {
            delete (HTMLElement.prototype as any).scrollHeight;
            delete (HTMLElement.prototype as any).clientHeight;
        });

        it("is a labelled, focusable region when it overflows", async () => {
            sizes(400, 100);
            const body = await openTooltip("long text");
            expect(body).toHaveAttribute("tabindex", "0");
            expect(body).toHaveAttribute("role", "region");
            expect(body).toHaveAttribute("aria-label", "About this field text");
        });

        it("stays plain text when it fits", async () => {
            sizes(100, 100);
            const body = await openTooltip("short text");
            expect(body).not.toHaveAttribute("tabindex");
            expect(body).not.toHaveAttribute("role");
        });

        it("scrolls on End and PageDown from the trigger without closing, and Escape closes it", async () => {
            sizes(400, 100);
            const body = await openTooltip("long text");
            const trigger = screen.getByLabelText("About this field");
            trigger.focus();
            body.scrollTop = 0;
            await userEvent.keyboard("{PageDown}");
            expect(body.scrollTop).toBeGreaterThan(0);
            await userEvent.keyboard("{End}");
            expect(body.scrollTop).toBe(400);
            expect(screen.getAllByTestId("info-tooltip-body").length).toBeGreaterThan(0);
            await userEvent.keyboard("{Escape}");
            expect(screen.queryByRole("tooltip")).not.toBeInTheDocument();
        });
    });
});

describe("InfoTooltip on a touch screen", () => {
    // Radix opens a tooltip on hover and focus only and closes it on a press, so without the trigger's
    // own touch handling a tap opened nothing.
    it("opens on a tap, closes on a second tap, and a mouse press still closes it", async () => {
        const user = userEvent.setup();
        render(<InfoTooltip text="explanation text" label="About this field" />);
        const trigger = screen.getByLabelText("About this field");
        await user.pointer({ keys: "[TouchA]", target: trigger });
        expect(await screen.findByRole("tooltip")).toHaveTextContent("explanation text");
        expect(trigger).toHaveAttribute("aria-describedby");
        await user.pointer({ keys: "[TouchA]", target: trigger });
        expect(screen.queryByRole("tooltip")).not.toBeInTheDocument();
        await user.hover(trigger);
        expect(await screen.findByRole("tooltip")).toBeInTheDocument();
        await user.pointer({ keys: "[MouseLeft]", target: trigger });
        expect(screen.queryByRole("tooltip")).not.toBeInTheDocument();
    });
});
