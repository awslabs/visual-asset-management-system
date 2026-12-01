/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * `.grype.yaml` gives the release scan the advisories `.github/python-audit-allowlist.json` accepts, so
 * every ignore rule must mirror an allowlist decision. The `python-dependency-audit` job runs
 * `.github/scripts/grype_ignore_check.py`, which fails a rule that is not exact-scoped (vulnerability,
 * package name, version and the uv.lock of a project) or whose reason cites an id with no allowlist
 * entry for the rule's package and project. These tests run the script's own check on the committed
 * files, on the committed files with a rule or an entry changed, and on small fixtures.
 */

import { execFileSync } from "child_process";
import * as path from "path";
import { REPO_ROOT, read } from "../docs/support/docsText";

const SCRIPTS = path.join(REPO_ROOT, ".github", "scripts");

interface AllowlistEntry {
    id: string;
    package: string;
    projects: string[];
    reason: string;
    reviewBy: string;
}

interface CheckResult {
    rules: number;
    problems: string[];
}

const hasPython = (() => {
    try {
        execFileSync("python3", ["--version"], { stdio: "ignore" });
        return true;
    } catch {
        return false;
    }
})();

/** Directories with a tracked uv.lock; undefined when git is unavailable (a source archive). */
const lockDirs: string[] | undefined = (() => {
    try {
        return execFileSync("git", ["ls-files", "-z"], {
            cwd: REPO_ROOT,
            encoding: "utf8",
            maxBuffer: 64 * 1024 * 1024,
            stdio: ["ignore", "pipe", "ignore"],
        })
            .split("\0")
            .filter((p) => path.posix.basename(p) === "uv.lock")
            .map((p) => path.posix.dirname(p));
    } catch {
        return undefined;
    }
})();

/** The script's `check()` on a `.grype.yaml` text, allowlist entries and lock directories. */
function check(text: string, entries: AllowlistEntry[], dirs: string[]): CheckResult {
    const code = [
        "import json, sys",
        `sys.path.insert(0, ${JSON.stringify(SCRIPTS)})`,
        "import grype_ignore_check as g",
        "spec = json.load(sys.stdin)",
        "count, problems = g.check(spec['text'], spec['entries'], spec['dirs'])",
        "print(json.dumps({'rules': count, 'problems': problems}))",
    ].join("\n");
    return JSON.parse(
        execFileSync("python3", ["-c", code], {
            encoding: "utf8",
            input: JSON.stringify({ text, entries, dirs }),
            maxBuffer: 64 * 1024 * 1024,
        })
    );
}

const appended = (text: string, lines: string[]): string =>
    text.replace(/\n*$/, "\n") + lines.join("\n") + "\n";

const TRIPOSR = "backendPipelines/genAi/imageTo3d/container/locks/triposr";
const SAM3D = "backendPipelines/genAi/imageTo3d/container/locks/sam3d";
const CLI = "tools/VamsCLI";
const lock = (project: string) => `/${project}/uv.lock`;

/** One rule line in the form `.grype.yaml` uses. */
function rule(
    vulnerability: string,
    name: string,
    version: string,
    location: string,
    reason: string
) {
    return (
        `    - { vulnerability: ${vulnerability}, package: { name: ${name}, version: "${version}", ` +
        `location: "${location}" }, reason: "${reason}" }`
    );
}

const entry = (id: string, pkg: string, projects: string[]): AllowlistEntry => ({
    id,
    package: pkg,
    projects,
    reason: "Fixture entry.",
    reviewBy: "2027-02-28",
});

const FIXTURE_ENTRIES = [
    entry("CVE-2026-112390", "pillow", [TRIPOSR]),
    entry("PYSEC-2026-4363", "Pillow", [TRIPOSR]),
];
const FIXTURE_DIRS = [TRIPOSR, SAM3D, CLI];
const FIXTURE = [
    "# Grype ignore rules (fixture).",
    "",
    "ignore:",
    "",
    "    # pillow 10.1.0 (2 High)",
    rule(
        "CVE-2026-112390",
        "pillow",
        "10.1.0",
        lock(TRIPOSR),
        "python-audit-allowlist CVE-2026-112390; reviewBy 2027-02-28; #1864"
    ),
    rule(
        "GHSA-22hg-r758-rrw9",
        "pillow",
        "10.1.0",
        lock(TRIPOSR),
        "python-audit-allowlist CVE-2026-112390/PYSEC-2026-4363; reviewBy 2027-02-28; #1864"
    ),
    "",
].join("\n");
const fixture = (lines: string[], entries = FIXTURE_ENTRIES) =>
    check(appended(FIXTURE, lines), entries, FIXTURE_DIRS);

(hasPython && lockDirs ? describe : describe.skip)("grype ignore rules in the repository", () => {
    const text = read(".grype.yaml");
    const entries: AllowlistEntry[] = JSON.parse(
        read(".github/python-audit-allowlist.json")
    ).entries;
    const dirs = lockDirs ?? [];
    const ruleLines = text.split("\n").filter((line) => line.startsWith("    - {"));

    test("the committed .grype.yaml passes the check CI runs", () => {
        const out = execFileSync("python3", [".github/scripts/grype_ignore_check.py"], {
            cwd: REPO_ROOT,
            encoding: "utf8",
        });
        expect(out).toContain(`${ruleLines.length} rule(s) checked`);
        expect(out).toContain(" 0 problem(s).");
        expect(check(text, entries, dirs)).toEqual({ rules: ruleLines.length, problems: [] });
    });

    test("a rule citing an allowlist id with no entry fails", () => {
        const added = rule(
            "GHSA-588r-cr5c-w6hf",
            "openexr",
            "3.3.3",
            lock(SAM3D),
            "python-audit-allowlist PYSEC-0000-0; reviewBy 2027-02-28"
        );
        const result = check(appended(text, [added]), entries, dirs);
        expect(result.problems).toHaveLength(1);
        expect(result.problems[0]).toContain("cites allowlist id PYSEC-0000-0");
    });

    test("a vulnerability-only rule and a package-only rule fail", () => {
        const result = check(
            appended(text, [
                '    - { vulnerability: GHSA-cxww-7g56-2vh6, reason: "python-audit-allowlist PYSEC-2026-1" }',
                '    - { vulnerability: GHSA-cr4v-6jm6-4963, package: { name: openexr }, reason: "python-audit-allowlist PYSEC-2026-2846" }',
            ]),
            entries,
            dirs
        );
        expect(result.problems).toHaveLength(2);
        expect(result.problems[0]).toContain("the rule has keys ['reason', 'vulnerability']");
        expect(result.problems[1]).toContain("package has ['name']");
    });

    test("an allowlist entry removed while its rules stay fails each of those rules", () => {
        // The first rule's cited entries, for its package and project.
        const first =
            /name: ([^,]+), version: [^,]+, location: "\/(.+)\/uv\.lock".*python-audit-allowlist ([^;"]+)/.exec(
                ruleLines[0]
            );
        expect(first).not.toBeNull();
        const [, name, project, ids] = first as RegExpExecArray;
        const canonical = (n: string) => n.replace(/[-_.]+/g, "-").toLowerCase();
        const removed = new Set(ids.split("/"));
        const kept = entries.filter(
            (e) =>
                !(
                    removed.has(e.id) &&
                    canonical(e.package) === canonical(name) &&
                    e.projects.includes(project)
                )
        );
        expect(kept.length).toBeLessThan(entries.length);
        const citing = ruleLines.filter(
            (line) =>
                line.includes(`name: ${name},`) &&
                line.includes(lock(project)) &&
                [...removed].some((id) => new RegExp(`[ /]${id}[/;"]`).test(line))
        );
        expect(citing.length).toBeGreaterThan(0);
        const result = check(text, kept, dirs);
        expect(result.problems).toHaveLength(citing.length);
        expect(result.problems.every((p) => p.includes("cites allowlist id"))).toBe(true);
    });
});

(hasPython ? describe : describe.skip)("grype ignore rule check (fixtures)", () => {
    test("the fixture passes; package names compare PEP 503-normalised", () => {
        expect(fixture([])).toEqual({ rules: 2, problems: [] });
        const upper = rule(
            "GHSA-xvh5-g6gv-559v",
            "Pillow",
            "10.1.0",
            lock(TRIPOSR),
            "python-audit-allowlist CVE-2026-112390"
        );
        expect(fixture([upper]).problems).toEqual([]);
    });

    test("a rule citing an id that has no allowlist entry fails", () => {
        const result = fixture([
            rule(
                "GHSA-588r-cr5c-w6hf",
                "openexr",
                "3.3.3",
                lock(SAM3D),
                "python-audit-allowlist PYSEC-2026-2845; reviewBy 2027-02-28; #1909"
            ),
        ]);
        expect(result.problems).toEqual([
            `.grype.yaml line 8 (GHSA-588r-cr5c-w6hf openexr 3.3.3): cites allowlist id PYSEC-2026-2845, but ` +
                `.github/python-audit-allowlist.json has no PYSEC-2026-2845 entry for openexr that lists ${SAM3D}`,
        ]);
    });

    test("a vulnerability-only rule and a package-only rule fail", () => {
        const result = fixture([
            '    - { vulnerability: GHSA-cxww-7g56-2vh6, reason: "python-audit-allowlist PYSEC-2026-1; reviewBy 2027-02-28" }',
            '    - { vulnerability: GHSA-cr4v-6jm6-4963, package: { name: openexr }, reason: "python-audit-allowlist PYSEC-2026-2846; reviewBy 2027-02-28" }',
        ]);
        expect(result.problems).toHaveLength(2);
        expect(result.problems[0]).toMatch(/^\.grype\.yaml line 8: the rule has keys/);
        expect(result.problems[1]).toMatch(/^\.grype\.yaml line 9: package has \['name'\]/);
    });

    test("removing the allowlist entry behind two rules fails both rules", () => {
        const result = check(FIXTURE, [FIXTURE_ENTRIES[1]], FIXTURE_DIRS);
        expect(result.problems).toHaveLength(2);
        expect(result.problems[0]).toMatch(
            /^\.grype\.yaml line 6 .*cites allowlist id CVE-2026-112390/
        );
        expect(result.problems[1]).toMatch(
            /^\.grype\.yaml line 7 .*cites allowlist id CVE-2026-112390/
        );
    });

    test.each([
        [
            "an id for another package",
            rule(
                "GHSA-63cw-57p8-fm3p",
                "torch",
                "2.7.1",
                lock(TRIPOSR),
                "python-audit-allowlist CVE-2026-112390"
            ),
        ],
        [
            "an id for another project",
            rule(
                "CVE-2026-112390",
                "pillow",
                "11.3.0",
                lock(SAM3D),
                "python-audit-allowlist CVE-2026-112390"
            ),
        ],
        [
            "one backed and one unbacked id",
            rule(
                "GHSA-xvh5-g6gv-559v",
                "pillow",
                "10.1.0",
                lock(TRIPOSR),
                "python-audit-allowlist CVE-2026-112390/PYSEC-0000-0"
            ),
        ],
        [
            "a tracked project the entry does not list",
            rule(
                "GHSA-xvh5-g6gv-559v",
                "pillow",
                "10.1.0",
                lock(CLI),
                "python-audit-allowlist CVE-2026-112390"
            ),
        ],
    ])("a rule whose reason cites %s fails", (_, line) => {
        const result = fixture([line]);
        expect(result.problems).toHaveLength(1);
        expect(result.problems[0]).toContain("cites allowlist id");
    });

    test.each([
        ["a sibling directory", `/${TRIPOSR}-probe/uv.lock`],
        ["a nested directory", `/${TRIPOSR}/sub/uv.lock`],
        ["a longer path ending in the lock", `/x/${TRIPOSR}/uv.lock`],
        ["a path without the leading slash", `${TRIPOSR}/uv.lock`],
        ["a path with a dot segment", `/${TRIPOSR}/../triposr/uv.lock`],
        ["a doubled slash", `//${TRIPOSR}/uv.lock`],
        ["another file of the project", `/${TRIPOSR}/requirements.txt`],
    ])("a location in %s fails", (_, location) => {
        const result = fixture([
            rule(
                "GHSA-xvh5-g6gv-559v",
                "pillow",
                "10.1.0",
                location,
                "python-audit-allowlist CVE-2026-112390"
            ),
        ]);
        expect(result.problems).toHaveLength(1);
        expect(result.problems[0]).toContain("is not the uv.lock of a project directory");
    });

    test.each([
        [
            "a glob location",
            "pillow",
            "10.1.0",
            "**/triposr/uv.lock",
            "wildcard or pattern character in location",
        ],
        ["a glob name", '"pil*"', "10.1.0", lock(TRIPOSR), "wildcard or pattern character in name"],
        [
            "a glob version",
            "pillow",
            "10.*",
            lock(TRIPOSR),
            "wildcard or pattern character in version",
        ],
        ["a version range", "pillow", "< 11", lock(TRIPOSR), "version must be one exact version"],
        ["an empty version", "pillow", "", lock(TRIPOSR), "version must be a non-empty string"],
    ])("%s fails", (_, name, version, location, message) => {
        const result = fixture([
            rule(
                "GHSA-xvh5-g6gv-559v",
                name,
                version,
                location,
                "python-audit-allowlist CVE-2026-112390"
            ),
        ]);
        expect(result.problems).toHaveLength(1);
        expect(result.problems[0]).toContain(message);
    });

    test.each([
        ["a partial GHSA id", "GHSA-22hg"],
        ["a CVE pattern", '"CVE-2026-*"'],
    ])("a vulnerability given as %s fails", (_, id) => {
        const result = fixture([
            rule(id, "pillow", "10.1.0", lock(TRIPOSR), "python-audit-allowlist CVE-2026-112390"),
        ]);
        expect(result.problems).toHaveLength(1);
        expect(result.problems[0]).toContain(
            "vulnerability must be one full GHSA, CVE or PYSEC id"
        );
    });

    test("a reason that names no allowlist entry fails", () => {
        const result = fixture([
            rule("GHSA-xvh5-g6gv-559v", "pillow", "10.1.0", lock(TRIPOSR), "accepted risk"),
        ]);
        expect(result.problems).toHaveLength(1);
        expect(result.problems[0]).toContain("reason must start with `python-audit-allowlist <id>");
    });

    test("a duplicate rule fails, with package names compared PEP 503-normalised", () => {
        const result = fixture([
            rule(
                "CVE-2026-112390",
                "Pillow",
                "10.1.0",
                lock(TRIPOSR),
                "python-audit-allowlist CVE-2026-112390"
            ),
        ]);
        expect(result.problems).toEqual([
            ".grype.yaml line 8 (CVE-2026-112390 Pillow 10.1.0): same advisory, package, version and location as line 6",
        ]);
    });

    const good = rule(
        "GHSA-xvh5-g6gv-559v",
        "pillow",
        "10.1.0",
        lock(TRIPOSR),
        "python-audit-allowlist CVE-2026-112390"
    );
    test.each([
        [
            "another top-level key",
            ["only-fixed: true"],
            "only the top-level key `ignore` is allowed",
        ],
        [
            "a top-level exclude list",
            ["exclude:", '    - "./backendPipelines/**"'],
            "only the top-level key `ignore` is allowed",
        ],
        ["a second ignore key", ["ignore:"], "`ignore:` is given twice"],
        [
            "an extra rule key",
            [good.replace(" }, reason:", " }, namespace: nvd, reason:")],
            "the rule has keys",
        ],
        [
            "an extra package key",
            [good.replace(" }, reason:", ", type: python }, reason:")],
            "package has",
        ],
        [
            "a block-style rule",
            ["    - vulnerability: GHSA-xvh5-g6gv-559v", "      reason: x"],
            "write each rule as one flow mapping",
        ],
        ["text after a rule", [`${good} # note`], "text after the rule"],
        [
            "a value YAML reads as a boolean",
            [good.replace("name: pillow", "name: true")],
            "may not read as a string",
        ],
        ["an anchor", [good.replace("name: pillow", "name: &p pillow")], "quote it"],
        [
            "a key given twice",
            [good.replace("name: pillow,", "name: pillow, name: torch,")],
            "is given twice",
        ],
        ["an escape in a quoted value", [good.replace('"10.1.0"', '"10.1.\\x30"')], "a backslash"],
    ])("%s fails", (_, lines, message) => {
        const result = fixture(lines);
        expect(result.problems.length).toBeGreaterThanOrEqual(1);
        expect(result.problems.join("\n")).toContain(message);
    });

    test("ignore with an inline value fails", () => {
        const result = check("ignore: []\n", [], FIXTURE_DIRS);
        expect(result.problems).toEqual([
            ".grype.yaml line 1: write `ignore:` alone on its line, with the rules below it",
        ]);
    });
});
