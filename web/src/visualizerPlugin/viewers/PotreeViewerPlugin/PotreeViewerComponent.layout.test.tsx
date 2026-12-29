/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * What a mouse can reach in the Potree viewer (#3093). jsdom does no layout, so these read the
 * structure and styles that decide it: the version notice sits in its own row above the viewer
 * instead of over Potree's menu toggle and sidebar, the container Potree positions its render area
 * and sidebar in is positioned, and the plugin's stylesheet lets annotation labels in Potree's
 * pointer-transparent annotation container take the mouse.
 */
import fs from "fs";
import path from "path";
import React from "react";
import { render, screen, waitFor, fireEvent } from "@testing-library/react";
import PotreeViewerComponent from "./PotreeViewerComponent";

jest.mock("./dependencies", () => {
    class MockViewer {
        orbitControls = {};
        scene = { addPointCloud: jest.fn() };
        renderer = { setAnimationLoop: jest.fn(), dispose: jest.fn() };
        setEDLEnabled = jest.fn();
        setFOV = jest.fn();
        setPointBudget = jest.fn();
        setClipTask = jest.fn();
        loadSettingsFromURL = jest.fn();
        setControls = jest.fn();
        loadGUI = jest.fn();
        setLanguage = jest.fn();
        fitToScreen = jest.fn();
    }
    const potree = {
        Viewer: MockViewer,
        ClipTask: { SHOW_INSIDE: 1 },
        PointSizeType: { FIXED: 0 },
        loadPointCloud: () => Promise.resolve({ pointcloud: { material: {} } }),
    };
    return {
        PotreeDependencyManager: {
            loadPotree: jest.fn(() => Promise.resolve(potree)),
            cleanup: jest.fn(),
        },
    };
});
jest.mock("../../../services/appCache", () => ({
    appCache: { getItem: () => ({ api: "https://api.example/api/" }) },
}));
jest.mock("../../../utils/authTokenUtils", () => ({
    getDualAuthorizationHeader: jest.fn(() => Promise.resolve("Bearer t")),
}));

const NOTICE = /This viewer does not support loading files from specific asset versions/;

/** The declarations of the first rule whose selector is exactly `selector`. */
function rule(css: string, selector: string): Record<string, string> {
    const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const match = new RegExp(`(?:^|\\n)\\s*${escaped}\\s*\\{([^}]*)\\}`).exec(css);
    if (!match) throw new Error(`no rule for ${selector}`);
    const out: Record<string, string> = {};
    for (const decl of match[1].split(";")) {
        const [prop, ...value] = decl.split(":");
        if (prop.trim() && value.length) out[prop.trim()] = value.join(":").trim();
    }
    return out;
}

const mount = (versionId?: string) =>
    render(
        <PotreeViewerComponent
            {...({
                assetId: "asset1",
                databaseId: "db1",
                assetKey: "asset1/cloud.las",
                versionId,
            } as any)}
        />
    );

beforeEach(() => {
    jest.spyOn(console, "log").mockImplementation(() => undefined);
});

afterEach(() => {
    jest.restoreAllMocks();
});

describe("Potree viewer layout under the mouse", () => {
    it("lets an annotation label in Potree's annotation container take the mouse", () => {
        const css = fs.readFileSync(path.join(__dirname, "PotreeViewerComponent.css"), "utf8");
        const labels = rule(css, "#potree_annotation_container .annotation");
        // Not !important: Potree's inline none on a label while the camera moves must still win.
        expect(labels["pointer-events"]).toBe("auto");
    });

    it("imports the stylesheet that holds the label rule", () => {
        const component = fs.readFileSync(
            path.join(__dirname, "PotreeViewerComponent.tsx"),
            "utf8"
        );
        expect(component).toContain('import "./PotreeViewerComponent.css";');
    });

    it("puts the version notice in its own row above the viewer, not over it", async () => {
        const { container } = mount("v1");
        const notice = (await screen.findByText(NOTICE)).parentElement as HTMLElement;
        const root = container.querySelector("#potree-root") as HTMLElement;
        const viewer = container.querySelector("#potree_container") as HTMLElement;

        expect(root.style.display).toBe("flex");
        expect(root.style.flexDirection).toBe("column");
        expect(notice.parentElement).toBe(root);
        expect(notice.nextElementSibling).toBe(viewer);
        expect(notice.style.position).toBe("");
        expect(notice.style.zIndex).toBe("");
        expect(viewer.style.position).toBe("relative");
        expect(viewer.style.flex).toBe("1 1 auto");
    });

    it("keeps Potree's render area and sidebar inside the positioned container", async () => {
        const { container } = mount();
        await waitFor(() => expect(container.querySelector("#potree_container")).not.toBeNull());
        const viewer = container.querySelector("#potree_container") as HTMLElement;

        expect(viewer.querySelector(":scope > #potree_render_area")).not.toBeNull();
        expect(viewer.querySelector(":scope > #potree_sidebar_container")).not.toBeNull();
        expect(screen.queryByText(NOTICE)).toBeNull();
    });

    it("gives the viewer the whole height once the notice is dismissed", async () => {
        const { container } = mount("v1");
        await screen.findByText(NOTICE);
        fireEvent.click(screen.getByTitle("Dismiss"));

        const root = container.querySelector("#potree-root") as HTMLElement;
        expect(screen.queryByText(NOTICE)).toBeNull();
        expect(root.children).toHaveLength(1);
        expect(root.firstElementChild?.id).toBe("potree_container");
    });
});
