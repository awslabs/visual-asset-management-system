/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * What the Point Cloud Labels viewer shows for each state of a file: not labeled yet, a refused or
 * unreadable detections file, boxes with no points, boxes with points, a run with no boxes. The scene
 * (three.js) and the data loaders are stand-ins; the real parsing and filtering run.
 */
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import PointCloudLabelsViewerComponent from "./PointCloudLabelsViewerComponent";
import { loadSidecar, loadTileIndex, loadTileSet } from "./labelsData";
import { createPointCloudScene } from "./PointCloudScene";
import { ThreeJSDependencyManager } from "../ThreeJSViewerPlugin/dependencies";
import { parseSidecar, parseTileIndex } from "./labelsContract";
import {
    NOTHING_TO_SHOW_COPY,
    NOT_LABELED_COPY,
    NOT_VERSIONED_NOTICE,
    POINTS_NOT_AVAILABLE_NOTICE,
    STALE_SIDECAR_NOTICE,
} from "./labelsNotices";
import { makeDetection, makeIndex, makeSidecar } from "./labelsFixtures.testdata";
import { DOWNLOAD_FORBIDDEN_MESSAGE } from "../../core/streamFailure";

jest.mock("../../../services/appCache", () => ({
    appCache: { getItem: jest.fn(() => ({ api: "https://api.example.test/" })) },
}));
jest.mock("./labelsData", () => ({
    loadSidecar: jest.fn(),
    loadTileIndex: jest.fn(),
    loadTileSet: jest.fn(),
}));
jest.mock("./PointCloudScene", () => ({ createPointCloudScene: jest.fn() }));
jest.mock("../ThreeJSViewerPlugin/dependencies", () => ({
    ThreeJSDependencyManager: { loadThreeJS: jest.fn(() => Promise.resolve()) },
}));

const mockSidecar = loadSidecar as jest.Mock;
const mockIndex = loadTileIndex as jest.Mock;
const mockTileSet = loadTileSet as jest.Mock;
const mockCreateScene = createPointCloudScene as jest.Mock;
const mockLoadThree = ThreeJSDependencyManager.loadThreeJS as jest.Mock;

let scene: Record<string, jest.Mock>;

const props = {
    assetId: "asset1",
    databaseId: "db1",
    assetKey: "asset1/scan.laz",
    viewerMode: "collapse",
    onViewerModeChange: jest.fn(),
};

const boxes = [
    makeDetection("det_0001", "chair", 0.9),
    makeDetection("det_0002", "table", 0.6, {
        bbox_obb: { center: [500010, 4100010, 1], size: [1, 1, 1], heading: 0.3 },
    }),
    makeDetection("det_0003", "chair", 0.4),
];

const sidecarOk = (detections = boxes, overrides = {}) => ({
    kind: "ok",
    sidecar: parseSidecar(makeSidecar(detections, overrides)),
});

const indexOk = (overrides = {}) => ({
    kind: "ok",
    index: parseTileIndex(makeIndex(overrides)),
});

const tileSetLoaded =
    (points = 4) =>
    async (_request: any, _api: string, _index: any, onTile: any) => {
        onTile({ file: "overview.bin" }, { positions: new Float32Array(), colors: null, count: 0 });
        return { loaded: 2, failed: 0, points, skippedForBudget: 0, firstFailure: null };
    };

beforeEach(() => {
    jest.clearAllMocks();
    document.body.classList.remove("awsui-dark-mode");
    scene = {
        addTile: jest.fn(),
        setColorMode: jest.fn(),
        setPointSize: jest.fn(),
        setTheme: jest.fn(),
        setBoxes: jest.fn(),
        setSelected: jest.fn(),
        setViewBounds: jest.fn(),
        setHeightRange: jest.fn(),
        focusBox: jest.fn(),
        resetView: jest.fn(),
        resize: jest.fn(),
        dispose: jest.fn(),
    };
    mockCreateScene.mockImplementation((container: HTMLElement) => {
        container.appendChild(document.createElement("canvas"));
        return scene;
    });
    (window as any).THREEBundle = { THREE: {}, OrbitControls: class {} };
    mockSidecar.mockResolvedValue(sidecarOk());
    mockIndex.mockResolvedValue(indexOk());
    mockTileSet.mockImplementation(tileSetLoaded());
});

afterEach(() => {
    delete (window as any).THREEBundle;
});

const renderViewer = (extra: Record<string, unknown> = {}) =>
    render(<PointCloudLabelsViewerComponent {...props} {...extra} />);

const boxRows = () =>
    within(screen.getByTestId("pcl-panel")).getAllByRole("button", { pressed: false });

describe("a file with no detections file", () => {
    it("says the file has not been labeled and names the workflow", async () => {
        mockSidecar.mockResolvedValue({ kind: "missing" });
        renderViewer();
        expect(await screen.findByText(NOT_LABELED_COPY.header)).toBeInTheDocument();
        expect(screen.getByText(/Point Cloud Labeling workflow/)).toBeInTheDocument();
        expect(mockCreateScene).not.toHaveBeenCalled();
        expect(mockIndex).not.toHaveBeenCalled();
    });

    it("never leaves a blank canvas while it reads the detections", () => {
        mockSidecar.mockReturnValue(new Promise(() => undefined));
        renderViewer();
        expect(screen.getByText("Loading detections...")).toBeInTheDocument();
    });
});

describe("a detections file that cannot be shown", () => {
    it("shows the shared refusal sentence", async () => {
        mockSidecar.mockResolvedValue({ kind: "refused", message: DOWNLOAD_FORBIDDEN_MESSAGE });
        renderViewer();
        expect(await screen.findByRole("alert")).toHaveTextContent(DOWNLOAD_FORBIDDEN_MESSAGE);
        expect(mockCreateScene).not.toHaveBeenCalled();
    });

    it("shows why a document is not a detections file", async () => {
        mockSidecar.mockResolvedValue({
            kind: "invalid",
            message: "The detections file is not valid JSON.",
        });
        renderViewer();
        expect(await screen.findByRole("alert")).toHaveTextContent("not valid JSON");
    });

    it("says so when the host gave no file", async () => {
        renderViewer({ assetKey: undefined });
        expect(await screen.findByRole("alert")).toHaveTextContent("No file was given");
        expect(mockSidecar).not.toHaveBeenCalled();
    });

    it("shows a message and no canvas when the 3D library does not load", async () => {
        mockLoadThree.mockRejectedValueOnce(new Error("boom"));
        jest.spyOn(console, "error").mockImplementation(() => undefined);
        renderViewer();
        expect(await screen.findByRole("alert")).toHaveTextContent(
            "Unable to load the 3D library."
        );
        expect(document.querySelector("canvas")).toBeNull();
    });

    it("shows a message when the browser cannot start WebGL", async () => {
        mockCreateScene.mockImplementationOnce(() => {
            throw new Error("no webgl");
        });
        jest.spyOn(console, "error").mockImplementation(() => undefined);
        renderViewer();
        expect(await screen.findByRole("alert")).toHaveTextContent("WebGL");
    });

    it("takes the canvas out of the document when a failure replaces the scene", async () => {
        jest.spyOn(console, "error").mockImplementation(() => undefined);
        mockTileSet.mockRejectedValue(new Error("tiles broke"));
        renderViewer();
        expect(await screen.findByRole("alert")).toBeInTheDocument();
        expect(document.querySelector("canvas")).toBeNull();
        expect(scene.dispose).toHaveBeenCalled();
    });
});

describe("boxes with no points", () => {
    beforeEach(() => {
        mockIndex.mockResolvedValue({ kind: "missing" });
    });

    it("draws the boxes alone, fitted to their bounds, with a plain notice", async () => {
        renderViewer();
        expect(await screen.findByText(POINTS_NOT_AVAILABLE_NOTICE)).toBeInTheDocument();
        await waitFor(() => expect(scene.setBoxes).toHaveBeenCalled());
        const [drawn, origin] = scene.setBoxes.mock.calls.at(-1)!;
        expect(drawn).toHaveLength(2);
        // The origin is the whole-metre floor of the boxes' minimum, so the numbers stay small.
        expect(origin).toEqual([500003, 4100003, 0]);
        const [bounds, frame] = scene.setViewBounds.mock.calls[0];
        expect(frame).toBe(true);
        expect(bounds.min[0]).toBeGreaterThanOrEqual(0);
        expect(bounds.max[0]).toBeLessThan(100);
        expect(screen.queryByLabelText("Colour points by")).toBeNull();
        expect(screen.getByText("Points: not available")).toBeInTheDocument();
        expect(scene.addTile).not.toHaveBeenCalled();
    });

    it("names why the points could not be read when the tile set is refused", async () => {
        mockIndex.mockResolvedValue({ kind: "unavailable", message: DOWNLOAD_FORBIDDEN_MESSAGE });
        renderViewer();
        expect(
            await screen.findByText(
                `${DOWNLOAD_FORBIDDEN_MESSAGE.replace(
                    /\.$/,
                    ""
                )}. Points are not shown, only the boxes are drawn.`
            )
        ).toBeInTheDocument();
        await waitFor(() => expect(scene.setBoxes).toHaveBeenCalled());
    });

    it("says there is nothing to draw when there are no boxes either", async () => {
        mockSidecar.mockResolvedValue(sidecarOk([]));
        renderViewer();
        expect(await screen.findByText(NOTHING_TO_SHOW_COPY.header)).toBeInTheDocument();
        expect(screen.getByText(NOTHING_TO_SHOW_COPY.body)).toBeInTheDocument();
    });
});

describe("boxes with points", () => {
    it("draws the tiles as they arrive against the index's origin and offers the colour modes", async () => {
        renderViewer();
        await waitFor(() => expect(scene.addTile).toHaveBeenCalled());
        await screen.findByText("Points: 4 of 10 shown");
        const [bounds, frame] = scene.setViewBounds.mock.calls[0];
        expect(frame).toBe(true);
        // World bounds minus the origin 500000, 4100000, 0.
        expect(bounds).toEqual({ min: [0, 0, 0], max: [10, 10, 5] });
        expect(scene.setHeightRange).toHaveBeenCalledWith(0, 5);
        expect(scene.setColorMode).toHaveBeenCalledWith("rgb");
        expect(scene.setBoxes.mock.calls.at(-1)![1]).toEqual([500000, 4100000, 0]);
        const modes = within(screen.getByLabelText("Colour points by")).getAllByRole("option");
        expect(modes.map((option) => option.textContent)).toEqual(["Colour", "Height"]);
    });

    it("changes the colour mode and the point size in the scene", async () => {
        renderViewer();
        await screen.findByLabelText("Colour points by");
        fireEvent.change(screen.getByLabelText("Colour points by"), {
            target: { value: "height" },
        });
        expect(scene.setColorMode).toHaveBeenLastCalledWith("height");
        fireEvent.change(screen.getByLabelText("Point size"), { target: { value: "5" } });
        expect(scene.setPointSize).toHaveBeenLastCalledWith(5);
    });

    it("starts the confidence slider at the run's threshold and lists the boxes above it", async () => {
        renderViewer();
        await screen.findByText("Boxes (2 of 3)");
        expect(screen.getByLabelText("Minimum confidence")).toHaveValue("0.5");
        const rows = boxRows();
        expect(rows.map((row) => row.textContent)).toEqual(["chair90%", "table60%"]);
        await waitFor(() =>
            expect(scene.setBoxes.mock.calls.at(-1)![0].map((b: any) => b.id)).toEqual([
                "det_0001",
                "det_0002",
            ])
        );
    });

    it("shows every box when the sidecar has no run confidence", async () => {
        mockSidecar.mockResolvedValue(sidecarOk(boxes, { options: {} }));
        renderViewer();
        await screen.findByText("Boxes (3 of 3)");
    });

    it("follows the confidence slider", async () => {
        renderViewer();
        await screen.findByText("Boxes (2 of 3)");
        fireEvent.change(screen.getByLabelText("Minimum confidence"), { target: { value: "0.8" } });
        await screen.findByText("Boxes (1 of 3)");
        await waitFor(() =>
            expect(scene.setBoxes.mock.calls.at(-1)![0].map((b: any) => b.id)).toEqual(["det_0001"])
        );
    });

    it("hides a class when its checkbox is cleared and shows it again when set", async () => {
        renderViewer();
        await screen.findByText("Boxes (2 of 3)");
        const table = screen.getByRole("checkbox", { name: /table/ });
        fireEvent.click(table);
        await screen.findByText("Boxes (1 of 3)");
        await waitFor(() =>
            expect(scene.setBoxes.mock.calls.at(-1)![0].map((b: any) => b.label)).toEqual(["chair"])
        );
        fireEvent.click(table);
        await screen.findByText("Boxes (2 of 3)");
    });

    it("says which filter hides everything when no box passes", async () => {
        renderViewer();
        await screen.findByText("Boxes (2 of 3)");
        fireEvent.change(screen.getByLabelText("Minimum confidence"), { target: { value: "1" } });
        expect(
            await screen.findByText("No box passes the class and confidence filters.")
        ).toBeInTheDocument();
    });

    it("zooms to a box from its list row and marks it selected", async () => {
        renderViewer();
        await screen.findByText("Boxes (2 of 3)");
        fireEvent.click(boxRows()[1]);
        await waitFor(() => expect(scene.focusBox).toHaveBeenCalled());
        expect(scene.focusBox.mock.calls[0][0].id).toBe("det_0002");
        expect(scene.setSelected).toHaveBeenLastCalledWith("det_0002");
        expect(screen.getByRole("button", { pressed: true })).toHaveTextContent("table");
    });

    it("zooms to a box clicked in the scene", async () => {
        renderViewer();
        await waitFor(() => expect(mockCreateScene).toHaveBeenCalled());
        const onPick = mockCreateScene.mock.calls[0][2].onPick;
        act(() => onPick("det_0001"));
        expect(scene.focusBox.mock.calls[0][0].id).toBe("det_0001");
        act(() => onPick(null));
        expect(scene.setSelected).toHaveBeenLastCalledWith(null);
    });

    it("resets the view and hides and shows the panel", async () => {
        renderViewer();
        await screen.findByText("Boxes (2 of 3)");
        fireEvent.click(screen.getByRole("button", { name: "Reset view" }));
        expect(scene.resetView).toHaveBeenCalled();
        fireEvent.click(screen.getByRole("button", { name: "Hide panel" }));
        expect(screen.queryByTestId("pcl-panel")).toBeNull();
        fireEvent.click(screen.getByTitle("Show the box list and filters"));
        expect(screen.getByTestId("pcl-panel")).toBeInTheDocument();
    });

    it("tells the scene about a theme change", async () => {
        renderViewer();
        await screen.findByText("Boxes (2 of 3)");
        await act(async () => {
            document.body.classList.add("awsui-dark-mode");
            await Promise.resolve();
        });
        await waitFor(() => expect(scene.setTheme).toHaveBeenCalledWith(true));
    });

    it("warns about a file version the boxes were not made from, and about unversioned tiles", async () => {
        renderViewer({ versionId: "v-other" });
        expect(await screen.findByText(STALE_SIDECAR_NOTICE)).toBeInTheDocument();
        expect(await screen.findByText(NOT_VERSIONED_NOTICE)).toBeInTheDocument();
        expect(mockSidecar.mock.calls[0][0].versionId).toBeUndefined();
    });

    it("reads the sidecar at the asset version", async () => {
        renderViewer({ assetVersionId: "av1" });
        await screen.findByText("Boxes (2 of 3)");
        expect(mockSidecar.mock.calls[0][0]).toMatchObject({ assetVersionId: "av1" });
    });

    it("lets the user dismiss the notices", async () => {
        mockIndex.mockResolvedValue({ kind: "missing" });
        renderViewer();
        await screen.findByText(POINTS_NOT_AVAILABLE_NOTICE);
        fireEvent.click(screen.getByRole("button", { name: "Dismiss notices" }));
        expect(screen.queryByText(POINTS_NOT_AVAILABLE_NOTICE)).toBeNull();
    });
});

describe("a run with no boxes", () => {
    it("draws the points and says the run found no boxes", async () => {
        mockSidecar.mockResolvedValue(sidecarOk([]));
        renderViewer();
        expect(
            await screen.findByText("The run found no boxes at its confidence threshold of 0.5.")
        ).toBeInTheDocument();
        expect(screen.getAllByText("The run found no boxes.").length).toBeGreaterThan(0);
        expect(screen.queryByText(NOTHING_TO_SHOW_COPY.header)).toBeNull();
    });
});

describe("closing the viewer", () => {
    it("stops the loads and disposes the scene", async () => {
        const { unmount } = renderViewer();
        await waitFor(() => expect(mockCreateScene).toHaveBeenCalled());
        const signal = mockSidecar.mock.calls[0][0].signal as AbortSignal;
        expect(signal.aborted).toBe(false);
        unmount();
        expect(signal.aborted).toBe(true);
        expect(scene.dispose).toHaveBeenCalled();
    });

    it("builds nothing when it closes before the boxes arrive", async () => {
        let resolve: (value: unknown) => void = () => undefined;
        mockSidecar.mockReturnValue(new Promise((r) => (resolve = r)));
        const { unmount } = renderViewer();
        unmount();
        await act(async () => resolve(sidecarOk()));
        expect(mockCreateScene).not.toHaveBeenCalled();
    });

    it("starts over for another file", async () => {
        const { rerender } = renderViewer();
        await screen.findByText("Boxes (2 of 3)");
        mockSidecar.mockResolvedValue({ kind: "missing" });
        rerender(<PointCloudLabelsViewerComponent {...props} assetKey="asset1/other.laz" />);
        expect(await screen.findByText(NOT_LABELED_COPY.header)).toBeInTheDocument();
        expect(scene.dispose).toHaveBeenCalled();
    });
});

describe("a sidecar with thousands of boxes", () => {
    const thousands = Array.from({ length: 2500 }, (_, i) =>
        makeDetection(`det_${i}`, i % 2 ? "chair" : "table", 0.5 + (i % 500) / 1000)
    );

    it("draws and lists at most the 2,000 most confident and names the hidden count", async () => {
        mockSidecar.mockResolvedValue(sidecarOk(thousands, { options: {} }));
        renderViewer();
        expect(
            await screen.findByText(/Showing the 2,000 most confident boxes; 500 more boxes/)
        ).toBeInTheDocument();
        await waitFor(() => expect(scene.setBoxes.mock.calls.at(-1)![0]).toHaveLength(2000));
        const drawn = scene.setBoxes.mock.calls.at(-1)![0];
        expect(drawn[0].confidence).toBeGreaterThanOrEqual(drawn[1999].confidence);
        expect(boxRows()).toHaveLength(2000);
    });

    it("shows every box and no notice once a filter brings the count under the cap", async () => {
        mockSidecar.mockResolvedValue(sidecarOk(thousands, { options: {} }));
        renderViewer();
        await screen.findByText(/Showing the 2,000 most confident/);
        fireEvent.click(screen.getByRole("checkbox", { name: /table/ }));
        await waitFor(() =>
            expect(screen.queryByText(/Showing the 2,000 most confident/)).toBeNull()
        );
        await waitFor(() => expect(scene.setBoxes.mock.calls.at(-1)![0]).toHaveLength(1250));
    });
});

describe("a tile set whose colour is 0 throughout", () => {
    it("starts in intensity when the set has it and leaves colour selectable", async () => {
        mockIndex.mockResolvedValue(indexOk({ pointFormat: "xyzrgbi" }));
        mockTileSet.mockImplementation(async (_r: any, _a: string, _i: any, onTile: any) => {
            onTile(
                { file: "overview.bin", level: 0 },
                {
                    positions: new Float32Array(3),
                    colors: new Float32Array(3),
                    intensity: new Float32Array([0.5]),
                    count: 1,
                    dropped: 0,
                }
            );
            return { loaded: 1, failed: 0, points: 1, skippedForBudget: 0, firstFailure: null };
        });
        renderViewer();
        await waitFor(() => expect(scene.setColorMode).toHaveBeenLastCalledWith("intensity"));
        const select = await screen.findByLabelText("Colour points by");
        expect(select).toHaveValue("intensity");
        expect(
            within(select)
                .getAllByRole("option")
                .map((o) => o.textContent)
        ).toEqual(["Colour", "Intensity", "Height"]);
    });
});

describe("a tile set whose intensity is 0 throughout", () => {
    it("does not offer the intensity mode", async () => {
        mockIndex.mockResolvedValue(indexOk({ pointFormat: "xyzrgbi" }));
        mockTileSet.mockImplementation(async (_r: any, _a: string, _i: any, onTile: any) => {
            onTile(
                { file: "overview.bin", level: 0 },
                {
                    positions: new Float32Array(3),
                    colors: new Float32Array([0.2, 0.3, 0.4]),
                    intensity: new Float32Array(1),
                    count: 1,
                    dropped: 0,
                }
            );
            return { loaded: 1, failed: 0, points: 1, skippedForBudget: 0, firstFailure: null };
        });
        renderViewer();
        const select = await screen.findByLabelText("Colour points by");
        await waitFor(() =>
            expect(
                within(select)
                    .getAllByRole("option")
                    .map((o) => o.textContent)
            ).toEqual(["Colour", "Height"])
        );
        expect(select).toHaveValue("rgb");
    });
});

describe("the file version the host opened", () => {
    it("shows no notice when it is the version the tiles were made from", async () => {
        renderViewer({ versionId: "v1" });
        await screen.findByText("Boxes (2 of 3)");
        expect(screen.queryByText(NOT_VERSIONED_NOTICE)).toBeNull();
    });

    it("starts in height when the set has no intensity", async () => {
        mockTileSet.mockImplementation(async (_r: any, _a: string, _i: any, onTile: any) => {
            onTile(
                { file: "overview.bin", level: 0 },
                {
                    positions: new Float32Array(3),
                    colors: new Float32Array(3),
                    intensity: null,
                    count: 1,
                    dropped: 0,
                }
            );
            return { loaded: 1, failed: 0, points: 1, skippedForBudget: 0, firstFailure: null };
        });
        renderViewer();
        await waitFor(() => expect(scene.setColorMode).toHaveBeenLastCalledWith("height"));
    });

    it("keeps colour when the overview has colour", async () => {
        renderViewer();
        await screen.findByLabelText("Colour points by");
        expect(scene.setColorMode).not.toHaveBeenCalledWith("height");
        expect(screen.getByLabelText("Colour points by")).toHaveValue("rgb");
    });
});
