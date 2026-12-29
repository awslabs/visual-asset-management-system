/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { createPortal } from "react-dom";
import * as RadixDialog from "@radix-ui/react-dialog";
import { BUSY_LOOK, openWhileBusy } from "./BusyControls";
import { useReturnFocus, type ReturnFocusTo } from "./useReturnFocus";

interface DialogProps {
    open: boolean;
    onOpenChange: (open: boolean) => void;
    /** The dialog's title and its accessible name. */
    title: string;
    /**
     * What the title shows in place of `title`, for a caller that lays a long value out (where it may
     * break); `title` stays the accessible name, so the markup adds nothing to what is announced.
     */
    titleContent?: React.ReactNode;
    children: React.ReactNode;
    footer?: React.ReactNode;
    /** `md` is the confirm/form width; `lg` is the multi-column width the execute dialog uses. */
    size?: "md" | "lg";
    /**
     * The element focus returns to when the dialog closes, however it closes (Escape, the close
     * button, the backdrop, or the caller setting `open` to false). Radix restores focus to its own
     * Trigger, and a dialog opened by a controlled `open` has none, so without this the dialog
     * returns focus to the element that had it as the dialog opened, or to `returnFocusTo`'s choice
     * (see `useReturnFocus`). A caller that passes it decides on its own.
     */
    returnFocusRef?: React.RefObject<HTMLElement>;
    /**
     * Picks the element focus returns to when the opener cannot take it back: a row menu's item,
     * which has closed with its menu, or a control the dialog's action removed. Ignored with
     * `returnFocusRef`.
     */
    returnFocusTo?: ReturnFocusTo;
    /**
     * Whether the request the dialog sent from its footer is in flight. While busy, Escape, a click
     * outside and the close button leave the dialog open (see `openWhileBusy`), and the close button
     * carries `aria-disabled` and the busy look.
     */
    busy?: boolean;
}

const SIZE_CLASSES: Record<NonNullable<DialogProps["size"]>, string> = {
    md: "max-w-2xl",
    lg: "max-w-5xl",
};

const FooterSlotContext = React.createContext<HTMLDivElement | null>(null);

/**
 * Renders its children into the enclosing Dialog's fixed footer row. For a child whose footer
 * depends on its own state (a wizard's Back/Next/Launch); callers with a static footer pass the
 * `footer` prop instead. Renders nothing outside a Dialog.
 */
export const DialogFooter: React.FC<{ children: React.ReactNode }> = ({ children }) => {
    const node = React.useContext(FooterSlotContext);
    if (!node) return null;
    return createPortal(children, node);
};

const Dialog: React.FC<DialogProps> = ({
    open,
    onOpenChange,
    title,
    titleContent,
    children,
    footer,
    size = "md",
    returnFocusRef,
    returnFocusTo,
    busy = false,
}) => {
    // State rather than a ref: the slot node exists only after the first commit, and a state update
    // there re-renders the portal target in the same commit, so a child's footer is on the first paint.
    const [footerNode, setFooterNode] = React.useState<HTMLDivElement | null>(null);
    const openerReturnFocusRef = useReturnFocus(open, returnFocusTo);
    const onCloseAutoFocus = (event: Event) => {
        const target = (returnFocusRef ?? openerReturnFocusRef).current;
        if (!target) return;
        event.preventDefault();
        target.focus();
    };
    return (
        <RadixDialog.Root open={open} onOpenChange={openWhileBusy(busy, onOpenChange)}>
            <RadixDialog.Portal>
                {/* z-index sits ABOVE the app's fixed TopNavigation header (z-index 2000 in
                    header.scss); at a lower z the dialog rendered UNDER the header bar. The
                    backdrop is not focusable, so a mouse press on it would move focus to the page
                    body; cancelling the press keeps focus in the dialog. Radix closes the dialog on
                    the pointer press, which this does not cancel. */}
                <RadixDialog.Overlay
                    data-testid="dialog-overlay"
                    onMouseDown={(event) => event.preventDefault()}
                    className="fixed inset-0 bg-black/50 dark:bg-black/70 z-[3000]"
                />
                {/* A column: fixed title, a body that takes the remaining height and scrolls, fixed
                    footer — so navigation buttons never scroll off screen with a long step. */}
                <RadixDialog.Content
                    onCloseAutoFocus={onCloseAutoFocus}
                    className={`orchestration-root fixed left-1/2 top-1/2 -translate-x-1/2 -translate-y-1/2 flex max-h-[85vh] w-full flex-col rounded-lg bg-surface-container shadow-xl z-[3001] ${SIZE_CLASSES[size]}`}
                >
                    <RadixDialog.Title
                        aria-label={titleContent === undefined ? undefined : title}
                        className="px-6 pt-6 pb-3 text-xl font-semibold text-text-primary"
                    >
                        {titleContent ?? title}
                    </RadixDialog.Title>
                    <FooterSlotContext.Provider value={footerNode}>
                        <div className="min-h-0 flex-1 overflow-y-auto px-6 pb-4 text-text-primary">
                            {children}
                        </div>
                    </FooterSlotContext.Provider>
                    {/* Hidden while nothing renders into it, so a footer-less dialog has no empty row. */}
                    <div
                        ref={setFooterNode}
                        data-testid="dialog-footer"
                        className="flex justify-end gap-2 px-6 pb-6 pt-2 empty:hidden"
                    >
                        {footer}
                    </div>
                    <RadixDialog.Close
                        aria-label="Close dialog"
                        aria-disabled={busy || undefined}
                        // Radix does not act on a cancelled click.
                        onClick={(event) => {
                            if (busy) event.preventDefault();
                        }}
                        className={`absolute top-4 right-4 text-text-secondary ${
                            busy ? "" : "hover:text-text-primary"
                        } ${BUSY_LOOK}`}
                    >
                        <span aria-hidden="true" className="text-xl">
                            ×
                        </span>
                    </RadixDialog.Close>
                </RadixDialog.Content>
            </RadixDialog.Portal>
        </RadixDialog.Root>
    );
};

export default Dialog;
