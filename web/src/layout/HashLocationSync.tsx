/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { useEffect } from "react";
import { useLocation, useNavigate } from "react-router-dom";

/** The path (with search) a `#/path?query` hash names; "/" for an empty hash. */
export function hashToPath(hash: string): string {
    const raw = hash.startsWith("#") ? hash.slice(1) : hash;
    if (!raw) return "/";
    return raw.startsWith("/") ? raw : `/${raw}`;
}

const decoded = (value: string): string => {
    try {
        return decodeURI(value);
    } catch {
        return value;
    }
};

/**
 * Keeps the router in step with the address bar's hash when the hash changed before the router began
 * listening. The router reads the location when it renders and subscribes to later changes a moment
 * after; a hash written in between (an auth return, a deep-link handler) was never seen, and the page
 * stayed on Home. After the first commit the two are compared and the router is moved to the
 * hash's route, replacing the history entry so Back does not step through the correction.
 */
export default function HashLocationSync(): null {
    const navigate = useNavigate();
    const location = useLocation();

    useEffect(() => {
        const target = hashToPath(window.location.hash);
        const current = `${location.pathname}${location.search}`;
        if (decoded(target) !== decoded(current)) navigate(target, { replace: true });
        // Only the first commit: later changes are the router's own subscription's work.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, []);

    return null;
}
