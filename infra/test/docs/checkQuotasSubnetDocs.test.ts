/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The imported-subnet check of `npm run check.quotas` no longer needs `useForAllLambdas` or a fixed 100
 * free addresses (#2581). Every place that describes it says so.
 */

import * as fs from "fs";
import * as path from "path";

const root = path.join(__dirname, "../../..");
const read = (p: string) => fs.readFileSync(path.join(root, p), "utf8");

describe("check.quotas imported-subnet documentation", () => {
    it("the CDK steering mirror does not tie the check to useForAllLambdas", () => {
        const line = read(".kiro/steering/CDK_DEVELOPMENT_WORKFLOW.md")
            .split("\n")
            .find((l) => l.includes("npm run check.quotas"));
        expect(line).toBeDefined();
        expect(line).not.toContain("importing a VPC and `useForAllLambdas` on");
        expect(line).toContain("with or without `useForAllLambdas`");
    });

    it("the changelog and revisions say the message names the subnets and explains the pairs", () => {
        for (const p of [
            "CHANGELOG.md",
            "documentation/docusaurus-site/docs/additional/revisions.md",
        ]) {
            const text = read(p);
            expect(text).toContain("names the subnets that are too small and explains the subnet");
            expect(text).not.toContain("its message names the subnet and security group pairs");
        }
    });

    it("no document states the old fixed floor of 100 free addresses", () => {
        for (const p of [
            "documentation/docusaurus-site/docs/architecture/networking.md",
            "documentation/docusaurus-site/docs/deployment/deploy-the-solution.md",
            "documentation/docusaurus-site/docs/deployment/configuration-reference.md",
            "infra/CLAUDE.md",
            ".kiro/steering/CDK_DEVELOPMENT_WORKFLOW.md",
        ]) {
            expect(read(p)).not.toMatch(/at least 100 (free )?address|requires 100 free/);
        }
    });
});
