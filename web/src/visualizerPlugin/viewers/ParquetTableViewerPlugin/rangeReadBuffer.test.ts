/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { PRESIGNED_LINK_UNAVAILABLE_MESSAGE, PresignedReadError } from "../../core/presignedFetch";
import {
    CONTENT_RANGE_UNAVAILABLE_MESSAGE,
    FILE_TOO_LARGE_MESSAGE,
    MAX_FILE_BYTES,
    MAX_SLICE_BYTES,
    READ_TOO_LARGE_MESSAGE,
    ReadLimitError,
    createRangeReadBuffer,
    formatParquetCell,
} from "./rangeReadBuffer";

function reply(status: number, contentRange?: string, body = new ArrayBuffer(4)) {
    return {
        ok: status >= 200 && status < 300,
        status,
        headers: {
            get: (n: string) => (n.toLowerCase() === "content-range" ? contentRange : null),
        },
        arrayBuffer: async () => body,
    } as unknown as Response;
}

function setup(fetchImpl: jest.Mock, extra: any = {}) {
    const resolveUrl = jest.fn(async (fresh: boolean) =>
        fresh ? "https://s3.example/f?gen=2" : "https://s3.example/f?gen=1"
    );
    const reportExpired = jest.fn(async () => undefined);
    return {
        resolveUrl,
        reportExpired,
        create: () =>
            createRangeReadBuffer({
                resolveUrl,
                reportExpired,
                fetchImpl: fetchImpl as unknown as typeof fetch,
                ...extra,
            }),
    };
}

describe("createRangeReadBuffer", () => {
    it("reads the byte length from a bytes=0-0 probe", async () => {
        const f = jest.fn().mockResolvedValue(reply(206, "bytes 0-0/12345"));
        const buf = await setup(f).create();
        expect(buf.byteLength).toBe(12345);
        expect(f.mock.calls[0][1].headers.Range).toBe("bytes=0-0");
    });

    it("refuses a response without Content-Range", async () => {
        const f = jest.fn().mockResolvedValue(reply(200));
        await expect(setup(f).create()).rejects.toThrow(CONTENT_RANGE_UNAVAILABLE_MESSAGE);
    });

    it("requests Range bytes=start-(end-1)", async () => {
        const f = jest.fn().mockResolvedValue(reply(206, "bytes 0-0/100"));
        const buf = await setup(f).create();
        await buf.slice(10, 20);
        await buf.slice(50);
        expect(f.mock.calls[1][1].headers.Range).toBe("bytes=10-19");
        expect(f.mock.calls[2][1].headers.Range).toBe("bytes=50-");
    });

    it("resolves the URL before each fetch", async () => {
        const f = jest.fn().mockResolvedValue(reply(206, "bytes 0-0/100"));
        const s = setup(f);
        const buf = await s.create();
        await buf.slice(0, 4);
        expect(s.resolveUrl).toHaveBeenCalledTimes(2);
        expect(s.resolveUrl).toHaveBeenCalledWith(false);
    });

    it("sends no Authorization header and passes the signal to each fetch", async () => {
        const f = jest.fn().mockResolvedValue(reply(206, "bytes 0-0/100"));
        const controller = new AbortController();
        const buf = await setup(f, { signal: controller.signal }).create();
        await buf.slice(0, 4);
        for (const call of f.mock.calls) {
            expect(call[1].signal).toBe(controller.signal);
            expect(call[1].headers.Authorization).toBeUndefined();
        }
    });

    it("a 403 reports the URL and retries once with the re-minted one", async () => {
        const f = jest
            .fn()
            .mockResolvedValueOnce(reply(206, "bytes 0-0/100"))
            .mockResolvedValueOnce(reply(403))
            .mockResolvedValueOnce(reply(206, undefined, new ArrayBuffer(8)));
        const s = setup(f);
        const buf = await s.create();
        const out = await buf.slice(0, 8);
        expect(out.byteLength).toBe(8);
        expect(s.reportExpired).toHaveBeenCalledWith("https://s3.example/f?gen=1");
        expect(s.resolveUrl).toHaveBeenLastCalledWith(true);
        expect(f.mock.calls[2][0]).toContain("gen=2");
    });

    it("a second 403 fails with PRESIGNED_LINK_UNAVAILABLE_MESSAGE", async () => {
        const f = jest
            .fn()
            .mockResolvedValueOnce(reply(206, "bytes 0-0/100"))
            .mockResolvedValue(reply(403));
        const buf = await setup(f).create();
        const error = await buf.slice(0, 8).catch((e) => e);
        expect(error).toBeInstanceOf(PresignedReadError);
        expect(error.status).toBe(403);
        expect(error.message).toBe(PRESIGNED_LINK_UNAVAILABLE_MESSAGE);
    });
});

describe("createRangeReadBuffer size caps", () => {
    const huge = (total: number) => jest.fn().mockResolvedValue(reply(206, `bytes 0-0/${total}`));

    it("refuses a file larger than the file cap at the probe", async () => {
        const f = huge(MAX_FILE_BYTES + 1);
        const error = await setup(f)
            .create()
            .catch((e) => e);
        expect(error).toBeInstanceOf(ReadLimitError);
        expect(error.message).toBe(FILE_TOO_LARGE_MESSAGE);
        expect(f).toHaveBeenCalledTimes(1);
    });

    it("refuses a slice above the slice cap without a request", async () => {
        const f = huge(MAX_FILE_BYTES);
        const buf = await setup(f).create();
        const error = await buf.slice(0, MAX_SLICE_BYTES + 1).catch((e) => e);
        expect(error).toBeInstanceOf(ReadLimitError);
        expect(error.message).toBe(READ_TOO_LARGE_MESSAGE);
        expect(f).toHaveBeenCalledTimes(1);
    });

    it("counts an open-ended slice as the rest of the file", async () => {
        const f = huge(MAX_SLICE_BYTES * 4);
        const buf = await setup(f).create();
        await expect(buf.slice(10)).rejects.toBeInstanceOf(ReadLimitError);
        expect(f).toHaveBeenCalledTimes(1);
        // The last bytes of the same file are fine.
        await buf.slice(MAX_SLICE_BYTES * 4 - 100);
        expect(f).toHaveBeenCalledTimes(2);
    });

    it("refuses a response that declares or returns more than was asked for", async () => {
        const declared = {
            ...reply(206, undefined, new ArrayBuffer(4)),
            headers: {
                get: (n: string) => (n.toLowerCase() === "content-length" ? "999999" : null),
            },
        } as unknown as Response;
        const f = jest
            .fn()
            .mockResolvedValueOnce(reply(206, "bytes 0-0/1000"))
            .mockResolvedValueOnce(declared)
            .mockResolvedValueOnce(reply(206, undefined, new ArrayBuffer(500)));
        const buf = await setup(f).create();
        await expect(buf.slice(0, 10)).rejects.toBeInstanceOf(ReadLimitError);
        await expect(buf.slice(0, 10)).rejects.toBeInstanceOf(ReadLimitError);
    });

    it("withSignal sends the window's own signal to the fetch", async () => {
        const f = jest.fn().mockResolvedValue(reply(206, "bytes 0-0/100"));
        const base = new AbortController();
        const win = new AbortController();
        const buf = await setup(f, { signal: base.signal }).create();
        await buf.withSignal(win.signal).slice(0, 4);
        expect(f.mock.calls[1][1].signal).toBe(win.signal);
        await buf.slice(0, 4);
        expect(f.mock.calls[2][1].signal).toBe(base.signal);
    });
});

describe("formatParquetCell", () => {
    it("keeps every digit of a BigInt and words dates, bytes and nulls", () => {
        expect(formatParquetCell(BigInt("1730000000123456789"))).toBe("1730000000123456789");
        expect(formatParquetCell(new Date(0))).toBe("1970-01-01T00:00:00.000Z");
        expect(formatParquetCell(new Uint8Array(3))).toBe("3 bytes");
        expect(formatParquetCell(null)).toBe("");
        expect(formatParquetCell({ a: BigInt(1) })).toBe('{"a":"1"}');
        expect(formatParquetCell(1.5)).toBe("1.5");
    });
});
