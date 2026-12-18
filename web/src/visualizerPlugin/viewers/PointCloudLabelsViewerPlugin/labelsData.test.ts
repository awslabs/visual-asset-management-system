/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    DOWNLOAD_FORBIDDEN_MESSAGE,
    DOWNLOAD_NOT_FOUND_MESSAGE,
    DOWNLOAD_UNAUTHENTICATED_MESSAGE,
} from "../../core/streamFailure";
import {
    QUARANTINE_REFUSAL_MESSAGE,
    QUARANTINE_REFUSED_DOWNLOAD,
    quarantineRefusalResponse,
} from "../../core/quarantineRefusal.testdata";
import { clearPresignedUrlCache } from "../../core/presignedFetch";
import { loadSidecar, loadTile, loadTileIndex, loadTileSet } from "./labelsData";
import { parseTileIndex } from "./labelsContract";
import { makeDetection, makeIndex, makeSidecar, makeTileBytes } from "./labelsFixtures.testdata";

const mockDownloadAsset = jest.fn();
jest.mock("../../../services/APIService", () => ({
    downloadAsset: (...args: any[]) => mockDownloadAsset(...args),
}));
jest.mock("../../../utils/authTokenUtils", () => ({
    getDualAuthorizationHeader: jest.fn(() => Promise.resolve("Bearer test-token")),
}));

const mockFetch = jest.fn();
(globalThis as any).fetch = (...args: unknown[]) => mockFetch(...args);

const request = {
    databaseId: "db1",
    assetId: "asset1",
    assetKey: "asset1/survey/scan.laz",
};

const okResponse = (body: { text?: string; bytes?: ArrayBuffer; length?: number }) =>
    ({
        ok: true,
        status: 200,
        headers: {
            get: (name: string) =>
                name.toLowerCase() === "content-length" && body.length !== undefined
                    ? String(body.length)
                    : null,
        },
        text: async () => body.text ?? "",
        arrayBuffer: async () => body.bytes ?? new ArrayBuffer(0),
    } as unknown as Response);

const failureResponse = (status: number, body: unknown = {}) => {
    const json = async () => body;
    return {
        ok: false,
        status,
        headers: { get: () => "application/json" },
        json,
        text: async () => JSON.stringify(body),
        clone: () => ({ json }),
    } as unknown as Response;
};

beforeEach(() => {
    mockDownloadAsset.mockReset();
    mockFetch.mockReset();
    clearPresignedUrlCache();
});

describe("loadSidecar", () => {
    const presigned = () => mockDownloadAsset.mockResolvedValue([true, "https://s3.test/sidecar"]);

    it("asks for the file named by appending the suffix, at the asset version, without the file version", async () => {
        presigned();
        mockFetch.mockResolvedValue(
            okResponse({ text: JSON.stringify(makeSidecar([makeDetection("d1", "chair", 0.9)])) })
        );
        const result = await loadSidecar({ ...request, assetVersionId: "av1" });
        expect(mockDownloadAsset).toHaveBeenCalledWith(
            expect.objectContaining({
                databaseId: "db1",
                assetId: "asset1",
                key: "asset1/survey/scan.laz.detections.json",
                assetVersionId: "av1",
                versionId: undefined,
                downloadType: "assetFile",
            })
        );
        expect(result.kind).toBe("ok");
        if (result.kind === "ok") expect(result.sidecar.boxes).toHaveLength(1);
    });

    it("sends no Authorization header to the presigned URL", async () => {
        presigned();
        mockFetch.mockResolvedValue(okResponse({ text: JSON.stringify(makeSidecar([])) }));
        await loadSidecar(request);
        expect(mockFetch.mock.calls[0][0]).toBe("https://s3.test/sidecar");
        expect(JSON.stringify(mockFetch.mock.calls[0][1] ?? {})).not.toMatch(/authorization/i);
    });

    it("reports a file with no sidecar as not labeled", async () => {
        mockDownloadAsset.mockResolvedValue([
            false,
            "File not found in S3",
            400,
            "File not found in S3",
        ]);
        expect(await loadSidecar(request)).toEqual({ kind: "missing" });
    });

    it("reports a 404 from the route or from S3 as not labeled", async () => {
        mockDownloadAsset.mockResolvedValue([false, "Not found", 404, "Not found"]);
        expect(await loadSidecar(request)).toEqual({ kind: "missing" });
        mockDownloadAsset.mockResolvedValue([true, "https://s3.test/sidecar"]);
        mockFetch.mockResolvedValue({ ok: false, status: 404 } as unknown as Response);
        clearPresignedUrlCache();
        expect(await loadSidecar(request)).toEqual({ kind: "missing" });
    });

    it("words a refused download with the shared messages", async () => {
        mockDownloadAsset.mockResolvedValue([false, "Forbidden", 403]);
        expect(await loadSidecar(request)).toEqual({
            kind: "refused",
            message: DOWNLOAD_FORBIDDEN_MESSAGE,
        });
        mockDownloadAsset.mockResolvedValue([false, "Unauthorized", 401]);
        expect(await loadSidecar(request)).toEqual({
            kind: "refused",
            message: DOWNLOAD_UNAUTHENTICATED_MESSAGE,
        });
    });

    it("shows the API's own reason for a quarantine refusal", async () => {
        mockDownloadAsset.mockResolvedValue(QUARANTINE_REFUSED_DOWNLOAD);
        expect(await loadSidecar(request)).toEqual({
            kind: "refused",
            message: QUARANTINE_REFUSAL_MESSAGE,
        });
    });

    it("reports a sidecar that is not JSON, or not a detections file, as invalid", async () => {
        presigned();
        mockFetch.mockResolvedValue(okResponse({ text: "<html>" }));
        expect((await loadSidecar(request)).kind).toBe("invalid");
        clearPresignedUrlCache();
        mockFetch.mockResolvedValue(okResponse({ text: JSON.stringify({ kind: "other" }) }));
        expect((await loadSidecar(request)).kind).toBe("invalid");
    });

    it("refuses a sidecar larger than the limit without reading it", async () => {
        presigned();
        const body = okResponse({ text: "{}", length: 60 * 1024 * 1024 });
        const text = jest.spyOn(body, "text");
        mockFetch.mockResolvedValue(body);
        expect((await loadSidecar(request)).kind).toBe("invalid");
        expect(text).not.toHaveBeenCalled();
    });

    it("rethrows an abort so the viewer can stop quietly", async () => {
        presigned();
        const abort = new AbortController();
        mockFetch.mockImplementation(async () => {
            abort.abort();
            const error = new Error("aborted");
            error.name = "AbortError";
            throw error;
        });
        await expect(loadSidecar({ ...request, signal: abort.signal })).rejects.toThrow();
    });
});

describe("loadTileIndex", () => {
    it("reads the index from the file's viewer data with the authorization header", async () => {
        mockFetch.mockResolvedValue(okResponse({ text: JSON.stringify(makeIndex()) }));
        const result = await loadTileIndex(request, "https://api.test/");
        expect(result.kind).toBe("ok");
        const [url, init] = mockFetch.mock.calls[0];
        expect(url).toBe(
            "https://api.test/database/db1/assets/asset1/auxiliaryPreviewAssets/stream/asset1/survey/scan.laz/preview/PointCloudLabels/index.json"
        );
        expect(init.headers).toEqual({ Authorization: "Bearer test-token" });
    });

    it("treats a 404 as no tiles", async () => {
        mockFetch.mockResolvedValue(failureResponse(404));
        expect(await loadTileIndex(request, "https://api.test/")).toEqual({ kind: "missing" });
    });

    it("words a 403, a 401 and the API's own refusal", async () => {
        mockFetch.mockResolvedValue(failureResponse(403));
        expect(await loadTileIndex(request, "https://api.test/")).toEqual({
            kind: "unavailable",
            message: DOWNLOAD_FORBIDDEN_MESSAGE,
        });
        mockFetch.mockResolvedValue(failureResponse(401));
        expect(await loadTileIndex(request, "https://api.test/")).toEqual({
            kind: "unavailable",
            message: DOWNLOAD_UNAUTHENTICATED_MESSAGE,
        });
        mockFetch.mockResolvedValue(quarantineRefusalResponse());
        expect(await loadTileIndex(request, "https://api.test/")).toEqual({
            kind: "unavailable",
            message: QUARANTINE_REFUSAL_MESSAGE,
        });
    });

    it("names a failure with no answer (a block or a network error)", async () => {
        mockFetch.mockRejectedValue(new TypeError("Failed to fetch"));
        const result = await loadTileIndex(request, "https://api.test/");
        expect(result.kind).toBe("unavailable");
        if (result.kind === "unavailable") expect(result.message).toMatch(/Unable to reach/);
    });

    it("reports an index that is not readable as unavailable", async () => {
        mockFetch.mockResolvedValue(okResponse({ text: "not json" }));
        expect((await loadTileIndex(request, "https://api.test/")).kind).toBe("unavailable");
        mockFetch.mockResolvedValue(
            okResponse({ text: JSON.stringify(makeIndex({ schemaVersion: 9 })) })
        );
        const result = await loadTileIndex(request, "https://api.test/");
        expect(result.kind).toBe("unavailable");
    });

    it("words the not-found sentence from the shared constant for a 404 on a tile", async () => {
        const index = parseTileIndex(makeIndex());
        mockFetch.mockResolvedValue(failureResponse(404));
        await expect(loadTile(request, "https://api.test/", index, index.tiles[0])).rejects.toThrow(
            DOWNLOAD_NOT_FOUND_MESSAGE
        );
    });
});

describe("loadTileSet", () => {
    const index = parseTileIndex(makeIndex({ pointFormat: "xyz" }));
    const twoPoints = () =>
        makeTileBytes("xyz", [
            [1, 2, 3],
            [4, 5, 6],
        ]);

    it("loads the overview first, then the detail tiles, handing each over as it arrives", async () => {
        mockFetch.mockImplementation(async () => okResponse({ bytes: twoPoints() }));
        const seen: string[] = [];
        const progress = await loadTileSet(request, "https://api.test/", index, (tile) =>
            seen.push(tile.file)
        );
        expect(seen).toEqual(["overview.bin", "detail_0000.bin"]);
        expect(progress).toMatchObject({ loaded: 2, failed: 0, points: 4, skippedForBudget: 0 });
    });

    it("keeps the tiles that load when another fails", async () => {
        mockFetch
            .mockResolvedValueOnce(okResponse({ bytes: twoPoints() }))
            .mockResolvedValueOnce(failureResponse(403));
        const progress = await loadTileSet(request, "https://api.test/", index, jest.fn());
        expect(progress).toMatchObject({
            loaded: 1,
            failed: 1,
            firstFailure: DOWNLOAD_FORBIDDEN_MESSAGE,
        });
    });

    it("counts a tile whose bytes do not match the index as failed", async () => {
        mockFetch.mockResolvedValue(okResponse({ bytes: new ArrayBuffer(10) }));
        const progress = await loadTileSet(request, "https://api.test/", index, jest.fn());
        expect(progress).toMatchObject({ loaded: 0, failed: 2 });
    });

    it("reports the tiles left out to stay within the budget", async () => {
        mockFetch.mockImplementation(async () => okResponse({ bytes: twoPoints() }));
        const progress = await loadTileSet(request, "https://api.test/", index, jest.fn(), 3);
        expect(progress).toMatchObject({ loaded: 1, skippedForBudget: 1, points: 2 });
    });

    it("stops when the viewer is closed", async () => {
        const abort = new AbortController();
        mockFetch.mockImplementation(async () => {
            abort.abort();
            return okResponse({ bytes: twoPoints() });
        });
        const onTile = jest.fn();
        const progress = await loadTileSet(
            { ...request, signal: abort.signal },
            "https://api.test/",
            index,
            onTile
        );
        expect(onTile).not.toHaveBeenCalled();
        expect(progress.loaded).toBe(0);
        expect(mockFetch).toHaveBeenCalledTimes(1);
    });
});

describe("bounding a tile before it is read", () => {
    const index = parseTileIndex(makeIndex({ pointFormat: "xyz" }));
    const bytes = () =>
        makeTileBytes("xyz", [
            [1, 2, 3],
            [4, 5, 6],
        ]);

    it("refuses a body whose Content-Length is not pointCount x stride x 4, without reading it", async () => {
        const body = okResponse({ bytes: bytes(), length: 25 });
        const read = jest.spyOn(body, "arrayBuffer");
        mockFetch.mockResolvedValue(body);
        await expect(loadTile(request, "https://api.test/", index, index.tiles[0])).rejects.toThrow(
            /different size/
        );
        expect(read).not.toHaveBeenCalled();
    });

    it("reads a body whose Content-Length matches", async () => {
        mockFetch.mockResolvedValue(okResponse({ bytes: bytes(), length: 24 }));
        const tile = await loadTile(request, "https://api.test/", index, index.tiles[0]);
        expect(tile.count).toBe(2);
    });

    it("checks the length after the read when the answer carries no Content-Length", async () => {
        mockFetch.mockResolvedValue(okResponse({ bytes: new ArrayBuffer(36) }));
        await expect(loadTile(request, "https://api.test/", index, index.tiles[0])).rejects.toThrow(
            /different number of points/
        );
    });

    it("refuses a tile over the limit for its level without requesting it, and the set goes on", async () => {
        const oversized = parseTileIndex(
            makeIndex({
                pointFormat: "xyz",
                tiles: [
                    { ...(makeIndex().tiles as any[])[0], pointCount: 1_000_001 },
                    { ...(makeIndex().tiles as any[])[1], pointCount: 2 },
                ],
            })
        );
        mockFetch.mockResolvedValue(okResponse({ bytes: bytes(), length: 24 }));
        const onTile = jest.fn();
        const progress = await loadTileSet(request, "https://api.test/", oversized, onTile);
        expect(mockFetch).toHaveBeenCalledTimes(1);
        expect(onTile).toHaveBeenCalledTimes(1);
        expect(progress).toMatchObject({
            loaded: 1,
            failed: 1,
            firstFailure: "A point tile is larger than the pipeline writes, so it was not loaded.",
        });
    });

    it("refuses a detail tile over 500,000 points and an overview over the budget, never throwing", async () => {
        const detail = parseTileIndex(
            makeIndex({
                pointFormat: "xyz",
                tiles: [{ ...(makeIndex().tiles as any[])[1], pointCount: 500_001 }],
            })
        );
        const progress = await loadTileSet(request, "https://api.test/", detail, jest.fn());
        expect(progress.failed).toBe(1);
        const overview = parseTileIndex(makeIndex({ pointFormat: "xyz" }));
        mockFetch.mockClear();
        const skipped = await loadTileSet(request, "https://api.test/", overview, jest.fn(), 1);
        expect(skipped.loaded).toBe(0);
        expect(mockFetch).not.toHaveBeenCalled();
    });
});
