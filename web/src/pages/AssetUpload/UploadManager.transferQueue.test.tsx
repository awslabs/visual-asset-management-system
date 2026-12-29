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
import { render, screen, waitFor, within } from "@testing-library/react";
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
let mockItems: any[] = [];
let mockPageAllowed = false;
jest.mock("../../hooks/useWebRouteAllowed", () => ({
    useWebRouteAllowed: () => mockPageAllowed,
}));
let mockSessionsOn = true;
jest.mock("../../transfers", () => ({
    useTransferSnapshot: () => ({ items: mockItems }),
    uploadSessionsEnabled: () => mockSessionsOn,
}));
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
    beforeEach(() => {
        jest.clearAllMocks();
        mockItems = [];
        mockPageAllowed = false;
        mockSessionsOn = true;
    });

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

describe("UploadManager steps while the queue holds the upload (S3-10)", () => {
    const queuedItem = (state: string, doneFiles: number) => ({
        id: "t1",
        state,
        files: [
            {
                relativeKey: "a.bin",
                sizeBytes: 100,
                state: doneFiles > 0 ? "done" : "uploading",
                bytesDone: doneFiles > 0 ? 100 : 25,
            },
            {
                relativeKey: "b.bin",
                sizeBytes: 100,
                state: doneFiles > 1 ? "done" : "uploading",
                bytesDone: doneFiles > 1 ? 100 : 25,
            },
        ],
    });

    async function mountQueued() {
        handOver.mockResolvedValue({ kind: "queued", id: "t1" });
        const done = mount([fileItem(0, "a.bin"), fileItem(1, "b.bin")]);
        await waitFor(() => expect(done).toHaveBeenCalled());
    }

    it("shows Handed to the Transfers queue with a live count, never 0/0 parts or Completed", async () => {
        mockItems = [queuedItem("active", 1)];
        await mountQueued();
        const step = await screen.findByTestId("queued-transfer-step");
        expect(step.textContent).toContain("Handed to the Transfers queue");
        expect(step.textContent).toContain("1 of 2 files complete");
        expect(step.textContent).toContain("Transfers in the top bar");
        expect(screen.queryByText(/parts completed/)).toBeNull();
        expect(screen.queryByText("Upload Initialization")).toBeNull();
        expect(screen.queryByText("Upload Completion")).toBeNull();
        expect(screen.queryByText("Completed")).toBeNull();
    });

    it("says Completed only when the queue's upload succeeded", async () => {
        mockItems = [queuedItem("succeeded", 2)];
        await mountQueued();
        const step = await screen.findByTestId("queued-transfer-step");
        expect(step.textContent).toContain("Completed");
        expect(step.textContent).toContain("2 of 2 files complete");
    });

    it("names a failed or expired upload instead of a Completed mark", async () => {
        mockItems = [queuedItem("failed", 0)];
        await mountQueued();
        expect((await screen.findByTestId("queued-transfer-step")).textContent).toContain(
            "Needs attention in Transfers"
        );
    });

    it("links to the Transfers page only when the API allows the route", async () => {
        mockItems = [queuedItem("active", 0)];
        await mountQueued();
        const step = await screen.findByTestId("queued-transfer-step");
        expect(within(step).queryByRole("link")).toBeNull();
    });

    it("shows the link once the route is allowed", async () => {
        mockPageAllowed = true;
        mockItems = [queuedItem("active", 0)];
        await mountQueued();
        const step = await screen.findByTestId("queued-transfer-step");
        expect(within(step).getByRole("link", { name: "Open Transfers page" })).toHaveAttribute(
            "href",
            "#/transfers/"
        );
    });

    it("keeps the step readable when the user has dismissed the row", async () => {
        mockItems = [];
        await mountQueued();
        const step = await screen.findByTestId("queued-transfer-step");
        expect(step.textContent).toContain("Handed to the Transfers queue");
        expect(step.textContent).toContain("0 of 2 files complete");
    });
});

describe("UploadManager before the hand-over to the queue (D9)", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        mockItems = [];
        mockPageAllowed = false;
        mockSessionsOn = true;
    });

    it("shows the queue's step from the first frame, never 0/0 parts completed", async () => {
        let settle: (value: unknown) => void = () => undefined;
        handOver.mockReturnValue(new Promise((resolve) => (settle = resolve)));
        const done = mount([fileItem(0, "a.bin"), fileItem(1, "b.bin")]);
        const step = screen.getByTestId("queued-transfer-step");
        expect(step.textContent).toContain("Handing the files to the Transfers queue");
        expect(step.textContent).toContain("0 of 2 files complete");
        expect(screen.queryByText(/parts completed/)).toBeNull();
        expect(screen.queryByText("Upload Initialization")).toBeNull();
        settle({ kind: "queued", id: "t1" });
        await waitFor(() => expect(done).toHaveBeenCalled());
        expect((await screen.findByTestId("queued-transfer-step")).textContent).toContain(
            "Handed to the Transfers queue"
        );
        expect(screen.queryByText(/parts completed/)).toBeNull();
    });

    it("shows the direct upload's rows once the queue answers legacy", async () => {
        handOver.mockResolvedValue({ kind: "legacy", reason: "denied" });
        service.initializeUpload.mockRejectedValue(
            Object.assign(new Error("stop here"), { status: 400 })
        );
        mount([fileItem(0, "a.bin")]);
        await waitFor(() => expect(service.initializeUpload).toHaveBeenCalled());
        expect(await screen.findByText("Upload Initialization")).toBeTruthy();
        expect(screen.queryByTestId("queued-transfer-step")).toBeNull();
    });

    it("keeps the direct rows when sessions are off", () => {
        mockSessionsOn = false;
        handOver.mockReturnValue(new Promise(() => undefined));
        mount([fileItem(0, "a.bin")]);
        expect(screen.getByText("Upload Initialization")).toBeTruthy();
        expect(screen.queryByTestId("queued-transfer-step")).toBeNull();
    });

    it("keeps the direct rows when the asset preview image goes the direct way", () => {
        handOver.mockReturnValue(new Promise(() => undefined));
        mount([fileItem(0, "a.bin"), fileItem(99999, "preview.png")]);
        expect(screen.getByText("Upload Initialization")).toBeTruthy();
    });
});
