/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * What the Point Cloud Labeling pipeline writes and this viewer reads: the detections sidecar beside
 * the point cloud, and the tile set the pipeline puts in the file's viewer data.
 *
 * The folder name below is declared once on each side. The other copy is the tile folder constant
 * of the pipeline in `backendPipelines/analysis/pointCloudLabeling/`; change both together.
 */

/**
 * The folder inside the file's viewer data that holds the tile set. The pipeline's copies are
 * `FOLDER_NAME` in `backendPipelines/analysis/pointCloudLabeling/container/src/vams_pointcloud_labeling/viewer_tiles.py`
 * and `VIEWER_TILES_FOLDER` in `pclLaunchOptions` of the pipeline's Lambda folder.
 */
export const POINT_CLOUD_LABELS_FOLDER = "PointCloudLabels";

/** The index file of the tile set, inside the folder. */
export const TILE_INDEX_FILE = "index.json";

/** The suffix the pipeline appends to the whole source file name to name the sidecar. */
export const SIDECAR_SUFFIX = ".detections.json";

/** The sidecar is JSON of boxes, so a file larger than this is refused rather than parsed. */
export const SIDECAR_MAX_BYTES = 50 * 1024 * 1024;

/** The tile index is a small JSON document; a larger answer is not an index. */
export const TILE_INDEX_MAX_BYTES = 5 * 1024 * 1024;

/** The longest class label the viewer keeps; the pipeline's own pattern allows 64 characters. */
export const LABEL_MAX_LENGTH = 64;

/** The tile set's `schemaVersion` this viewer reads. */
export const SUPPORTED_TILE_SCHEMA_VERSION = 1;

export type PointFormat = "xyz" | "xyzrgb" | "xyzrgbi";

/** Floats per point of each tile layout. */
export const POINT_FORMAT_STRIDE: Record<PointFormat, number> = {
    xyz: 3,
    xyzrgb: 6,
    xyzrgbi: 7,
};

export type Vec3 = [number, number, number];

export interface TileEntry {
    tileId: string;
    level: number;
    file: string;
    pointCount: number;
    boundsMin: Vec3;
    boundsMax: Vec3;
}

export interface TileIndex {
    pipelineExecutionId: string | null;
    sourceVersionId: string | null;
    totalPoints: number;
    tiledPoints: number;
    thinned: boolean;
    pointFormat: PointFormat;
    /** float64 world coordinates; a tile's xyz is the world position minus this */
    origin: Vec3;
    boundsMin: Vec3;
    boundsMax: Vec3;
    tiles: TileEntry[];
}

export interface LabelBox {
    id: string;
    label: string;
    labelIndex: number | null;
    confidence: number;
    /** world coordinates; `center` is the middle of the box on all three axes */
    center: Vec3;
    /** the size along the box's own x, y and z axes */
    size: Vec3;
    /** radians about the up (z) axis */
    heading: number;
    status: string;
}

export interface Sidecar {
    boxes: LabelBox[];
    /** the confidence threshold the run used, when the sidecar records one */
    runConfidence: number | null;
    sourceVersionId: string | null;
    executionId: string | null;
}

/** Thrown for a document that is not what the pipeline writes. The message is shown to the user. */
export class LabelsFormatError extends Error {
    constructor(message: string) {
        super(message);
        this.name = "LabelsFormatError";
    }
}

/** The sidecar's key: the source file's key with the suffix appended to the whole name. */
export function sidecarKeyFor(assetKey: string): string {
    return `${assetKey}${SIDECAR_SUFFIX}`;
}

const isRecord = (value: unknown): value is Record<string, unknown> =>
    typeof value === "object" && value !== null && !Array.isArray(value);

const finite = (value: unknown): value is number =>
    typeof value === "number" && Number.isFinite(value);

function vec3(value: unknown): Vec3 | null {
    if (!Array.isArray(value) || value.length !== 3 || !value.every(finite)) return null;
    return [value[0], value[1], value[2]];
}

function optionalString(value: unknown): string | null {
    return typeof value === "string" && value ? value : null;
}

/** Reads `index.json`. Throws `LabelsFormatError` when it is not a tile index this viewer can read. */
export function parseTileIndex(raw: unknown): TileIndex {
    if (!isRecord(raw)) throw new LabelsFormatError("The point tile index is not a JSON object.");
    if (raw.schemaVersion !== SUPPORTED_TILE_SCHEMA_VERSION) {
        throw new LabelsFormatError(
            "The point tiles were written in a format this viewer does not read."
        );
    }
    const pointFormat = raw.pointFormat;
    if (pointFormat !== "xyz" && pointFormat !== "xyzrgb" && pointFormat !== "xyzrgbi") {
        throw new LabelsFormatError("The point tile index names an unknown point layout.");
    }
    const origin = vec3(raw.origin);
    const boundsMin = vec3(raw.boundsMin);
    const boundsMax = vec3(raw.boundsMax);
    if (!origin || !boundsMin || !boundsMax || !Array.isArray(raw.tiles)) {
        throw new LabelsFormatError("The point tile index is missing its origin, bounds or tiles.");
    }
    if (boundsMin.some((value, axis) => value > boundsMax[axis])) {
        throw new LabelsFormatError(
            "The point tile index has bounds whose minimum is above the maximum."
        );
    }
    const tiles: TileEntry[] = [];
    const seenFiles = new Set<string>();
    for (const entry of raw.tiles) {
        if (!isRecord(entry)) continue;
        const min = vec3(entry.boundsMin);
        const max = vec3(entry.boundsMax);
        const file = entry.file;
        // A file is a name inside the folder; anything with a path in it is not read.
        if (
            typeof file !== "string" ||
            !/^[A-Za-z0-9_.-]+$/.test(file) ||
            file === "." ||
            file === ".." ||
            !finite(entry.pointCount) ||
            // A tile with no points draws nothing and uses none of the point budget, so it is not listed.
            Math.floor(entry.pointCount) < 1 ||
            !min ||
            !max ||
            min.some((value, axis) => value > max[axis]) ||
            // A file named twice would be read, drawn and counted twice: the first entry stands.
            seenFiles.has(file)
        ) {
            continue;
        }
        seenFiles.add(file);
        tiles.push({
            tileId: typeof entry.tileId === "string" ? entry.tileId : file,
            level: finite(entry.level) ? entry.level : 1,
            file,
            pointCount: Math.floor(entry.pointCount),
            boundsMin: min,
            boundsMax: max,
        });
    }
    return {
        pipelineExecutionId: optionalString(raw.pipelineExecutionId),
        sourceVersionId: optionalString(raw.sourceVersionId),
        totalPoints: finite(raw.totalPoints) ? raw.totalPoints : 0,
        tiledPoints: finite(raw.tiledPoints) ? raw.tiledPoints : 0,
        thinned: raw.thinned === true,
        pointFormat,
        origin,
        boundsMin,
        boundsMax,
        tiles,
    };
}

function parseBox(raw: unknown): LabelBox | null {
    if (!isRecord(raw) || !isRecord(raw.bbox_obb)) return null;
    const center = vec3(raw.bbox_obb.center);
    const size = vec3(raw.bbox_obb.size);
    if (!center || !size || size.some((extent) => extent < 0)) return null;
    const heading = finite(raw.bbox_obb.heading) ? raw.bbox_obb.heading : 0;
    return {
        id: typeof raw.id === "string" ? raw.id : "",
        label:
            typeof raw.label === "string" && raw.label
                ? raw.label.slice(0, LABEL_MAX_LENGTH)
                : "unlabeled",
        labelIndex: finite(raw.labelIndex) ? raw.labelIndex : null,
        confidence: finite(raw.confidence) ? raw.confidence : 0,
        center,
        size,
        heading,
        status: typeof raw.status === "string" ? raw.status : "",
    };
}

/**
 * Reads the detections sidecar. A detection that is not a readable box is left out, so one bad
 * entry does not hide the rest. A reader ignores fields it does not know.
 */
export function parseSidecar(raw: unknown): Sidecar {
    if (!isRecord(raw) || raw.kind !== "pointcloud-detections" || !Array.isArray(raw.detections)) {
        throw new LabelsFormatError(
            "This file is not a point cloud detections file, so no boxes can be shown."
        );
    }
    const boxes: LabelBox[] = [];
    // A box id keys the list and the selection, so it is unique: an empty or repeated id becomes
    // `box_<n>` (with a suffix when that name is taken too).
    const usedIds = new Set<string>();
    raw.detections.forEach((entry, index) => {
        const box = parseBox(entry);
        if (!box) return;
        let id = box.id;
        if (!id || usedIds.has(id)) {
            id = `box_${index + 1}`;
            for (let suffix = 2; usedIds.has(id); suffix += 1) id = `box_${index + 1}_${suffix}`;
        }
        usedIds.add(id);
        boxes.push({ ...box, id });
    });
    const options = isRecord(raw.options) ? raw.options : {};
    const source = isRecord(raw.source) ? raw.source : {};
    const producer = isRecord(raw.producer) ? raw.producer : {};
    return {
        boxes,
        runConfidence: finite(options.confidenceThreshold) ? options.confidenceThreshold : null,
        sourceVersionId: optionalString(source.versionId),
        executionId: optionalString(producer.executionId),
    };
}

/**
 * Whether the sidecar describes a different version of the file than the one open. Only a viewer
 * that was handed a version can tell; the latest file has no version to compare.
 */
export function isSidecarPossiblyStale(
    sidecar: Pick<Sidecar, "sourceVersionId">,
    openVersionId: string | undefined
): boolean {
    return (
        !!openVersionId && !!sidecar.sourceVersionId && sidecar.sourceVersionId !== openVersionId
    );
}

/** Whether the tile set and the sidecar come from different runs of the pipeline. */
export function tilesFromAnotherRun(
    index: Pick<TileIndex, "pipelineExecutionId">,
    sidecar: Pick<Sidecar, "executionId">
): boolean {
    return (
        !!index.pipelineExecutionId &&
        !!sidecar.executionId &&
        index.pipelineExecutionId !== sidecar.executionId
    );
}
