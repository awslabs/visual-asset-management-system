/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { render, screen, waitFor } from "@testing-library/react";

jest.mock("../../../services/apiClient", () => ({
    apiClient: { get: jest.fn(), post: jest.fn(), put: jest.fn(), del: jest.fn() },
    isRequestBlocked: () => false,
}));
jest.mock("../../../services/APIService", () => ({
    downloadAsset: jest.fn(),
    isRequestBlocked: () => false,
}));
jest.mock("react-data-grid", () => ({
    __esModule: true,
    default: ({ columns, rows }: any) => (
        <div data-testid="data-grid">
            {columns.map((c: any) => (
                <span key={c.key} data-testid="column">
                    {c.name}
                </span>
            ))}
            <span data-testid="rows">{JSON.stringify(rows)}</span>
        </div>
    ),
}));

import { apiClient } from "../../../services/apiClient";
import { downloadAsset } from "../../../services/APIService";
import { clearPresignedUrlCache } from "../../core/presignedFetch";
import {
    QUARANTINE_REFUSAL_BODY,
    QUARANTINE_REFUSAL_MESSAGE,
    QUARANTINE_REFUSAL_STATUS,
    QUARANTINE_REFUSED_DOWNLOAD,
} from "../../core/quarantineRefusal.testdata";
import { SNAPPY_INT64_PARQUET_BASE64 } from "./__fixtures__/snappyInt64.parquet.base64";
import ParquetTableViewerComponent from "./ParquetTableViewerComponent";
import { FILE_TOO_LARGE_MESSAGE, MAX_FILE_BYTES } from "./rangeReadBuffer";

const post = apiClient.post as jest.Mock;
const download = downloadAsset as jest.Mock;

const BYTES = Uint8Array.from(Buffer.from(SNAPPY_INT64_PARQUET_BASE64, "base64"));

/** Serves the fixture by range; `deny` lists URL fragments answered with 403. */
function serveFixture(deny: string[] = []) {
    const urls: string[] = [];
    const fn = jest.fn(async (url: string, init: any) => {
        urls.push(url);
        if (deny.some((d) => url.includes(d))) {
            return { ok: false, status: 403, headers: { get: () => null } } as any;
        }
        const range = /bytes=(\d+)-(\d*)/.exec(init?.headers?.Range ?? "");
        const start = Number(range?.[1] ?? 0);
        const end = range?.[2] ? Number(range[2]) + 1 : BYTES.byteLength;
        const slice = BYTES.slice(start, Math.min(end, BYTES.byteLength));
        return {
            ok: true,
            status: 206,
            headers: {
                get: (n: string) =>
                    n.toLowerCase() === "content-range"
                        ? `bytes ${start}-${start + slice.byteLength - 1}/${BYTES.byteLength}`
                        : null,
            },
            arrayBuffer: async () =>
                slice.buffer.slice(slice.byteOffset, slice.byteOffset + slice.byteLength),
        } as any;
    });
    (global as any).fetch = fn;
    return { fn, urls };
}

/** A SigV4-shaped URL, which the presigned URL cache keeps while it is valid. */
function signed(path: string, gen: number): string {
    const date = new Date().toISOString().replace(/[-:]/g, "").replace(/\.\d+/, "");
    return `https://s3.example${path}?gen=${gen}&X-Amz-Date=${date}&X-Amz-Expires=900`;
}

let generation = 0;
function mint() {
    post.mockImplementation(async (_p: string, opts: any) => {
        generation += 1;
        const n = generation;
        return {
            expiresIn: 60,
            files: opts.body.keys.map((k: any) => ({
                key: k.key,
                success: true,
                downloadUrl: `https://s3.example${k.key}?gen=${n}`,
            })),
        };
    });
}

const file = {
    filename: "t.parquet",
    key: "/t.parquet",
    isDirectory: false,
    assetId: "a1",
    databaseId: "db1",
};
const props = (extra: any = {}): any => ({
    assetId: "a1",
    databaseId: "db1",
    viewerMode: "wide",
    onViewerModeChange: () => undefined,
    ...extra,
});

const gridRows = (): Record<string, string>[] =>
    JSON.parse(screen.getByTestId("rows").textContent as string);

beforeEach(() => {
    jest.spyOn(console, "log").mockImplementation(() => undefined);
    jest.spyOn(console, "error").mockImplementation(() => undefined);
    post.mockReset();
    download.mockReset();
    clearPresignedUrlCache();
    generation = 0;
    mint();
});
afterEach(() => jest.restoreAllMocks());

describe("ParquetTableViewerComponent", () => {
    it("reads a Snappy file and keeps an int64 above 2^53 as a BigInt", async () => {
        serveFixture();
        render(
            <ParquetTableViewerComponent {...props({ datasetMode: true, datasetFiles: [file] })} />
        );
        await waitFor(() => expect(screen.getByTestId("rows")).toBeInTheDocument());
        await waitFor(() => expect(gridRows()).toHaveLength(2));
        expect(gridRows().map((r) => r.ts)).toEqual(["1730000000123456789", "1730000000223456789"]);
        expect(gridRows()[0].label).toBe("a");
        expect(gridRows()[1].speed).toBe("2.5");
    });

    it("a hyparquet AsyncBuffer read continues after its first URL expires", async () => {
        // The first URL answers the footer reads, then is refused; the re-minted one carries on.
        let calls = 0;
        const inner = serveFixture().fn;
        (global as any).fetch = jest.fn(async (url: string, init: any) => {
            calls += 1;
            if (url.includes("gen=1") && calls > 2) {
                return { ok: false, status: 403, headers: { get: () => null } } as any;
            }
            return inner(url, init);
        });
        render(
            <ParquetTableViewerComponent {...props({ datasetMode: true, datasetFiles: [file] })} />
        );
        await waitFor(() => expect(gridRows()).toHaveLength(2));
        expect(post).toHaveBeenCalledTimes(2);
    });

    it("aborts a row-window read when the window changes", async () => {
        const { fn } = serveFixture();
        render(
            <ParquetTableViewerComponent {...props({ datasetMode: true, datasetFiles: [file] })} />
        );
        await waitFor(() => expect(gridRows()).toHaveLength(2));
        const signals = fn.mock.calls.map((c: any) => c[1].signal as AbortSignal);
        const base = signals[0];
        // The window's reads carry a signal of their own, not the file's.
        const windowSignals = Array.from(new Set(signals.filter((sg) => sg !== base)));
        expect(windowSignals.length).toBeGreaterThan(0);
        expect(windowSignals.every((sg) => !sg.aborted)).toBe(true);
        screen.getByLabelText("speed").click();
        await waitFor(() => expect(Object.keys(gridRows()[0])).not.toContain("speed"));
        expect(windowSignals.every((sg) => sg.aborted)).toBe(true);
        expect(base.aborted).toBe(false);
    });

    it("refuses a file above the file cap without reading it", async () => {
        const fn = jest.fn(async () => ({
            ok: true,
            status: 206,
            headers: { get: () => `bytes 0-0/${MAX_FILE_BYTES + 1}` },
            arrayBuffer: async () => new ArrayBuffer(1),
        }));
        (global as any).fetch = fn;
        render(
            <ParquetTableViewerComponent {...props({ datasetMode: true, datasetFiles: [file] })} />
        );
        const alert = await screen.findByRole("alert");
        expect(alert.textContent).toContain(FILE_TOO_LARGE_MESSAGE);
        expect(alert.textContent).not.toContain("Failed to read the Parquet file");
        expect(fn).toHaveBeenCalledTimes(1);
    });

    it("projects the chosen columns", async () => {
        serveFixture();
        render(
            <ParquetTableViewerComponent {...props({ datasetMode: true, datasetFiles: [file] })} />
        );
        await waitFor(() => expect(gridRows()).toHaveLength(2));
        screen.getByLabelText("speed").click();
        screen.getByLabelText("label").click();
        await waitFor(() => expect(Object.keys(gridRows()[0])).toEqual(["ts"]));
        expect(screen.getAllByTestId("column").map((c) => c.textContent)).toEqual(["ts"]);
    });

    it("visualize mode signs through getPresignedFileUrl", async () => {
        download.mockResolvedValueOnce([true, signed("/t.parquet", 1)]);
        download.mockResolvedValueOnce([true, signed("/t.parquet", 2)]);
        const { fn, urls } = serveFixture(["gen=1"]);
        render(<ParquetTableViewerComponent {...props({ assetKey: "/t.parquet" })} />);
        await waitFor(() => expect(gridRows()).toHaveLength(2));
        expect(download).toHaveBeenCalledTimes(2);
        expect(urls[0]).toContain("gen=1");
        expect(urls[urls.length - 1]).toContain("gen=2");
        expect(fn).toHaveBeenCalled();
    });

    it("visualize mode sends the key the host gave", async () => {
        download.mockResolvedValue([true, signed("/x.parquet", 1)]);
        serveFixture();
        render(<ParquetTableViewerComponent {...props({ assetKey: "//x.parquet" })} />);
        await waitFor(() => expect(download).toHaveBeenCalled());
        expect(download.mock.calls[0][0].key).toBe("//x.parquet");
    });

    it("visualize mode shows the API's refusal", async () => {
        download.mockResolvedValue(QUARANTINE_REFUSED_DOWNLOAD);
        serveFixture();
        render(<ParquetTableViewerComponent {...props({ assetKey: "/t.parquet" })} />);
        const alert = await screen.findByRole("alert");
        expect(alert.textContent).toContain(QUARANTINE_REFUSAL_MESSAGE);
        expect(alert.textContent).not.toContain("Failed to read the Parquet file");
    });

    it("dataset mode shows a refused mint as the API answered", async () => {
        post.mockRejectedValue({
            status: QUARANTINE_REFUSAL_STATUS,
            body: QUARANTINE_REFUSAL_BODY,
        });
        serveFixture();
        render(
            <ParquetTableViewerComponent {...props({ datasetMode: true, datasetFiles: [file] })} />
        );
        const alert = await screen.findByRole("alert");
        expect(alert.textContent).toContain(QUARANTINE_REFUSAL_MESSAGE);
    });
});
