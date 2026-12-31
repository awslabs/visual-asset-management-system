/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { PANEL_COPY } from "../../../transfers/copy";
import type { DownloadItem } from "../../../transfers/downloads";
import DownloadRow from "./DownloadRow";
import { TRANSFER_WIDE_COLUMNS } from "./TransferRow";

/**
 * The downloads of the queue (#2938): in the top-bar panel below the uploads (`compact`), and on the
 * Transfers page's Downloads segment (`wide`, with a column header from 1024 px up).
 */
const DownloadsList: React.FC<{
    items: DownloadItem[];
    variant?: "compact" | "wide";
    ariaLabel?: string;
    /** A rule above the list, when another list sits over it. */
    separated?: boolean;
}> = ({ items, variant = "compact", ariaLabel, separated = false }) => (
    <>
        {variant === "wide" && (
            <div
                aria-hidden="true"
                data-testid="transfer-columns"
                className={`hidden px-4 py-2 border-b border-border-default orch-outline text-xs font-bold uppercase tracking-wide text-text-secondary ${TRANSFER_WIDE_COLUMNS}`}
            >
                <span>{PANEL_COPY.columns.name}</span>
                <span>{PANEL_COPY.columns.status}</span>
                <span>{PANEL_COPY.columns.progress}</span>
                <span>{PANEL_COPY.columns.size}</span>
                <span className="justify-self-end">{PANEL_COPY.columns.actions}</span>
            </div>
        )}
        <ul
            className={`m-0 p-0 orch-outline ${separated ? "border-t border-border-default" : ""}`}
            aria-label={ariaLabel}
        >
            {items.map((item) => (
                <DownloadRow key={item.id} item={item} variant={variant} />
            ))}
        </ul>
    </>
);

export default DownloadsList;
