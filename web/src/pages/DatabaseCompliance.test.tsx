/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import DatabaseCompliancePage from "./DatabaseCompliance";
import { COMPLIANCE_LISTING_PAGE_SIZE } from "../services/ComplianceService";

jest.mock("react-router-dom", () => ({
    ...jest.requireActual("react-router-dom"),
    useParams: () => ({ databaseId: "db1" }),
}));

jest.mock("../services/ComplianceService", () => ({
    ...jest.requireActual("../services/ComplianceService"),
    fetchDatabaseComplianceOverview: jest.fn(),
    getDatabaseBindings: jest.fn(),
    sweepSchema: jest.fn(),
}));

// The schema-binding control gates on this hook; DatabaseCompliance.binding.test.tsx covers it.
jest.mock("../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: () => ({
        loading: false,
        can: (method: string, path: string) =>
            method === "GET" && path === "/compliance/state/{databaseId}",
    }),
}));

const service = () =>
    // eslint-disable-next-line @typescript-eslint/no-require-imports
    require("../services/ComplianceService");

const overviewPage = (assetName: string, nextToken?: string) => ({
    databaseId: "db1",
    totalAssets: 120,
    summary: {
        compliant: 100,
        non_compliant: 11,
        pending_evaluation: 3,
        quarantined: 2,
        exception: 4,
        unknown: 0,
    },
    assets: [
        {
            databaseId: "db1",
            assetId: `id-${assetName}`,
            assetName,
            complianceState: "compliant",
            schemaName: "std",
        },
        {
            databaseId: "db1",
            assetId: `id-${assetName}-excepted`,
            assetName: `${assetName}-excepted`,
            complianceState: "exception",
            schemaName: "std",
        },
    ],
    nextToken,
});

describe("DatabaseCompliance asset-state paging", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        service().getDatabaseBindings.mockResolvedValue([
            true,
            { databaseId: "db1", databaseSchema: "std", assetOverrides: [], assetOverrideCount: 0 },
        ]);
    });

    it("shows the page against the full total and fetches page two with its token", async () => {
        service().fetchDatabaseComplianceOverview.mockImplementation(
            async (_db: string, paging: any) =>
                paging.startingToken === "tok-2"
                    ? [true, overviewPage("second-page-asset")]
                    : [true, overviewPage("first-page-asset", "tok-2")]
        );

        render(<DatabaseCompliancePage />);
        await screen.findByText("first-page-asset");

        // The summary is the whole database; the table counter is the page against that total.
        expect(screen.getByText("120")).toBeInTheDocument();
        expect(screen.getByText("(2 of 120)")).toBeInTheDocument();
        expect(screen.getByText(/Showing 2 of 120 tracked/)).toBeInTheDocument();
        expect(service().fetchDatabaseComplianceOverview.mock.calls[0]).toEqual([
            "db1",
            { maxItems: COMPLIANCE_LISTING_PAGE_SIZE, startingToken: undefined },
            // No filter set: the service sends none of them.
            {
                state: "",
                schemaName: "",
                schemaSource: "",
                evaluationError: "",
                text: "",
                sort: "",
            },
        ]);

        await userEvent.click(screen.getByRole("button", { name: /Next page of/ }));

        await screen.findByText("second-page-asset");
        expect(screen.queryByText("first-page-asset")).not.toBeInTheDocument();
        expect(service().fetchDatabaseComplianceOverview.mock.calls[1][1]).toEqual({
            maxItems: COMPLIANCE_LISTING_PAGE_SIZE,
            startingToken: "tok-2",
        });
        expect(screen.getByText("Schema: std")).toBeInTheDocument();
    });

    it("shows the exception bucket in the summary and the exception badge in the table", async () => {
        service().fetchDatabaseComplianceOverview.mockResolvedValue([true, overviewPage("asset")]);

        render(<DatabaseCompliancePage />);
        await screen.findByText("asset-excepted");

        // The tile label and the row badge both read "Exception"; the count sits beside the tile.
        expect(screen.getAllByText("Exception")).toHaveLength(2);
        expect(screen.getByText("4")).toBeInTheDocument();
        expect(screen.getAllByText("Compliant")).toHaveLength(2);
    });
});

describe("DatabaseCompliance evaluation errors", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        service().getDatabaseBindings.mockResolvedValue([
            true,
            { databaseId: "db1", databaseSchema: "std", assetOverrides: [], assetOverrideCount: 0 },
        ]);
    });

    it("shows the error overlay tile and flags the rows whose last evaluation errored", async () => {
        const page = overviewPage("asset");
        service().fetchDatabaseComplianceOverview.mockResolvedValue([
            true,
            {
                ...page,
                summary: { ...page.summary, error: 7 },
                assets: [
                    { ...page.assets[0], lastEvaluationStatus: "error" },
                    { ...page.assets[1], lastEvaluationStatus: "completed" },
                ],
            },
        ]);

        render(<DatabaseCompliancePage />);
        await screen.findByText("asset-excepted");

        expect(screen.getByText("Evaluation errors")).toBeInTheDocument();
        expect(screen.getByText("7")).toBeInTheDocument();

        const rowOf = (name: string) => screen.getByText(name).closest("tr") as HTMLElement;
        // The errored asset keeps its state badge and gains the indicator; the other row has none.
        expect(within(rowOf("asset")).getByText("Compliant")).toBeInTheDocument();
        expect(within(rowOf("asset")).getByText("Evaluation error")).toBeInTheDocument();
        expect(within(rowOf("asset-excepted")).queryByText("Evaluation error")).toBeNull();
    });

    it("renders a zero tile when the summary carries no error bucket", async () => {
        service().fetchDatabaseComplianceOverview.mockResolvedValue([true, overviewPage("asset")]);

        render(<DatabaseCompliancePage />);
        await screen.findByText("asset-excepted");

        const tile = screen.getByText("Evaluation errors").parentElement as HTMLElement;
        expect(within(tile).getByText("0")).toBeInTheDocument();
        expect(screen.queryByText("Evaluation error")).not.toBeInTheDocument();
    });

    it("labels the schema column as the bound schema", async () => {
        service().fetchDatabaseComplianceOverview.mockResolvedValue([true, overviewPage("asset")]);

        render(<DatabaseCompliancePage />);
        await screen.findByText("asset-excepted");

        expect(screen.getByRole("columnheader", { name: "Bound schema" })).toBeInTheDocument();
        expect(screen.queryByRole("columnheader", { name: "Schema" })).not.toBeInTheDocument();
    });
});
