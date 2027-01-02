/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import Select from "@cloudscape-design/components/select";
import Slider from "@cloudscape-design/components/slider";
import SpaceBetween from "@cloudscape-design/components/space-between";
import {
    formatEpochNs,
    SPEED_STEPS,
    type PlayheadClock,
} from "../../../visualizerPlugin/core/playheadClock";
import { usePlayheadState } from "../../../visualizerPlugin/core/playheadContext";

/** The scrub bar has this many steps over the range. */
export const SCRUB_STEPS = 1000;
export const SCRUB_SOURCE = "playback-controls";
export const NO_RANGE_TEXT =
    "No pane has data with times yet, so the controls are off. Choose a finished job or a table.";

const speedLabel = (speed: number) => `${speed}x`;

/** Where a time lies in the range, 0 to SCRUB_STEPS. Exact in nanoseconds (bigint arithmetic). */
export function scrubPosition(time: bigint, start: bigint, end: bigint): number {
    const span = end - start;
    if (span <= 0n) return 0;
    const at = ((time - start) * BigInt(SCRUB_STEPS)) / span;
    return Number(at < 0n ? 0n : at > BigInt(SCRUB_STEPS) ? BigInt(SCRUB_STEPS) : at);
}

/** The time of a scrub position. */
export function scrubTime(position: number, start: bigint, end: bigint): bigint {
    const step = BigInt(Math.min(SCRUB_STEPS, Math.max(0, Math.round(position))));
    return start + ((end - start) * step) / BigInt(SCRUB_STEPS);
}

export interface PlaybackControlsProps {
    clock: PlayheadClock;
    /** The host raised the tick interval because the user asked for reduced motion. */
    reducedMotion: boolean;
}

/** Play and pause, speed 0.25x to 8x, a scrub bar and the playhead time, for one shared clock. */
export default function PlaybackControls({
    clock,
    reducedMotion,
}: PlaybackControlsProps): JSX.Element {
    const state = usePlayheadState(clock);
    const range = state?.range ?? null;
    const speeds = SPEED_STEPS.map((s) => ({ value: String(s), label: speedLabel(s) }));
    const selected =
        speeds.find((o) => Number(o.value) === state?.speed) ??
        speeds.find((o) => Number(o.value) === 1) ??
        speeds[0];
    return (
        <SpaceBetween size="xs" data-testid="playback-controls">
            <SpaceBetween size="s" direction="horizontal" alignItems="center">
                <Button
                    iconName={state?.playing ? "pause" : "caret-right-filled"}
                    onClick={() =>
                        state?.playing ? clock.pause(SCRUB_SOURCE) : clock.play(SCRUB_SOURCE)
                    }
                    disabled={!range}
                    ariaLabel={state?.playing ? "Pause playback" : "Play"}
                    data-testid="playback-play"
                >
                    {state?.playing ? "Pause" : "Play"}
                </Button>
                <Select
                    ariaLabel="Playback speed"
                    selectedOption={selected}
                    options={speeds}
                    onChange={({ detail }) =>
                        clock.setSpeed(Number(detail.selectedOption.value), SCRUB_SOURCE)
                    }
                    disabled={!range}
                />
                <Box data-testid="playback-time" variant="code">
                    {range && state ? formatEpochNs(state.time) : "-"}
                </Box>
            </SpaceBetween>
            {range && state ? (
                <div data-testid="playback-scrub">
                    <Slider
                        min={0}
                        max={SCRUB_STEPS}
                        step={1}
                        value={scrubPosition(state.time, range.start, range.end)}
                        onChange={({ detail }) =>
                            clock.seek(
                                scrubTime(detail.value, range.start, range.end),
                                SCRUB_SOURCE
                            )
                        }
                        ariaLabel="Playhead position"
                        valueFormatter={() => formatEpochNs(state.time)}
                        hideFillLine
                    />
                </div>
            ) : (
                <Box color="text-body-secondary" data-testid="playback-no-range">
                    {NO_RANGE_TEXT}
                </Box>
            )}
            {reducedMotion && (
                <Box color="text-body-secondary" fontSize="body-s">
                    Reduced motion is on, so playback steps twice a second.
                </Box>
            )}
        </SpaceBetween>
    );
}
