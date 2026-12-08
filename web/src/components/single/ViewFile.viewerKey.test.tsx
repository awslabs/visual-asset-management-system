/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The file page remounts its viewer when the file changes, including inside one asset version.
 *
 * A viewer loads its file asynchronously (a presigned URL request, then a download) and does not
 * cancel that work when its `files` prop changes. The page keys `DynamicViewer` so a different file
 * mounts a fresh viewer and the previous one's pending work lands on an unmounted component. The key
 * carried the asset version but not the file, so moving between two files of the same asset version
 * kept the viewer mounted, and a slow response for the first file could still be applied after the
 * second was selected.
 */

import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";

let mockLocation: { pathname: string; search: string; state: unknown };

jest.mock("react-router", () => ({
    ...jest.requireActual("react-router"),
    useLocation: () => mockLocation,
    useNavigate: () => jest.fn(),
    useParams: () => ({ databaseId: "db1", assetId: "asset1" }),
}));

jest.mock("../../services/APIService", () => ({
    fetchAssetWithStatus: jest.fn().mockResolvedValue([
        true,
        {
            assetId: "asset1",
            databaseId: "db1",
            assetName: "Seeded Asset",
            isDistributable: true,
        },
    ]),
    fetchFileInfo: jest.fn(),
}));
jest.mock("../../services/FileOperationsService", () => ({ archiveFile: jest.fn() }));
jest.mock("../metadata/FileMetadata", () => ({ __esModule: true, default: () => null }));
jest.mock("../filemanager/components/FileVersionsTable", () => ({
    FileVersionsTable: () => null,
}));
// The registry pulls in Vite's import.meta.glob; ViewFile uses only the ViewerMode type from it, and
// the compare-mode lookups are stubbed to "visualize only" so the toggle stays out of this test.
jest.mock("../../visualizerPlugin/core/PluginRegistry", () => ({}));
jest.mock("../../visualizerPlugin/core/useViewerRegistryReady", () => ({
    useViewerRegistryReady: () => true,
}));
jest.mock("../../visualizerPlugin/core/viewableExtensions", () => ({
    availableModesForFiles: () => ({ visualize: true, compare: false }),
}));

// The registry pulls in Vite's import.meta.glob, which jest cannot load; only types are used here.
jest.mock("../../visualizerPlugin/core/PluginRegistry", () => ({}));
jest.mock("../../visualizerPlugin/core/viewableExtensions", () => ({
    availableModesForFiles: () => ({ visualize: true, compare: false }),
}));
jest.mock("../../visualizerPlugin/core/useViewerRegistryReady", () => ({
    useViewerRegistryReady: () => true,
}));

const mockMounts: string[] = [];
jest.mock("../../visualizerPlugin/components/DynamicViewer", () => {
    // eslint-disable-next-line @typescript-eslint/no-require-imports
    const ReactInMock = require("react");
    const MockDynamicViewer = (props: { files: { key: string }[] }) => {
        const firstKey = props.files[0]?.key;
        ReactInMock.useEffect(() => {
            mockMounts.push(firstKey);
            // Mount-only: the effect records which file each viewer instance was mounted for
            // eslint-disable-next-line react-hooks/exhaustive-deps
        }, []);
        return <div data-testid="viewer">{firstKey}</div>;
    };
    return { __esModule: true, default: MockDynamicViewer };
});

// eslint-disable-next-line @typescript-eslint/no-require-imports
const ViewFile = require("./ViewFile").default;

const fileState = (key: string, versionId: string, assetVersionId?: string) => ({
    filename: key.split("/").pop(),
    key,
    isDirectory: false,
    versionId,
    assetVersionId,
});

const at = (state: unknown) => {
    mockLocation = { pathname: "/databases/db1/assets/asset1/file", search: "", state };
};

beforeEach(() => {
    mockMounts.length = 0;
});

/** Renders the page and waits for the asset fetch to settle the view type, so later mounts are the file's. */
const renderSettled = async () => {
    // eslint-disable-next-line @typescript-eslint/no-require-imports
    const { fetchAssetWithStatus } = require("../../services/APIService");
    const view = render(<ViewFile />);
    await waitFor(() => expect(fetchAssetWithStatus).toHaveBeenCalled());
    await act(async () => {
        await Promise.resolve();
    });
    await waitFor(() => expect(screen.getByTestId("viewer")).toBeInTheDocument());
    return { ...view, mountsBefore: mockMounts.length };
};

describe("ViewFile first mount", () => {
    it("mounts the viewer once, only after the asset lookup has answered", async () => {
        // eslint-disable-next-line @typescript-eslint/no-require-imports
        const { fetchAssetWithStatus } = require("../../services/APIService");
        let answer!: (value: unknown) => void;
        fetchAssetWithStatus.mockImplementationOnce(
            () =>
                new Promise((resolve) => {
                    answer = resolve;
                })
        );
        at(fileState("/models/a.glb", "s3-a", "3"));
        render(<ViewFile />);
        await act(async () => {
            await Promise.resolve();
        });
        // The lookup is still pending: no viewer yet, so nothing started downloading.
        expect(screen.queryByTestId("viewer")).not.toBeInTheDocument();
        expect(mockMounts).toEqual([]);

        await act(async () => {
            answer([
                true,
                { assetId: "asset1", databaseId: "db1", assetName: "A", isDistributable: true },
            ]);
        });
        await waitFor(() => expect(screen.getByTestId("viewer")).toBeInTheDocument());
        expect(mockMounts).toEqual(["/models/a.glb"]);
    });
});

describe("ViewFile viewer key", () => {
    it("mounts a new viewer for another file of the same asset version", async () => {
        at(fileState("/models/a.glb", "s3-a", "3"));
        const { rerender, mountsBefore } = await renderSettled();
        expect(screen.getByTestId("viewer")).toHaveTextContent("/models/a.glb");

        at(fileState("/models/b.glb", "s3-b", "3"));
        rerender(<ViewFile />);
        await waitFor(() =>
            expect(screen.getByTestId("viewer")).toHaveTextContent("/models/b.glb")
        );

        expect(mockMounts.slice(mountsBefore)).toEqual(["/models/b.glb"]);
    });

    it("mounts a new viewer for another file outside an asset version", async () => {
        at(fileState("/models/a.glb", "s3-a"));
        const { rerender, mountsBefore } = await renderSettled();

        at(fileState("/models/b.glb", "s3-b"));
        rerender(<ViewFile />);
        await waitFor(() =>
            expect(screen.getByTestId("viewer")).toHaveTextContent("/models/b.glb")
        );

        expect(mockMounts.slice(mountsBefore)).toEqual(["/models/b.glb"]);
    });

    it("keeps the viewer mounted while the same file re-renders", async () => {
        at(fileState("/models/a.glb", "s3-a", "3"));
        const { rerender, mountsBefore } = await renderSettled();

        at(fileState("/models/a.glb", "s3-a", "3"));
        rerender(<ViewFile />);
        await act(async () => {
            await Promise.resolve();
        });

        expect(screen.getByTestId("viewer")).toHaveTextContent("/models/a.glb");
        expect(mockMounts.slice(mountsBefore)).toEqual([]);
    });
});
