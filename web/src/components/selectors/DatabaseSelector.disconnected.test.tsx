/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The create-asset database picker disables a database whose bucket registration was removed from the
 * configuration (#1769): the API answers `bucketStatus: "disconnected"` for it, and creating an asset there
 * answers 409. The state comes from the API's answer; the other pickers (tags, metadata) keep the database.
 */

import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import DatabaseSelector from "./DatabaseSelector";

jest.mock("../../services/APIService", () => ({
    fetchAllDatabases: jest.fn(),
}));

const { fetchAllDatabases } = jest.requireMock("../../services/APIService");

const open = async () => {
    await waitFor(() => expect(fetchAllDatabases).toHaveBeenCalled());
    await userEvent.click(screen.getByRole("button", { name: /Choose a/i }));
};

beforeEach(() => {
    jest.clearAllMocks();
    fetchAllDatabases.mockResolvedValue([
        { databaseId: "live-db", bucketStatus: "active" },
        { databaseId: "gone-db", bucketStatus: "disconnected" },
        { databaseId: "old-db" },
    ]);
});

describe("DatabaseSelector with disableDisconnected", () => {
    it("disables a disconnected database and says why", async () => {
        render(<DatabaseSelector disableDisconnected />);
        await open();
        const gone = await screen.findByRole("option", { name: /gone-db/ });
        expect(gone).toHaveAttribute("aria-disabled", "true");
        expect(screen.getByText(/storage bucket of this database is not connected/i)).toBeTruthy();
    });

    it("leaves an active database, and one from an older API (no field), selectable", async () => {
        render(<DatabaseSelector disableDisconnected />);
        await open();
        expect(await screen.findByRole("option", { name: /live-db/ })).not.toHaveAttribute(
            "aria-disabled",
            "true"
        );
        expect(screen.getByRole("option", { name: /old-db/ })).not.toHaveAttribute(
            "aria-disabled",
            "true"
        );
    });

    it("offers the database as usual where the flag is not set", async () => {
        render(<DatabaseSelector />);
        await open();
        expect(await screen.findByRole("option", { name: /gone-db/ })).not.toHaveAttribute(
            "aria-disabled",
            "true"
        );
    });
});
