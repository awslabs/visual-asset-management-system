/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Shared links name each file by its path in the asset: the presigned URLs are requested with it and
 * the API stream URLs carry it, so a link works whatever the asset's location key holds. The full key
 * of a file in an asset whose id holds two dots in a row ("..model/sub/x.glb") is refused by the
 * download and stream routes, while its path in the asset is read inside the asset (#2210).
 */

import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ShareUrlsModal } from "./ShareUrlsModal";
import type { FileTree } from "../types/FileManagerTypes";

const mockGeneratePresignedUrls = jest.fn();
jest.mock("../../../services/FileOperationsService", () => ({
    generatePresignedUrls: (...args: any[]) => mockGeneratePresignedUrls(...args),
}));
jest.mock("../../../services/appCache", () => ({
    appCache: { getItem: () => ({ api: "https://api.example.test/" }) },
}));
jest.mock("../../../utils/authTokenUtils", () => ({
    getDualValidAccessToken: jest.fn(() => Promise.resolve("token")),
}));

const ASSET = "..model";

const fileNode: FileTree = {
    name: "x.glb",
    displayName: "x.glb",
    relativePath: "/sub/x.glb",
    keyPrefix: `${ASSET}/sub/x.glb`,
    level: 2,
    expanded: false,
    subTree: [],
    isFolder: false,
    versionId: "v1",
};

describe("ShareUrlsModal", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        mockGeneratePresignedUrls.mockResolvedValue([
            true,
            [{ fileName: "x.glb", url: "https://signed.example/x.glb" }],
        ]);
    });

    const renderModal = () =>
        render(
            <ShareUrlsModal
                visible
                onDismiss={jest.fn()}
                selectedFiles={[fileNode]}
                databaseId="db1"
                assetId={ASSET}
            />
        );

    it("requests presigned URLs by the file's path in the asset", async () => {
        renderModal();

        await waitFor(() => expect(mockGeneratePresignedUrls).toHaveBeenCalled());
        const request = mockGeneratePresignedUrls.mock.calls[0][0];
        expect(request).toEqual(expect.objectContaining({ databaseId: "db1", assetId: ASSET }));
        expect(request.files.map((f: any) => f.key)).toEqual(["/sub/x.glb"]);
    });

    it("builds API stream URLs from the file's path in the asset", async () => {
        renderModal();
        await waitFor(() => expect(mockGeneratePresignedUrls).toHaveBeenCalled());

        await userEvent.click(screen.getByText("URLs (API Stream)"));

        const expected = `https://api.example.test/database/db1/assets/${encodeURIComponent(
            ASSET
        )}/download/stream//sub/x.glb?downloadContext=viewer`;
        expect((await screen.findAllByText(expected)).length).toBeGreaterThan(0);
        expect(document.body.textContent).not.toContain(`stream/${ASSET}/sub/x.glb`);
    });
});
