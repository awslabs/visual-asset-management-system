/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Permanent rule test (not a temporary change test): every web call to the download or stream API
 * names why the file is read (`downloadContext`, usage metrics #3103), so a new viewer or component
 * cannot silently count its reads as normal downloads.
 *
 * The compile-time guard is the required `downloadContext` field of `DownloadAssetParams`. This test
 * covers what the compiler does not see, and it checks each call on its own: the context must be in
 * the call's own argument (or in the object literal the call's variable was declared with), not
 * somewhere else in the file. It also names the entry points the other web branches add (the bulk
 * URL request of the dataset viewers), so a merge that brings a call without a context fails here.
 */

import * as fs from "fs";
import * as path from "path";
import {
    buildFileStreamUrl,
    downloadContextBody,
    withDownloadContextQuery,
} from "./downloadContext";

const SRC = path.resolve(__dirname, "..");

/** Calls whose argument must carry a download context, and how it may be written. */
const CALLS: { name: string; positional: boolean }[] = [
    { name: "downloadAsset", positional: false },
    { name: "buildFileStreamUrl", positional: false },
    // Added by the capabilities-search and data catalog branches for the dataset viewers.
    { name: "requestBulkDownloadUrls", positional: true },
    { name: "generateBulkDownloadUrlMap", positional: true },
    { name: "generatePresignedUrls", positional: false },
];
const LITERAL_CONTEXT = /["'](standard|viewer|preview)["']/;
/** Files that may post to the download route; each such post must be paired with a context body. */
const POST_OWNERS = ["APIService.ts", "FileOperationsService.ts"];

/** The text of the balanced group whose opening bracket is at `open`. */
function groupText(source: string, open: number): string {
    const pairs: Record<string, string> = { "(": ")", "{": "}", "[": "]" };
    const close = pairs[source[open]];
    let depth = 0;
    for (let i = open; i < source.length; i++) {
        if (source[i] === source[open]) depth++;
        else if (source[i] === close && --depth === 0) return source.slice(open + 1, i);
    }
    return source.slice(open + 1);
}

/** The object literal a variable was declared with (`const params: T = { ... }`), plus later assignments. */
function declaredObject(source: string, identifier: string): string | null {
    const declaration = new RegExp(
        `(?:const|let|var)\\s+${identifier}\\s*(?::[^=;]+)?=\\s*\\{`,
        "g"
    ).exec(source);
    if (!declaration) return null;
    const literal = groupText(source, declaration.index + declaration[0].length - 1);
    const assigned = [...source.matchAll(new RegExp(`${identifier}\\.downloadContext\\s*=`, "g"))];
    return assigned.length ? `${literal} downloadContext` : literal;
}

/** Calls in a source text that do not name a download context. */
export function callOffenders(rel: string, source: string): string[] {
    const offenders: string[] = [];
    for (const { name, positional } of CALLS) {
        for (const match of source.matchAll(new RegExp(`(?<![\\w.])${name}\\(`, "g"))) {
            const argument = groupText(source, match.index! + match[0].length - 1).trim();
            // A function declaration or an import/type position is not a call.
            if (/^[\w\s,:<>[\]|?{}=]*$/.test(argument) && /^(\s*[\w]+\s*:)/.test(argument))
                continue;
            let named: boolean;
            if (argument.startsWith("{")) {
                named = /\bdownloadContext\b/.test(argument);
            } else if (/^[A-Za-z_$][\w$]*$/.test(argument)) {
                const object = declaredObject(source, argument);
                named = object !== null && /\bdownloadContext\b/.test(object);
            } else {
                // Spread or computed arguments: the context must still be visible in the call itself.
                named = /\bdownloadContext\b/.test(argument);
            }
            if (!named && positional) named = LITERAL_CONTEXT.test(argument);
            if (!named)
                offenders.push(`${rel}: ${name}(${argument.slice(0, 40).replace(/\s+/g, " ")}…)`);
        }
    }
    return offenders;
}

/** Download-route POSTs: only the two service files may make them, each paired with a context body. */
export function postOffenders(rel: string, source: string): string[] {
    const posts = [...source.matchAll(/apiClient\.post\(\s*`database\/\$\{[^`]*\}\/download`/g)];
    if (posts.length === 0) return [];
    if (!POST_OWNERS.includes(path.basename(rel))) return [`${rel}: posts to the download route`];
    const bodies = [...source.matchAll(/downloadContextBody\(/g)];
    return bodies.length >= posts.length
        ? []
        : [`${rel}: ${posts.length} download POSTs, ${bodies.length} context bodies`];
}

/** A hand-built stream route anywhere but the builder. */
export function streamOffenders(rel: string, source: string): string[] {
    if (rel === path.join("services", "downloadContext.ts")) return [];
    return /\/download\/stream\//.test(source.replace(/^\s*(\/\/|\*|\/\*).*$/gm, ""))
        ? [`${rel}: builds a stream URL by hand`]
        : [];
}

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

// Every source file under src, including add-on and fork modules, so a call a merge brings in is read.
const FILES = sourceFiles(SRC).map((file) => ({
    rel: path.relative(SRC, file),
    source: fs.readFileSync(file, "utf8"),
}));

describe("every call to the download API names a downloadContext", () => {
    it("finds the call sites it guards", () => {
        const calls = FILES.flatMap(({ source }) => source.match(/\bdownloadAsset\(/g) || []);
        expect(calls.length).toBeGreaterThan(20);
        expect(FILES.some(({ rel }) => rel.startsWith(path.join("addons")))).toBe(true);
    });

    it("gives every guarded call its own context", () => {
        const offenders = FILES.filter(({ rel }) => rel !== path.join("services", "APIService.ts"))
            .filter(({ rel }) => rel !== path.join("services", "FileOperationsService.ts"))
            .filter(({ rel }) => rel !== path.join("services", "downloadContext.ts"))
            .flatMap(({ rel, source }) => callOffenders(rel, source));
        expect(offenders).toEqual([]);
    });

    it("posts to the download route only in the two service files, with a context body each", () => {
        expect(FILES.flatMap(({ rel, source }) => postOffenders(rel, source))).toEqual([]);
    });

    it("builds the file stream route only in downloadContext.ts", () => {
        expect(FILES.flatMap(({ rel, source }) => streamOffenders(rel, source))).toEqual([]);
    });
});

describe("the detectors catch what a merge can bring in", () => {
    it("flags a second call in the same file that has no context", () => {
        const source = `
            const a = await downloadAsset({ databaseId, assetId, downloadContext: "viewer" });
            const b = await downloadAsset({ databaseId, assetId });`;
        expect(callOffenders("x.tsx", source)).toHaveLength(1);
    });

    it("resolves a variable argument to its own declaration", () => {
        const good = `const p: DownloadAssetParams = { databaseId, downloadContext: "viewer" };\nawait downloadAsset(p);`;
        const bad = `const p: any = { databaseId, key };\nawait downloadAsset(p);\n// downloadContext: viewer`;
        const unresolved = `await downloadAsset(makeParams());`;
        const assigned = `const p: any = { databaseId };\np.downloadContext = "viewer";\nawait downloadAsset(p);`;
        expect(callOffenders("x.tsx", good)).toEqual([]);
        expect(callOffenders("x.tsx", bad)).toHaveLength(1);
        expect(callOffenders("x.tsx", unresolved)).toHaveLength(1);
        expect(callOffenders("x.tsx", assigned)).toEqual([]);
    });

    it("flags a bulk URL request without a context and accepts a literal one", () => {
        expect(
            callOffenders("x.ts", `await requestBulkDownloadUrls(db, asset, keys);`)
        ).toHaveLength(1);
        expect(
            callOffenders("x.ts", `await requestBulkDownloadUrls(db, asset, keys, "viewer");`)
        ).toEqual([]);
        expect(
            callOffenders("x.ts", `await generateBulkDownloadUrlMap(db, a, keys, "standard");`)
        ).toEqual([]);
        expect(
            callOffenders("x.ts", `await generateBulkDownloadUrlMap(db, a, keys);`)
        ).toHaveLength(1);
    });

    it("flags a download POST outside the service files or without a context body", () => {
        const post = "apiClient.post(`database/${db}/assets/${id}/download`, { body });";
        expect(postOffenders("components/X.tsx", post)).toHaveLength(1);
        expect(postOffenders("services/FileOperationsService.ts", post)).toHaveLength(1);
        expect(
            postOffenders(
                "services/FileOperationsService.ts",
                `${post}\nconst b = {...downloadContextBody(c)};`
            )
        ).toEqual([]);
    });

    it("flags a hand-built stream URL", () => {
        expect(streamOffenders("x.tsx", "const u = `${api}/download/stream/${key}`;")).toHaveLength(
            1
        );
        expect(streamOffenders("x.tsx", "// the /download/stream/ route")).toEqual([]);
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
