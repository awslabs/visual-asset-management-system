/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The asset preview is the one the asset record stores, so its download names no file: the asset
 * details pane, the file manager's asset preview thumbnail and both preview modals request it without a
 * `key`. A file preview names the file by its path in the asset. Before #2210 they sent the stored
 * preview key, which the API refused for an asset whose id holds two dots in a row ("..model").
 */

import React from "react";
import { render, waitFor } from "@testing-library/react";
import { AssetDetailsPane } from "../../asset/AssetDetailsPane";
import AssetPreviewThumbnail from "./AssetPreviewThumbnail";
import PreviewModal from "./PreviewModal";
import { AssetPreviewModal } from "../modals/AssetPreviewModal";

jest.mock("react-router", () => ({ useNavigate: () => jest.fn() }));

const mockDownloadAsset = jest.fn();
jest.mock("../../../services/APIService", () => ({
    downloadAsset: (...args: any[]) => mockDownloadAsset(...args),
    checkSubscription: jest.fn().mockResolvedValue([true, false]),
    createSubscription: jest.fn(),
    unsubscribeFromAsset: jest.fn(),
}));
jest.mock("../../common/StatusMessage", () => ({
    useStatusMessage: () => ({ showMessage: jest.fn() }),
}));
jest.mock("../../../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: () => ({ loading: false, failed: false, userId: "admin", can: () => false }),
}));

const ASSET = "..model";
const STORED_PREVIEW = `previews/${ASSET}/preview.png`;

const lastRequest = () => mockDownloadAsset.mock.calls.slice(-1)[0][0];

describe("preview downloads", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        localStorage.setItem("user", JSON.stringify({ username: "admin" }));
        mockDownloadAsset.mockResolvedValue([true, "https://signed.example/preview.png"]);
        jest.spyOn(console, "log").mockImplementation(() => undefined);
    });
    afterEach(() => jest.restoreAllMocks());

    it("the asset details pane asks for the asset preview without a key", async () => {
        render(
            <AssetDetailsPane
                asset={{
                    assetId: ASSET,
                    assetName: "Model",
                    databaseId: "db1",
                    isDistributable: true,
                    previewLocation: { Key: STORED_PREVIEW },
                }}
                databaseId="db1"
                assetId={ASSET}
                onOpenUpdateAsset={jest.fn()}
                onOpenDeleteModal={jest.fn()}
                onOpenUnarchiveModal={jest.fn()}
            />
        );

        await waitFor(() => expect(mockDownloadAsset).toHaveBeenCalled());
        expect(lastRequest()).toEqual(
            expect.objectContaining({ assetId: ASSET, downloadType: "assetPreview" })
        );
        expect(lastRequest()).not.toHaveProperty("key");
    });

    it("the asset preview thumbnail asks for the asset preview without a key", async () => {
        render(
            <AssetPreviewThumbnail
                assetId={ASSET}
                databaseId="db1"
                previewKey={STORED_PREVIEW}
                onOpenFullPreview={jest.fn()}
            />
        );

        await waitFor(() => expect(mockDownloadAsset).toHaveBeenCalled());
        expect(lastRequest()).toEqual(expect.objectContaining({ downloadType: "assetPreview" }));
        expect(lastRequest()).not.toHaveProperty("key");
    });

    it("the preview modal asks for the asset preview without a key", async () => {
        render(
            <PreviewModal
                visible
                onDismiss={jest.fn()}
                assetId={ASSET}
                databaseId="db1"
                previewKey={STORED_PREVIEW}
            />
        );

        await waitFor(() => expect(mockDownloadAsset).toHaveBeenCalled());
        expect(lastRequest()).toEqual(expect.objectContaining({ downloadType: "assetPreview" }));
        expect(lastRequest()).not.toHaveProperty("key");
    });

    it("the preview modal names a file preview by its path in the asset", async () => {
        render(
            <PreviewModal
                visible
                onDismiss={jest.fn()}
                assetId={ASSET}
                databaseId="db1"
                previewKey="/scene.glb.previewFile.png"
                isFilePreview
            />
        );

        await waitFor(() => expect(mockDownloadAsset).toHaveBeenCalled());
        expect(lastRequest()).toEqual(
            expect.objectContaining({
                downloadType: "assetFile",
                key: "/scene.glb.previewFile.png",
            })
        );
    });

    it("the asset preview modal asks for the asset preview without a key", async () => {
        render(
            <AssetPreviewModal
                visible
                onDismiss={jest.fn()}
                assetId={ASSET}
                databaseId="db1"
                previewKey={STORED_PREVIEW}
                assetName="Model"
            />
        );

        await waitFor(() => expect(mockDownloadAsset).toHaveBeenCalled());
        expect(lastRequest()).toEqual(expect.objectContaining({ downloadType: "assetPreview" }));
        expect(lastRequest()).not.toHaveProperty("key");
    });

    it("the asset preview modal names a file preview by the key it is given", async () => {
        render(
            <AssetPreviewModal
                visible
                onDismiss={jest.fn()}
                assetId={ASSET}
                databaseId="db1"
                previewKey="/scene.glb.previewFile.png"
                assetName="scene.glb"
                downloadType="assetFile"
            />
        );

        await waitFor(() => expect(mockDownloadAsset).toHaveBeenCalled());
        expect(lastRequest()).toEqual(
            expect.objectContaining({
                downloadType: "assetFile",
                key: "/scene.glb.previewFile.png",
            })
        );
    });
});
