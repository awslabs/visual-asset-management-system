/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The asset-link metadata editor offers each write control only when the role's route listing
 * allows that control's own method on the asset-link metadata route (#2510): Add Row on POST,
 * changing or clearing a stored field and Bulk Edit on PUT, removing a stored field on DELETE. A
 * role with none of them sees the metadata read-only. A draft in the upload flow keeps every
 * control, because nothing is stored yet.
 */

import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import AssetLinkMetadata from "./AssetLinkMetadata";
import * as APIService from "../../../../services/APIService";
import * as MetadataService from "../../../../services/MetadataService";
import { __resetCache } from "../../../../features/orchestration/permissions/useAllowedRoutes";
import {
    ADMIN_ROUTES,
    DATABASE_READONLY_ROUTES,
    allowedRoutesResponse,
} from "../../../../features/orchestration/permissions/templateRoleRoutes.testdata";

jest.mock("../../../../services/APIService", () => ({
    fetchAllowedApiRoutes: jest.fn(),
}));

jest.mock("../../../../services/MetadataService", () => ({
    fetchMetadata: jest.fn(),
    createMetadata: jest.fn(),
    updateMetadata: jest.fn(),
    deleteMetadata: jest.fn(),
}));

jest.mock("../../../../services/MetadataSchemaService", () => ({
    fetchMetadataSchemas: jest.fn(async () => ({ Items: [] })),
}));

jest.mock("../../../../services/appCache", () => ({
    appCache: { getItem: jest.fn(() => ({ featuresEnabled: [] })) },
}));

jest.mock("../../../metadataV2/valueTypes", () => {
    const stub = (name: string) => {
        const Component = () => <span data-testid={name} />;
        Component.displayName = name;
        return Component;
    };
    return {
        XYZInput: stub("XYZInput"),
        WXYZInput: stub("WXYZInput"),
        Matrix4x4Input: stub("Matrix4x4Input"),
        LLAInput: stub("LLAInput"),
        GeoPointInput: stub("GeoPointInput"),
        GeoJSONInput: stub("GeoJSONInput"),
        MapMetadataPicker: stub("MapMetadataPicker"),
        JSONTextInput: stub("JSONTextInput"),
        DateInput: stub("DateInput"),
        BooleanInput: stub("BooleanInput"),
        InlineControlledListInput: stub("InlineControlledListInput"),
        RawValueEditor: stub("RawValueEditor"),
    };
});

const ROUTE = "/asset-links/{assetLinkId}/metadata";

/** A read-only role's listing with the given methods on the asset-link metadata route. */
const withLinkMethods = (methods: string[]) =>
    DATABASE_READONLY_ROUTES.map((route) =>
        route.path === ROUTE ? { ...route, methods: ["GET", ...methods] } : route
    );

const STORED = [
    { metadataKey: "color", metadataValue: "red", metadataValueType: "string" },
    {
        metadataKey: "material",
        metadataValue: "steel",
        metadataValueType: "string",
        metadataSchemaField: true,
        metadataSchemaName: "link-schema",
    },
];

const renderAs = async (
    routes: any[],
    { stored = STORED, mode = "view" as "upload" | "view" } = {}
) => {
    (APIService.fetchAllowedApiRoutes as jest.Mock).mockResolvedValue(
        allowedRoutesResponse(routes)
    );
    (MetadataService.fetchMetadata as jest.Mock).mockResolvedValue({ metadata: stored });
    render(
        <AssetLinkMetadata
            assetLinkId="link-1"
            selectedNode={null}
            databaseId="db-1"
            mode={mode}
            initialMetadata={mode === "upload" ? (stored as any) : []}
        />
    );
    // Let the route listing and the metadata read land, so what the test sees is their answer and
    // not the loading state's.
    await waitFor(() => expect(APIService.fetchAllowedApiRoutes).toHaveBeenCalled());
    await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
    });
    if (mode === "view" && stored.length > 0) {
        await screen.findByLabelText("color value");
    }
};

// The header's Add Row, and the empty state's when there is nothing stored.
const addRows = () => screen.queryAllByRole("button", { name: "Add Row" });
const addRow = () => addRows()[0] ?? null;
const bulkEdit = () => screen.queryByRole("button", { name: "Switch to bulk edit mode" });
const value = (key: string) => screen.getByLabelText(`${key} value`) as HTMLInputElement;
const deleteButtons = () => screen.queryAllByRole("button", { name: "Delete metadata" });
const deleteStored = () => deleteButtons()[0] ?? null;
const clearSchema = () => screen.getByRole("button", { name: "Clear metadata" });

describe("asset-link metadata write controls by role (#2510)", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        __resetCache();
    });

    it("shows a read-only role the metadata with no write control", async () => {
        await renderAs(DATABASE_READONLY_ROUTES);
        expect(addRow()).toBeNull();
        expect(bulkEdit()).toBeNull();
        expect(value("color")).toBeDisabled();
        expect(value("material")).toBeDisabled();
        expect(deleteStored()).toBeNull();
        expect(clearSchema()).toBeDisabled();
    });

    it("offers a role with POST only Add Row, and nothing that changes a stored field", async () => {
        await renderAs(withLinkMethods(["POST"]));
        expect(addRow()).not.toBeNull();
        expect(addRow()).not.toBeDisabled();
        expect(bulkEdit()).toBeNull();
        expect(value("color")).toBeDisabled();
        expect(deleteStored()).toBeNull();
        expect(clearSchema()).toBeDisabled();
    });

    it("offers a role with PUT only value edits, Clear and Bulk Edit, not Add Row or Delete", async () => {
        await renderAs(withLinkMethods(["PUT"]));
        expect(addRow()).toBeNull();
        expect(bulkEdit()).not.toBeNull();
        expect(value("color")).not.toBeDisabled();
        expect(value("material")).not.toBeDisabled();
        expect(clearSchema()).not.toBeDisabled();
        expect(deleteStored()).toBeNull();
    });

    it("offers a role with DELETE only the removal of a stored field", async () => {
        await renderAs(withLinkMethods(["DELETE"]));
        expect(addRow()).toBeNull();
        expect(bulkEdit()).toBeNull();
        expect(value("color")).toBeDisabled();
        expect(deleteStored()).not.toBeNull();
        expect(deleteStored()).not.toBeDisabled();
        expect(clearSchema()).toBeDisabled();
    });

    it("[control] offers an admin every write control", async () => {
        await renderAs(ADMIN_ROUTES);
        expect(addRow()).not.toBeDisabled();
        expect(bulkEdit()).not.toBeNull();
        expect(value("color")).not.toBeDisabled();
        expect(deleteStored()).not.toBeDisabled();
        expect(clearSchema()).not.toBeDisabled();
    });

    it("offers no Add in the empty state to a role without POST", async () => {
        await renderAs(withLinkMethods(["PUT", "DELETE"]), { stored: [] });
        await screen.findByText(/No Metadata/i);
        expect(addRows()).toHaveLength(0);
    });

    it("[control] offers Add in the empty state to a role with POST", async () => {
        await renderAs(withLinkMethods(["POST"]), { stored: [] });
        await screen.findByText(/No Metadata/i);
        expect(addRows().length).toBeGreaterThan(0);
        addRows().forEach((button) => expect(button).not.toBeDisabled());
    });

    it("keeps the editor read-only when the route listing cannot be read", async () => {
        (APIService.fetchAllowedApiRoutes as jest.Mock).mockResolvedValue([false, "error"]);
        (MetadataService.fetchMetadata as jest.Mock).mockResolvedValue({ metadata: STORED });
        render(<AssetLinkMetadata assetLinkId="link-1" selectedNode={null} databaseId="db-1" />);
        await screen.findByLabelText("color value");
        expect(addRow()).toBeNull();
        expect(bulkEdit()).toBeNull();
        expect(value("color")).toBeDisabled();
        expect(deleteStored()).toBeNull();
    });

    it("keeps every control on a draft in the upload flow, whatever the role", async () => {
        await renderAs(DATABASE_READONLY_ROUTES, { mode: "upload" });
        await screen.findByLabelText("color value");
        expect(addRow()).not.toBeNull();
        expect(bulkEdit()).not.toBeNull();
        expect(value("color")).not.toBeDisabled();
        expect(deleteButtons()).toHaveLength(2);
        deleteButtons().forEach((button) => expect(button).not.toBeDisabled());
    });
});
