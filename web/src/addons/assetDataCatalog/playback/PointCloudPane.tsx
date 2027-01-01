/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useEffect, useMemo, useRef, useState } from "react";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import SpaceBetween from "@cloudscape-design/components/space-between";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import {
    formatEpochNs,
    type PlayheadClock,
    type PlayheadRange,
} from "../../../visualizerPlugin/core/playheadClock";
import {
    DEFAULT_CLOUD_VIEW,
    describeCloud,
    heightColour,
    moveView,
    projectCloud,
    type CloudView,
} from "./cloudProjection";
import { fetchJobFile } from "./jobOutputs";
import { LAS_REFUSAL_TEXT, LasRefused, MAX_LAS_BYTES, readLas, type LasPoints } from "./lasReader";
import { extentOf } from "./playbackIndex";
import { IndexNotes, IndexStatus, TopicSelect } from "./PaneParts";
import { useFollowedFile } from "./useFollowedFile";
import { useJobFileIndex } from "./useJobFileIndex";

/** At most this many parsed clouds stay in memory. */
export const CLOUD_CACHE_CLOUDS = 4;
/** A cloud load starts at most twice a second while the playhead moves. */
export const CLOUD_MIN_INTERVAL_MS = 500;
/** How far a pointer drag of one pixel turns the cloud. */
export const DRAG_RADIANS_PER_PIXEL = Math.PI / 360;
const KEY_STEP = Math.PI / 18;
export const CANVAS_WIDTH = 480;
export const CANVAS_HEIGHT = 320;

export const NO_CLOUD_TEXT = "No point cloud at or before this time.";
export const NO_CLOUDS_TEXT = "This job wrote no point clouds.";
export const CLOUD_KEYS_HELP =
    "Arrow keys turn the cloud, Page Up and Page Down tilt it, plus and minus zoom, 0 resets.";

export interface PointCloudPaneProps {
    clock: PlayheadClock;
    databaseId: string;
    assetId: string;
    jobId?: string;
    onExtent(range: PlayheadRange | null): void;
}

const failureText = (error: unknown): string => {
    if (error instanceof LasRefused)
        return LAS_REFUSAL_TEXT[error.reason] ?? "This cloud cannot be previewed.";
    return error instanceof Error && error.message
        ? error.message
        : "The cloud could not be loaded.";
};

/** The point cloud at or before the playhead, from a finished point cloud job's LAS output. */
export default function PointCloudPane({
    clock,
    databaseId,
    assetId,
    jobId,
    onExtent,
}: PointCloudPaneProps): JSX.Element {
    const indexState = useJobFileIndex("pointCloud", databaseId, assetId, jobId);
    const index = indexState.phase === "ready" ? indexState.index : undefined;
    const [directory, setDirectory] = useState<string | undefined>();
    const topic = index?.topics.find((t) => t.directory === directory) ?? index?.topics[0];
    const [view, setView] = useState<CloudView>(DEFAULT_CLOUD_VIEW);
    const canvas = useRef<HTMLCanvasElement>(null);

    useEffect(() => {
        onExtent(index ? extentOf(index.topics) : null);
        return () => onExtent(null);
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [index]);

    const { frame, state } = useFollowedFile<LasPoints>(clock, topic, {
        minIntervalMs: CLOUD_MIN_INTERVAL_MS,
        cacheLimit: CLOUD_CACHE_CLOUDS,
        load: async (path, signal) =>
            readLas(
                await fetchJobFile(
                    databaseId,
                    assetId,
                    jobId as string,
                    path,
                    MAX_LAS_BYTES,
                    signal
                )
            ),
        describeFailure: failureText,
    });
    // While the next cloud loads, the last one stays drawn (only for the same topic).
    const lastCloud = useRef<{ topic?: string; cloud: LasPoints } | null>(null);
    const ready = frame && state.phase === "ready" ? state.value : undefined;
    if (ready) lastCloud.current = { topic: topic?.directory, cloud: ready };
    const cloud =
        ready ??
        (frame && lastCloud.current?.topic === topic?.directory
            ? lastCloud.current?.cloud
            : undefined);

    const projected = useMemo(
        () => (cloud ? projectCloud(cloud, view, CANVAS_WIDTH, CANVAS_HEIGHT) : undefined),
        [cloud, view]
    );
    useEffect(() => {
        const context = canvas.current?.getContext?.("2d");
        if (!context) return;
        context.clearRect(0, 0, CANVAS_WIDTH, CANVAS_HEIGHT);
        if (!projected) return;
        for (let i = 0; i < projected.count; i++) {
            context.fillStyle = heightColour(projected.data[i * 3 + 2]);
            context.fillRect(projected.data[i * 3], projected.data[i * 3 + 1], 2, 2);
        }
    }, [projected]);

    const change = (delta: Parameters<typeof moveView>[1]) =>
        setView((current) => moveView(current, delta));
    // Pointer and touch: dragging turns and tilts the cloud, the wheel zooms.
    const drag = useRef<{ x: number; y: number } | null>(null);
    const onPointerDown = (event: React.PointerEvent) => {
        drag.current = { x: event.clientX, y: event.clientY };
        (event.currentTarget as HTMLElement).setPointerCapture?.(event.pointerId);
    };
    const onPointerMove = (event: React.PointerEvent) => {
        if (!drag.current) return;
        const dx = event.clientX - drag.current.x;
        const dy = event.clientY - drag.current.y;
        drag.current = { x: event.clientX, y: event.clientY };
        change({ yaw: dx * DRAG_RADIANS_PER_PIXEL, pitch: dy * DRAG_RADIANS_PER_PIXEL });
    };
    const onPointerEnd = () => {
        drag.current = null;
    };
    const onWheel = (event: React.WheelEvent) =>
        change({ zoomFactor: event.deltaY < 0 ? 1.1 : 0.9 });

    const onKeyDown = (event: React.KeyboardEvent) => {
        const step = KEY_STEP;
        const changes: Record<string, Parameters<typeof moveView>[1]> = {
            ArrowLeft: { yaw: -step },
            ArrowRight: { yaw: step },
            ArrowUp: { pitch: step },
            ArrowDown: { pitch: -step },
            PageUp: { pitch: step },
            PageDown: { pitch: -step },
            "+": { zoomFactor: 1.25 },
            "=": { zoomFactor: 1.25 },
            "-": { zoomFactor: 0.8 },
        };
        if (event.key === "0") {
            event.preventDefault();
            setView(DEFAULT_CLOUD_VIEW);
        } else if (changes[event.key]) {
            event.preventDefault();
            setView((current) => moveView(current, changes[event.key]));
        }
    };

    return (
        <section aria-label="Point clouds" data-testid="playback-cloud">
            <Box variant="h3">Point clouds</Box>
            <IndexStatus state={indexState} jobId={jobId} emptyText={NO_CLOUDS_TEXT} />
            {index && index.topics.length > 0 && (
                <>
                    <IndexNotes state={indexState} />
                    <TopicSelect
                        index={index}
                        selected={topic}
                        onSelect={setDirectory}
                        label="Point cloud topic"
                    />
                    {!frame && (
                        <Box color="text-body-secondary" data-testid="playback-cloud-empty">
                            {NO_CLOUD_TEXT}
                        </Box>
                    )}
                    {frame && state.phase === "loading" && (
                        <StatusIndicator type="loading">Loading the cloud</StatusIndicator>
                    )}
                    {frame && state.phase === "failed" && (
                        <StatusIndicator type="error">
                            <span role="alert">{state.message}</span>
                        </StatusIndicator>
                    )}
                    {cloud && (
                        <>
                            <canvas
                                ref={canvas}
                                width={CANVAS_WIDTH}
                                height={CANVAS_HEIGHT}
                                tabIndex={0}
                                role="group"
                                aria-label={`Point cloud at ${formatEpochNs(
                                    frame!.time
                                )}. ${describeCloud(cloud, cloud.count)} ${CLOUD_KEYS_HELP}`}
                                onKeyDown={onKeyDown}
                                onPointerDown={onPointerDown}
                                onPointerMove={onPointerMove}
                                onPointerUp={onPointerEnd}
                                onPointerCancel={onPointerEnd}
                                onWheel={onWheel}
                                style={{
                                    maxWidth: "100%",
                                    background: "#111",
                                    touchAction: "none",
                                }}
                                data-testid="playback-cloud-canvas"
                            />
                            <Box color="text-body-secondary" fontSize="body-s">
                                {`Cloud time ${formatEpochNs(frame!.time)}. ${describeCloud(
                                    cloud,
                                    cloud.count
                                )}`}
                            </Box>
                            <SpaceBetween size="xs" direction="horizontal">
                                <Button
                                    iconName="angle-left"
                                    ariaLabel="Turn the cloud left"
                                    onClick={() => change({ yaw: -KEY_STEP })}
                                    data-testid="playback-cloud-left"
                                />
                                <Button
                                    iconName="angle-right"
                                    ariaLabel="Turn the cloud right"
                                    onClick={() => change({ yaw: KEY_STEP })}
                                    data-testid="playback-cloud-right"
                                />
                                <Button
                                    iconName="angle-up"
                                    ariaLabel="Tilt the cloud up"
                                    onClick={() => change({ pitch: KEY_STEP })}
                                    data-testid="playback-cloud-up"
                                />
                                <Button
                                    iconName="angle-down"
                                    ariaLabel="Tilt the cloud down"
                                    onClick={() => change({ pitch: -KEY_STEP })}
                                    data-testid="playback-cloud-down"
                                />
                                <Button
                                    iconName="zoom-in"
                                    ariaLabel="Zoom in"
                                    onClick={() => change({ zoomFactor: 1.25 })}
                                    data-testid="playback-cloud-zoom-in"
                                />
                                <Button
                                    iconName="zoom-out"
                                    ariaLabel="Zoom out"
                                    onClick={() => change({ zoomFactor: 0.8 })}
                                    data-testid="playback-cloud-zoom-out"
                                />
                                <Button
                                    onClick={() => setView(DEFAULT_CLOUD_VIEW)}
                                    data-testid="playback-cloud-reset"
                                >
                                    Reset view
                                </Button>
                            </SpaceBetween>
                            <Box color="text-body-secondary" fontSize="body-s">
                                {CLOUD_KEYS_HELP} Drag on the picture to turn it and use the wheel
                                to zoom.
                            </Box>
                            <div
                                data-testid="playback-cloud-legend"
                                style={{ display: "flex", alignItems: "center", gap: 8 }}
                            >
                                <Box fontSize="body-s">Height: low</Box>
                                <div
                                    aria-hidden="true"
                                    style={{
                                        width: 120,
                                        height: 10,
                                        background: `linear-gradient(to right, ${heightColour(
                                            0
                                        )}, ${heightColour(0.5)}, ${heightColour(1)})`,
                                    }}
                                />
                                <Box fontSize="body-s">high</Box>
                            </div>
                        </>
                    )}
                </>
            )}
        </section>
    );
}
