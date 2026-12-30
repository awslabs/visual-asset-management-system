/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";

export interface UploadCallout {
    id: string;
    kind: "error" | "warning" | "info";
    title?: string;
    body: React.ReactNode;
    /** A text action on the right, for example "Show errors". */
    action?: { label: string; onClick: () => void };
}

const TONE: Record<UploadCallout["kind"], string> = {
    error: "border-vams-error",
    warning: "border-vams-warning",
    info: "border-border-default",
};
const MARK: Record<UploadCallout["kind"], string> = { error: "✕", warning: "!", info: "i" };

/**
 * The one place an upload step's warnings, refusals and notes are stated (#1528, owner UAT 2026-12-30). It
 * renders nothing when there are none. Errors come first. Each row names its kind with a mark and text, not
 * colour alone.
 */
const UploadCallouts: React.FC<{ items: UploadCallout[] }> = ({ items }) => {
    if (items.length === 0) return null;
    const order = { error: 0, warning: 1, info: 2 } as const;
    const sorted = [...items].sort((a, b) => order[a.kind] - order[b.kind]);
    return (
        <div className="orchestration-root">
            <ul
                className="m-0 flex list-none flex-col gap-2 p-0"
                data-testid="upload-callouts"
                aria-label="Notices"
            >
                {sorted.map((item) => (
                    <li
                        key={item.id}
                        data-kind={item.kind}
                        className={`orch-outline flex flex-wrap items-start gap-3 rounded-lg border bg-surface-container px-4 py-2 ${
                            TONE[item.kind]
                        }`}
                    >
                        <span
                            aria-hidden="true"
                            className="orch-outline mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full border border-border-default text-xs font-bold text-text-primary"
                        >
                            {MARK[item.kind]}
                        </span>
                        <div className="min-w-0 flex-1 text-sm text-text-primary">
                            {item.title && <span className="font-semibold">{item.title} </span>}
                            {item.body}
                        </div>
                        {item.action && (
                            <button
                                type="button"
                                className="orch-outline rounded-md bg-transparent px-2 py-1 text-sm font-semibold text-vams-info hover:underline"
                                onClick={item.action.onClick}
                            >
                                {item.action.label}
                            </button>
                        )}
                    </li>
                ))}
            </ul>
        </div>
    );
};

export default UploadCallouts;
