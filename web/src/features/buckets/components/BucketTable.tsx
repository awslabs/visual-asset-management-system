/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useEffect, useMemo, useRef, useState } from "react";
import type { ColumnDef } from "@tanstack/react-table";
import DataTable from "../../orchestration/components/DataTable";
import ContextMenu, { type ContextMenuItem } from "../../orchestration/components/ContextMenu";
import RowActionsButton from "../../orchestration/components/RowActionsButton";
import { rowActionsFor } from "../../orchestration/components/useReturnFocus";
import {
    BUCKET_CARD_LAYOUT_BELOW_PX,
    CHIP_TEXT,
    COLUMN_TEXT,
    EMPTY_VALUE,
    PAGE_TEXT,
} from "../constants";
import {
    BucketActionId,
    BucketRegistration,
    historyLine,
    isConfigurationRow,
    kmsKeyId,
    locationText,
    RouteGate,
    rowActionStates,
    sourceLabel,
    statusDisplay,
    statusOf,
} from "../bucketRegistrations";
import { TonePill } from "./BucketParts";
import { breakAnywhere, card, cellSecondary, chip, mono, rowActionsTrigger } from "./bucketStyles";

export interface BucketTableProps {
    rows: BucketRegistration[];
    /** Without the RUNTIMEBUCKETS switch the table has no Actions column. */
    readOnly: boolean;
    enabledFeatures: readonly string[];
    routes: RouteGate;
    onAction: (id: BucketActionId, bucket: BucketRegistration) => void;
    /** Shown while a column sort is applied and more rows remain on the server. */
    sortScopeNote?: string;
}

/** A row's settings as chips: VAMS default, Accelerated, the KMS key id (the full ARN as its title). */
const SettingsChips: React.FC<{ row: BucketRegistration }> = ({ row }) => {
    const keyId = kmsKeyId(row.bucketKmsKeyArn);
    if (!row.isDefault && !row.isAccelerated && !keyId) {
        return <span className="text-text-secondary">{EMPTY_VALUE}</span>;
    }
    return (
        <div className="flex flex-wrap gap-1">
            {row.isDefault && <span className={chip}>{CHIP_TEXT.vamsDefault}</span>}
            {row.isAccelerated && <span className={chip}>{CHIP_TEXT.accelerated}</span>}
            {keyId && (
                <span className={chip} title={row.bucketKmsKeyArn ?? undefined}>
                    <span className="max-w-[9rem] truncate">{CHIP_TEXT.kmsKey(keyId)}</span>
                </span>
            )}
        </div>
    );
};

/**
 * Whether the element is narrower than `belowPx`: the width it is given, read with a ResizeObserver
 * (the page's content narrows with the side navigation, which the viewport width does not show).
 */
export const useNarrowerThan = <T extends HTMLElement>(belowPx: number) => {
    const ref = useRef<T>(null);
    const [narrow, setNarrow] = useState(false);
    useEffect(() => {
        const element = ref.current;
        if (!element || typeof ResizeObserver === "undefined") return;
        const observer = new ResizeObserver((entries) => {
            const width = entries[entries.length - 1]?.contentRect?.width;
            if (typeof width === "number" && width > 0) setNarrow(width < belowPx);
        });
        observer.observe(element);
        return () => observer.disconnect();
    }, [belowPx]);
    return { ref, narrow };
};

/** The row's actions menu, or the configuration note, or nothing when the API allows no action. */
const RowActions: React.FC<{
    row: BucketRegistration;
    enabledFeatures: readonly string[];
    routes: RouteGate;
    onAction: (id: BucketActionId, bucket: BucketRegistration) => void;
}> = ({ row, enabledFeatures, routes, onAction }) => {
    if (isConfigurationRow(row)) {
        return (
            <span className={`${cellSecondary} block min-w-[8rem]`}>
                {PAGE_TEXT.configurationRow}
            </span>
        );
    }
    const states = rowActionStates(row, enabledFeatures, routes);
    if (states.length === 0) return <span className="text-text-secondary">{EMPTY_VALUE}</span>;
    const items: ContextMenuItem[] = states.map(({ action, disabledReason }) => ({
        label: action.label,
        onSelect: () => onAction(action.id, row),
        disabled: !!disabledReason,
        disabledReason,
        danger: action.danger,
    }));
    return (
        <ContextMenu
            items={items}
            trigger={
                <RowActionsButton
                    {...rowActionsFor(row.bucketId)}
                    orientation="horizontal"
                    aria-label={PAGE_TEXT.actionsFor(locationText(row))}
                    className={rowActionsTrigger}
                />
            }
        />
    );
};

/** One labelled value of a card. */
const CardValue: React.FC<{ label: string; children: React.ReactNode }> = ({ label, children }) => (
    <div className="min-w-0">
        <dt className="text-xs font-medium uppercase tracking-wide text-text-secondary">{label}</dt>
        <dd className={`m-0 mt-0.5 text-sm text-text-primary ${breakAnywhere}`}>{children}</dd>
    </div>
);

/**
 * The registrations as cards, for a page too narrow for the table's columns (the Pipelines list
 * look): the location, status and actions on top, then Region, source, layout and fallback
 * database, the settings chips and the history.
 */
const BucketCards: React.FC<Omit<BucketTableProps, "sortScopeNote">> = ({
    rows,
    readOnly,
    enabledFeatures,
    routes,
    onAction,
}) => (
    <ul aria-label={PAGE_TEXT.cardListLabel} className="m-0 list-none space-y-2 p-0">
        {rows.map((row) => {
            const display = statusDisplay(statusOf(row));
            const history = historyLine(row);
            return (
                <li key={row.bucketId} className={`${card} space-y-3 px-4 py-3`}>
                    <div className="flex items-start justify-between gap-3">
                        <div className="min-w-0">
                            <div className={`font-medium text-text-primary ${breakAnywhere}`}>
                                {row.bucketName}
                            </div>
                            <div className={`${mono} text-text-secondary ${breakAnywhere}`}>
                                {row.baseAssetsPrefix || "/"}
                            </div>
                            {row.duplicateOfBucketId && (
                                <div
                                    className={`${cellSecondary} ${breakAnywhere}`}
                                    data-testid="bucket-duplicate"
                                >
                                    {PAGE_TEXT.duplicateOf(row.duplicateOfBucketId)}
                                </div>
                            )}
                        </div>
                        <div className="flex shrink-0 items-center gap-2">
                            <TonePill tone={display.tone} label={display.label} />
                            {!readOnly && !isConfigurationRow(row) && (
                                <RowActions
                                    row={row}
                                    enabledFeatures={enabledFeatures}
                                    routes={routes}
                                    onAction={onAction}
                                />
                            )}
                        </div>
                    </div>
                    <dl className="m-0 grid grid-cols-2 gap-3 sm:grid-cols-4">
                        <CardValue label={COLUMN_TEXT.region}>
                            {row.bucketRegion || EMPTY_VALUE}
                        </CardValue>
                        <CardValue label={COLUMN_TEXT.source}>{sourceLabel(row)}</CardValue>
                        <CardValue label={COLUMN_TEXT.layout}>
                            <span className={mono}>{row.assetLayout || EMPTY_VALUE}</span>
                        </CardValue>
                        <CardValue label={COLUMN_TEXT.fallbackDatabase()}>
                            {row.defaultSyncDatabaseId || EMPTY_VALUE}
                        </CardValue>
                    </dl>
                    {(row.isDefault || row.isAccelerated || row.bucketKmsKeyArn) && (
                        <SettingsChips row={row} />
                    )}
                    {history && <p className={cellSecondary}>{history}</p>}
                    {!readOnly && isConfigurationRow(row) && (
                        <p className={cellSecondary}>{PAGE_TEXT.configurationRow}</p>
                    )}
                </li>
            );
        })}
    </ul>
);

/**
 * The bucket registrations, in the kit's `DataTable` (the Executions table look), or as cards when
 * the page is narrower than `BUCKET_CARD_LAYOUT_BELOW_PX`: the location with its
 * prefix and duplicate note, Region, source, status pill, layout, fallback database, settings chips,
 * history and the row's actions menu. A row's menu lists only the actions the API's per-row
 * `permissions` allow, each greyed with the route listing's or the row state's reason.
 */
const BucketTable: React.FC<BucketTableProps> = ({
    rows,
    readOnly,
    enabledFeatures,
    routes,
    onAction,
    sortScopeNote,
}) => {
    const columns = useMemo<ColumnDef<BucketRegistration, any>[]>(() => {
        const definitions: ColumnDef<BucketRegistration, any>[] = [
            {
                id: "bucket",
                header: COLUMN_TEXT.bucket,
                accessorFn: (row) => locationText(row).toLowerCase(),
                cell: ({ row: { original: row } }) => (
                    <div className="min-w-[10rem] max-w-xs">
                        <div className={`font-medium text-text-primary ${breakAnywhere}`}>
                            {row.bucketName}
                        </div>
                        <div className={`${mono} text-text-secondary ${breakAnywhere}`}>
                            {row.baseAssetsPrefix || "/"}
                        </div>
                        {row.duplicateOfBucketId && (
                            <div
                                className={`${cellSecondary} ${breakAnywhere}`}
                                data-testid="bucket-duplicate"
                            >
                                {PAGE_TEXT.duplicateOf(row.duplicateOfBucketId)}
                            </div>
                        )}
                    </div>
                ),
            },
            {
                id: "region",
                header: COLUMN_TEXT.region,
                accessorFn: (row) => row.bucketRegion ?? "",
                cell: ({ row: { original: row } }) => (
                    <span className="whitespace-nowrap">{row.bucketRegion || EMPTY_VALUE}</span>
                ),
            },
            {
                id: "source",
                header: COLUMN_TEXT.source,
                accessorFn: (row) => sourceLabel(row),
                cell: ({ row: { original: row } }) => sourceLabel(row),
            },
            {
                id: "status",
                header: COLUMN_TEXT.status,
                accessorFn: (row) => statusDisplay(statusOf(row)).label,
                cell: ({ row: { original: row } }) => {
                    const display = statusDisplay(statusOf(row));
                    return <TonePill tone={display.tone} label={display.label} />;
                },
            },
            {
                id: "assetLayout",
                header: COLUMN_TEXT.layout,
                accessorFn: (row) => row.assetLayout ?? "",
                cell: ({ row: { original: row } }) => (
                    <span className={`${mono} whitespace-nowrap`}>
                        {row.assetLayout || EMPTY_VALUE}
                    </span>
                ),
            },
            {
                id: "fallbackDatabase",
                header: COLUMN_TEXT.fallbackDatabase(),
                accessorFn: (row) => (row.defaultSyncDatabaseId ?? "").toLowerCase(),
                cell: ({ row: { original: row } }) => (
                    <span className={breakAnywhere}>
                        {row.defaultSyncDatabaseId || EMPTY_VALUE}
                    </span>
                ),
            },
            {
                id: "settings",
                header: COLUMN_TEXT.settings,
                enableSorting: false,
                cell: ({ row: { original: row } }) => <SettingsChips row={row} />,
            },
            {
                id: "history",
                header: COLUMN_TEXT.history,
                enableSorting: false,
                cell: ({ row: { original: row } }) => (
                    <span className={`${cellSecondary} block min-w-[9rem]`}>
                        {historyLine(row) || EMPTY_VALUE}
                    </span>
                ),
            },
        ];
        if (!readOnly) {
            definitions.push({
                id: "actions",
                header: COLUMN_TEXT.actions,
                enableSorting: false,
                cell: ({ row: { original: row } }) => (
                    <RowActions
                        row={row}
                        enabledFeatures={enabledFeatures}
                        routes={routes}
                        onAction={onAction}
                    />
                ),
            });
        }
        return definitions;
    }, [readOnly, enabledFeatures, routes, onAction]);

    const { ref, narrow } = useNarrowerThan<HTMLDivElement>(BUCKET_CARD_LAYOUT_BELOW_PX);
    return (
        <div ref={ref} data-testid="bucket-table" data-layout={narrow ? "cards" : "table"}>
            {narrow ? (
                <BucketCards
                    rows={rows}
                    readOnly={readOnly}
                    enabledFeatures={enabledFeatures}
                    routes={routes}
                    onAction={onAction}
                />
            ) : (
                <DataTable
                    columns={columns}
                    rows={rows}
                    ariaLabel={PAGE_TEXT.tableLabel}
                    paginate={false}
                    filtering={false}
                    getRowId={(row) => row.bucketId}
                    sortScopeNote={sortScopeNote}
                />
            )}
        </div>
    );
};

export default BucketTable;
