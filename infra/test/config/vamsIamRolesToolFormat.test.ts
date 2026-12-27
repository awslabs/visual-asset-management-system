/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The `vams-iam-roles` tool (tools/VamsIamRoles) reads the cloud assembly that `npx cdk synth` writes and
 * refuses a cloud assembly major or an aws-cdk-lib major it has no golden bundle for. `infra/package.json`
 * takes aws-cdk-lib as a caret range, so a routine dependency bump can move the assembly major. This test
 * fails that bump in CI, with a pointer to the tool, instead of leaving every IAM team with exit 2.
 */

import * as fs from "fs";
import * as path from "path";
import { newTestApp } from "../support/testApp";

const REPO_ROOT = path.resolve(__dirname, "..", "..", "..");
const BUNDLE_PY = fs.readFileSync(
    path.join(REPO_ROOT, "tools/VamsIamRoles/vams_iam_roles/bundle.py"),
    "utf8"
);

describe("vams-iam-roles supported report format", () => {
    it("supports the cloud assembly major that the installed aws-cdk-lib writes", () => {
        const dict = /^SUPPORTED_ASSEMBLY = \{([^}]*)\}/m.exec(BUNDLE_PY);
        expect(dict).not.toBeNull();
        const supported = [...(dict as RegExpExecArray)[1].matchAll(/"(\d+)":/g)].map((m) => m[1]);
        const written = newTestApp().synth().version.split(".")[0];
        expect({ assemblyMajor: written, supported }).toEqual({
            assemblyMajor: written,
            supported: expect.arrayContaining([written]),
        });
    });

    it("supports the aws-cdk-lib major that infra installs", () => {
        const major = /^SUPPORTED_CDK_LIB_MAJOR = "(\d+)"/m.exec(BUNDLE_PY);
        expect(major).not.toBeNull();
        const installed = JSON.parse(
            fs.readFileSync(
                path.join(__dirname, "..", "..", "node_modules/aws-cdk-lib/package.json"),
                "utf8"
            )
        ).version as string;
        expect(installed.split(".")[0]).toBe((major as RegExpExecArray)[1]);
    });
});
