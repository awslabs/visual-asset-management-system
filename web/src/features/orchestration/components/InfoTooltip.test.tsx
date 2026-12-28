/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The shared information control is a toggletip: Enter, Space, a click and a tap toggle its
 * explanation, Escape and a press or focus elsewhere close it, keyboard focus and a resting mouse
 * preview it, and a live region reads its text. It stays open when an element that holds it scrolls,
 * which is what moving keyboard focus to a control below the fold of a dialog does.
 *
 * A long explanation (the workflow builder's Job Name help) is taller than the room above its icon on
 * a phone-width screen. The body is held to the height Radix measures on the side it opens and
 * scrolls, so its first lines are never above the top of the viewport. jsdom does no layout, so these
 * tests pin the bound itself; the live check is the narrow-viewport smoke.
 */

import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import InfoTooltip from "./InfoTooltip";
import Dialog from "./Dialog";

const LABEL = "About this field";

/** The explanation on screen, its body and the live region that reads it. */
async function shown() {
    const tip = await screen.findByRole("tooltip");
    return {
        tip,
        body: within(tip).getByTestId("info-tooltip-body"),
        announcement: within(tip).getByRole("status"),
    };
}

const isClosed = () => expect(screen.queryByRole("tooltip")).not.toBeInTheDocument();

async function openTooltip(text: React.ReactNode) {
    render(<InfoTooltip text={text} label={LABEL} />);
    await userEvent.hover(screen.getByLabelText(LABEL));
    const { body } = await shown();
    expect(screen.getAllByTestId("info-tooltip-body")).toHaveLength(1);
    return body;
}

describe("InfoTooltip body height", () => {
    it("is bounded by the height available on the side it opens", async () => {
        const body = await openTooltip("explanation text");
        expect(body.style.maxHeight).toContain("var(--radix-popover-content-available-height)");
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
            const trigger = screen.getByLabelText(LABEL);
            trigger.focus();
            body.scrollTop = 0;
            await userEvent.keyboard("{PageDown}");
            expect(body.scrollTop).toBeGreaterThan(0);
            await userEvent.keyboard("{End}");
            expect(body.scrollTop).toBe(400);
            expect(screen.getAllByTestId("info-tooltip-body").length).toBeGreaterThan(0);
            await userEvent.keyboard("{Escape}");
            isClosed();
        });
    });
});

describe("InfoTooltip from the keyboard", () => {
    const renderAfterAButton = () =>
        render(
            <>
                <button type="button">Before</button>
                <InfoTooltip text="explanation text" label={LABEL} />
                <button type="button">After</button>
            </>
        );

    it("shows and announces its text when Tab reaches it, and keeps focus on the control", async () => {
        const user = userEvent.setup();
        renderAfterAButton();
        await user.tab();
        await user.tab();
        const trigger = screen.getByRole("button", { name: LABEL });
        expect(trigger).toHaveFocus();
        const { body, announcement } = await shown();
        expect(body).toHaveTextContent("explanation text");
        // The live region is in place first and gets the text a moment later, so it is read.
        await waitFor(() => expect(announcement).toHaveTextContent("explanation text"));
        expect(announcement).toHaveAttribute("role", "status");
        expect(trigger).toHaveFocus();
    });

    it.each([
        ["Enter", "{Enter}"],
        ["Space", " "],
    ])("toggles with %s", async (_name, key) => {
        const user = userEvent.setup();
        renderAfterAButton();
        await user.tab();
        await user.tab();
        await shown();
        await user.keyboard(key);
        isClosed();
        await user.keyboard(key);
        expect((await shown()).body).toHaveTextContent("explanation text");
        await user.keyboard(key);
        isClosed();
    });

    it.each(["Enter", " "])("does not let %p scroll the page", (key) => {
        render(<InfoTooltip text="explanation text" label={LABEL} />);
        const trigger = screen.getByRole("button", { name: LABEL });
        // fireEvent returns false when a handler cancelled the event's default action.
        expect(fireEvent.keyDown(trigger, { key })).toBe(false);
    });

    it("closes on Escape with focus left on the control", async () => {
        const user = userEvent.setup();
        renderAfterAButton();
        await user.tab();
        await user.tab();
        await shown();
        await user.keyboard("{Escape}");
        isClosed();
        expect(screen.getByRole("button", { name: LABEL })).toHaveFocus();
    });

    it("closes when focus moves on to the next control", async () => {
        const user = userEvent.setup();
        renderAfterAButton();
        await user.tab();
        await user.tab();
        await shown();
        await user.tab();
        expect(screen.getByRole("button", { name: "After" })).toHaveFocus();
        await waitFor(isClosed);
    });

    it("stays open when an element that holds it scrolls", async () => {
        // Moving focus to a control below the fold scrolls its dialog; a Radix Tooltip closes then.
        const user = userEvent.setup();
        render(
            <div data-testid="scroller" style={{ overflowY: "auto", height: 50 }}>
                <button type="button">Before</button>
                <InfoTooltip text="explanation text" label={LABEL} />
            </div>
        );
        await user.tab();
        await user.tab();
        await shown();
        fireEvent.scroll(screen.getByTestId("scroller"));
        fireEvent.scroll(window);
        await new Promise((resolve) => setTimeout(resolve, 50));
        expect((await shown()).body).toHaveTextContent("explanation text");
    });

    describe("as its control scrolls", () => {
        // jsdom has no IntersectionObserver: a stand-in reports what the test says is in sight.
        let report: (visible: boolean) => void = () => undefined;
        const original = (window as any).IntersectionObserver;
        beforeEach(() => {
            (window as any).IntersectionObserver = class {
                constructor(callback: (entries: Array<{ isIntersecting: boolean }>) => void) {
                    report = (visible) => callback([{ isIntersecting: visible }]);
                }
                observe() {
                    return undefined;
                }
                disconnect() {
                    report = () => undefined;
                }
            };
        });
        afterEach(() => {
            (window as any).IntersectionObserver = original;
        });

        it("stays open while the control comes into sight, and closes once it has scrolled out", async () => {
            const user = userEvent.setup();
            render(<InfoTooltip text="explanation text" label={LABEL} />);
            await user.tab();
            await shown();
            // The first report can come before the scroll that brings a Tab target into view.
            act(() => report(false));
            expect((await shown()).body).toHaveTextContent("explanation text");
            act(() => report(true));
            expect((await shown()).body).toHaveTextContent("explanation text");
            act(() => report(false));
            await waitFor(isClosed);
        });
    });

    it("takes the first Escape in a dialog, and the dialog the second", async () => {
        const user = userEvent.setup();
        const onOpenChange = jest.fn();
        render(
            <Dialog open onOpenChange={onOpenChange} title="Probe">
                <button type="button">First</button>
                <InfoTooltip text="explanation text" label={LABEL} />
            </Dialog>
        );
        const trigger = await screen.findByRole("button", { name: LABEL });
        trigger.focus();
        await shown();
        await user.keyboard("{Escape}");
        isClosed();
        expect(onOpenChange).not.toHaveBeenCalled();
        await user.keyboard("{Escape}");
        expect(onOpenChange).toHaveBeenCalledWith(false);
    });
});

describe("InfoTooltip with a pointer", () => {
    it("opens on a click, closes on a second click, and a click outside closes it", async () => {
        const user = userEvent.setup();
        render(
            <>
                <InfoTooltip text="explanation text" label={LABEL} />
                <button type="button">Elsewhere</button>
            </>
        );
        const trigger = screen.getByRole("button", { name: LABEL });
        await user.click(trigger);
        expect((await shown()).body).toHaveTextContent("explanation text");
        await user.click(trigger);
        isClosed();
        await user.click(trigger);
        await shown();
        await user.click(screen.getByRole("button", { name: "Elsewhere" }));
        await waitFor(isClosed);
    });

    it("previews on hover and closes when the mouse leaves", async () => {
        const user = userEvent.setup();
        render(<InfoTooltip text="explanation text" label={LABEL} />);
        const trigger = screen.getByRole("button", { name: LABEL });
        await user.hover(trigger);
        await shown();
        await user.unhover(trigger);
        await waitFor(isClosed);
    });

    // Radix opens a tooltip on hover and focus only and closes it on a press, so without the
    // trigger's own touch handling a tap opened nothing.
    it("opens on a tap, closes on a second tap, and a mouse press still closes it", async () => {
        const user = userEvent.setup();
        render(<InfoTooltip text="explanation text" label={LABEL} />);
        const trigger = screen.getByLabelText(LABEL);
        await user.pointer({ keys: "[TouchA]", target: trigger });
        const { tip, announcement } = await shown();
        expect(tip).toHaveTextContent("explanation text");
        await waitFor(() => expect(announcement).toHaveTextContent("explanation text"));
        await user.pointer({ keys: "[TouchA]", target: trigger });
        isClosed();
        await user.hover(trigger);
        await shown();
        await user.pointer({ keys: "[MouseLeft]", target: trigger });
        isClosed();
    });

    it("closes on a tap outside", async () => {
        const user = userEvent.setup();
        render(
            <>
                <InfoTooltip text="explanation text" label={LABEL} />
                <button type="button">Elsewhere</button>
            </>
        );
        await user.pointer({ keys: "[TouchA]", target: screen.getByLabelText(LABEL) });
        await shown();
        await user.pointer({
            keys: "[TouchA]",
            target: screen.getByRole("button", { name: "Elsewhere" }),
        });
        await waitFor(isClosed);
    });
});

describe("InfoTooltip inside a checkbox's label", () => {
    it("toggles its explanation and never the checkbox, by click, tap, Enter or Space", async () => {
        const user = userEvent.setup();
        const onChange = jest.fn();
        render(
            <label>
                <input type="checkbox" onChange={onChange} />
                Allow selecting a folder
                <InfoTooltip text="explanation text" label={LABEL} />
            </label>
        );
        const trigger = screen.getByRole("button", { name: LABEL });
        await user.click(trigger);
        await shown();
        await user.click(trigger);
        isClosed();
        await user.pointer({ keys: "[TouchA]", target: trigger });
        await shown();
        await user.pointer({ keys: "[TouchA]", target: trigger });
        isClosed();
        trigger.focus();
        await user.keyboard("{Enter}");
        await user.keyboard(" ");
        await user.keyboard(" ");
        expect(onChange).not.toHaveBeenCalled();
        expect(screen.getByRole("checkbox")).not.toBeChecked();
    });
});

describe("InfoTooltip semantics", () => {
    it("is a named button that claims no dialog, and its explanation is a tooltip with a live region", async () => {
        const user = userEvent.setup();
        render(<InfoTooltip text="explanation text" label={LABEL} />);
        const trigger = screen.getByRole("button", { name: LABEL });
        expect(trigger).toHaveAttribute("tabindex", "0");
        expect(trigger).not.toHaveAttribute("aria-haspopup");
        expect(trigger.tagName).toBe("SPAN");
        expect(screen.queryByRole("status")).not.toBeInTheDocument();
        await user.click(trigger);
        const { tip, announcement } = await shown();
        expect(tip).not.toHaveAttribute("role", "dialog");
        expect(announcement).toHaveClass("sr-only");
        expect(trigger).toHaveAttribute("data-state", "open");
        await user.click(trigger);
        expect(screen.queryByRole("status")).not.toBeInTheDocument();
        expect(trigger).toHaveAttribute("data-state", "closed");
    });
});
