/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The transfer step hands the files to the transfer queue (#2930). When the queue takes them the
 * direct upload never starts; when it answers `legacy` (sessions off, or the API refused the
 * routes) the direct upload runs as before; the asset preview image, which has its own upload type,
 * always goes the direct way.
 */

import React from "react";
import { render, waitFor } from "@testing-library/react";
import UploadManager from "./UploadManager";
import AssetUploadService from "../../services/AssetUploadService";
import { handOverToQueue } from "../../transfers/handover";

jest.mock("../../services/AssetUploadService", () => ({
    __esModule: true,
    default: {
        initializeUpload: jest.fn(),
        uploadPart: jest.fn(),
        completeUpload: jest.fn(),
        getUploadStatus: jest.fn(),
    },
}));
jest.mock("../../transfers/handover", () => ({ handOverToQueue: jest.fn() }));
jest.mock("./hooks/useAssetOperations", () => ({
    useAssetOperations: () => ({
        createAsset: jest.fn(),
        addMetadata: jest.fn(),
        createAssetLinks: jest.fn(),
    }),
}));

const service = AssetUploadService as unknown as { initializeUpload: jest.Mock };
const handOver = handOverToQueue as jest.Mock;

function fileItem(index: number, relativePath: string) {
    return {
        index,
        name: relativePath.split("/").pop(),
        relativePath,
        size: 3,
        handle: new File(["abc"], "f"),
        status: "Queued",
        progress: 0,
        loaded: 0,
        total: 3,
    } as any;
}

function mount(fileItems: any[]) {
    const onUploadComplete = jest.fn();
    render(
        <UploadManager
            assetDetail={{ assetId: "asset-1", databaseId: "db-1", assetName: "Asset" } as any}
            metadata={{}}
            fileItems={fileItems}
            onUploadComplete={onUploadComplete}
            onError={jest.fn()}
            isExistingAsset={true}
        />
    );
    return onUploadComplete;
}

describe("UploadManager transfer step", () => {
    beforeEach(() => jest.clearAllMocks());

    it("hands the files to the queue and skips the direct upload", async () => {
        handOver.mockResolvedValue({ kind: "queued", id: "t1" });
        const done = mount([fileItem(0, "a.bin"), fileItem(1, "b.bin")]);
        await waitFor(() => expect(done).toHaveBeenCalled());
        expect(handOver).toHaveBeenCalledWith(
            { databaseId: "db-1", assetId: "asset-1", assetLabel: "Asset" },
            expect.arrayContaining([expect.objectContaining({ relativePath: "a.bin" })])
        );
        expect(service.initializeUpload).not.toHaveBeenCalled();
        expect(done.mock.calls[0][0]).toMatchObject({
            assetId: "asset-1",
            queuedTransfer: { id: "t1", fileCount: 2 },
        });
    });

    it("runs the direct upload when the queue answers legacy", async () => {
        handOver.mockResolvedValue({ kind: "legacy", reason: "denied" });
        service.initializeUpload.mockRejectedValue(
            Object.assign(new Error("stop here"), { status: 400 })
        );
        mount([fileItem(0, "a.bin")]);
        await waitFor(() => expect(service.initializeUpload).toHaveBeenCalled());
    });

    it("runs the direct upload when handing over throws", async () => {
        handOver.mockRejectedValue(new Error("network"));
        service.initializeUpload.mockRejectedValue(
            Object.assign(new Error("stop here"), { status: 400 })
        );
        mount([fileItem(0, "a.bin")]);
        await waitFor(() => expect(service.initializeUpload).toHaveBeenCalled());
    });

    it("keeps the asset preview image on the direct path", async () => {
        handOver.mockResolvedValue({ kind: "queued", id: "t1" });
        service.initializeUpload.mockRejectedValue(
            Object.assign(new Error("stop here"), { status: 400 })
        );
        mount([fileItem(0, "a.bin"), fileItem(99999, "preview.png")]);
        await waitFor(() => expect(service.initializeUpload).toHaveBeenCalled());
        const queued = handOver.mock.calls[0][1];
        expect(queued.map((f: any) => f.relativePath)).toEqual(["a.bin"]);
        const direct = service.initializeUpload.mock.calls[0][0];
        expect(direct.uploadType).toBe("assetPreview");
        expect(direct.files.map((f: any) => f.relativeKey)).toEqual(["preview.png"]);
    });
});
