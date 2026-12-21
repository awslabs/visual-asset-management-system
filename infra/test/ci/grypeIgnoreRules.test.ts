/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * `.grype.yaml` gives the release scan the advisories `.github/python-audit-allowlist.json` accepts, so
 * every ignore rule must mirror an allowlist decision. The `python-dependency-audit` job runs
 * `.github/scripts/grype_ignore_check.py`, which fails a rule that is not exact-scoped (vulnerability,
 * package name, version and the uv.lock of a project) or whose reason cites an id with no allowlist
 * entry for the rule's package and project. It also fails any character in `.grype.yaml` outside
 * printable ASCII and LF or CRLF line ends, because grype's YAML reader ends a line at a lone CR, U+0085,
 * U+2028 and U+2029, and any other tracked `.grype*` config file, because grype merges those with
 * `.grype.yaml`. These tests run the script's own check on the committed files, on the committed files
 * with a rule or an entry changed and on small fixtures, and run the CI command on temporary git
 * repositories.
 */

import { execFileSync, spawnSync } from "child_process";
import * as fs from "fs";
import * as os from "os";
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
    "    # pillow 10.1.0 (2 High)", // public-text: fixture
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

    test("a rule before ignore: fails", () => {
        expect(check([good, "ignore:", ""].join("\n"), FIXTURE_ENTRIES, FIXTURE_DIRS)).toEqual({
            rules: 0,
            problems: [".grype.yaml line 1: rule before `ignore:`"],
        });
    });

    test.each([['"pillow|torch"'], ['"(pillow)"'], ['"pillow$"'], ['"pil+low"']])(
        "a name with a regex character fails even when it cites a real entry for that name: %s",
        (quoted) => {
            const name = quoted.slice(1, -1);
            const result = fixture(
                [good.replace("name: pillow", `name: ${quoted}`)],
                [...FIXTURE_ENTRIES, entry("CVE-2026-112390", name, [TRIPOSR])]
            );
            expect(result.problems).toEqual([
                `.grype.yaml line 8 (GHSA-xvh5-g6gv-559v ${name} 10.1.0): name must be one package name`,
            ]);
        }
    );
});

/** The problem the check reports for a character it does not read. */
const notAllowed = (line: number, column: number, codePoint: string) =>
    `.grype.yaml line ${line} column ${column}: character U+${codePoint} is not allowed; ` +
    ".grype.yaml may hold only printable ASCII, with LF or CRLF line ends";

(hasPython ? describe : describe.skip)("grype ignore rule check (characters)", () => {
    const vulnerabilityOnly = '    - { vulnerability: CVE-2099-0001, reason: "x" }';
    const packageWide = '    - { package: { name: "pillow" }, reason: "x" }';
    // grype's YAML reader ends a line at each of these; a line reader splitting on LF does not, so the
    // text after one would sit inside the comment.
    const separators: Array<[string, string, string]> = [
        ["U+0085 (next line)", "\u0085", "0085"],
        ["U+2028 (line separator)", "\u2028", "2028"],
        ["U+2029 (paragraph separator)", "\u2029", "2029"],
    ];
    const hiding: Array<[string, string, string, string, number]> = separators.flatMap(
        ([label, char, code]): Array<[string, string, string, string, number]> => [
            [label, "a vulnerability-only rule", `    # note${char}${vulnerabilityOnly}`, code, 11],
            [label, "a package-wide rule", `    # note${char}${packageWide}`, code, 11],
            [
                label,
                "a top-level exclude key",
                `# end${char}exclude: ["./backendPipelines/**"]`,
                code,
                6,
            ],
            [label, "a top-level only-fixed key", `# end${char}only-fixed: true`, code, 6],
        ]
    );
    test.each(hiding)(
        "%s inside a comment line, followed by %s, fails",
        (_, __, line, code, column) => {
            expect(fixture([line])).toEqual({ rules: 2, problems: [notAllowed(8, column, code)] });
        }
    );

    test.each([
        ["a tab", "\t", "0009"],
        ["a vertical tab", "\u000b", "000B"],
        ["a no-break space", "\u00a0", "00A0"],
        ["an ideographic space", "\u3000", "3000"],
        ["a letter outside ASCII", "\u00e9", "00E9"],
        ["a CR that is not part of CRLF", "\r", "000D"],
    ])("a comment line holding %s fails", (_, char, code) => {
        expect(fixture([`    # x${char}${vulnerabilityOnly}`])).toEqual({
            rules: 2,
            problems: [notAllowed(8, 8, code)],
        });
    });

    test("a byte order mark fails", () => {
        expect(check("\ufeff" + FIXTURE, FIXTURE_ENTRIES, FIXTURE_DIRS)).toEqual({
            rules: 2,
            problems: [notAllowed(1, 1, "FEFF")],
        });
    });

    test("CRLF line ends pass and read the same rules as LF", () => {
        expect(check(FIXTURE.replace(/\n/g, "\r\n"), FIXTURE_ENTRIES, FIXTURE_DIRS)).toEqual({
            rules: 2,
            problems: [],
        });
    });
});

const hasGit = (() => {
    try {
        execFileSync("git", ["--version"], { stdio: "ignore" });
        return true;
    } catch {
        return false;
    }
})();

/** Runs the command the CI step runs on a temporary git repository holding `files`, all tracked. */
function runCli(files: Record<string, string>): { status: number | null; stdout: string } {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), "grype-ignore-check-"));
    try {
        for (const [name, content] of Object.entries(files)) {
            fs.mkdirSync(path.dirname(path.join(root, name)), { recursive: true });
            fs.writeFileSync(path.join(root, name), content);
        }
        execFileSync("git", ["init", "-q"], { cwd: root, stdio: "ignore" });
        // Line ends are tracked as written, whatever the user's git settings.
        execFileSync(
            "git",
            ["-c", "core.autocrlf=false", "-c", "core.safecrlf=false", "add", "-A"],
            {
                cwd: root,
                stdio: "ignore",
            }
        );
        const result = spawnSync(
            "python3",
            [path.join(SCRIPTS, "grype_ignore_check.py"), "--root", root],
            { encoding: "utf8" }
        );
        return { status: result.status, stdout: result.stdout };
    } finally {
        fs.rmSync(root, { recursive: true, force: true });
    }
}

(hasPython && hasGit ? describe : describe.skip)("grype ignore rule check (CI command)", () => {
    const repository = (grype?: string, extra: Record<string, string> = {}) => ({
        ".github/python-audit-allowlist.json": JSON.stringify({ entries: FIXTURE_ENTRIES }),
        [`${TRIPOSR}/uv.lock`]: "version = 1\n",
        ...(grype === undefined ? {} : { ".grype.yaml": grype }),
        ...extra,
    });
    const unbacked = rule(
        "GHSA-588r-cr5c-w6hf",
        "pillow",
        "10.1.0",
        lock(TRIPOSR),
        "python-audit-allowlist PYSEC-0000-0"
    );

    test("a clean repository passes", () => {
        expect(runCli(repository(FIXTURE))).toEqual({
            status: 0,
            stdout: ".grype.yaml: 2 rule(s) checked against .github/python-audit-allowlist.json, 0 problem(s).\n",
        });
    });

    test("an unbacked rule exits 1 with an error annotation, so the CI step fails", () => {
        const result = runCli(repository(appended(FIXTURE, [unbacked])));
        expect(result.status).toBe(1);
        expect(result.stdout).toMatch(
            /^::error title=grype ignore rules::\.grype\.yaml line 8 \(GHSA-588r-cr5c-w6hf pillow 10\.1\.0\): cites allowlist id PYSEC-0000-0,/m
        );
        expect(result.stdout).toContain(
            "3 rule(s) checked against .github/python-audit-allowlist.json, 1 problem(s)."
        );
    });

    test.each([
        [".grype.yml"],
        [".grype.json"],
        [".grype.toml"],
        [".grype/config.yaml"],
        [".grype/config.yml"],
        [".grype/config.json"],
        [".grype"],
        [".GRYPE.YML"],
    ])("a tracked %s beside .grype.yaml fails", (name) => {
        const result = runCli(
            repository(FIXTURE, { [name]: '{"ignore":[{"package":{"name":"pillow"}}]}\n' })
        );
        expect(result.status).toBe(1);
        expect(result.stdout).toContain(
            `::error title=grype ignore rules::${name}: grype reads this file as configuration together with .grype.yaml`
        );
    });

    test("another grype config file fails with no .grype.yaml; with neither the check passes", () => {
        const alone = runCli(repository(undefined, { ".grype.yml": "ignore:\n" }));
        expect(alone.status).toBe(1);
        expect(alone.stdout).toContain(
            "::error title=grype ignore rules::.grype.yml: grype reads this file"
        );
        expect(runCli(repository())).toEqual({
            status: 0,
            stdout: "No .grype.yaml; 0 problem(s).\n",
        });
    });

    test("the file is read as written: CRLF line ends pass, a CR that is not part of CRLF fails", () => {
        expect(runCli(repository(FIXTURE.replace(/\n/g, "\r\n"))).status).toBe(0);
        const vulnerabilityOnly = '    - { vulnerability: CVE-2099-0001, reason: "x" }';
        const result = runCli(repository(appended(FIXTURE, [`    # note\r${vulnerabilityOnly}`])));
        expect(result.status).toBe(1);
        expect(result.stdout).toContain(
            `::error title=grype ignore rules::${notAllowed(8, 11, "000D")}`
        );
    });
});
