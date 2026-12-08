/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Revert dialog offers each action only when the allowed-routes listing grants the routes the
 * API checks for it: Revert on POST revertAssetVersion, and Revert Metadata and Attributes on DELETE
 * of the asset metadata route and, for a version that holds files, DELETE of the file metadata route.
 * The listings are read through the real `useAllowedRoutes`; the template listings come from
 * `templateRoleRoutes.testdata.ts`.
 */
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import {
    ASSET_METADATA_ROUTE,
    FILE_METADATA_ROUTE,
    REVERT_VERSION_ROUTE,
    RevertVersionModal,
} from "./RevertVersionModal";
import * as APIService from "../../../../services/APIService";
import * as AssetVersionService from "../../../../services/AssetVersionService";
import { __resetCache } from "../../../../features/orchestration/permissions/useAllowedRoutes";
import {
    ADMIN_ROUTES,
    DATABASE_READONLY_ROUTES,
    DATABASE_USER_ROUTES,
    allowedRoutesResponse,
} from "../../../../features/orchestration/permissions/templateRoleRoutes.testdata";
import Synonyms from "../../../../synonyms";

jest.mock("react-router", () => ({
    ...jest.requireActual("react-router"),
    useParams: () => ({ databaseId: "db1", assetId: "a1" }),
}));
jest.mock("../../../../services/APIService", () => ({
    fetchAllowedApiRoutes: jest.fn(),
}));
jest.mock("../../../../services/AssetVersionService", () => ({
    revertAssetVersion: jest.fn(),
}));

const route = (path: string, methods: string[]) => ({ path, methods, category: "test" });
const REVERT = route(REVERT_VERSION_ROUTE, ["POST"]);
const ASSET_METADATA_DELETE = route(ASSET_METADATA_ROUTE, ["GET", "DELETE"]);
const FILE_METADATA_DELETE = route(FILE_METADATA_ROUTE, ["GET", "DELETE"]);

const REVERT_REFUSED = `Your role does not allow reverting this ${Synonyms.asset}.`;
const METADATA_REFUSED_WITH_FILES = `Your role does not allow removing the metadata of this ${Synonyms.asset} and its files.`;
const METADATA_REFUSED_NO_FILES = `Your role does not allow removing the metadata of this ${Synonyms.asset}.`;

const version = (fileCount: number | undefined) =>
    ({
        Version: "1",
        DateModified: "2026-01-01T00:00:00Z",
        Comment: "",
        description: "",
        createdBy: "u",
        isCurrent: false,
        fileCount,
    } as any);

function renderAs(routes: any[] | Promise<any>, fileCount: number | undefined = 2) {
    (APIService.fetchAllowedApiRoutes as jest.Mock).mockImplementation(() =>
        Array.isArray(routes) ? Promise.resolve(allowedRoutesResponse(routes)) : routes
    );
    render(
        <RevertVersionModal
            visible
            onDismiss={jest.fn()}
            version={version(fileCount)}
            onSuccess={jest.fn()}
        />
    );
}

const metadataToggle = () => screen.getByRole("checkbox");
const revertButton = () => screen.getByRole("button", { name: "Revert" });

async function expectMetadataOffered() {
    await waitFor(() => expect(metadataToggle()).not.toBeDisabled());
}

async function expectMetadataRefused(reason: string) {
    await waitFor(() => expect(screen.getByText(reason, { selector: "p" })).toBeInTheDocument());
    expect(metadataToggle()).toBeDisabled();
    expect(metadataToggle()).not.toBeChecked();
}

async function revertWith(comment = "restore") {
    await userEvent.type(screen.getByRole("textbox"), comment);
    await userEvent.click(revertButton());
}

describe("RevertVersionModal: each action on its own routes", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        __resetCache();
        (AssetVersionService.revertAssetVersion as jest.Mock).mockResolvedValue([true, {}]);
        jest.spyOn(console, "log").mockImplementation(() => undefined);
        jest.spyOn(console, "error").mockImplementation(() => undefined);
    });

    afterEach(() => {
        jest.restoreAllMocks();
    });

    it("offers metadata with both metadata DELETEs, and sends revertMetadata true", async () => {
        renderAs([REVERT, ASSET_METADATA_DELETE, FILE_METADATA_DELETE]);
        await expectMetadataOffered();
        await userEvent.click(metadataToggle());
        expect(metadataToggle()).toBeChecked();
        await revertWith();
        expect(AssetVersionService.revertAssetVersion).toHaveBeenCalledWith(
            expect.objectContaining({ assetVersionId: "1", revertMetadata: true })
        );
    });

    it("refuses metadata with the asset metadata DELETE alone for a version that holds files", async () => {
        renderAs([REVERT, ASSET_METADATA_DELETE]);
        await expectMetadataRefused(METADATA_REFUSED_WITH_FILES);
        expect(revertButton()).not.toHaveAttribute("aria-disabled", "true");
    });

    it("offers metadata with the asset metadata DELETE alone for a version with no files", async () => {
        renderAs([REVERT, ASSET_METADATA_DELETE], 0);
        await expectMetadataOffered();
    });

    it.each([2, 0])(
        "refuses metadata with the file metadata DELETE alone (fileCount %s)",
        async (fileCount) => {
            renderAs([REVERT, FILE_METADATA_DELETE], fileCount);
            await expectMetadataRefused(
                fileCount ? METADATA_REFUSED_WITH_FILES : METADATA_REFUSED_NO_FILES
            );
        }
    );

    it("needs both metadata DELETEs when the version's file count is not known", async () => {
        renderAs([REVERT, ASSET_METADATA_DELETE], undefined);
        await expectMetadataRefused(METADATA_REFUSED_WITH_FILES);
    });

    it("refuses metadata to a database-user role and still reverts without it", async () => {
        renderAs(DATABASE_USER_ROUTES);
        await expectMetadataRefused(METADATA_REFUSED_WITH_FILES);
        await revertWith();
        expect(AssetVersionService.revertAssetVersion).toHaveBeenCalledWith(
            expect.objectContaining({ revertMetadata: false })
        );
    });

    it("refuses Revert and metadata to a database-readonly role; nothing is sent", async () => {
        renderAs(DATABASE_READONLY_ROUTES);
        await expectMetadataRefused(METADATA_REFUSED_WITH_FILES);
        await userEvent.type(screen.getByRole("textbox"), "restore");
        expect(revertButton()).toHaveAttribute("aria-disabled", "true");
        expect(revertButton()).toHaveAccessibleDescription(REVERT_REFUSED);
        await userEvent.click(revertButton());
        expect(AssetVersionService.revertAssetVersion).not.toHaveBeenCalled();
    });

    it("refuses Revert without POST revertAssetVersion, whatever else the role may do", async () => {
        renderAs(ADMIN_ROUTES.filter((listed) => listed.path !== REVERT_VERSION_ROUTE));
        await expectMetadataOffered();
        await userEvent.type(screen.getByRole("textbox"), "restore");
        expect(revertButton()).toHaveAttribute("aria-disabled", "true");
        expect(revertButton()).toHaveAccessibleDescription(REVERT_REFUSED);
    });

    it("[control] offers both actions to an administrator role", async () => {
        renderAs(ADMIN_ROUTES);
        await expectMetadataOffered();
        await userEvent.type(screen.getByRole("textbox"), "restore");
        expect(revertButton()).not.toHaveAttribute("aria-disabled", "true");
    });

    it("keeps metadata and Revert closed while the permission check loads", async () => {
        renderAs(new Promise(() => undefined));
        expect(metadataToggle()).toBeDisabled();
        expect(
            screen.getByText("Checking your permissions.", { selector: "p" })
        ).toBeInTheDocument();
        await userEvent.type(screen.getByRole("textbox"), "restore");
        expect(revertButton()).toHaveAttribute("aria-disabled", "true");
    });

    it("keeps metadata closed when the permission check fails", async () => {
        renderAs(Promise.resolve([false, "boom"]));
        await waitFor(() =>
            expect(
                screen.getByText(/Your permissions could not be checked/, { selector: "p" })
            ).toBeInTheDocument()
        );
        expect(metadataToggle()).toBeDisabled();
    });
});
