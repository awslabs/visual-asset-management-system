/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import UploadRow from "./UploadRow";
import { PANEL_COPY } from "../../../transfers/copy";
import type { TransferItem } from "../../../transfers/types";

jest.mock("../useSavedAccess", () => ({
    useSavedAccess: () => ({ available: false, note: "" }),
}));
jest.mock("../../../transfers", () => ({ getTransferEngine: () => ({}) }));

const item = (overrides: Partial<TransferItem> = {}): TransferItem => ({
    id: "item-1",
    userId: "u1",
    sessionId: "s1",
    databaseId: "db1",
    assetId: "a1",
    completionMode: "autoMove",
    state: "succeeded",
    createdAt: 0,
    files: [{ relativeKey: "/a.bin", size: 10, state: "done" } as any],
    canResume: false,
    canAbort: false,
    ...overrides,
});

describe("UploadRow: files a workflow trigger did not launch (O3)", () => {
    it("shows one line on a completed upload when the API reported such files", () => {
        render(<UploadRow item={item({ filesNotLaunchedByTriggers: 1500 })} />);
        expect(screen.getByTestId("transfer-files-not-launched")).toHaveTextContent(
            PANEL_COPY.filesNotLaunched(1500)
        );
    });

    it("shows nothing without the count", () => {
        render(<UploadRow item={item()} />);
        expect(screen.queryByTestId("transfer-files-not-launched")).toBeNull();
    });

    it("shows nothing on a row that is not complete", () => {
        render(<UploadRow item={item({ state: "failed", filesNotLaunchedByTriggers: 3 })} />);
        expect(screen.queryByTestId("transfer-files-not-launched")).toBeNull();
    });

    it("words one file and several files", () => {
        expect(PANEL_COPY.filesNotLaunched(1)).toContain("1 file of this upload");
        expect(PANEL_COPY.filesNotLaunched(2)).toContain("2 files of this upload");
    });
});
