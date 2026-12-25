/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import AssetIngestion from "./AssetIngestion";
import { ingestAsset as ingestAssetService } from "../../services/APIService";
import AssetUploadServiceDefault from "../../services/AssetUploadService";
import { handOverToQueue as handOverService } from "../../transfers/handover";
import { uploadSessionsEnabled as enabledService } from "../../transfers";

jest.mock("../../services/APIService", () => ({
    ingestAsset: jest.fn(),
    deleteAssetPermanentDelete: jest.fn(),
}));
jest.mock("../../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: () => ({ loading: false, failed: false, can: () => false }),
}));
jest.mock("../../services/AssetUploadService", () => ({
    __esModule: true,
    default: { uploadPart: jest.fn(), createAsset: jest.fn() },
}));
jest.mock("../../transfers", () => ({ uploadSessionsEnabled: jest.fn() }));
jest.mock("../../transfers/handover", () => ({ handOverToQueue: jest.fn() }));
jest.mock("../../common/utils/utils", () => ({ generateUUID: () => "asset-1" }));

const ingestAsset = ingestAssetService as jest.Mock;
const AssetUploadService = AssetUploadServiceDefault as unknown as {
    createAsset: jest.Mock;
};
const handOverToQueue = handOverService as jest.Mock;
const sessionsEnabled = enabledService as jest.Mock;

const JSON_BODY = JSON.stringify({
    databaseId: "db-1",
    assetName: "Model",
    description: "A model to ingest",
});

function submit(file: File) {
    const { container } = render(<AssetIngestion />);
    const input = container.querySelector('input[type="file"]') as HTMLInputElement;
    fireEvent.change(input, { target: { files: [file] } });
    fireEvent.change(container.querySelector("textarea") as HTMLTextAreaElement, {
        target: { value: JSON_BODY },
    });
    fireEvent.click(screen.getByRole("button", { name: /Upload Asset/ }));
}

describe("AssetIngestion with upload sessions", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        sessionsEnabled.mockReturnValue(true);
    });

    it("creates the asset, queues the file and never calls /ingest-asset", async () => {
        AssetUploadService.createAsset.mockResolvedValue({ assetId: "iasset-1", message: "ok" });
        handOverToQueue.mockResolvedValue({ kind: "queued", id: "t1" });
        const file = new File(["0123456789"], "model.glb");

        submit(file);

        expect(await screen.findByText("Asset created, upload queued")).toBeInTheDocument();
        expect(AssetUploadService.createAsset).toHaveBeenCalledWith(
            expect.objectContaining({ databaseId: "db-1", assetId: "iasset-1", assetName: "Model" })
        );
        expect(handOverToQueue).toHaveBeenCalledWith(
            { databaseId: "db-1", assetId: "iasset-1", assetLabel: "Model" },
            [expect.objectContaining({ relativePath: "model.glb", size: 10, handle: file })]
        );
        expect(ingestAsset).not.toHaveBeenCalled();
    });

    it("stops with the server's reason when the asset cannot be created, and queues nothing", async () => {
        AssetUploadService.createAsset.mockRejectedValue(new Error("Not allowed"));

        submit(new File(["x"], "model.glb"));

        expect(await screen.findByText(/could not be created: Not allowed/)).toBeInTheDocument();
        expect(handOverToQueue).not.toHaveBeenCalled();
        expect(ingestAsset).not.toHaveBeenCalled();
    });

    it("names the empty asset when the queue does not take the file", async () => {
        AssetUploadService.createAsset.mockResolvedValue({ assetId: "iasset-1", message: "ok" });
        handOverToQueue.mockResolvedValue({ kind: "legacy", reason: "denied" });

        submit(new File(["x"], "model.glb"));

        expect(await screen.findByText("Asset created without its file")).toBeInTheDocument();
        expect(screen.getByRole("link", { name: "Model" })).toHaveAttribute(
            "href",
            "#/databases/db-1/assets/iasset-1"
        );
        expect(screen.getByRole("link", { name: "Upload files now" })).toHaveAttribute(
            "href",
            "#/databases/db-1/assets/iasset-1/uploads"
        );
    });

    it("names the empty asset with the reason when the session create stays unavailable (W6-D2)", async () => {
        AssetUploadService.createAsset.mockResolvedValue({ assetId: "iasset-1", message: "ok" });
        // What the bounded create throws after its few attempts.
        handOverToQueue.mockRejectedValue(
            Object.assign(new Error("The upload session could not be created"), { status: 503 })
        );

        submit(new File(["x"], "model.glb"));

        expect(await screen.findByText("Asset created without its file")).toBeInTheDocument();
        expect(screen.getByTestId("orphan-asset-alert")).toHaveTextContent(
            "The upload session could not be created"
        );
        expect(screen.queryByText(/Creating asset/)).toBeNull();
    });

    it("keeps /ingest-asset when upload sessions are off", async () => {
        sessionsEnabled.mockReturnValue(false);
        ingestAsset.mockResolvedValue([false, "refused"]);

        submit(new File(["x"], "model.glb"));

        expect(await screen.findByText(/could not be started: refused/)).toBeInTheDocument();
        expect(AssetUploadService.createAsset).not.toHaveBeenCalled();
        expect(handOverToQueue).not.toHaveBeenCalled();
    });
});
