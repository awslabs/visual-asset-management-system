/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { timeRemainingInfo, FileUploadTableItem } from "./FileUploadTable";

const item = (over: Partial<FileUploadTableItem>): FileUploadTableItem => ({
    name: "a.glb",
    index: 0,
    size: 10,
    relativePath: "/a.glb",
    status: "In Progress",
    progress: 40,
    loaded: 4,
    total: 10,
    ...over,
});

describe("timeRemainingInfo", () => {
    it("says Unknown while a file is still uploading and no estimate exists", () => {
        expect(timeRemainingInfo(item({ loaded: 0, progress: 0 }))).toBe(
            " Time Remaining: Unknown"
        );
    });

    it("shows nothing for a finished file", () => {
        expect(timeRemainingInfo(item({ status: "Completed", progress: 100 }))).toBeUndefined();
    });

    it("shows nothing at 100 percent even before the status changes", () => {
        expect(timeRemainingInfo(item({ progress: 100 }))).toBeUndefined();
    });

    it("shows nothing for a failed or cancelled file", () => {
        expect(timeRemainingInfo(item({ status: "Failed" }))).toBeUndefined();
        expect(timeRemainingInfo(item({ status: "Cancelled" }))).toBeUndefined();
    });
});
