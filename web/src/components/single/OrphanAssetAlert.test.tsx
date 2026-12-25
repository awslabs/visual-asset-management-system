/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import OrphanAssetAlert, { ORPHAN_DELETE_ROUTE } from "./OrphanAssetAlert";
import { deleteAssetPermanentDelete } from "../../services/APIService";
import { useAllowedRoutes } from "../../features/orchestration/permissions/useAllowedRoutes";

jest.mock("../../services/APIService", () => ({ deleteAssetPermanentDelete: jest.fn() }));
jest.mock("../../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: jest.fn(),
}));

const remove = deleteAssetPermanentDelete as jest.Mock;
const allowed = useAllowedRoutes as jest.Mock;

const props = { databaseId: "db-1", assetId: "a1", assetName: "Model", reason: "quota reached." };

function allow(routes: string[]) {
    allowed.mockReturnValue({
        loading: false,
        failed: false,
        can: (method: string, path: string) => method === "DELETE" && routes.includes(path),
    });
}

describe("OrphanAssetAlert", () => {
    beforeEach(() => jest.clearAllMocks());

    it("says the asset has no files, links to it and offers upload now", () => {
        allow([]);
        render(<OrphanAssetAlert {...props} />);
        expect(screen.getByText(/It has no files/)).toBeInTheDocument();
        expect(screen.getByText(/quota reached/)).toBeInTheDocument();
        expect(screen.getByRole("link", { name: "Model" })).toHaveAttribute(
            "href",
            "#/databases/db-1/assets/a1"
        );
        expect(screen.getByRole("link", { name: "Upload files now" })).toHaveAttribute(
            "href",
            "#/databases/db-1/assets/a1/uploads"
        );
    });

    it("hides Delete when the API's route listing does not allow it", () => {
        allow([]);
        render(<OrphanAssetAlert {...props} />);
        expect(screen.queryByRole("button", { name: /Delete empty/ })).toBeNull();
    });

    it("deletes through the API after a confirmation", async () => {
        allow([ORPHAN_DELETE_ROUTE]);
        remove.mockResolvedValue([true, "deleted"]);
        render(<OrphanAssetAlert {...props} />);
        fireEvent.click(screen.getByRole("button", { name: /Delete empty/ }));
        expect(remove).not.toHaveBeenCalled();
        fireEvent.click(screen.getByRole("button", { name: "Confirm delete" }));
        await waitFor(() =>
            expect(remove).toHaveBeenCalledWith({
                databaseId: "db-1",
                assetId: "a1",
                body: { confirmPermanentDelete: true },
            })
        );
        expect(await screen.findByText("Empty asset deleted")).toBeInTheDocument();
    });

    it("shows the API's refusal and keeps the asset", async () => {
        allow([ORPHAN_DELETE_ROUTE]);
        remove.mockResolvedValue([false, "Not allowed to delete"]);
        render(<OrphanAssetAlert {...props} />);
        fireEvent.click(screen.getByRole("button", { name: /Delete empty/ }));
        fireEvent.click(screen.getByRole("button", { name: "Confirm delete" }));
        expect(await screen.findByText("Not allowed to delete")).toBeInTheDocument();
        expect(screen.getByText(/It has no files/)).toBeInTheDocument();
    });

    it("can be cancelled before deleting", () => {
        allow([ORPHAN_DELETE_ROUTE]);
        render(<OrphanAssetAlert {...props} />);
        fireEvent.click(screen.getByRole("button", { name: /Delete empty/ }));
        fireEvent.click(screen.getByRole("button", { name: /Keep asset/ }));
        expect(remove).not.toHaveBeenCalled();
        expect(screen.getByRole("button", { name: /Delete empty/ })).toBeInTheDocument();
    });
});
