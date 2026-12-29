/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import type { LasPoints } from "./lasReader";

export interface CloudView {
    /** Turn about the vertical axis, radians. */
    yaw: number;
    /** Tilt from the top view (0) to the side view (PI/2), radians. */
    pitch: number;
    /** 1 fits the cloud in the canvas. */
    zoom: number;
}

export const DEFAULT_CLOUD_VIEW: CloudView = { yaw: 0, pitch: 0.6, zoom: 1 };
export const MIN_ZOOM = 0.25;
export const MAX_ZOOM = 16;

const clamp = (value: number, low: number, high: number): number =>
    Math.min(high, Math.max(low, value));

/** A view moved by a step; yaw wraps, pitch and zoom stay in range. */
export function moveView(
    view: CloudView,
    change: { yaw?: number; pitch?: number; zoomFactor?: number }
): CloudView {
    return {
        yaw: (view.yaw + (change.yaw ?? 0)) % (2 * Math.PI),
        pitch: clamp(view.pitch + (change.pitch ?? 0), 0, Math.PI / 2),
        zoom: clamp(view.zoom * (change.zoomFactor ?? 1), MIN_ZOOM, MAX_ZOOM),
    };
}

export interface Projected {
    /** Pixel x, pixel y and a 0 to 1 height value for each point, three numbers per point. */
    data: Float32Array;
    count: number;
}

/**
 * Orthographic projection of the cloud into a width by height canvas. The scale fits the cloud's
 * largest extent; points outside the canvas are dropped. The third number of a point is its height
 * as a 0 to 1 share of the cloud's height range (0.5 when the cloud is flat).
 */
export function projectCloud(
    cloud: LasPoints,
    view: CloudView,
    width: number,
    height: number
): Projected {
    const out = new Float32Array(cloud.count * 3);
    if (cloud.count === 0 || width <= 0 || height <= 0)
        return { data: out.subarray(0, 0), count: 0 };
    // `xyz` is relative to `origin`, so the middle of the cloud in those coordinates is the bounds' middle less it.
    const origin = cloud.origin ?? [0, 0, 0];
    const centre = [0, 1, 2].map((i) => (cloud.min[i] + cloud.max[i]) / 2 - origin[i]);
    const extent = Math.max(
        cloud.max[0] - cloud.min[0],
        cloud.max[1] - cloud.min[1],
        cloud.max[2] - cloud.min[2],
        1e-9
    );
    const scale = (Math.min(width, height) * 0.45 * view.zoom) / (extent / 2);
    const cosYaw = Math.cos(view.yaw);
    const sinYaw = Math.sin(view.yaw);
    const cosPitch = Math.cos(view.pitch);
    const sinPitch = Math.sin(view.pitch);
    const zRange = cloud.max[2] - cloud.min[2];
    let kept = 0;
    for (let i = 0; i < cloud.count; i++) {
        const x = cloud.xyz[i * 3] - centre[0];
        const y = cloud.xyz[i * 3 + 1] - centre[1];
        const z = cloud.xyz[i * 3 + 2] - centre[2];
        const rx = x * cosYaw - y * sinYaw;
        const ry = x * sinYaw + y * cosYaw;
        const screenX = width / 2 + rx * scale;
        // Top view (pitch 0) shows ry up the screen; a side view shows z up the screen.
        const screenY = height / 2 - (ry * cosPitch + z * sinPitch) * scale;
        if (!(screenX >= 0 && screenX < width && screenY >= 0 && screenY < height)) continue;
        out[kept * 3] = screenX;
        out[kept * 3 + 1] = screenY;
        out[kept * 3 + 2] =
            zRange > 0 ? (cloud.xyz[i * 3 + 2] - (cloud.min[2] - origin[2])) / zRange : 0.5;
        kept += 1;
    }
    return { data: out.subarray(0, kept * 3), count: kept };
}

/** A fill colour for a 0 to 1 height: blue (low) to red (high). */
export const heightColour = (t: number): string =>
    `hsl(${Math.round(240 - 240 * clamp(t, 0, 1))}, 80%, 55%)`;

/** The cloud as text for a reader who cannot see the canvas. */
export function describeCloud(cloud: LasPoints, shownOf: number): string {
    const f = (n: number) => (Math.abs(n) >= 1000 ? n.toExponential(2) : n.toFixed(2));
    const total = cloud.total.toLocaleString("en-US");
    const drawn = shownOf.toLocaleString("en-US");
    return (
        `${total} points${cloud.total > cloud.count ? `, ${drawn} drawn` : ""}. ` +
        `X from ${f(cloud.min[0])} to ${f(cloud.max[0])}, Y from ${f(cloud.min[1])} to ${f(
            cloud.max[1]
        )}, ` +
        `Z from ${f(cloud.min[2])} to ${f(cloud.max[2])}.`
    );
}
