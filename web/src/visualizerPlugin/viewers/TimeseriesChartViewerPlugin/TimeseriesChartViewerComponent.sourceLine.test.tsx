/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/** The line above the chart says what it reads, and links to the catalog only for a catalogued asset. */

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
    fetchPresignedFile: jest.fn(() => new Promise(() => undefined)),
    getPresignedFileUrl: jest.fn(() => new Promise(() => undefined)),
}));
jest.mock("../../core/useDatasetUrls", () => ({
    ...jest.requireActual("../../core/useDatasetUrls"),
    useDatasetUrls: () => ({
        getUrl: () => new Promise(() => undefined),
        status: () => ({ state: "pending" }),
    }),
}));
jest.mock("./TimeseriesChart", () => ({ __esModule: true, default: () => <div /> }));
jest.mock("../../../addons/assetDataCatalog/dataCatalogStatusCache", () => ({
    isDataCatalogTabVisible: jest.fn(),
}));

import { isDataCatalogTabVisible } from "../../../addons/assetDataCatalog/dataCatalogStatusCache";
import TimeseriesChartViewerComponent, {
    QUERY_IN_CATALOG_LABEL,
    SOURCE_LINE_DATASET,
    SOURCE_LINE_FILE,
} from "./TimeseriesChartViewerComponent";

const visible = isDataCatalogTabVisible as jest.Mock;
const props = {
    databaseId: "db1",
    assetId: "a1",
    assetKey: "folder/readings.csv",
} as any;

beforeEach(() => jest.clearAllMocks());

test("names the file and says the catalog is not used", async () => {
    visible.mockResolvedValue(false);
    render(<TimeseriesChartViewerComponent {...props} />);
    expect(screen.getByTestId("chart-source-line")).toHaveTextContent(
        SOURCE_LINE_FILE("readings.csv")
    );
    expect(screen.queryByText(QUERY_IN_CATALOG_LABEL)).toBeNull();
});

test("links to the asset's Data Catalog tab when the asset is catalogued", async () => {
    visible.mockResolvedValue(true);
    render(<TimeseriesChartViewerComponent {...props} />);
    const link = await screen.findByText(QUERY_IN_CATALOG_LABEL);
    expect(link.getAttribute("href")).toBe("#/databases/db1/assets/a1?tab=assetDataCatalog");
    expect(visible).toHaveBeenCalledWith({ databaseId: "db1", assetId: "a1" });
});

test("offers no link when the predicate fails", async () => {
    visible.mockRejectedValue(new Error("boom"));
    render(<TimeseriesChartViewerComponent {...props} />);
    await waitFor(() => expect(visible).toHaveBeenCalled());
    expect(screen.queryByText(QUERY_IN_CATALOG_LABEL)).toBeNull();
});

test("dataset mode says the files come from a Data Catalog query and asks nothing of the catalog", () => {
    render(
        <TimeseriesChartViewerComponent
            {...({
                datasetMode: true,
                datasetFiles: [
                    {
                        filename: "a.csv",
                        key: "a.csv",
                        isDirectory: false,
                        assetId: "a1",
                        databaseId: "db1",
                    },
                ],
            } as any)}
        />
    );
    expect(screen.getByTestId("chart-source-line")).toHaveTextContent(SOURCE_LINE_DATASET);
    expect(visible).not.toHaveBeenCalled();
});
