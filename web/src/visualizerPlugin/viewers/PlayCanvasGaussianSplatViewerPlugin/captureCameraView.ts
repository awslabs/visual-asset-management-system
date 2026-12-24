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
 * `initialView` naming the camera to open at and the point it looks at, the `nearPlane` the splat was
 * trained with, and the `output` asset and workflow execution the file is written by. The pipeline writes it
 * before the workflow's output step decides whether to land the file, so the viewer opens at that camera
 * only for a file of that asset whose viewed version that execution wrote.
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

/** The file the viewer shows, as a camera file's `output` must name it. */
export interface ViewedFile {
    databaseId: string;
    assetId: string;
    /** The workflow execution that wrote the viewed version's content (`contentWriterExecution`). */
    executionId?: string;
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

/**
 * How long the viewer waits for each request the capture camera needs (the camera file, then the file's
 * versions) before it aborts the request and frames the bounding box. The first frame waits for them.
 */
export const CAPTURE_VIEW_REQUEST_TIMEOUT_MS = 5000;

/** The change source of a version that keeps the content of the version it was copied from. */
const SAME_CONTENT_CHANGE_SOURCE = "fileMetadataUpdate";
/** Metadata-only versions followed back before the content's writer is given up on. */
const MAX_SAME_CONTENT_HOPS = 32;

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
 * The workflow execution that wrote the content of the viewed version of a file, from the file-info
 * route's answer with its versions (`fetchFileInfo` with `includeVersions`); `undefined` when no workflow
 * execution wrote it or the answer does not say.
 *
 * The viewed version is the one the asset version records (`versions[].assetVersionIds`), else the S3
 * version, else the latest, the precedence the download applies. A primary-type change writes a version
 * with the same content, recorded as copied from the version it kept (`fileMetadataUpdate`,
 * `changeAssetFileVersionFrom`), so that chain is followed back. Any other version (an upload, a copy, a
 * move, a rename, an unarchive) was not written by a workflow execution and names none.
 */
export function contentWriterExecution(
    fileInfo: unknown,
    versionId?: string,
    assetVersionId?: string
): string | undefined {
    if (!fileInfo || typeof fileInfo !== "object") return undefined;
    const info = fileInfo as Record<string, any>;
    const versions: Record<string, any>[] = Array.isArray(info.versions)
        ? info.versions.filter((entry: unknown) => !!entry && typeof entry === "object")
        : [];
    let version: Record<string, any> | undefined;
    if (assetVersionId) {
        version = versions.find(
            (entry) =>
                Array.isArray(entry.assetVersionIds) &&
                entry.assetVersionIds.some((recorded: any) => recorded?.id === assetVersionId)
        );
    } else if (versionId) {
        version = versions.find((entry) => entry.versionId === versionId);
    } else {
        // Without versions the answer's own fields are the latest version's
        version = versions.find((entry) => entry.isLatest === true) ?? info;
    }
    for (let hop = 0; version && hop <= MAX_SAME_CONTENT_HOPS; hop++) {
        if (version.changeSource !== SAME_CONTENT_CHANGE_SOURCE) {
            const executionId = version.changeWorkflowExecutionId;
            return typeof executionId === "string" && executionId ? executionId : undefined;
        }
        const from = version.changeAssetFileVersionFrom;
        version =
            typeof from === "string" && from
                ? versions.find((entry) => entry.versionId === from)
                : undefined;
    }
    return undefined;
}

/**
 * Whether a camera file was written for the viewed file: its `output` names the file's database and asset
 * and the workflow execution that wrote the viewed version. An output the workflow's output step did not
 * land has no version that execution wrote, so its camera file is never used.
 */
function writtenForViewedFile(doc: Record<string, any>, viewed: ViewedFile): boolean {
    const output = doc.output;
    if (!output || typeof output !== "object") return false;
    return (
        typeof output.executionId === "string" &&
        output.executionId !== "" &&
        output.executionId === viewed.executionId &&
        output.databaseId === viewed.databaseId &&
        output.assetId === viewed.assetId
    );
}

/**
 * The initial view a camera file describes, in the stored coordinates of a file with `extension`;
 * `null` when the document is not a camera file this viewer reads, was not written for the viewed file
 * (`writtenForViewedFile`), or has no map for that format.
 */
export function initialViewFromSidecar(
    document: unknown,
    extension: string,
    viewed: ViewedFile
): CaptureCameraView | null {
    if (!document || typeof document !== "object") return null;
    const doc = document as Record<string, any>;
    if (doc.schema !== CAMERA_SIDECAR_SCHEMA || doc.version !== CAMERA_SIDECAR_VERSION) return null;
    if (!writtenForViewedFile(doc, viewed)) return null;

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
