/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * A refused upload initialization (#1386).
 *
 * The server answers a request it refuses with a 400. Sending the same request again fails the
 * same way, so the error carries the server's reason in its own words, is marked refused, and
 * names the files the server listed by position (`refusedFileIndexes`) from the keys this client
 * sent; the server never returns a file name. Any other failure keeps the sequence wording and is
 * not marked refused, so the page still offers a retry.
 */

import { renderHook, act } from "@testing-library/react";

import { refusedFileNames, useMultiSequenceUpload } from "./useMultiSequenceUpload";
import AssetUploadService from "../../../services/AssetUploadService";

jest.mock("../../../services/AssetUploadService", () => ({
    __esModule: true,
    default: { initializeUpload: jest.fn() },
}));

const initializeUploadMock = AssetUploadService.initializeUpload as jest.Mock;

const KEYS = ["/model.glb", "/setup.exe", "/notes.txt", "/run.bat"];
const REFUSAL =
    "Files contain an unsupported file extension: 2 files use .bat, .exe, which uploads do not " +
    "accept. Remove these files from the upload, or rename a file whose extension is wrong, then " +
    "start the upload again.";

function httpError(status: number, message: string, body?: any) {
    return Object.assign(new Error(message), { status, body });
}

function buildArgs() {
    const sequence = {
        sequenceId: 1,
        files: KEYS.map((key, index) => ({ index, relativePath: key })),
        fileParts: new Map(),
    };
    const fileUploadItems = KEYS.map((key, index) => ({
        index,
        name: key.slice(1),
        relativePath: key,
        handle: new File(["abc"], key.slice(1)),
    }));
    return [sequence, "asset-1", "db-1", fileUploadItems] as any[];
}

async function runInit() {
    const { result } = renderHook(() => useMultiSequenceUpload());
    let outcome: { value?: any; error?: any } = {};
    await act(async () => {
        const pending = (result.current.initializeSequence as any)(...buildArgs()).then(
            (value: any) => (outcome = { value }),
            (error: any) => (outcome = { error })
        );
        await jest.advanceTimersByTimeAsync(10 * 60 * 1000);
        await pending;
    });
    return outcome;
}

describe("useMultiSequenceUpload — refused initialization", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        jest.useFakeTimers();
        jest.spyOn(console, "error").mockImplementation(() => undefined);
        jest.spyOn(console, "log").mockImplementation(() => undefined);
    });

    afterEach(() => {
        jest.useRealTimers();
        jest.restoreAllMocks();
    });

    it("reports a 400 in the server's words, marks it refused and names the files", async () => {
        initializeUploadMock.mockRejectedValueOnce(
            httpError(400, `VAMS General Error: ${REFUSAL}`, {
                message: `VAMS General Error: ${REFUSAL}`,
                refusedFileIndexes: [1, 3],
            })
        );

        const { error } = await runInit();

        expect(initializeUploadMock).toHaveBeenCalledTimes(1);
        expect(error.message).toBe(REFUSAL);
        expect(error.refused).toBe(true);
        expect(error.refusedFiles).toEqual(["/setup.exe", "/run.bat"]);
    });

    it("reports a 400 from a deployment without refusedFileIndexes, naming no file", async () => {
        initializeUploadMock.mockRejectedValueOnce(
            httpError(400, "VAMS General Error: Files contain an unsupported file extension")
        );

        const { error } = await runInit();

        expect(error.message).toBe("Files contain an unsupported file extension");
        expect(error.refused).toBe(true);
        expect(error.refusedFiles).toEqual([]);
    });

    it("keeps the sequence wording and stays retryable for a 504", async () => {
        initializeUploadMock.mockRejectedValueOnce(httpError(504, "Gateway Timeout"));

        const { error } = await runInit();

        expect(error.message).toBe("Sequence 1 initialization failed (504): Gateway Timeout");
        expect(error.refused).toBe(false);
        expect(error.refusedFiles).toEqual([]);
    });

    it("keeps a network error retryable", async () => {
        initializeUploadMock.mockRejectedValueOnce(new TypeError("Failed to fetch"));

        const { error } = await runInit();

        expect(error.message).toBe("Sequence 1 initialization failed (null): Failed to fetch");
        expect(error.refused).toBe(false);
    });
});

describe("refusedFileNames", () => {
    it("maps positions to the keys sent, in the server's order", () => {
        expect(refusedFileNames([3, 0], KEYS)).toEqual(["/run.bat", "/model.glb"]);
    });

    it("skips a position that is not a whole number inside the list", () => {
        expect(refusedFileNames([1, -1, 4, 1.5, "2", null], KEYS)).toEqual(["/setup.exe"]);
    });

    it("names no file when the field is missing or not a list", () => {
        expect(refusedFileNames(undefined, KEYS)).toEqual([]);
        expect(refusedFileNames("1", KEYS)).toEqual([]);
    });
});
