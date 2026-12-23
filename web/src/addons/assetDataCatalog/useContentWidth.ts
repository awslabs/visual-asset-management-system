/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { useCallback, useEffect, useRef, useState } from "react";

/**
 * The width of the element the returned ref is attached to, following resizes with a
 * ResizeObserver. This is the space the content really has (the viewport minus an open side
 * navigation or tools panel), which a viewport media query cannot tell. `undefined` until a width
 * above 0 is measured, or where the browser has no ResizeObserver; a caller then uses its widest
 * layout.
 */
export function useContentWidth<T extends HTMLElement = HTMLDivElement>(): {
    ref: (node: T | null) => void;
    width: number | undefined;
} {
    const [width, setWidth] = useState<number | undefined>(undefined);
    const observer = useRef<ResizeObserver | null>(null);

    const ref = useCallback((node: T | null) => {
        observer.current?.disconnect();
        observer.current = null;
        if (!node || typeof ResizeObserver === "undefined") return;
        const measured = node.getBoundingClientRect?.().width ?? 0;
        if (measured > 0) setWidth(measured);
        observer.current = new ResizeObserver((entries) => {
            const next = entries[entries.length - 1]?.contentRect?.width ?? 0;
            if (next > 0) setWidth(next);
        });
        observer.current.observe(node);
    }, []);

    useEffect(() => () => observer.current?.disconnect(), []);

    return { ref, width };
}
