/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import * as Popover from "@radix-ui/react-popover";
import { Z } from "./zLayers";

interface InfoTooltipProps {
    /** The explanatory text the control shows. */
    text: React.ReactNode;
    /** Accessible label for the trigger button. */
    label?: string;
}

/** How long a mouse rests on the control before its explanation shows. */
export const INFO_TOOLTIP_HOVER_OPEN_MS = 150;
/** How long the explanation a hover opened waits for the mouse to reach it before it closes. */
export const INFO_TOOLTIP_HOVER_CLOSE_MS = 120;
/** A live region announces a change of its content, so the text goes in once the region is in place. */
export const INFO_TOOLTIP_ANNOUNCE_DELAY_MS = 100;

type OpenedBy = "hover" | "focus" | "press";
type Side = "top" | "bottom";

/** The explanation's distance from its control, its arrow, and its margin from the screen's edges. */
const SIDE_OFFSET = 4;
const ARROW_WIDTH = 10;
const ARROW_HEIGHT = 5;
const COLLISION_PADDING = 8;

/**
 * The side an explanation of `fullHeight` (its whole text, nothing cut) takes beside a control with
 * `roomAbove` and `roomBelow` free: above when it fits there, else below when it fits there, else
 * the side with more room (above when equal). This is the popover's own flip when the explanation
 * opens, before its height is limited to the room on its side.
 */
export function infoTooltipSide(fullHeight: number, roomAbove: number, roomBelow: number): Side {
    if (fullHeight <= roomAbove) return "top";
    if (fullHeight <= roomBelow) return "bottom";
    return roomAbove >= roomBelow ? "top" : "bottom";
}

/** The explanation in a polite live region, filled a moment after it mounts so screen readers read it. */
const Announcement: React.FC<{ text: React.ReactNode }> = ({ text }) => {
    const [ready, setReady] = React.useState(false);
    React.useEffect(() => {
        const timer = window.setTimeout(() => setReady(true), INFO_TOOLTIP_ANNOUNCE_DELAY_MS);
        return () => window.clearTimeout(timer);
    }, []);
    return (
        <span role="status" className="sr-only" data-testid="info-tooltip-announcement">
            {ready ? text : null}
        </span>
    );
};

/**
 * A small "(i)" control that shows an explanation, used next to form field labels and report rows.
 * It is a toggletip (WAI-ARIA): Enter, Space, a click and a tap toggle the explanation, Escape and a
 * press or focus elsewhere close it, and keyboard focus and a resting mouse show it as a preview. The
 * text is read from a live region when it opens. An explanation taller than the room beside its
 * control scrolls: it is then a named region, and the arrow, Page, Home and End keys scroll it from
 * the control or from the region. An open one takes the side and height a fresh open would whenever
 * the window or the room beside its control changes. A Radix Popover holds it, not a Tooltip: a
 * Radix Tooltip closes when an element that holds its trigger scrolls, and moving keyboard focus to
 * a control below the fold scrolls its dialog, so the explanation closed as soon as it opened.
 */
const InfoTooltip: React.FC<InfoTooltipProps> = ({ text, label = "More information" }) => {
    const [open, setOpen] = React.useState(false);
    const [overflowing, setOverflowing] = React.useState(false);
    const [side, setSide] = React.useState<Side>("top");
    const openedByRef = React.useRef<OpenedBy | null>(null);
    const triggerRef = React.useRef<HTMLSpanElement | null>(null);
    const contentRef = React.useRef<HTMLDivElement | null>(null);
    const bodyRef = React.useRef<HTMLDivElement | null>(null);
    const bodyObserverRef = React.useRef<ResizeObserver | null>(null);
    const pointerDownRef = React.useRef(false);
    const openTimerRef = React.useRef<number | undefined>(undefined);
    const closeTimerRef = React.useRef<number | undefined>(undefined);

    const clearTimers = React.useCallback(() => {
        window.clearTimeout(openTimerRef.current);
        window.clearTimeout(closeTimerRef.current);
        openTimerRef.current = undefined;
        closeTimerRef.current = undefined;
    }, []);
    React.useEffect(() => clearTimers, [clearTimers]);

    const show = React.useCallback(
        (by: OpenedBy) => {
            clearTimers();
            openedByRef.current = by;
            setOpen(true);
        },
        [clearTimers]
    );
    const hide = React.useCallback(() => {
        clearTimers();
        openedByRef.current = null;
        setOpen(false);
        // The next one opens as the first did: above, unless its text fits only below.
        setSide("top");
    }, [clearTimers]);
    const toggle = () => (open ? hide() : show("press"));

    // A body whose text does not fit scrolls, and is then a labelled region a keyboard or screen
    // reader user can reach; a short one stays plain text. Whether it fits is measured again whenever
    // the body's size changes: the popover limits the body to the room on the side it opens only once
    // it has placed itself (after the body mounted), and that room changes as the page scrolls or the
    // window resizes.
    //
    // The side is chosen here too, from the whole text's height. The popover would flip from the
    // body's current, limited height: once a short window has cut the body down above its control,
    // the cut-down body still fits there when the window grows again, and it stayed above and cut
    // down although the whole text fits below. Choosing as a fresh open would, at every change, puts
    // it back below with its whole text (and the body then fits, so it is plain text again).
    const measureBody = React.useCallback(() => {
        const body = bodyRef.current;
        const scrolls = !!body && body.scrollHeight > body.clientHeight + 1;
        // A region that stops scrolling is no longer a tab stop, so its focus goes back to the control.
        if (body && !scrolls && document.activeElement === body) {
            triggerRef.current?.focus({ preventScroll: true });
        }
        setOverflowing(scrolls);
        const trigger = triggerRef.current;
        const content = contentRef.current;
        if (!body || !trigger || !content) return;
        const padding =
            content.getBoundingClientRect().height - body.getBoundingClientRect().height;
        const viewport = window.visualViewport;
        const top = viewport ? viewport.offsetTop : 0;
        const bottom = top + (viewport ? viewport.height : document.documentElement.clientHeight);
        const control = trigger.getBoundingClientRect();
        const gap = SIDE_OFFSET + ARROW_HEIGHT + COLLISION_PADDING;
        setSide(
            infoTooltipSide(
                body.scrollHeight + padding,
                control.top - top - gap,
                bottom - control.bottom - gap
            )
        );
    }, []);
    const setBody = React.useCallback(
        (el: HTMLDivElement | null) => {
            bodyObserverRef.current?.disconnect();
            bodyObserverRef.current = null;
            bodyRef.current = el;
            measureBody();
            if (el && typeof ResizeObserver !== "undefined") {
                const observer = new ResizeObserver(() => measureBody());
                observer.observe(el);
                bodyObserverRef.current = observer;
            }
        },
        [measureBody]
    );

    // The text can change while the explanation is open, which need not change the body's size.
    React.useLayoutEffect(() => {
        measureBody();
    }, [text, measureBody]);

    // While the body is cut down, a change of the room on its side resizes it (the observer above
    // measures then), but more room on the other side alone does not: a window, a rotated screen or a
    // visual viewport (zoom, an on-screen keyboard) that grows below the control. So these measure too.
    React.useEffect(() => {
        if (!open) return;
        const viewport = window.visualViewport;
        window.addEventListener("resize", measureBody);
        viewport?.addEventListener("resize", measureBody);
        viewport?.addEventListener("scroll", measureBody);
        return () => {
            window.removeEventListener("resize", measureBody);
            viewport?.removeEventListener("resize", measureBody);
            viewport?.removeEventListener("scroll", measureBody);
        };
    }, [open, measureBody]);

    // The explanation follows its control as a page or dialog scrolls, and closes once the control
    // has scrolled out of sight (an IntersectionObserver counts the clipping of scrolling ancestors).
    // Only a control going from seen to unseen closes it, so the scroll that brings a control reached
    // by Tab into view leaves it open.
    React.useEffect(() => {
        const trigger = triggerRef.current;
        if (!open || !trigger || typeof IntersectionObserver === "undefined") return;
        let seen = false;
        const observer = new IntersectionObserver((entries) => {
            const visible = entries[entries.length - 1]?.isIntersecting ?? false;
            if (visible) {
                seen = true;
            } else if (seen) {
                hide();
            }
        });
        observer.observe(trigger);
        return () => observer.disconnect();
    }, [open, hide]);

    // A mouse resting on the control previews the explanation; it closes when the mouse leaves the
    // control and the explanation, unless a press or keyboard focus opened it.
    const scheduleHoverClose = () => {
        window.clearTimeout(closeTimerRef.current);
        if (openedByRef.current === "hover") {
            closeTimerRef.current = window.setTimeout(hide, INFO_TOOLTIP_HOVER_CLOSE_MS);
        }
    };
    const onTriggerPointerEnter = (event: React.PointerEvent) => {
        if (event.pointerType !== "mouse") return;
        window.clearTimeout(closeTimerRef.current);
        if (open) return;
        window.clearTimeout(openTimerRef.current);
        openTimerRef.current = window.setTimeout(() => show("hover"), INFO_TOOLTIP_HOVER_OPEN_MS);
    };
    const onTriggerPointerLeave = (event: React.PointerEvent) => {
        if (event.pointerType !== "mouse") return;
        window.clearTimeout(openTimerRef.current);
        scheduleHoverClose();
    };
    const onContentPointerEnter = (event: React.PointerEvent) => {
        if (event.pointerType === "mouse") window.clearTimeout(closeTimerRef.current);
    };
    const onContentPointerLeave = (event: React.PointerEvent) => {
        if (event.pointerType === "mouse") scheduleHoverClose();
    };

    // A press decides by its click, so the focus a mouse press gives the control does not open it
    // first. A touch press is kept from moving focus (no compatibility mouse events), so a tap is one
    // click and nothing else.
    const onTriggerPointerDown = (event: React.PointerEvent) => {
        if (event.pointerType === "touch") {
            event.preventDefault();
            return;
        }
        pointerDownRef.current = true;
        const release = () => {
            pointerDownRef.current = false;
            document.removeEventListener("pointerup", release);
            document.removeEventListener("pointercancel", release);
        };
        document.addEventListener("pointerup", release);
        document.addEventListener("pointercancel", release);
    };
    const onTriggerFocus = () => {
        if (pointerDownRef.current) return;
        if (!open) {
            show("focus");
        } else if (openedByRef.current === "hover") {
            // Keyboard focus keeps open what a resting mouse opened.
            window.clearTimeout(closeTimerRef.current);
            openedByRef.current = "focus";
        }
    };
    // Inside a label a press would also toggle its checkbox or focus its field.
    const onTriggerClick = (event: React.MouseEvent) => {
        event.preventDefault();
        toggle();
    };

    // The arrow, Page Up/Down, Home and End keys scroll a long explanation, from its control or from
    // its body, and go no further: they neither scroll the page (which would carry the control out of
    // sight and close the explanation) nor reach a handler around the control.
    const scrollKeyDown = (event: React.KeyboardEvent) => {
        const body = bodyRef.current;
        if (!open || !body || !overflowing) return;
        const page = Math.max(body.clientHeight - 24, 24);
        switch (event.key) {
            case "ArrowDown":
                body.scrollTop += 24;
                break;
            case "ArrowUp":
                body.scrollTop -= 24;
                break;
            case "PageDown":
                body.scrollTop += page;
                break;
            case "PageUp":
                body.scrollTop -= page;
                break;
            case "End":
                body.scrollTop = body.scrollHeight;
                break;
            case "Home":
                body.scrollTop = 0;
                break;
            default:
                return;
        }
        event.preventDefault();
        event.stopPropagation();
    };

    // Enter and Space toggle the explanation and do not scroll the page. The trigger keeps focus while
    // the explanation is open (moving focus away closes it), so the keys that scroll a long
    // explanation are taken here too.
    const onTriggerKeyDown = (event: React.KeyboardEvent) => {
        if (event.key === "Enter" || event.key === " " || event.key === "Spacebar") {
            event.preventDefault();
            if (!event.repeat) toggle();
            return;
        }
        scrollKeyDown(event);
    };

    // Escape from a focused body closes the explanation and gives focus back to its control, not to
    // the page.
    const onContentEscapeKeyDown = () => {
        const active = document.activeElement;
        if (active && bodyRef.current?.contains(active)) {
            triggerRef.current?.focus({ preventScroll: true });
        }
    };

    return (
        <Popover.Root
            open={open}
            onOpenChange={(next) => {
                if (!next) hide();
            }}
        >
            <Popover.Anchor asChild>
                {/* A span, not a button: a disabled fieldset disables its buttons, and the help
                stays readable on a locked form. `orch-outline` gives the circle its border style
                (preflight is off, so `border` alone draws nothing). */}
                <span
                    ref={triggerRef}
                    role="button"
                    tabIndex={0}
                    aria-label={label}
                    data-state={open ? "open" : "closed"}
                    onKeyDown={onTriggerKeyDown}
                    onPointerDown={onTriggerPointerDown}
                    onPointerEnter={onTriggerPointerEnter}
                    onPointerLeave={onTriggerPointerLeave}
                    onFocus={onTriggerFocus}
                    onClick={onTriggerClick}
                    className="orch-outline inline-flex items-center justify-center w-4 h-4 rounded-full border border-text-secondary text-text-secondary text-[10px] leading-none align-middle cursor-default hover:bg-surface-secondary focus:outline-none focus:ring-2 focus:ring-blue-500"
                >
                    i
                </span>
            </Popover.Anchor>
            <Popover.Portal>
                <Popover.Content
                    ref={contentRef}
                    role="tooltip"
                    side={side}
                    align="start"
                    sideOffset={SIDE_OFFSET}
                    collisionPadding={COLLISION_PADDING}
                    // Focus stays on the control: the text is announced from the live region.
                    onOpenAutoFocus={(event) => event.preventDefault()}
                    onCloseAutoFocus={(event) => event.preventDefault()}
                    // A press on the control is its own toggle, not a press outside.
                    onInteractOutside={(event) => {
                        const target = event.target as Node | null;
                        if (target && triggerRef.current?.contains(target)) event.preventDefault();
                    }}
                    onEscapeKeyDown={onContentEscapeKeyDown}
                    onPointerEnter={onContentPointerEnter}
                    onPointerLeave={onContentPointerLeave}
                    // Portalled to body, so it is a SIBLING of any dialog it was opened from rather
                    // than a child — z-index alone decides the order, and Tailwind's z-50 painted
                    // this underneath the execute modal.
                    style={{ zIndex: Z.tooltip }}
                    className="max-w-xs rounded bg-gray-900 dark:bg-gray-700 px-3 py-2 text-xs text-white shadow-lg"
                >
                    {/* No taller than the room on the side it opens (less the py-2 padding), so a long
                    explanation scrolls on a narrow viewport instead of running off the screen. While
                    it scrolls it is a named region (WAI-ARIA) and a tab stop, only then. */}
                    <div
                        ref={setBody}
                        data-testid="info-tooltip-body"
                        role={overflowing ? "region" : undefined}
                        aria-label={overflowing ? `${label} text` : undefined}
                        tabIndex={overflowing ? 0 : undefined}
                        onKeyDown={scrollKeyDown}
                        className="overflow-y-auto"
                        style={{
                            maxHeight: "calc(var(--radix-popover-content-available-height) - 16px)",
                        }}
                    >
                        {text}
                    </div>
                    <Announcement text={text} />
                    <Popover.Arrow
                        width={ARROW_WIDTH}
                        height={ARROW_HEIGHT}
                        className="fill-gray-900 dark:fill-gray-700"
                    />
                </Popover.Content>
            </Popover.Portal>
        </Popover.Root>
    );
};

export default InfoTooltip;
