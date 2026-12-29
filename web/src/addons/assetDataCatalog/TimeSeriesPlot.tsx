/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, {
    forwardRef,
    useEffect,
    useImperativeHandle,
    useMemo,
    useRef,
    useState,
} from "react";
import uPlot from "uplot";
import "uplot/dist/uPlot.min.css";
import {
    colorChartsPaletteCategorical1,
    colorChartsPaletteCategorical10,
    colorChartsPaletteCategorical11,
    colorChartsPaletteCategorical12,
    colorChartsPaletteCategorical2,
    colorChartsPaletteCategorical3,
    colorChartsPaletteCategorical4,
    colorChartsPaletteCategorical5,
    colorChartsPaletteCategorical6,
    colorChartsPaletteCategorical7,
    colorChartsPaletteCategorical8,
    colorChartsPaletteCategorical9,
} from "@cloudscape-design/design-tokens";
import {
    CHART_SURFACE_STYLE,
    CHART_TOKENS,
    resolveColor,
} from "../../visualizerPlugin/viewers/TimeseriesChartViewerPlugin/chartTheme";
import { formatValue, type PlotSeries, type SeriesModel } from "./timeSeriesModel";
import {
    nsToSeconds,
    secondsToNs,
    type PlayheadClock,
    type PlayheadState,
} from "../../visualizerPlugin/core/playheadClock";

export const SERIES_PALETTE = [
    colorChartsPaletteCategorical1,
    colorChartsPaletteCategorical2,
    colorChartsPaletteCategorical3,
    colorChartsPaletteCategorical4,
    colorChartsPaletteCategorical5,
    colorChartsPaletteCategorical6,
    colorChartsPaletteCategorical7,
    colorChartsPaletteCategorical8,
    colorChartsPaletteCategorical9,
    colorChartsPaletteCategorical10,
    colorChartsPaletteCategorical11,
    colorChartsPaletteCategorical12,
];

/** Colour is not the only cue: each line also gets its own dash pattern. */
export const SERIES_DASHES: (number[] | undefined)[] = [undefined, [6, 3], [2, 3], [8, 3, 2, 3]];
export const dashOf = (index: number): number[] | undefined =>
    SERIES_DASHES[index % SERIES_DASHES.length];

/** A colour with an alpha, for the min-max band. */
export function withAlpha(color: string, alpha: number): string {
    const rgb = /^rgba?\((\d+),\s*(\d+),\s*(\d+)/i.exec(color);
    if (rgb) return `rgba(${rgb[1]}, ${rgb[2]}, ${rgb[3]}, ${alpha})`;
    const hex = /^#([0-9a-f]{6})$/i.exec(color);
    if (hex) {
        const n = parseInt(hex[1], 16);
        return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${alpha})`;
    }
    return color;
}

export interface PlotHandle {
    /** The plot as a PNG, or null when the canvas cannot be read. */
    toPng(): Promise<Blob | null>;
    /** The colours of the lines drawn, in order (for the legend and the SVG). */
    colors(): string[];
}

interface Props {
    model: SeriesModel;
    visibleKeys: string[];
    /** The time window shown, in milliseconds since the epoch. */
    view: { from: number; to: number };
    /** The user selected a span on the plot (a drag), wheel-zoomed or used a key. */
    onZoom(fromMs: number, toMs: number): void;
    ariaLabel: string;
    /**
     * The page's shared playhead (#3274). The plot draws its time as a cursor line, and a click
     * on the plot or the arrow keys move it. Absent: the plot is unchanged.
     */
    clock?: PlayheadClock | null;
}

/** The id the plot publishes under, so it can ignore its own echo. */
export const PLAYHEAD_SOURCE = "timeseries";

const formatTime = (seconds: number): string => new Date(seconds * 1000).toISOString();

const TimeSeriesPlot = forwardRef<PlotHandle, Props>(function TimeSeriesPlot(
    { model, visibleKeys, view, onZoom, ariaLabel, clock },
    ref
) {
    const host = useRef<HTMLDivElement>(null);
    const plotRef = useRef<uPlot | null>(null);
    const zoomRef = useRef(onZoom);
    zoomRef.current = onZoom;
    const [themeVersion, setThemeVersion] = useState(0);
    const [hover, setHover] = useState<{ index: number; left: number; top: number } | null>(null);
    const colorsRef = useRef<string[]>([]);
    const playheadRef = useRef<number | null>(null);
    const seekRef = useRef<((seconds: number) => void) | undefined>(undefined);
    seekRef.current = clock
        ? (seconds: number) => clock.seek(secondsToNs(seconds), PLAYHEAD_SOURCE)
        : undefined;
    const viewRef = useRef(view);
    viewRef.current = view;

    // Moving the playhead redraws the line only: no React state, the plot is not rebuilt.
    useEffect(() => {
        if (!clock) {
            playheadRef.current = null;
            return undefined;
        }
        const read = (state: PlayheadState) => {
            playheadRef.current = state.range ? nsToSeconds(state.time) : null;
        };
        read(clock.getState());
        plotRef.current?.redraw(false, false);
        return clock.subscribe((state) => {
            read(state);
            plotRef.current?.redraw(false, false);
        });
    }, [clock]);

    // The first plot on a page with a clock tells the clock the extent of its data.
    useEffect(() => {
        if (!clock || model.x.length === 0) return;
        const first = model.x[0];
        const last = model.x[model.x.length - 1];
        if (Number.isFinite(first) && Number.isFinite(last) && last >= first)
            clock.setRangeIfUnset(
                { start: secondsToNs(first), end: secondsToNs(last) },
                PLAYHEAD_SOURCE
            );
    }, [clock, model]);

    useEffect(() => {
        const observer = new MutationObserver(() => setThemeVersion((v) => v + 1));
        observer.observe(document.body, { attributes: true, attributeFilter: ["class"] });
        return () => observer.disconnect();
    }, []);

    const shown: PlotSeries[] = useMemo(
        () => model.series.filter((s) => visibleKeys.includes(s.key)),
        [model, visibleKeys]
    );

    useImperativeHandle(
        ref,
        () => ({
            toPng: () =>
                new Promise<Blob | null>((resolve) => {
                    const canvas = host.current?.querySelector("canvas");
                    if (!canvas || typeof canvas.toBlob !== "function") resolve(null);
                    else canvas.toBlob((blob) => resolve(blob), "image/png");
                }),
            colors: () => colorsRef.current,
        }),
        []
    );

    useEffect(() => {
        const element = host.current;
        if (!element || shown.length === 0 || model.x.length === 0) return undefined;
        const text = resolveColor(CHART_TOKENS.text, element);
        const grid = resolveColor(CHART_TOKENS.grid, element);
        const axis = {
            stroke: text,
            grid: { stroke: grid, width: 1 },
            ticks: { stroke: grid, width: 1 },
        };
        const colors = shown.map((_, i) =>
            resolveColor(SERIES_PALETTE[i % SERIES_PALETTE.length], element)
        );
        colorsRef.current = colors;
        const data: (number | null)[][] = [model.x];
        const defs: uPlot.Series[] = [{}];
        const bands: uPlot.Band[] = [];
        shown.forEach((s, i) => {
            const line = s.avg ?? s.max ?? s.min;
            data.push(line ?? []);
            defs.push({
                label: s.label,
                stroke: colors[i],
                width: 1.5,
                dash: dashOf(i),
                spanGaps: false,
                points: { show: false },
            });
            if (s.min && s.max) {
                data.push(s.min, s.max);
                const lower = defs.length;
                defs.push({ label: `${s.label} min`, stroke: "transparent", width: 0 });
                defs.push({ label: `${s.label} max`, stroke: "transparent", width: 0 });
                bands.push({ series: [lower + 1, lower], fill: withAlpha(colors[i], 0.15) });
            }
        });
        const plot = new uPlot(
            {
                axes: [axis, axis],
                width: Math.max(element.clientWidth, 300),
                height: Math.max(Math.min(element.clientHeight || 320, 600), 240),
                legend: { show: false },
                scales: {
                    x: { time: true, range: () => [view.from / 1000, view.to / 1000] },
                },
                series: defs,
                bands,
                cursor: { drag: { x: true, y: false, setScale: false } },
                hooks: {
                    draw: [
                        (u) => {
                            const at = playheadRef.current;
                            if (at === null || !Number.isFinite(at)) return;
                            const x = u.valToPos(at, "x", true);
                            if (x < u.bbox.left || x > u.bbox.left + u.bbox.width) return;
                            const ctx = u.ctx;
                            ctx.save();
                            ctx.strokeStyle = text;
                            ctx.lineWidth = 2 * (window.devicePixelRatio || 1);
                            ctx.setLineDash([]);
                            ctx.beginPath();
                            ctx.moveTo(x, u.bbox.top);
                            ctx.lineTo(x, u.bbox.top + u.bbox.height);
                            ctx.stroke();
                            ctx.restore();
                        },
                    ],
                    setCursor: [
                        (u) => {
                            const index = u.cursor.idx;
                            if (index === null || index === undefined) setHover(null);
                            else
                                setHover({
                                    index,
                                    left: u.cursor.left ?? 0,
                                    top: u.cursor.top ?? 0,
                                });
                        },
                    ],
                    setSelect: [
                        (u) => {
                            if (u.select.width < 4) return;
                            const min = u.posToVal(u.select.left, "x");
                            const max = u.posToVal(u.select.left + u.select.width, "x");
                            u.setSelect({ left: 0, top: 0, width: 0, height: 0 }, false);
                            zoomRef.current(Math.round(min * 1000), Math.round(max * 1000));
                        },
                    ],
                },
            },
            data as uPlot.AlignedData,
            element
        );
        plotRef.current = plot;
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
        // Ctrl or Cmd with the wheel zooms about the pointer; the plain wheel still scrolls the page.
        const onWheel = (event: WheelEvent) => {
            if (!event.ctrlKey && !event.metaKey) return;
            event.preventDefault();
            const rect = (plot.over ?? element).getBoundingClientRect();
            const at = plot.posToVal(event.clientX - rect.left, "x") * 1000;
            const factor = event.deltaY < 0 ? 0.5 : 2;
            zoomRef.current(
                Math.round(at - (at - view.from) * factor),
                Math.round(at + (view.to - at) * factor)
            );
        };
        element.addEventListener("wheel", onWheel, { passive: false });
        // A click (not a drag) moves the shared playhead.
        let downX: number | null = null;
        const over = plot.over ?? element;
        const onDown = (event: MouseEvent) => {
            downX = event.clientX;
        };
        const onClick = (event: MouseEvent) => {
            if (!seekRef.current || downX === null || Math.abs(event.clientX - downX) >= 4) return;
            const rect = over.getBoundingClientRect();
            seekRef.current(plot.posToVal(event.clientX - rect.left, "x"));
        };
        over.addEventListener("mousedown", onDown);
        over.addEventListener("click", onClick);
        return () => {
            over.removeEventListener("mousedown", onDown);
            over.removeEventListener("click", onClick);
            element.removeEventListener("wheel", onWheel);
            observer?.disconnect();
            plot.destroy();
            plotRef.current = null;
        };
    }, [model, shown, view.from, view.to, themeVersion]);

    const onKeyDown = (event: React.KeyboardEvent<HTMLDivElement>) => {
        const seek = seekRef.current;
        if (!seek) return;
        const from = viewRef.current.from / 1000;
        const to = viewRef.current.to / 1000;
        const at = playheadRef.current ?? from;
        const step = (to - from) * (event.shiftKey ? 0.1 : 0.01);
        let next: number | null = null;
        if (event.key === "ArrowLeft") next = at - step;
        else if (event.key === "ArrowRight") next = at + step;
        else if (event.key === "Home") next = from;
        else if (event.key === "End") next = to;
        if (next === null) return;
        event.preventDefault();
        seek(Math.min(to, Math.max(from, next)));
    };
    const tip = hover && model.x[hover.index] !== undefined ? hover : null;
    return (
        <div
            style={{ ...CHART_SURFACE_STYLE, position: "relative", minHeight: 240 }}
            data-testid="timeseries-view-plot"
            tabIndex={clock ? 0 : undefined}
            role={clock ? "group" : undefined}
            aria-label={
                clock
                    ? "Chart with a shared playhead. Left and right arrow keys move it, Shift for larger steps, Home and End go to the window edges."
                    : undefined
            }
            onKeyDown={clock ? onKeyDown : undefined}
        >
            <div ref={host} role="img" aria-label={ariaLabel} style={{ minHeight: 240 }} />
            {tip && (
                <div
                    data-testid="timeseries-tooltip"
                    style={{
                        ...CHART_SURFACE_STYLE,
                        position: "absolute",
                        left: Math.min(tip.left + 60, 9999),
                        top: Math.max(tip.top, 0),
                        border: `1px solid ${CHART_TOKENS.inputBorder}`,
                        borderRadius: 4,
                        padding: "4px 8px",
                        fontSize: 12,
                        pointerEvents: "none",
                        maxWidth: 360,
                    }}
                >
                    <div>{formatTime(model.x[tip.index])} UTC</div>
                    {shown.map((s) => {
                        const avg = s.avg?.[tip.index];
                        const lo = s.min?.[tip.index];
                        const hi = s.max?.[tip.index];
                        if ((avg ?? lo ?? hi ?? null) === null) return null;
                        return (
                            <div key={s.key}>
                                {`${s.label}: ${[
                                    s.avg ? `avg ${formatValue(avg)}` : "",
                                    s.min ? `min ${formatValue(lo)}` : "",
                                    s.max ? `max ${formatValue(hi)}` : "",
                                ]
                                    .filter(Boolean)
                                    .join(", ")}`}
                            </div>
                        );
                    })}
                </div>
            )}
        </div>
    );
});

export default TimeSeriesPlot;
