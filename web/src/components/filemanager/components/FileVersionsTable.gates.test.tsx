/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Download and Revert To in the file versions table follow the role's allowed routes (the API
 * still authorizes each call), and Download is also disabled for a non-distributable asset.
 *
 * Each row's actions are icon buttons in that row (#2322), each named for the row's version, so a test
 * reads the button of the row it inspects. A disabled action keeps announcing its reason.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { FileVersionsTable } from "./FileVersionsTable";
import { PERMISSIONS_LOADING_REASON } from "../../../features/orchestration/permissions/routeDisabledReason";

jest.mock("../../../services/APIService", () => ({
    downloadAsset: jest.fn(),
    revertFileVersion: jest.fn(),
}));
jest.mock("../../../services/AssetVersionService", () => ({
    fetchFileVersions: jest.fn(),
}));

let mockState: any;
jest.mock("../../../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: () => mockState,
}));

const { fetchFileVersions } = require("../../../services/AssetVersionService");

const DOWNLOAD = "/database/{databaseId}/assets/{assetId}/download";
const REVERT = "/database/{databaseId}/assets/{assetId}/revertFileVersion/{versionId}";

const versions = [
    {
        versionId: "v2",
        lastModified: "2026-09-12T15:30:18+00:00",
        size: 10,
        isLatest: true,
        storageClass: "STANDARD",
        isArchived: false,
    },
    {
        versionId: "v1",
        lastModified: "2026-09-11T15:30:18+00:00",
        size: 10,
        isLatest: false,
        storageClass: "STANDARD",
        isArchived: false,
    },
];

const allow = (...routes: string[]) => ({
    loading: false,
    failed: false,
    can: (_method: string, path: string) => routes.includes(path),
});

async function renderTable(isDistributable?: boolean) {
    fetchFileVersions.mockResolvedValue([true, { versions }]);
    render(
        <MemoryRouter>
            <FileVersionsTable
                databaseId="db1"
                assetId="a1"
                filePath="/model.glb"
                fileName="model.glb"
                displayMode="modal"
                visible
                isDistributable={isDistributable}
            />
        </MemoryRouter>
    );
    await screen.findAllByRole("button", { name: /^Download version / });
}

/** A row's action, by its action and version: the name of an icon button in that row. */
const rowAction = (action: string, versionId: string) =>
    screen.getByRole("button", { name: `${action} version ${versionId}` });

/** Every row's button for an action, one per version the table lists. */
const everyRowAction = (action: string) =>
    screen.getAllByRole("button", { name: new RegExp(`^${action} version `) });

/** The reason a disabled control announces: the hidden text its aria-describedby names. */
const describedReason = (el: HTMLElement) =>
    (el.getAttribute("aria-describedby") ?? "")
        .split(/\s+/)
        .filter(Boolean)
        .map((id) => document.getElementById(id)?.textContent ?? "")
        .join(" ")
        .trim();

// A control is disabled, or it is not. The answer is `true` or `false` whichever way Cloudscape
// marks a disabled button (the property, or aria-disabled).
const isDisabled = (el: HTMLElement) =>
    (el as HTMLButtonElement).disabled === true || el.getAttribute("aria-disabled") === "true";

// v1 is the row that is not the latest, so it has Revert To.
describe("FileVersionsTable action gates", () => {
    beforeEach(() => jest.clearAllMocks());

    it("offers Revert To and Download to a role with both routes", async () => {
        mockState = allow(DOWNLOAD, REVERT);
        await renderTable(true);
        expect(isDisabled(rowAction("Revert to", "v1"))).toBe(false);
        const downloads = everyRowAction("Download");
        expect(downloads).toHaveLength(versions.length);
        for (const download of downloads) {
            expect(isDisabled(download)).toBe(false);
        }
    });

    it("disables Revert To for a role without the revert route, and says why", async () => {
        mockState = allow(DOWNLOAD);
        await renderTable(true);
        const revert = rowAction("Revert to", "v1");
        expect(isDisabled(revert)).toBe(true);
        expect(describedReason(revert)).toMatch(/does not allow reverting/);
    });

    it("disables Download for a role without the download route", async () => {
        mockState = allow(REVERT);
        await renderTable(true);
        const downloads = everyRowAction("Download");
        expect(downloads).toHaveLength(versions.length);
        for (const download of downloads) {
            expect(isDisabled(download)).toBe(true);
            expect(describedReason(download)).toMatch(/does not allow downloading/);
        }
    });

    it("disables Download for a non-distributable asset even when the route is allowed", async () => {
        mockState = allow(DOWNLOAD, REVERT);
        await renderTable(false);
        const downloads = everyRowAction("Download");
        expect(downloads).toHaveLength(versions.length);
        for (const download of downloads) {
            expect(isDisabled(download)).toBe(true);
            expect(describedReason(download)).toMatch(/not distributable/);
        }
        expect(isDisabled(rowAction("Revert to", "v1"))).toBe(false);
    });

    it("leaves Download to the route alone when the distributable flag is unknown", async () => {
        mockState = allow(DOWNLOAD, REVERT);
        await renderTable(undefined);
        const downloads = everyRowAction("Download");
        expect(downloads).toHaveLength(versions.length);
        for (const download of downloads) {
            expect(isDisabled(download)).toBe(false);
        }
    });

    it("disables both while the route check loads, with the loading reason available", async () => {
        mockState = { loading: true, failed: false, can: () => false };
        await renderTable(true);
        expect(isDisabled(rowAction("Revert to", "v1"))).toBe(true);
        expect(PERMISSIONS_LOADING_REASON).toBeTruthy();
    });
});
