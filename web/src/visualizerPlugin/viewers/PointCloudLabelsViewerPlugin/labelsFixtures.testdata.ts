/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { PointFormat, POINT_FORMAT_STRIDE } from "./labelsContract";

/** Tile bytes in the pipeline's layout: little-endian Float32, interleaved, no header. */
export function makeTileBytes(format: PointFormat, points: number[][]): ArrayBuffer {
    const stride = POINT_FORMAT_STRIDE[format];
    const buffer = new ArrayBuffer(points.length * stride * 4);
    const view = new DataView(buffer);
    points.forEach((point, row) => {
        if (point.length !== stride) throw new Error("fixture point has the wrong stride");
        point.forEach((value, column) => view.setFloat32((row * stride + column) * 4, value, true));
    });
    return buffer;
}

export function makeIndex(overrides: Record<string, unknown> = {}): Record<string, unknown> {
    return {
        schemaVersion: 1,
        generator: "vams-point-cloud-labeling",
        pipelineExecutionId: "exec-1",
        sourceVersionId: "v1",
        totalPoints: 10,
        tiledPoints: 4,
        thinned: true,
        pointFormat: "xyzrgb",
        origin: [500000, 4100000, 0],
        boundsMin: [500000, 4100000, 0],
        boundsMax: [500010, 4100010, 5],
        tiles: [
            {
                tileId: "overview",
                level: 0,
                file: "overview.bin",
                pointCount: 2,
                boundsMin: [500000, 4100000, 0],
                boundsMax: [500010, 4100010, 5],
            },
            {
                tileId: "detail_0000",
                level: 1,
                file: "detail_0000.bin",
                pointCount: 2,
                boundsMin: [500000, 4100000, 0],
                boundsMax: [500005, 4100005, 5],
            },
        ],
        ...overrides,
    };
}

export function makeDetection(
    id: string,
    label: string,
    confidence: number,
    overrides: Record<string, unknown> = {}
): Record<string, unknown> {
    return {
        id,
        label,
        labelIndex: 1,
        confidence,
        bbox_obb: { center: [500004, 4100004, 1], size: [2, 1, 2], heading: 0 },
        bbox_aabb: { min: [500003, 4100003.5, 0], max: [500005, 4100004.5, 2] },
        origin: "model",
        status: "proposed",
        ...overrides,
    };
}

export function makeSidecar(
    detections: Array<Record<string, unknown>>,
    overrides: Record<string, unknown> = {}
): Record<string, unknown> {
    return {
        schemaVersion: "1.0",
        kind: "pointcloud-detections",
        producer: { name: "vams-point-cloud-labeling", executionId: "exec-1", origin: "pipeline" },
        source: { path: "/scan.laz", versionId: "v1" },
        options: { confidenceThreshold: 0.5 },
        detections,
        ...overrides,
    };
}
