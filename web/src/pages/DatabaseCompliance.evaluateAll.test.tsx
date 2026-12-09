/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * "Evaluate All Assets" on the database compliance overview evaluates this database's tracked
 * assets through POST /compliance/evaluate/{databaseId}; it no longer runs the schema-wide sweep,
 * which also evaluated other databases bound to the same schema and skipped this database's asset
 * overrides.
 */

import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import DatabaseCompliancePage, { evaluateAllMessage } from "./DatabaseCompliance";
import Synonyms from "../synonyms";

jest.mock("react-router-dom", () => ({
    ...jest.requireActual("react-router-dom"),
    useParams: () => ({ databaseId: "db1" }),
}));

jest.mock("../services/ComplianceService", () => ({
    ...jest.requireActual("../services/ComplianceService"),
    fetchDatabaseComplianceOverview: jest.fn(),
    getDatabaseBindings: jest.fn(),
    fetchComplianceSchemas: jest.fn(),
    sweepSchema: jest.fn(),
    evaluateDatabaseCompliance: jest.fn(),
}));

jest.mock("../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: () => ({ loading: false, can: () => true }),
}));

const service = () =>
    // eslint-disable-next-line @typescript-eslint/no-require-imports
    require("../services/ComplianceService");

const overview = (databaseSchema: string | null) => {
    service().getDatabaseBindings.mockResolvedValue([
        true,
        { databaseId: "db1", databaseSchema, assetOverrides: [], assetOverrideCount: 1 },
    ]);
    service().fetchDatabaseComplianceOverview.mockResolvedValue([
        true,
        {
            databaseId: "db1",
            totalAssets: 1,
            summary: { compliant: 1 },
            assets: [
                {
                    databaseId: "db1",
                    assetId: "a1",
                    assetName: "override-asset",
                    complianceState: "compliant",
                    schemaName: "strict",
                    schemaSource: "asset",
                },
            ],
        },
    ]);
};

describe("DatabaseCompliance Evaluate All", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        service().fetchComplianceSchemas.mockResolvedValue([true, []]);
    });

    it("evaluates this database's assets, not the schema-wide sweep", async () => {
        overview("std");
        service().evaluateDatabaseCompliance.mockResolvedValue([
            true,
            {
                message: "Evaluation triggered for 1 assets",
                databaseId: "db1",
                assetsTriggered: [{ databaseId: "db1", assetId: "a1", schemaName: "strict" }],
                assetsRemaining: 0,
            },
        ]);
        render(<DatabaseCompliancePage />);
        await screen.findByText("override-asset");
        await userEvent.click(screen.getByRole("button", { name: /Evaluate All/ }));
        await waitFor(() =>
            expect(service().evaluateDatabaseCompliance).toHaveBeenCalledWith("db1", undefined)
        );
        expect(service().sweepSchema).not.toHaveBeenCalled();
        expect(await screen.findByText(/Evaluation triggered for 1 assets/)).toBeInTheDocument();
    });

    it("continues an evaluation that left assets with the token it returned", async () => {
        overview("std");
        const page = (token?: string, remaining = 0) => [
            true,
            {
                message: "Evaluation triggered for 200 assets",
                databaseId: "db1",
                assetsTriggered: [],
                assetsRemaining: remaining,
                ...(token ? { NextToken: token } : {}),
            },
        ];
        service()
            .evaluateDatabaseCompliance.mockResolvedValueOnce(page("tok-2", 113))
            .mockResolvedValueOnce(page())
            .mockResolvedValueOnce(page());
        render(<DatabaseCompliancePage />);
        await screen.findByText("override-asset");
        const evaluateAll = () => screen.getByRole("button", { name: /Evaluate All/ });
        await userEvent.click(evaluateAll());
        expect(await screen.findByText(/at least 113 not reached yet/)).toBeInTheDocument();
        await waitFor(() => expect(evaluateAll()).toBeEnabled());
        await userEvent.click(evaluateAll());
        await waitFor(() => expect(service().evaluateDatabaseCompliance).toHaveBeenCalledTimes(2));
        await waitFor(() => expect(evaluateAll()).toBeEnabled());
        await userEvent.click(evaluateAll());
        await waitFor(() => expect(service().evaluateDatabaseCompliance).toHaveBeenCalledTimes(3));
        // The second call continues the first; the finished evaluation leaves no token for the third.
        expect(
            service().evaluateDatabaseCompliance.mock.calls.map((call: any[]) => call[1])
        ).toEqual([undefined, "tok-2", undefined]);
    });

    it("starts a new evaluation after a call with the token is refused", async () => {
        overview("std");
        service()
            .evaluateDatabaseCompliance.mockResolvedValueOnce([
                true,
                {
                    message: "Evaluation triggered for 200 assets",
                    databaseId: "db1",
                    assetsTriggered: [],
                    assetsRemaining: 113,
                    NextToken: "tok-2",
                },
            ])
            .mockResolvedValueOnce([false, "Invalid pagination token"])
            .mockResolvedValueOnce([
                true,
                {
                    message: "Evaluation triggered for 1 assets",
                    databaseId: "db1",
                    assetsTriggered: [],
                    assetsRemaining: 0,
                },
            ]);
        render(<DatabaseCompliancePage />);
        await screen.findByText("override-asset");
        const evaluateAll = () => screen.getByRole("button", { name: /Evaluate All/ });
        await userEvent.click(evaluateAll());
        expect(await screen.findByText(/at least 113 not reached yet/)).toBeInTheDocument();
        await waitFor(() => expect(evaluateAll()).toBeEnabled());
        await userEvent.click(evaluateAll());
        expect(await screen.findByText(/Invalid pagination token/)).toBeInTheDocument();
        await waitFor(() => expect(evaluateAll()).toBeEnabled());
        await userEvent.click(evaluateAll());
        await waitFor(() => expect(service().evaluateDatabaseCompliance).toHaveBeenCalledTimes(3));
        // The refused token is not sent again: the third call starts a new evaluation.
        expect(
            service().evaluateDatabaseCompliance.mock.calls.map((call: any[]) => call[1])
        ).toEqual([undefined, "tok-2", undefined]);
    });

    it("goes on with the token after a call that failed for another reason", async () => {
        overview("std");
        service()
            .evaluateDatabaseCompliance.mockResolvedValueOnce([
                true,
                {
                    message: "Evaluation triggered for 200 assets",
                    databaseId: "db1",
                    assetsTriggered: [],
                    assetsRemaining: 113,
                    NextToken: "tok-2",
                },
            ])
            .mockResolvedValueOnce([false, "A binding change of this database is being applied"])
            .mockResolvedValueOnce([
                true,
                {
                    message: "Evaluation triggered for 113 assets",
                    databaseId: "db1",
                    assetsTriggered: [],
                    assetsRemaining: 0,
                },
            ]);
        render(<DatabaseCompliancePage />);
        await screen.findByText("override-asset");
        const evaluateAll = () => screen.getByRole("button", { name: /Evaluate All/ });
        await userEvent.click(evaluateAll());
        expect(await screen.findByText(/at least 113 not reached yet/)).toBeInTheDocument();
        await waitFor(() => expect(evaluateAll()).toBeEnabled());
        await userEvent.click(evaluateAll());
        expect(
            await screen.findByText(/A binding change of this database is being applied/)
        ).toBeInTheDocument();
        await waitFor(() => expect(evaluateAll()).toBeEnabled());
        await userEvent.click(evaluateAll());
        await waitFor(() => expect(service().evaluateDatabaseCompliance).toHaveBeenCalledTimes(3));
        // Only a refused token starts over: the third call continues the first with its token.
        expect(
            service().evaluateDatabaseCompliance.mock.calls.map((call: any[]) => call[1])
        ).toEqual([undefined, "tok-2", "tok-2"]);
    });

    it("is offered for a database whose only tracked assets carry their own schema", async () => {
        overview(null);
        render(<DatabaseCompliancePage />);
        await screen.findByText("override-asset");
        expect(screen.getByRole("button", { name: /Evaluate All/ })).toBeEnabled();
    });

    it("says how many assets were not reached and how many were registered", () => {
        expect(
            evaluateAllMessage({
                message: "Evaluation triggered for 200 assets",
                databaseId: "db1",
                assetsTriggered: [],
                assetsRemaining: 35,
                registered: 4,
            })
        ).toMatch(/200 assets; 4 newly registered.*; at least 35 not reached yet/);
    });

    it("says how many archived assets were not evaluated", () => {
        expect(
            evaluateAllMessage({
                message: "Evaluation triggered for 3 assets",
                databaseId: "db1",
                assetsTriggered: [],
                assetsRemaining: 0,
                skipped: 2,
                skippedArchived: 2,
            })
        ).toBe("Evaluation triggered for 3 assets; 2 archived, not evaluated.");
    });

    it("says how many assets the caller may not read were not evaluated", () => {
        expect(
            evaluateAllMessage({
                message: "Evaluation triggered for 3 assets",
                databaseId: "db1",
                assetsTriggered: [],
                assetsRemaining: 0,
                skipped: 3,
                skippedArchived: 1,
                skippedNotAuthorized: 2,
            })
        ).toBe(
            "Evaluation triggered for 3 assets; 1 archived, not evaluated; 2 skipped (you may not read them)."
        );
    });

    it("says nothing of archived assets when none is counted", () => {
        // A caller who may not see the database's archive gets 0 for it, as when there is none.
        expect(
            evaluateAllMessage({
                message: "Evaluation triggered for 3 assets",
                databaseId: "db1",
                assetsTriggered: [],
                assetsRemaining: 0,
                skipped: 0,
                skippedArchived: 0,
            })
        ).toBe("Evaluation triggered for 3 assets.");
    });

    it("says more remain while a token is returned, also with no count", () => {
        // The request can end before it has read every asset: none counted, more remain.
        expect(
            evaluateAllMessage({
                message: "Evaluation triggered for 3 assets",
                databaseId: "db1",
                assetsTriggered: [],
                assetsRemaining: 0,
                NextToken: "tok-2",
            })
        ).toBe(
            `Evaluation triggered for 3 assets; more ${Synonyms.assets} remain; choose Evaluate All again.`
        );
        // A count, when there is one, is given instead.
        expect(
            evaluateAllMessage({
                message: "Evaluation triggered for 3 assets",
                databaseId: "db1",
                assetsTriggered: [],
                assetsRemaining: 7,
                NextToken: "tok-2",
            })
        ).toBe(
            "Evaluation triggered for 3 assets; at least 7 not reached yet; choose Evaluate All again."
        );
    });
});
