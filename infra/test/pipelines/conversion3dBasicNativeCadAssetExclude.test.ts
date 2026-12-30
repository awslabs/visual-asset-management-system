/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The source asset of the `batch-cad` CodeBuild project (issue 2852) names the image tag, so its content hash must
 * change only when an input of the image changes.
 *
 * `lambdaContainer/.dockerignore` lists the files the image build never reads (the uv lock files, tests,
 * caches). The asset's `exclude` list in `conversion3dBasicNativeCadCodeBuild-construct.ts` must cover every one
 * of them, except `Dockerfile` and `.dockerignore` themselves, which the build reads. Otherwise a lock-file bump
 * that changes no requirements export gives a new tag for an unchanged image.
 */

import * as cdk from "aws-cdk-lib";
import * as fs from "fs";
import * as os from "os";
import * as path from "path";

const REPO_ROOT = path.join(__dirname, "..", "..", "..");
const CONTAINER_DIR = path.join(
    REPO_ROOT,
    "backendPipelines",
    "conversion",
    "3dBasic",
    "lambdaContainer"
);
const CONSTRUCT = path.join(
    REPO_ROOT,
    "infra",
    "lib",
    "nestedStacks",
    "pipelines",
    "conversion",
    "3dBasic",
    "constructs",
    "conversion3dBasicNativeCadCodeBuild-construct.ts"
);

/** The strings of the `exclude: [...]` array of the source asset. */
function assetExcludes(): string[] {
    const source = fs.readFileSync(CONSTRUCT, "utf8");
    const block = /exclude:\s*\[([\s\S]*?)\n\s*\],/.exec(source);
    expect(block).not.toBeNull();
    const withoutComments = block![1].replace(/\/\/[^\n]*/g, "");
    return [...withoutComments.matchAll(/"([^"]+)"/g)].map((match) => match[1]);
}

/** The file entries of .dockerignore the image build does not read. */
function dockerignoreFiles(): string[] {
    return fs
        .readFileSync(path.join(CONTAINER_DIR, ".dockerignore"), "utf8")
        .split("\n")
        .map((line) => line.trim())
        .filter((line) => line !== "" && !line.startsWith("#"))
        .filter((line) => !line.endsWith("/") && !line.includes("*"))
        .filter((line) => line !== "Dockerfile" && line !== ".dockerignore");
}

describe("the batch-cad CodeBuild source asset", () => {
    test("excludes every file the image build never reads", () => {
        const excluded = assetExcludes();
        const files = dockerignoreFiles();
        expect(files).toEqual(
            expect.arrayContaining([
                "uv.lock",
                "pyproject.toml",
                "native_cad_deps/uv.lock",
                "native_cad_deps/pyproject.toml",
            ])
        );
        for (const file of files) {
            expect(excluded).toContain(file);
        }
    });

    test("still includes the Dockerfile, .dockerignore and the requirements exports the build reads", () => {
        const excluded = assetExcludes();
        for (const name of [
            "Dockerfile",
            ".dockerignore",
            "requirements.txt",
            "native_cad_deps/requirements.txt",
        ]) {
            expect(excluded).not.toContain(name);
            expect(fs.existsSync(path.join(CONTAINER_DIR, name))).toBe(true);
        }
    });

    test("the asset hash ignores a lock-file change and follows a requirements change", () => {
        const copy = fs.mkdtempSync(path.join(os.tmpdir(), "cad-asset-"));
        try {
            for (const name of [
                "Dockerfile",
                "requirements.txt",
                "uv.lock",
                "pyproject.toml",
                "native_cad_deps/requirements.txt",
                "native_cad_deps/uv.lock",
                "native_cad_deps/pyproject.toml",
            ]) {
                fs.mkdirSync(path.dirname(path.join(copy, name)), { recursive: true });
                fs.copyFileSync(path.join(CONTAINER_DIR, name), path.join(copy, name));
            }
            const hash = () => cdk.FileSystem.fingerprint(copy, { exclude: assetExcludes() });
            const before = hash();
            for (const name of ["uv.lock", "pyproject.toml", "native_cad_deps/uv.lock"]) {
                fs.appendFileSync(path.join(copy, name), "\n# a lock-file bump\n");
            }
            expect(hash()).toBe(before);
            fs.appendFileSync(path.join(copy, "native_cad_deps/requirements.txt"), "\n# changed\n");
            expect(hash()).not.toBe(before);
        } finally {
            fs.rmSync(copy, { recursive: true, force: true });
        }
    });
});
