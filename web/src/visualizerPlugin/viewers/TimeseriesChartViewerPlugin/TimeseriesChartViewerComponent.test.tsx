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
jest.mock("../../core/presignedFetch", () => ({
    ...jest.requireActual("../../core/presignedFetch"),
    fetchPresignedFile: jest.fn(),
}));
jest.mock("hyparquet", () => {
    const actual = jest.requireActual("hyparquet");
    return { ...actual, parquetReadObjects: jest.fn(actual.parquetReadObjects) };
});
jest.mock("./TimeseriesChart", () => ({
    __esModule: true,
    default: ({ columns, rows }: any) => (
        <div data-testid="chart">
            {JSON.stringify({ columns, rows }, (_k, v) =>
                typeof v === "bigint" ? v.toString() : v
            )}
        </div>
    ),
}));

import { apiClient } from "../../../services/apiClient";
import {
    PRESIGNED_LINK_UNAVAILABLE_MESSAGE,
    PresignedReadError,
    fetchPresignedFile,
} from "../../core/presignedFetch";
import { parquetReadObjects } from "hyparquet";
import { SNAPPY_INT64_PARQUET_BASE64 } from "../ParquetTableViewerPlugin/__fixtures__/snappyInt64.parquet.base64";
import {
    FILE_TOO_LARGE_MESSAGE,
    MAX_FILE_BYTES,
} from "../ParquetTableViewerPlugin/rangeReadBuffer";
import TimeseriesChartViewerComponent, {
    MAX_CSV_BYTES,
    MAX_CSV_ROWS,
    csvBytesNotice,
    parseCsv,
    readBoundedText,
} from "./TimeseriesChartViewerComponent";

const post = apiClient.post as jest.Mock;
const fetchFile = fetchPresignedFile as jest.Mock;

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

const csvFile = {
    filename: "d.csv",
    key: "/d.csv",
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
const textResponse = (text: string) => ({ ok: true, status: 200, text: async () => text } as any);

beforeEach(() => {
    jest.spyOn(console, "log").mockImplementation(() => undefined);
    jest.spyOn(console, "error").mockImplementation(() => undefined);
    post.mockReset();
    fetchFile.mockReset();
    generation = 0;
    mint();
});
afterEach(() => jest.restoreAllMocks());

describe("TimeseriesChartViewerComponent", () => {
    it("visualize mode reads a .csv through fetchPresignedFile", async () => {
        fetchFile.mockResolvedValue(textResponse("t,v\n1,2.5\n2,3.5\n"));
        const fetchSpy = jest.fn();
        (global as any).fetch = fetchSpy;
        render(
            <TimeseriesChartViewerComponent
                {...props({ assetKey: "/d.csv", versionId: "v1", assetVersionId: "av1" })}
            />
        );
        const chart = await screen.findByTestId("chart");
        expect(fetchFile).toHaveBeenCalledTimes(1);
        expect(fetchFile.mock.calls[0][0]).toMatchObject({
            databaseId: "db1",
            assetId: "a1",
            key: "/d.csv",
            versionId: "v1",
        });
        expect(fetchSpy).not.toHaveBeenCalled();
        const parsed = JSON.parse(chart.textContent as string);
        expect(parsed.columns.map((c: any) => c.name)).toEqual(["t", "v"]);
        expect(parsed.rows).toEqual([
            ["1", "2.5"],
            ["2", "3.5"],
        ]);
    });

    it("visualize mode shows a refused read as the presigned-read wording", async () => {
        fetchFile.mockRejectedValue(
            new PresignedReadError(PRESIGNED_LINK_UNAVAILABLE_MESSAGE, 403)
        );
        render(<TimeseriesChartViewerComponent {...props({ assetKey: "/d.csv" })} />);
        const alert = await screen.findByRole("alert");
        expect(alert.textContent).toContain(PRESIGNED_LINK_UNAVAILABLE_MESSAGE);
        expect(screen.queryByText(/Failed to load chart data/)).toBeNull();
    });

    it("dataset mode re-mints once on a non-OK .csv read", async () => {
        const f = jest.fn(async (url: string) =>
            url.includes("gen=1")
                ? ({ ok: false, status: 403 } as any)
                : textResponse("t,v\n1,2\n2,3\n")
        );
        (global as any).fetch = f;
        render(
            <TimeseriesChartViewerComponent
                {...props({ datasetMode: true, datasetFiles: [csvFile] })}
            />
        );
        await screen.findByTestId("chart");
        expect(post).toHaveBeenCalledTimes(2);
        expect(f.mock.calls[0][0]).toContain("gen=1");
        expect(f.mock.calls[1][0]).toContain("gen=2");
    });

    it("dataset mode shows PRESIGNED_LINK_UNAVAILABLE_MESSAGE when the re-minted link fails too", async () => {
        (global as any).fetch = jest.fn(async () => ({ ok: false, status: 403 } as any));
        render(
            <TimeseriesChartViewerComponent
                {...props({ datasetMode: true, datasetFiles: [csvFile] })}
            />
        );
        const alert = await screen.findByRole("alert");
        await waitFor(() =>
            expect(alert.textContent).toContain(PRESIGNED_LINK_UNAVAILABLE_MESSAGE)
        );
        expect(post).toHaveBeenCalledTimes(2);
    });
});

const MIB = 1024 * 1024;
const readObjects = parquetReadObjects as jest.Mock;
const BYTES = Uint8Array.from(Buffer.from(SNAPPY_INT64_PARQUET_BASE64, "base64"));
const parquetFile = { ...csvFile, filename: "t.parquet", key: "/t.parquet" };

function serveFixture(totalOverride?: number) {
    const fn = jest.fn(async (_url: string, init: any) => {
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
                        ? `bytes ${start}-${start + slice.byteLength - 1}/${
                              totalOverride ?? BYTES.byteLength
                          }`
                        : null,
            },
            arrayBuffer: async () =>
                slice.buffer.slice(slice.byteOffset, slice.byteOffset + slice.byteLength),
        } as any;
    });
    (global as any).fetch = fn;
    return fn;
}

describe("TimeseriesChartViewerComponent read bounds", () => {
    it("reads only the two columns the chart draws from a Parquet file", async () => {
        serveFixture();
        readObjects.mockClear();
        render(
            <TimeseriesChartViewerComponent
                {...props({ datasetMode: true, datasetFiles: [parquetFile] })}
            />
        );
        const chart = await screen.findByTestId("chart");
        expect(readObjects).toHaveBeenCalledTimes(1);
        expect(readObjects.mock.calls[0][0].columns).toEqual(["ts", "speed"]);
        const parsed = JSON.parse(chart.textContent as string);
        expect(parsed.columns.map((c: any) => c.name)).toEqual(["ts", "speed"]);
        expect(parsed.rows[0]).toHaveLength(2);
    });

    it("refuses a Parquet file above the file cap without reading it", async () => {
        const fn = serveFixture(MAX_FILE_BYTES + 1);
        render(
            <TimeseriesChartViewerComponent
                {...props({ datasetMode: true, datasetFiles: [parquetFile] })}
            />
        );
        const alert = await screen.findByRole("alert");
        expect(alert.textContent).toContain(FILE_TOO_LARGE_MESSAGE);
        expect(fn).toHaveBeenCalledTimes(1);
    });

    it("stops downloading a CSV at the byte cap and says so", async () => {
        const head = new TextEncoder().encode("t,v\n1,2\n2,3\n");
        const chunks = [head, new Uint8Array(40 * MIB), new Uint8Array(40 * MIB)];
        let read = 0;
        const cancel = jest.fn(async () => undefined);
        fetchFile.mockResolvedValue({
            ok: true,
            status: 200,
            body: {
                getReader: () => ({
                    read: async () =>
                        read < chunks.length
                            ? { done: false, value: chunks[read++] }
                            : { done: true, value: undefined },
                    cancel,
                }),
            },
        } as any);
        render(<TimeseriesChartViewerComponent {...props({ assetKey: "/d.csv" })} />);
        const chart = await screen.findByTestId("chart");
        expect(cancel).toHaveBeenCalledTimes(1);
        expect(read).toBe(2);
        expect(screen.getByRole("status").textContent).toBe(csvBytesNotice());
        expect(JSON.parse(chart.textContent as string).rows).toEqual([
            ["1", "2"],
            ["2", "3"],
        ]);
    });

    it("readBoundedText returns a body under the cap whole", async () => {
        const response = { text: async () => "a,b\n1,2\n" } as any;
        expect(await readBoundedText(response, 100)).toEqual({
            text: "a,b\n1,2\n",
            truncated: false,
        });
        const cut = await readBoundedText(response, 6);
        expect(cut).toEqual({ text: "a,b\n", truncated: true });
        expect(MAX_CSV_BYTES).toBe(32 * MIB);
    });

    it("keeps at most MAX_CSV_ROWS rows of a CSV", () => {
        const lines = ["t,v"];
        for (let i = 0; i < MAX_CSV_ROWS + 50; i++) lines.push(`${i},${i}`);
        const parsed = parseCsv(lines.join("\n"));
        expect(parsed.rows).toHaveLength(MAX_CSV_ROWS);
        expect(parsed.notice).toContain("first 200,000 rows");
        expect(parseCsv("t,v\n1,2\n").notice).toBeUndefined();
    });
});
