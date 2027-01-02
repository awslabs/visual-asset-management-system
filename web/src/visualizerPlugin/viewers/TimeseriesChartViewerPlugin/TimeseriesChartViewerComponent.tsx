/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useEffect, useMemo, useRef, useState } from "react";
import Papa from "papaparse";
import { parquetMetadataAsync, parquetReadObjects, parquetSchema } from "hyparquet";
import {
    PRESIGNED_LINK_UNAVAILABLE_MESSAGE,
    fetchPresignedFile,
    getPresignedFileUrl,
} from "../../core/presignedFetch";
import { FileInfo, ViewerPluginProps } from "../../core/types";
import { datasetEntryKey, useDatasetUrls } from "../../core/useDatasetUrls";
import LoadingSpinner from "../../components/LoadingSpinner";
import { createRangeReadBuffer } from "../ParquetTableViewerPlugin/rangeReadBuffer";
import { ChartColumn, defaultSeriesColumn, defaultTimeColumn, isNumeric } from "./chartColumns";
import { CHART_CONTROLS_STYLE, CHART_SELECT_STYLE, CHART_SURFACE_STYLE } from "./chartTheme";
import TimeseriesChart from "./TimeseriesChart";
import { isDataCatalogTabVisible } from "../../../addons/assetDataCatalog/dataCatalogStatusCache";

/** The most rows read from a Parquet file for the chart. */
export const MAX_CHART_ROWS = 200_000;
/** The most bytes of a CSV file read for the chart; the rest is left unread. */
export const MAX_CSV_BYTES = 32 * 1024 * 1024;
/** The most data rows of a CSV file the chart keeps. */
export const MAX_CSV_ROWS = 200_000;

export const csvBytesNotice = (): string =>
    `The file is larger than ${
        MAX_CSV_BYTES / (1024 * 1024)
    } MB, so the chart shows only the rows in the first ${MAX_CSV_BYTES / (1024 * 1024)} MB.`;
export const rowsNotice = (): string =>
    `The chart shows only the first ${MAX_CHART_ROWS.toLocaleString()} rows.`;

/** What the chart reads, so nobody mistakes it for a Data Catalog query. */
export const SOURCE_LINE_FILE = (name: string): string =>
    `File data: ${name}. This chart reads the file itself; the Data Catalog is not used and no date filter applies.`;
export const SOURCE_LINE_DATASET =
    "Files from a Data Catalog query. This chart reads each file itself; no date filter applies here.";
export const QUERY_IN_CATALOG_LABEL = "Query this in the Data Catalog";

/**
 * The line above the chart naming its source. When the asset is catalogued, a link opens the
 * asset's Data Catalog tab; the link comes from the add-on's own tab predicate (the API decides).
 */
const SourceLine: React.FC<{
    text: string;
    databaseId?: string;
    assetId?: string;
}> = ({ text, databaseId, assetId }) => {
    const [catalogued, setCatalogued] = useState(false);
    useEffect(() => {
        let cancelled = false;
        setCatalogued(false);
        if (!databaseId || !assetId) return;
        isDataCatalogTabVisible({ databaseId, assetId })
            .then((visible) => {
                if (!cancelled) setCatalogued(visible === true);
            })
            .catch(() => undefined);
        return () => {
            cancelled = true;
        };
    }, [databaseId, assetId]);
    return (
        <div
            data-testid="chart-source-line"
            style={{ ...CHART_CONTROLS_STYLE, padding: "4px 8px", fontSize: "0.9em" }}
        >
            {text}
            {catalogued && databaseId && assetId && (
                <>
                    {" "}
                    <a
                        href={`#/databases/${encodeURIComponent(
                            databaseId
                        )}/assets/${encodeURIComponent(assetId)}?tab=assetDataCatalog`}
                        style={{ color: "inherit" }}
                    >
                        {QUERY_IN_CATALOG_LABEL}
                    </a>
                </>
            )}
        </div>
    );
};

interface ChartData {
    columns: ChartColumn[];
    rows: unknown[][];
    notice?: string;
}

interface FileSource {
    isCsv: boolean;
    /** The file's response (CSV), through the host's own read; the body is read to a cap. */
    readBody: (signal: AbortSignal) => Promise<Response>;
    /** The URL for a ranged read (Parquet). */
    resolveUrl: (fresh: boolean) => Promise<string | undefined>;
    reportExpired: (failedUrl: string) => Promise<void>;
}

const ISO_TIME = /^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?)?$/;

/** A type for a CSV column, judged from its values. */
function inferType(values: string[]): string {
    const filled = values.filter((v) => v !== "" && v !== undefined).slice(0, 200);
    if (filled.length === 0) return "string";
    if (filled.every((v) => ISO_TIME.test(v.trim()))) return "timestamp";
    if (filled.every((v) => /^-?\d+$/.test(v.trim()))) return "bigint";
    if (filled.every((v) => v.trim() !== "" && Number.isFinite(Number(v)))) return "double";
    return "string";
}

/**
 * Reads at most `maxBytes` of the response body as text, stopping the download there. A body cut
 * short ends at the last whole line.
 */
export async function readBoundedText(
    response: Response,
    maxBytes: number = MAX_CSV_BYTES
): Promise<{ text: string; truncated: boolean }> {
    const reader = response.body?.getReader?.();
    if (!reader) {
        const whole = await response.text();
        if (whole.length <= maxBytes) return { text: whole, truncated: false };
        const cut = whole.slice(0, maxBytes);
        return { text: cut.slice(0, cut.lastIndexOf("\n") + 1 || cut.length), truncated: true };
    }
    const chunks: Uint8Array[] = [];
    let total = 0;
    let truncated = false;
    for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        if (total + value.byteLength > maxBytes) {
            chunks.push(value.slice(0, maxBytes - total));
            total = maxBytes;
            truncated = true;
            await reader.cancel().catch(() => undefined);
            break;
        }
        chunks.push(value);
        total += value.byteLength;
    }
    const bytes = new Uint8Array(total);
    let at = 0;
    chunks.forEach((c) => {
        bytes.set(c, at);
        at += c.byteLength;
    });
    const text = new TextDecoder().decode(bytes);
    if (!truncated) return { text, truncated };
    const end = text.lastIndexOf("\n");
    return { text: end >= 0 ? text.slice(0, end + 1) : text, truncated };
}

export function parseCsv(text: string, bytesTruncated = false): ChartData {
    const parsed = Papa.parse<string[]>(text, {
        skipEmptyLines: true,
        // The header, MAX_CSV_ROWS data rows, and one more row to know whether there are more.
        preview: MAX_CSV_ROWS + 2,
    });
    const table = parsed.data;
    if (table.length === 0) return { columns: [], rows: [] };
    const header = table[0];
    let body = table.slice(1);
    let rowsCut = false;
    if (body.length > MAX_CSV_ROWS) {
        body = body.slice(0, MAX_CSV_ROWS);
        rowsCut = true;
    }
    const columns = header.map((name, i) => ({
        name: name || `column ${i + 1}`,
        type: inferType(body.map((r) => r[i])),
    }));
    const notice = bytesTruncated
        ? csvBytesNotice()
        : rowsCut
        ? `The chart shows only the first ${MAX_CSV_ROWS.toLocaleString()} rows.`
        : undefined;
    return { columns, rows: body, notice };
}

function parquetColumnType(element: any): string {
    const logical = element?.logical_type?.type;
    return String(logical ?? element?.converted_type ?? element?.type ?? "");
}

const errorBox = (message: string): JSX.Element => (
    <div
        role="alert"
        style={{ padding: "12px 16px", color: "var(--vams-color-error)", whiteSpace: "pre-line" }}
    >
        Error: {message}
    </div>
);

const noticeBox = (message: string): JSX.Element => (
    <div role="status" style={{ ...CHART_SURFACE_STYLE, padding: "4px 12px" }}>
        {message}
    </div>
);

/**
 * A Parquet file: the footer and schema first, then only the two columns the chart draws, for at
 * most MAX_CHART_ROWS rows. Choosing other columns reads those.
 */
const ParquetChart: React.FC<{ source: FileSource; sourceKey: string }> = ({
    source,
    sourceKey,
}) => {
    const sourceRef = useRef(source);
    sourceRef.current = source;
    const bufferRef = useRef<Awaited<ReturnType<typeof createRangeReadBuffer>> | null>(null);
    const metadataRef = useRef<Awaited<ReturnType<typeof parquetMetadataAsync>> | null>(null);
    const [columns, setColumns] = useState<ChartColumn[] | null>(null);
    const [totalRows, setTotalRows] = useState(0);
    const [timeIndex, setTimeIndex] = useState(0);
    const [seriesIndex, setSeriesIndex] = useState(-1);
    const [rows, setRows] = useState<unknown[][] | null>(null);
    const [error, setError] = useState<string | null>(null);

    useEffect(() => {
        const controller = new AbortController();
        setColumns(null);
        setRows(null);
        setError(null);
        bufferRef.current = null;
        metadataRef.current = null;
        (async () => {
            try {
                const buffer = await createRangeReadBuffer({
                    resolveUrl: (fresh) => sourceRef.current.resolveUrl(fresh),
                    reportExpired: (url) => sourceRef.current.reportExpired(url),
                    signal: controller.signal,
                });
                const metadata = await parquetMetadataAsync(buffer);
                if (controller.signal.aborted) return;
                bufferRef.current = buffer;
                metadataRef.current = metadata;
                const schema = parquetSchema(metadata).children.map((c) => ({
                    name: c.element.name,
                    type: parquetColumnType(c.element),
                }));
                const t = defaultTimeColumn(schema);
                setTotalRows(Number(metadata.num_rows));
                setTimeIndex(t);
                setSeriesIndex(defaultSeriesColumn(schema, [], t));
                setColumns(schema);
            } catch (e) {
                if (!controller.signal.aborted) {
                    setError(e instanceof Error ? e.message : "Failed to load chart data");
                }
            }
        })();
        return () => controller.abort();
    }, [sourceKey]);

    useEffect(() => {
        const buffer = bufferRef.current;
        const metadata = metadataRef.current;
        if (!columns || !buffer || !metadata) return undefined;
        if (seriesIndex < 0 || !columns[seriesIndex] || !columns[timeIndex]) {
            setRows([]);
            return undefined;
        }
        const controller = new AbortController();
        setRows(null);
        (async () => {
            try {
                const names = [columns[timeIndex].name, columns[seriesIndex].name];
                const objects = await parquetReadObjects({
                    file: buffer.withSignal(controller.signal),
                    metadata,
                    columns: names,
                    rowEnd: Math.min(totalRows, MAX_CHART_ROWS),
                });
                if (controller.signal.aborted) return;
                setRows(objects.map((o) => names.map((n) => o[n])));
            } catch (e) {
                if (!controller.signal.aborted) {
                    setError(e instanceof Error ? e.message : "Failed to load chart data");
                }
            }
        })();
        return () => controller.abort();
    }, [columns, timeIndex, seriesIndex, totalRows]);

    if (error) return errorBox(error);
    if (!columns) return <LoadingSpinner message="Loading chart data..." />;

    const chosen =
        seriesIndex >= 0 && columns[seriesIndex]
            ? [columns[timeIndex], columns[seriesIndex]]
            : [columns[timeIndex]];
    const select = CHART_SELECT_STYLE;
    return (
        <div
            style={{
                ...CHART_SURFACE_STYLE,
                width: "100%",
                height: "100%",
                display: "flex",
                flexDirection: "column",
            }}
        >
            <div style={CHART_CONTROLS_STYLE}>
                <label>
                    Time
                    <select
                        aria-label="Time column"
                        style={select}
                        value={timeIndex}
                        onChange={(e) => {
                            const next = Number(e.target.value);
                            setTimeIndex(next);
                            if (next === seriesIndex) {
                                setSeriesIndex(defaultSeriesColumn(columns, [], next));
                            }
                        }}
                    >
                        {columns.map((c, i) => (
                            <option key={`${c.name}-${i}`} value={i}>
                                {c.name}
                            </option>
                        ))}
                    </select>
                </label>
                <label>
                    Series
                    <select
                        aria-label="Series column"
                        style={select}
                        value={seriesIndex}
                        onChange={(e) => setSeriesIndex(Number(e.target.value))}
                    >
                        {columns.map((c, i) =>
                            i !== timeIndex && isNumeric(c, i, []) ? (
                                <option key={`${c.name}-${i}`} value={i}>
                                    {c.name}
                                </option>
                            ) : null
                        )}
                    </select>
                </label>
            </div>
            {totalRows > MAX_CHART_ROWS && noticeBox(rowsNotice())}
            <div style={{ flex: 1, minHeight: 0 }}>
                {rows === null ? (
                    <LoadingSpinner message="Loading chart data..." />
                ) : (
                    <TimeseriesChart columns={chosen} rows={rows} hidePickers />
                )}
            </div>
        </div>
    );
};

/** A CSV file: the body is read to a byte cap and the rows are kept to a row cap. */
const CsvChart: React.FC<{ source: FileSource; sourceKey: string }> = ({ source, sourceKey }) => {
    const sourceRef = useRef(source);
    sourceRef.current = source;
    const [data, setData] = useState<ChartData | null>(null);
    const [error, setError] = useState<string | null>(null);

    useEffect(() => {
        const controller = new AbortController();
        setData(null);
        setError(null);
        (async () => {
            try {
                const response = await sourceRef.current.readBody(controller.signal);
                const { text, truncated } = await readBoundedText(response);
                if (!controller.signal.aborted) setData(parseCsv(text, truncated));
            } catch (e) {
                if (!controller.signal.aborted) {
                    setError(e instanceof Error ? e.message : "Failed to load chart data");
                }
            }
        })();
        return () => controller.abort();
    }, [sourceKey]);

    if (error) return errorBox(error);
    if (!data) return <LoadingSpinner message="Loading chart data..." />;
    return (
        <div style={{ width: "100%", height: "100%", display: "flex", flexDirection: "column" }}>
            {data.notice && noticeBox(data.notice)}
            <div style={{ flex: 1, minHeight: 0 }}>
                <TimeseriesChart columns={data.columns} rows={data.rows} />
            </div>
        </div>
    );
};

const ChartFile: React.FC<{ source: FileSource; sourceKey: string }> = ({ source, sourceKey }) =>
    source.isCsv ? (
        <CsvChart source={source} sourceKey={sourceKey} />
    ) : (
        <ParquetChart source={source} sourceKey={sourceKey} />
    );

const isCsvName = (name: string): boolean => name.toLowerCase().endsWith(".csv");

const DatasetChartViewer: React.FC<ViewerPluginProps> = ({ datasetFiles }) => {
    const files: FileInfo[] = useMemo(() => datasetFiles ?? [], [datasetFiles]);
    const [index, setIndex] = useState(0);
    const urls = useDatasetUrls(files);
    const urlsRef = useRef(urls);
    urlsRef.current = urls;
    const current: FileInfo | undefined = files[Math.min(index, Math.max(files.length - 1, 0))];
    const currentKey = current ? datasetEntryKey(current) : "";

    const source = useMemo<FileSource | undefined>(() => {
        if (!current) return undefined;
        const resolveUrl = async (): Promise<string | undefined> => {
            const url = await urlsRef.current.getUrl(current);
            if (!url) {
                const status = urlsRef.current.status(current);
                if (status.state === "unavailable") throw new Error(status.reason);
            }
            return url;
        };
        const reportExpired = (failed: string) => urlsRef.current.reportExpired(current, failed);
        return {
            isCsv: isCsvName(current.key),
            resolveUrl,
            reportExpired,
            readBody: async (signal) => {
                const url = await resolveUrl();
                if (!url) throw new Error(PRESIGNED_LINK_UNAVAILABLE_MESSAGE);
                let response = await fetch(url, { signal });
                if (!response.ok) {
                    await reportExpired(url);
                    const fresh = await resolveUrl();
                    if (!fresh || fresh === url)
                        throw new Error(PRESIGNED_LINK_UNAVAILABLE_MESSAGE);
                    response = await fetch(fresh, { signal });
                    if (!response.ok) throw new Error(PRESIGNED_LINK_UNAVAILABLE_MESSAGE);
                }
                return response;
            },
        };
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [currentKey]);

    if (!current || !source) return <div style={{ padding: "12px 16px" }}>No files</div>;
    return (
        <div style={{ display: "flex", flexDirection: "column", width: "100%", height: "100%" }}>
            <SourceLine text={SOURCE_LINE_DATASET} />
            {files.length > 1 && (
                <div style={{ padding: "4px 8px" }}>
                    <label>
                        File{" "}
                        <select
                            aria-label="Chart file"
                            value={index}
                            onChange={(e) => setIndex(Number(e.target.value))}
                        >
                            {files.map((f, i) => (
                                <option key={datasetEntryKey(f)} value={i}>
                                    {f.filename}
                                </option>
                            ))}
                        </select>
                    </label>
                </div>
            )}
            <div style={{ flex: 1, minHeight: 0 }}>
                <ChartFile source={source} sourceKey={currentKey} />
            </div>
        </div>
    );
};

const SingleChartViewer: React.FC<ViewerPluginProps> = ({
    assetId,
    databaseId,
    assetKey,
    versionId,
    assetVersionId,
}) => {
    const controllerRef = useRef<AbortController | null>(null);
    if (controllerRef.current === null) controllerRef.current = new AbortController();
    useEffect(() => {
        const controller = controllerRef.current;
        return () => controller?.abort();
    }, []);

    const sourceKey = JSON.stringify([databaseId, assetId, assetKey, versionId, assetVersionId]);
    const source = useMemo<FileSource | undefined>(() => {
        if (!assetKey) return undefined;
        const request = (signal?: AbortSignal) => ({
            databaseId,
            assetId,
            key: assetKey,
            versionId,
            assetVersionId,
            signal,
        });
        return {
            isCsv: isCsvName(assetKey),
            readBody: (signal) => fetchPresignedFile(request(signal), "Failed to load chart data"),
            resolveUrl: (fresh) =>
                getPresignedFileUrl(
                    request(controllerRef.current?.signal),
                    "Failed to load chart data",
                    { fresh }
                ),
            reportExpired: async () => undefined,
        };
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [sourceKey]);

    if (!source) return <div style={{ padding: "12px 16px" }}>No file selected</div>;
    return (
        <div style={{ width: "100%", height: "100%", display: "flex", flexDirection: "column" }}>
            <SourceLine
                text={SOURCE_LINE_FILE(assetKey?.split("/").pop() ?? "this file")}
                databaseId={databaseId}
                assetId={assetId}
            />
            <div style={{ flex: 1, minHeight: 0 }}>
                <ChartFile source={source} sourceKey={sourceKey} />
            </div>
        </div>
    );
};

const TimeseriesChartViewerComponent: React.FC<ViewerPluginProps> = (props) =>
    props.datasetMode ? <DatasetChartViewer {...props} /> : <SingleChartViewer {...props} />;

export default TimeseriesChartViewerComponent;
