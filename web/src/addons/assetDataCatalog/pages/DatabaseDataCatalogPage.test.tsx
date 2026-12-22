/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { act, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { useAllowedRoutes } from "../../../features/orchestration/permissions/useAllowedRoutes";
import { getDatabaseDataCatalogSchema } from "../api/assetDataCatalogAPIService";
import DatabaseDataCatalogPage from "./DatabaseDataCatalogPage";

jest.mock("../api/assetDataCatalogAPIService", () => ({
    getDatabaseDataCatalogSchema: jest.fn(),
}));
jest.mock("../../../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: jest.fn(),
}));

const mockSchema = getDatabaseDataCatalogSchema as jest.Mock;
const mockRoutes = useAllowedRoutes as jest.Mock;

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
