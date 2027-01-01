/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useEffect, useState } from "react";
import Box from "@cloudscape-design/components/box";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import {
    formatEpochNs,
    type PlayheadClock,
    type PlayheadRange,
} from "../../../visualizerPlugin/core/playheadClock";
import { frameWithinPixelLimit } from "./imageSize";
import { fetchJobFile } from "./jobOutputs";
import { extentOf } from "./playbackIndex";
import { IndexNotes, IndexStatus, TopicSelect } from "./PaneParts";
import { useFollowedFile } from "./useFollowedFile";
import { useJobFileIndex } from "./useJobFileIndex";

/** At most this many frames stay in memory; the least recently used is released. */
export const CAMERA_CACHE_FRAMES = 12;
/** A frame load starts at most four times a second while the playhead moves. */
export const CAMERA_MIN_INTERVAL_MS = 250;
/** The largest image the pane reads. */
export const MAX_FRAME_BYTES = 32 * 1024 * 1024;

export const FRAME_TOO_LARGE_TEXT =
    "This frame is too large, or is not a readable image, to preview here.";
export const NO_FRAME_TEXT = "No camera frame at or before this time.";
export const NO_CAMERA_FRAMES_TEXT = "This job wrote no camera frames.";

const mimeOf = (path: string): string =>
    path.toLowerCase().endsWith(".jpg") ? "image/jpeg" : "image/png";

export interface CameraPaneProps {
    clock: PlayheadClock;
    databaseId: string;
    assetId: string;
    jobId?: string;
    /** Tells the host the span of this pane's data (null when it has none). */
    onExtent(range: PlayheadRange | null): void;
}

/** The camera frame at or before the playhead, from a finished camera job's output. */
export default function CameraPane({
    clock,
    databaseId,
    assetId,
    jobId,
    onExtent,
}: CameraPaneProps): JSX.Element {
    const indexState = useJobFileIndex("camera", databaseId, assetId, jobId);
    const index = indexState.phase === "ready" ? indexState.index : undefined;
    const [directory, setDirectory] = useState<string | undefined>();
    const topic = index?.topics.find((t) => t.directory === directory) ?? index?.topics[0];

    useEffect(() => {
        onExtent(index ? extentOf(index.topics) : null);
        return () => onExtent(null);
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [index]);

    const { frame, state } = useFollowedFile<string>(clock, topic, {
        minIntervalMs: CAMERA_MIN_INTERVAL_MS,
        cacheLimit: CAMERA_CACHE_FRAMES,
        load: async (path, signal) => {
            const bytes = await fetchJobFile(
                databaseId,
                assetId,
                jobId as string,
                path,
                MAX_FRAME_BYTES,
                signal
            );
            if (!frameWithinPixelLimit(new Uint8Array(bytes)))
                throw new Error(FRAME_TOO_LARGE_TEXT);
            return URL.createObjectURL(new Blob([bytes], { type: mimeOf(path) }));
        },
        release: (url) => URL.revokeObjectURL(url),
        describeFailure: (error) =>
            error instanceof Error && error.message
                ? error.message
                : "The frame could not be loaded.",
    });

    return (
        <section aria-label="Camera images" data-testid="playback-camera">
            <Box variant="h3">Camera images</Box>
            <IndexStatus state={indexState} jobId={jobId} emptyText={NO_CAMERA_FRAMES_TEXT} />
            {index && index.topics.length > 0 && (
                <>
                    <IndexNotes state={indexState} />
                    <TopicSelect
                        index={index}
                        selected={topic}
                        onSelect={setDirectory}
                        label="Camera topic"
                    />
                    <div style={{ minHeight: 160 }}>
                        {!frame && (
                            <Box color="text-body-secondary" data-testid="playback-camera-empty">
                                {NO_FRAME_TEXT}
                            </Box>
                        )}
                        {frame && state.phase === "ready" && (
                            <img
                                src={state.value}
                                alt={`Camera frame of ${
                                    topic?.topic ?? "the topic"
                                } at ${formatEpochNs(frame.time)}`}
                                style={{ maxWidth: "100%", maxHeight: 360 }}
                                data-testid="playback-camera-image"
                            />
                        )}
                        {frame && state.phase === "loading" && (
                            <StatusIndicator type="loading">Loading the frame</StatusIndicator>
                        )}
                        {frame && state.phase === "failed" && (
                            <StatusIndicator type="error">
                                <span role="alert">{state.message}</span>
                            </StatusIndicator>
                        )}
                        {frame && (
                            <Box
                                color="text-body-secondary"
                                fontSize="body-s"
                                data-testid="playback-camera-time"
                            >{`Frame time ${formatEpochNs(frame.time)}`}</Box>
                        )}
                    </div>
                </>
            )}
        </section>
    );
}
