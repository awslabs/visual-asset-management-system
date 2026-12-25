/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * #3097: a file's version list includes the delete marker that archived the file (`isArchived`), a
 * row with no content. Its Download and View are disabled and say why. Download stays gated on its
 * own route and on the asset's distribution, and those reasons come first, so a refused role is told
 * only what it is told on every other row.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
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

const mockNavigate = jest.fn();
jest.mock("react-router", () => ({
    ...jest.requireActual("react-router"),
    useNavigate: () => mockNavigate,
}));

const { fetchFileVersions } = require("../../../services/AssetVersionService");
const { downloadAsset } = require("../../../services/APIService");

const DOWNLOAD = "/database/{databaseId}/assets/{assetId}/download";
const REVERT = "/database/{databaseId}/assets/{assetId}/revertFileVersion/{versionId}";
const MARKER_DOWNLOAD = "This row marks the file as archived and has no content to download.";
const MARKER_VIEW = "This row marks the file as archived and has no content to view.";

// m3 is the delete marker (the latest row, as for a file archived now); v2 and v1 hold content.
const versions = [
    {
        versionId: "m3",
        lastModified: "2026-09-13T15:30:18+00:00",
        size: 0,
        isLatest: true,
        storageClass: "STANDARD",
        etag: null,
        isArchived: true,
    },
    {
        versionId: "v2",
        lastModified: "2026-09-12T15:30:18+00:00",
        size: 10,
        isLatest: false,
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

// Archived, then unarchived: the marker sits between a live latest row (v3) and the older content.
const unarchived = [
    {
        versionId: "v3",
        lastModified: "2026-09-14T15:30:18+00:00",
        size: 10,
        isLatest: true,
        storageClass: "STANDARD",
        isArchived: false,
    },
    { ...versions[0], isLatest: false },
    versions[1],
    versions[2],
];

async function renderTable(isDistributable?: boolean, rows: any[] = versions) {
    fetchFileVersions.mockResolvedValue([true, { versions: rows }]);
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

const rowAction = (action: string, versionId: string) =>
    screen.getByRole("button", { name: `${action} version ${versionId}` });

/** The reason a disabled control announces: the hidden text its aria-describedby names. */
const describedReason = (el: HTMLElement) =>
    (el.getAttribute("aria-describedby") ?? "")
        .split(/\s+/)
        .filter(Boolean)
        .map((id) => document.getElementById(id)?.textContent ?? "")
        .join(" ")
        .trim();

const isDisabled = (el: HTMLElement) =>
    (el as HTMLButtonElement).disabled === true || el.getAttribute("aria-disabled") === "true";

describe("FileVersionsTable archive marker row", () => {
    beforeEach(() => jest.clearAllMocks());

    it("disables the marker row's Download and View and says the row has no content", async () => {
        mockState = allow(DOWNLOAD, REVERT);
        await renderTable(true);

        const download = rowAction("Download", "m3");
        expect(isDisabled(download)).toBe(true);
        expect(describedReason(download)).toBe(MARKER_DOWNLOAD);
        const view = rowAction("View", "m3");
        expect(isDisabled(view)).toBe(true);
        expect(describedReason(view)).toBe(MARKER_VIEW);
    });

    it("keeps Download and View enabled, with no reason, on the rows that hold content", async () => {
        mockState = allow(DOWNLOAD, REVERT);
        await renderTable(true);

        for (const versionId of ["v2", "v1"]) {
            const download = rowAction("Download", versionId);
            expect(isDisabled(download)).toBe(false);
            expect(describedReason(download)).toBe("");
            expect(isDisabled(rowAction("View", versionId))).toBe(false);
        }
    });

    it("tells a role refused the download route only that, on the marker row too", async () => {
        mockState = allow(REVERT);
        await renderTable(true);

        for (const versionId of ["m3", "v2", "v1"]) {
            const download = rowAction("Download", versionId);
            expect(isDisabled(download)).toBe(true);
            expect(describedReason(download)).toMatch(/does not allow downloading/);
            expect(describedReason(download)).not.toContain(MARKER_DOWNLOAD);
        }
    });

    it("gives the non-distributable reason first, on the marker row too", async () => {
        mockState = allow(DOWNLOAD, REVERT);
        await renderTable(false);

        for (const versionId of ["m3", "v2", "v1"]) {
            const download = rowAction("Download", versionId);
            expect(isDisabled(download)).toBe(true);
            expect(describedReason(download)).toMatch(/is not distributable/);
        }
    });

    it("says so on a marker row under a live latest row (archived, then unarchived)", async () => {
        mockState = allow(DOWNLOAD, REVERT);
        await renderTable(true, unarchived);

        expect(describedReason(rowAction("Download", "m3"))).toBe(MARKER_DOWNLOAD);
        expect(describedReason(rowAction("View", "m3"))).toBe(MARKER_VIEW);
        for (const versionId of ["v3", "v2", "v1"]) {
            expect(isDisabled(rowAction("Download", versionId))).toBe(false);
            expect(describedReason(rowAction("Download", versionId))).toBe("");
        }
    });

    it("does nothing on a click or Enter on the marker row's Download and View", async () => {
        mockState = allow(DOWNLOAD, REVERT);
        await renderTable(true);
        const user = userEvent.setup();

        for (const action of ["Download", "View"]) {
            const button = rowAction(action, "m3");
            await user.click(button);
            button.focus();
            await user.keyboard("{Enter}");
        }
        expect(downloadAsset).not.toHaveBeenCalled();
        expect(mockNavigate).not.toHaveBeenCalled();

        // The same clicks on a content row act, so the two expectations above are not vacuous.
        await user.click(rowAction("View", "v2"));
        expect(mockNavigate).toHaveBeenCalled();
    });

    it("says the check is running while the allowed routes load, on every row", async () => {
        mockState = { loading: true, failed: false, can: () => false };
        await renderTable(true);

        for (const versionId of ["m3", "v2", "v1"]) {
            expect(describedReason(rowAction("Download", versionId))).toBe(
                PERMISSIONS_LOADING_REASON
            );
        }
    });
});
