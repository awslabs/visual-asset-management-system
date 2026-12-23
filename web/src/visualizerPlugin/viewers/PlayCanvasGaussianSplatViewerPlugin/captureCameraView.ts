/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import type { Vec3 } from "./splatOrientation";

/**
 * Starting camera for a Gaussian splat.
 *
 * The Splat Toolbox pipeline writes a camera file into the viewer data of each splat file it outputs
 * (`{file}/preview/cameras.json`, read through the auxiliary preview stream): the training cameras in the
 * trained model's frame, a matrix that maps that frame onto the file's stored coordinates, an
 * `initialView` naming the camera to open at and the point it looks at, and the `nearPlane` the splat was
 * trained with. The viewer opens at that camera when the file is present.
 */

export interface CaptureCameraView {
    /** Camera position, in the stored coordinates of the viewed file. */
    position: Vec3;
    /** Point the camera looks at, in the same coordinates. */
    target: Vec3;
    /** Vertical field of view of the capture camera, in degrees. */
    fovY?: number;
    /** Near plane the splat was trained with; drawing closer shows floaters training never saw. */
    nearPlane?: number;
}

export interface OrbitView {
    target: Vec3;
    distance: number;
    yaw: number;
    pitch: number;
}

export const CAMERA_SIDECAR_SCHEMA = "vams.splat.cameras";
export const CAMERA_SIDECAR_VERSION = 1;

/**
 * Near plane range accepted from a camera file, in the file's units. nerfstudio scales the training
 * cameras into a cube from -1 to 1 and Splatfacto trains at 0.01 in that frame, so a value outside this
 * range is not a trained near plane; a larger one would clip away the scene the camera looks at.
 */
export const NEAR_PLANE_RANGE = { min: 0.0001, max: 0.1 };

/** Pitch limit the orbit controls keep the camera within, in radians. */
export const ORBIT_PITCH_LIMIT = Math.PI / 2 - 0.1;

/** Lower-case extension of a file key, with its dot (`.sog`); empty when there is none. */
export function fileExtension(key: string): string {
    const name = key.split("/").pop() || "";
    const dot = name.lastIndexOf(".");
    return dot > 0 ? name.slice(dot).toLowerCase() : "";
}

const isFiniteNumber = (value: unknown): value is number =>
    typeof value === "number" && Number.isFinite(value);

const asVec3 = (value: unknown): Vec3 | null =>
    Array.isArray(value) && value.length === 3 && value.every(isFiniteNumber)
        ? [value[0], value[1], value[2]]
        : null;

const asMatrix3 = (value: unknown): Vec3[] | null => {
    if (!Array.isArray(value) || value.length !== 3) return null;
    const rows = value.map(asVec3);
    return rows.every((row) => row !== null) ? (rows as Vec3[]) : null;
};

const multiply = (matrix: Vec3[], point: Vec3): Vec3 =>
    matrix.map((row) => row[0] * point[0] + row[1] * point[1] + row[2] * point[2]) as Vec3;

/**
 * The initial view a camera file describes, in the stored coordinates of a file with `extension`;
 * `null` when the document is not a camera file this viewer reads or has no map for that format.
 */
export function initialViewFromSidecar(
    document: unknown,
    extension: string
): CaptureCameraView | null {
    if (!document || typeof document !== "object") return null;
    const doc = document as Record<string, any>;
    if (doc.schema !== CAMERA_SIDECAR_SCHEMA || doc.version !== CAMERA_SIDECAR_VERSION) return null;

    const matrix = asMatrix3(doc.files?.[extension]?.matrix);
    const index = doc.initialView?.camera;
    const target = asVec3(doc.initialView?.target);
    if (!matrix || !target || !Number.isInteger(index) || !Array.isArray(doc.cameras)) return null;

    const camera = doc.cameras[index];
    const position = asVec3(camera?.position);
    if (!position) return null;

    const view: CaptureCameraView = {
        position: multiply(matrix, position),
        target: multiply(matrix, target),
    };
    if (isFiniteNumber(camera.fovY) && camera.fovY > 0 && camera.fovY < 180) {
        view.fovY = camera.fovY;
    }
    if (isFiniteNumber(doc.nearPlane) && doc.nearPlane > 0) {
        view.nearPlane = Math.max(
            NEAR_PLANE_RANGE.min,
            Math.min(NEAR_PLANE_RANGE.max, doc.nearPlane)
        );
    }
    return view;
}

/**
 * Orbit parameters that put the orbit camera at `position` looking at `target`; `null` when the two
 * coincide. Inverts the orbit placement `target + distance * (sin(yaw) cos(pitch), sin(pitch),
 * cos(yaw) cos(pitch))`.
 */
export function orbitFor(position: Vec3, target: Vec3): OrbitView | null {
    const offset = [position[0] - target[0], position[1] - target[1], position[2] - target[2]];
    const distance = Math.hypot(offset[0], offset[1], offset[2]);
    if (!(distance > 1e-6)) return null;
    const pitch = Math.asin(Math.max(-1, Math.min(1, offset[1] / distance)));
    return {
        target,
        distance,
        yaw: Math.atan2(offset[0], offset[2]),
        pitch: Math.max(-ORBIT_PITCH_LIMIT, Math.min(ORBIT_PITCH_LIMIT, pitch)),
    };
}
