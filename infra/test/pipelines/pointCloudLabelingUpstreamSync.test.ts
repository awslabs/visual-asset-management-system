/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The upstream source sync, run against a local temporary git repository. No network is used.
 */

import { execFileSync } from "child_process";
import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import {
    SYNCED_COMMIT_FILE,
    UPSTREAM_SYNC_ALLOW_LIST,
    VAMS_OWNED_CONTAINER_PATHS,
    assertCommitHash,
    assertNotVamsOwned,
    assertRepoUrl,
    syncUpstreamSources,
} from "../../lib/nestedStacks/pipelines/analysis/pointCloudLabeling/constructs/upstreamSourceSync";

const git = (cwd: string, ...args: string[]): string =>
    execFileSync("git", args, { cwd, encoding: "utf8" }).trim();

const write = (root: string, relative: string, content: string) => {
    const file = path.join(root, relative);
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(file, content);
};

const PINNED_DOCKERFILE = `FROM example/base:1@sha256:${"b".repeat(64)}\nCOPY src/ ./src/\n`;

describe("upstream source sync", () => {
    let workDir: string;
    let upstream: string;
    let commit: string;
    let target: string;

    beforeAll(() => {
        workDir = fs.mkdtempSync(path.join(os.tmpdir(), "pcl-sync-test-"));
        upstream = path.join(workDir, "upstream");
        fs.mkdirSync(upstream);
        git(upstream, "init", "-q");
        git(upstream, "config", "user.email", "test@example.com");
        git(upstream, "config", "user.name", "test");
        git(upstream, "config", "uploadpack.allowAnySHA1InWant", "true");
        // Every allow-listed path, plus content the sync must leave behind.
        write(upstream, "Dockerfile.gpu", PINNED_DOCKERFILE);
        for (const file of [
            ".dockerignore",
            "pyproject.toml",
            "uv.lock",
            "README.md",
            "LICENSE",
            "NOTICE",
            "THIRD-PARTY-LICENSES",
            "scripts/patch_mmengine_metadata.py",
            "scripts/patch_mmdet3d_lyft.py",
        ]) {
            write(upstream, file, `upstream ${file}\n`);
        }
        write(upstream, "src/pointcloud_detect/__init__.py", "# upstream\n");
        write(upstream, "src/pointcloud_detect/sub/module.py", "# upstream\n");
        write(upstream, "frontend/app.js", "// not synced\n");
        write(upstream, "infrastructure/stack.ts", "// not synced\n");
        write(upstream, "scripts/convert-dales-aerial.py", "# not synced\n");
        write(upstream, "tests/test_upstream.py", "# not synced\n");
        write(upstream, "src/vams_pointcloud_labeling/__init__.py", "# upstream must not win\n");
        write(upstream, "buildspec.yml", "upstream buildspec must not win\n");
        git(upstream, "add", "-A");
        git(upstream, "commit", "-q", "-m", "upstream");
        commit = git(upstream, "rev-parse", "HEAD");
    });

    afterAll(() => fs.rmSync(workDir, { recursive: true, force: true }));

    beforeEach(() => {
        target = path.join(workDir, `target-${Math.random().toString(16).slice(2)}`);
        // VAMS-owned files already present in the container directory.
        write(target, "src/vams_pointcloud_labeling/__init__.py", "# vams\n");
        write(target, "buildspec.yml", "vams buildspec\n");
        write(target, ".gitignore", "vams ignore\n");
        write(target, "tests/test_vams.py", "# vams test\n");
    });

    test("copies the allow-list and writes the synced-commit marker", () => {
        syncUpstreamSources({ repoUrl: upstream, commit, targetDir: target });
        for (const entry of UPSTREAM_SYNC_ALLOW_LIST) {
            expect([entry, fs.existsSync(path.join(target, entry))]).toEqual([entry, true]);
        }
        expect(fs.existsSync(path.join(target, "src/pointcloud_detect/sub/module.py"))).toBe(true);
        expect(fs.readFileSync(path.join(target, SYNCED_COMMIT_FILE), "utf8")).toBe(`${commit}\n`);
        expect(fs.readFileSync(path.join(target, "src", SYNCED_COMMIT_FILE), "utf8")).toBe(
            `${commit}\n`
        );
    });

    test("copies nothing outside the allow-list", () => {
        syncUpstreamSources({ repoUrl: upstream, commit, targetDir: target });
        for (const absent of [
            "frontend",
            "infrastructure",
            "scripts/convert-dales-aerial.py",
            "tests/test_upstream.py",
        ]) {
            expect([absent, fs.existsSync(path.join(target, absent))]).toEqual([absent, false]);
        }
    });

    test("never overwrites a VAMS-owned path", () => {
        syncUpstreamSources({ repoUrl: upstream, commit, targetDir: target });
        expect(
            fs.readFileSync(path.join(target, "src/vams_pointcloud_labeling/__init__.py"), "utf8")
        ).toBe("# vams\n");
        expect(fs.readFileSync(path.join(target, "buildspec.yml"), "utf8")).toBe(
            "vams buildspec\n"
        );
        expect(fs.readFileSync(path.join(target, ".gitignore"), "utf8")).toBe("vams ignore\n");
        expect(fs.existsSync(path.join(target, "tests/test_vams.py"))).toBe(true);
        expect(fs.existsSync(path.join(target, "tests/test_upstream.py"))).toBe(false);
    });

    test("replaces the detector package so a file removed upstream does not survive", () => {
        write(target, "src/pointcloud_detect/stale.py", "# from an earlier pin\n");
        syncUpstreamSources({ repoUrl: upstream, commit, targetDir: target });
        expect(fs.existsSync(path.join(target, "src/pointcloud_detect/stale.py"))).toBe(false);
    });

    test("refuses a checked-out commit that differs from the requested one, and writes nothing", () => {
        const runGit = (args: string[]): string =>
            args.includes("rev-parse")
                ? `${"0".repeat(40)}\n`
                : execFileSync("git", args, { encoding: "utf8" });
        expect(() =>
            syncUpstreamSources({ repoUrl: upstream, commit, targetDir: target, runGit })
        ).toThrow(/does not match the requested/);
        expect(fs.existsSync(path.join(target, SYNCED_COMMIT_FILE))).toBe(false);
        expect(fs.existsSync(path.join(target, "Dockerfile.gpu"))).toBe(false);
    });

    test("leaves no clone behind on success or failure", () => {
        const before = fs
            .readdirSync(os.tmpdir())
            .filter((n) => n.startsWith("point-cloud-labeling-"));
        syncUpstreamSources({ repoUrl: upstream, commit, targetDir: target });
        expect(() =>
            syncUpstreamSources({ repoUrl: upstream, commit: "f".repeat(40), targetDir: target })
        ).toThrow(/sync failed/);
        const after = fs
            .readdirSync(os.tmpdir())
            .filter((n) => n.startsWith("point-cloud-labeling-"));
        expect(after).toEqual(before);
    });

    test("fails when the pinned Dockerfile carries an unrecorded unpinned source", () => {
        const repo = path.join(workDir, "unpinned");
        fs.mkdirSync(repo);
        git(repo, "init", "-q");
        git(repo, "config", "user.email", "test@example.com");
        git(repo, "config", "user.name", "test");
        git(repo, "config", "uploadpack.allowAnySHA1InWant", "true");
        fs.cpSync(upstream, repo, {
            recursive: true,
            filter: (s) => !s.includes(`${path.sep}.git`),
        });
        write(
            repo,
            "Dockerfile.gpu",
            `${PINNED_DOCKERFILE}RUN git clone https://github.com/example/Floating.git /tmp/f\n`
        );
        git(repo, "add", "-A");
        git(repo, "commit", "-q", "-m", "unpinned");
        const unpinnedCommit = git(repo, "rev-parse", "HEAD");
        expect(() =>
            syncUpstreamSources({ repoUrl: repo, commit: unpinnedCommit, targetDir: target })
        ).toThrow(/Point Cloud Labeling Dockerfile pin posture changed/);
        expect(fs.existsSync(path.join(target, SYNCED_COMMIT_FILE))).toBe(false);
    });

    describe("input validation", () => {
        test.each([
            "main",
            "v1.0",
            "7bb1133",
            "7BB113336D5D25931524100EF669DAE11F99F53".padEnd(40, "A"),
            `${"a".repeat(39)}`,
        ])("refuses a revision that is not a full lowercase commit hash: %s", (revision) => {
            expect(() => assertCommitHash(revision)).toThrow(/40-character/);
        });

        test("accepts a full commit hash", () => {
            expect(() => assertCommitHash("a".repeat(40))).not.toThrow();
        });

        test.each([
            "http://example.com/r.git",
            "git@example.com:r.git",
            "relative/path",
            "https://x/y;rm -rf",
        ])("refuses a repository that is neither https nor an absolute path: %s", (url) => {
            expect(() => assertRepoUrl(url)).toThrow(/https URL or an absolute path/);
        });

        test("the allow-list holds no VAMS-owned path and none leaves the directory", () => {
            for (const entry of UPSTREAM_SYNC_ALLOW_LIST) {
                expect(() => assertNotVamsOwned(target, entry.replace(/\/$/, ""))).not.toThrow();
            }
        });

        test.each([
            ...VAMS_OWNED_CONTAINER_PATHS,
            "src/vams_pointcloud_labeling/x.py",
            "tests/a/b.py",
        ])("refuses to write below a VAMS-owned path: %s", (owned) => {
            expect(() => assertNotVamsOwned(target, owned)).toThrow(/VAMS-owned/);
        });

        test("refuses a path that leaves the container directory", () => {
            expect(() => assertNotVamsOwned(target, "../outside")).toThrow(/leaves the container/);
        });
    });
});
