/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * What the upload page offers when the server refuses the upload initialization (#1386).
 *
 * A 400 is a refusal: the same request fails the same way, so the page shows the server's reason,
 * names the refused files from the positions the server returns (as plain text, from the page's own
 * file list), and offers Skip and Continue but no Retry Initialization. A failure that may pass on a
 * second try (here a 504, which the initialization does not retry on its own) still offers Retry.
 *
 * The real UploadManager runs here against a mocked service layer.
 */

import React from "react";
import { render, screen, waitFor, fireEvent, within } from "@testing-library/react";
import UploadManager from "./UploadManager";
import AssetUploadService from "../../services/AssetUploadService";

jest.mock("../../services/AssetUploadService", () => ({
    __esModule: true,
    default: {
        initializeUpload: jest.fn(),
        uploadPart: jest.fn(),
        completeUpload: jest.fn(),
    },
}));
jest.mock("./hooks/useAssetOperations", () => ({
    useAssetOperations: () => ({
        createAsset: jest.fn(),
        addMetadata: jest.fn(),
        createAssetLinks: jest.fn(),
    }),
}));

const service = AssetUploadService as unknown as {
    initializeUpload: jest.Mock;
    uploadPart: jest.Mock;
    completeUpload: jest.Mock;
};

// A name holding markup, to show the page renders a name as text and never as an element.
const MARKUP_KEY = "/<img src=x onerror=alert(1)>.exe";
const KEYS = ["/model.glb", "/setup.exe", "/notes.txt", MARKUP_KEY];
const REFUSAL =
    "Files contain an unsupported file extension: 2 files use .exe, which uploads do not accept. " +
    "Remove these files from the upload, or rename a file whose extension is wrong, then start " +
    "the upload again.";

function fileItem(index: number, key: string) {
    const name = key.slice(1);
    return {
        index,
        name,
        relativePath: key,
        size: 4,
        handle: new File(["abcd"], name),
        status: "Queued",
        progress: 0,
        loaded: 0,
        total: 4,
    } as any;
}

function mount() {
    const onUploadComplete = jest.fn();
    render(
        <UploadManager
            assetDetail={{ assetId: "asset-1", databaseId: "db-1" } as any}
            metadata={{}}
            fileItems={KEYS.map((key, index) => fileItem(index, key))}
            onUploadComplete={onUploadComplete}
            onError={jest.fn()}
            isExistingAsset={true}
        />
    );
    return onUploadComplete;
}

function httpError(status: number, message: string, body?: any) {
    return Object.assign(new Error(message), { status, body });
}

describe("UploadManager refused initialization", () => {
    beforeEach(() => {
        jest.resetAllMocks();
        jest.spyOn(console, "log").mockImplementation(() => undefined);
        jest.spyOn(console, "warn").mockImplementation(() => undefined);
        jest.spyOn(console, "error").mockImplementation(() => undefined);
    });

    afterEach(() => {
        jest.restoreAllMocks();
    });

    it("shows the reason and the refused files, and offers no retry", async () => {
        service.initializeUpload.mockRejectedValue(
            httpError(400, `VAMS General Error: ${REFUSAL}`, {
                message: `VAMS General Error: ${REFUSAL}`,
                refusedFileIndexes: [1, 3],
            })
        );

        mount();

        expect(await screen.findByText(REFUSAL)).toBeInTheDocument();
        expect(screen.queryByText(/Sequence 1 initialization failed/)).not.toBeInTheDocument();
        expect(screen.queryByText(/VAMS General Error/)).not.toBeInTheDocument();
        expect(screen.getByText(/retrying it would fail the same way/)).toBeInTheDocument();

        const refused = screen.getByRole("list", { name: "Refused files" });
        const names = within(refused)
            .getAllByRole("listitem")
            .map((item) => item.textContent);
        expect(names).toEqual(["/setup.exe", MARKUP_KEY]);
        // The markup in a name is text: no element was made from it.
        expect(refused.querySelector("img")).toBeNull();
        // A name with no spaces (up to the 1024-byte key limit) wraps inside the container.
        expect(refused).toHaveStyle({ overflowWrap: "anywhere" });

        expect(screen.queryByRole("button", { name: "Retry Initialization" })).toBeNull();
        expect(screen.getByRole("button", { name: "Skip and Continue" })).toBeInTheDocument();
        expect(service.initializeUpload).toHaveBeenCalledTimes(1);
    });

    it("still finishes as failed through Skip and Continue", async () => {
        service.initializeUpload.mockRejectedValue(
            httpError(400, `VAMS General Error: ${REFUSAL}`, {
                message: `VAMS General Error: ${REFUSAL}`,
                refusedFileIndexes: [1, 3],
            })
        );

        const onUploadComplete = mount();
        fireEvent.click(await screen.findByRole("button", { name: "Skip and Continue" }));

        await waitFor(() => expect(onUploadComplete).toHaveBeenCalledTimes(1));
        expect(onUploadComplete.mock.calls[0][0].overallSuccess).toBe(false);
        expect(service.uploadPart).not.toHaveBeenCalled();
    });

    it("offers a retry for a failure that may pass on a second try", async () => {
        service.initializeUpload.mockRejectedValue(httpError(504, "Gateway Timeout"));

        mount();

        expect(
            await screen.findByRole("button", { name: "Retry Initialization" })
        ).toBeInTheDocument();
        expect(screen.getByRole("button", { name: "Skip and Continue" })).toBeInTheDocument();
        expect(screen.queryByText(/retrying it would fail the same way/)).not.toBeInTheDocument();
    });
});
