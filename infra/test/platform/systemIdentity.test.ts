/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The reserved system identity is one constant on each side. The CDK constant
 * (infra/common/systemIdentity.ts) must equal the backend one (backend/backend/common/constants.py
 * SYSTEM_USER_ID): the auth defaults seed a user-role row under it, and an upgraded deployment's
 * internal cross-calls resolve their roles from that row. The seeding code imports the constant and
 * does not repeat the literal.
 */

import * as fs from "fs";
import * as path from "path";
import { SYSTEM_USER_ID } from "../../common/systemIdentity";

const INFRA_ROOT = path.resolve(__dirname, "..", "..");
const BACKEND_CONSTANTS = path.resolve(
    INFRA_ROOT,
    "..",
    "backend",
    "backend",
    "common",
    "constants.py"
);
const SEEDING_FILES = [
    "lib/nestedStacks/auth/authBuilder-nestedStack.ts",
    "lib/nestedStacks/auth/constructs/dynamodb-authdefaults-admin-construct.ts",
    "lib/nestedStacks/auth/constructs/dynamodb-authdefaults-ro-construct.ts",
    "lib/nestedStacks/apiLambda/constructs/dynamodb-complianceschema-defaults-construct.ts",
    "lib/nestedStacks/apiLambda/constructs/dynamodb-metadataschema-defaults-construct.ts",
    "lib/nestedStacks/addon/miris/constructs/dynamodb-metadataschema-miris-construct.ts",
];

describe("reserved system identity", () => {
    it("is the same value as the backend constant", () => {
        const source = fs.readFileSync(BACKEND_CONSTANTS, "utf8");
        const match = source.match(/^SYSTEM_USER_ID\s*=\s*"([^"]+)"/m);
        expect(match).not.toBeNull();
        expect(match?.[1]).toBe(SYSTEM_USER_ID);
    });

    it.each(SEEDING_FILES)("%s imports the constant instead of repeating the literal", (file) => {
        const source = fs.readFileSync(path.join(INFRA_ROOT, file), "utf8");
        expect(source).toContain("SYSTEM_USER_ID");
        expect(source).not.toMatch(/["']SYSTEM_USER["']/);
    });

    it("keeps the seeded value an upgraded deployment already holds", () => {
        // The seeded user-role row of an existing deployment is keyed on this exact string; changing it
        // would orphan that row and fail every internal cross-call after an upgrade.
        expect(SYSTEM_USER_ID).toBe("SYSTEM_USER");
    });
});
