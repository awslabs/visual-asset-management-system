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
jest.mock("./TimeseriesChart", () => ({
    __esModule: true,
    default: ({ columns, rows }: any) => (
        <div data-testid="chart">{JSON.stringify({ columns, rows })}</div>
    ),
}));

import { apiClient } from "../../../services/apiClient";
import {
    PRESIGNED_LINK_UNAVAILABLE_MESSAGE,
    PresignedReadError,
    fetchPresignedFile,
} from "../../core/presignedFetch";
import TimeseriesChartViewerComponent from "./TimeseriesChartViewerComponent";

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
