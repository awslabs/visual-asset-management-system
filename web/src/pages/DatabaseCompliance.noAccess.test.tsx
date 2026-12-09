/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * A role with web routes for /databases and no compliance API routes (for example the 2.6.7
 * database-readonly and database-user templates) opening the compliance overview by URL sees the
 * no-access panel, and the page makes no compliance call. The decision is the API's route listing
 * (useAllowedRoutes); nothing is derived from the role in the browser.
 */

import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import DatabaseCompliancePage from "./DatabaseCompliance";

jest.mock("react-router-dom", () => ({
    ...jest.requireActual("react-router-dom"),
    useParams: () => ({ databaseId: "db1" }),
}));

jest.mock("../services/ComplianceService", () => ({
    ...jest.requireActual("../services/ComplianceService"),
    fetchDatabaseComplianceOverview: jest.fn(),
    getDatabaseBindings: jest.fn(),
}));

let mockRoutes: { loading: boolean; failed?: boolean; allowed: string[] } = {
    loading: false,
    allowed: [],
};
jest.mock("../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: () => ({
        loading: mockRoutes.loading,
        failed: mockRoutes.failed,
        can: (method: string, path: string) =>
            !mockRoutes.loading && mockRoutes.allowed.includes(`${method} ${path}`),
    }),
}));

const service = () =>
    // eslint-disable-next-line @typescript-eslint/no-require-imports
    require("../services/ComplianceService");

const NO_ACCESS = /You do not have access to the compliance overview/;

beforeEach(() => {
    jest.clearAllMocks();
    window.history.replaceState(null, "", "/#/databases/db1/compliance");
    service().fetchDatabaseComplianceOverview.mockResolvedValue([
        true,
        {
            databaseId: "db1",
            totalAssets: 0,
            summary: {},
            assets: [],
        },
    ]);
    service().getDatabaseBindings.mockResolvedValue([
        true,
        { databaseId: "db1", databaseSchema: null, assetOverrides: [], assetOverrideCount: 0 },
    ]);
});

describe("DatabaseCompliance without the compliance API routes", () => {
    it("shows the no-access panel and calls no compliance route", async () => {
        mockRoutes = { loading: false, allowed: [] };
        render(<DatabaseCompliancePage />);
        expect(await screen.findByText(NO_ACCESS)).toBeInTheDocument();
        expect(service().fetchDatabaseComplianceOverview).not.toHaveBeenCalled();
        expect(service().getDatabaseBindings).not.toHaveBeenCalled();
    });

    it("renders the panel as a Cloudscape info alert with no utility classes", async () => {
        mockRoutes = { loading: false, allowed: [] };
        render(<DatabaseCompliancePage />);
        const panel = await screen.findByTestId("compliance-no-access");
        expect(panel).toHaveTextContent(NO_ACCESS);
        expect(panel.outerHTML).not.toMatch(
            /bg-surface-container|border-border-default|text-text-primary/
        );
    });

    it("reads nothing while the route listing loads", () => {
        mockRoutes = { loading: true, allowed: [] };
        render(<DatabaseCompliancePage />);
        expect(screen.queryByText(NO_ACCESS)).not.toBeInTheDocument();
        expect(service().fetchDatabaseComplianceOverview).not.toHaveBeenCalled();
    });

    it("loads the overview for a role the route listing allows", async () => {
        mockRoutes = { loading: false, allowed: ["GET /compliance/state/{databaseId}"] };
        render(<DatabaseCompliancePage />);
        await waitFor(() => expect(service().fetchDatabaseComplianceOverview).toHaveBeenCalled());
        expect(screen.queryByText(NO_ACCESS)).not.toBeInTheDocument();
    });

    it("leaves the decision to the API when the route listing cannot be fetched", async () => {
        mockRoutes = { loading: false, failed: true, allowed: [] };
        render(<DatabaseCompliancePage />);
        await waitFor(() => expect(service().fetchDatabaseComplianceOverview).toHaveBeenCalled());
        expect(screen.queryByText(NO_ACCESS)).not.toBeInTheDocument();
    });
});
