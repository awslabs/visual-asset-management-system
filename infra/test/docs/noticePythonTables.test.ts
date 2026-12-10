/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Python runtime dependencies of the backend, the CLI and the MCP server must each have a row
 * in their `NOTICE.md` table.
 *
 * `noticeDependencyTables.test.ts` guards the web tables only. These three tables are also typed by
 * hand and drifted the same way: a package added to `pyproject.toml` (`botocore`, `urllib3`,
 * `pathspec`, `vamscli`) with no row. This guard reads the `[project] dependencies` array of each
 * `pyproject.toml` and requires the package name to appear in the first column of a table row under
 * the matching `NOTICE.md` heading. It checks names, not versions or licences.
 *
 * Durable guard (root CLAUDE.md Rule 13): the next dependency added to one of these arrays fails here
 * until its row exists.
 */

import * as fs from "fs";
import * as path from "path";

const REPO_ROOT = path.resolve(__dirname, "..", "..", "..");
const NOTICE = fs.readFileSync(path.join(REPO_ROOT, "NOTICE.md"), "utf8");

function normalize(name: string): string {
    return name.toLowerCase().replace(/[-_.]+/g, "-");
}

/** The text of the NOTICE.md section that starts at `## <heading>` and ends at the next `## `. */
function section(heading: string): string {
    const start = NOTICE.indexOf(`## ${heading}`);
    if (start < 0) {
        throw new Error(`NOTICE.md has no "## ${heading}" section`);
    }
    const next = NOTICE.indexOf("\n## ", start + 4);
    return NOTICE.slice(start, next < 0 ? undefined : next);
}

/** Package names in the first column of every table row of a section. */
function noticeNames(heading: string): Set<string> {
    const names = new Set<string>();
    for (const line of section(heading).split("\n")) {
        const m = /^\|\s*([^|]+?)\s*\|/.exec(line);
        if (m && !/^[:\-\s]+$/.test(m[1]) && m[1] !== "Name") {
            names.add(normalize(m[1].replace(/\s*\(.*$/, "")));
        }
    }
    return names;
}

/** Runtime dependency names from the `[project] dependencies = [...]` array of a pyproject.toml. */
function declaredNames(pyproject: string): string[] {
    const text = fs.readFileSync(path.join(REPO_ROOT, pyproject), "utf8");
    const match = /^dependencies\s*=\s*\[([\s\S]*?)^\]/m.exec(text);
    if (!match) {
        throw new Error(`${pyproject}: no [project] dependencies array`);
    }
    return match[1]
        .split("\n")
        .map((line) => line.replace(/#.*$/, "").trim())
        .filter((line) => line.startsWith('"'))
        .map((line) => /^"([A-Za-z0-9_.-]+)/.exec(line)?.[1] ?? "")
        .filter((name) => name !== "")
        .map(normalize);
}

describe("NOTICE.md Python dependency tables", () => {
    const cases: Array<[string, string]> = [
        ["backend/pyproject.toml", "THIRD PARTY COMPONENTS - BACKEND"],
        ["tools/VamsCLI/pyproject.toml", "THIRD PARTY COMPONENTS - TOOLS (VAMSCLI)"],
        ["tools/VamsMCP/pyproject.toml", "THIRD PARTY COMPONENTS - TOOLS (VAMSMCP)"],
    ];

    it.each(cases)("%s: every runtime dependency has a row under %s", (pyproject, heading) => {
        const listed = noticeNames(heading);
        const missing = declaredNames(pyproject).filter((name) => !listed.has(name));
        expect(missing).toEqual([]);
    });
});
