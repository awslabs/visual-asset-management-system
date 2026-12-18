/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * What the Point Cloud Labels viewer draws over its scene is stacked by what it is: the panel the
 * user works in (and the button that shows it again) above the info box, a notice above the panel,
 * and the loading cover above all of them. While the open panel overlaps the info box, the info box
 * is not drawn. The scene and the data loaders are stand-ins; the real panel runs.
 */
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import PointCloudLabelsViewerComponent from "./PointCloudLabelsViewerComponent";
import { loadSidecar, loadTileIndex, loadTileSet } from "./labelsData";
import { createPointCloudScene } from "./PointCloudScene";
import { parseSidecar } from "./labelsContract";
import { POINTS_NOT_AVAILABLE_NOTICE } from "./labelsNotices";
import { makeDetection, makeSidecar } from "./labelsFixtures.testdata";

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

const HINT = "Mouse: Rotate | Wheel: Zoom | Right-click: Pan | Click a box: Zoom to it";

const closestPositioned = (el: HTMLElement, position: "fixed" | "absolute"): HTMLElement => {
    let node: HTMLElement | null = el;
    while (node && node.style.position !== position) node = node.parentElement;
    if (!node) throw new Error(`No ${position} element at or above ${el.tagName}`);
    return node;
};

// Whether `upper` is drawn above `lower`, two positioned siblings with a z-index each
const isDrawnAbove = (upper: HTMLElement, lower: HTMLElement): boolean => {
    expect(upper.parentElement).toBe(lower.parentElement);
    expect(upper.style.zIndex).not.toBe("");
    expect(lower.style.zIndex).not.toBe("");
    const zUpper = Number(upper.style.zIndex);
    const zLower = Number(lower.style.zIndex);
    if (zUpper !== zLower) return zUpper > zLower;
    return !!(lower.compareDocumentPosition(upper) & Node.DOCUMENT_POSITION_FOLLOWING);
};

const getPanel = () => screen.getByTestId("pcl-panel");
const getInfoBox = () => closestPositioned(screen.getByText(HINT), "absolute");

type Box = { left: number; top: number; right: number; bottom: number };
const PANEL_BOX: Box = { left: 10, top: 20, right: 310, bottom: 876 };
const INFO_OVER_PANEL: Box = { left: 164, top: 10, right: 404, bottom: 144 };
const INFO_BESIDE_PANEL: Box = { left: 1350, top: 10, right: 1590, bottom: 144 };

const layOut = (layout: { info: Box }) =>
    jest
        .spyOn(Element.prototype, "getBoundingClientRect")
        .mockImplementation(function (this: Element) {
            const el = this as HTMLElement;
            const isPanel = el.dataset?.testid === "pcl-panel";
            const isInfoBox = el.style?.position === "absolute" && !!el.textContent?.includes(HINT);
            const { left, top, right, bottom } = isPanel
                ? PANEL_BOX
                : isInfoBox
                ? layout.info
                : { left: 0, top: 0, right: 0, bottom: 0 };
            return { left, top, right, bottom, x: left, y: top, width: right - left } as DOMRect;
        });

const props = {
    assetId: "asset1",
    databaseId: "db1",
    assetKey: "asset1/scan.laz",
    viewerMode: "collapse",
    onViewerModeChange: jest.fn(),
};

describe("PointCloudLabelsViewerComponent stacking", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        (window as any).THREEBundle = { THREE: {}, OrbitControls: class {} };
        (loadSidecar as jest.Mock).mockResolvedValue({
            kind: "ok",
            sidecar: parseSidecar(makeSidecar([makeDetection("d1", "chair", 0.9)])),
        });
        (loadTileIndex as jest.Mock).mockResolvedValue({ kind: "missing" });
        (loadTileSet as jest.Mock).mockResolvedValue({});
        (createPointCloudScene as jest.Mock).mockImplementation(() => ({
            setBoxes: jest.fn(),
            setViewBounds: jest.fn(),
            setColorMode: jest.fn(),
            setPointSize: jest.fn(),
            setSelected: jest.fn(),
            setTheme: jest.fn(),
            resize: jest.fn(),
            dispose: jest.fn(),
        }));
    });

    afterEach(() => {
        delete (window as any).THREEBundle;
        jest.restoreAllMocks();
    });

    const renderViewer = async () => {
        render(<PointCloudLabelsViewerComponent {...props} />);
        await screen.findByText(HINT);
    };

    it("draws the panel above the info box", async () => {
        await renderViewer();
        expect(isDrawnAbove(getPanel(), getInfoBox())).toBe(true);
    });

    it("draws the button that shows the panel again above the info box", async () => {
        await renderViewer();
        fireEvent.click(screen.getByRole("button", { name: "Hide panel" }));
        expect(isDrawnAbove(screen.getByTitle("Show the box list and filters"), getInfoBox())).toBe(
            true
        );
    });

    it("draws a notice above the panel and the info box", async () => {
        await renderViewer();
        const notice = closestPositioned(screen.getByText(POINTS_NOT_AVAILABLE_NOTICE), "absolute");
        expect(notice).toContainElement(screen.getByRole("button", { name: "Dismiss notices" }));
        expect(isDrawnAbove(notice, getPanel())).toBe(true);
        expect(isDrawnAbove(notice, getInfoBox())).toBe(true);
    });

    it("stacks the loading cover above the panel", async () => {
        let finishTiles: (value: unknown) => void = () => undefined;
        (loadTileIndex as jest.Mock).mockReturnValue(new Promise((r) => (finishTiles = r)));
        render(<PointCloudLabelsViewerComponent {...props} />);
        await screen.findByTestId("pcl-panel");
        const ring = document.querySelector('[class^="loading-spinner-"]') as HTMLElement;
        const cover = closestPositioned(ring, "absolute");
        expect(cover).toHaveTextContent("Preparing the scene...");
        const coverZ = Number(cover.style.zIndex);
        expect(coverZ).toBeGreaterThan(Number(getPanel().style.zIndex));
        await act(async () => finishTiles({ kind: "missing" }));
        await waitFor(() => expect(screen.queryByText("Preparing the scene...")).toBeNull());
    });

    it("keeps the panel's bottom clear of the host's buttons on a narrow container", async () => {
        await renderViewer();
        expect(getPanel().style.bottom).toContain("--vams-viewer-footer-reserve");
    });

    describe("the info box beside the open panel", () => {
        it("is not drawn while the open panel overlaps it", async () => {
            layOut({ info: INFO_OVER_PANEL });
            await renderViewer();
            expect(getInfoBox()).not.toBeVisible();
            expect(getPanel()).toBeVisible();
        });

        it("is drawn when there is room beside the panel", async () => {
            layOut({ info: INFO_BESIDE_PANEL });
            await renderViewer();
            expect(getInfoBox()).toBeVisible();
        });

        it("is drawn while the panel is hidden and left out again when it is shown", async () => {
            layOut({ info: INFO_OVER_PANEL });
            await renderViewer();
            expect(getInfoBox()).not.toBeVisible();
            fireEvent.click(screen.getByRole("button", { name: "Hide panel" }));
            expect(getInfoBox()).toBeVisible();
            fireEvent.click(screen.getByTitle("Show the box list and filters"));
            expect(getInfoBox()).not.toBeVisible();
        });

        it("is drawn again when the window widens and leaves room", async () => {
            const layout = { info: INFO_OVER_PANEL };
            layOut(layout);
            await renderViewer();
            expect(getInfoBox()).not.toBeVisible();
            layout.info = INFO_BESIDE_PANEL;
            act(() => {
                fireEvent(window, new Event("resize"));
            });
            expect(getInfoBox()).toBeVisible();
        });
    });
});
