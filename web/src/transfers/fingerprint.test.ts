/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { webcrypto } from "crypto";
import { FINGERPRINT_WINDOW_BYTES, fingerprintOf } from "./fingerprint";

const subtle = webcrypto.subtle as unknown as SubtleCrypto;
const MIB = FINGERPRINT_WINDOW_BYTES;

function blobOf(size: number, edit?: { at: number; byte: number }): Blob {
    const bytes = new Uint8Array(size);
    for (let i = 0; i < size; i++) bytes[i] = i % 251;
    if (edit) bytes[edit.at] = edit.byte;
    return new Blob([bytes]);
}

describe("fingerprintOf", () => {
    it("is the same for the same bytes, whatever the copy", async () => {
        expect(await fingerprintOf(blobOf(1000), subtle)).toBe(
            await fingerprintOf(blobOf(1000), subtle)
        );
    });

    it("differs when a small file's bytes differ", async () => {
        const a = await fingerprintOf(blobOf(1000), subtle);
        const b = await fingerprintOf(blobOf(1000, { at: 500, byte: 7 }), subtle);
        expect(a).not.toBe(b);
    });

    it("differs when the size differs", async () => {
        expect(await fingerprintOf(blobOf(1000), subtle)).not.toBe(
            await fingerprintOf(blobOf(1001), subtle)
        );
    });

    it("sees a change in the first or the last MiB of a large file", async () => {
        const size = MIB * 3;
        const base = await fingerprintOf(blobOf(size), subtle);
        expect(await fingerprintOf(blobOf(size, { at: 10, byte: 9 }), subtle)).not.toBe(base);
        expect(await fingerprintOf(blobOf(size, { at: size - 10, byte: 9 }), subtle)).not.toBe(
            base
        );
    });

    it("covers only the two ends of a large file, and holds hashes, not bytes", async () => {
        const size = MIB * 3;
        const base = await fingerprintOf(blobOf(size), subtle);
        // A change in the middle of a large file that keeps its size is outside the fingerprint (documented).
        expect(await fingerprintOf(blobOf(size, { at: MIB + 5, byte: 9 }), subtle)).toBe(base);
        expect(base).toMatch(/^\d+:[0-9a-f]{64}:[0-9a-f]{64}$/);
    });
});
