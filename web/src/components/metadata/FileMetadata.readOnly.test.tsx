/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The file metadata editor is read-only unless the role's listing allows POST or PUT on the file
 * metadata route, so Add Row, Bulk Edit and Commit are not offered to a role the API would refuse.
 */

import React from "react";
import { act, render, waitFor } from "@testing-library/react";
import FileMetadata from "./FileMetadata";
import * as APIService from "../../services/APIService";
import { __resetCache } from "../../features/orchestration/permissions/useAllowedRoutes";
import {
    ADMIN_ROUTES,
    DATABASE_READONLY_ROUTES,
    allowedRoutesResponse,
} from "../../features/orchestration/permissions/templateRoleRoutes.testdata";

jest.mock("../../services/APIService", () => ({
    fetchAllowedApiRoutes: jest.fn(),
}));

const mockContainer = jest.fn();
jest.mock("../metadataV2", () => ({
    MetadataContainer: (props: any) => {
        mockContainer(props);
        return null;
    },
}));

const FILE_METADATA = "/database/{databaseId}/assets/{assetId}/metadata/file";
const lastReadOnly = () =>
    mockContainer.mock.calls[mockContainer.mock.calls.length - 1][0].readOnly;

const renderAs = async (routes: any[], props: any = {}) => {
    (APIService.fetchAllowedApiRoutes as jest.Mock).mockResolvedValue(
        allowedRoutesResponse(routes)
    );
    render(<FileMetadata databaseId="db-1" assetId="asset-1" prefix="/model.glb" {...props} />);
    await waitFor(() => expect(APIService.fetchAllowedApiRoutes).toHaveBeenCalled());
    await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
    });
};

describe("FileMetadata read-only by role", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        __resetCache();
    });

    it("is read-only for a role that may only read file metadata", async () => {
        await renderAs(DATABASE_READONLY_ROUTES);
        expect(lastReadOnly()).toBe(true);
    });

    it("is read-only while the route check is loading", () => {
        (APIService.fetchAllowedApiRoutes as jest.Mock).mockReturnValue(
            new Promise(() => undefined)
        );
        render(<FileMetadata databaseId="db-1" assetId="asset-1" prefix="/model.glb" />);
        expect(lastReadOnly()).toBe(true);
    });

    it("is read-only when the route check failed", async () => {
        (APIService.fetchAllowedApiRoutes as jest.Mock).mockResolvedValue([false, "error"]);
        render(<FileMetadata databaseId="db-1" assetId="asset-1" prefix="/model.glb" />);
        await act(async () => {
            await new Promise((resolve) => setTimeout(resolve, 0));
        });
        expect(lastReadOnly()).toBe(true);
    });

    it("is editable with POST only", async () => {
        await renderAs([{ path: FILE_METADATA, methods: ["GET", "POST"], category: "test" }]);
        expect(lastReadOnly()).toBe(false);
    });

    it("is editable with PUT only", async () => {
        await renderAs([{ path: FILE_METADATA, methods: ["GET", "PUT"], category: "test" }]);
        expect(lastReadOnly()).toBe(false);
    });

    it("stays read-only for a writer when the caller asks for read-only", async () => {
        await renderAs(ADMIN_ROUTES, { readOnly: true });
        expect(lastReadOnly()).toBe(true);
    });
});
