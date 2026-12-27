/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

// Guards for the web standards (web/CLAUDE.md Rule 3 and section 9.4) on the transfers surfaces.
import * as fs from "fs";
import * as path from "path";

const SRC = path.resolve(__dirname, "..");

function sourceFiles(dir: string): string[] {
    if (!fs.existsSync(dir)) return [];
    return fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
        const full = path.join(dir, entry.name);
        if (entry.isDirectory()) return sourceFiles(full);
        return /\.(ts|tsx)$/.test(entry.name) && !/\.test\.tsx?$/.test(entry.name) ? [full] : [];
    });
}

describe("transfers web standards", () => {
    const files = [
        ...sourceFiles(path.join(SRC, "transfers")),
        ...sourceFiles(path.join(SRC, "features", "transfers")),
        path.join(SRC, "pages", "TransfersPage.tsx"),
    ];

    it("finds the transfers sources", () => {
        expect(files.length).toBeGreaterThan(10);
    });

    it("never imports apiClient: API calls live in src/services (Rule 3)", () => {
        const offenders = files.filter((file) =>
            /from\s+["'][^"']*services\/apiClient["']/.test(fs.readFileSync(file, "utf8"))
        );
        expect(offenders.map((file) => path.relative(SRC, file))).toEqual([]);
    });

    it("hard-codes no Asset or Database word in the Transfers page's own strings", () => {
        const page = fs.readFileSync(path.join(SRC, "pages", "TransfersPage.tsx"), "utf8");
        const literal = page
            .replace(/\/\*[\s\S]*?\*\//g, "")
            .replace(/\/\/.*$/gm, "")
            .replace(/\$\{Synonyms\.[A-Za-z]+\}/g, "");
        const strings = literal.match(/"[^"\n]*"|>[^<>{}\n]+</g) ?? [];
        expect(strings.filter((text) => /\b[Aa]ssets?\b|\b[Dd]atabases?\b/.test(text))).toEqual([]);
    });

    it("puts no article before a Synonyms word: a customer synonym can start with any letter", () => {
        const offenders = files.filter((file) =>
            /\b[Aa]n?\s+\$\{\s*Synonyms\./.test(fs.readFileSync(file, "utf8"))
        );
        expect(offenders.map((file) => path.relative(SRC, file))).toEqual([]);
    });

    it("hard-codes no Asset or Database word in the copy module's strings (section 9.4)", () => {
        // The copy module and the download queue's own state text (#2938).
        for (const file of ["copy.ts", "downloads.ts"]) {
            const copy = fs.readFileSync(path.join(SRC, "transfers", file), "utf8");
            const withoutComments = copy.replace(/\/\*[\s\S]*?\*\//g, "").replace(/\/\/.*$/gm, "");
            // Strip the Synonyms placeholders, then look for the bare words in the string literals.
            const literal = withoutComments.replace(/\$\{Synonyms\.[A-Za-z]+\}/g, "");
            const strings = literal.match(/"[^"\n]*"|`[^`]*`/g) ?? [];
            const bad = strings.filter((text) => /\b[Aa]ssets?\b|\b[Dd]atabases?\b/.test(text));
            expect({ file, bad }).toEqual({ file, bad: [] });
        }
    });

    /** Text a person reads in a source file: string literals and JSX text, comments removed. */
    function userText(source: string): string[] {
        const code = source.replace(/\/\*[\s\S]*?\*\//g, "").replace(/(^|[^:])\/\/.*$/gm, "$1");
        const found: string[] = [];
        for (const match of code.matchAll(/"([^"\n]*)"|'([^'\n]*)'|`([^`]*)`/g)) {
            // A template's ${Synonyms.x} placeholders are the allowed way to name an asset.
            const text = (match[1] ?? match[2] ?? match[3] ?? "").replace(/\$\{[^}]*\}/g, "");
            // Text has a space between words; identifiers, paths, class names and test ids do not read as text.
            if (
                /[A-Za-z]{2,}\s+[A-Za-z]{2,}/.test(text) &&
                !/^[\w\s:.\-/]*(?:flex|px-|text-|bg-|border|grid|w-)/.test(text)
            )
                found.push(text);
        }
        for (const match of code.matchAll(/>([^<>{}\n]*[A-Za-z]{2,}[^<>{}\n]*)</g))
            found.push(match[1]);
        return found;
    }

    it("hard-codes no Asset or Database word in any text the transfers surfaces show (section 9.4)", () => {
        const surfaces = [
            ...files,
            ...["pages/TransfersPage.tsx", "pages/AssetUpload/AsyncUploadOutcome.tsx"]
                .map((rel) => path.join(SRC, rel))
                .filter((file) => fs.existsSync(file)),
        ];
        const offenders: string[] = [];
        for (const file of surfaces) {
            for (const text of userText(fs.readFileSync(file, "utf8"))) {
                if (/\b[Aa]ssets?\b|\b[Dd]atabases?\b/.test(text))
                    offenders.push(`${path.relative(SRC, file)}: ${text.trim().slice(0, 80)}`);
            }
        }
        expect(offenders).toEqual([]);
    });
});
