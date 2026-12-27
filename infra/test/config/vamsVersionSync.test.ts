/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The VAMS version string is duplicated across surfaces that ship independently: the root
 * package.json (and its lockfile header), the CDK stack descriptions (VAMS_VERSION), the CLI's
 * `--version`, the MCP server's package metadata and importable `__version__`, and the IAM roles
 * tool's importable `__version__`. Nothing joins
 * them at build time, so a partial roll leaves one surface reporting the previous release. Each
 * file is read as text and compared to VAMS_VERSION; a mismatch names the file.
 */

import * as fs from "fs";
import * as path from "path";
import { VAMS_VERSION } from "../../config/config";

const REPO_ROOT = path.resolve(__dirname, "..", "..", "..");

function read(relativePath: string): string {
    return fs.readFileSync(path.join(REPO_ROOT, relativePath), "utf8");
}

function capture(text: string, pattern: RegExp, label: string): string {
    const match = pattern.exec(text);
    if (!match) {
        throw new Error(`${label}: no line matches ${pattern}`);
    }
    return match[1];
}

describe("VAMS version roll", () => {
    it("VAMS_VERSION is a release version", () => {
        expect(VAMS_VERSION).toMatch(/^\d+\.\d+\.\d+$/);
    });

    it("root package.json and the lockfile header carry VAMS_VERSION", () => {
        const pkg = JSON.parse(read("package.json"));
        const lock = JSON.parse(read("package-lock.json"));
        expect(pkg.version).toBe(VAMS_VERSION);
        expect(lock.version).toBe(VAMS_VERSION);
        expect(lock.packages[""].version).toBe(VAMS_VERSION);
    });

    it("the CLI carries VAMS_VERSION in both of its constants", () => {
        const text = read("tools/VamsCLI/vamscli/version.py");
        expect(capture(text, /^__version__ = "([^"]+)"/m, "version.py __version__")).toBe(
            VAMS_VERSION
        );
        expect(capture(text, /^CLI_VERSION = "([^"]+)"/m, "version.py CLI_VERSION")).toBe(
            VAMS_VERSION
        );
    });

    it("the MCP server carries VAMS_VERSION in its package metadata and importable __version__", () => {
        expect(
            capture(read("tools/VamsMCP/pyproject.toml"), /^version = "([^"]+)"/m, "MCP pyproject")
        ).toBe(VAMS_VERSION);
        expect(
            capture(
                read("tools/VamsMCP/vams_mcp/__init__.py"),
                /^__version__ = "([^"]+)"/m,
                "MCP __init__"
            )
        ).toBe(VAMS_VERSION);
    });

    it("the IAM roles tool carries VAMS_VERSION in its importable __version__", () => {
        expect(
            capture(
                read("tools/VamsIamRoles/vams_iam_roles/__init__.py"),
                /^__version__ = "([^"]+)"/m,
                "IAM roles tool __init__"
            )
        ).toBe(VAMS_VERSION);
        // The package metadata reads the version from the module, so pyproject.toml holds no copy.
        expect(read("tools/VamsIamRoles/pyproject.toml")).toMatch(
            /^version = \{attr = "vams_iam_roles\.__version__"\}$/m
        );
    });

    it("the OpenAPI document carries VAMS_VERSION as info.version", () => {
        expect(
            capture(
                read("documentation/VAMS_API.yaml"),
                /^info:[\s\S]*?^ {4}version: "([^"]+)"/m,
                "VAMS_API.yaml"
            )
        ).toBe(VAMS_VERSION);
    });
});
