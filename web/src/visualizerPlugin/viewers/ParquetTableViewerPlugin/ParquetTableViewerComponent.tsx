/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import DataGrid from "react-data-grid";
import { parquetMetadataAsync, parquetReadObjects, parquetSchema } from "hyparquet";
import { getPresignedFileUrl } from "../../core/presignedFetch";
import { FileInfo, ViewerPluginProps } from "../../core/types";
import { datasetEntryKey, useDatasetUrls } from "../../core/useDatasetUrls";
import LoadingSpinner from "../../components/LoadingSpinner";
import { createRangeReadBuffer, formatParquetCell } from "./rangeReadBuffer";

/** Rows read per window. */
export const PARQUET_PAGE_SIZE = 500;

const PARQUET_FORMAT_HINT = "Failed to read the Parquet file.";

interface TableSource {
    resolveUrl: (fresh: boolean) => Promise<string | undefined>;
    reportExpired: (failedUrl: string) => Promise<void>;
}

interface Loaded {
    columns: string[];
    totalRows: number;
}

/** Errors raised while getting a URL: worded as given, with no format hint. */
const urlErrors = new WeakSet<object>();

function failureMessage(error: unknown): string {
    if (error instanceof Error) {
        if (
            urlErrors.has(error) ||
            error.name === "PresignedReadError" ||
            error.name === "ReadLimitError"
        ) {
            return error.message;
        }
        return `${PARQUET_FORMAT_HINT} ${error.message}`.trim();
    }
    return PARQUET_FORMAT_HINT;
}

/** The viewer's grid: one window of rows at a time, columns the user may narrow. */
const ParquetTable: React.FC<{ source: TableSource; sourceKey: string }> = ({
    source,
    sourceKey,
}) => {
    const sourceRef = useRef(source);
    sourceRef.current = source;
    const bufferRef = useRef<Awaited<ReturnType<typeof createRangeReadBuffer>> | null>(null);
    const metadataRef = useRef<Awaited<ReturnType<typeof parquetMetadataAsync>> | null>(null);
    const [loaded, setLoaded] = useState<Loaded | null>(null);
    const [chosen, setChosen] = useState<string[]>([]);
    const [page, setPage] = useState(0);
    const [rows, setRows] = useState<Record<string, string>[]>([]);
    const [error, setError] = useState<string | null>(null);
    const [busy, setBusy] = useState(true);
    const [isDark, setIsDark] = useState(() => document.body.classList.contains("awsui-dark-mode"));

    useEffect(() => {
        const observer = new MutationObserver(() =>
            setIsDark(document.body.classList.contains("awsui-dark-mode"))
        );
        observer.observe(document.body, { attributes: true, attributeFilter: ["class"] });
        return () => observer.disconnect();
    }, []);

    // Opening a file: the footer and the schema.
    useEffect(() => {
        const controller = new AbortController();
        setLoaded(null);
        setRows([]);
        setError(null);
        setBusy(true);
        setPage(0);
        bufferRef.current = null;
        metadataRef.current = null;
        (async () => {
            try {
                const buffer = await createRangeReadBuffer({
                    resolveUrl: async (fresh) => {
                        try {
                            return await sourceRef.current.resolveUrl(fresh);
                        } catch (e) {
                            if (e instanceof Error) urlErrors.add(e);
                            throw e;
                        }
                    },
                    reportExpired: (url) => sourceRef.current.reportExpired(url),
                    signal: controller.signal,
                });
                const metadata = await parquetMetadataAsync(buffer);
                if (controller.signal.aborted) return;
                bufferRef.current = buffer;
                metadataRef.current = metadata;
                const columns = parquetSchema(metadata).children.map((c) => c.element.name);
                setChosen(columns);
                setLoaded({ columns, totalRows: Number(metadata.num_rows) });
            } catch (e) {
                if (controller.signal.aborted) return;
                setError(failureMessage(e));
                setBusy(false);
            }
        })();
        return () => controller.abort();
    }, [sourceKey]);

    // A window of rows, for the chosen columns.
    useEffect(() => {
        const buffer = bufferRef.current;
        const metadata = metadataRef.current;
        if (!loaded || !buffer || !metadata) return;
        if (chosen.length === 0) {
            setRows([]);
            setBusy(false);
            return;
        }
        const controller = new AbortController();
        setBusy(true);
        (async () => {
            try {
                const start = page * PARQUET_PAGE_SIZE;
                const objects = await parquetReadObjects({
                    // This window's reads stop when paging or the column choice moves on.
                    file: buffer.withSignal(controller.signal),
                    metadata,
                    columns: chosen,
                    rowStart: start,
                    rowEnd: Math.min(start + PARQUET_PAGE_SIZE, loaded.totalRows),
                });
                if (controller.signal.aborted) return;
                setRows(
                    objects.map((o) => {
                        const row: Record<string, string> = {};
                        chosen.forEach((name) => {
                            row[name] = formatParquetCell(o[name]);
                        });
                        return row;
                    })
                );
                setError(null);
            } catch (e) {
                if (!controller.signal.aborted) setError(failureMessage(e));
            } finally {
                if (!controller.signal.aborted) setBusy(false);
            }
        })();
        return () => controller.abort();
    }, [loaded, chosen, page]);

    const gridColumns = useMemo(
        () => chosen.map((name) => ({ key: name, name, sortable: false, resizable: true })),
        [chosen]
    );

    const toggle = useCallback((name: string) => {
        setPage(0);
        setChosen((current) =>
            current.includes(name) ? current.filter((c) => c !== name) : [...current, name]
        );
    }, []);

    if (error) {
        return (
            <div
                role="alert"
                style={{
                    padding: "12px 16px",
                    color: "var(--vams-color-error)",
                    whiteSpace: "pre-line",
                }}
            >
                Error: {error}
            </div>
        );
    }
    if (!loaded) return <LoadingSpinner message="Loading Parquet file..." />;

    const lastPage = Math.max(0, Math.ceil(loaded.totalRows / PARQUET_PAGE_SIZE) - 1);
    return (
        <div style={{ display: "flex", flexDirection: "column", width: "100%", height: "100%" }}>
            <div
                style={{
                    display: "flex",
                    gap: "12px",
                    alignItems: "center",
                    flexWrap: "wrap",
                    padding: "4px 8px",
                    color: "var(--vams-text-primary)",
                }}
            >
                <details>
                    <summary>
                        Columns ({chosen.length} of {loaded.columns.length})
                    </summary>
                    <div style={{ maxHeight: "200px", overflow: "auto" }}>
                        {loaded.columns.map((name) => (
                            <label key={name} style={{ display: "block" }}>
                                <input
                                    type="checkbox"
                                    checked={chosen.includes(name)}
                                    onChange={() => toggle(name)}
                                />{" "}
                                {name}
                            </label>
                        ))}
                    </div>
                </details>
                <button
                    type="button"
                    aria-label="Previous rows"
                    disabled={page <= 0}
                    onClick={() => setPage((p) => Math.max(0, p - 1))}
                >
                    Previous
                </button>
                <span>
                    Rows {Math.min(page * PARQUET_PAGE_SIZE + 1, loaded.totalRows).toLocaleString()}{" "}
                    to {Math.min((page + 1) * PARQUET_PAGE_SIZE, loaded.totalRows).toLocaleString()}{" "}
                    of {loaded.totalRows.toLocaleString()}
                </span>
                <button
                    type="button"
                    aria-label="Next rows"
                    disabled={page >= lastPage}
                    onClick={() => setPage((p) => Math.min(lastPage, p + 1))}
                >
                    Next
                </button>
                {busy && <span>Loading rows...</span>}
            </div>
            <div style={{ flex: 1, minHeight: 0 }}>
                <DataGrid
                    className={isDark ? "rdg-dark" : "rdg-light"}
                    columns={gridColumns}
                    rows={rows}
                    style={{ height: "100%" }}
                />
            </div>
        </div>
    );
};

/** Dataset mode: a picker over `datasetFiles`, the chosen file read through the URL cache. */
const DatasetParquetViewer: React.FC<ViewerPluginProps> = ({ datasetFiles }) => {
    const files: FileInfo[] = useMemo(() => datasetFiles ?? [], [datasetFiles]);
    const [index, setIndex] = useState(0);
    const urls = useDatasetUrls(files);
    const urlsRef = useRef(urls);
    urlsRef.current = urls;
    const current: FileInfo | undefined = files[Math.min(index, Math.max(files.length - 1, 0))];
    const currentKey = current ? datasetEntryKey(current) : "";

    const source = useMemo<TableSource>(
        () => ({
            resolveUrl: async () => {
                if (!current) return undefined;
                const url = await urlsRef.current.getUrl(current);
                if (!url) {
                    const status = urlsRef.current.status(current);
                    if (status.state === "unavailable") {
                        const error = new Error(status.reason);
                        urlErrors.add(error);
                        throw error;
                    }
                }
                return url;
            },
            reportExpired: async (failed) => {
                if (current) await urlsRef.current.reportExpired(current, failed);
            },
        }),
        // eslint-disable-next-line react-hooks/exhaustive-deps
        [currentKey]
    );

    if (!current) {
        return <div style={{ padding: "12px 16px" }}>No files</div>;
    }
    return (
        <div style={{ display: "flex", flexDirection: "column", width: "100%", height: "100%" }}>
            {files.length > 1 && (
                <div style={{ padding: "4px 8px" }}>
                    <label>
                        File{" "}
                        <select
                            aria-label="Parquet file"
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
                <ParquetTable source={source} sourceKey={currentKey} />
            </div>
        </div>
    );
};

const SingleParquetViewer: React.FC<ViewerPluginProps> = ({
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

    const source = useMemo<TableSource>(
        () => ({
            // The key is sent as the host gave it, with no slash trimmed or collapsed.
            resolveUrl: (fresh) =>
                getPresignedFileUrl(
                    {
                        databaseId,
                        assetId,
                        key: assetKey ?? "",
                        versionId,
                        assetVersionId,
                        signal: controllerRef.current?.signal,
                    },
                    "Failed to load Parquet file",
                    { fresh }
                ),
            reportExpired: async () => undefined,
        }),
        [databaseId, assetId, assetKey, versionId, assetVersionId]
    );
    if (!assetKey) return <div style={{ padding: "12px 16px" }}>No file selected</div>;
    return (
        <ParquetTable
            source={source}
            sourceKey={JSON.stringify([databaseId, assetId, assetKey, versionId, assetVersionId])}
        />
    );
};

const ParquetTableViewerComponent: React.FC<ViewerPluginProps> = (props) =>
    props.datasetMode ? <DatasetParquetViewer {...props} /> : <SingleParquetViewer {...props} />;

export default ParquetTableViewerComponent;
