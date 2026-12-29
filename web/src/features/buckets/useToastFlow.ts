/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { useMemo, useRef } from "react";
import { useToast, type ToastOptions } from "../orchestration/components/ToastProvider";

/** The toast calls of one flow; each returns the id of the toast on screen, as `useToast()` does. */
export interface ToastFlow {
    success: (title: string, options?: ToastOptions) => string;
    info: (title: string, options?: ToastOptions) => string;
    warning: (title: string, options?: ToastOptions) => string;
    error: (title: string, options?: ToastOptions) => string;
}

type Variant = keyof ToastFlow;

/**
 * The toasts of one flow (the register wizard from Register to Enable, or one validation run in the
 * Validate dialog) through the app's `useToast()`: each toast of the flow replaces the flow's earlier
 * one, so a flow shows at most one toast at a time and a phone-width page keeps its title and step in
 * view. It uses what the provider offers: `notify()` answers the id of the toast it shows, and
 * `dismiss(id)` removes that toast, as the audit log search dismisses its own warnings. Toasts other
 * flows raised are left alone, and the last toast stays after the flow's surface closes.
 */
export function useToastFlow(): ToastFlow {
    const toast = useToast();
    const toastRef = useRef(toast);
    toastRef.current = toast;
    const shown = useRef<string | null>(null);
    return useMemo(() => {
        const raise =
            (variant: Variant) =>
            (title: string, options?: ToastOptions): string => {
                const provider = toastRef.current;
                const previous = shown.current;
                const id = provider[variant](title, options);
                // An identical repeat answers the id of the toast on screen; that one stays.
                if (previous && previous !== id) provider.dismiss(previous);
                shown.current = id;
                return id;
            };
        return {
            success: raise("success"),
            info: raise("info"),
            warning: raise("warning"),
            error: raise("error"),
        };
    }, []);
}
