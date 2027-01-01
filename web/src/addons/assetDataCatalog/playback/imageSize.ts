/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/** The most pixels one camera frame may declare before the browser is asked to decode it (8192 x 8192). */
export const MAX_FRAME_PIXELS = 64 * 1024 * 1024;

export interface ImageSize {
    width: number;
    height: number;
}

/**
 * The width and height a PNG or JPEG file declares in its header, read without decoding it, or null when
 * the bytes are neither or the header is cut off. A small file can declare a very large picture, so the
 * size is checked before an image element is given the bytes.
 */
export function declaredImageSize(bytes: Uint8Array): ImageSize | null {
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    const isPng =
        bytes.length >= 24 &&
        bytes[0] === 0x89 &&
        bytes[1] === 0x50 &&
        bytes[2] === 0x4e &&
        bytes[3] === 0x47 &&
        view.getUint32(12) === 0x49484452; // "IHDR"
    if (isPng) return { width: view.getUint32(16), height: view.getUint32(20) };
    if (bytes.length < 4 || bytes[0] !== 0xff || bytes[1] !== 0xd8) return null;
    let at = 2;
    while (at + 4 <= bytes.length) {
        if (bytes[at] !== 0xff) return null;
        const marker = bytes[at + 1];
        if (marker === 0xff) {
            at += 1;
            continue;
        }
        const length = view.getUint16(at + 2);
        // The start-of-frame markers carry the size (not DHT 0xc4, JPG 0xc8 or DAC 0xcc).
        const isFrame = marker >= 0xc0 && marker <= 0xcf && ![0xc4, 0xc8, 0xcc].includes(marker);
        if (isFrame) {
            if (at + 9 > bytes.length) return null;
            return { height: view.getUint16(at + 5), width: view.getUint16(at + 7) };
        }
        if (length < 2) return null;
        at += 2 + length;
    }
    return null;
}

/** True when the file's declared picture is readable and within `MAX_FRAME_PIXELS`. */
export const frameWithinPixelLimit = (bytes: Uint8Array): boolean => {
    const size = declaredImageSize(bytes);
    return (
        size !== null &&
        size.width > 0 &&
        size.height > 0 &&
        size.width * size.height <= MAX_FRAME_PIXELS
    );
};
