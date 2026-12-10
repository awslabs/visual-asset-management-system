/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The viewer resolves the files a model references within the asset's own folder, read from the asset's
 * stored location, not from the asset id (#2087). The folder is `{assetId}/` only at the root of an
 * `{assetId}` registration; under a base prefix it is `team1/{assetId}/`, on the database layout
 * `{databaseId}/{assetId}/`. The model loader is stubbed to capture the resolver the viewer hands it.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import ThreeJSViewerComponent from "./ThreeJSViewerComponent";
import { downloadAsset, fetchAsset } from "../../../services/APIService";
import { clearPresignedUrlCache } from "../../core/presignedFetch";
import { loadWithDependencies } from "./utils/dependencyLoading";

jest.mock("../../../services/appCache", () => ({
    appCache: { getItem: jest.fn(() => ({ api: "https://api.example.test/" })) },
}));
jest.mock("../../../utils/authTokenUtils", () => ({
    getDualAuthorizationHeader: jest.fn(() => Promise.resolve("Bearer test")),
}));
jest.mock("../../../services/APIService", () => ({
    downloadAsset: jest.fn(),
    fetchAsset: jest.fn(),
}));
jest.mock("./dependencies", () => ({
    ThreeJSDependencyManager: {
        loadThreeJS: jest.fn(() => Promise.resolve()),
        cleanup: jest.fn(),
    },
}));
jest.mock("./MouseControls", () => ({ MouseControls: jest.fn() }));
jest.mock("./ThreeJSPanel", () => () => null);
jest.mock("../../components/LoadingSpinner", () => () => null);
jest.mock("./utils/sceneLighting", () => ({
    applySceneLighting: jest.fn(),
    applySceneEnvironment: jest.fn(() => ({ dispose: jest.fn() })),
}));
jest.mock("./utils/dependencyLoading", () => ({
    ...jest.requireActual("./utils/dependencyLoading"),
    loadWithDependencies: jest.fn(),
}));

const mockedLoad = loadWithDependencies as jest.MockedFunction<typeof loadWithDependencies>;

function installFakeThree(): void {
    (window as any).THREE = {
        Scene: class {
            background: any = null;
            add = jest.fn();
        },
        Color: class {},
        PerspectiveCamera: class {
            position = { set: jest.fn() };
        },
        WebGLRenderer: class {
            domElement = document.createElement("canvas");
            setSize = jest.fn();
            setPixelRatio = jest.fn();
            dispose = jest.fn();
        },
    };
}

/** Renders the viewer on `fileKey` and returns how its resolver reads two references. */
async function resolveFrom(fileKey: string, location: string | null) {
    (fetchAsset as jest.Mock).mockResolvedValue(
        location === null ? false : { assetId: "asset-1", assetLocation: { Key: location } }
    );
    render(
        <ThreeJSViewerComponent
            assetId="asset-1"
            databaseId="db-1"
            assetKey={fileKey}
            viewerMode="wide"
            onViewerModeChange={jest.fn()}
        />
    );
    await screen.findByText(/stop after resolving/);
    expect(mockedLoad).toHaveBeenCalledTimes(1);
    const { resolver, fileKey: base } = mockedLoad.mock.calls[0][0];
    return {
        beside: resolver.normalize("../tex.png", base),
        above: resolver.normalize("../../x.png", base),
    };
}

describe("ThreeJSViewerComponent: references resolve within the asset's folder (#2087)", () => {
    const originalFetch = global.fetch;

    beforeEach(() => {
        installFakeThree();
        clearPresignedUrlCache();
        (downloadAsset as jest.Mock).mockReset();
        (downloadAsset as jest.Mock).mockImplementation(async ({ key }: { key: string }) => [
            true,
            `https://bucket.s3.example.test/${key}?X-Amz-Signature=sig`,
        ]);
        (fetchAsset as jest.Mock).mockReset();
        mockedLoad.mockReset();
        mockedLoad.mockRejectedValue(new Error("stop after resolving"));
        global.fetch = jest.fn(() =>
            Promise.resolve({ ok: true, arrayBuffer: () => Promise.resolve(new ArrayBuffer(8)) })
        ) as any;
        jest.spyOn(console, "log").mockImplementation(() => undefined);
        jest.spyOn(console, "error").mockImplementation(() => undefined);
    });

    afterEach(() => {
        global.fetch = originalFetch;
        delete (window as any).THREE;
        jest.restoreAllMocks();
    });

    it.each([
        ["under a base prefix", "team1/asset-1/"],
        ["on the {databaseId}/{assetId} layout", "db-1/asset-1/"],
    ])("reads the model's path in the asset %s", async (_label, location) => {
        const { beside, above } = await resolveFrom(`${location}models/part.obj`, location);

        expect(beside).toEqual({ kind: "key", key: "tex.png" });
        expect(above).toEqual({ kind: "rejected", reason: "outside-asset" });
        expect(fetchAsset).toHaveBeenCalledWith(
            expect.objectContaining({ databaseId: "db-1", assetId: "asset-1" })
        );
    });

    it("[control] reads it the same way at the root of an {assetId} registration", async () => {
        const { beside, above } = await resolveFrom("asset-1/models/part.obj", "asset-1/");

        expect(beside).toEqual({ kind: "key", key: "tex.png" });
        expect(above).toEqual({ kind: "rejected", reason: "outside-asset" });
    });
});
