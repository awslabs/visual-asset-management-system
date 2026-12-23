/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Streaming Range download to a File System Access file handle (#2938).
 *
 * Chromium only. The body is streamed into the writable at its byte offset, so a dropped connection
 * resumes with `Range: bytes=<offset>-` and `If-Match: <etag>` instead of starting over. An expired
 * presigned link is replaced through `getUrl` (the existing download API), and an object that changed
 * mid-download (412) restarts from byte 0. Any engine or bucket that cannot do this, including a bucket
 * whose CORS rules refuse `If-Match` (an imported bucket), raises RangeDownloadUnsupportedError before a
 * byte is written, and the caller keeps today's whole-file download. Support is found by feature
 * detection and a probe request, never by browser sniffing. Authorization stays in the API: this module
 * only uses links the API issued.
 */

/** The browser or the bucket cannot do a Range download. Nothing was written to the file. */
export class RangeDownloadUnsupportedError extends Error {
    constructor(message: string) {
        super(message);
        this.name = "RangeDownloadUnsupportedError";
    }
}

/** The subset of FileSystemWritableFileStream this module writes through. */
export interface RangeWritable {
    write(chunk: { type: "write"; position: number; data: Uint8Array }): Promise<void>;
    truncate(size: number): Promise<void>;
    close(): Promise<void>;
    abort?(): Promise<void>;
}

export interface RangeDownloadOptions {
    /** Returns a presigned download URL. Called again whenever the current link is refused or expired. */
    getUrl: () => Promise<string>;
    writable: RangeWritable;
    onProgress?: (loaded: number, total: number) => void;
    /** Called when the download waits to resume, refreshes its link or restarts. Progress ends it. */
    onRetrying?: () => void;
    signal?: AbortSignal;
    fetchImpl?: typeof fetch;
    /** Dropped connections and refused links tolerated before the download fails. Default 5. */
    maxResumes?: number;
    /** Restarts from byte 0 after the object changes (412). Default 2. */
    maxRestarts?: number;
    /** Delay before resume n (1-based), in ms. Default exponential from 500 ms, capped at 8 s. */
    backoffMs?: (attempt: number) => number;
    /** Skip the CORS probe, for a host already probed. */
    skipProbe?: boolean;
}

const DEFAULT_MAX_RESUMES = 5;
const DEFAULT_MAX_RESTARTS = 2;
const defaultBackoff = (attempt: number): number => Math.min(8000, 500 * 2 ** (attempt - 1));

/** True when this engine can stream a Range download to a file handle. */
export function isRangeDownloadSupported(): boolean {
    return (
        typeof window !== "undefined" &&
        "showDirectoryPicker" in window &&
        typeof ReadableStream !== "undefined" &&
        typeof fetch === "function" &&
        typeof (globalThis as any).FileSystemFileHandle !== "undefined" &&
        "createWritable" in ((globalThis as any).FileSystemFileHandle?.prototype ?? {})
    );
}

// Hosts whose probe already answered, so a folder of files probes each bucket host once.
const probeResults = new Map<string, boolean>();

/** Clears the probe memo (tests). */
export function resetRangeProbeCache(): void {
    probeResults.clear();
}

function hostOf(url: string): string {
    try {
        return new URL(url).host;
    } catch {
        return url;
    }
}

/**
 * Sends a one-byte Range request carrying If-Match with a value no object has. The bucket answers 412
 * (or another status) with the CORS headers when its rules allow the request, so any readable response
 * proves Range and If-Match are allowed. A network error means the preflight was refused.
 */
export async function probeCors(url: string, fetchImpl?: typeof fetch, signal?: AbortSignal) {
    const host = hostOf(url);
    const known = probeResults.get(host);
    if (known === true) return;
    if (known === false) {
        throw new RangeDownloadUnsupportedError("The bucket does not allow Range and If-Match.");
    }
    try {
        await (fetchImpl ?? fetch)(url, {
            method: "GET",
            headers: { Range: "bytes=0-0", "If-Match": '"vams-range-probe"' },
            credentials: "omit",
            signal,
        });
        probeResults.set(host, true);
    } catch (error) {
        if ((error as any)?.name === "AbortError") throw error;
        probeResults.set(host, false);
        throw new RangeDownloadUnsupportedError("The bucket does not allow Range and If-Match.");
    }
}

/** Parses `bytes <start>-<end>/<total>`. */
export function parseContentRange(
    value: string | null
): { start: number; end: number; total: number } | null {
    if (!value) return null;
    const m = /^bytes (\d+)-(\d+)\/(\d+)$/.exec(value.trim());
    if (!m) return null;
    return { start: Number(m[1]), end: Number(m[2]), total: Number(m[3]) };
}

const sleep = (ms: number, signal?: AbortSignal) =>
    new Promise<void>((resolve, reject) => {
        if (signal?.aborted) return reject(new DOMException("Aborted", "AbortError"));
        const t = setTimeout(resolve, ms);
        signal?.addEventListener(
            "abort",
            () => {
                clearTimeout(t);
                reject(new DOMException("Aborted", "AbortError"));
            },
            { once: true }
        );
    });

const isAbort = (error: unknown): boolean => (error as any)?.name === "AbortError";

/**
 * Streams the object into `writable`, resuming across dropped connections, and closes it on success.
 * Returns the byte count written. On failure the writable is aborted so no partial file is committed.
 */
export async function rangeDownload(options: RangeDownloadOptions): Promise<number> {
    const fetchImpl = options.fetchImpl ?? fetch;
    const maxResumes = options.maxResumes ?? DEFAULT_MAX_RESUMES;
    const maxRestarts = options.maxRestarts ?? DEFAULT_MAX_RESTARTS;
    const backoff = options.backoffMs ?? defaultBackoff;
    const { writable, signal } = options;

    let url = await options.getUrl();
    // Throws RangeDownloadUnsupportedError before the file is touched.
    if (!options.skipProbe) await probeCors(url, fetchImpl, signal);

    let offset = 0;
    let total = 0;
    let etag: string | null = null;
    let resumes = 0;
    let restarts = 0;
    let started = false;

    const restartFromZero = async () => {
        options.onRetrying?.();
        if (++restarts > maxRestarts) throw new Error("The file changed during the download.");
        offset = 0;
        total = 0;
        etag = null;
        await writable.truncate(0);
    };

    try {
        for (;;) {
            if (signal?.aborted) throw new DOMException("Aborted", "AbortError");
            const headers: Record<string, string> = { Range: `bytes=${offset}-` };
            if (etag) headers["If-Match"] = etag;

            let response: Response;
            try {
                response = await fetchImpl(url, {
                    method: "GET",
                    headers,
                    credentials: "omit",
                    signal,
                });
            } catch (error) {
                if (isAbort(error)) throw error;
                // No response at all: a dropped connection.
                if (!started) {
                    throw new RangeDownloadUnsupportedError("The first request was not readable.");
                }
                if (++resumes > maxResumes) throw error;
                options.onRetrying?.();
                await sleep(backoff(resumes), signal);
                continue;
            }

            if (response.status === 401 || response.status === 403) {
                // The presigned link expired or was refused: ask the API for a new one.
                if (++resumes > maxResumes) {
                    throw new Error(`The download link was refused (${response.status}).`);
                }
                options.onRetrying?.();
                url = await options.getUrl();
                continue;
            }
            if (response.status === 412) {
                // The object changed since the first byte: the bytes written belong to the old one.
                await restartFromZero();
                continue;
            }
            if (response.status === 416) {
                if (total > 0 && offset === total) break;
                await restartFromZero();
                continue;
            }

            if (response.status === 200) {
                if (offset > 0) {
                    // The server ignored the Range: take the whole body again.
                    await restartFromZero();
                    continue;
                }
                if (!started) {
                    throw new RangeDownloadUnsupportedError("The server ignored the Range.");
                }
            } else if (response.status === 206) {
                const range = parseContentRange(response.headers.get("Content-Range"));
                if (!range) {
                    if (!started) {
                        throw new RangeDownloadUnsupportedError("Content-Range is not readable.");
                    }
                    throw new Error("The response carried no readable Content-Range.");
                }
                if (range.start !== offset) throw new Error("The server returned the wrong range.");
                total = range.total;
                const responseEtag = response.headers.get("ETag");
                if (etag && responseEtag && responseEtag !== etag) {
                    await restartFromZero();
                    continue;
                }
                etag = etag ?? responseEtag;
                if (!etag && !started) {
                    throw new RangeDownloadUnsupportedError("ETag is not readable.");
                }
            } else {
                if (!started) throw new RangeDownloadUnsupportedError(`Status ${response.status}.`);
                if (++resumes > maxResumes)
                    throw new Error(`Download failed (${response.status}).`);
                options.onRetrying?.();
                await sleep(backoff(resumes), signal);
                continue;
            }

            started = true;
            if (!response.body) throw new Error("The response has no body.");
            const reader = response.body.getReader();
            try {
                for (;;) {
                    const { done, value } = await reader.read();
                    if (done) break;
                    if (value && value.length) {
                        await writable.write({ type: "write", position: offset, data: value });
                        offset += value.length;
                        options.onProgress?.(offset, total);
                    }
                }
            } catch (error) {
                if (isAbort(error)) throw error;
                // A write failure is a local-file error a resume cannot fix; only read errors resume.
                if ((error as any)?.name === "DOMException" || error instanceof DOMException) {
                    throw error;
                }
                if (++resumes > maxResumes) throw error;
                options.onRetrying?.();
                await sleep(backoff(resumes), signal);
                continue;
            }

            if (response.status === 200) total = offset;
            if (total === 0 || offset >= total) break;
            // The body ended short of the object: resume the rest.
            if (++resumes > maxResumes) throw new Error("The download ended before the file did.");
            options.onRetrying?.();
            await sleep(backoff(resumes), signal);
        }
        if (total && offset !== total) throw new Error("The downloaded size does not match.");
        await writable.close();
        return offset;
    } catch (error) {
        try {
            await writable.abort?.();
        } catch {
            // The stream is already closed or failed; nothing is committed either way.
        }
        throw error;
    }
}
