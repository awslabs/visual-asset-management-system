/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/** The bytes at each end of a file that the fingerprint covers. */
export const FINGERPRINT_WINDOW_BYTES = 1024 * 1024;

function readBytes(blob: Blob): Promise<ArrayBuffer> {
    if (typeof blob.arrayBuffer === "function") return blob.arrayBuffer();
    return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result as ArrayBuffer);
        reader.onerror = () => reject(reader.error);
        reader.readAsArrayBuffer(blob);
    });
}

function hex(buffer: ArrayBuffer): string {
    return Array.from(new Uint8Array(buffer), (byte) => byte.toString(16).padStart(2, "0")).join(
        ""
    );
}

/**
 * A cheap content fingerprint: the SHA-256 of the first and the last MiB of the file (the whole file when it
 * is no larger than two MiB), computed with Web Crypto, which hashes off the main thread. It tells a re-chosen
 * copy of the same bytes from a file that was edited. It is not a checksum of the whole file: a change in the
 * middle of a large file that keeps its size is not seen, and the server's part checks still apply. Only the
 * hash is kept, never the bytes.
 */
export async function fingerprintOf(
    blob: Blob,
    subtle: Pick<SubtleCrypto, "digest"> = globalThis.crypto.subtle
): Promise<string> {
    const size = blob.size;
    const window = FINGERPRINT_WINDOW_BYTES;
    const pieces =
        size <= window * 2 ? [blob] : [blob.slice(0, window), blob.slice(size - window, size)];
    const hashes: string[] = [];
    for (const piece of pieces) {
        hashes.push(hex(await subtle.digest("SHA-256", await readBytes(piece))));
    }
    return `${size}:${hashes.join(":")}`;
}
