/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useEffect, useState } from "react";
import { readRemoteFile } from "react-papaparse";
import DataGrid from "react-data-grid";
import FCS from "fcs";
import arrayBufferToBuffer from "arraybuffer-to-buffer";
import { downloadAsset } from "../../../services/APIService";
import { downloadFailureMessage } from "../../core/streamFailure";
import { ViewerPluginProps } from "../../core/types";
import { extensionOfFilename } from "../../core/viewableExtensions";
import LoadingSpinner from "../../components/LoadingSpinner";

interface Column {
    key: string;
    name: string;
}

interface Row {
    [key: string]: any;
}

/** Extensions this component actually has a parser for. */
const FCS_EXTENSION = ".fcs";
const CSV_EXTENSION = ".csv";

const readFcsFile = (
    remoteFileUrl: string,
    setColumns: (columns: Column[]) => void,
    setRows: (rows: Row[]) => void,
    onFailure: (message: string) => void,
    onEventCount: (eventsRead: number, eventsTotal: number) => void
) => {
    const request = new XMLHttpRequest();
    request.open("GET", remoteFileUrl, true);
    request.responseType = "arraybuffer";
    request.onerror = () => onFailure("Unable to download this FCS file");
    request.onload = function () {
        try {
            const buffer = arrayBufferToBuffer(request.response);
            const fcs = new (FCS as any)({}, buffer);
            if (fcs.dataAsStrings && Array.isArray(fcs.dataAsStrings) && fcs.text) {
                const newRows: Row[] = [];
                const newColumns: Column[] = [];
                // Parsing, not sanitizing: each FCS row string is one bracketed list, so stripping the
                // single leading '[' and trailing ']' is the intended transform, and nothing is
                // rendered as HTML or executed from it.
                // nosemgrep: javascript.lang.security.audit.incomplete-sanitization.incomplete-sanitization
                const columnCount = fcs.dataAsStrings[0]
                    ?.replace("[", "")
                    .replace("]", "")
                    .split(",").length;

                for (let i = 1; i <= columnCount; i++) {
                    const name = fcs.text["$P" + i + "N"] || " ";
                    newColumns.push({
                        key: name,
                        name: name,
                    });
                }
                // One row per event; each event string holds one value per parameter (column).
                for (let i = 0; i < fcs.dataAsStrings.length; i++) {
                    // Parsing, not sanitizing: each FCS row string is one bracketed list, so stripping
                    // the single leading '[' and trailing ']' is the intended transform, and nothing is
                    // rendered as HTML or executed from it.
                    // nosemgrep: javascript.lang.security.audit.incomplete-sanitization.incomplete-sanitization
                    const newRow = fcs.dataAsStrings[i]
                        .replace("[", "")
                        .replace("]", "")
                        .split(",")
                        .reduce((acc: Row, cur: string, j: number) => {
                            acc[newColumns[j].key] = cur;
                            return acc;
                        }, {});
                    newRows.push(newRow);
                }
                setColumns(newColumns);
                setRows(newRows);
                // The fcs reader stops at its eventsToRead limit, so the file can hold more events.
                const eventsTotal = Number(fcs.meta?.eventCount ?? fcs.text?.$TOT);
                onEventCount(newRows.length, Number.isFinite(eventsTotal) ? eventsTotal : 0);
            } else {
                // No parsable columns: this is not an FCS file, or it is one this
                // parser cannot read. Either way it never becomes a table.
                onFailure("Unable to read this file as FCS data");
            }
        } catch (error) {
            console.error("Error parsing FCS file:", error);
            onFailure("Unable to read this file as FCS data");
        }
    };
    request.send();
};

/**
 * A column whose key no earlier column uses. A header row can repeat a name ("value", "value"), and
 * keying rows by the raw name made the second column overwrite the first in every row, so one of
 * them was never shown. The repeat is keyed and labelled "value (2)", "value (3)", and so on.
 */
const uniqueColumn = (name: string, used: Set<string>): Column => {
    let key = name;
    for (let n = 2; used.has(key); n++) key = `${name} (${n})`;
    used.add(key);
    return { key, name: key };
};

/** A blank line, which papaparse returns as one empty cell (a trailing newline ends in one). */
const isBlankLine = (row: unknown): boolean =>
    Array.isArray(row) && row.length === 1 && row[0] === "";

const readCsvFile = (
    remoteFileUrl: string,
    setColumns: (columns: Column[]) => void,
    setRows: (rows: Row[]) => void,
    onFailure: (message: string) => void
) => {
    readRemoteFile(remoteFileUrl, {
        download: true,
        error: (err: any) =>
            onFailure(`Unable to read this file as delimited text: ${err?.message || err}`),
        complete: (results: any) => {
            const { data } = results;
            const newRows: Row[] = [];
            let newColumns: Column[] = [];
            const usedKeys = new Set<string>();
            for (let i = 0; i < (data?.length || 0); i++) {
                // A trailing newline (or a blank line) is not a data row.
                if (i > 0 && isBlankLine(data[i])) continue;
                if (i === 0) {
                    // papaparse strips a UTF-8 byte order mark only from a string input or in
                    // header mode; a downloaded file read row by row keeps it on the first
                    // header, which then keys that column as "\uFEFFid" rather than "id".
                    newColumns = data[i].map((column: string, j: number) => {
                        if (j === 0 && typeof column === "string") {
                            column = column.replace(/^\uFEFF/, "");
                        }
                        return uniqueColumn(column, usedKeys);
                    });
                } else {
                    const newRow = data[i].reduce((acc: Row, cur: string, j: number) => {
                        // A row wider than the header (ragged exports) gets a generated column
                        // rather than indexing past the header list.
                        while (j >= newColumns.length) {
                            newColumns.push(
                                uniqueColumn(`Column ${newColumns.length + 1}`, usedKeys)
                            );
                        }
                        acc[newColumns[j].key] = cur;
                        return acc;
                    }, {});
                    newRows.push(newRow);
                }
            }
            if (newColumns.length === 0) {
                // Parsed, but there is nothing to show — an empty file, or bytes
                // that are not delimited text at all. Without this the viewer
                // sits on its loading spinner forever.
                onFailure("This file contains no readable columns");
                return;
            }
            setColumns(newColumns);
            setRows(newRows);
        },
    });
};

const ColumnarViewerComponent: React.FC<ViewerPluginProps> = ({
    assetId,
    databaseId,
    assetKey,
    versionId,
    assetVersionId,
}) => {
    const [loaded, setLoaded] = useState(false);
    const [columns, setColumns] = useState<Column[]>([]);
    const [rows, setRows] = useState<Row[]>([]);
    const [error, setError] = useState<string | null>(null);
    const [eventCounts, setEventCounts] = useState<{ read: number; total: number } | null>(null);
    // The grid follows the VAMS theme (the body class), not the OS colour scheme
    const [isDark, setIsDark] = useState(() => document.body.classList.contains("awsui-dark-mode"));

    useEffect(() => {
        const observer = new MutationObserver(() => {
            setIsDark(document.body.classList.contains("awsui-dark-mode"));
        });
        observer.observe(document.body, { attributes: true, attributeFilter: ["class"] });
        return () => observer.disconnect();
    }, []);

    useEffect(() => {
        const loadAsset = async () => {
            if (!assetKey) return;

            try {
                setLoaded(false);
                setError(null);
                setEventCounts(null);

                console.log("ColumnarViewerComponent loading file:", {
                    assetId,
                    databaseId,
                    key: assetKey,
                    assetVersionId: assetVersionId,
                    downloadType: "assetFile",
                });

                const response = await downloadAsset({
                    downloadContext: "viewer",
                    assetId: assetId,
                    databaseId: databaseId,
                    key: assetKey,
                    versionId: versionId,
                    assetVersionId: assetVersionId as any,
                    downloadType: "assetFile",
                });

                if (response !== false && Array.isArray(response)) {
                    if (response[0] === false) {
                        console.error("Error downloading data file:", response);
                        throw new Error(
                            downloadFailureMessage(response, "Failed to download data file")
                        );
                    } else {
                        // Anchored, case-insensitive extension match. A substring
                        // test routes "report.fcs.csv" to the FCS parser and
                        // "DATA.FCS" to the CSV one.
                        const extension = (extensionOfFilename(assetKey) || "").toLowerCase();
                        if (extension === FCS_EXTENSION) {
                            try {
                                readFcsFile(
                                    response[1],
                                    setColumns,
                                    setRows,
                                    setError,
                                    (read, total) => setEventCounts({ read, total })
                                );
                                setLoaded(true);
                            } catch (error) {
                                console.error("Error reading FCS file:", error);
                                setError("Failed to read FCS file format");
                            }
                        } else if (extension === CSV_EXTENSION) {
                            try {
                                readCsvFile(response[1], setColumns, setRows, setError);
                                setLoaded(true);
                            } catch (error) {
                                console.error("Error reading CSV file:", error);
                                setError("Failed to read CSV file format");
                            }
                        } else {
                            setError(
                                `${
                                    extension || "This file type"
                                } is not supported by the columnar data viewer`
                            );
                        }
                    }
                } else {
                    throw new Error("Invalid response format");
                }
            } catch (error) {
                console.error("Error loading columnar data:", error);
                setError(error instanceof Error ? error.message : "Failed to load data");
            }
        };

        if (assetKey !== "") {
            loadAsset();
        }
    }, [assetKey, assetId, databaseId, versionId, assetVersionId]);

    if (error) {
        return (
            <div
                style={{
                    display: "flex",
                    justifyContent: "center",
                    alignItems: "center",
                    height: "100%",
                    fontSize: "16px",
                }}
            >
                <div
                    style={{
                        background: "var(--vams-bg-primary)",
                        color: "var(--vams-color-error)",
                        padding: "12px 16px",
                        borderRadius: "8px",
                    }}
                >
                    Error: {error}
                </div>
            </div>
        );
    }

    if (!loaded || columns.length === 0) {
        return <LoadingSpinner message="Loading data..." />;
    }

    return (
        <div style={{ width: "100%", height: "100%", overflowX: "scroll" }}>
            {eventCounts && eventCounts.total > eventCounts.read && (
                <div data-testid="fcs-event-count">
                    {`Showing ${eventCounts.read.toLocaleString()} of ${eventCounts.total.toLocaleString()} events`}
                </div>
            )}
            <DataGrid className={isDark ? "rdg-dark" : "rdg-light"} columns={columns} rows={rows} />
        </div>
    );
};

export default ColumnarViewerComponent;
