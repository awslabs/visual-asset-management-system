/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import Container from "@cloudscape-design/components/container";
import Header from "@cloudscape-design/components/header";
import Select from "@cloudscape-design/components/select";
import SpaceBetween from "@cloudscape-design/components/space-between";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import { useAllowedRoutes } from "../../../features/orchestration/permissions/useAllowedRoutes";
import { routeDisabledReason } from "../../../features/orchestration/permissions/routeDisabledReason";
import {
    createPlayheadClock,
    type PlayheadClock,
    type PlayheadRange,
} from "../../../visualizerPlugin/core/playheadClock";
import { PlayheadProvider } from "../../../visualizerPlugin/core/playheadContext";
import { lazyWithRetry } from "../../../utils/chunkLoadRecovery";
import {
    getAssetDataCatalogSchema,
    listRos2Jobs,
    type DataCatalogSchemaTable,
    type DataCatalogStatus,
    type Ros2Job,
} from "../api/assetDataCatalogAPIService";
import { DATA_CATALOG_API_ROUTES, ROS2_JOBS_DENIED_MESSAGE } from "../constants";
import type { DataCatalogScope } from "../DataCatalogPanel";
import { hasPlottableTimeAxis } from "../timeSeriesColumns";
import CameraPane from "./CameraPane";
import PlaybackControls from "./PlaybackControls";
import PointCloudPane from "./PointCloudPane";

const TimeSeriesView = lazyWithRetry(() => import("../TimeSeriesView"), { storage: null });

/** Reduced motion makes the clock tick twice a second instead of every animation frame. */
export const REDUCED_MOTION_TICK_MS = 500;

export const NO_TABLE_TEXT = "No table of this asset has a time column and a number to plot.";

const FINISHED = ["succeeded", "capped"];

/** The finished jobs of one kind, newest first (the list route's own order). */
export function finishedJobs(jobs: readonly Ros2Job[], kind: string): Ros2Job[] {
    return jobs.filter((j) => j.kind === kind && FINISHED.includes(j.state));
}

const jobOption = (job: Ros2Job) => ({
    value: job.jobId,
    label: `${job.createdAt} ${job.relativeFileKey}`,
    description:
        job.outputCount !== undefined
            ? `${job.outputCount.toLocaleString("en-US")} files`
            : undefined,
});

/** The union of the extents the panes reported, or null when none has data. */
export function unionRange(extents: Record<string, PlayheadRange | null>): PlayheadRange | null {
    let out: PlayheadRange | null = null;
    for (const range of Object.values(extents)) {
        if (!range) continue;
        out = out
            ? {
                  start: range.start < out.start ? range.start : out.start,
                  end: range.end > out.end ? range.end : out.end,
              }
            : { ...range };
    }
    return out;
}

const prefersReducedMotion = (): boolean =>
    typeof window !== "undefined" &&
    typeof window.matchMedia === "function" &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches;

export interface PlaybackHostProps {
    databaseId: string;
    assetId: string;
    catalogStatus: DataCatalogStatus;
    isDistributable?: boolean;
    isActive: boolean;
    /** For tests: a clock to use instead of making one. */
    clock?: PlayheadClock;
}

/**
 * The Playback view: one shared clock (epoch nanoseconds), a play and pause control, speed 0.25x
 * to 8x and a scrub bar, over three panes: the time-series chart, the camera frame and the point
 * cloud at or before the playhead. Each pane loads through the routes it already uses, shows its
 * own empty or error line, and a pane that fails does not stop the others. Nothing here decides
 * who may see what: the API answers each read.
 */
export default function PlaybackHost({
    databaseId,
    assetId,
    catalogStatus,
    isDistributable,
    isActive,
    clock: clockProp,
}: PlaybackHostProps): JSX.Element {
    const reducedMotion = useMemo(prefersReducedMotion, []);
    const ownClock = useMemo(
        () =>
            clockProp ??
            createPlayheadClock({ minTickMs: reducedMotion ? REDUCED_MOTION_TICK_MS : 0 }),
        [clockProp, reducedMotion]
    );
    useEffect(
        () => () => {
            if (!clockProp) ownClock.dispose();
        },
        [ownClock, clockProp]
    );

    // A hidden view or browser tab stops the clock, so the panes stop fetching and decoding for nobody.
    useEffect(() => {
        if (!isActive) ownClock.pause("playback-host");
    }, [isActive, ownClock]);
    useEffect(() => {
        const onVisibility = () => {
            if (document.visibilityState === "hidden") ownClock.pause("playback-host");
        };
        document.addEventListener("visibilitychange", onVisibility);
        return () => document.removeEventListener("visibilitychange", onVisibility);
    }, [ownClock]);

    const { loading, failed, can } = useAllowedRoutes({ databaseId, assetId });
    const listReason = routeDisabledReason(
        loading,
        failed,
        can("GET", DATA_CATALOG_API_ROUTES.ros2Jobs),
        ROS2_JOBS_DENIED_MESSAGE
    );

    const [jobs, setJobs] = useState<Ros2Job[] | undefined>();
    const [jobsError, setJobsError] = useState<string | undefined>();
    const [cameraJob, setCameraJob] = useState<string | undefined>();
    const [cloudJob, setCloudJob] = useState<string | undefined>();
    const [tables, setTables] = useState<DataCatalogSchemaTable[] | undefined>();
    const [tableName, setTableName] = useState<string | undefined>();
    const [schemaError, setSchemaError] = useState<string | undefined>();
    const opened = useRef(false);

    const readJobs = useCallback(async () => {
        setJobsError(undefined);
        const [ok, body] = await listRos2Jobs(databaseId, assetId);
        if (ok) setJobs(body.jobs);
        else setJobsError(body.message);
    }, [databaseId, assetId]);

    useEffect(() => {
        if (!isActive || opened.current || listReason) return;
        opened.current = true;
        void readJobs();
        void (async () => {
            const [ok, body] = await getAssetDataCatalogSchema(databaseId, assetId);
            if (ok) setTables(body.tables);
            else setSchemaError(body.message);
        })();
    }, [isActive, listReason, readJobs, databaseId, assetId]);

    const cameraJobs = useMemo(() => finishedJobs(jobs ?? [], "camera"), [jobs]);
    const cloudJobs = useMemo(() => finishedJobs(jobs ?? [], "pointCloud"), [jobs]);
    const cameraId = cameraJob ?? cameraJobs[0]?.jobId;
    const cloudId = cloudJob ?? cloudJobs[0]?.jobId;
    const plottable = useMemo(() => (tables ?? []).filter(hasPlottableTimeAxis), [tables]);
    const table = plottable.find((t) => t.table === tableName) ?? plottable[0];

    // The range of the clock is the union of what the panes with their own files report.
    const [extents, setExtents] = useState<Record<string, PlayheadRange | null>>({});
    const report = useCallback(
        (pane: string) => (range: PlayheadRange | null) =>
            setExtents((current) =>
                current[pane] === range || (!range && !current[pane])
                    ? current
                    : { ...current, [pane]: range }
            ),
        []
    );
    const reportCamera = useMemo(() => report("camera"), [report]);
    const reportCloud = useMemo(() => report("cloud"), [report]);
    useEffect(() => {
        const range = unionRange(extents);
        if (range) ownClock.setRange(range, "playback-host");
    }, [extents, ownClock]);

    const scope: DataCatalogScope = {
        kind: "asset",
        databaseId,
        assetId,
        catalogStatus,
        isDistributable,
    };

    return (
        <PlayheadProvider clock={ownClock}>
            <Container
                header={
                    <Header
                        variant="h2"
                        actions={
                            <Button
                                iconName="refresh"
                                onClick={() => void readJobs()}
                                disabled={Boolean(listReason)}
                            >
                                Refresh jobs
                            </Button>
                        }
                    >
                        Playback
                    </Header>
                }
            >
                <SpaceBetween size="m" data-testid="playback-host">
                    {listReason && <Box color="text-body-secondary">{listReason}</Box>}
                    {jobsError && (
                        <StatusIndicator type="error">
                            <span role="alert">{jobsError}</span>
                        </StatusIndicator>
                    )}
                    <PlaybackControls clock={ownClock} reducedMotion={reducedMotion} />
                    <SpaceBetween size="s" direction="horizontal">
                        <JobSelect
                            label="Camera job"
                            jobs={cameraJobs}
                            selected={cameraId}
                            onSelect={setCameraJob}
                        />
                        <JobSelect
                            label="Point cloud job"
                            jobs={cloudJobs}
                            selected={cloudId}
                            onSelect={setCloudJob}
                        />
                        {plottable.length > 1 && (
                            <Select
                                ariaLabel="Chart table"
                                selectedOption={{ value: table?.table, label: table?.table }}
                                options={plottable.map((t) => ({ value: t.table, label: t.table }))}
                                onChange={({ detail }) => setTableName(detail.selectedOption.value)}
                            />
                        )}
                    </SpaceBetween>
                    <section aria-label="Time series" data-testid="playback-timeseries">
                        <Box variant="h3">Time series</Box>
                        <PaneBoundary name="chart">
                            {schemaError && (
                                <StatusIndicator type="error">
                                    <span role="alert">{schemaError}</span>
                                </StatusIndicator>
                            )}
                            {!schemaError && tables && !table && (
                                <Box color="text-body-secondary">{NO_TABLE_TEXT}</Box>
                            )}
                            {table && (
                                <Suspense
                                    fallback={
                                        <StatusIndicator type="loading">
                                            Loading the chart
                                        </StatusIndicator>
                                    }
                                >
                                    <TimeSeriesView
                                        key={table.table}
                                        scope={scope}
                                        table={table}
                                        clock={ownClock}
                                    />
                                </Suspense>
                            )}
                        </PaneBoundary>
                    </section>
                    <PaneBoundary name="camera">
                        <CameraPane
                            clock={ownClock}
                            databaseId={databaseId}
                            assetId={assetId}
                            jobId={cameraId}
                            onExtent={reportCamera}
                        />
                    </PaneBoundary>
                    <PaneBoundary name="point cloud">
                        <PointCloudPane
                            clock={ownClock}
                            databaseId={databaseId}
                            assetId={assetId}
                            jobId={cloudId}
                            onExtent={reportCloud}
                        />
                    </PaneBoundary>
                </SpaceBetween>
            </Container>
        </PlayheadProvider>
    );
}

function JobSelect({
    label,
    jobs,
    selected,
    onSelect,
}: {
    label: string;
    jobs: Ros2Job[];
    selected?: string;
    onSelect(jobId: string): void;
}): JSX.Element | null {
    if (jobs.length < 2) return null;
    const options = jobs.map(jobOption);
    return (
        <Select
            ariaLabel={label}
            selectedOption={options.find((o) => o.value === selected) ?? options[0]}
            options={options}
            onChange={({ detail }) => onSelect(detail.selectedOption.value as string)}
        />
    );
}

/** One pane failing to render must not take the others down. */
export class PaneBoundary extends React.Component<
    { name: string; children?: React.ReactNode },
    { failed: boolean }
> {
    state = { failed: false };
    static getDerivedStateFromError() {
        return { failed: true };
    }
    componentDidCatch() {
        // The pane shows its own line; nothing about the failure is logged here.
    }
    render() {
        if (this.state.failed)
            return (
                <StatusIndicator type="error">
                    <span role="alert">{`The ${this.props.name} pane failed. The other panes still work.`}</span>
                </StatusIndicator>
            );
        return this.props.children;
    }
}
