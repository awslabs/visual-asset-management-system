/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * A reference in a USD file resolves against the file's path in its asset, read from the asset's
 * location, not from the asset id (#2087). The asset's folder is `{assetId}/` only at the root of an
 * `{assetId}` registration; under a base prefix it is `team1/{assetId}/`, on the database layout
 * `{databaseId}/{assetId}/`. A reference that climbs to the asset's folder must name the file there,
 * and the file is stored in the viewer's file system at that path.
 *
 * The viewer runs over a stand-in USD module and three.js, as in its refusal tests.
 */

import React from "react";
import { act, render } from "@testing-library/react";
import NeedleUSDViewerComponent from "./NeedleUSDViewerComponent";
import { downloadAsset, fetchAsset } from "../../../services/APIService";
import { clearPresignedUrlCache } from "../../core/presignedFetch";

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
jest.mock("./MouseControls", () => ({
    MouseControls: jest.fn().mockImplementation(() => ({
        hasMoved: false,
        setTarget: jest.fn(),
        dispose: jest.fn(),
    })),
}));
jest.mock("./NeedleUSDMaterialLibrary", () => () => "Material library tab");
jest.mock("./NeedleUSDControls", () => () => "Controls tab");
jest.mock("./dependencies", () => ({
    NeedleUSDDependencyManager: {
        loadUSDViewer: jest.fn(() => Promise.resolve()),
        getUSDBundle: jest.fn(() => (global as any).__fakeUsdBundle),
        cleanup: jest.fn(),
    },
}));

class FakeObject3D {
    children: any[] = [];
    userData: Record<string, any> = {};
    add(child: any) {
        this.children.push(child);
    }
    traverse(callback: (obj: any) => void) {
        callback(this);
    }
}

const fakeThree = {
    Scene: class extends FakeObject3D {
        background: any = null;
    },
    Group: FakeObject3D,
    Color: class {},
    AmbientLight: FakeObject3D,
    DirectionalLight: class extends FakeObject3D {
        position = { set: jest.fn() };
    },
    Vector2: class {
        x = 0;
        y = 0;
    },
    Raycaster: class {},
    PerspectiveCamera: class {
        position = { set: jest.fn() };
        lookAt = jest.fn();
        updateProjectionMatrix = jest.fn();
    },
    WebGLRenderer: class {
        domElement = document.createElement("canvas");
        setSize = jest.fn();
        setPixelRatio = jest.fn();
        render = jest.fn();
        dispose = jest.fn();
    },
};

const fakeUsdModule = {
    FS_createPath: jest.fn(),
    FS_createDataFile: jest.fn(),
    FS_analyzePath: jest.fn(() => ({ exists: false })),
    FS_readdir: jest.fn(() => []),
    FS_unlink: jest.fn(),
    FS_rmdir: jest.fn(),
};

const SCENE = "scene.usda";

const viewer = (assetKey: string) => (
    <NeedleUSDViewerComponent
        assetId="asset-1"
        databaseId="db-1"
        assetKey={assetKey}
        viewerMode="collapse"
        onViewerModeChange={jest.fn()}
    />
);

const finishLoading = async () => {
    for (let step = 0; step < 6; step++) {
        await act(async () => {
            await jest.advanceTimersByTimeAsync(1000);
        });
    }
};

/** Loads `mainKey`, whose only reference is `reference`; returns the keys the viewer requested. */
const load = async (mainKey: string, reference: string, location: string | null) => {
    (fetchAsset as jest.Mock).mockResolvedValue(
        location === null ? false : { assetId: "asset-1", assetLocation: { Key: location } }
    );
    global.fetch = jest.fn((url: string) => {
        const text = String(url).includes(SCENE)
            ? `#usda 1.0\n(\n    subLayers = [@${reference}@]\n)\n`
            : "#usda 1.0\n";
        return Promise.resolve({
            ok: true,
            arrayBuffer: () => Promise.resolve(new TextEncoder().encode(text).buffer),
        });
    }) as any;

    render(viewer(mainKey));
    await finishLoading();

    return (downloadAsset as jest.Mock).mock.calls.map(([request]) => request.key);
};

/** The WASM directory the viewer stored `fileName` in, or undefined. */
const storedIn = (fileName: string) =>
    fakeUsdModule.FS_createDataFile.mock.calls.find((call: any[]) => call[1] === fileName)?.[0];

describe("NeedleUSDViewerComponent: references resolve against the asset's location (#2087)", () => {
    const originalFetch = global.fetch;
    const originalSharedArrayBuffer = (global as any).SharedArrayBuffer;

    beforeEach(() => {
        jest.useFakeTimers();
        clearPresignedUrlCache();
        (downloadAsset as jest.Mock).mockReset();
        (downloadAsset as jest.Mock).mockImplementation(async ({ key }: { key: string }) => [
            true,
            `https://bucket.s3.example.test/${key}?X-Amz-Signature=sig`,
        ]);
        (fetchAsset as jest.Mock).mockReset();
        fakeUsdModule.FS_createDataFile.mockClear();
        (global as any).__fakeUsdBundle = {
            THREE: fakeThree,
            ThreeRenderDelegateInterface: class {},
            getUsdModule: jest.fn(() => Promise.resolve(fakeUsdModule)),
        };
        (global as any).SharedArrayBuffer = originalSharedArrayBuffer ?? ArrayBuffer;
        jest.spyOn(console, "log").mockImplementation(() => undefined);
        jest.spyOn(console, "warn").mockImplementation(() => undefined);
        jest.spyOn(console, "error").mockImplementation(() => undefined);
    });

    afterEach(() => {
        jest.useRealTimers();
        global.fetch = originalFetch;
        (global as any).SharedArrayBuffer = originalSharedArrayBuffer;
        delete (global as any).__fakeUsdBundle;
        jest.restoreAllMocks();
    });

    // "up" climbs from the file's folder exactly to the asset's folder; one more ".." would leave the
    // asset, which the viewer does not follow (#2141, NeedleUSDViewerComponent.referencePaths.test).
    it.each([
        [
            "under a base prefix, in a folder",
            "team1/asset-1/models/sub/",
            "team1/asset-1/",
            "../../",
        ],
        ["under a base prefix, at the asset's root", "team1/asset-1/", "team1/asset-1/", "./"],
        [
            "on the {databaseId}/{assetId} layout, in a folder",
            "db-1/asset-1/models/sub/",
            "db-1/asset-1/",
            "../../",
        ],
        [
            "on the {databaseId}/{assetId} layout, at the asset's root",
            "db-1/asset-1/",
            "db-1/asset-1/",
            "./",
        ],
    ])(
        "a reference climbing to the asset's folder names the file there: %s",
        async (_label, folder, location, up) => {
            const keys = await load(`${folder}${SCENE}`, `${up}data/pot.usda`, location);

            expect(keys).toEqual([`${folder}${SCENE}`, "/data/pot.usda"]);
            expect(storedIn("pot.usda")).toBe("/file_0/data");
            expect(fetchAsset).toHaveBeenCalledWith(
                expect.objectContaining({ databaseId: "db-1", assetId: "asset-1" })
            );
        }
    );

    it("[control] resolves the same way at the root of an {assetId} registration", async () => {
        const keys = await load(`asset-1/models/sub/${SCENE}`, "../../data/pot.usda", "asset-1/");

        expect(keys).toEqual([`asset-1/models/sub/${SCENE}`, "/data/pot.usda"]);
        expect(storedIn("pot.usda")).toBe("/file_0/data");
    });

    it("requests a referenced file by its path in the asset, with its leading slash", async () => {
        // The asset at team1/asset-1/ holds its own folder team1/asset-1/. Without the "/" the
        // download route reads that path as the full key team1/asset-1/part.usda, another file.
        const keys = await load(
            `team1/asset-1/${SCENE}`,
            "./team1/asset-1/part.usda",
            "team1/asset-1/"
        );

        expect(keys).toEqual([`team1/asset-1/${SCENE}`, "/team1/asset-1/part.usda"]);
        expect(storedIn("part.usda")).toBe("/file_0/team1/asset-1");
    });

    it("[control] a reference beside the file keeps naming a key of the asset when the asset cannot be read", async () => {
        const keys = await load(`team1/asset-1/models/${SCENE}`, "./tex/pot.usda", null);

        expect(keys).toEqual([
            `team1/asset-1/models/${SCENE}`,
            "team1/asset-1/models/tex/pot.usda",
        ]);
    });
});
