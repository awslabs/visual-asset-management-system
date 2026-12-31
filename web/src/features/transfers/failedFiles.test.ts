/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import Synonyms from "../../synonyms";
import { endingCopy } from "../../transfers/copy";
import type { TransferFile, TransferItem } from "../../transfers/types";
import { failedFilesCsv, failedFilesOf, failedFilesText, filterFailedFiles } from "./failedFiles";

function file(relativeKey: string, state: TransferFile["state"], error?: string): TransferFile {
    return { relativeKey, sizeBytes: 1, lastModified: 1, state, partsDone: 0, bytesDone: 0, error };
}

function item(overrides: Partial<TransferItem> = {}): TransferItem {
    return {
        id: "i",
        userId: "u",
        sessionId: "s",
        databaseId: "db",
        assetId: "a",
        completionMode: "autoMove",
        state: "failed",
        createdAt: 1,
        canResume: true,
        canAbort: true,
        files: [
            file("/a/one.bin", "done"),
            file("/a/two.bin", "done"),
            file("/a/three.bin", "uploaded"),
            file("/src/pipeline/run.py", "failed", "The folder name 'pipeline' is reserved"),
            file("/b.bin", "failed"),
        ],
        ...overrides,
    };
}

describe("failed files list", () => {
    it("lists every failed file with its reason, without the leading slash", () => {
        expect(failedFilesOf(item())).toEqual([
            { path: "src/pipeline/run.py", reason: "The folder name 'pipeline' is reserved" },
            { path: "b.bin", reason: "Failed" },
        ]);
    });

    it("filters by path or reason, ignoring case", () => {
        const entries = failedFilesOf(item());
        expect(filterFailedFiles(entries, "RESERVED")).toHaveLength(1);
        expect(filterFailedFiles(entries, "b.bin")).toHaveLength(1);
        expect(filterFailedFiles(entries, "  ")).toHaveLength(2);
    });

    it("writes CSV with quoted fields and a neutralised formula start", () => {
        const csv = failedFilesCsv([{ path: '=x"y', reason: "a,b" }]);
        expect(csv).toBe('path,reason\r\n"\'=x""y","a,b"\r\n');
    });

    it("writes one path: reason line per file", () => {
        expect(failedFilesText(failedFilesOf(item()))).toBe(
            "src/pipeline/run.py: The folder name 'pipeline' is reserved\nb.bin: Failed"
        );
    });
});

describe("ending action confirmation", () => {
    it("for autoMove says what is already in the asset and stays", () => {
        const text = endingCopy("abort", item()).lines.join(" ");
        expect(text).toContain("adds each file");
        expect(text).toContain(`2 of 5 files are already in the ${Synonyms.asset} and stay there.`);
        expect(text).toContain("This cannot be undone.");
    });

    it("for holdUntilComplete says nothing was added and the uploaded files are discarded", () => {
        const text = endingCopy("abort", item({ completionMode: "holdUntilComplete" })).lines.join(
            " "
        );
        expect(text).toContain("when the whole session completes");
        expect(text).toContain(`Nothing has been added to the ${Synonyms.asset} yet.`);
        expect(text).toContain("The 1 file uploaded so far is discarded");
    });

    it("submit in hold mode names what is added and what is left out", () => {
        const copy = endingCopy("submit", item({ completionMode: "holdUntilComplete" }));
        expect(copy.lines.join(" ")).toContain("The 3 files that uploaded are added");
        expect(copy.lines.join(" ")).toContain("The 2 files that failed are left out");
        expect(copy.danger).toBe(false);
    });

    it("dismiss says it only hides the row", () => {
        const copy = endingCopy("dismiss", item());
        expect(copy.lines[0]).toContain("only hides the row");
        expect(copy.lines.join(" ")).not.toContain("cannot be undone");
    });

    it("abort, submit and dismiss give the same already-in-the-asset sentence", () => {
        const sentence = `2 of 5 files are already in the ${Synonyms.asset} and stay there.`;
        for (const action of ["abort", "submit", "dismiss"] as const) {
            expect(endingCopy(action, item()).lines.join(" ")).toContain(sentence);
        }
    });

    it("without a session says nothing was sent", () => {
        expect(endingCopy("abort", item({ sessionId: undefined })).lines[0]).toContain(
            "nothing has been sent"
        );
    });
});
