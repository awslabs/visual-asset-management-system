/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Permanent rule test (not a temporary change test): every web call to the download or stream API
 * names why the file is read (`downloadContext`, usage metrics #3103), so a new viewer or component
 * cannot silently count its reads as normal downloads.
 *
 * The compile-time guard is the required `downloadContext` field of `DownloadAssetParams`; this test
 * covers what the compiler cannot see: calls whose argument is an `any`-typed object, and a download
 * or stream route built by hand outside the two service files and `downloadContext.ts`.
 */

import * as fs from "fs";
import * as path from "path";
import {
    buildFileStreamUrl,
    downloadContextBody,
    withDownloadContextQuery,
} from "./downloadContext";

const SRC = path.resolve(__dirname, "..");

function sourceFiles(dir: string, found: string[] = []): string[] {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
        const full = path.join(dir, entry.name);
        if (entry.isDirectory()) {
            if (entry.name === "node_modules" || entry.name === "__tests__") continue;
            sourceFiles(full, found);
        } else if (
            /\.(ts|tsx)$/.test(entry.name) &&
            !/\.(test|testdata)\.(ts|tsx)$/.test(entry.name) &&
            !entry.name.endsWith(".d.ts")
        ) {
            found.push(full);
        }
    }
    return found;
}

/** The text of the argument of the call whose `(` is at `open`. */
function argumentText(source: string, open: number): string {
    let depth = 0;
    for (let i = open; i < source.length; i++) {
        if (source[i] === "(") depth++;
        else if (source[i] === ")" && --depth === 0) return source.slice(open + 1, i);
    }
    return source.slice(open + 1);
}

const FILES = sourceFiles(SRC).map((file) => ({
    file,
    rel: path.relative(SRC, file),
    source: fs.readFileSync(file, "utf8"),
}));

describe("every call to the download API names a downloadContext", () => {
    it("finds the call sites it guards", () => {
        const calls = FILES.flatMap(({ source }) => source.match(/\bdownloadAsset\(/g) || []);
        expect(calls.length).toBeGreaterThan(20);
    });

    it("gives every downloadAsset call a downloadContext", () => {
        const offenders: string[] = [];
        for (const { rel, source } of FILES) {
            if (rel === path.join("services", "APIService.ts")) continue;
            for (const match of source.matchAll(/(?<![\w.])downloadAsset\(/g)) {
                const argument = argumentText(source, match.index! + match[0].length - 1).trim();
                const named = argument.startsWith("{")
                    ? /\bdownloadContext\b/.test(argument)
                    : // a variable: the file must set the field on the object it passes
                      /\bdownloadContext\s*:/.test(source);
                if (!named) offenders.push(`${rel}: downloadAsset(${argument.slice(0, 40)}…)`);
            }
        }
        expect(offenders).toEqual([]);
    });

    it("gives every buildFileStreamUrl call a downloadContext", () => {
        const offenders: string[] = [];
        for (const { rel, source } of FILES) {
            if (rel === path.join("services", "downloadContext.ts")) continue;
            for (const match of source.matchAll(/\bbuildFileStreamUrl\(/g)) {
                const argument = argumentText(source, match.index! + match[0].length - 1);
                if (!/\bdownloadContext\b/.test(argument)) offenders.push(rel);
            }
        }
        expect(offenders).toEqual([]);
    });

    it("builds the download route only in the two service files, with the context body", () => {
        const offenders: string[] = [];
        for (const { rel, source } of FILES) {
            const postsDownload = /apiClient\.post\(\s*`database\/\$\{[^`]*\}\/download`/.test(
                source
            );
            if (!postsDownload) continue;
            const owner = ["APIService.ts", "FileOperationsService.ts"].includes(
                path.basename(rel)
            );
            if (!owner || !source.includes("downloadContextBody(")) offenders.push(rel);
        }
        expect(offenders).toEqual([]);
    });

    it("builds the file stream route only in downloadContext.ts", () => {
        const offenders = FILES.filter(
            ({ rel, source }) =>
                rel !== path.join("services", "downloadContext.ts") &&
                /\/download\/stream\//.test(source.replace(/^\s*(\/\/|\*|\/\*).*$/gm, ""))
        ).map(({ rel }) => rel);
        expect(offenders).toEqual([]);
    });
});

describe("downloadContext helpers", () => {
    it("never sends standard, which is the API default", () => {
        expect(downloadContextBody("standard")).toEqual({});
        expect(downloadContextBody("viewer")).toEqual({ downloadContext: "viewer" });
        expect(downloadContextBody("preview")).toEqual({ downloadContext: "preview" });
    });

    it("adds the context to a stream URL with or without a query", () => {
        expect(withDownloadContextQuery("https://x/a", "standard")).toBe("https://x/a");
        expect(withDownloadContextQuery("https://x/a", "viewer")).toBe(
            "https://x/a?downloadContext=viewer"
        );
        expect(withDownloadContextQuery("https://x/a?assetVersionId=3", "viewer")).toBe(
            "https://x/a?assetVersionId=3&downloadContext=viewer"
        );
    });

    it("builds a stream URL that keeps the slashes and sends one version pin", () => {
        const url = buildFileStreamUrl({
            apiBase: "https://api/",
            databaseId: "db",
            assetId: "a/b",
            fileKey: "dir one/tileset.json",
            assetVersionId: "4",
            versionId: "ignored",
            downloadContext: "viewer",
        });
        expect(url).toBe(
            "https://api/database/db/assets/a%2Fb/download/stream/dir%20one/tileset.json?assetVersionId=4&downloadContext=viewer"
        );
    });
});
