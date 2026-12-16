/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The opened USD file keeps its path in the asset in the viewer's file system, so the USD runtime
 * finds every file the viewer stored for a reference that stays in the asset, at, below or above the
 * file's folder (#2141). A reference that leaves the asset is not requested, and no path the runtime
 * opens is left empty for it to fetch from the web origin.
 *
 * The USD module is a stand-in with an in-memory file system. Its driver opens the stage the way the
 * runtime does: it resolves each reference against the folder of the layer that holds it in that file
 * system (a POSIX path), reads a file it holds, and fetches a path it does not hold from the page's
 * origin, reporting `Could not open asset @<path>@ for reference introduced by @<layer>@`. That is
 * what made the viewer request `/main.usda` and the web origin request `/parts/part.usda` on a
 * test deployment.
 */

import React from "react";
import path from "path";
import { act, render, screen } from "@testing-library/react";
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

const S3 = "https://bucket.s3.example.test/";

let nextUuid = 1;

class FakeVector3 {
    x = 1;
    y = 1;
    z = 1;
    set() {
        return this;
    }
}

class FakeBox3 {
    union() {
        return this;
    }
    setFromObject() {
        return this;
    }
    getSize() {
        return new FakeVector3();
    }
    getCenter() {
        return new FakeVector3();
    }
}

class FakeObject3D {
    uuid = `object-${nextUuid++}`;
    type = "Group";
    name = "";
    visible = true;
    userData: Record<string, any> = {};
    children: any[] = [];
    position: any = undefined;
    rotation: any = { x: 0, y: 0, z: 0 };
    add(child: any) {
        this.children.push(child);
    }
    traverse(callback: (obj: any) => void) {
        callback(this);
        this.children.forEach((child) => child.traverse(callback));
    }
}

class FakeLight extends FakeObject3D {
    type = "Light";
    position = new FakeVector3();
}

const fakeThree = {
    Scene: class extends FakeObject3D {
        type = "Scene";
        background: any = null;
    },
    Group: FakeObject3D,
    Color: class {},
    AmbientLight: FakeLight,
    DirectionalLight: FakeLight,
    Box3: FakeBox3,
    Vector3: FakeVector3,
    Vector2: class {
        x = 0;
        y = 0;
    },
    Raycaster: class {
        setFromCamera = jest.fn();
        intersectObjects = jest.fn(() => []);
    },
    PerspectiveCamera: class {
        fov = 60;
        aspect = 1;
        near = 0.1;
        far = 1000;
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

// The stand-in runtime's file system: file path -> bytes, and the folders created.
const files = new Map<string, Uint8Array>();
const folders = new Set<string>(["/"]);
const fsPath = (...parts: string[]) => path.posix.normalize(`/${parts.join("/")}`);
// The paths the driver opened, and its error output (the module's printErr).
let opened: string[] = [];
let printErr: (text: string) => void = () => undefined;

/** Opens `layer` as the runtime does, then every layer it references, each once. */
const openLayer = (layer: string, introducedBy: string, seen: Set<string>) => {
    if (seen.has(layer)) return;
    seen.add(layer);
    const content = files.get(layer);
    if (content === undefined) {
        // The runtime fetches a path its file system does not hold, from the page's origin.
        global.fetch(layer);
    }
    if (!content || content.byteLength === 0) {
        printErr(
            `Could not open asset @${layer}@ for reference introduced by @${introducedBy}@<1>\n`
        );
        return;
    }
    const text = new TextDecoder().decode(content);
    for (const match of Array.from(text.matchAll(/@([^@\s]+)@/g))) {
        openLayer(path.posix.resolve(path.posix.dirname(layer), match[1]), layer, seen);
    }
};

const fakeUsdModule = {
    FS_createPath: jest.fn((parent: string, part: string) => {
        folders.add(fsPath(parent, part));
    }),
    FS_createDataFile: jest.fn((folder: string, name: string, data: Uint8Array) => {
        files.set(fsPath(folder, name), data);
    }),
    FS_analyzePath: jest.fn((target: string) => {
        const normalized = fsPath(target);
        const isFolder = folders.has(normalized);
        return { exists: files.has(normalized) || isFolder, object: { isFolder } };
    }),
    FS_readdir: jest.fn(() => []),
    FS_unlink: jest.fn((target: string) => files.delete(fsPath(target))),
    FS_rmdir: jest.fn(),
    HdWebSyncDriver: class {
        isDeleted = false;
        Draw = jest.fn();
        SetTime = jest.fn();
        constructor(_renderInterface: unknown, stagePath: string) {
            opened.push(stagePath);
            openLayer(fsPath(stagePath), fsPath(stagePath), new Set());
        }
        delete() {
            this.isDeleted = true;
        }
        GetStage() {
            return {
                GetUpAxis: () => "y".charCodeAt(0),
                GetEndTimeCode: () => 0,
                GetTimeCodesPerSecond: () => 24,
            };
        }
    },
};

const MAIN = "main.usda";

/** Loads `mainKey` whose only reference is `reference` from an asset stored at `location`. */
const load = async (mainKey: string, reference: string, location: string) => {
    (fetchAsset as jest.Mock).mockResolvedValue({
        assetId: "asset-1",
        assetLocation: { Key: location },
    });
    global.fetch = jest.fn((url: string) =>
        Promise.resolve(
            String(url).startsWith(S3)
                ? {
                      ok: true,
                      arrayBuffer: () =>
                          Promise.resolve(
                              new TextEncoder().encode(
                                  String(url).includes(MAIN)
                                      ? `#usda 1.0\n(\n    subLayers = [@${reference}@]\n)\n`
                                      : "#usda 1.0\n"
                              ).buffer
                          ),
                  }
                : { ok: false, status: 403, arrayBuffer: () => Promise.resolve(new ArrayBuffer(0)) }
        )
    ) as any;

    render(
        <NeedleUSDViewerComponent
            assetId="asset-1"
            databaseId="db-1"
            assetKey={mainKey}
            viewerMode="collapse"
            onViewerModeChange={jest.fn()}
        />
    );
    for (let step = 0; step < 12; step++) {
        await act(async () => {
            await jest.advanceTimersByTimeAsync(1000);
        });
    }

    return {
        keys: (downloadAsset as jest.Mock).mock.calls.map(([request]) => request.key),
        // Every request that did not go to the bucket went to the web origin.
        webOriginRequests: (global.fetch as jest.Mock).mock.calls
            .map(([url]) => String(url))
            .filter((url) => !url.startsWith(S3)),
    };
};

const unresolvedNotice = () => screen.queryByText(/dependencies could not be resolved/);

// Both layouts, at the bucket root and under a base prefix.
const LOCATIONS: Array<[string, string]> = [
    ["{assetId} at the bucket root", "asset-1/"],
    ["{assetId} under a base prefix", "team1/asset-1/"],
    ["{databaseId}/{assetId} at the bucket root", "db-1/asset-1/"],
    ["{databaseId}/{assetId} under a base prefix", "team1/db-1/asset-1/"],
];

describe("NeedleUSDViewerComponent: references above the opened file's folder (#2141)", () => {
    const originalFetch = global.fetch;
    const originalSharedArrayBuffer = (global as any).SharedArrayBuffer;

    beforeEach(() => {
        jest.useFakeTimers();
        clearPresignedUrlCache();
        files.clear();
        folders.clear();
        folders.add("/");
        opened = [];
        (downloadAsset as jest.Mock).mockReset();
        (downloadAsset as jest.Mock).mockImplementation(async ({ key }: { key: string }) => [
            true,
            `${S3}${key}?X-Amz-Signature=sig`,
        ]);
        (fetchAsset as jest.Mock).mockReset();
        (global as any).__fakeUsdBundle = {
            THREE: fakeThree,
            ThreeRenderDelegateInterface: class {},
            getUsdModule: jest.fn((args: any) => {
                printErr = args?.printErr || (() => undefined);
                return Promise.resolve(fakeUsdModule);
            }),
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

    describe.each(LOCATIONS)("on %s", (_label, location) => {
        it("opens the file at its path in the asset and resolves a ../ reference that stays in the asset", async () => {
            const { keys, webOriginRequests } = await load(
                `${location}scene/${MAIN}`,
                "../parts/part.usda",
                location
            );

            expect(opened).toEqual([`/file_0/scene/${MAIN}`]);
            expect(keys).toEqual([`${location}scene/${MAIN}`, "/parts/part.usda"]);
            expect(files.has("/file_0/parts/part.usda")).toBe(true);
            expect(webOriginRequests).toEqual([]);
            expect(unresolvedNotice()).toBeNull();
        });

        it("resolves a reference below the opened file's folder", async () => {
            const { keys, webOriginRequests } = await load(
                `${location}scene/${MAIN}`,
                "./parts/part.usda",
                location
            );

            expect(keys).toEqual([`${location}scene/${MAIN}`, "/scene/parts/part.usda"]);
            expect(webOriginRequests).toEqual([]);
            expect(unresolvedNotice()).toBeNull();
        });

        it("does not follow a reference that leaves the asset, and sends nothing to the web origin", async () => {
            const { keys, webOriginRequests } = await load(
                `${location}scene/${MAIN}`,
                "../../outside.usda",
                location
            );

            // Neither the file the reference names nor one in the asset is requested.
            expect(keys).toEqual([`${location}scene/${MAIN}`]);
            expect(webOriginRequests).toEqual([]);
            expect(unresolvedNotice()).toHaveTextContent("1 dependencies could not be resolved");
        });

        it("does not follow an absolute reference, and sends nothing to the web origin", async () => {
            const { keys, webOriginRequests } = await load(
                `${location}scene/${MAIN}`,
                "/parts/part.usda",
                location
            );

            expect(keys).toEqual([`${location}scene/${MAIN}`]);
            expect(webOriginRequests).toEqual([]);
        });

        it("[control] resolves a reference beside a file at the asset's root", async () => {
            const { keys, webOriginRequests } = await load(
                `${location}${MAIN}`,
                "./parts/part.usda",
                location
            );

            expect(opened).toEqual([`/file_0/${MAIN}`]);
            expect(keys).toEqual([`${location}${MAIN}`, "/parts/part.usda"]);
            expect(webOriginRequests).toEqual([]);
            expect(unresolvedNotice()).toBeNull();
        });
    });

    it("sends nothing to the web origin for a dependency the asset does not hold", async () => {
        (downloadAsset as jest.Mock).mockImplementation(async ({ key }: { key: string }) =>
            key.includes("missing")
                ? [false, "The file was not found.", 404]
                : [true, `${S3}${key}?X-Amz-Signature=sig`]
        );

        const { keys, webOriginRequests } = await load(
            `team1/db-1/asset-1/scene/${MAIN}`,
            "../parts/missing.usda",
            "team1/db-1/asset-1/"
        );

        expect(keys).toEqual([`team1/db-1/asset-1/scene/${MAIN}`, "/parts/missing.usda"]);
        expect(webOriginRequests).toEqual([]);
    });
});
