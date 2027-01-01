/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * A bounded reader for the uncompressed LAS 1.0 to 1.4 files that the point cloud job writes
 * (point format 0 to 3: X, Y and Z as 32-bit integers with a scale and an offset). It reads the
 * header, checks every size against the real buffer length before it reads a point, and returns at
 * most `maxPoints` points, taken at an even stride, as one Float32Array of x, y, z. Anything else
 * (a compressed LAZ file, a format beyond 3, a header that does not fit the buffer) is refused with
 * a reason and nothing is drawn.
 */

/** The largest file the pane reads (bytes). */
export const MAX_LAS_BYTES = 64 * 1024 * 1024;
/** The most points the pane keeps and draws. */
export const MAX_DRAWN_POINTS = 150_000;

export interface LasPoints {
    /** x, y, z of each kept point, relative to `origin` (file coordinates are `origin` plus these). */
    xyz: Float32Array;
    count: number;
    /** Points in the file. */
    total: number;
    /** The bounds of the kept points, in the file's coordinates. */
    min: [number, number, number];
    max: [number, number, number];
    /** The middle of the bounds, in the file's coordinates; absent means 0, 0, 0. */
    origin?: [number, number, number];
}

/** The largest finite float32: the cloud is stored in a Float32Array. */
const FLOAT32_MAX = 3.4028234663852886e38;

export class LasRefused extends Error {
    constructor(public readonly reason: string) {
        super(reason);
        this.name = "LasRefused";
    }
}

const MIN_HEADER = 227;

export function readLas(buffer: ArrayBuffer, maxPoints: number = MAX_DRAWN_POINTS): LasPoints {
    if (buffer.byteLength > MAX_LAS_BYTES) throw new LasRefused("fileTooLarge");
    if (buffer.byteLength < MIN_HEADER) throw new LasRefused("truncatedHeader");
    const view = new DataView(buffer);
    const signature = String.fromCharCode(
        view.getUint8(0),
        view.getUint8(1),
        view.getUint8(2),
        view.getUint8(3)
    );
    if (signature !== "LASF") throw new LasRefused("notLas");
    const headerSize = view.getUint16(94, true);
    const dataOffset = view.getUint32(96, true);
    const rawFormat = view.getUint8(104);
    if (rawFormat & 0x80) throw new LasRefused("compressed");
    const format = rawFormat & 0x3f;
    const recordLength = view.getUint16(105, true);
    const total = view.getUint32(107, true);
    if (format > 3) throw new LasRefused("unsupportedPointFormat");
    if (recordLength < 20) throw new LasRefused("recordTooShort");
    if (headerSize < MIN_HEADER) throw new LasRefused("headerSizeInvalid");
    if (dataOffset < headerSize || dataOffset > buffer.byteLength)
        throw new LasRefused("dataOffsetInvalid");
    // The size check uses a double: 2^32 points of 255 bytes is far below 2^53.
    if (dataOffset + total * recordLength > buffer.byteLength)
        throw new LasRefused("truncatedData");
    const scale = [
        view.getFloat64(131, true),
        view.getFloat64(139, true),
        view.getFloat64(147, true),
    ];
    const offset = [
        view.getFloat64(155, true),
        view.getFloat64(163, true),
        view.getFloat64(171, true),
    ];
    if (![...scale, ...offset].every(Number.isFinite)) throw new LasRefused("scaleInvalid");

    const limit = Math.max(1, Math.floor(maxPoints));
    const stride = Math.max(1, Math.ceil(total / limit));
    const min: [number, number, number] = [Infinity, Infinity, Infinity];
    const max: [number, number, number] = [-Infinity, -Infinity, -Infinity];
    // A coordinate a float32 cannot hold (above its range, or not finite) is not drawn.
    const coordinates = (index: number): [number, number, number] | null => {
        const at = dataOffset + index * recordLength;
        const x = view.getInt32(at, true) * scale[0] + offset[0];
        const y = view.getInt32(at + 4, true) * scale[1] + offset[1];
        const z = view.getInt32(at + 8, true) * scale[2] + offset[2];
        return Math.abs(x) <= FLOAT32_MAX &&
            Math.abs(y) <= FLOAT32_MAX &&
            Math.abs(z) <= FLOAT32_MAX
            ? [x, y, z]
            : null;
    };
    let count = 0;
    for (let index = 0; index < total; index += stride) {
        const point = coordinates(index);
        if (!point) continue;
        for (let axis = 0; axis < 3; axis++) {
            if (point[axis] < min[axis]) min[axis] = point[axis];
            if (point[axis] > max[axis]) max[axis] = point[axis];
        }
        count += 1;
    }
    // The points are stored relative to the middle of the cloud: a georeferenced cloud (millions of metres
    // from the origin) would otherwise lose its fine detail in the float32 (about half a metre at 5e6 m).
    const origin: [number, number, number] =
        count > 0
            ? [(min[0] + max[0]) / 2, (min[1] + max[1]) / 2, (min[2] + max[2]) / 2]
            : [0, 0, 0];
    const xyz = new Float32Array(Math.max(count, 1) * 3);
    let written = 0;
    for (let index = 0; index < total && written < count; index += stride) {
        const point = coordinates(index);
        if (!point) continue;
        xyz[written * 3] = point[0] - origin[0];
        xyz[written * 3 + 1] = point[1] - origin[1];
        xyz[written * 3 + 2] = point[2] - origin[2];
        written += 1;
    }
    return { xyz: xyz.subarray(0, count * 3), count, total, min, max, origin };
}

/** The reasons above in words for the pane. */
export const LAS_REFUSAL_TEXT: Record<string, string> = {
    fileTooLarge: "This cloud is too large to preview here.",
    truncatedHeader: "This point cloud file is cut off.",
    notLas: "This file is not a LAS point cloud.",
    compressed: "Compressed point clouds are not previewed here.",
    unsupportedPointFormat: "This point format is not previewed here.",
    recordTooShort: "This point cloud file is malformed.",
    headerSizeInvalid: "This point cloud file is malformed.",
    dataOffsetInvalid: "This point cloud file is malformed.",
    truncatedData: "This point cloud file is cut off.",
    scaleInvalid: "This point cloud file is malformed.",
};
