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
}

export const CONTENT_RANGE_UNAVAILABLE_MESSAGE =
    "The file's bucket does not expose Content-Range to the browser.";

export interface RangeReadBufferOptions {
    /** The file's current URL; `fresh` asks for a re-minted one after the last one was refused. */
    resolveUrl: (fresh: boolean) => Promise<string | undefined>;
    /** Tells whoever minted the URL that S3 refused it, before the fresh URL is asked for. */
    reportExpired: (failedUrl: string) => Promise<void>;
    signal?: AbortSignal;
    fetchImpl?: typeof fetch;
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
    const doFetch: typeof fetch = options.fetchImpl ?? ((input, init) => fetch(input, init));

    const unavailable = (status: number) =>
        new PresignedReadError(PRESIGNED_LINK_UNAVAILABLE_MESSAGE, status);

    /** One ranged read; a 403 re-mints the URL and retries once. Returns an OK response. */
    const read = async (range: string): Promise<Response> => {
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

    const probe = await read("bytes=0-0");
    const byteLength = totalFromContentRange(probe.headers?.get?.("Content-Range"));
    if (byteLength === undefined) {
        throw new PresignedReadError(CONTENT_RANGE_UNAVAILABLE_MESSAGE, probe.status);
    }

    return {
        byteLength,
        async slice(start: number, end?: number): Promise<ArrayBuffer> {
            const response = await read(rangeHeader(start, end));
            return response.arrayBuffer();
        },
    };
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
