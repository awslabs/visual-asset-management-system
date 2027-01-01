/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import DatabaseJobsPage from "./DatabaseJobsPage";

const mockTable = jest.fn();
jest.mock("../components/jobs/JobsTable", () => ({
    __esModule: true,
    default: (props: any) => {
        mockTable(props);
        return <div data-testid="jobs-table" />;
    },
}));

describe("DatabaseJobsPage", () => {
    it("opens the database-level jobs of the database named in the URL", () => {
        render(
            <MemoryRouter initialEntries={["/databases/db1/jobs"]}>
                <Routes>
                    <Route path="/databases/:databaseId/jobs" element={<DatabaseJobsPage />} />
                </Routes>
            </MemoryRouter>
        );
        expect(screen.getByRole("heading", { level: 1, name: "Jobs: db1" })).toBeInTheDocument();
        expect(screen.getByTestId("jobs-table")).toBeInTheDocument();
        expect(mockTable).toHaveBeenCalledWith(expect.objectContaining({ databaseId: "db1" }));
        expect(mockTable.mock.calls[0][0].assetId).toBeUndefined();
        expect(document.title).toBe("VAMS - db1 - Jobs");
    });
});
