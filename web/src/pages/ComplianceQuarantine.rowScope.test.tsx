/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The quarantine list decides each row's Release and Exception for the row's own database, read
 * from the scoped route listing (`GET /auth/routes/api/allowed?databaseId=`), for a custom role
 * whose policies name one database.
 */

import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import ComplianceQuarantine from "./ComplianceQuarantine";
import * as APIService from "../services/APIService";
import { __resetCache } from "../features/orchestration/permissions/useAllowedRoutes";
import { allowedRoutesResponse } from "../features/orchestration/permissions/templateRoleRoutes.testdata";

jest.mock("../services/ComplianceService", () => ({
    ...jest.requireActual("../services/ComplianceService"),
    fetchQuarantinedAssets: jest.fn(),
}));
jest.mock("../services/APIService", () => ({
    ...jest.requireActual("../services/APIService"),
    fetchAllowedApiRoutes: jest.fn(),
    fetchAllDatabases: jest.fn().mockResolvedValue([]),
}));

const service = () =>
    // eslint-disable-next-line @typescript-eslint/no-require-imports
    require("../services/ComplianceService");

const RELEASE = "/compliance/quarantine/{databaseId}/{assetId}/release";
const EXCEPTION = "/compliance/quarantine/{databaseId}/{assetId}/exception";
const LIST = [{ path: "/compliance/quarantine", methods: ["GET"], category: "test" }];
const ACT = [
    ...LIST,
    { path: RELEASE, methods: ["POST"], category: "test" },
    { path: EXCEPTION, methods: ["POST"], category: "test" },
];

const quarantined = (databaseId: string, assetId: string) => ({
    databaseId,
    assetId,
    assetName: `Name of ${assetId}`,
    complianceState: "quarantined",
    schemaName: "std",
    quarantineReason: "metadata missing",
    exceptionGranted: false,
    updatedAt: "2026-01-01T00:00:00Z",
});

describe("ComplianceQuarantine row actions for a role scoped to one database", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        __resetCache();
        (APIService.fetchAllowedApiRoutes as jest.Mock).mockImplementation(
            async (scope?: { databaseId?: string }) =>
                allowedRoutesResponse(scope?.databaseId === "db1" ? ACT : LIST)
        );
        service().fetchQuarantinedAssets.mockResolvedValue([
            true,
            {
                quarantinedAssets: [quarantined("db1", "asset-1"), quarantined("db2", "asset-2")],
                nextToken: undefined,
            },
        ]);
    });

    it("offers Release and Exception on the db1 row only", async () => {
        render(<ComplianceQuarantine />);
        expect(
            await screen.findByRole("button", { name: "Release Name of asset-1" })
        ).toBeInTheDocument();
        expect(
            screen.getByRole("button", { name: "Exception for Name of asset-1" })
        ).toBeInTheDocument();
        await waitFor(() =>
            expect(APIService.fetchAllowedApiRoutes).toHaveBeenCalledWith({ databaseId: "db2" })
        );
        expect(screen.queryByRole("button", { name: "Release Name of asset-2" })).toBeNull();
        expect(screen.queryByRole("button", { name: "Exception for Name of asset-2" })).toBeNull();
    });
});
