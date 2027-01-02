/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Draws the published trajectory (`trajectoryOverlay.ts`) into a three.js scene: one line per
 * segment, a marker at the time cursor, and an arrow for the heading when the path carries
 * orientations. `THREE` is the viewer's own global (the build loads three.js at run time), so this
 * file imports no three.js and a viewer passes what it has.
 *
 * Coordinates are drawn relative to the first point (the group sits at that point), so a path far
 * from the origin (a map frame in metres) does not lose precision in 32-bit vertex data.
 */

import {
    forwardFromQuaternion,
    getTrajectory,
    indexAtOrBefore,
    isTrajectoryVisible,
    subscribeTrajectory,
    toYUp,
    type TrajectoryPath,
} from "./trajectoryOverlay";
import { getCursorNs, subscribeCursor } from "./trajectoryPlayhead";

export const TRAJECTORY_GROUP_NAME = "vams-trajectory-overlay";
const LINE_COLOR = 0xffb000;
const MARKER_COLOR = 0x00d0ff;

export interface TrajectorySceneHandle {
    /** Removes everything this overlay added to the scene and releases its subscriptions. */
    dispose(): void;
}

/** A segment of the path as [start, end) point indexes. */
export function segmentRanges(path: TrajectoryPath): [number, number][] {
    const count = path.timesNs.length;
    const starts = [0, ...path.breaks.filter((i) => i > 0 && i < count)].sort((a, b) => a - b);
    return starts.map((start, i) => [start, i + 1 < starts.length ? starts[i + 1] : count]);
}

/** The marker radius: one percent of the path's extent, never below one millimetre. */
export function markerRadius(path: TrajectoryPath): number {
    const lows = [Infinity, Infinity, Infinity];
    const highs = [-Infinity, -Infinity, -Infinity];
    for (let i = 0; i < path.xyz.length; i++) {
        const axis = i % 3;
        if (path.xyz[i] < lows[axis]) lows[axis] = path.xyz[i];
        if (path.xyz[i] > highs[axis]) highs[axis] = path.xyz[i];
    }
    const diagonal = Math.hypot(highs[0] - lows[0], highs[1] - lows[1], highs[2] - lows[2]);
    return Math.max(diagonal * 0.01, 0.001);
}

export function attachTrajectoryOverlay(THREE: any, scene: any): TrajectorySceneHandle {
    let group: any = null;
    let marker: any = null;
    let arrow: any = null;
    let drawn: TrajectoryPath | null = null;
    let drawnVisible = false;
    let markerLength = 1;
    let disposed = false;

    const release = () => {
        if (!group) return;
        scene.remove(group);
        group.traverse?.((node: any) => {
            node.geometry?.dispose?.();
            const material = node.material;
            if (Array.isArray(material)) material.forEach((m) => m.dispose?.());
            else material?.dispose?.();
        });
        group = null;
        marker = null;
        arrow = null;
        drawn = null;
    };

    const build = (path: TrajectoryPath) => {
        group = new THREE.Group();
        group.name = TRAJECTORY_GROUP_NAME;
        // The scene's selection and raycast code walks its own file groups, not this one; the
        // overlay is never selectable.
        group.userData = { vamsOverlay: true };
        const origin = toYUp(path.upAxis, path.xyz[0], path.xyz[1], path.xyz[2]);
        group.position.set(origin[0], origin[1], origin[2]);
        for (const [from, to] of segmentRanges(path)) {
            if (to - from < 2) continue;
            const positions = new Float32Array((to - from) * 3);
            for (let i = from; i < to; i++) {
                const p = toYUp(
                    path.upAxis,
                    path.xyz[3 * i],
                    path.xyz[3 * i + 1],
                    path.xyz[3 * i + 2]
                );
                positions[3 * (i - from)] = p[0] - origin[0];
                positions[3 * (i - from) + 1] = p[1] - origin[1];
                positions[3 * (i - from) + 2] = p[2] - origin[2];
            }
            const geometry = new THREE.BufferGeometry();
            geometry.setAttribute("position", new THREE.BufferAttribute(positions, 3));
            const line = new THREE.Line(
                geometry,
                new THREE.LineBasicMaterial({ color: LINE_COLOR })
            );
            group.add(line);
        }
        const radius = markerRadius(path);
        markerLength = radius * 6;
        marker = new THREE.Mesh(
            new THREE.SphereGeometry(radius, 12, 8),
            new THREE.MeshBasicMaterial({ color: MARKER_COLOR })
        );
        marker.visible = false;
        group.add(marker);
        if (path.quat) {
            arrow = new THREE.ArrowHelper(
                new THREE.Vector3(1, 0, 0),
                new THREE.Vector3(0, 0, 0),
                markerLength,
                MARKER_COLOR
            );
            arrow.visible = false;
            group.add(arrow);
        }
        // Every node carries the mark, so the viewer's material library and scene statistics skip it.
        group.traverse((node: any) => {
            node.userData = { ...(node.userData ?? {}), vamsOverlay: true };
        });
        scene.add(group);
        drawn = path;
    };

    const placeMarker = () => {
        if (!group || !drawn || !marker) return;
        const cursor = getCursorNs();
        const index = cursor === null ? -1 : indexAtOrBefore(drawn.timesNs, cursor);
        marker.visible = index >= 0;
        if (arrow) arrow.visible = false;
        if (index < 0) return;
        const origin = toYUp(drawn.upAxis, drawn.xyz[0], drawn.xyz[1], drawn.xyz[2]);
        const p = toYUp(
            drawn.upAxis,
            drawn.xyz[3 * index],
            drawn.xyz[3 * index + 1],
            drawn.xyz[3 * index + 2]
        );
        marker.position.set(p[0] - origin[0], p[1] - origin[1], p[2] - origin[2]);
        if (arrow && drawn.quat) {
            const forward = forwardFromQuaternion(
                drawn.quat[4 * index],
                drawn.quat[4 * index + 1],
                drawn.quat[4 * index + 2],
                drawn.quat[4 * index + 3]
            );
            if (forward) {
                const dir = toYUp(drawn.upAxis, forward[0], forward[1], forward[2]);
                arrow.position.copy(marker.position);
                arrow.setDirection(new THREE.Vector3(dir[0], dir[1], dir[2]).normalize());
                arrow.visible = true;
            }
        }
    };

    const sync = () => {
        if (disposed) return;
        const path = getTrajectory();
        const show = path !== null && isTrajectoryVisible();
        if (path !== drawn || show !== drawnVisible) {
            release();
            if (show && path) build(path);
            drawnVisible = show;
        }
        placeMarker();
    };

    const stopPath = subscribeTrajectory(sync);
    const stopCursor = subscribeCursor(placeMarker);
    sync();

    return {
        dispose() {
            disposed = true;
            stopPath();
            stopCursor();
            release();
        },
    };
}
