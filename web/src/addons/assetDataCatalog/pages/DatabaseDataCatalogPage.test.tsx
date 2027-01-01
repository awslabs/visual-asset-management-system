/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import createWrapper from "@cloudscape-design/components/test-utils/dom";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { useAllowedRoutes } from "../../../features/orchestration/permissions/useAllowedRoutes";
import { getDatabaseDataCatalogSchema } from "../api/assetDataCatalogAPIService";
import { useAssetNames } from "../useAssetNames";
import { useIncludedAssets } from "../useIncludedAssets";
import DatabaseDataCatalogPage from "./DatabaseDataCatalogPage";

jest.mock("../api/assetDataCatalogAPIService", () => ({
    getDatabaseDataCatalogSchema: jest.fn(),
}));
jest.mock("../../../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: jest.fn(),
}));

jest.mock("../../../services/APIService", () => ({
    ...jest.requireActual("../../../services/APIService"),
    fetchDatabase: jest.fn(() =>
        Promise.resolve({ databaseId: "db1", allowedAssetCapabilities: ["dataCatalogued"] })
    ),
}));
jest.mock("../useIncludedAssets", () => ({ useIncludedAssets: jest.fn() }));
jest.mock("../useAssetNames", () => ({ useAssetNames: jest.fn() }));
const mockIncluded = useIncludedAssets as jest.Mock;
const mockNames = useAssetNames as jest.Mock;
const mockSchema = getDatabaseDataCatalogSchema as jest.Mock;
const mockRoutes = useAllowedRoutes as jest.Mock;
// eslint-disable-next-line @typescript-eslint/no-var-requires
const mockFetchDatabase = require("../../../services/APIService").fetchDatabase as jest.Mock;

const renderPage = () =>
    render(
        <MemoryRouter initialEntries={["/databases/db1/data-catalog"]}>
            <Routes>
                <Route
                    path="/databases/:databaseId/data-catalog"
                    element={<DatabaseDataCatalogPage />}
                />
            </Routes>
        </MemoryRouter>
    );

const settle = () =>
    act(async () => {
        await Promise.resolve();
    });

beforeEach(() => {
    jest.clearAllMocks();
    jest.spyOn(console, "log").mockImplementation(() => undefined);
    mockRoutes.mockReturnValue({ loading: false, failed: false, can: () => true });
    mockSchema.mockResolvedValue([
        true,
        {
            databaseId: "db1",
            tables: [{ table: "file_index", columns: [{ name: "a", type: "string" }] }],
            catalogedAssetCount: 4,
        },
    ]);
    mockIncluded.mockReturnValue({
        phase: "idle",
        assets: [],
        formatsMissing: false,
        load: jest.fn(),
        cancel: jest.fn(),
    });
    mockNames.mockReturnValue({ names: {}, request: jest.fn() });
});

const DENIED = "You do not have permission to query this database.";

test("reads A5 once and shows the cataloged count and file_index", async () => {
    renderPage();
    await settle();
    expect(mockSchema).toHaveBeenCalledTimes(1);
    expect(screen.getByText(/4 assets in this database/)).toBeTruthy();
    expect(screen.getAllByText("file_index").length).toBeGreaterThan(0);
});

test("a role without the schema route gets the no-access panel and no call", async () => {
    mockRoutes.mockReturnValue({ loading: false, failed: false, can: () => false });
    renderPage();
    await settle();
    expect(screen.getByTestId("data-catalog-no-access").textContent).toContain(DENIED);
    expect(mockSchema).not.toHaveBeenCalled();
});

test("nothing is read while the listing loads", async () => {
    mockRoutes.mockReturnValue({ loading: true, failed: false, can: () => false });
    renderPage();
    await settle();
    expect(mockSchema).not.toHaveBeenCalled();
    expect(screen.queryByTestId("data-catalog-no-access")).toBeNull();
});

test("a listing that cannot be read loads the page and lets the API answer", async () => {
    mockRoutes.mockReturnValue({ loading: false, failed: true, can: () => false });
    renderPage();
    await settle();
    expect(mockSchema).toHaveBeenCalledTimes(1);
});

test("opens with the page shell and sets the title", async () => {
    const { container } = renderPage();
    await settle();
    expect(container.querySelector("h1")).toBeTruthy();
    expect(document.title).toBe("VAMS - db1 - Data Catalog");
});

test("a 403 shows the permission sentence", async () => {
    mockSchema.mockResolvedValue([false, { status: 403, message: "Forbidden", blocked: false }]);
    renderPage();
    await settle();
    expect(screen.getByText(DENIED)).toBeTruthy();
});

test("a WAF block shows the block message, not the permission sentence", async () => {
    const message = "Request blocked by the deployment's AWS WAF web ACL (request ID r-1)";
    mockSchema.mockResolvedValue([
        false,
        { status: 403, blocked: true, requestId: "r-1", message },
    ]);
    renderPage();
    await settle();
    expect(screen.getByText(message)).toBeTruthy();
    expect(screen.queryByText(DENIED)).toBeNull();
});

test("an unanswered read offers Retry", async () => {
    mockSchema.mockResolvedValue([
        false,
        { message: "No reply", blocked: false, unanswered: true },
    ]);
    renderPage();
    await settle();
    expect(screen.getByRole("button", { name: "Retry" })).toBeTruthy();
});

test("shows the breadcrumb, the title and what the page searches", async () => {
    renderPage();
    await settle();
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Data Catalog");
    const crumbs = screen.getAllByRole("navigation")[0];
    expect(crumbs).toHaveTextContent("Databases");
    expect(crumbs).toHaveTextContent("db1");
    expect(crumbs).toHaveTextContent("Data Catalog");
    expect(screen.getByText(/Search the files of every asset in this database/)).toBeTruthy();
});

test("the database crumb links to the assets page only when the role may open it", async () => {
    renderPage();
    await settle();
    expect(screen.getByRole("link", { name: "db1" }).getAttribute("href")).toBe(
        "#/databases/db1/assets/"
    );
});

test("the database crumb is plain text for a role that may not open the assets page", async () => {
    mockRoutes.mockReturnValue({
        loading: false,
        failed: false,
        can: (_method: string, path: string) => path.includes("data-catalog"),
    });
    renderPage();
    await settle();
    expect(screen.queryByRole("link", { name: "db1" })).toBeNull();
});

// ---------------------------------------------------------------------------------------------
// Views: Overview, Tables, Query
// ---------------------------------------------------------------------------------------------

const ASSETS = [
    {
        assetId: "a1",
        fileCount: 12,
        tableFileCount: 3,
        tableFormats: ["parquet"],
        lastCataloged: "2026-12-01T10:00:00Z",
    },
    { assetId: "a2", fileCount: 4, tableFileCount: 0, tableFormats: [] },
];

test("Overview says how many counted assets have indexed files and how many have none", async () => {
    mockIncluded.mockReturnValue({
        phase: "ready",
        assets: ASSETS,
        formatsMissing: false,
        tableFilesPartial: false,
        load: jest.fn(),
        cancel: jest.fn(),
    });
    renderPage();
    await settle();
    fireEvent.click(screen.getByRole("button", { name: "Overview" }));
    expect(screen.getByTestId("data-catalog-listed")).toHaveTextContent(
        "4 assets have a Data Catalog that you may read; 2 of them have indexed files (listed below); the other 2 have no indexed files yet (still building, or no data files the catalog can read)."
    );
});

test("Overview says when the data table counts stopped at the row limit", async () => {
    mockIncluded.mockReturnValue({
        phase: "ready",
        assets: ASSETS,
        formatsMissing: false,
        tableFilesPartial: true,
        load: jest.fn(),
        cancel: jest.fn(),
    });
    renderPage();
    await settle();
    fireEvent.click(screen.getByRole("button", { name: "Overview" }));
    expect(screen.getByTestId("data-catalog-table-files-partial")).toHaveTextContent("lower bound");
});

const pickView = (name: string) => {
    fireEvent.click(screen.getByRole("button", { name }));
};

beforeEach(() => {
    mockIncluded.mockReturnValue({
        phase: "idle",
        assets: [],
        formatsMissing: false,
        load: jest.fn(),
        cancel: jest.fn(),
    });
    mockNames.mockReturnValue({ names: {}, request: jest.fn() });
});

test("opens on Query when assets are cataloged, and on Overview when none are", async () => {
    renderPage();
    await settle();
    expect(screen.getByRole("button", { name: "Query" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: "Run" })).toBeTruthy();
    // The Query view says in one line what a query here searches.
    expect(screen.getByTestId("data-catalog-query-scope").textContent).toMatch(/file index/);
});

test("opens on Overview for a database with no cataloged assets", async () => {
    mockSchema.mockResolvedValue([true, { databaseId: "db1", tables: [], catalogedAssetCount: 0 }]);
    renderPage();
    await settle();
    expect(screen.getByRole("button", { name: "Overview" })).toHaveAttribute(
        "aria-pressed",
        "true"
    );
    expect(screen.getByTestId("data-catalog-search-scope")).toHaveTextContent(
        "This page searches the file index of 0 assets in db1"
    );
});

test("never shows a Query this table button (file_index is the only table)", async () => {
    renderPage();
    await settle();
    pickView("Tables");
    await settle();
    expect(screen.queryByRole("button", { name: "Query this table" })).toBeNull();
    expect(screen.getAllByText("file_index").length).toBeGreaterThan(0);
});

test("says at least, and explains the limit, when the count was cut", async () => {
    mockSchema.mockResolvedValue([
        true,
        {
            databaseId: "db1",
            tables: [],
            catalogedAssetCount: 5000,
            catalogedAssetCountTruncated: true,
        },
    ]);
    renderPage();
    await settle();
    expect(screen.getByTestId("data-catalog-count")).toHaveTextContent(
        "At least 5000 assets in this database have a Data Catalog that you may read."
    );
    pickView("Overview");
    expect(screen.getByTestId("data-catalog-search-scope")).toHaveTextContent("at least 5000");
    expect(screen.getByTestId("data-catalog-cut")).toBeTruthy();
});

test("with logical tables the scope line says one table can be read across assets", async () => {
    mockSchema.mockResolvedValue([
        true,
        {
            databaseId: "db1",
            tables: [
                { table: "file_index", columns: [] },
                { table: "imu", columns: [{ name: "ax", type: "double" }], assetCount: 4 },
            ],
            catalogedAssetCount: 5,
        },
    ]);
    renderPage();
    await settle();
    pickView("Query");
    const scope = screen.getByTestId("data-catalog-query-scope").textContent ?? "";
    expect(scope).toMatch(/one data table across every/);
    expect(scope).not.toMatch(/not the data tables/);
    expect(screen.queryByTestId("data-catalog-tables-truncated")).toBeNull();
});

test("Query this table in the Tables view opens the Query view with that table chosen", async () => {
    mockSchema.mockResolvedValue([
        true,
        {
            databaseId: "db1",
            tables: [
                { table: "file_index", columns: [{ name: "a", type: "string" }] },
                { table: "imu", columns: [{ name: "ax", type: "double" }], assetCount: 4 },
            ],
            catalogedAssetCount: 5,
        },
    ]);
    renderPage();
    await settle();
    pickView("Tables");
    await settle();
    expect(screen.getByRole("button", { name: "Tables" })).toHaveAttribute("aria-pressed", "true");
    // The explorer's sections start closed; open the logical table's to reach its button.
    const tablesView = screen.getByTestId("data-catalog-view-tables");
    fireEvent.click(within(tablesView).getByRole("button", { name: /^imu\b/ }));
    fireEvent.click(within(tablesView).getByRole("button", { name: "Query this table" }));
    await settle();
    expect(screen.getByRole("button", { name: "Query" })).toHaveAttribute("aria-pressed", "true");
    const queryView = screen.getByTestId("data-catalog-view-query");
    expect(queryView).toBeVisible();
    expect(tablesView).not.toBeVisible();
    // The form's first select is Table: the logical table is chosen, not file_index.
    const table = createWrapper(queryView).findAllSelects()[0];
    expect(table.findTrigger().getElement().textContent).toContain("imu");
});

test("a cut table list says more tables may exist", async () => {
    mockSchema.mockResolvedValue([
        true,
        {
            databaseId: "db1",
            tables: [{ table: "imu", columns: [{ name: "ax", type: "double" }], assetCount: 4 }],
            catalogedAssetCount: 5,
            logicalTablesTruncated: true,
        },
    ]);
    renderPage();
    await settle();
    pickView("Tables");
    expect(screen.getByTestId("data-catalog-tables-truncated").textContent).toMatch(
        /More tables may exist/
    );
});

test("the count line links to the explanation of how it is counted", async () => {
    renderPage();
    await settle();
    fireEvent.click(screen.getByRole("link", { name: "How is this counted?" }));
    expect(screen.getByRole("button", { name: "Overview" })).toHaveAttribute(
        "aria-pressed",
        "true"
    );
    expect(screen.getByText("The asset is not archived.")).toBeTruthy();
});

test("Overview loads the list on demand and links each asset to its Data Catalog tab", async () => {
    const load = jest.fn();
    mockIncluded.mockReturnValue({
        phase: "ready",
        assets: ASSETS,
        formatsMissing: false,
        load,
        cancel: jest.fn(),
    });
    mockNames.mockReturnValue({
        names: { a1: { name: "Robot arm" } },
        request: jest.fn(),
    });
    renderPage();
    await settle();
    pickView("Overview");
    const named = screen.getByRole("link", { name: "Robot arm" });
    expect(named.getAttribute("href")).toBe("#/databases/db1/assets/a1?tab=assetDataCatalog");
    // An asset whose name could not be read shows its id as the link text.
    expect(screen.getAllByRole("link", { name: "a2" }).length).toBeGreaterThan(0);
    expect(screen.getByText("3 (parquet)")).toBeTruthy();
    expect(screen.getByText("None")).toBeTruthy();
    fireEvent.click(screen.getByTestId("data-catalog-load-assets"));
    expect(load).toHaveBeenCalledTimes(1);
});

test("a role without the query route cannot load the list", async () => {
    mockRoutes.mockReturnValue({
        loading: false,
        failed: false,
        can: (_m: string, path: string) => !path.endsWith("/queries"),
    });
    renderPage();
    await settle();
    pickView("Overview");
    expect(screen.getByRole("button", { name: "Load assets" })).toHaveAttribute(
        "aria-disabled",
        "true"
    );
});

test("the Query form stays mounted, hidden, while Overview shows", async () => {
    renderPage();
    await settle();
    pickView("Overview");
    expect(screen.getByTestId("data-catalog-view-query")).not.toBeVisible();
    pickView("Query");
    expect(screen.getByTestId("data-catalog-view-query")).toBeVisible();
});

test("the Assets filter asks for the list first, then offers the assets", async () => {
    const load = jest.fn();
    mockIncluded.mockReturnValue({
        phase: "idle",
        assets: [],
        formatsMissing: false,
        load,
        cancel: jest.fn(),
    });
    renderPage();
    await settle();
    fireEvent.click(screen.getByRole("button", { name: "Load the assets to pick from" }));
    expect(load).toHaveBeenCalledTimes(1);
});

test("restoring a recent query that held the Assets filter restores the filter", async () => {
    mockRoutes.mockReturnValue({ loading: false, failed: false, can: () => true, userId: "u1" });
    window.sessionStorage.setItem(
        "vams.assetDataCatalog.queryHistory.u1",
        JSON.stringify([
            {
                queryId: "q0",
                scope: { databaseId: "db1" },
                requestJson: JSON.stringify({
                    table: "file_index",
                    where: { kind: "in", ref: { column: "asset_id" }, literals: ["a1", "a2"] },
                }),
                startedAt: "2026-12-23T10:00:00Z",
            },
        ])
    );
    renderPage();
    await settle();
    expect(screen.getByTestId("data-catalog-asset-filter-summary")).toHaveTextContent(
        "Searching all assets."
    );
    fireEvent.click(screen.getByText("Recent queries (this session)"));
    fireEvent.click(screen.getByRole("menuitem", { name: /file_index/ }));
    await settle();
    expect(screen.getByTestId("data-catalog-asset-filter-summary")).toHaveTextContent(
        "Searching 2 picked assets."
    );
    // The condition went back to the filter, not into the form's conditions.
    expect(screen.queryByDisplayValue("a1")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Clear the pick" }));
    expect(screen.getByTestId("data-catalog-asset-filter-summary")).toHaveTextContent(
        "Searching all assets."
    );
    window.sessionStorage.clear();
});

describe("a database that does not allow Data Catalog", () => {
    test("says so, from the database record the API returned", async () => {
        mockFetchDatabase.mockResolvedValueOnce({
            databaseId: "db1",
            allowedAssetCapabilities: [],
        });
        renderPage();
        expect(await screen.findByTestId("data-catalog-database-not-allowed")).toBeTruthy();
        expect(screen.getByText(/does not allow Data Catalog/)).toBeTruthy();
    });

    test("shows nothing extra when the database allows it or its record cannot be read", async () => {
        mockFetchDatabase.mockResolvedValueOnce(false);
        renderPage();
        await act(async () => {});
        expect(screen.queryByTestId("data-catalog-database-not-allowed")).toBeNull();
    });
});
