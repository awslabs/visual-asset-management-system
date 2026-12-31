/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";

interface EmptyStateProps {
    kind: "empty" | "loading" | "error";
    title: string;
    children?: React.ReactNode;
    /** An action under the text, for example Retry on the error state. */
    action?: React.ReactNode;
}

/** The empty, loading and error states of a transfers list. Loading and error announce themselves. */
const EmptyState: React.FC<EmptyStateProps> = ({ kind, title, children, action }) => (
    <div
        data-testid={`transfer-${kind}`}
        role={kind === "error" ? "alert" : kind === "loading" ? "status" : undefined}
        className="flex flex-col items-center gap-2 px-4 py-6 text-center"
    >
        {kind === "loading" && (
            <span
                aria-hidden="true"
                className="orch-outline inline-block h-5 w-5 rounded-full border-2 border-blue-600 border-r-transparent animate-spin motion-reduce:animate-none dark:border-blue-400"
            />
        )}
        <p
            className={`text-sm font-semibold ${
                kind === "error" ? "text-vams-error" : "text-text-primary"
            }`}
        >
            {title}
        </p>
        {children && <p className="text-xs text-text-secondary">{children}</p>}
        {action}
    </div>
);

export default EmptyState;
