/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useLayoutEffect, useRef } from "react";

const isFocusable = (element: HTMLElement | null): element is HTMLElement =>
    !!element && element.isConnected && element !== document.body && !element.matches(":disabled");

/**
 * Keeps keyboard focus on the page when a toast that holds it hides itself (#1085).
 *
 * Cloudscape's Flashbar moves focus to a newly added `ariaRole: "alert"` item while other items are
 * showing. A toast stack removes its toasts on a timer (or when a caller dismisses one by id), and when
 * the focused toast leaves the page that way, focus falls to the page body. This hook notes the element
 * that had focus before focus entered the stack and, when the focused toast leaves by any route other
 * than its own close button, returns focus to that element. The close button is left to Cloudscape,
 * which moves focus to the next toast.
 *
 * Spread `stackProps` on the element that wraps the `Flashbar`, call `onCloseButton` from each item's
 * `onDismiss`, and call the hook before any early return so it sees the render that empties the stack.
 */
export function useToastFocusReturn(): {
    stackProps: Pick<React.HTMLAttributes<HTMLElement>, "onFocus" | "onBlur">;
    onCloseButton: () => void;
} {
    // The element that had focus before focus entered the stack.
    const returnTo = useRef<HTMLElement | null>(null);
    // The element inside the stack that has focus.
    const focused = useRef<HTMLElement | null>(null);
    const closedByButton = useRef(false);

    const onFocus = (event: React.FocusEvent<HTMLElement>) => {
        const from = event.relatedTarget;
        // Focus that arrives from the page body (no related target), as it does when Cloudscape
        // moves focus on after a close, keeps the element noted when focus first entered.
        if (from instanceof HTMLElement && !event.currentTarget.contains(from)) {
            returnTo.current = from;
        }
        focused.current = event.target instanceof HTMLElement ? event.target : null;
    };

    const onBlur = (event: React.FocusEvent<HTMLElement>) => {
        const to = event.relatedTarget;
        if (!(to instanceof Node) || !event.currentTarget.contains(to)) {
            // The user moved focus off the stack: nothing is left to restore.
            focused.current = null;
            returnTo.current = null;
        }
    };

    // React ignores the blur a removed element may raise during the commit, so `focused` still names
    // the element that had focus when its toast was removed.
    useLayoutEffect(() => {
        const wasFocused = focused.current;
        const byButton = closedByButton.current;
        closedByButton.current = false;
        if (!wasFocused || wasFocused.isConnected) return;
        focused.current = null;
        const target = returnTo.current;
        returnTo.current = null;
        if (byButton) return;
        const active = document.activeElement;
        if ((!active || active === document.body) && isFocusable(target)) {
            target.focus();
        }
    });

    return {
        stackProps: { onFocus, onBlur },
        onCloseButton: () => {
            closedByButton.current = true;
        },
    };
}

export default useToastFocusReturn;
