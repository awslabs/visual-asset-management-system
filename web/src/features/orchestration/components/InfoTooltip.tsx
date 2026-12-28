/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import * as Tooltip from "@radix-ui/react-tooltip";
import { Z } from "./zLayers";

interface InfoTooltipProps {
    /** The explanatory text shown on hover/focus. */
    text: React.ReactNode;
    /** Accessible label for the trigger button. */
    label?: string;
}

/**
 * A small "(i)" info icon that reveals an explanation on hover/focus. Used next to form field
 * labels to explain what each setting means, matching the "add info icons to hover over" UX ask.
 */
const InfoTooltip: React.FC<InfoTooltipProps> = ({ text, label = "More information" }) => {
    const [open, setOpen] = React.useState(false);
    const [overflowing, setOverflowing] = React.useState(false);
    const bodyRef = React.useRef<HTMLDivElement | null>(null);

    // A scrolling body is a labelled region a keyboard or screen reader user can reach; a short one
    // stays plain text. The attributes are set on the element itself so the hidden copy Radix renders
    // for screen readers does not become a tab stop.
    const describeBody = React.useCallback(
        (body: HTMLDivElement | null) => {
            const tall = !!body && body.scrollHeight > body.clientHeight + 1;
            setOverflowing(tall);
            if (!body) return;
            if (tall) {
                body.setAttribute("tabindex", "0");
                body.setAttribute("role", "region");
                body.setAttribute("aria-label", `${label} text`);
            } else {
                body.removeAttribute("tabindex");
                body.removeAttribute("role");
                body.removeAttribute("aria-label");
            }
        },
        [label]
    );

    // Radix renders the content twice: once on screen and once as a visually hidden copy for screen
    // readers. Only the on-screen body is measured, scrolled and made a region.
    const setBody = React.useCallback(
        (el: HTMLDivElement | null) => {
            if (el && !el.closest('[role="tooltip"]')) {
                bodyRef.current = el;
                describeBody(el);
            } else if (!el) {
                bodyRef.current = null;
            }
        },
        [describeBody]
    );

    // The text can change while the tooltip is open.
    React.useLayoutEffect(() => {
        describeBody(bodyRef.current);
    }, [text, describeBody]);

    // A tap on a touch screen opens the explanation and a second tap closes it. Radix opens a tooltip on
    // hover and focus only, and closes it on a press, so a touch press is handled here and kept from
    // Radix (preventDefault skips its handler); a tap outside closes it as for a mouse.
    const touchPressRef = React.useRef<{ wasOpen: boolean } | null>(null);
    const onTriggerPointerDown = (event: React.PointerEvent) => {
        if (event.pointerType !== "touch") {
            touchPressRef.current = null;
            return;
        }
        touchPressRef.current = { wasOpen: open };
        event.preventDefault();
    };
    const onTriggerClick = (event: React.MouseEvent) => {
        const press = touchPressRef.current;
        if (!press) return;
        touchPressRef.current = null;
        event.preventDefault();
        setOpen(!press.wasOpen);
    };

    // The trigger keeps focus while the tooltip is open (moving focus away closes it), so the keys
    // that scroll a long explanation are handled here, on the trigger.
    const onTriggerKeyDown = (event: React.KeyboardEvent) => {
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
    };

    return (
        <Tooltip.Provider delayDuration={150}>
            <Tooltip.Root open={open} onOpenChange={setOpen}>
                <Tooltip.Trigger asChild>
                    {/* A span, not a button: a disabled fieldset disables its buttons, and the help
                    stays readable on a locked form. `orch-outline` gives the circle its border style
                    (preflight is off, so `border` alone draws nothing). */}
                    <span
                        role="button"
                        tabIndex={0}
                        aria-label={label}
                        onKeyDown={onTriggerKeyDown}
                        onPointerDown={onTriggerPointerDown}
                        onClick={onTriggerClick}
                        className="orch-outline inline-flex items-center justify-center w-4 h-4 rounded-full border border-text-secondary text-text-secondary text-[10px] leading-none align-middle cursor-default hover:bg-surface-secondary focus:outline-none focus:ring-2 focus:ring-blue-500"
                    >
                        i
                    </span>
                </Tooltip.Trigger>
                <Tooltip.Portal>
                    <Tooltip.Content
                        side="top"
                        align="start"
                        sideOffset={4}
                        collisionPadding={8}
                        // Portalled to body, so it is a SIBLING of any dialog it was opened from rather
                        // than a child — z-index alone decides the order, and Tailwind's z-50 painted
                        // this underneath the execute modal.
                        style={{ zIndex: Z.tooltip }}
                        className="max-w-xs rounded bg-gray-900 dark:bg-gray-700 px-3 py-2 text-xs text-white shadow-lg"
                    >
                        {/* No taller than the room on the side it opens (less the py-2 padding), so a long
                        explanation scrolls on a narrow viewport instead of running off the screen. */}
                        <div
                            ref={setBody}
                            data-testid="info-tooltip-body"
                            className="overflow-y-auto"
                            style={{
                                maxHeight:
                                    "calc(var(--radix-tooltip-content-available-height) - 16px)",
                            }}
                        >
                            {text}
                        </div>
                        <Tooltip.Arrow className="fill-gray-900 dark:fill-gray-700" />
                    </Tooltip.Content>
                </Tooltip.Portal>
            </Tooltip.Root>
        </Tooltip.Provider>
    );
};

export default InfoTooltip;
