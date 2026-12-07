/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * A file operation whose request got no reply rejects with a `TypeError` carrying
 * `WRITE_OUTCOME_UNKNOWN_MESSAGE`, so its callers can tell it apart and say that the operation may
 * have been carried out; a refused call keeps the API's message.
 */

import {
    archiveFile,
    copyFile,
    deleteAssetPreview,
    moveFile,
    processMultipleFileOperations,
    unarchiveFile,
} from "./FileOperationsService";
import { isNetworkFailure, WRITE_OUTCOME_UNKNOWN_MESSAGE } from "./networkFailure";

const mockPost = jest.fn();
const mockDel = jest.fn();
jest.mock("./apiClient", () => ({
    apiClient: {
        post: (...args: any[]) => mockPost(...args),
        del: (...args: any[]) => mockDel(...args),
    },
}));

const operations: [string, () => Promise<unknown>, jest.Mock][] = [
    [
        "moveFile",
        () => moveFile("db1", "a1", { sourcePath: "/a", destinationPath: "/b" }),
        mockPost,
    ],
    [
        "copyFile",
        () => copyFile("db1", "a1", { sourcePath: "/a", destinationPath: "/b" }),
        mockPost,
    ],
    ["unarchiveFile", () => unarchiveFile("db1", "a1", { filePath: "/a" }), mockPost],
    ["archiveFile", () => archiveFile("db1", "a1", { filePath: "/a" }), mockDel],
    ["deleteAssetPreview", () => deleteAssetPreview("db1", "a1"), mockDel],
];

const rejection = (call: () => Promise<unknown>) =>
    call().then(
        () => {
            throw new Error("expected a rejection");
        },
        (error) => error
    );

describe.each(operations)("%s", (_name, call, request) => {
    beforeEach(() => {
        jest.clearAllMocks();
        jest.spyOn(console, "error").mockImplementation(() => undefined);
    });

    afterEach(() => {
        jest.restoreAllMocks();
    });

    it("rejects a request that got no reply as a write with an unknown outcome", async () => {
        request.mockRejectedValue(new TypeError("Failed to fetch"));

        const error = await rejection(call);

        expect(isNetworkFailure(error)).toBe(true);
        expect(error.message).toBe(WRITE_OUTCOME_UNKNOWN_MESSAGE);
    });

    it("[control] keeps the API's message for a refused call", async () => {
        request.mockRejectedValue(Object.assign(new Error("Not Authorized"), { status: 403 }));

        const error = await rejection(call);

        expect(isNetworkFailure(error)).toBe(false);
        expect(error.message).toBe("Not Authorized");
    });
});

describe("processMultipleFileOperations", () => {
    it("reports a file whose move got no reply as one that may have moved", async () => {
        jest.spyOn(console, "error").mockImplementation(() => undefined);
        mockPost.mockRejectedValue(new TypeError("Failed to fetch"));

        const results = await processMultipleFileOperations("db1", "a1", ["/a.glb"], "/d/", "move");

        expect(results).toEqual([
            { filePath: "/a.glb", success: false, error: WRITE_OUTCOME_UNKNOWN_MESSAGE },
        ]);
    });
});
