/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The file page names the file it shows by its path in the asset, as the File Manager does. A page
 * opened from its link reads the file's details and keeps the path the API answered with
 * (`relativePath`), not the file's full key: every later request (the viewer's download, the file's
 * metadata and versions) then names the file inside the asset, whatever the asset's location key
 * holds. The full key of a file in an asset whose id holds two dots in a row ("..model/scene.glb") is
 * refused by the API's file-path validators (#2210).
 */

import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";

const ASSET = "..model";
let mockLocation: { pathname: string; search: string; state: unknown };

jest.mock("react-router", () => ({
    ...jest.requireActual("react-router"),
    useLocation: () => mockLocation,
    useNavigate: () => jest.fn(),
    useParams: () => ({ databaseId: "db1", assetId: "..model" }),
}));

jest.mock("../../services/APIService", () => ({
    fetchAssetWithStatus: jest
        .fn()
        .mockResolvedValue([
            true,
            { assetId: "..model", databaseId: "db1", assetName: "Model", isDistributable: true },
        ]),
    fetchFileInfo: jest.fn(),
}));
jest.mock("../../services/FileOperationsService", () => ({ archiveFile: jest.fn() }));

const mockSeen: Record<string, any[]> = {};
const record = (name: string, props: any) => {
    (mockSeen[name] = mockSeen[name] || []).push(props);
};
jest.mock("../metadata/FileMetadata", () => ({
    __esModule: true,
    default: (props: any) => {
        record("FileMetadata", props);
        return null;
    },
}));
jest.mock("../filemanager/components/FileVersionsTable", () => ({
    FileVersionsTable: (props: any) => {
        record("FileVersionsTable", props);
        return null;
    },
}));
jest.mock("../../visualizerPlugin/core/PluginRegistry", () => ({}));
jest.mock("../../visualizerPlugin/core/useViewerRegistryReady", () => ({
    useViewerRegistryReady: () => true,
}));
jest.mock("../../visualizerPlugin/core/viewableExtensions", () => ({
    availableModesForFiles: () => ({ visualize: true, compare: false }),
}));
jest.mock("../../visualizerPlugin/components/DynamicViewer", () => ({
    __esModule: true,
    default: (props: { files: { key: string }[] }) => {
        record("DynamicViewer", props);
        return <div data-testid="viewer">{props.files[0]?.key}</div>;
    },
}));

// eslint-disable-next-line @typescript-eslint/no-require-imports
const ViewFile = require("./ViewFile").default;

const lastProps = (name: string) => (mockSeen[name] || []).slice(-1)[0];

describe("ViewFile opened from its link", () => {
    beforeEach(() => {
        Object.keys(mockSeen).forEach((name) => delete mockSeen[name]);
        jest.spyOn(console, "log").mockImplementation(() => undefined);
        mockLocation = {
            pathname: `/databases/db1/assets/${ASSET}/file/${encodeURIComponent("/scene.glb")}`,
            search: "",
            state: null,
        };
        // eslint-disable-next-line @typescript-eslint/no-require-imports
        const { fetchFileInfo } = require("../../services/APIService");
        fetchFileInfo.mockResolvedValue([
            true,
            {
                fileName: "scene.glb",
                key: `${ASSET}/scene.glb`,
                relativePath: "/scene.glb",
                isFolder: false,
                size: 10,
                versions: [{ versionId: "v1", isLatest: true, lastModified: "2026-12-01" }],
            },
        ]);
    });
    afterEach(() => jest.restoreAllMocks());

    it("keeps the file's path in the asset for the viewer, its metadata and its versions", async () => {
        // eslint-disable-next-line @typescript-eslint/no-require-imports
        const { fetchFileInfo } = require("../../services/APIService");
        render(<ViewFile />);

        await waitFor(() => expect(screen.getByTestId("viewer")).toBeInTheDocument());
        await act(async () => {
            await Promise.resolve();
        });

        expect(fetchFileInfo.mock.calls[0][0]).toEqual(
            expect.objectContaining({ assetId: ASSET, fileKey: "/scene.glb" })
        );
        expect(screen.getByTestId("viewer")).toHaveTextContent("/scene.glb");
        expect(lastProps("DynamicViewer").files[0].key).toBe("/scene.glb");
        expect(lastProps("FileMetadata").prefix).toBe("/scene.glb");
        expect(lastProps("FileVersionsTable").filePath).toBe("/scene.glb");
        expect(JSON.stringify(mockSeen)).not.toContain(`${ASSET}/scene.glb`);
    });
});
