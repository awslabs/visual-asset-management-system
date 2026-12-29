/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useEffect, useMemo, useRef, useState } from "react";
import Box from "@cloudscape-design/components/box";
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

    const onKeyDown = (event: React.KeyboardEvent) => {
        const step = Math.PI / 18;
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
                                style={{ maxWidth: "100%", background: "#111" }}
                                data-testid="playback-cloud-canvas"
                            />
                            <Box color="text-body-secondary" fontSize="body-s">
                                {`Cloud time ${formatEpochNs(frame!.time)}. ${describeCloud(
                                    cloud,
                                    cloud.count
                                )}`}
                            </Box>
                            <Box color="text-body-secondary" fontSize="body-s">
                                {CLOUD_KEYS_HELP}
                            </Box>
                        </>
                    )}
                </>
            )}
        </section>
    );
}
