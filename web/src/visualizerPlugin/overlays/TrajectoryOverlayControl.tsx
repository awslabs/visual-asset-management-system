/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useCallback, useSyncExternalStore } from "react";
import Box from "@cloudscape-design/components/box";
import Checkbox from "@cloudscape-design/components/checkbox";
import Container from "@cloudscape-design/components/container";
import Slider from "@cloudscape-design/components/slider";
import SpaceBetween from "@cloudscape-design/components/space-between";
import {
    getTrajectory,
    getTrajectoryVersion,
    isTrajectoryVisible,
    setTrajectoryVisible,
    subscribeTrajectory,
    trajectorySummary,
} from "./trajectoryOverlay";
import {
    followsSharedPlayhead,
    getCursorNs,
    setLocalCursorNs,
    subscribeCursor,
} from "./trajectoryPlayhead";

export const TRAJECTORY_CONTROL_TEST_ID = "trajectory-overlay-control";

/** The slider's steps: one per point would be 5,000 key presses, so it has this many. */
const SLIDER_STEPS = 1000;

/**
 * The control a viewer shows while a trajectory is published: a switch for the path, a text
 * summary (the alternative to the drawn line) and a slider for the time cursor. The slider is
 * inert while a shared playhead drives the cursor. It renders nothing without a path, so a viewer
 * that mounts it is unchanged until something publishes one.
 */
export default function TrajectoryOverlayControl(): JSX.Element | null {
    useSyncExternalStore(subscribeTrajectory, getTrajectoryVersion);
    const cursor = useSyncExternalStore(subscribeCursor, () => getCursorNs()?.toString() ?? "");
    const path = getTrajectory();
    const visible = isTrajectoryVisible();
    const onSlide = useCallback((value: number) => {
        const current = getTrajectory();
        if (!current) return;
        const step = value;
        const first = current.timesNs[0];
        const span = current.timesNs[current.timesNs.length - 1] - first;
        setLocalCursorNs(first + (span * BigInt(step)) / BigInt(SLIDER_STEPS));
    }, []);
    if (!path) return null;

    const first = path.timesNs[0];
    const span = path.timesNs[path.timesNs.length - 1] - first;
    const shared = followsSharedPlayhead();
    let step = 0;
    if (cursor !== "" && span > BigInt(0)) {
        const clamped = BigInt(cursor) < first ? first : BigInt(cursor);
        step = Math.min(SLIDER_STEPS, Number(((clamped - first) * BigInt(SLIDER_STEPS)) / span));
    }
    const summary = trajectorySummary(path);

    // The viewer stacks its own panels over the canvas, so this one keeps its place at the bottom of the viewer; the
    // content is Cloudscape components in a normal flow layout and takes the console theme.
    return (
        <div
            data-testid={TRAJECTORY_CONTROL_TEST_ID}
            role="group"
            aria-label="Trajectory overlay"
            style={{
                position: "absolute",
                bottom: "12px",
                left: "50%",
                transform: "translateX(-50%)",
                width: "min(560px, 70%)",
                zIndex: 1010,
            }}
        >
            <Container>
                <SpaceBetween size="xs">
                    <Checkbox
                        checked={visible}
                        onChange={({ detail }) => setTrajectoryVisible(detail.checked)}
                        data-testid="trajectory-overlay-toggle"
                    >
                        Show path
                    </Checkbox>
                    <Box fontSize="body-s" data-testid="trajectory-overlay-summary">
                        {summary}
                    </Box>
                    {shared && (
                        <Box fontSize="body-s" color="text-body-secondary">
                            Time cursor (follows the playhead)
                        </Box>
                    )}
                    <div data-testid="trajectory-overlay-cursor">
                        <Slider
                            min={0}
                            max={SLIDER_STEPS}
                            step={1}
                            value={step}
                            onChange={({ detail }) => onSlide(detail.value)}
                            disabled={shared || !visible}
                            ariaLabel="Trajectory time cursor"
                            valueFormatter={(value) =>
                                cursor === "" ? "not set" : `${value / 10} percent of the path`
                            }
                            hideFillLine
                        />
                    </div>
                </SpaceBetween>
            </Container>
        </div>
    );
}
