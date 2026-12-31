/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    RangeDownloadUnsupportedError,
    parseContentRange,
    rangeDownload,
    resetRangeProbeCache,
    type RangeWritable,
} from "./rangeDownload";

const BODY = new Uint8Array(Array.from({ length: 100 }, (_, i) => i));
const ETAG = '"abc"';

/** A body whose reader yields the chunks, then ends or fails like a dropped connection. */
function body(chunks: Uint8Array[], failAfter = false): any {
    let i = 0;
    return {
        getReader: () => ({
            read: async () => {
                if (i < chunks.length) return { done: false, value: chunks[i++] };
                if (failAfter) throw new TypeError("network error");
                return { done: true, value: undefined };
            },
        }),
    };
}

function partial(start: number, stream: any, etag = ETAG): Response {
    return {
        status: 206,
        headers: new Headers({
            "Content-Range": `bytes ${start}-${BODY.length - 1}/${BODY.length}`,
            ETag: etag,
        }),
        body: stream,
    } as unknown as Response;
}

const probeOk = () => ({ status: 412, headers: new Headers(), body: null } as unknown as Response);

function makeWritable() {
    const data = new Uint8Array(BODY.length);
    let size = 0;
    const w = {
        data,
        write: jest.fn(async ({ position, data: chunk }: any) => {
            data.set(chunk, position);
            size = Math.max(size, position + chunk.length);
        }),
        truncate: jest.fn(async (n: number) => {
            size = n;
        }),
        close: jest.fn(async () => {}),
        abort: jest.fn(async () => {}),
        get size() {
            return size;
        },
    };
    return w as typeof w & RangeWritable;
}

const noWait = () => 0;

beforeEach(() => resetRangeProbeCache());

describe("parseContentRange", () => {
    it("parses a satisfied range and rejects others", () => {
        expect(parseContentRange("bytes 5-9/100")).toEqual({ start: 5, end: 9, total: 100 });
        expect(parseContentRange("bytes */100")).toBeNull();
        expect(parseContentRange(null)).toBeNull();
    });
});

describe("rangeDownload", () => {
    it("streams the whole object with a Range header", async () => {
        const fetchImpl = jest
            .fn()
            .mockResolvedValueOnce(probeOk())
            .mockResolvedValueOnce(partial(0, body([BODY.slice(0, 60), BODY.slice(60)])));
        const w = makeWritable();
        const progress = jest.fn();
        const n = await rangeDownload({
            getUrl: async () => "https://b.s3.example/k?sig=1",
            writable: w,
            fetchImpl,
            onProgress: progress,
        });
        expect(n).toBe(100);
        expect(Array.from(w.data)).toEqual(Array.from(BODY));
        expect(fetchImpl.mock.calls[1][1].headers).toEqual({ Range: "bytes=0-" });
        expect(progress).toHaveBeenLastCalledWith(100, 100);
        expect(w.close).toHaveBeenCalled();
    });

    it("resumes after a dropped connection with Range and If-Match", async () => {
        const fetchImpl = jest
            .fn()
            .mockResolvedValueOnce(probeOk())
            .mockResolvedValueOnce(partial(0, body([BODY.slice(0, 40)], true)))
            .mockResolvedValueOnce(partial(40, body([BODY.slice(40)])));
        const w = makeWritable();
        const n = await rangeDownload({
            getUrl: async () => "https://b.s3.example/k",
            writable: w,
            fetchImpl,
            backoffMs: noWait,
        });
        expect(n).toBe(100);
        expect(Array.from(w.data)).toEqual(Array.from(BODY));
        expect(fetchImpl.mock.calls[2][1].headers).toEqual({
            Range: "bytes=40-",
            "If-Match": ETAG,
        });
    });

    it("asks the API for a new link when the link is refused", async () => {
        const fetchImpl = jest
            .fn()
            .mockResolvedValueOnce(probeOk())
            .mockResolvedValueOnce(partial(0, body([BODY.slice(0, 30)], true)))
            .mockResolvedValueOnce({ status: 403, headers: new Headers() } as Response)
            .mockResolvedValueOnce(partial(30, body([BODY.slice(30)])));
        const getUrl = jest
            .fn()
            .mockResolvedValueOnce("https://b.s3.example/k?sig=1")
            .mockResolvedValueOnce("https://b.s3.example/k?sig=2");
        const w = makeWritable();
        await rangeDownload({ getUrl, writable: w, fetchImpl, backoffMs: noWait });
        expect(getUrl).toHaveBeenCalledTimes(2);
        expect(fetchImpl.mock.calls[3][0]).toBe("https://b.s3.example/k?sig=2");
        expect(Array.from(w.data)).toEqual(Array.from(BODY));
    });

    it("restarts from byte 0 when If-Match fails (object changed)", async () => {
        const fetchImpl = jest
            .fn()
            .mockResolvedValueOnce(probeOk())
            .mockResolvedValueOnce(partial(0, body([BODY.slice(0, 40)], true)))
            .mockResolvedValueOnce({ status: 412, headers: new Headers() } as Response)
            .mockResolvedValueOnce(partial(0, body([BODY], false), '"new"'));
        const w = makeWritable();
        await rangeDownload({
            getUrl: async () => "https://b.s3.example/k",
            writable: w,
            fetchImpl,
            backoffMs: noWait,
        });
        expect(w.truncate).toHaveBeenCalledWith(0);
        expect(fetchImpl.mock.calls[3][1].headers).toEqual({ Range: "bytes=0-" });
        expect(Array.from(w.data)).toEqual(Array.from(BODY));
    });

    it("fails and aborts the writable after the resume limit", async () => {
        const fetchImpl = jest
            .fn()
            .mockResolvedValueOnce(probeOk())
            .mockResolvedValueOnce(partial(0, body([BODY.slice(0, 10)], true)))
            .mockRejectedValue(new TypeError("Failed to fetch"));
        const w = makeWritable();
        await expect(
            rangeDownload({
                getUrl: async () => "https://b.s3.example/k",
                writable: w,
                fetchImpl,
                maxResumes: 2,
                backoffMs: noWait,
            })
        ).rejects.toThrow();
        expect(w.abort).toHaveBeenCalled();
        expect(w.close).not.toHaveBeenCalled();
    });

    it("is unsupported before any write when the CORS probe is not readable", async () => {
        const fetchImpl = jest.fn().mockRejectedValue(new TypeError("Failed to fetch"));
        const w = makeWritable();
        await expect(
            rangeDownload({ getUrl: async () => "https://ext.example/k", writable: w, fetchImpl })
        ).rejects.toBeInstanceOf(RangeDownloadUnsupportedError);
        expect(w.write).not.toHaveBeenCalled();
        // The host is remembered: the next file does not probe again.
        await expect(
            rangeDownload({ getUrl: async () => "https://ext.example/k2", writable: w, fetchImpl })
        ).rejects.toBeInstanceOf(RangeDownloadUnsupportedError);
        expect(fetchImpl).toHaveBeenCalledTimes(1);
    });

    it("is unsupported when the server ignores the Range on the first request", async () => {
        const fetchImpl = jest
            .fn()
            .mockResolvedValueOnce(probeOk())
            .mockResolvedValueOnce({
                status: 200,
                headers: new Headers(),
                body: body([BODY]),
            } as unknown as Response);
        const w = makeWritable();
        await expect(
            rangeDownload({ getUrl: async () => "https://b.s3.example/k", writable: w, fetchImpl })
        ).rejects.toBeInstanceOf(RangeDownloadUnsupportedError);
        expect(w.write).not.toHaveBeenCalled();
    });
});
