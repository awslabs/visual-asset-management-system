/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The viewer displays the splat upright: PLY-space data rotated 180 degrees about Z. The viewer runs
 * over a stand-in PlayCanvas engine whose splat asset is ready at once.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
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

const props = { assetId: "asset-1", databaseId: "db-1", assetKey: "/run-1/scene.sog" } as any;

describe("PlayCanvasGaussianSplatViewerComponent view", () => {
    let originalResizeObserver: any;

    beforeEach(() => {
        jest.clearAllMocks();
        Object.keys(entities).forEach((name) => delete entities[name]);
        mockLoadPlayCanvas.mockResolvedValue(makePlayCanvas());
        mockDownloadAsset.mockResolvedValue([true, "https://example.test/scene.sog?sig=1"]);
        originalResizeObserver = (globalThis as any).ResizeObserver;
        (globalThis as any).ResizeObserver = class {
            observe = jest.fn();
            unobserve = jest.fn();
            disconnect = jest.fn();
        };
    });

    afterEach(() => {
        (globalThis as any).ResizeObserver = originalResizeObserver;
    });

    it("rotates the splat 180 degrees about Z", async () => {
        render(<PlayCanvasGaussianSplatViewerComponent {...props} />);
        await screen.findByTitle("Hide panel (Esc)");
        expect(entities.GaussianSplat.setLocalEulerAngles).toHaveBeenLastCalledWith(0, 0, 180);
    });
});
