/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { datasetRefusalMessage } from "../../visualizerPlugin/core/viewerSelection";
import { PluginRegistry } from "../../visualizerPlugin/core/PluginRegistry";
import { useViewerRegistryReady } from "../../visualizerPlugin/core/useViewerRegistryReady";
import * as api from "./api/assetDataCatalogAPIService";
import * as selection from "./datasetSelection";
import OpenFilesPanel, { OPEN_FILES_NO_VIEWER_MESSAGE } from "./OpenFilesPanel";

jest.mock("./api/assetDataCatalogAPIService", () => ({ resolveDataCatalogQueryFiles: jest.fn() }));
jest.mock("./datasetSelection", () => ({
    ...jest.requireActual("./datasetSelection"),
    lookupFileStartNs: jest.fn(),
}));
jest.mock("../../visualizerPlugin/core/useViewerRegistryReady", () => ({
    useViewerRegistryReady: jest.fn(),
}));
const mockViewer = jest.fn();
jest.mock("../../visualizerPlugin/components/DynamicViewer", () => ({
    DynamicViewer: (props: any) => {
        mockViewer(props);
        return <div data-testid="dynamic-viewer" />;
    },
}));
jest.mock("../../visualizerPlugin/core/PluginRegistry", () => ({
    PluginRegistry: { getInstance: jest.fn() },
}));

const mockResolve = api.resolveDataCatalogQueryFiles as jest.Mock;
const mockLookup = selection.lookupFileStartNs as jest.Mock;
const mockReady = useViewerRegistryReady as jest.Mock;
const mockInstance = PluginRegistry.getInstance as jest.Mock;
const Q = "Asset is quarantined and cannot be queried";

const config = (maxFiles = 2, extensions = [".mp4"]) => ({
    supportedExtensions: extensions,
    datasetMode: { enabled: true, maxFiles },
});
const registry = (...configs: any[]) =>
    mockInstance.mockReturnValue({
        getAllPluginMetadata: () => configs.map((c) => ({ config: c })),
    });
const file = (key: string) => ({
    databaseId: "db1",
    assetId: "a1",
    relativeFileKey: key,
    versionId: null,
});
const request = {
    table: "t",
    mode: "files" as const,
    where: { kind: "timeRange" as const, ref: { column: "ts" }, from: 1n, to: 2n },
};
const settle = () =>
    act(async () => {
        await Promise.resolve();
        await Promise.resolve();
    });
const open = async (props: Record<string, unknown> = {}) => {
    render(
        <OpenFilesPanel
            queryId="q1"
            request={request}
            scope={{ databaseId: "db1", assetId: "a1" }}
            onDismiss={jest.fn()}
            {...(props as object)}
        />
    );
    await settle();
};
const button = (name: string) => screen.getByRole("button", { name });
const isDisabled = (element: HTMLElement) =>
    element.hasAttribute("disabled") || element.getAttribute("aria-disabled") === "true";

beforeEach(() => {
    jest.clearAllMocks();
    mockReady.mockReturnValue(true);
    registry(config());
    mockLookup.mockResolvedValue({});
    mockResolve.mockResolvedValue([
        true,
        { files: [file("/clip.mp4"), file("/b.mp4")], NextToken: null },
    ]);
});

describe("OpenFilesPanel", () => {
    test("pages A9 at 200 until NextToken is null", async () => {
        mockResolve
            .mockResolvedValueOnce([true, { files: [file("/a.mp4")], NextToken: "t1" }])
            .mockResolvedValueOnce([true, { files: [file("/b.mp4")], NextToken: null }]);
        await open();
        await settle();
        expect(mockResolve).toHaveBeenCalledTimes(2);
        expect(mockResolve.mock.calls[0][1]).toEqual({ startingToken: undefined, pageSize: 200 });
        expect(mockResolve.mock.calls[1][1]).toEqual({ startingToken: "t1", pageSize: 200 });
    });

    test("stops at 1,500 files", async () => {
        let call = 0;
        mockResolve.mockImplementation(async () => {
            const base = call++ * 200;
            return [
                true,
                {
                    files: Array.from({ length: 200 }, (_v, i) => file(`/f${base + i}.mp4`)),
                    NextToken: "more",
                },
            ];
        });
        await open();
        for (let i = 0; i < 10; i++) await settle();
        expect(mockResolve).toHaveBeenCalledTimes(8);
    }, 20000);

    test("says when more files matched than the 1,500 listed", async () => {
        let call = 0;
        mockResolve.mockImplementation(async () => {
            const base = call++ * 200;
            return [
                true,
                {
                    files: Array.from({ length: 200 }, (_v, i) => file(`/g${base + i}.mp4`)),
                    NextToken: "more",
                },
            ];
        });
        await open();
        for (let i = 0; i < 10; i++) await settle();
        expect(screen.getByText(/first 1,500 are listed/)).toBeTruthy();
    }, 20000);

    test("says nothing about a cap when every file is listed", async () => {
        await open();
        expect(screen.queryByText(/first 1,500 are listed/)).toBeNull();
    });

    test("names each selection checkbox by its file", async () => {
        await open();
        expect(screen.getByRole("checkbox", { name: "Select clip.mp4" })).toBeTruthy();
    });

    test("opens DynamicViewer in dataset mode with the selected files and the dataset context", async () => {
        mockLookup.mockResolvedValue({ "/clip.mp4": "10" });
        await open();
        fireEvent.click(button("Open"));
        await settle();
        const props = mockViewer.mock.calls[mockViewer.mock.calls.length - 1][0];
        expect(props.mode).toBe("dataset");
        expect(props.files.map((f: any) => f.key)).toEqual(["/clip.mp4", "/b.mp4"]);
        expect(props.datasetContext).toEqual({
            sourceId: "q1",
            timeRange: { startNs: "1", endNs: "2" },
            fileStartNs: { "/clip.mp4": "10" },
        });
        expect(props.assetId).toBe("a1");
        expect(props.databaseId).toBe("db1");
    });

    test("skips the start lookup without a time range", async () => {
        await open({ request: { table: "t", mode: "files" } });
        fireEvent.click(button("Open"));
        await settle();
        expect(mockLookup).not.toHaveBeenCalled();
        expect(mockViewer.mock.calls[mockViewer.mock.calls.length - 1][0].datasetContext).toEqual({
            sourceId: "q1",
        });
    });

    test("an A9 page refused for a quarantined asset shows the API's refusal and opens no viewer", async () => {
        mockResolve.mockResolvedValue([false, { status: 400, message: Q, blocked: false }]);
        await open();
        expect(screen.getByText(Q)).toBeTruthy();
        expect(screen.queryByTestId("dynamic-viewer")).toBeNull();
    });

    test("an A9 page refused for a disconnected bucket shows the API's message", async () => {
        const message = "The storage bucket of this asset is not connected.";
        mockResolve.mockResolvedValue([false, { status: 409, message, blocked: false }]);
        await open();
        expect(screen.getByText(message)).toBeTruthy();
        expect(screen.queryByTestId("dynamic-viewer")).toBeNull();
    });

    test("Open waits for the viewer registry", async () => {
        mockReady.mockReturnValue(false);
        await open();
        expect(isDisabled(button("Open"))).toBe(true);
    });

    test("Open is enabled when a viewer admits the selection", async () => {
        await open();
        expect(isDisabled(button("Open"))).toBe(false);
    });

    test("Open is disabled with the viewers' cap message when the set is too large", async () => {
        mockResolve.mockResolvedValue([
            true,
            { files: [file("/a.mp4"), file("/b.mp4"), file("/c.mp4")], NextToken: null },
        ]);
        await open();
        expect(isDisabled(button("Open"))).toBe(true);
        const message = datasetRefusalMessage([config()] as any, [".mp4"], 3)!;
        fireEvent.mouseEnter(button("Open"));
        fireEvent.focus(button("Open"));
        expect(document.body.textContent).toContain(message);
    });

    test("Open is disabled with the no-viewer message when no viewer takes the type", async () => {
        registry(config(5, [".csv"]));
        await open();
        expect(isDisabled(button("Open"))).toBe(true);
        fireEvent.focus(button("Open"));
        expect(document.body.textContent).toContain(OPEN_FILES_NO_VIEWER_MESSAGE);
    });
});
