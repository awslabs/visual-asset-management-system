/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { PANEL_COPY, assetDisplayName } from "../../../transfers/copy";
import type { TransferItem } from "../../../transfers/types";
import GroupHeader from "./GroupHeader";
import { TRANSFER_WIDE_COLUMNS } from "./TransferRow";
import UploadRow from "./UploadRow";

/** Uploads to one target sit together; the target gets a header only when it has more than one. */
export function groupByTarget(items: TransferItem[]): TransferItem[][] {
    const groups = new Map<string, TransferItem[]>();
    for (const item of items) {
        const key = `${item.databaseId}/${item.assetId}`;
        groups.set(key, [...(groups.get(key) ?? []), item]);
    }
    return Array.from(groups.values());
}

/**
 * The list of uploads of the transfer queue, used by the top-bar panel (`compact`) and the Transfers
 * page (`wide`, with a column header from 1024 px up).
 */
const UploadsList: React.FC<{
    items: TransferItem[];
    variant?: "compact" | "wide";
    ariaLabel?: string;
}> = ({ items, variant = "compact", ariaLabel }) => (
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
        <ul className="m-0 p-0" aria-label={ariaLabel}>
            {groupByTarget(items).map((group) =>
                group.length === 1 ? (
                    <UploadRow key={group[0].id} item={group[0]} variant={variant} />
                ) : (
                    <li key={group[0].id} className="list-none">
                        <GroupHeader
                            title={assetDisplayName(group[0])}
                            count={PANEL_COPY.uploadCount(group.length)}
                        />
                        <ul className="m-0 p-0">
                            {group.map((item) => (
                                <UploadRow key={item.id} item={item} grouped variant={variant} />
                            ))}
                        </ul>
                    </li>
                )
            )}
        </ul>
    </>
);

export default UploadsList;
