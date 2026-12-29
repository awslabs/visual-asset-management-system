/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useCallback, useSyncExternalStore } from "react";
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
    const onSlide = useCallback((event: React.ChangeEvent<HTMLInputElement>) => {
        const current = getTrajectory();
        if (!current) return;
        const step = Number(event.target.value);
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
                maxWidth: "min(560px, 70%)",
                color: "white",
                fontSize: "12px",
                backgroundColor: "rgba(0,0,0,0.75)",
                padding: "8px 10px",
                borderRadius: "4px",
                zIndex: 1010,
            }}
        >
            <label style={{ display: "flex", gap: "6px", alignItems: "center" }}>
                <input
                    type="checkbox"
                    checked={visible}
                    onChange={(event) => setTrajectoryVisible(event.target.checked)}
                    data-testid="trajectory-overlay-toggle"
                />
                Show path
            </label>
            <div data-testid="trajectory-overlay-summary" style={{ margin: "4px 0" }}>
                {summary}
            </div>
            <label style={{ display: "block" }}>
                <span style={{ marginRight: "6px" }}>
                    {shared ? "Time cursor (follows the playhead)" : "Time cursor"}
                </span>
                <input
                    type="range"
                    min={0}
                    max={SLIDER_STEPS}
                    step={1}
                    value={step}
                    onChange={onSlide}
                    disabled={shared || !visible}
                    aria-label="Trajectory time cursor"
                    aria-valuetext={cursor === "" ? "not set" : `${step / 10} percent of the path`}
                    data-testid="trajectory-overlay-cursor"
                    style={{ width: "100%" }}
                />
            </label>
        </div>
    );
}
