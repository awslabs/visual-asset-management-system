/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The host's wide and fullscreen modes change the size of the viewer's container without
 * necessarily resizing the window, so a window "resize" listener alone leaves the canvas at the size
 * it had before (#2343). These tests pin that the viewer observes its container and sizes the
 * renderer and the camera from it, in both directions, and stops observing on unmount.
 *
 * jsdom computes no layout, so the container's size is stubbed and the observer is driven by hand.
 */

import React from "react";
import { render, waitFor } from "@testing-library/react";
import ThreeJSViewerComponent from "./ThreeJSViewerComponent";
import { loadFile } from "./utils/fileLoaders";

jest.mock("../../../services/appCache", () => ({
    appCache: { getItem: jest.fn(() => ({ api: "https://api.example.test/" })) },
}));
jest.mock("../../../utils/authTokenUtils", () => ({
    getDualAuthorizationHeader: jest.fn(() => Promise.resolve("Bearer test")),
}));
jest.mock("../../../services/APIService", () => ({
    downloadAsset: jest.fn(async ({ key }: { key: string }) => [
        true,
        `https://bucket.s3.example.test/${key}?X-Amz-Signature=sig`,
    ]),
}));
jest.mock("./dependencies", () => ({
    ThreeJSDependencyManager: {
        loadThreeJS: jest.fn(() => Promise.resolve()),
        cleanup: jest.fn(),
    },
}));
jest.mock("./MouseControls", () => ({
    MouseControls: jest.fn().mockImplementation(() => ({
        hasMoved: false,
        setTarget: jest.fn(),
        dispose: jest.fn(),
    })),
}));
jest.mock("./ThreeJSPanel", () => () => null);
jest.mock("../../components/LoadingSpinner", () => () => null);
jest.mock("./utils/gltfDependencyLoader", () => ({
    preloadGLTFDependencies: jest.fn(),
    cleanupBlobUrls: jest.fn(),
}));
jest.mock("./utils/sceneLighting", () => ({
    applySceneLighting: jest.fn(),
    applySceneEnvironment: jest.fn(() => ({ dispose: jest.fn() })),
}));
jest.mock("./utils/fileLoaders", () => ({
    ...jest.requireActual("./utils/fileLoaders"),
    loadFile: jest.fn(),
}));

const mockedLoadFile = loadFile as jest.MockedFunction<typeof loadFile>;

interface FakeRenderer {
    domElement: HTMLCanvasElement;
    setSize: jest.Mock;
}
interface FakeCamera {
    aspect: number;
    updateProjectionMatrix: jest.Mock;
}
interface FakeObserver {
    callback: () => void;
    observe: jest.Mock;
    disconnect: jest.Mock;
}

let renderers: FakeRenderer[] = [];
let cameras: FakeCamera[] = [];
let observers: FakeObserver[] = [];

class FakeVector3 {
    x = 1;
    y = 1;
    z = 1;
}

class FakeBox3 {
    union() {
        return this;
    }
    setFromObject() {
        return this;
    }
    isEmpty() {
        return true;
    }
    intersectsBox() {
        return false;
    }
    getSize() {
        return new FakeVector3();
    }
    getCenter() {
        return new FakeVector3();
    }
}

class FakeObject3D {
    type = "Group";
    name = "";
    userData: Record<string, any> = {};
    children: any[] = [];
    position = { set: jest.fn() };
    add(child: any) {
        this.children.push(child);
    }
    traverse(callback: (obj: any) => void) {
        callback(this);
        this.children.forEach((child) =>
            typeof child.traverse === "function" ? child.traverse(callback) : callback(child)
        );
    }
}

function installFakeThree(): void {
    (window as any).THREE = {
        Scene: class extends FakeObject3D {
            type = "Scene";
            background: any = null;
        },
        Group: FakeObject3D,
        Color: class {},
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
            constructor() {
                cameras.push(this as unknown as FakeCamera);
            }
        },
        WebGLRenderer: class {
            domElement = document.createElement("canvas");
            setSize = jest.fn();
            setPixelRatio = jest.fn();
            render = jest.fn();
            dispose = jest.fn();
            forceContextLoss = jest.fn();
            constructor() {
                renderers.push(this as unknown as FakeRenderer);
            }
        },
    };
}

function setContainerSize(width: number, height: number): HTMLElement {
    const container = document.getElementById("threejs-viewer-container") as HTMLElement;
    Object.defineProperty(container, "clientWidth", { configurable: true, value: width });
    Object.defineProperty(container, "clientHeight", { configurable: true, value: height });
    return container;
}

async function renderLoadedViewer() {
    const model = new FakeObject3D();
    model.type = "Mesh";
    (model as any).isMesh = true;
    mockedLoadFile.mockResolvedValue({ object: model } as any);

    const view = render(
        <ThreeJSViewerComponent
            assetId="asset-1"
            databaseId="db-1"
            assetKey="models/part.glb"
            viewerMode="collapse"
            onViewerModeChange={jest.fn()}
        />
    );
    await waitFor(() => expect(observers).toHaveLength(1));
    return view;
}

describe("ThreeJSViewerComponent container resize (#2343)", () => {
    const originalFetch = global.fetch;
    const originalResizeObserver = (globalThis as any).ResizeObserver;

    beforeEach(() => {
        renderers = [];
        cameras = [];
        observers = [];
        installFakeThree();
        mockedLoadFile.mockReset();
        (globalThis as any).ResizeObserver = class {
            observe = jest.fn();
            unobserve = jest.fn();
            disconnect = jest.fn();
            callback: () => void;
            constructor(callback: () => void) {
                this.callback = callback;
                observers.push(this as unknown as FakeObserver);
            }
        };
        global.fetch = jest.fn(() =>
            Promise.resolve({
                ok: true,
                arrayBuffer: () => Promise.resolve(new ArrayBuffer(8)),
            })
        ) as any;
        jest.spyOn(console, "log").mockImplementation(() => undefined);
        jest.spyOn(console, "error").mockImplementation(() => undefined);
    });

    afterEach(() => {
        global.fetch = originalFetch;
        (globalThis as any).ResizeObserver = originalResizeObserver;
        delete (window as any).THREE;
        jest.restoreAllMocks();
    });

    it("observes the viewer's container", async () => {
        const view = await renderLoadedViewer();

        expect(observers[0].observe).toHaveBeenCalledTimes(1);
        expect(observers[0].observe).toHaveBeenCalledWith(
            document.getElementById("threejs-viewer-container")
        );

        view.unmount();
    });

    it("sizes the canvas and the camera to the container when it grows and when it shrinks back", async () => {
        const view = await renderLoadedViewer();
        const renderer = renderers[0];
        const camera = cameras[0];
        renderer.setSize.mockClear();
        camera.updateProjectionMatrix.mockClear();

        // Entering fullscreen: the container grows, the window fires no resize event.
        setContainerSize(1440, 900);
        observers[0].callback();

        expect(renderer.setSize).toHaveBeenLastCalledWith(1440, 900);
        expect(camera.aspect).toBeCloseTo(1.6);
        expect(camera.updateProjectionMatrix).toHaveBeenCalledTimes(1);

        // Leaving fullscreen: the container is back at its collapsed size.
        setContainerSize(800, 500);
        observers[0].callback();

        expect(renderer.setSize).toHaveBeenLastCalledWith(800, 500);
        expect(camera.aspect).toBeCloseTo(1.6);
        expect(camera.updateProjectionMatrix).toHaveBeenCalledTimes(2);

        setContainerSize(400, 800);
        observers[0].callback();

        expect(renderer.setSize).toHaveBeenLastCalledWith(400, 800);
        expect(camera.aspect).toBeCloseTo(0.5);

        view.unmount();
    });

    it("keeps the last size while the container measures nothing", async () => {
        const view = await renderLoadedViewer();
        const renderer = renderers[0];
        const camera = cameras[0];
        setContainerSize(1000, 500);
        observers[0].callback();
        renderer.setSize.mockClear();

        setContainerSize(0, 0);
        observers[0].callback();

        expect(renderer.setSize).not.toHaveBeenCalled();
        expect(camera.aspect).toBeCloseTo(2);

        view.unmount();
    });

    it("stops observing when the viewer closes", async () => {
        const view = await renderLoadedViewer();
        expect(observers[0].disconnect).not.toHaveBeenCalled();

        view.unmount();

        expect(observers[0].disconnect).toHaveBeenCalledTimes(1);
    });
});
