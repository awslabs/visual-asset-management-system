/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useEffect, useMemo, useRef, useState } from "react";
import uPlot from "uplot";
import "uplot/dist/uPlot.min.css";
import { ChartColumn, defaultSeriesColumn, defaultTimeColumn, isNumeric } from "./chartColumns";
import { downsampleSeries, toChartNumber } from "./downsample";

interface Props {
    columns: ChartColumn[];
    rows: unknown[][];
    /** The host picks the columns (a Parquet file is read for the chosen two only). */
    hidePickers?: boolean;
}

export default function TimeseriesChart({ columns, rows, hidePickers }: Props): JSX.Element {
    const [timeIndex, setTimeIndex] = useState(() => defaultTimeColumn(columns));
    const [seriesIndex, setSeriesIndex] = useState(() =>
        defaultSeriesColumn(columns, rows, defaultTimeColumn(columns))
    );
    const host = useRef<HTMLDivElement>(null);

    // A new result set starts from the defaults again.
    const signature = columns.map((c) => `${c.name}:${c.type}`).join("|");
    useEffect(() => {
        const t = defaultTimeColumn(columns);
        setTimeIndex(t);
        setSeriesIndex(defaultSeriesColumn(columns, rows, t));
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [signature]);

    const series = useMemo(() => {
        const timeColumn = columns[timeIndex];
        const valueColumn = columns[seriesIndex];
        if (!timeColumn || !valueColumn) return undefined;
        const pairs: [number, number | null][] = [];
        for (const row of rows) {
            const t = toChartNumber(row[timeIndex], timeColumn.type);
            if (t === null) continue;
            pairs.push([t, toChartNumber(row[seriesIndex], valueColumn.type)]);
        }
        pairs.sort((a, b) => a[0] - b[0]);
        const x = pairs.map((p) => p[0]);
        const y = pairs.map((p) => p[1]);
        return downsampleSeries(x, y);
    }, [columns, rows, timeIndex, seriesIndex]);

    useEffect(() => {
        const element = host.current;
        if (!element || !series || series.x.length === 0) return undefined;
        const isTime = series.x.some((v) => Math.abs(v) > 1e9);
        const width = Math.max(element.clientWidth, 300);
        const plot = new uPlot(
            {
                width,
                height: Math.max(Math.min(element.clientHeight || 320, 600), 240),
                scales: { x: { time: isTime } },
                series: [
                    {},
                    {
                        label: columns[seriesIndex]?.name ?? "",
                        stroke: "#0972d3",
                        width: 1.5,
                        spanGaps: false,
                    },
                ],
            },
            [series.x, series.y] as uPlot.AlignedData,
            element
        );
        const observer =
            typeof ResizeObserver !== "undefined"
                ? new ResizeObserver(() =>
                      plot.setSize({
                          width: Math.max(element.clientWidth, 300),
                          height: plot.height,
                      })
                  )
                : undefined;
        observer?.observe(element);
        return () => {
            observer?.disconnect();
            plot.destroy();
        };
    }, [series, columns, seriesIndex]);

    const selectStyle: React.CSSProperties = { marginLeft: "4px", marginRight: "12px" };
    const numeric = columns.map((c, i) => isNumeric(c, i, rows));

    return (
        <div style={{ width: "100%", height: "100%", display: "flex", flexDirection: "column" }}>
            <div
                style={{
                    padding: "4px 8px",
                    color: "var(--vams-text-primary)",
                    display: hidePickers ? "none" : undefined,
                }}
            >
                <label>
                    Time
                    <select
                        aria-label="Time column"
                        style={selectStyle}
                        value={timeIndex}
                        onChange={(e) => setTimeIndex(Number(e.target.value))}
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
                        style={selectStyle}
                        value={seriesIndex}
                        onChange={(e) => setSeriesIndex(Number(e.target.value))}
                    >
                        {columns.map((c, i) =>
                            numeric[i] && i !== timeIndex ? (
                                <option key={`${c.name}-${i}`} value={i}>
                                    {c.name}
                                </option>
                            ) : null
                        )}
                    </select>
                </label>
            </div>
            {series && series.x.length > 0 ? (
                <div
                    ref={host}
                    data-testid="timeseries-chart"
                    style={{ flex: 1, minHeight: 240 }}
                />
            ) : (
                <div style={{ padding: "12px 16px" }}>
                    There is no numeric column to draw against the time column.
                </div>
            )}
        </div>
    );
}
