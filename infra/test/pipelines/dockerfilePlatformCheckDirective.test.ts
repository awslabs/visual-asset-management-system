/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Every tracked Dockerfile whose `FROM --platform=` names a constant platform skips BuildKit's
 * `FromPlatformFlagConstDisallowed` check (#435).
 *
 * The pipeline images pin `--platform=linux/amd64` on purpose: the Lambda and AWS Batch compute that
 * runs them is x86_64 whatever host builds them. BuildKit's build checks warn on a constant platform on
 * every build, so each such file carries `# check=skip=FromPlatformFlagConstDisallowed` as a parser
 * directive. Docker documents that a parser directive after a comment, blank line or instruction is
 * treated as a comment, so the directive goes on line 1, above the copyright header, which works with
 * every BuildKit version.
 *
 * Tracked files only (`git ls-files`): the splat toolbox Dockerfile is gitignored and arrives from an
 * upstream sync, so a directory walk would pass or fail on a file that is not part of the repository.
 */

import { execFileSync } from "child_process";
import * as fs from "fs";
import * as path from "path";

const REPO_ROOT = path.resolve(__dirname, "..", "..", "..");
const CHECK = "FromPlatformFlagConstDisallowed";

/** Tracked files, relative to the VAMS root; undefined when git is unavailable (a source archive). */
function trackedFiles(): string[] | undefined {
    try {
        return execFileSync("git", ["ls-files", "-z"], {
            cwd: REPO_ROOT,
            encoding: "utf8",
            maxBuffer: 64 * 1024 * 1024,
            stdio: ["ignore", "pipe", "ignore"],
        })
            .split("\0")
            .filter((p) => p !== "");
    } catch {
        return undefined;
    }
}

/** True when a `FROM` instruction passes `--platform=` a literal value rather than a build argument. */
function hasConstantPlatform(text: string): boolean {
    return text
        .split(/\r?\n/)
        .some((line) => /^\s*FROM\s+(?:--\S+\s+)*--platform=(?!\$)\S+/i.test(line));
}

/**
 * The checks the file's parser directives skip. Directives are the `# key=value` lines at the top of the
 * file; the first line that is not one ends them, so a directive under a comment is not read.
 */
function skippedChecks(text: string): string[] {
    const skipped: string[] = [];
    for (const line of text.split(/\r?\n/)) {
        const directive = line.match(/^#\s*([a-zA-Z][a-zA-Z0-9]*)\s*=\s*(.+?)\s*$/);
        if (!directive) break;
        const [, key, value] = directive;
        if (key.toLowerCase() !== "check") continue;
        const skip = value.match(/(?:^|;)\s*skip\s*=\s*([^;]+)/);
        if (skip) skipped.push(...skip[1].split(",").map((s) => s.trim()));
    }
    return skipped;
}

describe("the directive parser", () => {
    test("reads a check directive on line 1, alone or after a syntax directive", () => {
        expect(skippedChecks(`# check=skip=${CHECK}\n# Copyright\nFROM x`)).toEqual([CHECK]);
        expect(
            skippedChecks(`# syntax=docker/dockerfile:1\n# check=skip=A,${CHECK}\nFROM x`)
        ).toEqual(["A", CHECK]);
    });

    test("ignores a check directive below a comment or a blank line", () => {
        expect(skippedChecks(`# Copyright\n# check=skip=${CHECK}\nFROM x`)).toEqual([]);
        expect(skippedChecks(`\n# check=skip=${CHECK}\nFROM x`)).toEqual([]);
    });

    test("tells a constant platform from a build argument", () => {
        expect(hasConstantPlatform("FROM --platform=linux/amd64 python:3.12 AS b")).toBe(true);
        expect(hasConstantPlatform("FROM --platform=linux/amd64 $IMAGE")).toBe(true);
        expect(hasConstantPlatform("FROM --platform=$TARGETPLATFORM python:3.12")).toBe(false);
        expect(hasConstantPlatform("FROM python:3.12")).toBe(false);
    });
});

const files = trackedFiles();
const describeWithGit = files ? describe : describe.skip;

describeWithGit(`every tracked Dockerfile with a constant platform skips ${CHECK}`, () => {
    const pinned = (files ?? [])
        .filter((f) => path.posix.basename(f).includes("Dockerfile"))
        .filter((f) => fs.existsSync(path.join(REPO_ROOT, f)))
        .filter((f) => hasConstantPlatform(fs.readFileSync(path.join(REPO_ROOT, f), "utf8")));

    test("the scan finds the pinned pipeline Dockerfiles", () => {
        // The control: "every file has the directive" is satisfied by an empty list.
        expect(pinned).toContain(
            "backendPipelines/conversion/coordinateTransform/container/Dockerfile"
        );
        expect(pinned).toContain("infra/config/docker/Dockerfile-customDependencyBuildConfig");
        expect(pinned.length).toBeGreaterThanOrEqual(13);
    });

    test("each one carries the directive at the top of the file", () => {
        const missing = pinned.filter(
            (f) => !skippedChecks(fs.readFileSync(path.join(REPO_ROOT, f), "utf8")).includes(CHECK)
        );
        expect(missing).toEqual([]);
    });
});
