/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import Checkbox from "@cloudscape-design/components/checkbox";
import FormField from "@cloudscape-design/components/form-field";
import Input from "@cloudscape-design/components/input";
import Multiselect from "@cloudscape-design/components/multiselect";
import Select from "@cloudscape-design/components/select";
import SpaceBetween from "@cloudscape-design/components/space-between";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import Synonyms from "../../synonyms";
import { routeDisabledReason } from "../../features/orchestration/permissions/routeDisabledReason";
import { useAllowedRoutes } from "../../features/orchestration/permissions/useAllowedRoutes";
import {
    getDataCatalogQueryResults,
    type DataCatalogResultsPage,
    type DataCatalogSchemaTable,
} from "./api/assetDataCatalogAPIService";
import {
    BUCKET_ROW_CEILING,
    BUCKETS_OVER_LIMIT_WARNING,
    buildExtentRequest,
    extentWindow,
    bucketLabel,
    bucketTooFine,
    guessIntegerUnit,
    requestedWidthMs,
    widthChoicesMs,
    buildTimeSeriesRequest,
    chooseBucketMs,
    type BucketAggregate,
    type IntegerTimeUnit,
    type TimeAxis,
    type SeriesLayout,
} from "./bucketAdapter";
import {
    ASSET_QUERY_DENIED_MESSAGE,
    DATABASE_QUERY_DENIED_MESSAGE,
    DATA_CATALOG_API_ROUTES,
} from "./constants";
import type { DataCatalogScope } from "./DataCatalogPanel";
import TimeSeriesPlot, { type PlotHandle } from "./TimeSeriesPlot";
import type { PlayheadClock } from "../../visualizerPlugin/core/playheadClock";
import { usePlayhead } from "../../visualizerPlugin/core/playheadContext";
import {
    defaultTimeAxisColumn,
    groupColumns,
    isTimestampColumn,
    NO_TIME_COLUMN_TEXT,
    timeAxisColumns,
    valueColumns,
} from "./timeSeriesColumns";
import {
    MAX_VISIBLE_SERIES,
    buildSeriesModel,
    defaultVisible,
    formatValue,
    plotSvg,
    plottedCsv,
    summaryText,
    type SeriesModel,
} from "./timeSeriesModel";
import {
    deleteView,
    linkWithState,
    readSavedViews,
    saveView,
    type SavedView,
    type TimeSeriesViewState,
} from "./timeSeriesState";
import { useDataCatalogQuery } from "./useDataCatalogQuery";

const MAX_PAGES = 11;
const PAGE_SIZE = 1000;
const MAX_VALUE_COLUMNS = 4;
const ZOOM_DEBOUNCE_MS = 400;
const MIN_VIEW_MS = 1000;
const ZOOM_NOTICE_AFTER = 5;
const TABLE_ROWS_SHOWN = 200;
const CACHE_LIMIT = 20;

const RANGES = [
    { id: "1h", label: "Last hour", ms: 3_600_000 },
    { id: "24h", label: "Last 24 hours", ms: 86_400_000 },
    { id: "7d", label: "Last 7 days", ms: 7 * 86_400_000 },
    { id: "30d", label: "Last 30 days", ms: 30 * 86_400_000 },
    // Recordings are often older than a month: this range asks the table for its first and last time.
    { id: "data", label: "All the data", ms: 0 },
];

const opt = (value: string, label: string) => ({ value, label });

const INTEGER_UNIT_LABELS: Record<IntegerTimeUnit, string> = {
    ns: "Nanoseconds since 1970",
    us: "Microseconds since 1970",
    ms: "Milliseconds since 1970",
    s: "Seconds since 1970",
};

type Raw = { columns: { name: string; type: string }[]; rows: unknown[][] };

async function readPages(queryId: string, signal: AbortSignal): Promise<Raw | undefined> {
    let columns: { name: string; type: string }[] = [];
    let rows: unknown[][] = [];
    let token: string | undefined;
    for (let page = 0; page < MAX_PAGES; page++) {
        const [ok, result] = await getDataCatalogQueryResults(
            queryId,
            { startingToken: token, pageSize: PAGE_SIZE },
            { signal }
        );
        if (signal.aborted || !ok) return undefined;
        const body = result as DataCatalogResultsPage;
        columns = body.columns;
        rows = rows.concat(body.rows);
        if (!body.NextToken) break;
        token = body.NextToken;
    }
    return { columns, rows };
}

function download(blob: Blob, name: string): void {
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = name;
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 0);
}

export interface TimeSeriesViewProps {
    scope: DataCatalogScope;
    table: DataCatalogSchemaTable;
    /** Adds a condition to the request just before it starts (the database page's asset filter). */
    transformRequest?: (
        request: import("./dslTypes").DataCatalogQueryRequest
    ) => import("./dslTypes").DataCatalogQueryRequest;
    /** A state from a link: the view opens filled in; Plot still has to be selected. */
    initial?: TimeSeriesViewState;
    /** Names of the assets of a database query's lines; an id without a name shows as the id. */
    assetNames?: Record<string, { name?: string }>;
    requestAssetNames?: (assetIds: string[]) => void;
    /**
     * The page's shared playhead (#3274). Defaults to the clock of an enclosing PlayheadProvider;
     * pass null to opt out. With no clock the view is unchanged.
     */
    clock?: PlayheadClock | null;
}

/**
 * The time-series view of one table: server-side buckets (min, max and average per bucket), one
 * line per group, zoom that asks for finer buckets, a legend, a tooltip, exports and a data table
 * as the text alternative. Every number comes from the query routes; nothing is derived here.
 */
export default function TimeSeriesView({
    scope,
    table,
    transformRequest,
    initial,
    assetNames,
    requestAssetNames,
    clock: clockProp,
}: TimeSeriesViewProps): JSX.Element {
    const contextClock = usePlayhead();
    const clock = clockProp === undefined ? contextClock : clockProp;
    const assetId = scope.kind === "asset" ? scope.assetId : undefined;
    const queryScope = { databaseId: scope.databaseId, assetId };
    const { loading, failed, can, userId } = useAllowedRoutes(queryScope);
    const { state, start, cancel, retry } = useDataCatalogQuery(queryScope, {
        recordHistory: false,
    });
    // The first and last time of the table, for the "All the data" range.
    const extent = useDataCatalogQuery(queryScope, { recordHistory: false });
    const extentFor = useRef<string | undefined>(undefined);
    // Set while Plot waits for the extent: only then does a finished extent query start a plot.
    const extentPending = useRef(false);

    const timeChoices = useMemo(() => timeAxisColumns(table), [table]);
    // A link or a saved view is applied only where the table still has what it names.
    const seed = useMemo(
        () => seedFrom(initial, table, scope.kind === "database"),
        [initial, table, scope.kind]
    );
    const [timePath, setTimePath] = useState(() => seed.time ?? defaultTimeAxisColumn(timeChoices));
    const valueChoices = useMemo(() => valueColumns(table, timePath), [table, timePath]);
    const groupChoices = useMemo(
        () => groupColumns(table, scope.kind === "database"),
        [table, scope.kind]
    );
    const [valuePaths, setValuePaths] = useState<string[]>(
        () =>
            seed.values ??
            valueColumns(table, defaultTimeAxisColumn(timeChoices))
                .slice(0, 1)
                .map((c) => c.path)
    );
    const [groupPath, setGroupPath] = useState(seed.group ?? "");
    const [band, setBand] = useState(seed.band ?? true);
    const [rangeId, setRangeId] = useState<string>(seed.range ?? "24h");
    const [bucketChoice, setBucketChoice] = useState(seed.bucket ?? "auto");
    // The window of a link is used for the first Plot only.
    const linkWindow = useRef(seed.window);
    const [fromLink, setFromLink] = useState(Boolean(initial));
    const [saved, setSaved] = useState<SavedView[]>(() => readSavedViews(userId));
    const [saveName, setSaveName] = useState("");
    const [shareMessage, setShareMessage] = useState<string | undefined>();
    const [shareLink, setShareLink] = useState<string | undefined>();
    // How an integer time column counts: from a link, else a guess from its name; the user can change it.
    const [integerUnit, setIntegerUnit] = useState<IntegerTimeUnit>(
        () => seed.timeUnit ?? guessIntegerUnit(seed.time ?? defaultTimeAxisColumn(timeChoices))
    );
    const [view, setView] = useState<{ from: number; to: number } | null>(null);
    const [rawModel, setModel] = useState<SeriesModel | undefined>();
    // Lines of an asset overlay carry the asset's name; keys stay the ids.
    const model = useMemo(
        () =>
            rawModel
                ? relabel(rawModel, groupPath === "asset_id" ? assetNames : undefined)
                : rawModel,
        [rawModel, groupPath, assetNames]
    );
    useEffect(() => {
        if (!rawModel || groupPath !== "asset_id" || !requestAssetNames) return;
        const ids = rawModel.series.map((s) => s.group).filter((g): g is string => Boolean(g));
        if (ids.length > 0) requestAssetNames(ids);
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [rawModel, groupPath]);
    useEffect(() => setSaved(readSavedViews(userId)), [userId]);
    const [visible, setVisible] = useState<string[]>([]);
    const [truncated, setTruncated] = useState(false);
    const [reading, setReading] = useState(false);
    const [readError, setReadError] = useState<string | undefined>();
    const [zoomQueries, setZoomQueries] = useState(0);
    const [showTable, setShowTable] = useState(false);
    const [announce, setAnnounce] = useState("");
    // Plot hides the last plot query's error until the next plot query starts (an "All the data"
    // Plot reads the extent first, so the old message would otherwise stay up meanwhile).
    const [plotErrorHidden, setPlotErrorHidden] = useState(false);
    useEffect(() => {
        if (state.phase === "starting") setPlotErrorHidden(false);
    }, [state.phase]);

    const plot = useRef<PlotHandle>(null);
    const base = useRef<{ from: number; to: number } | null>(null);
    const pending = useRef<{
        layout: SeriesLayout;
        bucketSeconds: number;
        signature: string;
    } | null>(null);
    const cache = useRef(new Map<string, Raw>());
    const readFor = useRef<string | undefined>(undefined);
    const controller = useRef<AbortController | null>(null);
    const debounce = useRef<ReturnType<typeof setTimeout>>();

    useEffect(
        () => () => {
            controller.current?.abort();
            clearTimeout(debounce.current);
        },
        []
    );

    // A new table starts from its own defaults (the first run keeps what a link set).
    const firstTable = useRef(true);
    useEffect(() => {
        if (firstTable.current) {
            firstTable.current = false;
            return;
        }
        const t = defaultTimeAxisColumn(timeAxisColumns(table));
        setTimePath(t);
        setValuePaths(
            valueColumns(table, t)
                .slice(0, 1)
                .map((c) => c.path)
        );
        setGroupPath("");
        setModel(undefined);
        setView(null);
    }, [table]);

    const timeColumn = timeChoices.find((c) => c.path === timePath);
    const axis: TimeAxis = isTimestampColumn(timeColumn)
        ? { kind: "timestamp" }
        : { kind: "integer", unit: integerUnit };
    const aggregates = useMemo<BucketAggregate[]>(
        () => (band ? ["avg", "min", "max"] : ["avg"]),
        [band]
    );

    const permissionReason = routeDisabledReason(
        loading,
        failed,
        can(
            "POST",
            scope.kind === "asset"
                ? DATA_CATALOG_API_ROUTES.assetQueries
                : DATA_CATALOG_API_ROUTES.databaseQueries
        ),
        scope.kind === "asset" ? ASSET_QUERY_DENIED_MESSAGE : DATABASE_QUERY_DENIED_MESSAGE
    );
    const active =
        state.phase === "starting" ||
        state.phase === "running" ||
        extent.state.phase === "starting" ||
        extent.state.phase === "running";

    /** The real bucket width in milliseconds for a range (a timestamp column rounds up to a unit). */
    const chosenBucket = useCallback(
        (range: { from: number; to: number }) => {
            const lines = Math.max(1, valuePaths.length) * (groupPath ? MAX_VISIBLE_SERIES : 1);
            const wanted =
                bucketChoice === "auto"
                    ? chooseBucketMs(range.to - range.from, lines, axis)
                    : Number(bucketChoice);
            return requestedWidthMs({ axis, widthMs: wanted });
        },
        // eslint-disable-next-line react-hooks/exhaustive-deps
        [bucketChoice, valuePaths.length, groupPath, axis.kind, integerUnit]
    );

    const run = useCallback(
        (range: { from: number; to: number }) => {
            if (!timeColumn || valuePaths.length === 0) return;
            const widthMs = chosenBucket(range);
            const { request, layout } = buildTimeSeriesRequest({
                table: table.table,
                timeRef: timeColumn.ref,
                axis,
                values: valuePaths.map((path) => ({ ref: { column: path }, path })),
                aggregates,
                groupRef: groupPath ? { column: groupPath } : undefined,
                fromMs: range.from,
                toMs: range.to,
                widthMs,
            });
            const final = transformRequest ? transformRequest(request) : request;
            const signature = JSON.stringify(final, (_, v) =>
                typeof v === "bigint" ? v.toString() : v
            );
            pending.current = { layout, bucketSeconds: widthMs / 1000, signature };
            setReadError(undefined);
            const cached = cache.current.get(signature);
            if (cached) {
                readFor.current = signature;
                const next = buildSeriesModel(cached, layout, widthMs / 1000);
                setModel(next);
                if (next) setVisible((current) => keepOrDefault(current, next));
                return;
            }
            start(final);
        },
        // eslint-disable-next-line react-hooks/exhaustive-deps
        [
            timeColumn,
            valuePaths,
            aggregates,
            groupPath,
            table.table,
            chosenBucket,
            transformRequest,
            axis.kind,
            integerUnit,
        ]
    );

    // A finished query: read its rows once and build the lines.
    useEffect(() => {
        if (state.phase !== "succeeded" || !state.queryId || !pending.current) return;
        const want = pending.current;
        if (readFor.current === `${state.queryId}:${want.signature}`) return;
        readFor.current = `${state.queryId}:${want.signature}`;
        controller.current?.abort();
        const own = new AbortController();
        controller.current = own;
        setReading(true);
        void readPages(state.queryId, own.signal).then((raw) => {
            if (own.signal.aborted) return;
            setReading(false);
            if (!raw) {
                setReadError("The buckets could not be read. Run the plot again.");
                return;
            }
            if (cache.current.size >= CACHE_LIMIT) {
                const oldest = cache.current.keys().next().value;
                if (oldest !== undefined) cache.current.delete(oldest);
            }
            cache.current.set(want.signature, raw);
            const next = buildSeriesModel(raw, want.layout, want.bucketSeconds);
            if (!next) {
                setReadError("The result does not hold the time buckets that were asked for.");
                return;
            }
            setTruncated(
                state.warnings.includes("truncated:rows") ||
                    state.warnings.includes(BUCKETS_OVER_LIMIT_WARNING)
            );
            setModel(next);
            setVisible((current) => keepOrDefault(current, next));
            setAnnounce(
                `Plot updated: ${next.series.length} ${
                    next.series.length === 1 ? "line" : "lines"
                }, ${next.bucketCount} buckets.`
            );
        });
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [state.phase, state.queryId]);

    const plotNow = () => {
        setPlotErrorHidden(true);
        setZoomQueries(0);
        setModel(undefined);
        setFromLink(false);
        // A link's window is used once, whatever its range; it asks the table for nothing.
        const fromLinkWindow = linkWindow.current;
        linkWindow.current = undefined;
        if (!fromLinkWindow && rangeId === "data") {
            if (!timeColumn) return;
            setReadError(undefined);
            const request = buildExtentRequest(table.table, timeColumn.ref);
            extentPending.current = true;
            extent.start(transformRequest ? transformRequest(request) : request);
            return;
        }
        const to = Date.now();
        const from = to - (RANGES.find((r) => r.id === rangeId)?.ms ?? 86_400_000);
        base.current = fromLinkWindow ?? { from, to };
        setView(base.current);
        run(base.current);
    };

    const currentState = (): TimeSeriesViewState => ({
        v: 1,
        table: table.table,
        time: timePath,
        values: valuePaths,
        group: groupPath,
        band,
        range: rangeId as TimeSeriesViewState["range"],
        bucket: bucketChoice,
        ...(isTimestampColumn(timeColumn) ? {} : { timeUnit: integerUnit }),
        ...(view ? { window: view } : {}),
    });

    const copyLink = async () => {
        const link = linkWithState(window.location.href, currentState());
        setShareLink(undefined);
        try {
            await navigator.clipboard.writeText(link);
            setShareMessage("Link copied. It opens this view; whoever opens it selects Plot.");
        } catch {
            setShareMessage("Copy the link below.");
            setShareLink(link);
        }
    };

    const saveCurrent = () => {
        const result = saveView(userId, {
            name: saveName,
            databaseId: scope.databaseId,
            assetId,
            state: currentState(),
        });
        setSaved(result.views);
        setShareMessage(
            result.ok
                ? `Saved "${saveName.trim()}" in this browser.`
                : result.reason ?? "The view could not be saved."
        );
        if (result.ok) setSaveName("");
    };

    const [loadedId, setLoadedId] = useState<string | undefined>();
    const applySaved = (id: string) => {
        const entry = saved.find((v) => v.id === id);
        if (!entry) return;
        const next = seedFrom(entry.state, table, scope.kind === "database");
        if (next.time) setTimePath(next.time);
        if (next.values) setValuePaths(next.values);
        setGroupPath(next.group ?? "");
        setBand(next.band ?? true);
        setRangeId(next.range ?? "24h");
        setBucketChoice(next.bucket ?? "auto");
        setIntegerUnit(next.timeUnit ?? guessIntegerUnit(next.time ?? timePath));
        setModel(undefined);
        setView(null);
        setLoadedId(id);
        setShareMessage(`Loaded "${entry.name}". Select Plot to run it.`);
    };

    const removeSaved = (id: string) => {
        setSaved(deleteView(userId, id));
        setLoadedId(undefined);
        setShareMessage("Saved view deleted.");
    };

    const savedHere = saved.filter(
        (v) =>
            v.databaseId === scope.databaseId &&
            v.assetId === assetId &&
            v.state.table === table.table
    );
    const loadedView = savedHere.find((v) => v.id === loadedId);

    // The extent query finished: read its one row, then plot that window.
    useEffect(() => {
        const s = extent.state;
        if (!extentPending.current) return;
        if (s.phase === "failed" || s.phase === "blocked" || s.phase === "throttled") {
            extentPending.current = false;
            setReadError(s.error ?? "The time span of the table could not be read.");
            return;
        }
        if (s.phase !== "succeeded" || !s.queryId || extentFor.current === s.queryId) return;
        extentFor.current = s.queryId;
        extentPending.current = false;
        const own = new AbortController();
        void getDataCatalogQueryResults(s.queryId, { pageSize: 1 }, { signal: own.signal }).then(
            ([ok, result]) => {
                if (own.signal.aborted) return;
                if (!ok) {
                    setReadError("The time span of the table could not be read.");
                    return;
                }
                const window = extentWindow(result as DataCatalogResultsPage, axis);
                if (!window) {
                    const now = Date.now();
                    base.current = { from: now - 86_400_000, to: now };
                    setModel({ x: [], series: [], bucketCount: 0 });
                    setView(base.current);
                    return;
                }
                base.current = window;
                setView(window);
                run(window);
            }
        );
        return () => own.abort();
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [extent.state.phase, extent.state.queryId]);

    const moveView = (from: number, to: number, counts = true) => {
        const span = Math.max(MIN_VIEW_MS, to - from);
        const next = { from: Math.round(from), to: Math.round(from) + span };
        setView(next);
        clearTimeout(debounce.current);
        debounce.current = setTimeout(() => {
            if (counts) setZoomQueries((n) => n + 1);
            run(next);
        }, ZOOM_DEBOUNCE_MS);
    };

    const zoomBy = (factor: number) => {
        if (!view) return;
        const mid = (view.from + view.to) / 2;
        const half = ((view.to - view.from) * factor) / 2;
        moveView(mid - half, mid + half);
    };
    const pan = (fraction: number) => {
        if (!view) return;
        const shift = (view.to - view.from) * fraction;
        moveView(view.from + shift, view.to + shift);
    };
    const resetZoom = () => {
        if (!base.current) return;
        setView(base.current);
        clearTimeout(debounce.current);
        run(base.current);
    };

    const onKeyDown = (event: React.KeyboardEvent) => {
        if (!view) return;
        const keys: Record<string, () => void> = {
            "+": () => zoomBy(0.5),
            "=": () => zoomBy(0.5),
            "-": () => zoomBy(2),
            ArrowLeft: () => pan(-0.25),
            ArrowRight: () => pan(0.25),
            "0": resetZoom,
            Home: resetZoom,
        };
        const action = keys[event.key];
        if (!action) return;
        event.preventDefault();
        action();
    };

    const toggleSeries = (key: string) =>
        setVisible((current) =>
            current.includes(key)
                ? current.filter((k) => k !== key)
                : current.length >= MAX_VISIBLE_SERIES
                ? current
                : [...current, key]
        );

    const unit = view ? bucketLabel(chosenBucket(view)) : "";
    const finePlot =
        view &&
        bucketChoice !== "auto" &&
        bucketTooFine(view.to - view.from, Number(bucketChoice), valuePaths.length);

    const exportCsv = () => {
        if (!model) return;
        download(
            new Blob([plottedCsv(model, visible)], { type: "text/csv;charset=utf-8" }),
            `time-series-${table.table}.csv`
        );
    };
    const exportSvg = () => {
        if (!model) return;
        download(
            new Blob([plotSvg(model, visible, plot.current?.colors() ?? [])], {
                type: "image/svg+xml",
            }),
            `time-series-${table.table}.svg`
        );
    };
    const exportPng = async () => {
        const blob = await plot.current?.toPng();
        if (blob) download(blob, `time-series-${table.table}.png`);
        else setReadError("The plot image could not be made in this browser.");
    };

    const noTimeAxis = timeChoices.length === 0;
    const disabled =
        noTimeAxis || permissionReason !== undefined || active || valuePaths.length === 0;
    const reason =
        (noTimeAxis ? NO_TIME_COLUMN_TEXT : undefined) ??
        permissionReason ??
        (active ? "A query is already running." : undefined) ??
        (valuePaths.length === 0 ? "Choose at least one value column." : undefined);

    const shown = model?.series.filter((s) => visible.includes(s.key)) ?? [];
    // A zoom or pan away from the plotted range: an empty answer keeps the controls to come back.
    const zoomed = Boolean(
        view && base.current && (view.from !== base.current.from || view.to !== base.current.to)
    );

    return (
        <SpaceBetween size="s">
            <Box variant="h3">Time series</Box>
            {noTimeAxis && (
                <Alert type="info" statusIconAriaLabel="Info">
                    <span data-testid="timeseries-no-time-column">{NO_TIME_COLUMN_TEXT}</span>
                </Alert>
            )}
            <SpaceBetween size="s" direction="horizontal">
                <FormField label="Time column">
                    <Select
                        selectedOption={timePath ? opt(timePath, timePath) : null}
                        options={timeChoices.map((c) => opt(c.path, c.path))}
                        onChange={({ detail }) => {
                            const path = detail.selectedOption.value as string;
                            setTimePath(path);
                            setIntegerUnit(guessIntegerUnit(path));
                            setBucketChoice("auto");
                            setValuePaths((current) => current.filter((p) => p !== path));
                        }}
                        ariaLabel="Time column"
                    />
                </FormField>
                {axis.kind === "integer" && (
                    <FormField label="Time unit" description="How the column counts time">
                        <Select
                            selectedOption={opt(integerUnit, INTEGER_UNIT_LABELS[integerUnit])}
                            options={(Object.keys(INTEGER_UNIT_LABELS) as IntegerTimeUnit[]).map(
                                (u) => opt(u, INTEGER_UNIT_LABELS[u])
                            )}
                            onChange={({ detail }) => {
                                setIntegerUnit(detail.selectedOption.value as IntegerTimeUnit);
                                setBucketChoice("auto");
                            }}
                            ariaLabel="Time unit"
                        />
                    </FormField>
                )}
                <FormField label="Value columns" description={`Up to ${MAX_VALUE_COLUMNS}`}>
                    <Multiselect
                        selectedOptions={valuePaths.map((p) => opt(p, p))}
                        options={valueChoices.map((c) => opt(c.path, c.path))}
                        onChange={({ detail }) =>
                            setValuePaths(
                                detail.selectedOptions
                                    .map((o) => o.value as string)
                                    .slice(0, MAX_VALUE_COLUMNS)
                            )
                        }
                        placeholder="Choose columns"
                        ariaLabel="Value columns"
                    />
                </FormField>
                <FormField
                    label="Group by"
                    description={`One line per value, ${MAX_VISIBLE_SERIES} at a time`}
                >
                    <Select
                        selectedOption={
                            groupPath ? opt(groupPath, groupPath) : opt("", "No grouping")
                        }
                        options={[
                            opt("", "No grouping"),
                            ...groupChoices.map((c) => opt(c.path, c.path)),
                        ]}
                        onChange={({ detail }) =>
                            setGroupPath(detail.selectedOption.value as string)
                        }
                        ariaLabel="Group by"
                    />
                </FormField>
                <FormField label="Range">
                    <Select
                        selectedOption={opt(rangeId, RANGES.find((r) => r.id === rangeId)!.label)}
                        options={RANGES.map((r) => opt(r.id, r.label))}
                        onChange={({ detail }) => setRangeId(detail.selectedOption.value as string)}
                        ariaLabel="Range"
                    />
                </FormField>
                <FormField label="Bucket width" description="UTC">
                    <Select
                        selectedOption={
                            bucketChoice === "auto"
                                ? opt("auto", "Automatic")
                                : opt(bucketChoice, bucketLabel(Number(bucketChoice)))
                        }
                        options={[
                            opt("auto", "Automatic"),
                            ...widthChoicesMs(axis).map((ms) => opt(String(ms), bucketLabel(ms))),
                        ]}
                        onChange={({ detail }) =>
                            setBucketChoice(detail.selectedOption.value as string)
                        }
                        ariaLabel="Bucket width"
                    />
                </FormField>
            </SpaceBetween>
            <Checkbox checked={band} onChange={({ detail }) => setBand(detail.checked)}>
                Show the minimum and maximum of each bucket as a band
            </Checkbox>
            {scope.kind === "database" && groupChoices.some((c) => c.path === "asset_id") && (
                <Checkbox
                    checked={groupPath === "asset_id"}
                    onChange={({ detail }) => setGroupPath(detail.checked ? "asset_id" : "")}
                >
                    {`Overlay the ${Synonyms.assets}: one line per ${Synonyms.asset}`}
                </Checkbox>
            )}
            {fromLink && (
                <Alert type="info" statusIconAriaLabel="Info">
                    This view was opened from a link. Check the settings, then select Plot to run
                    it.
                </Alert>
            )}
            <SpaceBetween size="xs" direction="horizontal" alignItems="end">
                <Button onClick={() => void copyLink()}>Copy link</Button>
                <FormField label="Save this view">
                    <Input
                        value={saveName}
                        onChange={({ detail }) => setSaveName(detail.value)}
                        placeholder="Name"
                        ariaLabel="Name of the view to save"
                    />
                </FormField>
                <Button onClick={saveCurrent} disabled={saveName.trim() === ""}>
                    Save view
                </Button>
                {savedHere.length > 0 && (
                    <FormField label="Saved views" description="Kept in this browser only">
                        <Select
                            selectedOption={loadedView ? opt(loadedView.id, loadedView.name) : null}
                            placeholder="Choose a view"
                            options={savedHere.map((v) => opt(v.id, v.name))}
                            onChange={({ detail }) =>
                                applySaved(detail.selectedOption.value as string)
                            }
                            ariaLabel="Saved views"
                        />
                    </FormField>
                )}
                {loadedView && (
                    <Button onClick={() => removeSaved(loadedView.id)}>
                        {`Delete "${loadedView.name}"`}
                    </Button>
                )}
            </SpaceBetween>
            {shareMessage && (
                <Box color="text-body-secondary" data-testid="timeseries-share-message">
                    {shareMessage}
                </Box>
            )}
            {shareLink && (
                <Input
                    value={shareLink}
                    readOnly
                    ariaLabel="Link to this view"
                    onChange={() => undefined}
                />
            )}
            <SpaceBetween size="xs" direction="horizontal" alignItems="center">
                <Button
                    variant="primary"
                    onClick={plotNow}
                    disabled={disabled}
                    disabledReason={disabled ? reason : undefined}
                >
                    Plot
                </Button>
                {active && (
                    <Button
                        onClick={() => {
                            cancel();
                            extent.cancel();
                        }}
                    >
                        Cancel
                    </Button>
                )}
                {(active || reading) && (
                    <StatusIndicator type="loading">Reading the buckets</StatusIndicator>
                )}
            </SpaceBetween>
            {finePlot && (
                <Alert type="warning" statusIconAriaLabel="Warning">
                    {`That width gives more than ${BUCKET_ROW_CEILING.toLocaleString(
                        "en-US"
                    )} buckets in this range, so the result is cut. Choose a wider bucket or zoom in.`}
                </Alert>
            )}
            {state.error && !plotErrorHidden && (
                <SpaceBetween size="xs" direction="horizontal" alignItems="center">
                    <Box color="text-status-error" data-testid="timeseries-query-error">
                        {state.error}
                    </Box>
                    {state.phase === "throttled" && (
                        // As in the query panel: Retry opens once the wait the API named is over.
                        <Button onClick={retry} disabled={!state.canRetry}>
                            Retry
                        </Button>
                    )}
                </SpaceBetween>
            )}
            {readError && (
                <div data-testid="timeseries-read-error">
                    <StatusIndicator type="error">{readError}</StatusIndicator>
                </div>
            )}
            {truncated && (
                <StatusIndicator type="warning">
                    Some buckets were left out because the result was too large. Zoom in or choose a
                    wider bucket.
                </StatusIndicator>
            )}
            {zoomQueries >= ZOOM_NOTICE_AFTER && (
                <Alert type="info" statusIconAriaLabel="Info">
                    Each zoom runs a query that reads data and counts toward your query limits.
                </Alert>
            )}
            <div role="status" aria-live="polite" style={{ position: "absolute", left: -9999 }}>
                {announce}
            </div>

            {model && view && model.bucketCount === 0 && !zoomed && (
                <Box color="text-body-secondary">No buckets in this range.</Box>
            )}
            {model && view && (model.bucketCount > 0 || zoomed) && (
                <div
                    role="group"
                    aria-label="Time-series plot. Plus and minus zoom, arrow keys pan, 0 resets."
                    tabIndex={0}
                    onKeyDown={onKeyDown}
                    data-testid="timeseries-view"
                >
                    <SpaceBetween size="xs">
                        <SpaceBetween size="xs" direction="horizontal">
                            <Button
                                iconName="zoom-in"
                                onClick={() => zoomBy(0.5)}
                                ariaLabel="Zoom in"
                            />
                            <Button
                                iconName="zoom-out"
                                onClick={() => zoomBy(2)}
                                ariaLabel="Zoom out"
                            />
                            <Button
                                iconName="angle-left"
                                onClick={() => pan(-0.25)}
                                ariaLabel="Pan left"
                            />
                            <Button
                                iconName="angle-right"
                                onClick={() => pan(0.25)}
                                ariaLabel="Pan right"
                            />
                            <Button onClick={resetZoom}>Reset zoom</Button>
                            {model.bucketCount > 0 && (
                                <>
                                    <Button onClick={exportCsv}>Export CSV</Button>
                                    <Button onClick={() => void exportPng()}>Export PNG</Button>
                                    <Button onClick={exportSvg}>Export SVG</Button>
                                </>
                            )}
                        </SpaceBetween>
                        {model.bucketCount === 0 ? (
                            <Box color="text-body-secondary" data-testid="timeseries-zoom-empty">
                                No buckets in this zoomed window; the data lies outside it. Zoom
                                out, pan, or select Reset zoom.
                            </Box>
                        ) : (
                            <>
                                <div
                                    role="group"
                                    aria-label="Lines"
                                    style={{ display: "flex", flexWrap: "wrap", gap: 8 }}
                                >
                                    {model.series.map((s) => {
                                        const on = visible.includes(s.key);
                                        const full = !on && visible.length >= MAX_VISIBLE_SERIES;
                                        return (
                                            <button
                                                key={s.key}
                                                type="button"
                                                aria-pressed={on}
                                                disabled={full}
                                                title={
                                                    full
                                                        ? `At most ${MAX_VISIBLE_SERIES} lines at a time. Turn another off first.`
                                                        : undefined
                                                }
                                                onClick={() => toggleSeries(s.key)}
                                                style={{
                                                    opacity: on ? 1 : 0.55,
                                                    textDecoration: on ? "none" : "line-through",
                                                    cursor: full ? "not-allowed" : "pointer",
                                                }}
                                            >
                                                {s.label}
                                            </button>
                                        );
                                    })}
                                </div>
                                {model.series.length > MAX_VISIBLE_SERIES && (
                                    <Box color="text-body-secondary">
                                        {`${model.series.length} lines came back; ${MAX_VISIBLE_SERIES} are drawn. Use the buttons above to choose which.`}
                                    </Box>
                                )}
                                <TimeSeriesPlot
                                    ref={plot}
                                    model={model}
                                    visibleKeys={visible}
                                    view={view}
                                    onZoom={(from, to) => moveView(from, to)}
                                    ariaLabel={summaryText(model, visible, unit)}
                                    clock={clock}
                                />
                                <Box color="text-body-secondary" data-testid="timeseries-caption">
                                    {`Showing ${model.bucketCount.toLocaleString(
                                        "en-US"
                                    )} buckets of ${unit} × ${shown.length} ${
                                        shown.length === 1 ? "line" : "lines"
                                    }. Times are UTC.`}
                                </Box>
                                <p data-testid="timeseries-summary">
                                    {summaryText(model, visible, unit)}
                                </p>
                                <Checkbox
                                    checked={showTable}
                                    onChange={({ detail }) => setShowTable(detail.checked)}
                                >
                                    Show the values as a table
                                </Checkbox>
                                {showTable && <DataTable model={model} visible={visible} />}
                            </>
                        )}
                    </SpaceBetween>
                </div>
            )}
        </SpaceBetween>
    );
}

/** The lines already chosen that still exist; the first twelve when none do. */
function keepOrDefault(current: string[], model: SeriesModel): string[] {
    const kept = current.filter((key) => model.series.some((s) => s.key === key));
    return kept.length > 0 ? kept : defaultVisible(model);
}

/** The text alternative to the canvas: one row per bucket, one column per line. */
function DataTable({ model, visible }: { model: SeriesModel; visible: string[] }): JSX.Element {
    const lines = model.series.filter((s) => visible.includes(s.key));
    const rows: number[] = [];
    for (let i = 0; i < model.x.length && rows.length < TABLE_ROWS_SHOWN; i++) {
        if (lines.some((s) => (s.avg?.[i] ?? s.min?.[i] ?? s.max?.[i] ?? null) !== null)) {
            rows.push(i);
        }
    }
    return (
        <div style={{ overflow: "auto", maxHeight: 320 }}>
            <table data-testid="timeseries-data-table">
                <caption>
                    {`First ${rows.length} buckets of the plot (UTC). Export CSV has them all.`}
                </caption>
                <thead>
                    <tr>
                        <th scope="col">Bucket start</th>
                        {lines.map((s) => (
                            <th key={s.key} scope="col">
                                {s.label}
                            </th>
                        ))}
                    </tr>
                </thead>
                <tbody>
                    {rows.map((i) => (
                        <tr key={i}>
                            <th scope="row">{new Date(model.x[i] * 1000).toISOString()}</th>
                            {lines.map((s) => (
                                <td key={s.key}>
                                    {s.avg
                                        ? formatValue(s.avg[i])
                                        : formatValue(s.max?.[i] ?? s.min?.[i])}
                                    {s.min && s.max
                                        ? ` (${formatValue(s.min[i])} to ${formatValue(s.max[i])})`
                                        : ""}
                                </td>
                            ))}
                        </tr>
                    ))}
                </tbody>
            </table>
        </div>
    );
}

/** The settings of a state that the table can still honour; the rest keep their defaults. */
function seedFrom(
    state: TimeSeriesViewState | undefined,
    table: DataCatalogSchemaTable,
    databaseScope: boolean
): Partial<Omit<TimeSeriesViewState, "v" | "table">> {
    if (!state || state.table !== table.table) return {};
    const times = timeAxisColumns(table);
    const time = times.some((c) => c.path === state.time) ? state.time : undefined;
    const values = valueColumns(table, time ?? defaultTimeAxisColumn(times))
        .map((c) => c.path)
        .filter((p) => state.values.includes(p));
    const group = groupColumns(table, databaseScope).some((c) => c.path === state.group)
        ? state.group
        : "";
    return {
        time,
        values: values.length > 0 ? values : undefined,
        group,
        band: state.band,
        range: state.range,
        bucket: state.bucket,
        timeUnit: state.timeUnit,
        window: state.window,
    };
}

/** The lines of an asset overlay named by the asset's name (the id when there is none). */
function relabel(
    model: SeriesModel,
    names: Record<string, { name?: string }> | undefined
): SeriesModel {
    if (!names) return model;
    const count = new Map<string, number>();
    for (const s of model.series) {
        const name = s.group ? names[s.group]?.name : undefined;
        if (name) count.set(name, (count.get(name) ?? 0) + 1);
    }
    return {
        ...model,
        series: model.series.map((s) => {
            const name = s.group ? names[s.group]?.name : undefined;
            if (!name || !s.group) return s;
            const label = s.label.replace(s.group, name);
            // Two assets with one name stay apart: the id follows the name.
            return { ...s, label: (count.get(name) ?? 0) > 1 ? `${label} (${s.group})` : label };
        }),
    };
}
