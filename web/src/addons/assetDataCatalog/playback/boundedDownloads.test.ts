/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { declaredImageSize, frameWithinPixelLimit, MAX_FRAME_PIXELS } from "./imageSize";
import { readBounded } from "./jobOutputs";

const png = (width: number, height: number): Uint8Array => {
    const bytes = new Uint8Array(33);
    bytes.set([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a], 0);
    const view = new DataView(bytes.buffer);
    view.setUint32(8, 13);
    view.setUint32(12, 0x49484452);
    view.setUint32(16, width);
    view.setUint32(20, height);
    return bytes;
};

const jpeg = (width: number, height: number): Uint8Array => {
    // SOI, an APP0 segment, then SOF0 with the size.
    const bytes = new Uint8Array([
        0xff, 0xd8, 0xff, 0xe0, 0x00, 0x04, 0x00, 0x00, 0xff, 0xc0, 0x00, 0x0b, 0x08, 0, 0, 0, 0,
        0x01, 0x01, 0x11, 0x00,
    ]);
    const view = new DataView(bytes.buffer);
    view.setUint16(13, height);
    view.setUint16(15, width);
    return bytes;
};

describe("camera frame size check before decode", () => {
    it("reads the declared size of a PNG and a JPEG", () => {
        expect(declaredImageSize(png(640, 480))).toEqual({ width: 640, height: 480 });
        expect(declaredImageSize(jpeg(1920, 1080))).toEqual({ width: 1920, height: 1080 });
    });

    it("accepts a normal frame and refuses a small file that declares a huge picture", () => {
        expect(frameWithinPixelLimit(png(1920, 1080))).toBe(true);
        expect(frameWithinPixelLimit(png(65535, 65535))).toBe(false);
        expect(frameWithinPixelLimit(jpeg(65535, 65535))).toBe(false);
        expect(8192 * 8192).toBe(MAX_FRAME_PIXELS);
        expect(frameWithinPixelLimit(png(8192, 8192))).toBe(true);
        expect(frameWithinPixelLimit(png(8193, 8192))).toBe(false);
    });

    it("refuses what is not a readable image, a zero size and a cut-off header", () => {
        expect(frameWithinPixelLimit(new Uint8Array([1, 2, 3]))).toBe(false);
        expect(frameWithinPixelLimit(png(0, 100))).toBe(false);
        expect(declaredImageSize(png(10, 10).slice(0, 20))).toBeNull();
        expect(declaredImageSize(new Uint8Array([0xff, 0xd8, 0xff]))).toBeNull();
    });
});

const streamed = (chunks: Uint8Array[]) => {
    let i = 0;
    const cancel = jest.fn().mockResolvedValue(undefined);
    const response = {
        headers: { get: () => null },
        body: {
            getReader: () => ({
                read: async () =>
                    i < chunks.length
                        ? { done: false, value: chunks[i++] }
                        : { done: true, value: undefined },
                cancel,
            }),
        },
    } as unknown as Response;
    return { response, cancel, readCount: () => i };
};

describe("bounded download with no declared length", () => {
    it("returns every byte of a body inside the limit", async () => {
        const { response } = streamed([new Uint8Array([1, 2]), new Uint8Array([3])]);
        expect(Array.from(new Uint8Array(await readBounded(response, 10)))).toEqual([1, 2, 3]);
    });

    it("cancels the stream as soon as the count passes the limit", async () => {
        const chunks = Array.from({ length: 50 }, () => new Uint8Array(10));
        const { response, cancel, readCount } = streamed(chunks);
        await expect(readBounded(response, 25)).rejects.toThrow("too large");
        expect(cancel).toHaveBeenCalled();
        expect(readCount()).toBeLessThan(10); // it did not read the rest of the body
    });

    it("falls back to the whole body, checked after, when there is no stream", async () => {
        const whole = (n: number) =>
            ({ body: null, arrayBuffer: async () => new ArrayBuffer(n) } as unknown as Response);
        await expect(readBounded(whole(5), 10)).resolves.toHaveProperty("byteLength", 5);
        await expect(readBounded(whole(50), 10)).rejects.toThrow("too large");
    });
});
