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
import InfoTooltip, { infoTooltipSide } from "./InfoTooltip";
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

        // jsdom does no layout and its ResizeObserver (setupTests) never reports: a stand-in lets a
        // test say when the observed body changed size, as the popover's placement makes it do.
        const original = (globalThis as any).ResizeObserver;
        let observers: Array<{ callback: () => void; elements: Element[] }> = [];
        let observed: Element[] = [];
        /** Reports a size change to the observers watching the explanation's body. */
        const resized = () => {
            const body = screen.getByTestId("info-tooltip-body");
            act(() => {
                observers.filter((o) => o.elements.includes(body)).forEach((o) => o.callback());
            });
        };
        beforeEach(() => {
            observers = [];
            observed = [];
            (globalThis as any).ResizeObserver = class {
                private entry: { callback: () => void; elements: Element[] };
                constructor(callback: () => void) {
                    this.entry = { callback, elements: [] };
                    observers.push(this.entry);
                }
                observe(el: Element) {
                    this.entry.elements.push(el);
                    observed.push(el);
                }
                unobserve(el: Element) {
                    this.entry.elements = this.entry.elements.filter((e) => e !== el);
                }
                disconnect() {
                    this.entry.elements = [];
                }
            };
        });
        afterEach(() => {
            (globalThis as any).ResizeObserver = original;
            delete (HTMLElement.prototype as any).scrollHeight;
            delete (HTMLElement.prototype as any).clientHeight;
        });

        /** The text scrolls, so the body is a region a keyboard and a screen reader reach. */
        const isRegion = (body: HTMLElement) => {
            expect(body).toHaveAttribute("role", "region");
            expect(body).toHaveAttribute("aria-label", `${LABEL} text`);
            expect(body).toHaveAttribute("tabindex", "0");
            expect(screen.getByRole("region", { name: `${LABEL} text` })).toBe(body);
        };
        const isPlainText = (body: HTMLElement) => {
            expect(body).not.toHaveAttribute("role");
            expect(body).not.toHaveAttribute("aria-label");
            expect(body).not.toHaveAttribute("tabindex");
            expect(screen.queryByRole("region")).not.toBeInTheDocument();
        };

        /** A long explanation open from the keyboard, its body cut down after it mounted. */
        async function openCutDown() {
            const user = userEvent.setup();
            sizes(400, 400);
            render(
                <>
                    <button type="button">Before</button>
                    <InfoTooltip text="long text" label={LABEL} />
                    <button type="button">After</button>
                </>
            );
            await user.tab();
            await user.tab();
            const { body } = await shown();
            sizes(400, 100);
            resized();
            body.scrollTop = 0;
            return { user, body, trigger: screen.getByRole("button", { name: LABEL }) };
        }

        it("is a labelled, focusable region when it overflows", async () => {
            sizes(400, 100);
            const body = await openTooltip("long text");
            isRegion(body);
        });

        it("stays plain text when it fits, whatever its size reports say", async () => {
            sizes(100, 100);
            const body = await openTooltip("short text");
            isPlainText(body);
            resized();
            isPlainText(body);
        });

        // The popover limits the body to the room on its side only after the body mounted, so a
        // body that fit at mount is cut down a moment later (a short screen).
        it("becomes a region when its body is cut down after it mounted", async () => {
            sizes(400, 400);
            const body = await openTooltip("long text");
            isPlainText(body);
            expect(observed).toContain(body);
            sizes(400, 100);
            resized();
            isRegion(body);
        });

        it("goes back to plain text when its body grows to fit", async () => {
            sizes(400, 100);
            const body = await openTooltip("long text");
            isRegion(body);
            sizes(400, 400);
            resized();
            isPlainText(body);
        });

        it("is measured again when its text changes", () => {
            sizes(100, 100);
            const { rerender } = render(<InfoTooltip text="short text" label={LABEL} />);
            fireEvent.click(screen.getByRole("button", { name: LABEL }));
            const body = screen.getByTestId("info-tooltip-body");
            isPlainText(body);
            sizes(400, 100);
            rerender(<InfoTooltip text="a much longer text" label={LABEL} />);
            isRegion(screen.getByTestId("info-tooltip-body"));
        });

        it.each([
            ["ArrowDown", 0, 24],
            ["ArrowUp", 50, 26],
            ["PageDown", 0, 76],
            ["PageUp", 100, 24],
            ["End", 0, 400],
            ["Home", 150, 0],
        ])(
            "scrolls on %s from its control, with the page and the explanation left as they are",
            async (key, from, to) => {
                const { body, trigger } = await openCutDown();
                const around = jest.fn();
                document.addEventListener("keydown", around);
                trigger.focus();
                body.scrollTop = from;
                // fireEvent returns false when a handler cancelled the event's default action.
                expect(fireEvent.keyDown(trigger, { key })).toBe(false);
                document.removeEventListener("keydown", around);
                expect(body.scrollTop).toBe(to);
                expect(around).not.toHaveBeenCalled();
                expect((await shown()).body).toBe(body);
                expect(trigger).toHaveFocus();
            }
        );

        it.each([
            ["ArrowDown", 0, 24],
            ["PageDown", 0, 76],
            ["End", 0, 400],
            ["Home", 150, 0],
        ])(
            "scrolls on %s from its focused body, with the page left as it is",
            async (key, from, to) => {
                const { body } = await openCutDown();
                // The explanation is portalled to the document's body, so the page is the document.
                const around = jest.fn();
                document.addEventListener("keydown", around);
                body.focus();
                expect(body).toHaveFocus();
                body.scrollTop = from;
                expect(fireEvent.keyDown(body, { key })).toBe(false);
                document.removeEventListener("keydown", around);
                expect(body.scrollTop).toBe(to);
                expect(around).not.toHaveBeenCalled();
                expect((await shown()).body).toBe(body);
            }
        );

        it("closes on Escape from its control, and the keys then scroll nothing", async () => {
            const { user, body, trigger } = await openCutDown();
            await user.keyboard("{PageDown}");
            expect(body.scrollTop).toBe(76);
            await user.keyboard("{Escape}");
            isClosed();
            expect(trigger).toHaveFocus();
            // Closed, a key on the control is the page's again.
            expect(fireEvent.keyDown(trigger, { key: "PageDown" })).toBe(true);
        });

        it("closes on Escape from its focused body and gives focus back to its control", async () => {
            const { user, body, trigger } = await openCutDown();
            body.focus();
            await user.keyboard("{End}");
            expect(body.scrollTop).toBe(400);
            await user.keyboard("{Escape}");
            isClosed();
            expect(trigger).toHaveFocus();
        });

        it("leaves the scroll keys to the page while the text fits", async () => {
            sizes(100, 100);
            await openTooltip("short text");
            const trigger = screen.getByRole("button", { name: LABEL });
            for (const key of ["ArrowDown", "PageDown", "End", "Home"]) {
                expect(fireEvent.keyDown(trigger, { key })).toBe(true);
            }
        });

        // The workflow builder's Job Name help on a phone-width screen: 666 px of text, its control
        // 390 px from the top. At 1200 px the whole text fits below; at 600 px it fits nowhere and
        // goes above, where there is more room, cut down to it. The popover alone flips from the
        // cut-down height, which still fits above once the window is 1200 px again.
        describe("as the window changes while it is open", () => {
            const original = Object.getOwnPropertyDescriptor(window, "visualViewport");
            let viewport: EventTarget & {
                offsetTop: number;
                offsetLeft: number;
                width: number;
                height: number;
            };
            beforeEach(() => {
                viewport = Object.assign(new EventTarget(), {
                    offsetTop: 0,
                    offsetLeft: 0,
                    width: 390,
                    height: 1200,
                });
                Object.defineProperty(window, "visualViewport", {
                    configurable: true,
                    value: viewport,
                });
            });
            afterEach(() => {
                if (original) Object.defineProperty(window, "visualViewport", original);
                else delete (window as any).visualViewport;
            });

            /** The Job Name help open from the keyboard at 390 x 1200, its control at 390-406 px. */
            async function openJobNameHelp() {
                const user = userEvent.setup();
                sizes(666, 666);
                render(<InfoTooltip text="long text" label={LABEL} />);
                const trigger = screen.getByRole("button", { name: LABEL });
                jest.spyOn(trigger, "getBoundingClientRect").mockReturnValue({
                    top: 390,
                    bottom: 406,
                    left: 20,
                    right: 36,
                    width: 16,
                    height: 16,
                    x: 20,
                    y: 390,
                    toJSON: () => ({}),
                } as DOMRect);
                // Keyboard focus opens it, as the live check's Tab does.
                await user.tab();
                const { tip, body } = await shown();
                resized();
                await waitFor(() => expect(tip).toHaveAttribute("data-side", "bottom"));
                isPlainText(body);
                return { user, tip, body, trigger };
            }
            const windowHeight = (height: number, target: EventTarget = window) => {
                viewport.height = height;
                act(() => {
                    target.dispatchEvent(new Event("resize"));
                });
            };

            it("goes back below with its whole text when the window grows back", async () => {
                const { tip, body, trigger } = await openJobNameHelp();
                windowHeight(600);
                // Cut down to the room above, it scrolls.
                sizes(666, 357);
                resized();
                await waitFor(() => expect(tip).toHaveAttribute("data-side", "top"));
                isRegion(body);
                windowHeight(1200);
                await waitFor(() => expect(tip).toHaveAttribute("data-side", "bottom"));
                // Below, the room holds the whole text again, so it is plain text.
                sizes(666, 666);
                resized();
                isPlainText(body);
                expect((await shown()).body).toBe(body);
                expect(trigger).toHaveFocus();
            });

            it("follows the visual viewport too (a zoom, an on-screen keyboard)", async () => {
                const { tip } = await openJobNameHelp();
                windowHeight(600, viewport);
                await waitFor(() => expect(tip).toHaveAttribute("data-side", "top"));
                windowHeight(1200, viewport);
                await waitFor(() => expect(tip).toHaveAttribute("data-side", "bottom"));
            });

            it("gives focus back to its control when its focused region stops scrolling", async () => {
                const { tip, body, trigger } = await openJobNameHelp();
                windowHeight(600);
                sizes(666, 357);
                resized();
                isRegion(body);
                body.focus();
                expect(body).toHaveFocus();
                windowHeight(1200);
                await waitFor(() => expect(tip).toHaveAttribute("data-side", "bottom"));
                sizes(666, 666);
                resized();
                isPlainText(body);
                expect(trigger).toHaveFocus();
                expect((await shown()).body).toBe(body);
            });

            it("stops listening to the window and the visual viewport once it is closed", async () => {
                const added = jest.spyOn(window, "addEventListener");
                const viewportAdded = jest.spyOn(viewport, "addEventListener");
                const removed = jest.spyOn(window, "removeEventListener");
                const viewportRemoved = jest.spyOn(viewport, "removeEventListener");
                const { user } = await openJobNameHelp();
                const listeners = (spy: jest.SpyInstance) =>
                    spy.mock.calls
                        .filter(([type]) => type === "resize" || type === "scroll")
                        .map(([type, fn]) => [type, fn]);
                expect(listeners(viewportAdded).length).toBeGreaterThanOrEqual(2);
                await user.keyboard("{Escape}");
                isClosed();
                for (const call of listeners(added))
                    expect(listeners(removed)).toContainEqual(call);
                for (const call of listeners(viewportAdded))
                    expect(listeners(viewportRemoved)).toContainEqual(call);
                jest.restoreAllMocks();
            });
        });
    });
});

describe("infoTooltipSide", () => {
    it.each([
        ["above when it fits above", 300, 373, 777, "top"],
        ["below when it fits only below", 682, 373, 777, "bottom"],
        ["the side with more room when it fits nowhere, above", 682, 373, 177, "top"],
        ["the side with more room when it fits nowhere, below", 682, 177, 373, "bottom"],
        ["above when it fits nowhere and both sides are equal", 682, 300, 300, "top"],
        ["above when it fits exactly", 373, 373, 777, "top"],
    ])("chooses %s", (_name, full, above, below, side) => {
        expect(infoTooltipSide(full, above, below)).toBe(side);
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
