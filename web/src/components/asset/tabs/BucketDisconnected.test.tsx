/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * An asset on a disconnected bucket registration (#1769): the page asks for no file listing and offers no
 * workflow launch (the API answers 409 for both), and the files panel says why. Nothing changes when the
 * asset is active or the API sent no `bucketStatus`.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import FileManagerTab from "./FileManagerTab";
import AssetExecutionsTab from "./AssetExecutionsTab";
import {
    BucketDisconnectedContext,
    BUCKET_DISCONNECTED_REASON,
    isBucketDisconnected,
} from "../../../context/BucketDisconnectedContext";

jest.mock("../../filemanager/EnhancedFileManager", () => ({
    EnhancedFileManager: () => <div data-testid="file-manager" />,
}));
const mockBoard = jest.fn((props: any) => <div data-testid="board">{`${props.allowExecute}`}</div>);
jest.mock("../../../features/orchestration/executions/ExecutionsBoard", () => ({
    __esModule: true,
    default: (props: any) => mockBoard(props),
}));

const renderTab = (ui: React.ReactElement, disconnected: boolean) =>
    render(
        <MemoryRouter initialEntries={["/databases/db1/assets/a1"]}>
            <Routes>
                <Route
                    path="/databases/:databaseId/assets/:assetId"
                    element={
                        <BucketDisconnectedContext.Provider value={disconnected}>
                            {ui}
                        </BucketDisconnectedContext.Provider>
                    }
                />
            </Routes>
        </MemoryRouter>
    );

describe("files panel", () => {
    it("states the reason and mounts no file manager for a disconnected bucket", () => {
        renderTab(<FileManagerTab assetName="A" />, true);
        expect(screen.queryByTestId("file-manager")).toBeNull();
        expect(screen.getByText(BUCKET_DISCONNECTED_REASON)).toBeTruthy();
    });

    it("mounts the file manager otherwise", () => {
        renderTab(<FileManagerTab assetName="A" />, false);
        expect(screen.getByTestId("file-manager")).toBeTruthy();
    });
});

describe("executions panel", () => {
    it.each([
        [true, "false"],
        [false, "true"],
    ])("with a disconnected bucket = %s, allowExecute is %s", (disconnected, expected) => {
        renderTab(<AssetExecutionsTab databaseId="db1" assetId="a1" isActive />, disconnected);
        expect(screen.getByTestId("board")).toHaveTextContent(expected);
    });
});

describe("isBucketDisconnected", () => {
    it.each([
        [{ bucketStatus: "disconnected" }, true],
        [{ bucketStatus: "active" }, false],
        [{}, false],
        [null, false],
        [undefined, false],
    ])("%j is %s", (record, expected) => {
        expect(isBucketDisconnected(record as any)).toBe(expected);
    });
});
