/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Walking through the splat with the keyboard, which acts only while the 3D view has the focus. The viewer
 * runs over a stand-in PlayCanvas engine whose splat asset is ready at once, and animation frames are run
 * by hand.
 */

import React from "react";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import PlayCanvasGaussianSplatViewerComponent, {
    WALK_KEYS_DESCRIPTION,
} from "./PlayCanvasGaussianSplatViewerComponent";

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

// The arguments of the last call, rounded, with -0 read as 0
const lastCall = (mock: jest.Mock) =>
    mock.mock.calls[mock.mock.calls.length - 1].map((v: number) => Math.round(v * 1e6) / 1e6 + 0);

describe("PlayCanvasGaussianSplatViewerComponent walking", () => {
    let originalResizeObserver: any;
    let frames: Map<number, FrameRequestCallback>;
    let now: number;

    // Runs the pending animation frames after some seconds have passed
    const pass = (seconds: number) =>
        act(() => {
            now += seconds * 1000;
            const due = Array.from(frames.values());
            frames.clear();
            due.forEach((callback) => callback(now));
        });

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
        frames = new Map();
        now = 0;
        let id = 0;
        jest.spyOn(performance, "now").mockImplementation(() => now);
        jest.spyOn(window, "requestAnimationFrame").mockImplementation((callback) => {
            id += 1;
            frames.set(id, callback);
            return id;
        });
        jest.spyOn(window, "cancelAnimationFrame").mockImplementation((handle) => {
            frames.delete(handle);
        });
    });

    afterEach(() => {
        (globalThis as any).ResizeObserver = originalResizeObserver;
        jest.restoreAllMocks();
    });

    const view = () => screen.getByRole("img", { name: /Gaussian splat 3D view/ });

    // Opens the viewer and moves the focus to the 3D view, as Tab or a click into it does
    const open = async () => {
        render(<PlayCanvasGaussianSplatViewerComponent {...props} />);
        await screen.findByTitle("Hide panel (Esc)");
        act(() => view().focus());
        return view();
    };

    // The view opens on the splat's centre (1, 2, 3) from a distance of 3, looking along -Z.
    const target = () => lastCall(entities.Camera.lookAt);
    const position = () => lastCall(entities.Camera.setPosition);

    it("walks ahead while W is held and stops when it is released", async () => {
        await open();
        const [x, y, z] = position();
        fireEvent.keyDown(window, { code: "KeyW" });
        pass(0.1);
        // Half of the distance of 3 per second, for 0.1 s; the camera and its target move together
        expect(target()).toEqual([1, 2, 2.85]);
        expect(position()[0]).toBeCloseTo(x);
        expect(position()[1]).toBeCloseTo(y);
        expect(position()[2]).toBeCloseTo(z - 0.15);
        pass(0.1);
        expect(target()).toEqual([1, 2, 2.7]);

        fireEvent.keyUp(window, { code: "KeyW" });
        pass(0.1);
        pass(0.1);
        expect(target()).toEqual([1, 2, 2.7]);
        expect(frames.size).toBe(0);
    });

    it("walks sideways with the arrow keys, faster with Shift", async () => {
        await open();
        fireEvent.keyDown(window, { code: "ArrowLeft", shiftKey: true });
        pass(0.1);
        expect(target()).toEqual([0.625, 2, 3]);
    });

    it("does not leap after a stalled frame", async () => {
        await open();
        fireEvent.keyDown(window, { code: "KeyW" });
        pass(30);
        expect(target()).toEqual([1, 2, 2.85]);
    });

    it("keeps a pace after zooming in to the closest distance", async () => {
        const canvas = await open();
        fireEvent.wheel(canvas, { deltaY: -10000 });
        fireEvent.keyDown(window, { code: "KeyW" });
        pass(0.1);
        // A twentieth of the opening distance of 3 per second
        expect(target()).toEqual([1, 2, 2.985]);
    });

    it("leaves the keys to a control that has the focus", async () => {
        const canvas = await open();
        const other = document.createElement("button");
        document.body.appendChild(other);
        other.focus();
        fireEvent.keyDown(other, { code: "ArrowDown" });
        pass(0.1);
        expect(target()).toEqual([1, 2, 3]);

        // A click into the scene takes the focus back
        fireEvent.mouseDown(canvas, { button: 0 });
        fireEvent.mouseUp(canvas);
        fireEvent.keyDown(canvas, { code: "ArrowDown" });
        pass(0.1);
        expect(target()).toEqual([1, 2, 3.15]);
        other.remove();
    });

    it("leaves the keys to the page while the page body has the focus", async () => {
        const canvas = await open();
        act(() => canvas.blur());
        expect(document.activeElement).toBe(document.body);

        // Not prevented, so the arrow keys scroll the page
        expect(fireEvent.keyDown(document.body, { code: "ArrowDown" })).toBe(true);
        expect(fireEvent.keyDown(window, { code: "KeyW" })).toBe(true);
        pass(0.1);
        expect(target()).toEqual([1, 2, 3]);
        expect(frames.size).toBe(0);
    });

    it("stops walking when the 3D view loses the focus", async () => {
        const canvas = await open();
        fireEvent.keyDown(canvas, { code: "KeyW" });
        expect(frames.size).toBe(1);
        act(() => canvas.blur());
        expect(frames.size).toBe(0);
        pass(0.1);
        expect(target()).toEqual([1, 2, 3]);
    });

    it("shows a focus ring while the 3D view has the focus", async () => {
        const canvas = await open();
        const ring = screen.getByTestId("splat-view-focus-ring");
        expect(ring).toHaveAttribute("aria-hidden", "true");
        expect(ring.style.boxShadow).toContain("inset");
        expect(ring.style.pointerEvents).toBe("none");

        act(() => canvas.blur());
        expect(screen.queryByTestId("splat-view-focus-ring")).toBeNull();
        act(() => canvas.focus());
        expect(screen.getByTestId("splat-view-focus-ring")).toBeTruthy();
    });

    it("describes the keys to whoever reaches the 3D view", async () => {
        render(<PlayCanvasGaussianSplatViewerComponent {...props} />);
        await screen.findByTitle("Hide panel (Esc)");
        expect(view()).toHaveAttribute("tabindex", "0");
        expect(view()).toHaveAccessibleDescription(WALK_KEYS_DESCRIPTION);
        expect(WALK_KEYS_DESCRIPTION).toMatch(/W, A, S, D or the arrow keys walk/);
        expect(WALK_KEYS_DESCRIPTION).toMatch(/Q and E move down and up/);
        expect(WALK_KEYS_DESCRIPTION).toMatch(/Shift walks faster/);
        // No ring until the view has the focus
        expect(screen.queryByTestId("splat-view-focus-ring")).toBeNull();
    });

    it("leaves browser shortcuts alone and stops when the window loses the focus", async () => {
        await open();
        fireEvent.keyDown(window, { code: "KeyS", ctrlKey: true });
        expect(frames.size).toBe(0);

        fireEvent.keyDown(window, { code: "KeyS" });
        expect(frames.size).toBe(1);
        fireEvent.blur(window);
        expect(frames.size).toBe(0);
    });

    it("stops walking when Cmd is pressed, as macOS sends no keyup for a key released with it", async () => {
        await open();
        fireEvent.keyDown(window, { code: "KeyW" });
        expect(frames.size).toBe(1);
        // W is released while Cmd is held, so no keyup arrives for it
        fireEvent.keyDown(window, { code: "MetaLeft", key: "Meta", metaKey: true });
        expect(frames.size).toBe(0);
        fireEvent.keyUp(window, { code: "MetaLeft", key: "Meta" });
        pass(0.1);
        expect(target()).toEqual([1, 2, 3]);
        expect(frames.size).toBe(0);
    });

    it("stops listening when the viewer closes", async () => {
        await open();
        const remove = jest.spyOn(window, "removeEventListener");
        fireEvent.keyDown(window, { code: "KeyW" });
        cleanup();
        expect(frames.size).toBe(0);
        const removed = remove.mock.calls.map(([type]) => type);
        expect(removed).toEqual(expect.arrayContaining(["keydown", "keyup", "blur"]));
    });
});
