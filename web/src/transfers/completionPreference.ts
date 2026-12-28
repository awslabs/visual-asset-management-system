/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { UPLOAD_COMPLETION_MODE_KEY } from "../common/constants/transfers";
import { currentUserKey } from "./index";
import type { CompletionMode } from "./types";

/**
 * How an upload session adds its files, as the user last chose it on an upload form (#1528, owner UAT).
 * The default is `holdUntilComplete`: the files are added to the asset when the whole session completes,
 * which is also what a one-shot upload does. The choice is kept per signed-in user in this browser; with
 * nobody signed in nothing is stored and the default applies.
 */
export const DEFAULT_COMPLETION_MODE: CompletionMode = "holdUntilComplete";

function key(): string {
    const user = currentUserKey();
    return user ? `${UPLOAD_COMPLETION_MODE_KEY}.${encodeURIComponent(user)}` : "";
}

export function readCompletionMode(): CompletionMode {
    const k = key();
    if (!k) return DEFAULT_COMPLETION_MODE;
    try {
        const value = window.localStorage.getItem(k);
        return value === "autoMove" || value === "holdUntilComplete"
            ? value
            : DEFAULT_COMPLETION_MODE;
    } catch {
        return DEFAULT_COMPLETION_MODE;
    }
}

export function saveCompletionMode(mode: CompletionMode): void {
    const k = key();
    if (!k) return;
    try {
        window.localStorage.setItem(k, mode);
    } catch {
        // Storage full or blocked: the choice still applies to this upload.
    }
}
