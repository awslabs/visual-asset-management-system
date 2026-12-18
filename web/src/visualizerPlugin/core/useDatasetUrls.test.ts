/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as fs from "fs";
import * as path from "path";

jest.mock("../../services/apiClient", () => ({
    apiClient: { get: jest.fn(), post: jest.fn(), put: jest.fn(), del: jest.fn() },
    isRequestBlocked: () => false,
}));

import { apiClient } from "../../services/apiClient";
import { BULK_DOWNLOAD_TOO_LARGE_MESSAGE } from "../../services/FileOperationsService";
import { NETWORK_FAILURE_MESSAGE } from "../../services/networkFailure";
import { clearPresignedUrlCache } from "./presignedUrlCache";
import { DOWNLOAD_FORBIDDEN_MESSAGE } from "./streamFailure";
import {
    QUARANTINE_REFUSAL_BODY,
    QUARANTINE_REFUSAL_MESSAGE,
    QUARANTINE_REFUSAL_STATUS,
} from "./quarantineRefusal.testdata";
import { FileInfo } from "./types";
import {
    DATASET_REMINT_CAP_SECONDS,
    DATASET_URL_DENIED_MESSAGE,
    DATASET_URL_UNAVAILABLE_MESSAGE,
    DatasetUrlCache,
    remintDelaySeconds,
} from "./useDatasetUrls";

const post = apiClient.post as jest.Mock;

function file(key: string, assetId = "a1", versionId?: string): FileInfo {
    return {
        filename: key.slice(1),
        key,
        isDirectory: false,
        assetId,
        databaseId: "db1",
        versionId,
    } as FileInfo;
}

let generation = 0;
function mint(expiresIn = 86400) {
    post.mockImplementation(async (_path: string, opts: any) => {
        generation += 1;
        const n = generation;
        return {
            expiresIn,
            files: opts.body.keys.map((k: any) => ({
                key: k.key,
                versionId: k.versionId ?? null,
                success: true,
                downloadUrl: `https://s3.example${k.key}?gen=${n}`,
            })),
        };
    });
}
function refuse(status: number, body: any) {
    post.mockImplementation(async () => {
        const error: any = new Error(body?.message ?? "refused");
        error.status = status;
        error.body = body;
        throw error;
    });
}

const caches: DatasetUrlCache[] = [];
function make(files: FileInfo[]) {
    const cache = new DatasetUrlCache(files);
    caches.push(cache);
    return cache;
}

beforeEach(() => {
    jest.useFakeTimers();
    jest.setSystemTime(new Date("2026-01-01T00:00:00Z"));
    post.mockReset();
    (apiClient.get as jest.Mock).mockReset();
    (apiClient.put as jest.Mock).mockReset();
    (apiClient.del as jest.Mock).mockReset();
    generation = 0;
});

afterEach(() => {
    caches.splice(0).forEach((c) => c.dispose());
    // every case calls only bulk download
    expect(apiClient.get).not.toHaveBeenCalled();
    expect(apiClient.put).not.toHaveBeenCalled();
    expect(apiClient.del).not.toHaveBeenCalled();
    post.mock.calls.forEach(([p]) =>
        expect(p).toMatch(/^database\/[^/]+\/assets\/[^/]+\/download$/)
    );
    jest.useRealTimers();
});

const keyCounts = () => post.mock.calls.map(([, o]) => o.body.keys.length as number);

describe("DatasetUrlCache", () => {
    test("chunks by asset and at most 1,500 keys per request", async () => {
        mint();
        const files = [
            ...Array.from({ length: 3001 }, (_, i) => file(`/f${i}.mp4`, "a1")),
            file("/x.mp4", "a2"),
            file("/y.mp4", "a2"),
        ];
        const cache = make(files);
        await Promise.all(files.map((f) => cache.getUrl(f)));
        expect(keyCounts()).toEqual([1500, 1500, 1, 2]);
        expect(post.mock.calls.map(([p]) => p)).toEqual([
            "database/db1/assets/a1/download",
            "database/db1/assets/a1/download",
            "database/db1/assets/a1/download",
            "database/db1/assets/a2/download",
        ]);
    });

    test("sends {key, versionId} per entry", async () => {
        mint();
        const files = [file("/a.mp4", "a1", "v1"), file("/b.mp4")];
        const cache = make(files);
        await Promise.all(files.map((f) => cache.getUrl(f)));
        expect(post.mock.calls[0][1].body).toEqual({
            downloadType: "assetFile",
            keys: [{ key: "/a.mp4", versionId: "v1" }, { key: "/b.mp4" }],
        });
    });

    it.each([
        [86400, 2700],
        [3600, 2700],
        [300, 240],
        [60, 30],
        [20, 30],
    ])("re-mints %i-second links %i s after the mint", async (expiresIn, delay) => {
        mint(expiresIn);
        const f = file("/a.mp4");
        const cache = make([f]);
        await cache.getUrl(f);
        expect(remintDelaySeconds(expiresIn)).toBe(delay);
        await jest.advanceTimersByTimeAsync((delay - 1) * 1000);
        expect(post).toHaveBeenCalledTimes(1);
        await jest.advanceTimersByTimeAsync(1000);
        expect(post).toHaveBeenCalledTimes(2);
    });

    test("the re-mint cap equals the core refresh cap", () => {
        expect(DATASET_REMINT_CAP_SECONDS).toBe(2700);
        const text = fs.readFileSync(
            path.join(__dirname, "../../common/cogRaster/presignedUrl.ts"),
            "utf8"
        );
        expect(text).toContain("MAX_REFRESH_MS = 45 * 60 * 1000");
    });

    test("never hands out a link past its expiresIn", async () => {
        mint(20);
        const f = file("/a.mp4");
        const cache = make([f]);
        expect(await cache.getUrl(f)).toContain("gen=1");
        jest.setSystemTime(Date.now() + 19_000);
        expect(await cache.getUrl(f)).toContain("gen=1");
        expect(post).toHaveBeenCalledTimes(1);
        jest.setSystemTime(Date.now() + 1_000);
        expect(await cache.getUrl(f)).toContain("gen=2");
        expect(post).toHaveBeenCalledTimes(2);
    });

    test("re-mints immediately on a 403", async () => {
        mint();
        const f = file("/a.mp4");
        const cache = make([f]);
        const u1 = await cache.getUrl(f);
        await cache.reportExpired(f, u1);
        expect(post).toHaveBeenCalledTimes(2);
        expect(await cache.getUrl(f)).toContain("gen=2");
    });

    test("re-mints on fetch when the chunk is past its re-mint time", async () => {
        mint();
        const f = file("/a.mp4");
        const cache = make([f]);
        await cache.getUrl(f);
        jest.setSystemTime(Date.now() + 2_701_000);
        expect(await cache.getUrl(f)).toContain("gen=2");
        expect(post).toHaveBeenCalledTimes(2);
    });

    test("two concurrent 403s on one chunk produce one bulk-download call", async () => {
        mint();
        const f1 = file("/a.mp4");
        const f2 = file("/b.mp4");
        const cache = make([f1, f2]);
        const [u1, u2] = await Promise.all([cache.getUrl(f1), cache.getUrl(f2)]);
        await Promise.all([cache.reportExpired(f1, u1), cache.reportExpired(f2, u2)]);
        expect(post).toHaveBeenCalledTimes(2);
    });

    describe("403 handling", () => {
        async function setup() {
            mint();
            const f1 = file("/a.mp4");
            const f2 = file("/b.mp4");
            const cache = make([f1, f2]);
            const u1 = await cache.getUrl(f1);
            await cache.getUrl(f2);
            return { cache, f1, f2, u1 };
        }

        test("a 403 from a URL minted after the in-flight call started triggers none", async () => {
            const { cache, f1, u1 } = await setup();
            await cache.reportExpired(f1, u1);
            const u1b = await cache.getUrl(f1);
            jest.setSystemTime(Date.now() + 2_000);
            await cache.reportExpired(f1, u1b);
            await cache.reportExpired(f1, u1);
            expect(post).toHaveBeenCalledTimes(2);
            expect(cache.status(f1)).toEqual({
                state: "unavailable",
                reason: DATASET_URL_DENIED_MESSAGE,
            });
        });

        test("a 403 on a current link older than the floor re-mints", async () => {
            const { cache, f1, u1 } = await setup();
            await cache.reportExpired(f1, u1);
            const u1b = await cache.getUrl(f1);
            jest.setSystemTime(Date.now() + 31_000);
            await cache.reportExpired(f1, u1b);
            expect(post).toHaveBeenCalledTimes(3);
        });

        test("a second 403 within 30 s of a 403-triggered re-mint is a denial", async () => {
            const { cache, f1, f2, u1 } = await setup();
            await cache.reportExpired(f1, u1);
            const u1b = await cache.getUrl(f1);
            jest.setSystemTime(Date.now() + 29_000);
            await cache.reportExpired(f1, u1b);
            expect(post).toHaveBeenCalledTimes(2);
            expect(cache.status(f1)).toEqual({
                state: "unavailable",
                reason: DATASET_URL_DENIED_MESSAGE,
            });
            expect(await cache.getUrl(f1)).toBeUndefined();
            expect(cache.status(f2)).toEqual({ state: "ready" });
        });
    });

    test("a 403 right after a timer re-mint re-mints", async () => {
        mint(60);
        const f1 = file("/a.mp4");
        const cache = make([f1]);
        await cache.getUrl(f1);
        await jest.advanceTimersByTimeAsync(30_000);
        expect(post).toHaveBeenCalledTimes(2);
        const u1t = await cache.getUrl(f1);
        expect(u1t).toContain("gen=2");
        await cache.reportExpired(f1, u1t);
        expect(post).toHaveBeenCalledTimes(3);
        expect(cache.status(f1)).toEqual({ state: "ready" });
    });

    test("reports the entries the bulk call failed", async () => {
        post.mockResolvedValue({
            expiresIn: 86400,
            files: [{ key: "/a.mp4", success: false, error: "File is archived" }],
        });
        const f = file("/a.mp4");
        const cache = make([f]);
        expect(await cache.getUrl(f)).toBeUndefined();
        expect(cache.status(f)).toEqual({ state: "unavailable", reason: "File is archived" });
    });

    describe("refused mints", () => {
        test.each([
            [QUARANTINE_REFUSAL_STATUS, QUARANTINE_REFUSAL_BODY, QUARANTINE_REFUSAL_MESSAGE],
            [403, { message: "denied" }, DOWNLOAD_FORBIDDEN_MESSAGE],
            [500, {}, DATASET_URL_UNAVAILABLE_MESSAGE],
            [
                409,
                {
                    message:
                        "The storage bucket of this asset is not connected to this deployment. An administrator can reconnect it; see 'Disconnected bucket registrations' in the external bucket guide.",
                },
                "The storage bucket of this asset is not connected to this deployment. An administrator can reconnect it; see 'Disconnected bucket registrations' in the external bucket guide.",
            ],
        ])("words a refused mint as the API answered (%i)", async (status, body, reason) => {
            refuse(status, body);
            const files = [file("/a.mp4"), file("/b.mp4")];
            const cache = make(files);
            expect(await cache.getUrl(files[0])).toBeUndefined();
            files.forEach((f) => expect(cache.status(f)).toEqual({ state: "unavailable", reason }));
        });

        test("a mint that got no reply says the service could not be reached", async () => {
            post.mockRejectedValue(new TypeError("Failed to fetch"));
            const files = [file("/a.mp4"), file("/b.mp4")];
            const cache = make(files);
            await cache.getUrl(files[0]);
            files.forEach((f) =>
                expect(cache.status(f)).toEqual({
                    state: "unavailable",
                    reason: NETWORK_FAILURE_MESSAGE,
                })
            );
        });
    });

    describe("too-large requests", () => {
        const tooLarge = { message: BULK_DOWNLOAD_TOO_LARGE_MESSAGE };
        const four = () => ["/a", "/b", "/c", "/d"].map((k) => file(`${k}.mp4`));

        test("halves a chunk the route refuses as too large and mints the halves", async () => {
            mint();
            let first = true;
            const ok = post.getMockImplementation()!;
            post.mockImplementation(async (p: string, o: any) => {
                if (first) {
                    first = false;
                    const error: any = new Error("too large");
                    error.status = 400;
                    error.body = tooLarge;
                    throw error;
                }
                return ok(p, o);
            });
            const files = four();
            const cache = make(files);
            await Promise.all(files.map((f) => cache.getUrl(f)));
            expect(keyCounts()).toEqual([4, 2, 2]);
            files.forEach((f) => expect(cache.status(f)).toEqual({ state: "ready" }));
            await jest.advanceTimersByTimeAsync(2_700_000);
            expect(keyCounts().slice(3)).toEqual([2, 2]);
        });

        test("keeps halving down to one key", async () => {
            mint();
            const ok = post.getMockImplementation()!;
            post.mockImplementation(async (p: string, o: any) => {
                if (o.body.keys.length > 1) {
                    const error: any = new Error("too large");
                    error.status = 400;
                    error.body = tooLarge;
                    throw error;
                }
                return ok(p, o);
            });
            const files = four();
            const cache = make(files);
            await Promise.all(files.map((f) => cache.getUrl(f)));
            expect(keyCounts().sort()).toEqual([1, 1, 1, 1, 2, 2, 4]);
            files.forEach((f) => expect(cache.status(f)).toEqual({ state: "ready" }));
        });

        test("a one-key request refused as too large marks that entry unavailable", async () => {
            refuse(400, tooLarge);
            const files = [file("/a.mp4"), file("/b.mp4")];
            const cache = make(files);
            await Promise.all(files.map((f) => cache.getUrl(f)));
            expect(keyCounts().sort()).toEqual([1, 1, 2]);
            files.forEach((f) =>
                expect(cache.status(f)).toEqual({
                    state: "unavailable",
                    reason: BULK_DOWNLOAD_TOO_LARGE_MESSAGE,
                })
            );
        });
    });

    test("sign-out drops every link and timer", async () => {
        mint();
        const f = file("/a.mp4");
        const cache = make([f]);
        expect(await cache.getUrl(f)).toContain("gen=1");
        clearPresignedUrlCache();
        expect(cache.status(f)).toEqual({ state: "pending" });
        await jest.advanceTimersByTimeAsync(2_700_000);
        expect(post).toHaveBeenCalledTimes(1);
        expect(await cache.getUrl(f)).toContain("gen=2");
        expect(post).toHaveBeenCalledTimes(2);
    });

    test("never logs a link", async () => {
        const spies = (["log", "info", "warn", "error", "debug"] as const).map((m) =>
            jest.spyOn(console, m).mockImplementation(() => undefined)
        );
        try {
            mint();
            const f = file("/a.mp4");
            const cache = make([f]);
            const u = await cache.getUrl(f);
            await cache.reportExpired(f, u);
            refuse(500, {});
            const g = file("/z.mp4", "a9");
            const other = make([g]);
            await other.getUrl(g);
            const logged = spies.flatMap((s) => s.mock.calls.map((c) => c.map(String).join(" ")));
            logged.forEach((line) => expect(line).not.toContain("gen="));
        } finally {
            spies.forEach((s) => s.mockRestore());
        }
    });

    describe("failed re-mints", () => {
        /** The first call mints; the later calls fail with `failure` until `recover` is set. */
        function flaky(expiresIn: number) {
            const state = { recover: false };
            const ok = (_p: string, opts: any) => {
                generation += 1;
                const n = generation;
                return Promise.resolve({
                    expiresIn,
                    files: opts.body.keys.map((k: any) => ({
                        key: k.key,
                        success: true,
                        downloadUrl: `https://s3.example${k.key}?gen=${n}`,
                    })),
                });
            };
            let calls = 0;
            post.mockImplementation((p: string, o: any) => {
                calls += 1;
                if (calls === 1 || state.recover) return ok(p, o);
                return Promise.reject(new TypeError("Failed to fetch"));
            });
            return state;
        }

        test("a failed timer re-mint keeps the links that are still valid and retries", async () => {
            const state = flaky(300);
            const f = file("/a.mp4");
            const cache = make([f]);
            expect(await cache.getUrl(f)).toContain("gen=1");
            await jest.advanceTimersByTimeAsync(240_000);
            expect(post).toHaveBeenCalledTimes(2);
            expect(cache.status(f)).toEqual({ state: "ready" });
            expect(await cache.getUrl(f)).toContain("gen=1");
            expect(post).toHaveBeenCalledTimes(2);
            state.recover = true;
            await jest.advanceTimersByTimeAsync(30_000);
            expect(post).toHaveBeenCalledTimes(3);
            expect(cache.status(f)).toEqual({ state: "ready" });
            expect(await cache.getUrl(f)).toContain("gen=2");
        });

        test("links that expired while every retry failed show the failure, then recover", async () => {
            const state = flaky(300);
            const f1 = file("/a.mp4");
            const f2 = file("/b.mp4");
            const cache = make([f1, f2]);
            await Promise.all([cache.getUrl(f1), cache.getUrl(f2)]);
            await jest.advanceTimersByTimeAsync(301_000);
            [f1, f2].forEach((f) =>
                expect(cache.status(f)).toEqual({
                    state: "unavailable",
                    reason: NETWORK_FAILURE_MESSAGE,
                })
            );
            expect(await cache.getUrl(f1)).toBeUndefined();
            state.recover = true;
            await jest.advanceTimersByTimeAsync(300_000);
            expect(cache.status(f1)).toEqual({ state: "ready" });
        });

        test("backs off between retries: 30 s, then 60 s, capped at 5 minutes", async () => {
            flaky(86400);
            const f = file("/a.mp4");
            const cache = make([f]);
            await cache.getUrl(f);
            await jest.advanceTimersByTimeAsync(2_700_000);
            expect(post).toHaveBeenCalledTimes(2);
            await jest.advanceTimersByTimeAsync(30_000);
            expect(post).toHaveBeenCalledTimes(3);
            await jest.advanceTimersByTimeAsync(59_000);
            expect(post).toHaveBeenCalledTimes(3);
            await jest.advanceTimersByTimeAsync(1_000);
            expect(post).toHaveBeenCalledTimes(4);
            // 30 -> 60 -> 120 -> 240 -> 300 -> 300
            await jest.advanceTimersByTimeAsync(120_000 + 240_000 + 300_000);
            expect(post).toHaveBeenCalledTimes(7);
            await jest.advanceTimersByTimeAsync(300_000);
            expect(post).toHaveBeenCalledTimes(8);
        });

        test("a fetch during the backoff does not mint again", async () => {
            flaky(86400);
            const f = file("/a.mp4");
            const cache = make([f]);
            await cache.getUrl(f);
            jest.setSystemTime(Date.now() + 2_701_000);
            expect(await cache.getUrl(f)).toContain("gen=1");
            expect(post).toHaveBeenCalledTimes(2);
            expect(await cache.getUrl(f)).toContain("gen=1");
            expect(post).toHaveBeenCalledTimes(2);
        });
    });
});
