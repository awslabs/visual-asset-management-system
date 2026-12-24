/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The viewer displays the splat upright: PLY-space data rotated 180 degrees about Z. It opens at the
 * capture camera named in the camera file the Gaussian Splatting pipeline writes into the splat's viewer
 * data (`{file}/preview/cameras.json`, read through the auxiliary preview stream), when that file names the
 * splat's asset and the workflow execution that wrote the viewed version (the file's info). It frames the
 * splat's bounding box when there is no such file, it cannot be read, it is not a camera file, or it was
 * written for another file. The viewer runs over a stand-in PlayCanvas engine whose splat asset is ready
 * at once.
 */

import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import PlayCanvasGaussianSplatViewerComponent from "./PlayCanvasGaussianSplatViewerComponent";
import { CAPTURE_VIEW_REQUEST_TIMEOUT_MS } from "./captureCameraView";

const mockDownloadAsset = jest.fn();
const mockFetchFileInfo = jest.fn();
jest.mock("../../../services/APIService", () => ({
    downloadAsset: (...args: any[]) => mockDownloadAsset(...args),
    fetchFileInfo: (...args: any[]) => mockFetchFileInfo(...args),
}));
jest.mock("../../../services/appCache", () => ({
    appCache: { getItem: () => ({ api: "https://api.example/api/" }) },
}));
jest.mock("../../../utils/authTokenUtils", () => ({
    getDualAuthorizationHeader: jest.fn(() => Promise.resolve("Bearer t")),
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
    output: { databaseId: "db-1", assetId: "asset-1", executionId: "exec-1" },
};

// One version of the viewed file as the file-info route lists it.
const version = (versionId: string, executionId: string, extra: Record<string, unknown> = {}) => ({
    versionId,
    isLatest: false,
    changeSource: executionId ? "workflowExecution" : "upload",
    changeWorkflowExecutionId: executionId,
    assetVersionIds: [],
    ...extra,
});
const fileInfoAnswer = (...versions: Record<string, unknown>[]) => [true, { versions }];

const props = { assetId: "asset-1", databaseId: "db-1", assetKey: "/run-1/scene.sog" } as any;

// The camera file of the viewed file, named by the key the host gives (a path in the asset keeps its '/')
const cameraFileUrl = (key: string) =>
    `https://api.example/api/database/db-1/assets/asset-1/auxiliaryPreviewAssets/stream/${key}/preview/cameras.json`;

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
        mockDownloadAsset.mockResolvedValue([true, "https://example.test/scene.sog?sig=1"]);
        // The run's execution wrote the latest version of the viewed file
        mockFetchFileInfo.mockResolvedValue(
            fileInfoAnswer(version("v1", "exec-1", { isLatest: true }))
        );
    });

    afterEach(() => {
        (globalThis as any).ResizeObserver = originalResizeObserver;
        (globalThis as any).fetch = originalFetch;
    });

    // The auxiliary preview stream's answer for the camera file: the document, or a status without one.
    const serve = (answer: unknown) => {
        const fetchMock = jest.fn(async () =>
            typeof answer === "number"
                ? { ok: false, status: answer, json: async () => ({ message: "File not found" }) }
                : { ok: true, status: 200, json: async () => answer }
        );
        (globalThis as any).fetch = fetchMock;
        return fetchMock;
    };

    it("rotates the splat 180 degrees about Z", async () => {
        serve(404);
        render(<PlayCanvasGaussianSplatViewerComponent {...props} />);
        await screen.findByTitle("Hide panel (Esc)");
        expect(entities.GaussianSplat.setLocalEulerAngles).toHaveBeenLastCalledWith(0, 0, 180);
    });

    it("opens at the capture camera named in the camera file in the splat's viewer data", async () => {
        const fetchMock = serve(SIDECAR);
        render(<PlayCanvasGaussianSplatViewerComponent {...props} />);
        await screen.findByTitle("Hide panel (Esc)");

        expect(fetchMock).toHaveBeenCalledWith(cameraFileUrl("/run-1/scene.sog"), {
            headers: { Authorization: "Bearer t" },
            signal: expect.any(AbortSignal),
        });
        // The execution that wrote the viewed version comes from the file's info
        expect(mockFetchFileInfo).toHaveBeenCalledWith({
            databaseId: "db-1",
            assetId: "asset-1",
            fileKey: "/run-1/scene.sog",
            includeVersions: true,
            signal: expect.any(AbortSignal),
        });
        // The splat itself is still downloaded as an asset file; the camera file is not.
        expect(mockDownloadAsset).toHaveBeenCalledTimes(1);
        expect(mockDownloadAsset).toHaveBeenCalledWith(
            expect.objectContaining({ key: "/run-1/scene.sog", downloadType: "assetFile" })
        );
        // Model (1, 3, 0) -> stored (-1, 0, -3) -> world (1, 0, -3); target (1, 0, 0) -> (1, 0, 0).
        expect(lastCall(entities.Camera.setPosition)).toEqual([1, 0, -3]);
        expect(lastCall(entities.Camera.lookAt)).toEqual([1, 0, 0]);
        expect(entities.Camera.camera.fov).toBe(40);
        // The near plane the splat was trained with, not the bounding-box default (0.002 here)
        expect(entities.Camera.camera.nearClip).toBe(0.01);
    });

    it("reads the camera file of a file named by its full key", async () => {
        const fetchMock = serve(SIDECAR);
        render(
            <PlayCanvasGaussianSplatViewerComponent
                {...props}
                assetKey="imports/a1/run-1/scene.sog"
            />
        );
        await screen.findByTitle("Hide panel (Esc)");
        expect(fetchMock).toHaveBeenCalledWith(
            cameraFileUrl("imports/a1/run-1/scene.sog"),
            expect.anything()
        );
        expect(lastCall(entities.Camera.setPosition)).toEqual([1, 0, -3]);
    });

    it("keeps a trained near plane outside the accepted range inside it", async () => {
        serve({ ...SIDECAR, nearPlane: 100 });
        render(<PlayCanvasGaussianSplatViewerComponent {...props} />);
        await screen.findByTitle("Hide panel (Esc)");
        expect(entities.Camera.camera.nearClip).toBe(0.1);
    });

    it("returns to the capture camera on Reset View", async () => {
        serve(SIDECAR);
        render(<PlayCanvasGaussianSplatViewerComponent {...props} />);
        await screen.findByTitle("Hide panel (Esc)");
        entities.Camera.camera.fov = 75;
        entities.Camera.setPosition.mockClear();

        fireEvent.keyDown(window, { key: "f" });

        expect(lastCall(entities.Camera.setPosition)).toEqual([1, 0, -3]);
        expect(entities.Camera.camera.fov).toBe(40);
    });

    it.each([
        ["there is no camera file", 404],
        ["the stream refuses the camera file", 403],
        ["the camera file has another schema", { ...SIDECAR, schema: "something.else" }],
    ])("frames the bounding box when %s", async (_case, answer) => {
        serve(answer);
        render(<PlayCanvasGaussianSplatViewerComponent {...props} />);
        await screen.findByTitle("Hide panel (Esc)");

        expect(entities.Camera.lookAt).toHaveBeenLastCalledWith(1, 2, 3);
        expect(entities.Camera.camera.fov).toBe(75);
        expect(entities.Camera.camera.nearClip).toBe(0.002);
    });

    it.each([
        ["the request fails", () => Promise.reject(new TypeError("Failed to fetch"))],
        [
            "the body is not JSON",
            async () => ({
                ok: true,
                status: 200,
                json: () => Promise.reject(new SyntaxError("x")),
            }),
        ],
    ])("frames the bounding box when the camera file cannot be read: %s", async (_case, answer) => {
        (globalThis as any).fetch = jest.fn(answer);
        render(<PlayCanvasGaussianSplatViewerComponent {...props} />);
        await screen.findByTitle("Hide panel (Esc)");

        expect(entities.Camera.lookAt).toHaveBeenLastCalledWith(1, 2, 3);
        expect(entities.Camera.camera.fov).toBe(75);
    });

    it.each([
        [
            "the run's output did not land and another upload holds the path",
            fileInfoAnswer(version("v1", "", { isLatest: true })),
        ],
        [
            "another execution wrote the viewed version",
            fileInfoAnswer(version("v2", "exec-2", { isLatest: true }), version("v1", "exec-1")),
        ],
        ["the file's info cannot be read", [false, "Not Authorized", 403]],
    ])(
        "frames the bounding box when the camera file was not written for the viewed file: %s",
        async (_case, answer) => {
            serve(SIDECAR);
            mockFetchFileInfo.mockResolvedValue(answer);
            render(<PlayCanvasGaussianSplatViewerComponent {...props} />);
            await screen.findByTitle("Hide panel (Esc)");

            expect(entities.Camera.lookAt).toHaveBeenLastCalledWith(1, 2, 3);
            expect(entities.Camera.camera.fov).toBe(75);
        }
    );

    it.each([["the camera file request"], ["the file-info request"]])(
        "frames the bounding box when %s does not answer in time",
        async (stalled) => {
            // A request that settles only when its signal aborts, as fetch does
            const unanswered = (signal?: AbortSignal) =>
                new Promise((_resolve, reject) =>
                    signal?.addEventListener("abort", () => reject(new Error("aborted")))
                );
            jest.useFakeTimers();
            try {
                if (stalled === "the camera file request") {
                    (globalThis as any).fetch = jest.fn((_url: string, init: any) =>
                        unanswered(init?.signal)
                    );
                } else {
                    serve(SIDECAR);
                    mockFetchFileInfo.mockImplementation(({ signal }: any) => unanswered(signal));
                }
                render(<PlayCanvasGaussianSplatViewerComponent {...props} />);
                await act(async () => {
                    await jest.advanceTimersByTimeAsync(CAPTURE_VIEW_REQUEST_TIMEOUT_MS - 100);
                });
                // The first frame waits for the requests up to the time limit, and no longer
                expect(screen.queryByTitle("Hide panel (Esc)")).toBeNull();
                await act(async () => {
                    await jest.advanceTimersByTimeAsync(200);
                });

                expect(screen.getByTitle("Hide panel (Esc)")).toBeTruthy();
                expect(entities.Camera.lookAt).toHaveBeenLastCalledWith(1, 2, 3);
                if (stalled === "the camera file request") {
                    expect(mockFetchFileInfo).not.toHaveBeenCalled();
                }
            } finally {
                jest.useRealTimers();
            }
        }
    );

    it("frames the bounding box when the camera file names another asset", async () => {
        serve({ ...SIDECAR, output: { ...SIDECAR.output, assetId: "asset-2" } });
        render(<PlayCanvasGaussianSplatViewerComponent {...props} />);
        await screen.findByTitle("Hide panel (Esc)");

        expect(entities.Camera.lookAt).toHaveBeenLastCalledWith(1, 2, 3);
    });

    it("opens at the capture camera for an earlier version the run wrote", async () => {
        serve(SIDECAR);
        mockFetchFileInfo.mockResolvedValue(
            fileInfoAnswer(version("v2", "exec-2", { isLatest: true }), version("v1", "exec-1"))
        );
        render(<PlayCanvasGaussianSplatViewerComponent {...props} versionId="v1" />);
        await screen.findByTitle("Hide panel (Esc)");

        expect(lastCall(entities.Camera.setPosition)).toEqual([1, 0, -3]);
    });

    it("keeps the capture camera after a primary-type change, which keeps the content", async () => {
        serve(SIDECAR);
        mockFetchFileInfo.mockResolvedValue(
            fileInfoAnswer(
                version("v2", "", {
                    isLatest: true,
                    changeSource: "fileMetadataUpdate",
                    changeAssetFileVersionFrom: "v1",
                }),
                version("v1", "exec-1")
            )
        );
        render(<PlayCanvasGaussianSplatViewerComponent {...props} />);
        await screen.findByTitle("Hide panel (Esc)");

        expect(lastCall(entities.Camera.setPosition)).toEqual([1, 0, -3]);
    });

    it("frames the bounding box when the camera file has no map for the viewed format", async () => {
        serve(SIDECAR);
        render(<PlayCanvasGaussianSplatViewerComponent {...props} assetKey="/run-1/scene.ply" />);
        await waitFor(() => expect(entities.Camera?.lookAt).toHaveBeenLastCalledWith(1, 2, 3));
        expect(entities.Camera.camera.fov).toBe(75);
    });
});
