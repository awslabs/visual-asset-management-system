/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The data side of the time-series view: a bucketed result becomes aligned series, with gaps left
 * as gaps, a cap on the lines drawn at once, a text summary, the plotted buckets as CSV and an SVG
 * of the plot. Nothing here draws on a canvas or derives a permission.
 */

import { toChartNumber } from "../../visualizerPlugin/viewers/TimeseriesChartViewerPlugin/downsample";
import { locateColumns, type BucketAggregate, type SeriesLayout } from "./bucketAdapter";
import { toCsv } from "./csvExport";

/** The most lines drawn at once; further series are listed and can be switched on. */
export const MAX_VISIBLE_SERIES = 12;

export interface PlotSeries {
    key: string;
    label: string;
    group: string | undefined;
    valuePath: string;
    avg?: (number | null)[];
    min?: (number | null)[];
    max?: (number | null)[];
}

export interface SeriesModel {
    /** Bucket starts in seconds since the epoch, ascending; a gap carries a null point. */
    x: number[];
    series: PlotSeries[];
    /** Distinct buckets that came back (not counting the points that mark a gap). */
    bucketCount: number;
}

const NO_GROUP = "(none)";

/** Inserts a null point after a bucket when the next one starts more than 1.5 widths later. */
function withGaps(x: number[], widthSeconds: number): { x: number[]; at: Map<number, number> } {
    const out: number[] = [];
    const at = new Map<number, number>();
    for (let i = 0; i < x.length; i++) {
        at.set(x[i], out.length);
        out.push(x[i]);
        if (i + 1 < x.length && x[i + 1] - x[i] > widthSeconds * 1.5) {
            out.push(x[i] + widthSeconds);
        }
    }
    return { x: out, at };
}

export function buildSeriesModel(
    result: { columns: { name: string; type: string }[]; rows: unknown[][] },
    layout: SeriesLayout,
    bucketSeconds: number
): SeriesModel | undefined {
    const where = locateColumns(result.columns, layout);
    if (!where) return undefined;
    const bucketType = result.columns[where.bucket].type;
    const times = new Set<number>();
    type Cell = { t: number; group: string; valuePath: string; fn: BucketAggregate; y: number };
    const cells: Cell[] = [];
    const seriesOrder: string[] = [];
    const meta = new Map<string, { group: string | undefined; valuePath: string }>();
    for (const row of result.rows) {
        const t = toChartNumber(row[where.bucket], bucketType);
        if (t === null) continue;
        times.add(t);
        const group = where.group === undefined ? undefined : String(row[where.group] ?? NO_GROUP);
        for (const value of where.values) {
            const key = `${group ?? ""}\u0000${value.path}`;
            if (!meta.has(key)) {
                meta.set(key, { group, valuePath: value.path });
                seriesOrder.push(key);
            }
            for (const [fn, position] of Object.entries(value.at) as [BucketAggregate, number][]) {
                const y = toChartNumber(row[position], result.columns[position].type);
                if (y !== null) cells.push({ t, group: group ?? "", valuePath: value.path, fn, y });
            }
        }
    }
    const sorted = Array.from(times).sort((a, b) => a - b);
    const { x, at } = withGaps(sorted, bucketSeconds);
    const byKey = new Map<string, PlotSeries>();
    const valueCount = where.values.length;
    seriesOrder.sort((a, b) => a.localeCompare(b));
    for (const key of seriesOrder) {
        const info = meta.get(key)!;
        const label =
            info.group === undefined
                ? info.valuePath
                : valueCount > 1
                ? `${info.group} / ${info.valuePath}`
                : info.group;
        byKey.set(key, { key, label, group: info.group, valuePath: info.valuePath });
    }
    for (const cell of cells) {
        const series = byKey.get(
            `${where.group === undefined ? "" : cell.group}\u0000${cell.valuePath}`
        );
        if (!series) continue;
        const column = (series[cell.fn] ??= new Array<number | null>(x.length).fill(null));
        column[at.get(cell.t) as number] = cell.y;
    }
    return {
        x,
        series: seriesOrder.map((key) => byKey.get(key)!),
        bucketCount: sorted.length,
    };
}

/** The keys drawn when nothing was chosen: the first `MAX_VISIBLE_SERIES`. */
export const defaultVisible = (model: SeriesModel): string[] =>
    model.series.slice(0, MAX_VISIBLE_SERIES).map((s) => s.key);

/** The range of every plotted value, for the summary and the axis. */
function extent(series: PlotSeries[]): { min: number; max: number } | undefined {
    let min = Infinity;
    let max = -Infinity;
    for (const s of series) {
        for (const column of [s.avg, s.min, s.max]) {
            for (const v of column ?? []) {
                if (v === null) continue;
                if (v < min) min = v;
                if (v > max) max = v;
            }
        }
    }
    return min <= max ? { min, max } : undefined;
}

const isoOf = (seconds: number): string => new Date(seconds * 1000).toISOString();

/** The text alternative of the plot: how many lines, the range and each line's lowest and highest. */
export function summaryText(model: SeriesModel, visibleKeys: string[], unitLabel: string): string {
    const shown = model.series.filter((s) => visibleKeys.includes(s.key));
    if (model.bucketCount === 0 || shown.length === 0) return "No buckets to show.";
    const real = model.x.filter((_, i) => shown.some((s) => hasPoint(s, i)));
    const first = real[0];
    const last = real[real.length - 1];
    const lines = shown.map((s) => {
        const e = extent([s]);
        return e
            ? `${s.label}: lowest ${formatValue(e.min)}, highest ${formatValue(e.max)}`
            : `${s.label}: no values`;
    });
    return `${shown.length} ${shown.length === 1 ? "line" : "lines"} of ${
        model.bucketCount
    } buckets of ${unitLabel}, from ${isoOf(first)} to ${isoOf(last)} UTC. ${lines.join("; ")}.`;
}

const hasPoint = (s: PlotSeries, i: number): boolean =>
    (s.avg?.[i] ?? s.min?.[i] ?? s.max?.[i] ?? null) !== null;

/** A number as exact text for a tooltip or the table (no rounding beyond double precision). */
export const formatValue = (value: number | null | undefined): string =>
    value === null || value === undefined ? "-" : String(value);

/** The plotted buckets as CSV: one row per bucket and line, only for lines drawn. */
export function plottedCsv(model: SeriesModel, visibleKeys: string[]): string {
    const rows: unknown[][] = [];
    for (const s of model.series) {
        if (!visibleKeys.includes(s.key)) continue;
        model.x.forEach((t, i) => {
            if (!hasPoint(s, i)) return;
            rows.push([
                isoOf(t),
                s.label,
                s.avg?.[i] ?? null,
                s.min?.[i] ?? null,
                s.max?.[i] ?? null,
            ]);
        });
    }
    return toCsv(
        [
            { name: "bucket_start_utc", type: "string" },
            { name: "series", type: "string" },
            { name: "avg", type: "double" },
            { name: "min", type: "double" },
            { name: "max", type: "double" },
        ],
        rows
    );
}

const escapeXml = (text: string): string =>
    text.replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

/** A standalone SVG of the plot: one polyline per line, a min-max band, the axes' end labels. */
export function plotSvg(
    model: SeriesModel,
    visibleKeys: string[],
    colors: string[],
    size = { width: 960, height: 360 }
): string {
    const shown = model.series.filter((s) => visibleKeys.includes(s.key));
    const e = extent(shown);
    const pad = { left: 70, right: 16, top: 16, bottom: 36 };
    const w = size.width - pad.left - pad.right;
    const h = size.height - pad.top - pad.bottom;
    const x0 = model.x[0];
    const x1 = model.x[model.x.length - 1];
    const sx = (t: number) => pad.left + (x1 === x0 ? w / 2 : ((t - x0) / (x1 - x0)) * w);
    const lo = e?.min ?? 0;
    const hi = e?.max ?? 1;
    const sy = (v: number) => pad.top + (hi === lo ? h / 2 : h - ((v - lo) / (hi - lo)) * h);
    const parts: string[] = [
        `<svg xmlns="http://www.w3.org/2000/svg" width="${size.width}" height="${size.height}" viewBox="0 0 ${size.width} ${size.height}" role="img">`,
        `<rect width="100%" height="100%" fill="#ffffff"/>`,
        `<rect x="${pad.left}" y="${pad.top}" width="${w}" height="${h}" fill="none" stroke="#9ba7b6"/>`,
    ];
    shown.forEach((s, index) => {
        const color = colors[index % colors.length] ?? "#0972d3";
        const path = (column: (number | null)[] | undefined) => {
            let d = "";
            let pen = false;
            column?.forEach((v, i) => {
                if (v === null) {
                    pen = false;
                    return;
                }
                d += `${pen ? "L" : "M"}${sx(model.x[i]).toFixed(1)} ${sy(v).toFixed(1)}`;
                pen = true;
            });
            return d;
        };
        if (s.min && s.max) {
            const upper: string[] = [];
            const lower: string[] = [];
            model.x.forEach((t, i) => {
                const a = s.max![i];
                const b = s.min![i];
                if (a === null || b === null) return;
                upper.push(`${sx(t).toFixed(1)} ${sy(a).toFixed(1)}`);
                lower.unshift(`${sx(t).toFixed(1)} ${sy(b).toFixed(1)}`);
            });
            if (upper.length > 0) {
                parts.push(
                    `<polygon points="${[...upper, ...lower].join(
                        " "
                    )}" fill="${color}" fill-opacity="0.15"/>`
                );
            }
        }
        const line = path(s.avg ?? s.max ?? s.min);
        if (line) {
            const dash = index % 4 === 0 ? "" : ` stroke-dasharray="${[0, 6, 2, 10][index % 4]} 3"`;
            parts.push(
                `<path d="${line}" fill="none" stroke="${color}" stroke-width="1.5"${dash}/>`
            );
        }
    });
    const label = (x: number, y: number, text: string, anchor = "start") =>
        `<text x="${x}" y="${y}" font-size="11" text-anchor="${anchor}" fill="#414d5c">${escapeXml(
            text
        )}</text>`;
    parts.push(label(pad.left - 6, pad.top + 10, formatValue(hi), "end"));
    parts.push(label(pad.left - 6, pad.top + h, formatValue(lo), "end"));
    parts.push(label(pad.left, size.height - 18, isoOf(x0)));
    parts.push(label(size.width - pad.right, size.height - 18, isoOf(x1), "end"));
    shown.forEach((s, index) => {
        parts.push(
            `<text x="${pad.left + 120 * index}" y="${size.height - 4}" font-size="11" fill="${
                colors[index % colors.length] ?? "#0972d3"
            }">${escapeXml(s.label)}</text>`
        );
    });
    parts.push("</svg>");
    return parts.join("");
}
