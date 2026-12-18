/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Properties of `.github/workflows/ci.yml` that no build step checks: the workflow is only run by
 * GitHub, so an edit that drops one of them passes every local gate.
 *
 * Steps are found by their content (the command a `run:` line calls), never by job, step name or
 * line, so the checks hold when steps move between jobs.
 */

import { createHash } from "crypto";

import { exists, read } from "../docs/support/docsText";

const CI = ".github/workflows/ci.yml";

/** Every `run:` command in the workflow, single-line and block form, one entry per command line. */
function runCommands(text: string): string[] {
    const lines = text.split("\n");
    const commands: string[] = [];
    for (let i = 0; i < lines.length; i++) {
        const m = /^(\s*)(?:- )?run:\s*(.*)$/.exec(lines[i]);
        if (!m) {
            continue;
        }
        const inline = m[2].trim();
        if (inline !== "|" && inline !== ">" && inline !== "") {
            commands.push(inline);
            continue;
        }
        const indent = m[1].length;
        for (let j = i + 1; j < lines.length; j++) {
            const body = lines[j];
            if (body.trim() === "") {
                continue;
            }
            if (body.length - body.trimStart().length <= indent) {
                break;
            }
            commands.push(body.trim());
        }
    }
    return commands;
}

const jestCommands = (text: string) =>
    runCommands(text).filter((command) => /(^|\s)(npx\s+)?jest(\s|$)/.test(command));

const indentOf = (line: string): number => line.length - line.trimStart().length;

/**
 * The `python-version` input of every `actions/setup-python` step, in workflow order, with quotes
 * and a trailing comment removed; `undefined` for a step that sets none.
 */
function setupPythonVersions(text: string): (string | undefined)[] {
    const lines = text.split("\n");
    const versions: (string | undefined)[] = [];
    lines.forEach((line, i) => {
        const m = /^(\s*)(- )?uses:\s*actions\/setup-python@/.exec(line);
        if (!m) {
            return;
        }
        // The step's keys sit at the indent of `uses:`; the step ends at the first line indented less.
        const keyIndent = m[1].length + (m[2] ? 2 : 0);
        let start = i;
        while (start > 0 && (lines[start].trim() === "" || indentOf(lines[start]) >= keyIndent)) {
            start--;
        }
        let end = i + 1;
        while (
            end < lines.length &&
            (lines[end].trim() === "" || indentOf(lines[end]) >= keyIndent)
        ) {
            end++;
        }
        const step = lines.slice(start, end);
        const withAt = step.findIndex((l) => indentOf(l) === keyIndent && /^\s*with:\s*$/.test(l));
        let version: string | undefined;
        for (let j = withAt + 1; withAt >= 0 && j < step.length; j++) {
            if (step[j].trim() !== "" && indentOf(step[j]) <= keyIndent) {
                break;
            }
            const input = /^\s+python-version:\s*(.*?)\s*(?:#.*)?$/.exec(step[j]);
            if (input) {
                version = input[1].replace(/^(["'])(.*)\1$/, "$2");
            }
        }
        versions.push(version);
    });
    return versions;
}

/**
 * Python releases that the setup-python versions manifest
 * (https://raw.githubusercontent.com/actions/python-versions/main/versions-manifest.json) has linux
 * x64 builds for on every GitHub-hosted Ubuntu runner image: 22.04, 24.04 and 26.04. Read from the
 * manifest on 2026-11-05. setup-python takes a release from the runner's tool cache or, failing
 * that, from the manifest, and fails at "Setup Python Version" when neither has the pinned release
 * for the runner's image (3.12.7, for example, has no 26.04 build). To rebuild the list, for the
 * 3.12 and 3.13 minors:
 *   curl -s <manifest URL> | python3 -c "import json,sys; imgs={'22.04','24.04','26.04'}; print([r['version'] for r in json.load(sys.stdin) if r['version'][:4] in ('3.12','3.13') and imgs <= {f.get('platform_version') for f in r['files'] if f.get('platform')=='linux' and f.get('arch')=='x64'}])"
 */
const PYTHON_BUILT_FOR_EVERY_UBUNTU_IMAGE = [
    "3.12.13",
    "3.12.14",
    "3.12.15",
    "3.12.16",
    "3.13.13",
    "3.13.14",
    "3.13.15",
    "3.13.16",
    "3.13.17",
    "3.13.18",
];

/**
 * A pinned release must be on the list. A minor-only version (`3.13`) resolves to that minor's
 * newest release in the manifest, so it needs one release of that minor on the list.
 */
/**
 * Python releases the same manifest has windows x64 and macOS (arm64 and x64) builds for, read on
 * 2026-12-10. Release 3.12.x has none for either system, so the desktop job runs 3.13. It is the one job
 * allowed off Ubuntu: `vamsiamroles-desktop-test` runs the offline suite of tools/VamsIamRoles there, because
 * that tool is run by IAM teams on any desktop system. Every other job is still checked against the Ubuntu list.
 */
const PYTHON_BUILT_FOR_DESKTOP_IMAGES = ["3.13.13", "3.13.14", "3.13.15", "3.13.16", "3.13.17"];
const DESKTOP_JOB = "vamsiamroles-desktop-test";

const hasBuildOnEveryUbuntuImage = (version: string): boolean =>
    /^\d+\.\d+\.\d+$/.test(version)
        ? PYTHON_BUILT_FOR_EVERY_UBUNTU_IMAGE.includes(version)
        : /^\d+\.\d+$/.test(version) &&
          PYTHON_BUILT_FOR_EVERY_UBUNTU_IMAGE.some((release) => release.startsWith(`${version}.`));

describe("CI workflow", () => {
    const text = read(CI);

    test("the workflow runs the web Jest suite (control)", () => {
        expect(jestCommands(text).length).toBeGreaterThan(0);
    });

    test("every Jest run collects coverage, so the web coverage thresholds apply", () => {
        jestCommands(text).forEach((command) => {
            expect(command).toContain("--coverage");
        });
    });

    test("the web and backend suites run on pull requests as well as pushes", () => {
        expect(runCommands(text).some((command) => /^pytest\b/.test(command))).toBe(true);
        expect(text).not.toMatch(/if:\s*\$?\{?\{?\s*github\.event_name\s*==\s*['"]push['"]/);
    });

    test("the backend suite runs in parallel, one test file per worker", () => {
        const step =
            /- name: Run backend pytest tests\n([\s\S]*?)(\n\s*\n|$)/.exec(text)?.[1] ?? "";
        expect(step).toContain("working-directory: backend");
        const pytestRuns = runCommands(step).filter((command) => /^pytest\b/.test(command));
        expect(pytestRuns.length).toBe(1);
        expect(pytestRuns[0]).toMatch(/(^|\s)-n auto(\s|$)/);
        expect(pytestRuns[0]).toMatch(/(^|\s)--dist loadfile(\s|$)/);
        expect(read("backend/requirements-dev.txt")).toMatch(/^pytest-xdist==\d+\.\d+\.\d+(\s|$)/m);
    });

    test("push and pull_request both filter on main, release, support, development and development-*", () => {
        const filters = [...text.matchAll(/^\s+branches:\s*\[(.*)\]\s*$/gm)].map((m) =>
            m[1].split(",").map((b) => b.trim().replace(/^"|"$/g, ""))
        );
        expect(filters.length).toBe(2);
        filters.forEach((branches) => {
            expect(branches).toEqual(
                expect.arrayContaining([
                    "main",
                    "release/**",
                    "support/**",
                    "development",
                    "development-*",
                ])
            );
        });
    });

    test("a new pull request commit cancels that pull request's older run", () => {
        expect(text).toMatch(
            /^concurrency:\n\s+group: \$\{\{ github\.workflow \}\}-\$\{\{ github\.event\.pull_request\.number \|\| github\.run_id \}\}\n\s+cancel-in-progress: true$/m
        );
    });

    test("the infra shards install the root packages the docs prettier test resolves", () => {
        const infraJob = /^ {4}infra-test:\n([\s\S]*?)\n {4}\S/m.exec(text)?.[1] ?? "";
        expect(infraJob).toMatch(/- name: Npm ci root directory\n\s+run: npm ci/);
    });

    describe("documentation site build", () => {
        const docsJob = (): string =>
            /^ {4}docs-build:\n([\s\S]*?)(?=\n {4}\S|$(?![\s\S]))/m.exec(text)?.[1] ?? "";

        test("the site fails its build on a broken link or anchor (control: why CI builds it)", () => {
            const config = read("documentation/docusaurus-site/docusaurus.config.ts");
            expect(config).toMatch(/onBrokenLinks: "throw"/);
            expect(config).toMatch(/onBrokenAnchors: "throw"/);
        });

        test("a CI job installs and builds the site from its own directory", () => {
            const job = docsJob();
            expect(job).toMatch(
                /working-directory: documentation\/docusaurus-site\n\s+run: npm ci$/m
            );
            expect(job).toMatch(
                /working-directory: documentation\/docusaurus-site\n\s+run: npm run build$/m
            );
        });

        test("the build job skips pushes to main and release/**, where docs.yml builds the site", () => {
            const condition = /^\s+if:\s*(.*)$/m.exec(docsJob())?.[1] ?? "";
            expect(condition).toContain(
                "!(github.event_name == 'push' && (github.ref == 'refs/heads/main' || startsWith(github.ref, 'refs/heads/release/')))"
            );
            // Control: docs.yml really is the build on those branches.
            const docs = read(".github/workflows/docs.yml");
            expect(docs).toMatch(/push:\n\s+branches:\n\s+- main\n\s+- "release\/\*"/);
        });

        test("the build job deploys nothing and keeps the read-only token", () => {
            const job = docsJob();
            expect(job).not.toBe("");
            expect(job).not.toMatch(/gh-pages|permissions:/);
            expect(text).toMatch(/^permissions:\n\s+contents: read$/m);
        });
    });

    describe("infra type check", () => {
        // The infra Jest suite compiles transpile-only, so this is the only place an infra type error
        // fails the build.
        test("the infra Jest transform is transpile-only (control: why the type check is needed)", () => {
            const tsconfig = JSON.parse(read("infra/tsconfig.json"));
            expect(tsconfig.compilerOptions.isolatedModules).toBe(true);
        });

        test("a CI step runs the infra typecheck script", () => {
            const pkg = JSON.parse(read("infra/package.json"));
            expect(pkg.scripts.typecheck).toMatch(/^tsc --noEmit\b/);
            // Not narrowed by an `include`/`files` list, so lib, bin, config and test are all checked.
            const tsconfig = JSON.parse(read("infra/tsconfig.json"));
            expect(tsconfig.include).toBeUndefined();
            expect(tsconfig.files).toBeUndefined();
            const job = /^ {4}infra-typecheck:\n([\s\S]*?)\n(?= {4}\S|\S)/m.exec(text)?.[1] ?? "";
            expect(job).toMatch(/working-directory: infra\n\s+run: npm ci\b/);
            expect(job).toMatch(/working-directory: infra\n\s+run: npm run typecheck$/m);
        });

        test("the type check job grants no permissions beyond the read-only default", () => {
            const job = /^ {4}infra-typecheck:\n([\s\S]*?)\n(?= {4}\S|\S)/m.exec(text)?.[1] ?? "";
            expect(job).not.toBe("");
            expect(job).not.toMatch(/permissions:/);
            expect(text).toMatch(/^permissions:\n\s+contents: read$/m);
        });
    });

    describe("Python setup", () => {
        const desktopJob =
            new RegExp(`^ {4}${DESKTOP_JOB}:\\n[\\s\\S]*?(?=\\n {4}\\S|$(?![\\s\\S]))`, "m").exec(
                text
            )?.[0] ?? "";
        // Every check below except the desktop one runs on the workflow without that job.
        const ubuntuText = text.replace(desktopJob, "");
        const versions = setupPythonVersions(ubuntuText);

        test("every setup-python step is found and sets python-version (control)", () => {
            expect(versions.length).toBeGreaterThan(0);
            expect(versions.length).toBe(
                (ubuntuText.match(/uses:\s*actions\/setup-python@/g) ?? []).length
            );
            versions.forEach((version) => expect(version).toMatch(/\S/));
        });

        test("every job runs on an Ubuntu image the recorded build list covers", () => {
            const images = [...ubuntuText.matchAll(/^\s+runs-on:\s*(\S+)\s*$/gm)].map((m) => m[1]);
            expect(images.length).toBeGreaterThan(0);
            // A runs-on that is not a single literal label (a matrix expression, a list, a label
            // array) is not read above, so it would pass unchecked; every runs-on must be read.
            expect(images.length).toBe((ubuntuText.match(/^\s+runs-on:/gm) ?? []).length);
            images.forEach((image) => {
                expect(["ubuntu-latest", "ubuntu-22.04", "ubuntu-24.04", "ubuntu-26.04"]).toContain(
                    image
                );
            });
        });

        test("the one desktop job runs a matrix of Windows and macOS images on a recorded Python release", () => {
            expect(desktopJob).not.toBe("");
            expect(desktopJob).toMatch(/^\s+runs-on: \$\{\{ matrix\.os \}\}$/m);
            const os = /^\s+os: \[([^\]]*)\]$/m.exec(desktopJob)?.[1] ?? "";
            const images = os.split(",").map((image) => image.trim());
            expect(images.length).toBeGreaterThan(0);
            images.forEach((image) => expect(["windows-latest", "macos-latest"]).toContain(image));
            const [version, ...more] = setupPythonVersions(desktopJob);
            expect(more).toEqual([]);
            expect(PYTHON_BUILT_FOR_DESKTOP_IMAGES).toContain(version);
            // The suite is the one the Ubuntu job runs: same command, same directory.
            expect(desktopJob).toContain("working-directory: tools/VamsIamRoles");
            expect(desktopJob).toContain("python -m unittest discover -s tests -v");
            // Control: the exemption covers this job only, so it grants nothing to another job.
            expect(text.match(/^\s+runs-on:\s*\$\{\{/gm) ?? []).toHaveLength(1);
        });

        test("every setup-python version has a build on every Ubuntu runner image", () => {
            const missing = versions.filter(
                (version) => version === undefined || !hasBuildOnEveryUbuntuImage(version)
            );
            if (missing.length > 0) {
                throw new Error(
                    `setup-python versions with no recorded build for every Ubuntu image: ${JSON.stringify(
                        missing
                    )}\n` +
                        `  recorded: ${PYTHON_BUILT_FOR_EVERY_UBUNTU_IMAGE.join(", ")}\n` +
                        "Pin a release that versions-manifest.json lists with linux x64 files for " +
                        "platform_version 22.04, 24.04 and 26.04, and add it to " +
                        "PYTHON_BUILT_FOR_EVERY_UBUNTU_IMAGE in this test. When GitHub adds an Ubuntu " +
                        "image, re-read the manifest for it and update the list and its comment."
                );
            }
        });
    });

    describe("Python dependency audit", () => {
        const auditJob =
            /^ {4}python-dependency-audit:\n([\s\S]*?)(?=\n {4}\S|$(?![\s\S]))/m.exec(text)?.[1] ??
            "";
        const script = read(".github/scripts/python_dependency_audit.py");

        test("the job exists, carries the release-head guard and grants no extra permissions", () => {
            expect(auditJob).not.toBe("");
            expect(auditJob).toContain(
                "if: ${{ !(github.event_name == 'pull_request' && github.event.pull_request.head.repo.full_name == github.repository && startsWith(github.head_ref, 'release/')) }}"
            );
            expect(auditJob).not.toMatch(/permissions:/);
        });

        test("uv is installed by a SHA-pinned setup-uv at an exact version with its checksum", () => {
            expect(auditJob).toMatch(
                /uses: astral-sh\/setup-uv@[0-9a-f]{40} # v\d+\.\d+\.\d+\n\s+with:\n\s+version: "\d+\.\d+\.\d+"\n\s+checksum: [0-9a-f]{64}\b/
            );
            expect(auditJob).toMatch(/enable-cache: false/);
        });

        test("pip-audit runs at an exact version through the audit script", () => {
            expect(auditJob).toMatch(/PIP_AUDIT_VERSION: "\d+\.\d+\.\d+"/);
            expect(runCommands(auditJob)).toContain(
                "python .github/scripts/python_dependency_audit.py"
            );
        });

        test("the job checks .grype.yaml against the allowlist before the audit", () => {
            const commands = runCommands(auditJob);
            const check = commands.indexOf("python .github/scripts/grype_ignore_check.py");
            expect(check).toBeGreaterThanOrEqual(0);
            expect(check).toBeLessThan(
                commands.indexOf("python .github/scripts/python_dependency_audit.py")
            );
        });

        test("the script finds the projects with git ls-files, not a hand-kept list", () => {
            expect(script).toContain('["git", "ls-files", "-z"]');
            expect(script).toContain('os.path.basename(p) == "uv.lock"');
        });

        test("the script checks each lock, regenerates each export and audits strictly", () => {
            expect(script).toContain('["uv", "lock", "--check"]');
            expect(script).toContain('["uv", "export"] + flags');
            expect(script).toMatch(/"--no-deps", "--disable-pip", "--strict"/);
            // A cached advisory response must not stand in for the live service.
            expect(script).toContain('tempfile.mkdtemp(prefix="pip-audit-cache-")');
        });

        test("a requirements file beside a lock that is not a uv export fails the audit", () => {
            expect(script).toContain(
                'REQUIREMENTS_FILE = re.compile(r"^requirements[^/]*\\.(txt|lock)$")'
            );
            expect(script).toContain("is not a uv export");
            // Every group and extra of the lock is audited too, and the rangedInputs list is validated.
            expect(script).toContain('"--all-extras"');
            expect(script).toContain("check_ranged_inputs(root, tracked, set(lock_dirs))");
        });

        test("annotations escape %, CR and LF, and package names compare PEP 503-normalised", () => {
            expect(script).toContain(
                '.replace("%", "%25").replace("\\r", "%0D").replace("\\n", "%0A")'
            );
            expect(script).toContain('re.sub(r"[-_.]+", "-", str(name)).lower()');
            // One helper writes every annotation, so none bypasses the escaping.
            expect(script.match(/::error/g) ?? []).toHaveLength(1);
        });
    });

    describe("pipeline and VamsMCP suites", () => {
        test("the 3D Basic golden job builds the image through its runner script", () => {
            expect(runCommands(job("conversion-3dbasic-golden")).join("\n")).toContain(
                "backendPipelines/conversion/3dBasic/lambdaContainer/tests/golden/run_golden.sh"
            );
        });

        test("the 3D Basic golden job also runs the suite on the Batch target", () => {
            const golden = job("conversion-3dbasic-golden");
            expect(golden).toMatch(/GOLDEN_TARGET: batch/);
            expect(golden).toMatch(/timeout-minutes: 30\n/);
            expect(
                runCommands(golden).filter((command) => command.includes("run_golden.sh"))
            ).toHaveLength(2);
        });

        const job = (name: string): string =>
            new RegExp(`^ {4}${name}:\\n([\\s\\S]*?)(?=\\n {4}\\S|$(?![\\s\\S]))`, "m").exec(
                text
            )?.[1] ?? "";

        test("one job per pipeline test group runs the discovering runner", () => {
            const pipelines = job("pipelines-test");
            expect(pipelines).toMatch(/^\s+group: \[1, 2, 3\]$/m);
            const runs = runCommands(pipelines).filter((command) =>
                command.startsWith("python backendPipelines/ci/pipeline_tests.py run")
            );
            expect(runs).toEqual([
                'python backendPipelines/ci/pipeline_tests.py run --group ${{ matrix.group }} --work-dir "$RUNNER_TEMP/pipeline-tests" --low-disk',
            ]);
            // The runner's group count is GROUP_COUNT; backendPipelines/tests/test_ci_pipeline_suites.py
            // holds the matrix to it, and the runner itself to the test directories on disk.
            expect(read("backendPipelines/ci/pipeline_tests.py")).toMatch(/^GROUP_COUNT = 3$/m);
        });

        test("the pipeline test jobs install the pinned uv before the runner builds environments with it", () => {
            const pipelines = job("pipelines-test");
            const uv = pipelines.indexOf("astral-sh/setup-uv@");
            const run = pipelines.indexOf("python backendPipelines/ci/pipeline_tests.py run");
            expect(uv).toBeGreaterThanOrEqual(0);
            expect(run).toBeGreaterThan(uv);
            expect(pipelines).toContain('version: "0.13.8"');
            expect(read("backendPipelines/ci/pipeline_tests.py")).toContain('[uv, "venv"');
        });

        test("each pipeline group installs the system packages the runner names, before its tests", () => {
            const pipelines = job("pipelines-test");
            const install = pipelines.indexOf(
                "python backendPipelines/ci/pipeline_tests.py system-packages --group ${{ matrix.group }}"
            );
            const run = pipelines.indexOf("python backendPipelines/ci/pipeline_tests.py run");
            expect(install).toBeGreaterThanOrEqual(0);
            expect(run).toBeGreaterThan(install);
            expect(pipelines).toContain(
                'sudo apt-get install -y --no-install-recommends "${packages[@]}"'
            );
            // A rendering suite runs under xvfb-run; the runner names xvfb for its group.
            expect(read("backendPipelines/ci/pipeline_tests.py")).toMatch(
                /^DISPLAY_SYSTEM_PACKAGES = \("xvfb",/m
            );
        });

        test("the VamsCLI and VamsMCP suites install from their uv.lock, then run pytest", () => {
            const uvSetup =
                /uses: astral-sh\/setup-uv@[0-9a-f]{40} # v\d+\.\d+\.\d+\n\s+with:\n\s+version: "\d+\.\d+\.\d+"\n\s+checksum: [0-9a-f]{64}\b/;
            ["vamscli-test", "vamsmcp-test"].forEach((name) => {
                const body = job(name);
                expect(body).toMatch(uvSetup);
                const commands = runCommands(body);
                const sync = commands.indexOf("uv sync --frozen --extra dev --python 3.12");
                expect(sync).toBeGreaterThanOrEqual(0);
                // The venv goes on PATH, so the pytest steps below run in the locked environment.
                expect(commands).toContain('echo "$PWD/.venv/bin" >> "$GITHUB_PATH"');
                expect(commands.some((command) => /^pytest\b/.test(command))).toBe(true);
                expect(commands.some((command) => /pip install/.test(command))).toBe(false);
            });
        });

        test("the suite jobs and the 3D Basic golden job carry a timeout", () => {
            ["pipelines-test", "vamsmcp-test", "conversion-3dbasic-golden"].forEach((name) => {
                expect(job(name)).toMatch(/^ {8}timeout-minutes: \d+$/m);
            });
        });
    });

    describe("automated security helper scan", () => {
        const ashCheckout = (): string =>
            /- name: Clone automated security helper\n([\s\S]*?)\n\s*\n/.exec(text)?.[1] ?? "";

        test("the scan is cloned at a pinned commit", () => {
            expect(ashCheckout()).toContain("repository: aws-samples/automated-security-helper");
            expect(ashCheckout()).toMatch(/^\s+ref: [0-9a-f]{40}(\s+#.*)?$/m);
        });

        test("the scan's exit code is captured, not discarded", () => {
            const ashRuns = runCommands(text).filter((command) => /^ash\s/.test(command));
            expect(ashRuns.length).toBe(1);
            expect(ashRuns[0]).not.toMatch(/\|\|\s*true\s*$/);
            expect(ashRuns[0]).toContain("|| rc=$?");
        });

        test("results go to a non-hidden directory the report upload reads", () => {
            const outputDir = /ash .*--output-dir "\$GITHUB_WORKSPACE\/([^"]+)"/.exec(text)?.[1];
            expect(outputDir).toBeDefined();
            expect(outputDir?.startsWith(".")).toBe(false);
            expect(text).toMatch(new RegExp(`^\\s+path: ${outputDir}/?$`, "m"));
        });

        test("the summary step fails only when the scan produced no results", () => {
            const summary =
                /- name: Summarize automated security helper results\n([\s\S]*?)\n\s*\n/.exec(
                    text
                )?.[1];
            expect(summary).toBeDefined();
            expect(summary).toContain("set +e");
            expect(summary).toContain("GITHUB_STEP_SUMMARY");
            // A missing results file exits 3, which is the only path to a failed step.
            expect(summary).toContain("raise SystemExit(3)");
            expect(summary).toMatch(/if \[ "\$summary_rc" -eq 3 \]; then\n\s+exit 1\n/);
            expect(summary?.match(/exit 1/g)?.length).toBe(1);
            expect(summary?.trimEnd().endsWith("exit 0")).toBe(true);
        });

        test("the base image is pulled with retries before the scan, with a Docker Hub fallback", () => {
            const pull = /- name: Pull the ASH base image\n([\s\S]*?)\n\s*\n/.exec(text)?.[1];
            expect(pull).toBeDefined();
            expect(pull).toContain("ash/Dockerfile");
            expect(pull).toContain("--build-arg BASE_IMAGE=");
            expect(text.indexOf("- name: Pull the ASH base image")).toBeLessThan(
                text.indexOf("- name: Run automated security helper")
            );
        });

        describe("Trivy for the ASH image", () => {
            const step =
                /- name: Provide a pinned Trivy to the ASH image build\n([\s\S]*?)\n\s*\n/.exec(
                    text
                )?.[1] ?? "";
            const commands = runCommands(step);

            test("the Trivy version and the archive's SHA-256 are pinned in the workflow", () => {
                expect(step).toMatch(/^\s+TRIVY_VERSION: "\d+\.\d+\.\d+"$/m);
                expect(step).toMatch(/^\s+TRIVY_SHA256: [0-9a-f]{64}(\s+#.*)?$/m);
            });

            test("the archive comes from the GitHub release and is verified before use", () => {
                const download = commands.findIndex((command) =>
                    command.includes(
                        "https://github.com/aquasecurity/trivy/releases/download/v${TRIVY_VERSION}/"
                    )
                );
                const verify = commands.findIndex(
                    (command) =>
                        command.includes("${TRIVY_SHA256}") &&
                        command.includes("sha256sum --check --strict")
                );
                const extract = commands.findIndex((command) => /^tar -xzf /.test(command));
                expect(download).toBeGreaterThanOrEqual(0);
                expect(verify).toBeGreaterThan(download);
                expect(extract).toBeGreaterThan(verify);
                expect(commands[0]).toBe("set -euo pipefail");
            });

            test("no install script or get.trivy.dev download is used", () => {
                expect(step).not.toContain("get.trivy.dev");
                expect(step).not.toMatch(/\|\s*(ba)?sh\b/);
                expect(text).not.toContain("get.trivy.dev/trivy");
            });

            test("the ASH install line is swapped for the verified binary, failing when absent", () => {
                expect(step).toContain("ash/Dockerfile");
                expect(step).toContain('ARG TRIVY_VERSION="v{version}"');
                expect(step).toContain("COPY ci-trivy/trivy /usr/local/bin/trivy");
                expect(step).toMatch(
                    /if count != 1:\n\s+print\(f"::error[^\n]*\n\s+sys\.exit\(1\)/
                );
            });

            // The Trivy pins are only valid for the ASH commit they were taken from: ASH's Dockerfile
            // names the Trivy version, and the step refuses any other. Moving one without the other
            // fails here first, with the steps to follow, rather than in the ash job on GitHub.
            const RECORDED_PINS = {
                ashRef: "af1206aff596f1288ad066828058b3011de2a998", // pragma: allowlist secret
                trivyVersion: "0.69.3",
                trivySha256: "1816b632dfe529869c740c0913e36bd1629cb7688bd5634f4a858c1d57c88b75", // pragma: allowlist secret
            };

            test("the Trivy pins move together with the ASH ref", () => {
                const current = {
                    ashRef: /^\s+ref: ([0-9a-f]{40})/m.exec(ashCheckout())?.[1] ?? "",
                    trivyVersion: /^\s+TRIVY_VERSION: "([^"]+)"/m.exec(step)?.[1] ?? "",
                    trivySha256: /^\s+TRIVY_SHA256: ([0-9a-f]{64})/m.exec(step)?.[1] ?? "",
                };
                if (JSON.stringify(current) !== JSON.stringify(RECORDED_PINS)) {
                    throw new Error(
                        "The ASH ref and the Trivy pins in .github/workflows/ci.yml changed apart.\n" +
                            `  recorded: ${JSON.stringify(RECORDED_PINS)}\n` +
                            `  workflow: ${JSON.stringify(current)}\n` +
                            "After an ASH bump: read ARG TRIVY_VERSION in the ASH Dockerfile at the new ref, " +
                            "set TRIVY_VERSION to it and TRIVY_SHA256 to the sha256 of " +
                            "trivy_<version>_Linux-64bit.tar.gz from that Trivy release's checksums file, " +
                            "then update RECORDED_PINS in this test to all three values."
                    );
                }
            });

            test("it runs after the ASH clone and before the scan", () => {
                const at = text.indexOf("- name: Provide a pinned Trivy to the ASH image build");
                expect(at).toBeGreaterThan(text.indexOf("- name: Clone automated security helper"));
                expect(at).toBeLessThan(text.indexOf("- name: Run automated security helper"));
            });
        });

        // The scan reads `.ash/.ash.yaml` from the checked-out source. It turns off the report
        // formats nothing reads, which is most of the job's time, and nothing else.
        describe("ASH config", () => {
            const config = read(".ash/.ash.yaml");
            const reporters = /^reporters:\n((?:[ #].*\n|\n)*?)(?=^\S)/m.exec(config)?.[1] ?? "";
            const disabled = [...reporters.matchAll(/^ {4}([a-z-]+):\n {8}enabled: false$/gm)].map(
                (m) => m[1]
            );

            test("only the unused report formats are disabled", () => {
                expect(disabled.sort()).toEqual([
                    "csv",
                    "cyclonedx",
                    "flat-json",
                    "gitlab-cyclonedx",
                    "gitlab-sast",
                    "junitxml",
                    "ocsf",
                    "spdx",
                    "yaml",
                ]);
            });

            test("the formats the report artifact keeps stay enabled", () => {
                ["sarif", "html", "markdown", "text"].forEach((format) => {
                    expect(disabled).not.toContain(format);
                });
            });

            test("no scanner, ignore path or threshold is set", () => {
                expect(config).not.toMatch(/^scanners:/m);
                expect(config).not.toMatch(/^\s+ignore_paths:/m);
                expect(config).not.toMatch(/severity_threshold/);
                expect(config).toMatch(/^global_settings:\n {4}suppressions:\n/m);
            });

            // A suppression pinned to a line matches nothing once the file gains lines above it,
            // and the finding is reported again. Each pinned range must still hold a value of the
            // kind its rule detects, and a detect-secrets entry must still hold the value that was
            // reviewed: `value_sha1_prefix` records the first 8 characters of the SHA-1
            // detect-secrets reports for it (`hashed_secret`), never the value.
            describe("line-pinned suppressions", () => {
                type Suppression = {
                    rule_id: string;
                    path?: string;
                    line_start?: number;
                    line_end?: number;
                    value_sha1_prefix?: string;
                    reason?: string;
                };
                const block = config.slice(config.indexOf("\n    suppressions:\n"));
                const entries: Suppression[] = block
                    .split(/\n {8}- (?=rule_id:)/)
                    .slice(1)
                    .map((entry) => {
                        const field = (name: string) =>
                            new RegExp(`^(?: {10})?${name}:\\s*(.+)$`, "m").exec(entry)?.[1].trim();
                        const start = field("line_start");
                        const end = field("line_end");
                        return {
                            rule_id: field("rule_id") ?? "",
                            path: field("path"),
                            line_start: start === undefined ? undefined : Number(start),
                            line_end: end === undefined ? undefined : Number(end),
                            value_sha1_prefix: field("value_sha1_prefix")?.replace(/^"|"$/g, ""),
                            reason: field("reason"),
                        };
                    });
                const pinned = entries.filter(
                    (s) => s.path !== undefined && s.line_start !== undefined
                );

                // The value each secret rule detects; any other rule needs a non-blank line.
                const tokens: Record<string, RegExp> = {
                    "SECRET-HEX-HIGH-ENTROPY-STRING": /[0-9a-fA-F]{16,}/,
                    "SECRET-BASE64-HIGH-ENTROPY-STRING": /[A-Za-z0-9+/=_-]{20,}/,
                    "SECRET-SECRET-KEYWORD": /key|secret|passw(or)?d|pwd|token/i,
                    "SECRET-BASIC-AUTH-CREDENTIALS": /:\/\/[^\s:@/]+:[^\s:@/]+@/,
                };

                test("every entry is parsed, and line-pinned entries exist (control)", () => {
                    expect(entries.length).toBe((block.match(/^ {8}- rule_id:/gm) ?? []).length);
                    entries.forEach((s) => expect(s.rule_id).not.toBe(""));
                    expect(pinned.length).toBeGreaterThan(0);
                });

                test("each pinned range holds a value of the kind its rule detects", () => {
                    const failures: string[] = [];
                    pinned.forEach((s) => {
                        const start = s.line_start as number;
                        const end = s.line_end ?? start;
                        const where = `${s.path}:${start}-${end} (${s.rule_id}; reason: ${s.reason})`;
                        if (!exists(s.path as string)) {
                            failures.push(`${where}: file not found`);
                            return;
                        }
                        const lines = read(s.path as string).split("\n");
                        if (!(start >= 1 && end >= start && end <= lines.length)) {
                            failures.push(
                                `${where}: range outside the file's ${lines.length} lines`
                            );
                            return;
                        }
                        const text = lines.slice(start - 1, end);
                        const token = tokens[s.rule_id] ?? /\S/;
                        if (!text.some((line) => token.test(line))) {
                            failures.push(
                                `${where}: no matching value; lines read ${JSON.stringify(text)}`
                            );
                        }
                    });
                    expect(failures).toEqual([]);
                });

                // The strings on a line that detect-secrets can report as the secret of a rule. It
                // hashes the secret as UTF-8 with SHA-1, so the reviewed value is on the line when
                // one of these has the recorded hash. Hex and base64 findings are a whole run of
                // the rule's character set, a basic-auth finding is the password of the URL, and a
                // keyword finding is the value after the keyword, which is a quoted string, a run
                // without separators, the rest of the line after `=` or `:`, or the text between
                // two quote characters.
                const candidates = (rule: string, lines: string[]): string[] => {
                    const found = new Set<string>();
                    lines.forEach((raw) => {
                        const line = raw.replace(/\r$/, "");
                        const add = (pattern: RegExp, group = 0) => {
                            for (const m of line.matchAll(pattern)) {
                                if (m[group]) {
                                    found.add(m[group]);
                                }
                            }
                        };
                        if (rule === "SECRET-HEX-HIGH-ENTROPY-STRING") {
                            add(/[0-9a-fA-F]+/g);
                        } else if (rule === "SECRET-BASE64-HIGH-ENTROPY-STRING") {
                            add(/[A-Za-z0-9+/=_-]+/g);
                        } else if (rule === "SECRET-BASIC-AUTH-CREDENTIALS") {
                            add(/:\/\/[^\s:@/]+:([^\s:@/]+)@/g, 1);
                        } else {
                            add(/[^\s"'`,;()<>[\]{}]+/g);
                            add(/[=:]\s*(\S.*?)\s*$/g, 1);
                            const quotes = [...line.matchAll(/["'`]/g)].map(
                                (m) => m.index as number
                            );
                            quotes.forEach((from, i) =>
                                quotes.slice(i + 1).forEach((to) => {
                                    if (to > from + 1) {
                                        found.add(line.slice(from + 1, to));
                                    }
                                })
                            );
                        }
                    });
                    return [...found];
                };
                const sha1Prefix = (value: string) =>
                    createHash("sha1").update(value, "utf8").digest("hex").slice(0, 8);
                const hashed = pinned.filter((s) => s.rule_id in tokens);

                test("the value hash is the SHA-1 detect-secrets reports (control)", () => {
                    // SHA-1 of the UTF-8 string, as PotentialSecret.hash_secret computes it.
                    expect(sha1Prefix("abc")).toBe("a9993e36");
                    expect(
                        candidates("SECRET-HEX-HIGH-ENTROPY-STRING", ['"id": "0123abcd"'])
                    ).toContain("0123abcd");
                    expect(hashed.length).toBeGreaterThan(0);
                });

                test("each pinned detect-secrets entry records the hash of its reviewed value", () => {
                    const malformed = hashed
                        .filter(
                            (s) => !/^[0-9a-f]{8}( [0-9a-f]{8})*$/.test(s.value_sha1_prefix ?? "")
                        )
                        .map((s) => `${s.path}:${s.line_start} (${s.rule_id})`);
                    expect(malformed).toEqual([]);
                });

                test("each pinned range still holds the value that was reviewed", () => {
                    const failures: string[] = [];
                    hashed.forEach((s) => {
                        const start = s.line_start as number;
                        const end = s.line_end ?? start;
                        if (!exists(s.path as string) || !s.value_sha1_prefix) {
                            return; // reported by the tests above
                        }
                        const text = read(s.path as string)
                            .split("\n")
                            .slice(start - 1, end);
                        const present = new Set(candidates(s.rule_id, text).map(sha1Prefix));
                        s.value_sha1_prefix
                            .split(" ")
                            .filter((prefix) => !present.has(prefix))
                            .forEach((prefix) =>
                                failures.push(
                                    `${s.path}:${start}-${end} (${s.rule_id}): no value with SHA-1 ` +
                                        `${prefix}... on the pinned range; review the value there and ` +
                                        `record its hash`
                                )
                            );
                    });
                    expect(failures).toEqual([]);
                });
            });
        });
    });
});
