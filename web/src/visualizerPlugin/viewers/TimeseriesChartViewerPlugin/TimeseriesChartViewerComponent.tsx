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
import TimeseriesChart, { ChartColumn } from "./TimeseriesChart";

/** The most rows read from a Parquet file for the chart. */
export const MAX_CHART_ROWS = 200_000;

interface ChartData {
    columns: ChartColumn[];
    rows: unknown[][];
}

interface FileSource {
    isCsv: boolean;
    /** The file's bytes as text (CSV), through the host's own read. */
    readText: (signal: AbortSignal) => Promise<string>;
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

export function parseCsv(text: string): ChartData {
    const parsed = Papa.parse<string[]>(text, { skipEmptyLines: true });
    const table = parsed.data;
    if (table.length === 0) return { columns: [], rows: [] };
    const header = table[0];
    const body = table.slice(1);
    const columns = header.map((name, i) => ({
        name: name || `column ${i + 1}`,
        type: inferType(body.map((r) => r[i])),
    }));
    return { columns, rows: body };
}

function parquetColumnType(element: any): string {
    const logical = element?.logical_type?.type;
    return String(logical ?? element?.converted_type ?? element?.type ?? "");
}

async function readParquet(source: FileSource, signal: AbortSignal): Promise<ChartData> {
    const buffer = await createRangeReadBuffer({
        resolveUrl: source.resolveUrl,
        reportExpired: source.reportExpired,
        signal,
    });
    const metadata = await parquetMetadataAsync(buffer);
    const children = parquetSchema(metadata).children;
    const columns = children.map((c) => ({
        name: c.element.name,
        type: parquetColumnType(c.element),
    }));
    const objects = await parquetReadObjects({
        file: buffer,
        metadata,
        rowEnd: Math.min(Number(metadata.num_rows), MAX_CHART_ROWS),
    });
    return { columns, rows: objects.map((o) => columns.map((c) => o[c.name])) };
}

const errorBox = (message: string): JSX.Element => (
    <div
        role="alert"
        style={{ padding: "12px 16px", color: "var(--vams-color-error)", whiteSpace: "pre-line" }}
    >
        Error: {message}
    </div>
);

/** Reads and shows one file, a Parquet or a CSV. */
const ChartFile: React.FC<{ source: FileSource; sourceKey: string }> = ({ source, sourceKey }) => {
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
                const current = sourceRef.current;
                const result = current.isCsv
                    ? parseCsv(await current.readText(controller.signal))
                    : await readParquet(current, controller.signal);
                if (!controller.signal.aborted) setData(result);
            } catch (e) {
                if (controller.signal.aborted) return;
                setError(e instanceof Error ? e.message : "Failed to load chart data");
            }
        })();
        return () => controller.abort();
    }, [sourceKey]);

    if (error) return errorBox(error);
    if (!data) return <LoadingSpinner message="Loading chart data..." />;
    return <TimeseriesChart columns={data.columns} rows={data.rows} />;
};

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
            readText: async (signal) => {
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
                return response.text();
            },
        };
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [currentKey]);

    if (!current || !source) return <div style={{ padding: "12px 16px" }}>No files</div>;
    return (
        <div style={{ display: "flex", flexDirection: "column", width: "100%", height: "100%" }}>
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
            readText: async (signal) => {
                const response = await fetchPresignedFile(
                    request(signal),
                    "Failed to load chart data"
                );
                return response.text();
            },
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
    return <ChartFile source={source} sourceKey={sourceKey} />;
};

const TimeseriesChartViewerComponent: React.FC<ViewerPluginProps> = (props) =>
    props.datasetMode ? <DatasetChartViewer {...props} /> : <SingleChartViewer {...props} />;

export default TimeseriesChartViewerComponent;
