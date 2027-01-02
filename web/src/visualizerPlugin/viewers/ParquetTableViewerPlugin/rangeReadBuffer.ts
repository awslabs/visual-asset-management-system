/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { PRESIGNED_LINK_UNAVAILABLE_MESSAGE, PresignedReadError } from "../../core/presignedFetch";

/**
 * A file-like object that reads byte ranges from a presigned URL, in the shape hyparquet's async
 * API takes (`byteLength` and `slice`). The request carries no `Authorization` header and no
 * credentials, so it is an ordinary CORS read from the web origin; whether the file may be read at
 * all was decided by the API when it signed the URL. A URL is a bearer credential: it is used for
 * the request and never logged, stored or put in an error message.
 */
export interface AsyncBuffer {
    byteLength: number;
    slice(start: number, end?: number): Promise<ArrayBuffer>;
    /** The same file read with another abort signal, so one window of rows can be cancelled alone. */
    withSignal(signal: AbortSignal): AsyncBuffer;
}

/** The most bytes one ranged read may return (a column chunk or the footer). */
export const MAX_SLICE_BYTES = 64 * 1024 * 1024;
/** The largest file the viewer opens. */
export const MAX_FILE_BYTES = 1024 * 1024 * 1024;

const MIB = 1024 * 1024;

/** A file or a read is over a size cap; the message is shown as it is. */
export class ReadLimitError extends Error {
    constructor(message: string) {
        super(message);
        this.name = "ReadLimitError";
    }
}

export const FILE_TOO_LARGE_MESSAGE = `This file is larger than ${
    MAX_FILE_BYTES / MIB
} MB, which is more than the viewer reads.`;
export const READ_TOO_LARGE_MESSAGE = `A part of this file is larger than ${
    MAX_SLICE_BYTES / MIB
} MB, which is more than the viewer reads at once. Read the file with a tool outside the browser.`;

export const CONTENT_RANGE_UNAVAILABLE_MESSAGE =
    "The file's bucket does not expose Content-Range to the browser.";

export interface RangeReadBufferOptions {
    /** The file's current URL; `fresh` asks for a re-minted one after the last one was refused. */
    resolveUrl: (fresh: boolean) => Promise<string | undefined>;
    /** Tells whoever minted the URL that S3 refused it, before the fresh URL is asked for. */
    reportExpired: (failedUrl: string) => Promise<void>;
    signal?: AbortSignal;
    fetchImpl?: typeof fetch;
    /** Overrides for the caps (tests); the defaults are MAX_FILE_BYTES and MAX_SLICE_BYTES. */
    maxFileBytes?: number;
    maxSliceBytes?: number;
}

function rangeHeader(start: number, end?: number): string {
    return end === undefined ? `bytes=${start}-` : `bytes=${start}-${end - 1}`;
}

/** Reads the total size from `Content-Range: bytes 0-0/12345`. */
function totalFromContentRange(header: string | null | undefined): number | undefined {
    const match = /\/(\d+)\s*$/.exec(header ?? "");
    if (!match) return undefined;
    const total = Number(match[1]);
    return Number.isSafeInteger(total) ? total : undefined;
}

export async function createRangeReadBuffer(options: RangeReadBufferOptions): Promise<AsyncBuffer> {
    const { resolveUrl, reportExpired, signal } = options;
    const maxFileBytes = options.maxFileBytes ?? MAX_FILE_BYTES;
    const maxSliceBytes = options.maxSliceBytes ?? MAX_SLICE_BYTES;
    const doFetch: typeof fetch = options.fetchImpl ?? ((input, init) => fetch(input, init));

    const unavailable = (status: number) =>
        new PresignedReadError(PRESIGNED_LINK_UNAVAILABLE_MESSAGE, status);

    /** One ranged read; a 403 re-mints the URL and retries once. Returns an OK response. */
    const read = async (range: string, signal?: AbortSignal): Promise<Response> => {
        const url = await resolveUrl(false);
        if (!url) throw unavailable(403);
        let response = await doFetch(url, { headers: { Range: range }, signal });
        if (response.status === 403) {
            await reportExpired(url);
            const fresh = await resolveUrl(true);
            if (!fresh || fresh === url) throw unavailable(403);
            response = await doFetch(fresh, { headers: { Range: range }, signal });
        }
        if (!response.ok) {
            if (response.status === 403 || response.status === 404) {
                throw unavailable(response.status);
            }
            throw new PresignedReadError(
                `Failed to read the file (${response.status})`,
                response.status
            );
        }
        return response;
    };

    const probe = await read("bytes=0-0", signal);
    const byteLength = totalFromContentRange(probe.headers?.get?.("Content-Range"));
    if (byteLength === undefined) {
        throw new PresignedReadError(CONTENT_RANGE_UNAVAILABLE_MESSAGE, probe.status);
    }
    if (byteLength > maxFileBytes) throw new ReadLimitError(FILE_TOO_LARGE_MESSAGE);

    const make = (sig: AbortSignal | undefined): AsyncBuffer => ({
        byteLength,
        async slice(start: number, end?: number): Promise<ArrayBuffer> {
            const last = Math.min(end ?? byteLength, byteLength);
            const wanted = Math.max(0, last - start);
            // Refused before any request: a footer or column chunk this large is not read.
            if (wanted > maxSliceBytes) throw new ReadLimitError(READ_TOO_LARGE_MESSAGE);
            const response = await read(
                rangeHeader(start, end === undefined ? undefined : last),
                sig
            );
            const declared = Number(response.headers?.get?.("Content-Length"));
            if (Number.isFinite(declared) && declared > wanted) {
                throw new ReadLimitError(READ_TOO_LARGE_MESSAGE);
            }
            const body = await response.arrayBuffer();
            // A server that answers with more than was asked for is not trusted.
            if (body.byteLength > wanted) throw new ReadLimitError(READ_TOO_LARGE_MESSAGE);
            return body;
        },
        withSignal: (next: AbortSignal) => make(next),
    });
    return make(signal);
}

/** A cell as text: exact for an integer past 2^53, ISO for a date, a length for bytes. */
export function formatParquetCell(value: unknown): string {
    if (value === null || value === undefined) return "";
    if (typeof value === "bigint") return value.toString();
    if (value instanceof Date) {
        return Number.isNaN(value.getTime()) ? "" : value.toISOString();
    }
    if (value instanceof Uint8Array) return `${value.byteLength} bytes`;
    if (value instanceof ArrayBuffer) return `${value.byteLength} bytes`;
    if (typeof value === "object") {
        return JSON.stringify(value, (_key, v) => {
            if (typeof v === "bigint") return v.toString();
            if (v instanceof Uint8Array) return `${v.byteLength} bytes`;
            return v;
        });
    }
    return String(value);
}
