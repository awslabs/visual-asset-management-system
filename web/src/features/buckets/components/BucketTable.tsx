/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useMemo } from "react";
import type { ColumnDef } from "@tanstack/react-table";
import DataTable from "../../orchestration/components/DataTable";
import ContextMenu, { type ContextMenuItem } from "../../orchestration/components/ContextMenu";
import RowActionsButton from "../../orchestration/components/RowActionsButton";
import { rowActionsFor } from "../../orchestration/components/useReturnFocus";
import { CHIP_TEXT, COLUMN_TEXT, EMPTY_VALUE, PAGE_TEXT } from "../constants";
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
import { breakAnywhere, cellSecondary, chip, mono, rowActionsTrigger } from "./bucketStyles";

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
                <span
                    className={`${chip} max-w-[14rem] truncate`}
                    title={row.bucketKmsKeyArn ?? undefined}
                >
                    {CHIP_TEXT.kmsKey(keyId)}
                </span>
            )}
        </div>
    );
};

/**
 * The bucket registrations, in the kit's `DataTable` (the Executions table look): the location with its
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
                    <span className={`${mono} ${breakAnywhere}`}>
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
                cell: ({ row: { original: row } }) => {
                    if (isConfigurationRow(row)) {
                        return (
                            <span className={`${cellSecondary} block min-w-[8rem]`}>
                                {PAGE_TEXT.configurationRow}
                            </span>
                        );
                    }
                    const states = rowActionStates(row, enabledFeatures, routes);
                    if (states.length === 0) {
                        return <span className="text-text-secondary">{EMPTY_VALUE}</span>;
                    }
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
                },
            });
        }
        return definitions;
    }, [readOnly, enabledFeatures, routes, onAction]);

    return (
        <div data-testid="bucket-table">
            <DataTable
                columns={columns}
                rows={rows}
                ariaLabel={PAGE_TEXT.tableLabel}
                paginate={false}
                filtering={false}
                getRowId={(row) => row.bucketId}
                sortScopeNote={sortScopeNote}
            />
        </div>
    );
};

export default BucketTable;
