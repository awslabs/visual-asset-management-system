/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useLayoutEffect, useRef } from "react";

// shortcut: Cloudscape's Flashbar marks each item's root with `data-itemid` (the item's `id`); it is
// not public API. The focus tests in ToastProvider.test.tsx and ToastManager.test.tsx fail if it is
// renamed; switch to whatever Cloudscape then offers.
const ITEM_ID_ATTRIBUTE = "data-itemid";

/** The id of the toast `element` sits in, or null when it is not inside one. */
const toastIdOf = (element: Element | null): string | null =>
    element?.closest(`[${ITEM_ID_ATTRIBUTE}]`)?.getAttribute(ITEM_ID_ATTRIBUTE) ?? null;

const isFocusable = (element: HTMLElement | null): element is HTMLElement =>
    !!element && element.isConnected && element !== document.body && !element.matches(":disabled");

/**
 * Keeps keyboard focus on the page when a toast that holds it leaves the stack (#1085).
 *
 * Cloudscape's Flashbar moves focus to a newly added `ariaRole: "alert"` item while other items are
 * showing. A toast stack removes its toasts on a timer, or when a caller dismisses one by id, and the
 * focused toast's node then leaves the page (at once, or after Cloudscape's exit animation), so focus
 * falls to the page body. This hook notes the control that had focus before focus entered the stack
 * and the id of the toast that holds focus. In the render where that id is no longer among `ids`, it
 * returns focus to the control, unless the user has moved focus elsewhere. It decides by the toast's
 * id, not by its node, because the node stays in the page during the exit animation.
 *
 * A toast closed with its own close button is left to Cloudscape, which moves focus to the next toast;
 * the control is kept, so when that toast leaves in turn, focus returns to it.
 *
 * Pass the ids of the toasts being rendered, spread `stackProps` on the element that wraps the
 * `Flashbar`, call `onCloseButton` from each item's `onDismiss`, and call the hook before any early
 * return so it sees the render that empties the stack.
 */
export function useToastFocusReturn(ids: readonly string[]): {
    stackProps: Pick<React.HTMLAttributes<HTMLElement>, "onFocus" | "onBlur">;
    onCloseButton: () => void;
} {
    // The control that had focus before focus entered the stack.
    const returnTo = useRef<HTMLElement | null>(null);
    // The id of the toast that holds focus.
    const focusedId = useRef<string | null>(null);
    const closedByButton = useRef(false);

    const onFocus = (event: React.FocusEvent<HTMLElement>) => {
        const from = event.relatedTarget;
        // Focus that arrives from the page body (no related target), as it does when Cloudscape
        // moves focus on after a close, keeps the control noted when focus first entered.
        if (from instanceof HTMLElement && !event.currentTarget.contains(from)) {
            returnTo.current = from;
        }
        focusedId.current = event.target instanceof Element ? toastIdOf(event.target) : null;
    };

    const onBlur = (event: React.FocusEvent<HTMLElement>) => {
        const to = event.relatedTarget;
        if (!(to instanceof Node) || !event.currentTarget.contains(to)) {
            // The user moved focus off the stack: nothing is left to restore.
            focusedId.current = null;
            returnTo.current = null;
        }
    };

    useLayoutEffect(() => {
        const byButton = closedByButton.current;
        closedByButton.current = false;
        const id = focusedId.current;
        if (id === null || ids.includes(id)) return;

        // The toast that held focus has left the stack; its node may still be on the page while it
        // animates out.
        focusedId.current = null;
        if (byButton) {
            // Cloudscape moves focus to the next toast. Keep the control for when that toast leaves;
            // with no toast left there is nothing to hand focus back from.
            if (ids.length === 0) returnTo.current = null;
            return;
        }
        const target = returnTo.current;
        returnTo.current = null;
        const active = document.activeElement;
        const stillOnLeavingToast = !active || active === document.body || toastIdOf(active) === id;
        if (stillOnLeavingToast && isFocusable(target)) {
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
