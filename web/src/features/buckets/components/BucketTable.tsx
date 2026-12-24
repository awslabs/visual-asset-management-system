/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { ColumnDef } from "@tanstack/react-table";
import DataTable from "../../orchestration/components/DataTable";
import ContextMenu, { type ContextMenuItem } from "../../orchestration/components/ContextMenu";
import RowActionsButton from "../../orchestration/components/RowActionsButton";
import { rowActionsFor } from "../../orchestration/components/useReturnFocus";
import {
    BUCKET_CARD_FOUR_COLUMNS_FROM_PX,
    BUCKET_CARD_LAYOUT_BELOW_PX,
    BUCKET_COMPACT_TABLE_BELOW_PX,
    CHIP_TEXT,
    COLUMN_TEXT,
    EMPTY_VALUE,
    HISTORY_TEXT,
    PAGE_TEXT,
} from "../constants";
import {
    BucketActionId,
    BucketRegistration,
    historyStepText,
    historySteps,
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
 * The width the element is given, read with a ResizeObserver (the page's content narrows with the side
 * navigation, which the viewport width does not show); null until it is first measured.
 */
export const useContentWidth = <T extends HTMLElement>() => {
    const ref = useRef<T>(null);
    const [width, setWidth] = useState<number | null>(null);
    useEffect(() => {
        const element = ref.current;
        if (!element || typeof ResizeObserver === "undefined") return;
        const observer = new ResizeObserver((entries) => {
            const measured = entries[entries.length - 1]?.contentRect?.width;
            if (typeof measured === "number" && measured > 0) setWidth(measured);
        });
        observer.observe(element);
        return () => observer.disconnect();
    }, []);
    return { ref, width };
};

/**
 * How the list lays its rows out at a content width: cards, the table without its lower-priority
 * columns, or the whole table (also before the width is measured).
 */
export type BucketListLayout = "cards" | "compact" | "table";
export const bucketListLayout = (width: number | null): BucketListLayout =>
    width === null || width >= BUCKET_COMPACT_TABLE_BELOW_PX
        ? "table"
        : width < BUCKET_CARD_LAYOUT_BELOW_PX
        ? "cards"
        : "compact";

const slashSegments = (text: string): string[] => {
    const parts = text.split("/");
    const segments = parts.map((part, index) => (index < parts.length - 1 ? `${part}/` : part));
    return segments.filter((segment, index) => segment !== "" || index === 0);
};

/** The nearest ancestor laid out as a block (the line box a value wraps in). */
const blockOf = (element: HTMLElement): HTMLElement => {
    let block: HTMLElement | null = element;
    while (block && getComputedStyle(block).display.startsWith("inline"))
        block = block.parentElement;
    return block ?? element;
};

let measureContext: OffscreenCanvasRenderingContext2D | null | undefined;
/**
 * The width of `text` on one line in the font of `element` (an offscreen canvas, no layout); null where
 * the browser cannot tell, and every segment then keeps to its inline block.
 */
const textWidth = (text: string, element: HTMLElement): number | null => {
    if (measureContext === undefined) {
        try {
            measureContext =
                typeof OffscreenCanvas === "undefined"
                    ? null
                    : new OffscreenCanvas(1, 1).getContext("2d");
        } catch {
            measureContext = null;
        }
    }
    if (!measureContext) return null;
    measureContext.font = getComputedStyle(element).font;
    return measureContext.measureText(text).width;
};

/**
 * `text` that may break after each `/` (a `<wbr>`) and inside a `/`-segment only when the segment is
 * longer than the line. A segment that fits a line is an inline block no wider than the line, so when
 * it does not fit the rest of a line it moves to the next one whole: a folder name or a placeholder such
 * as `{assetId}` never breaks at a hyphen. A segment longer than the line (measured in its font against
 * the width of the block it wraps in, again when that width changes) flows as text from where the line
 * stands and breaks at a hyphen, else anywhere, so no short line is left before or after it.
 */
const SlashBreaks: React.FC<{ text: string }> = ({ text }) => {
    const ref = useRef<HTMLSpanElement>(null);
    const segments = slashSegments(text);
    const [long, setLong] = useState<boolean[]>([]);
    useLayoutEffect(() => {
        const holder = ref.current;
        if (!holder) return;
        const block = blockOf(holder);
        const measure = () => {
            const style = getComputedStyle(block);
            const line =
                block.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
            const next = segments.map((segment) => {
                const width = textWidth(segment, holder);
                return width !== null && line > 0 && width > line + 0.5;
            });
            setLong((previous) =>
                previous.length === next.length && previous.every((v, i) => v === next[i])
                    ? previous
                    : next
            );
        };
        measure();
        if (typeof ResizeObserver === "undefined") return;
        const observer = new ResizeObserver(measure);
        observer.observe(block);
        return () => observer.disconnect();
        // The segments follow `text`.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [text]);
    return (
        <span ref={ref}>
            {segments.map((segment, index) => (
                <React.Fragment key={index}>
                    {index > 0 && <wbr />}
                    <span
                        className={long[index] ? "inline" : "inline-block max-w-full"}
                        data-testid="bucket-path-segment"
                    >
                        {segment}
                    </span>
                </React.Fragment>
            ))}
        </span>
    );
};

/**
 * A layout or prefix value that may break only after a `/`, never inside a folder name or a
 * placeholder such as `{assetId}` that fits the line (a segment longer than the line still breaks
 * rather than widen it).
 */
export const PathValue: React.FC<{ value: string }> = ({ value }) => (
    <span className={`${mono} [overflow-wrap:break-word]`} data-testid="bucket-path-value">
        <SlashBreaks text={value} />
    </span>
);

/**
 * The row's history line (`historySteps`), or nothing when it records none. The line wraps between its
 * words; each date stays on one line with the word before it ("on 2026-12-24"), so a date never breaks
 * at its hyphens.
 */
const HistoryText: React.FC<{
    row: BucketRegistration;
    as?: "div" | "p" | "span";
    className?: string;
}> = ({ row, as: Element = "div", className = cellSecondary }) => {
    const steps = historySteps(row);
    if (steps.length === 0) return null;
    return (
        <Element className={className} data-testid="bucket-history">
            {steps.map((step, index) => (
                <React.Fragment key={index}>
                    {index > 0 && ", "}
                    {historyStepText(step, index)}{" "}
                    <span className="whitespace-nowrap" data-testid="bucket-history-date">
                        {`${HISTORY_TEXT.dateWord} ${step.day}`}
                    </span>
                </React.Fragment>
            ))}
        </Element>
    );
};

/**
 * The values of the columns a compact table leaves out (Source, Settings, History), under the row's
 * location, so a narrower table shows every value without scrolling sideways. With actions, a
 * configuration row says "Defined in the deployment configuration" here, in place of its source, and
 * its Actions cell stays narrow.
 */
const CompactDetail: React.FC<{ row: BucketRegistration; readOnly: boolean }> = ({
    row,
    readOnly,
}) => (
    <div className="mt-1.5 space-y-1" data-testid="bucket-compact-detail">
        <div className={cellSecondary}>
            {!readOnly && isConfigurationRow(row) ? PAGE_TEXT.configurationRow : sourceLabel(row)}
        </div>
        {(row.isDefault || row.isAccelerated || row.bucketKmsKeyArn) && <SettingsChips row={row} />}
        <HistoryText row={row} />
    </div>
);

/** The row's actions menu, or the configuration note, or nothing when the API allows no action. */
const RowActions: React.FC<{
    row: BucketRegistration;
    enabledFeatures: readonly string[];
    routes: RouteGate;
    onAction: (id: BucketActionId, bucket: BucketRegistration) => void;
}> = ({ row, enabledFeatures, routes, onAction }) => {
    if (isConfigurationRow(row)) {
        return (
            <span className={`${cellSecondary} block min-w-[8rem] max-w-[10rem]`}>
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

/**
 * What the table's actions cell needs beyond its row. The column definitions do not depend on it:
 * `DataTable` renders each cell function as a component, so new definitions remount every cell, and a
 * reload would take away the row's actions button that a closing dialog has just focused.
 */
const RowActionContext = React.createContext<{
    enabledFeatures: readonly string[];
    routes: RouteGate;
    onAction: (id: BucketActionId, bucket: BucketRegistration) => void;
} | null>(null);

/** The table's actions cell: the row's actions, from the context the table provides. */
const ActionsCell: React.FC<{ row: BucketRegistration }> = ({ row }) => {
    const context = React.useContext(RowActionContext);
    if (!context) return null;
    return (
        <RowActions
            row={row}
            enabledFeatures={context.enabledFeatures}
            routes={context.routes}
            onAction={context.onAction}
        />
    );
};

/**
 * One labelled value of a card. The label keeps to one line (shortened with an ellipsis, the whole
 * label as its title), so every value of a card row starts on the same line.
 */
const CardValue: React.FC<{ label: string; children: React.ReactNode }> = ({ label, children }) => (
    <div className="min-w-0">
        <dt
            title={label}
            className="truncate text-xs font-medium uppercase tracking-wide text-text-secondary"
        >
            {label}
        </dt>
        <dd className={`m-0 mt-0.5 text-sm text-text-primary ${breakAnywhere}`}>{children}</dd>
    </div>
);

/**
 * The duplicate note of a row: the location it is a second record of (the bucketId of the registration
 * it duplicates as title). The words wrap as text; the location breaks as a path value does.
 */
const DuplicateNote: React.FC<{ row: BucketRegistration }> = ({ row }) => {
    if (!row.duplicateOfBucketId) return null;
    const location = locationText(row);
    const text = PAGE_TEXT.duplicateOf(location);
    const at = text.lastIndexOf(location);
    return (
        <div
            className={`${cellSecondary} [overflow-wrap:break-word]`}
            data-testid="bucket-duplicate"
            title={row.duplicateOfBucketId}
        >
            {at >= 0 ? (
                <>
                    {text.slice(0, at)}
                    <SlashBreaks text={location} />
                    {text.slice(at + location.length)}
                </>
            ) : (
                <SlashBreaks text={text} />
            )}
        </div>
    );
};

/**
 * The registrations as cards, for a page too narrow for the table's columns (the Pipelines list
 * look): the status and actions on a row of their own, the location under them at the card's full
 * width, then Region, source, layout and fallback database, the settings chips and the history.
 */
const BucketCards: React.FC<Omit<BucketTableProps, "sortScopeNote"> & { width: number | null }> = ({
    rows,
    readOnly,
    enabledFeatures,
    routes,
    onAction,
    width,
}) => (
    <ul aria-label={PAGE_TEXT.cardListLabel} className="m-0 list-none space-y-2 p-0">
        {rows.map((row) => {
            const display = statusDisplay(statusOf(row));
            return (
                <li key={row.bucketId} className={`${card} space-y-3 px-4 py-3`}>
                    <div className="space-y-1.5">
                        {/* The status and the actions on a row of their own, so the location below
                            them takes the card's full width. */}
                        <div
                            className="flex min-h-[1.75rem] items-center justify-between gap-3"
                            data-testid="bucket-card-header"
                        >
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
                        <div className="min-w-0" data-testid="bucket-card-location">
                            {/* A name breaks only when it is longer than the line, at a hyphen first. */}
                            <div className={`font-medium text-text-primary ${breakAnywhere}`}>
                                {row.bucketName}
                            </div>
                            <div className="text-text-secondary">
                                <PathValue value={row.baseAssetsPrefix || "/"} />
                            </div>
                            <DuplicateNote row={row} />
                        </div>
                    </div>
                    <dl
                        className={`m-0 grid gap-x-4 gap-y-3 ${
                            (width ?? 0) >= BUCKET_CARD_FOUR_COLUMNS_FROM_PX
                                ? "grid-cols-4"
                                : "grid-cols-2"
                        }`}
                    >
                        <CardValue label={COLUMN_TEXT.region}>
                            {row.bucketRegion || EMPTY_VALUE}
                        </CardValue>
                        <CardValue label={COLUMN_TEXT.source}>{sourceLabel(row)}</CardValue>
                        <CardValue label={COLUMN_TEXT.layout}>
                            <PathValue value={row.assetLayout || EMPTY_VALUE} />
                        </CardValue>
                        <CardValue label={COLUMN_TEXT.fallbackDatabase()}>
                            {row.defaultSyncDatabaseId || EMPTY_VALUE}
                        </CardValue>
                    </dl>
                    {(row.isDefault || row.isAccelerated || row.bucketKmsKeyArn) && (
                        <SettingsChips row={row} />
                    )}
                    <HistoryText row={row} as="p" />
                    {!readOnly && isConfigurationRow(row) && (
                        <p className={cellSecondary}>{PAGE_TEXT.configurationRow}</p>
                    )}
                </li>
            );
        })}
    </ul>
);

/**
 * The bucket registrations, in the kit's `DataTable` (the Executions table look), without the Source,
 * Settings and History columns (their values in the Bucket cell) below `BUCKET_COMPACT_TABLE_BELOW_PX`
 * of content width, or as cards below `BUCKET_CARD_LAYOUT_BELOW_PX`: the location with its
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
    const { ref, width } = useContentWidth<HTMLDivElement>();
    const layout = bucketListLayout(width);
    const compact = layout === "compact";
    const columns = useMemo<ColumnDef<BucketRegistration, any>[]>(() => {
        // A compact table sizes every column but Bucket to its content, so the Bucket cell, which holds
        // the source, settings and history too, takes the rest of the width.
        const toContent = compact ? { meta: { cellClassName: "w-px" } } : {};
        const definitions: ColumnDef<BucketRegistration, any>[] = [
            {
                id: "bucket",
                header: COLUMN_TEXT.bucket,
                accessorFn: (row) => locationText(row).toLowerCase(),
                cell: ({ row: { original: row } }) => (
                    <div className={compact ? "min-w-[10rem]" : "min-w-[10rem] max-w-xs"}>
                        <div className={`font-medium text-text-primary ${breakAnywhere}`}>
                            {row.bucketName}
                        </div>
                        <div className="text-text-secondary">
                            <PathValue value={row.baseAssetsPrefix || "/"} />
                        </div>
                        <DuplicateNote row={row} />
                        {compact && <CompactDetail row={row} readOnly={readOnly} />}
                    </div>
                ),
            },
            {
                id: "region",
                ...toContent,
                header: COLUMN_TEXT.region,
                accessorFn: (row) => row.bucketRegion ?? "",
                cell: ({ row: { original: row } }) => (
                    <span className="whitespace-nowrap">{row.bucketRegion || EMPTY_VALUE}</span>
                ),
            },
            {
                id: "status",
                ...toContent,
                header: COLUMN_TEXT.status,
                accessorFn: (row) => statusDisplay(statusOf(row)).label,
                cell: ({ row: { original: row } }) => {
                    const display = statusDisplay(statusOf(row));
                    return <TonePill tone={display.tone} label={display.label} />;
                },
            },
            {
                id: "assetLayout",
                ...toContent,
                header: COLUMN_TEXT.layout,
                accessorFn: (row) => row.assetLayout ?? "",
                // One line in the whole table (the band leaves room for it); a compact table and a card
                // break it after `/`, so the Bucket cell keeps the width.
                cell: ({ row: { original: row } }) =>
                    compact ? (
                        <PathValue value={row.assetLayout || EMPTY_VALUE} />
                    ) : (
                        <span className={`${mono} whitespace-nowrap`}>
                            {row.assetLayout || EMPTY_VALUE}
                        </span>
                    ),
            },
            {
                id: "fallbackDatabase",
                ...toContent,
                header: COLUMN_TEXT.fallbackDatabase(),
                accessorFn: (row) => (row.defaultSyncDatabaseId ?? "").toLowerCase(),
                // In a compact table the value's own width up to 8rem, then it wraps.
                cell: ({ row: { original: row } }) => (
                    <span
                        className={
                            compact ? `block w-max max-w-[8rem] ${breakAnywhere}` : breakAnywhere
                        }
                    >
                        {row.defaultSyncDatabaseId || EMPTY_VALUE}
                    </span>
                ),
            },
        ];
        if (!compact) {
            // The lower-priority columns; a compact table shows their values in the Bucket cell.
            definitions.splice(2, 0, {
                id: "source",
                header: COLUMN_TEXT.source,
                accessorFn: (row) => sourceLabel(row),
                cell: ({ row: { original: row } }) => sourceLabel(row),
            });
            definitions.push(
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
                    cell: ({ row: { original: row } }) =>
                        historySteps(row).length > 0 ? (
                            <HistoryText
                                row={row}
                                as="span"
                                className={`${cellSecondary} block min-w-[9rem]`}
                            />
                        ) : (
                            <span className={`${cellSecondary} block min-w-[9rem]`}>
                                {EMPTY_VALUE}
                            </span>
                        ),
                }
            );
        }
        if (!readOnly) {
            definitions.push({
                id: "actions",
                ...toContent,
                header: COLUMN_TEXT.actions,
                enableSorting: false,
                // A compact table says a configuration row's note in its Bucket cell.
                cell: ({ row: { original: row } }) =>
                    compact && isConfigurationRow(row) ? (
                        <span className="text-text-secondary">{EMPTY_VALUE}</span>
                    ) : (
                        <ActionsCell row={row} />
                    ),
            });
        }
        return definitions;
    }, [readOnly, compact]);

    const actionContext = useMemo(
        () => ({ enabledFeatures, routes, onAction }),
        [enabledFeatures, routes, onAction]
    );
    return (
        <RowActionContext.Provider value={actionContext}>
            <div ref={ref} data-testid="bucket-table" data-layout={layout}>
                {layout === "cards" ? (
                    <BucketCards
                        rows={rows}
                        readOnly={readOnly}
                        enabledFeatures={enabledFeatures}
                        routes={routes}
                        onAction={onAction}
                        width={width}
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
        </RowActionContext.Provider>
    );
};

export default BucketTable;
