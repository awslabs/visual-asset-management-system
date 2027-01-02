/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The asset-page tab lane (addons/addonAssetTabs.ts, custom/customAssetTabs.ts): TabbedContainer
 * shows an entry after the core tabs, the Download Queue tab and the earlier lane, only when its
 * predicate resolves true for the asset, and never lets an entry replace a core tab.
 */

import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import TabbedContainer from "../components/asset/TabbedContainer";
import { isZipDownloadsEnabled } from "../components/zipDownloads/zipDownloads";

jest.mock("../components/asset/tabs/FileManagerTab", () => ({
    __esModule: true,
    default: () => <div data-testid="file-manager-stub" />,
}));
jest.mock("../components/asset/tabs/AssetLinksTab", () => ({
    __esModule: true,
    default: () => <div />,
}));
jest.mock("../components/asset/tabs/AssetExecutionsTab", () => ({
    __esModule: true,
    default: () => <div />,
}));
jest.mock("../components/asset/tabs/CommentsTab", () => ({
    __esModule: true,
    default: () => <div />,
}));
jest.mock("../components/asset/tabs/VersionsTab", () => ({
    __esModule: true,
    default: () => <div />,
}));
jest.mock("../components/asset/tabs/ComplianceTab", () => ({
    __esModule: true,
    default: () => <div data-testid="compliance-stub" />,
}));
jest.mock("../components/asset/tabs/ZipDownloadsTab", () => ({
    __esModule: true,
    default: () => <div />,
}));
jest.mock("../components/zipDownloads/zipDownloads", () => ({
    ...jest.requireActual("../components/zipDownloads/zipDownloads"),
    isZipDownloadsEnabled: jest.fn(() => false),
}));
jest.mock("./addonAssetTabs", () => ({ addonAssetTabs: [] }));
jest.mock("../custom/customAssetTabs", () => ({ customAssetTabs: [] }));

const addonLane = (): any[] => require("./addonAssetTabs").addonAssetTabs;
const customLane = (): any[] => require("../custom/customAssetTabs").customAssetTabs;

const LaneStub = (props: any) => <div data-testid="lane-stub">{JSON.stringify(props)}</div>;
const entry = (
    id: string,
    label: string,
    visible: (context?: any) => Promise<boolean>,
    Tab: any = React.lazy(() => Promise.resolve({ default: LaneStub }))
) => ({
    id,
    label,
    Tab,
    isVisible: jest.fn(visible),
});

const labels = () => screen.getAllByRole("tab").map((tab) => tab.textContent);
const renderContainer = (props: any = {}) =>
    render(
        <TabbedContainer
            assetName="A"
            assetId="a1"
            databaseId="db1"
            assetVersionId="3"
            {...props}
        />
    );

describe("asset-page tab lane", () => {
    let errorSpy: jest.SpyInstance;
    beforeEach(() => {
        addonLane().length = 0;
        customLane().length = 0;
        (isZipDownloadsEnabled as jest.Mock).mockReturnValue(false);
        errorSpy = jest.spyOn(console, "error").mockImplementation(() => undefined);
    });
    afterEach(() => errorSpy.mockRestore());

    it("renders the seven core tabs (Jobs last) and no other when both lanes are empty", async () => {
        renderContainer();
        await act(async () => undefined);
        expect(labels()).toHaveLength(7);
        expect(labels()[0]).toBe("File Manager (v3)");
        expect(labels()[5]).toBe("Compliance");
        expect(labels()[6]).toBe("Jobs");
        expect(errorSpy).not.toHaveBeenCalled();
    });

    it("orders the tabs core, then add-on, then custom", async () => {
        addonLane().push(entry("addon-one", "Addon One", async () => true));
        customLane().push(entry("custom-one", "Custom One", async () => true));
        renderContainer();
        await waitFor(() => expect(labels()).toHaveLength(9));
        expect(labels().slice(-2)).toEqual(["Addon One", "Custom One"]);
    });

    it("puts the lane tabs after the Download Queue tab", async () => {
        (isZipDownloadsEnabled as jest.Mock).mockReturnValue(true);
        addonLane().push(entry("addon-one", "Addon One", async () => true));
        renderContainer();
        await waitFor(() => expect(labels()).toHaveLength(9));
        expect(labels().slice(-2)).toEqual(["Download Queue", "Addon One"]);
    });

    it.each([
        ["resolves false", () => Promise.resolve(false)],
        ["rejects", () => Promise.reject(new Error("no"))],
        ["is pending", () => new Promise<boolean>(() => undefined)],
    ])("hides a tab whose predicate %s", async (_name, predicate) => {
        const hidden = entry("addon-hidden", "Hidden", predicate as any);
        addonLane().push(hidden);
        renderContainer();
        await act(async () => undefined);
        expect(hidden.isVisible).toHaveBeenCalledTimes(1);
        expect(labels()).toHaveLength(7);
    });

    it("hides a tab whose predicate throws synchronously and keeps the core tabs", async () => {
        const thrower = entry("addon-throws", "Throws", (() => {
            throw new Error("sync");
        }) as any);
        addonLane().push(thrower);
        renderContainer();
        await act(async () => undefined);
        expect(thrower.isVisible).toHaveBeenCalledTimes(1);
        expect(labels()).toHaveLength(7);
    });

    it("returns to File Manager when the active lane tab is hidden by an asset change", async () => {
        addonLane().push(
            entry("addon-one", "Addon One", async ({ assetId }: any) => assetId === "a1")
        );
        const { rerender } = renderContainer();
        await userEvent.click(await screen.findByRole("tab", { name: "Addon One" }));
        rerender(
            <TabbedContainer assetName="B" assetId="a2" databaseId="db1" assetVersionId="3" />
        );
        await waitFor(() => expect(labels()).toHaveLength(7));
        expect(screen.getByRole("tab", { name: /File Manager/ })).toHaveAttribute(
            "aria-selected",
            "true"
        );
    });

    it("skips an entry that repeats a core id and keeps the core tab", async () => {
        const dup = entry("compliance", "Dup", async () => true);
        addonLane().push(dup);
        renderContainer();
        await act(async () => undefined);
        expect(labels()).toHaveLength(7);
        expect(dup.isVisible).not.toHaveBeenCalled();
        expect(errorSpy.mock.calls.flat().join(" ")).toContain("compliance");
    });

    it("skips an entry that repeats the Download Queue id while Download as Zip is on", async () => {
        (isZipDownloadsEnabled as jest.Mock).mockReturnValue(true);
        addonLane().push(entry("zipDownloads", "Dup", async () => true));
        renderContainer();
        await act(async () => undefined);
        expect(labels()).toHaveLength(8);
        expect(labels()).not.toContain("Dup");
    });

    it("skips a custom entry that repeats an add-on id", async () => {
        addonLane().push(entry("shared", "Addon Wins", async () => true));
        customLane().push(entry("shared", "Custom Loses", async () => true));
        renderContainer();
        await waitFor(() => expect(labels()).toHaveLength(8));
        expect(labels()).toContain("Addon Wins");
        expect(labels()).not.toContain("Custom Loses");
    });

    it("never loads a hidden tab's module, and loads a visible one once it is selected", async () => {
        const hiddenFactory = jest.fn();
        const visibleFactory = jest.fn(() => Promise.resolve({ default: LaneStub }));
        addonLane().push(
            entry("addon-hidden", "Hidden", async () => false, React.lazy(hiddenFactory as any)),
            entry("addon-visible", "Visible", async () => true, React.lazy(visibleFactory as any))
        );
        renderContainer();
        const tab = await screen.findByRole("tab", { name: "Visible" });
        expect(visibleFactory).not.toHaveBeenCalled();
        await userEvent.click(tab);
        expect(await screen.findByTestId("lane-stub")).toBeInTheDocument();
        expect(visibleFactory).toHaveBeenCalledTimes(1);
        expect(hiddenFactory).not.toHaveBeenCalled();
    });

    it("runs each predicate once per asset and again for a new asset", async () => {
        const lane = entry("addon-one", "Addon One", async () => true);
        addonLane().push(lane);
        const { rerender } = renderContainer();
        await screen.findByRole("tab", { name: "Addon One" });
        rerender(
            <TabbedContainer assetName="A" assetId="a1" databaseId="db1" assetVersionId="3" />
        );
        expect(lane.isVisible).toHaveBeenCalledTimes(1);
        rerender(
            <TabbedContainer assetName="B" assetId="a2" databaseId="db1" assetVersionId="3" />
        );
        await waitFor(() => expect(lane.isVisible).toHaveBeenCalledTimes(2));
        expect(lane.isVisible).toHaveBeenLastCalledWith({ databaseId: "db1", assetId: "a2" });
    });

    it("passes the asset props and isActive to a lane tab", async () => {
        addonLane().push(entry("addon-one", "Addon One", async () => true));
        renderContainer();
        await userEvent.click(await screen.findByRole("tab", { name: "Addon One" }));
        const props = JSON.parse((await screen.findByTestId("lane-stub")).textContent as string);
        expect(props).toEqual({
            databaseId: "db1",
            assetId: "a1",
            assetName: "A",
            assetVersionId: "3",
            isActive: true,
        });
    });

    it("opens the visible lane tab that requestedTabId names once its predicate resolves", async () => {
        let resolve: (v: boolean) => void = () => undefined;
        addonLane().push(
            entry("addon-one", "Addon One", () => new Promise<boolean>((r) => (resolve = r)))
        );
        renderContainer({ requestedTabId: "addon-one" });
        expect(screen.getByRole("tab", { name: /File Manager/ })).toHaveAttribute(
            "aria-selected",
            "true"
        );
        await act(async () => undefined); // the predicate is called in a microtask
        await act(async () => resolve(true));
        await waitFor(() =>
            expect(screen.getByRole("tab", { name: "Addon One" })).toHaveAttribute(
                "aria-selected",
                "true"
            )
        );
    });

    it("falls back to File Manager when requestedTabId names a hidden lane tab", async () => {
        addonLane().push(entry("addon-one", "Addon One", async () => false));
        renderContainer({ requestedTabId: "addon-one" });
        await act(async () => undefined);
        expect(screen.getByRole("tab", { name: /File Manager/ })).toHaveAttribute(
            "aria-selected",
            "true"
        );
    });
});
