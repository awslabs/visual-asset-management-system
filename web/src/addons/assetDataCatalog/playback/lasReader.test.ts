/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { LAS_COLOUR_BASE64, LAS_PLAIN_BASE64, LAS_POINTS } from "./lasFixtures.testdata";
import { LasRefused, MAX_LAS_BYTES, readLas } from "./lasReader";

const bytes = (base64: string): ArrayBuffer => {
    const buffer = Buffer.from(base64, "base64");
    return buffer.buffer.slice(buffer.byteOffset, buffer.byteOffset + buffer.byteLength);
};

const reason = (fn: () => unknown): string | undefined => {
    try {
        fn();
    } catch (error) {
        return error instanceof LasRefused ? error.reason : `other:${String(error)}`;
    }
    return undefined;
};

describe("LAS reader on files the point cloud job wrote", () => {
    it.each([
        ["point format 0", LAS_PLAIN_BASE64],
        ["point format 2 with colour", LAS_COLOUR_BASE64],
    ])("reads %s", (_name, base64) => {
        const cloud = readLas(bytes(base64));
        expect(cloud.total).toBe(4);
        expect(cloud.count).toBe(4);
        LAS_POINTS.forEach((point, i) => {
            point.forEach((value, axis) =>
                expect(cloud.xyz[i * 3 + axis] + cloud.origin![axis]).toBeCloseTo(value, 3)
            );
        });
        expect(cloud.min[0]).toBeCloseTo(-7.5, 3);
        expect(cloud.max[2]).toBeCloseTo(4, 3);
    });

    it("keeps at most the asked number of points at an even stride", () => {
        const cloud = readLas(bytes(LAS_PLAIN_BASE64), 2);
        expect(cloud.count).toBe(2);
        expect(cloud.total).toBe(4);
        expect(cloud.xyz[0] + cloud.origin![0]).toBeCloseTo(1.5, 3);
        expect(cloud.xyz[3] + cloud.origin![0]).toBeCloseTo(0, 3);
    });
});

describe("LAS reader on hostile input", () => {
    const good = () => new Uint8Array(bytes(LAS_PLAIN_BASE64));

    it("refuses what is not a whole LAS file", () => {
        expect(reason(() => readLas(new ArrayBuffer(10)))).toBe("truncatedHeader");
        const wrong = good();
        wrong[0] = 0x58;
        expect(reason(() => readLas(wrong.buffer))).toBe("notLas");
        expect(reason(() => readLas(good().slice(0, good().length - 5).buffer))).toBe(
            "truncatedData"
        );
    });

    it("refuses a count that does not fit the buffer, a bad offset and a compressed format", () => {
        const count = good();
        new DataView(count.buffer).setUint32(107, 0xffffffff, true);
        expect(reason(() => readLas(count.buffer))).toBe("truncatedData");
        const offset = good();
        new DataView(offset.buffer).setUint32(96, 0xfffffff0, true);
        expect(reason(() => readLas(offset.buffer))).toBe("dataOffsetInvalid");
        const laz = good();
        laz[104] = laz[104] | 0x80;
        expect(reason(() => readLas(laz.buffer))).toBe("compressed");
        const format = good();
        format[104] = 6;
        expect(reason(() => readLas(format.buffer))).toBe("unsupportedPointFormat");
        const record = good();
        new DataView(record.buffer).setUint16(105, 4, true);
        expect(reason(() => readLas(record.buffer))).toBe("recordTooShort");
    });

    it("refuses a file above the size bound and a non-finite scale", () => {
        expect(reason(() => readLas(new ArrayBuffer(MAX_LAS_BYTES + 1)))).toBe("fileTooLarge");
        const scale = good();
        new DataView(scale.buffer).setFloat64(131, Number.NaN, true);
        expect(reason(() => readLas(scale.buffer))).toBe("scaleInvalid");
    });

    it("drops points above the float32 range instead of storing Infinity", () => {
        const wide = good();
        new DataView(wide.buffer).setFloat64(131, 1e300, true); // finite in a double, Infinity as a float32
        const cloud = readLas(wide.buffer);
        expect(cloud.count).toBeLessThan(cloud.total);
        expect(Array.from(cloud.xyz).every(Number.isFinite)).toBe(true);
        expect(Number.isFinite(cloud.max[0]) || cloud.count === 0).toBe(true);
    });

    it("drops points whose coordinates are not finite instead of drawing them", () => {
        const huge = good();
        new DataView(huge.buffer).setFloat64(131, Number.MAX_VALUE, true);
        const cloud = readLas(huge.buffer);
        expect(cloud.count).toBeLessThan(cloud.total);
    });
});

describe("LAS reader precision on georeferenced clouds", () => {
    const good = () => new Uint8Array(bytes(LAS_PLAIN_BASE64));
    it("keeps fine detail far from the origin by storing points relative to the cloud's middle", () => {
        const far = good();
        const view = new DataView(far.buffer);
        view.setFloat64(155, 5_000_000, true); // x offset, as in a UTM zone
        view.setFloat64(163, 5_000_000, true);
        const cloud = readLas(far.buffer);
        expect(cloud.origin![0]).toBeGreaterThan(4_999_000);
        // Absolute float32 positions near 5e6 m are about half a metre apart; relative ones keep their detail.
        const spread = Math.max(...Array.from(cloud.xyz).map(Math.abs));
        expect(spread).toBeLessThan(100);
        cloud.xyz.forEach((value, i) => {
            const axis = i % 3;
            expect(value + cloud.origin![axis]).toBeGreaterThanOrEqual(cloud.min[axis] - 1e-3);
            expect(value + cloud.origin![axis]).toBeLessThanOrEqual(cloud.max[axis] + 1e-3);
        });
    });
});
