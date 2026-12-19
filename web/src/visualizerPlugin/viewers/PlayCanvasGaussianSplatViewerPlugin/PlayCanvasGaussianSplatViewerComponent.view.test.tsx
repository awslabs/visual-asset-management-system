/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The viewer displays the splat upright: PLY-space data rotated 180 degrees about Z. It opens at the
 * capture camera named in the `<stem>.cameras.json` file beside the splat, and frames the splat's
 * bounding box when there is no such file. The viewer runs over a stand-in PlayCanvas engine whose
 * splat asset is ready at once.
 */

import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import PlayCanvasGaussianSplatViewerComponent from "./PlayCanvasGaussianSplatViewerComponent";

const mockDownloadAsset = jest.fn();
jest.mock("../../../services/APIService", () => ({
    downloadAsset: (...args: any[]) => mockDownloadAsset(...args),
}));

const mockLoadPlayCanvas = jest.fn();
jest.mock("./dependencies", () => ({
    PlayCanvasGaussianSplatDependencyManager: { loadPlayCanvas: () => mockLoadPlayCanvas() },
}));

jest.mock("./components/Controls", () => () => "Controls tab");
jest.mock("./components/SplatInfo", () => () => "Splat info tab");
jest.mock("./components/RenderSettings", () => () => "Render settings tab");

const entities: Record<string, any> = {};

const makePlayCanvas = () => {
    class Vec3 {
        x: number;
        y: number;
        z: number;
        constructor(x = 0, y = 0, z = 0) {
            this.x = x;
            this.y = y;
            this.z = z;
        }
        set(x: number, y: number, z: number) {
            this.x = x;
            this.y = y;
            this.z = z;
            return this;
        }
        add() {
            return this;
        }
        mulScalar() {
            return this;
        }
    }
    return {
        Application: jest.fn().mockImplementation((canvas: HTMLCanvasElement) => ({
            scene: { clusteredLightingEnabled: true },
            autoRender: false,
            graphicsDevice: { canvas, maxPixelRatio: 1, setResolution: jest.fn() },
            setCanvasFillMode: jest.fn(),
            setCanvasResolution: jest.fn(),
            root: { addChild: jest.fn() },
            assets: { add: jest.fn(), load: jest.fn() },
            once: jest.fn((_event: string, callback: () => void) => callback()),
            start: jest.fn(),
            destroy: jest.fn(),
        })),
        Mouse: jest.fn(),
        TouchDevice: jest.fn(),
        Keyboard: jest.fn(),
        Color: jest.fn(),
        Vec3,
        Entity: jest.fn().mockImplementation((name: string) => {
            const entity: any = {
                addComponent: jest.fn((type: string, options: any) => {
                    if (type === "camera") {
                        entity.camera = { fov: options.fov, farClip: 0, nearClip: 0 };
                    }
                    if (type === "gsplat") {
                        entity.gsplat = {
                            instance: {
                                meshInstance: {
                                    aabb: {
                                        center: new Vec3(1, 2, 3),
                                        halfExtents: { length: () => 2 },
                                    },
                                },
                            },
                        };
                    }
                }),
                setPosition: jest.fn(),
                setEulerAngles: jest.fn(),
                setLocalEulerAngles: jest.fn(),
                lookAt: jest.fn(),
                getWorldTransform: () => ({ getX: jest.fn(), getY: jest.fn() }),
            };
            entities[name] = entity;
            return entity;
        }),
        Asset: jest.fn().mockImplementation(() => ({
            ready: (callback: () => void) => callback(),
            on: jest.fn(),
        })),
        FILLMODE_FILL_WINDOW: "FILL_WINDOW",
        RESOLUTION_AUTO: "AUTO",
    };
};

const PLY_MAP = [
    [-1, 0, 0],
    [0, 0, -1],
    [0, -1, 0],
];

const SIDECAR = {
    schema: "vams.splat.cameras",
    version: 1,
    frame: "model",
    nearPlane: 0.01,
    files: { ".sog": { matrix: PLY_MAP } },
    initialView: { camera: 0, target: [1, 0, 0] },
    cameras: [
        { image: "a.png", position: [1, 3, 0], forward: [0, -1, 0], up: [0, 0, 1], fovY: 40 },
    ],
};

const props = { assetId: "asset-1", databaseId: "db-1", assetKey: "/run-1/scene.sog" } as any;

// The last call's arguments, rounded, with -0 read as 0
const lastCall = (mock: jest.Mock) =>
    mock.mock.calls[mock.mock.calls.length - 1].map((v: number) => Math.round(v * 1e6) / 1e6 + 0);

describe("PlayCanvasGaussianSplatViewerComponent view", () => {
    let originalResizeObserver: any;
    let originalFetch: any;

    beforeEach(() => {
        jest.clearAllMocks();
        Object.keys(entities).forEach((name) => delete entities[name]);
        mockLoadPlayCanvas.mockResolvedValue(makePlayCanvas());
        originalResizeObserver = (globalThis as any).ResizeObserver;
        (globalThis as any).ResizeObserver = class {
            observe = jest.fn();
            unobserve = jest.fn();
            disconnect = jest.fn();
        };
        originalFetch = (globalThis as any).fetch;
        (globalThis as any).fetch = jest.fn(async () => ({ ok: true, json: async () => SIDECAR }));
    });

    afterEach(() => {
        (globalThis as any).ResizeObserver = originalResizeObserver;
        (globalThis as any).fetch = originalFetch;
    });

    const serve = (sidecar: boolean) =>
        mockDownloadAsset.mockImplementation(async ({ key }: { key: string }) =>
            key.endsWith(".cameras.json")
                ? sidecar
                    ? [true, "https://example.test/scene.cameras.json?sig=1"]
                    : [false, "File not found"]
                : [true, "https://example.test/scene.sog?sig=1"]
        );

    it("rotates the splat 180 degrees about Z", async () => {
        serve(false);
        render(<PlayCanvasGaussianSplatViewerComponent {...props} />);
        await screen.findByTitle("Hide panel (Esc)");
        expect(entities.GaussianSplat.setLocalEulerAngles).toHaveBeenLastCalledWith(0, 0, 180);
    });

    it("opens at the capture camera named in the camera file beside the splat", async () => {
        serve(true);
        render(<PlayCanvasGaussianSplatViewerComponent {...props} />);
        await screen.findByTitle("Hide panel (Esc)");

        expect(mockDownloadAsset).toHaveBeenCalledWith(
            expect.objectContaining({ key: "/run-1/scene.cameras.json", downloadType: "assetFile" })
        );
        // Model (1, 3, 0) -> stored (-1, 0, -3) -> world (1, 0, -3); target (1, 0, 0) -> (1, 0, 0).
        expect(lastCall(entities.Camera.setPosition)).toEqual([1, 0, -3]);
        expect(lastCall(entities.Camera.lookAt)).toEqual([1, 0, 0]);
        expect(entities.Camera.camera.fov).toBe(40);
        // The near plane the splat was trained with, not the bounding-box default (0.002 here)
        expect(entities.Camera.camera.nearClip).toBe(0.01);
    });

    it("returns to the capture camera on Reset View", async () => {
        serve(true);
        render(<PlayCanvasGaussianSplatViewerComponent {...props} />);
        await screen.findByTitle("Hide panel (Esc)");
        entities.Camera.camera.fov = 75;
        entities.Camera.setPosition.mockClear();

        fireEvent.keyDown(window, { key: "f" });

        expect(lastCall(entities.Camera.setPosition)).toEqual([1, 0, -3]);
        expect(entities.Camera.camera.fov).toBe(40);
    });

    it("frames the bounding box when there is no camera file", async () => {
        serve(false);
        render(<PlayCanvasGaussianSplatViewerComponent {...props} />);
        await screen.findByTitle("Hide panel (Esc)");

        expect(entities.Camera.lookAt).toHaveBeenLastCalledWith(1, 2, 3);
        expect(entities.Camera.camera.fov).toBe(75);
        expect(entities.Camera.camera.nearClip).toBe(0.002);
    });

    it("frames the bounding box when the camera file has no map for the viewed format", async () => {
        serve(true);
        render(<PlayCanvasGaussianSplatViewerComponent {...props} assetKey="/run-1/scene.ply" />);
        await waitFor(() => expect(entities.Camera?.lookAt).toHaveBeenLastCalledWith(1, 2, 3));
        expect(entities.Camera.camera.fov).toBe(75);
    });
});
