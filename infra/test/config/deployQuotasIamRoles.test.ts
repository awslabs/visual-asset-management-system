/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * `npm run check.quotas` compares the account's IAM role headroom with the roles a fresh stack needs.
 */

import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import {
    checkIamRoleHeadroom,
    countSynthesizedRoles,
    ESTIMATED_ROLES_PER_STACK,
    ExecFn,
} from "../../scripts/assertDeployQuotas";

const REGION = "us-east-1";
const CONFIG = { name: "vams", app: { baseStackName: "demo" } };

function fakeExec(opts: {
    roles?: number;
    quota?: number;
    summaryFails?: boolean;
    stack?: boolean;
}) {
    const calls: string[][] = [];
    const exec: ExecFn = (_file, args) => {
        calls.push(args);
        if (args[0] === "iam") {
            if (opts.summaryFails) throw new Error("AccessDenied");
            return JSON.stringify({ Roles: opts.roles, RolesQuota: opts.quota });
        }
        if (args[0] === "cloudformation") {
            if (opts.stack) return "{}";
            throw Object.assign(new Error("x"), { stderr: "Stack does not exist" });
        }
        throw new Error("unexpected call");
    };
    return { exec, calls };
}

describe("checkIamRoleHeadroom", () => {
    it("fails early when a current synth shows a fresh stack does not fit", () => {
        const { exec } = fakeExec({ roles: 1383, quota: 1500 });
        const r = checkIamRoleHeadroom(CONFIG, REGION, exec, {}, 150);
        expect(r.status).toBe("FAIL");
        expect(r.message).toContain("1383 of 1500");
    });

    it("warns, and does not fail, when only the estimate does not fit", () => {
        const { exec } = fakeExec({ roles: 1383, quota: 1500 });
        const r = checkIamRoleHeadroom(CONFIG, REGION, exec, {});
        expect(r.status).toBe("WARN");
        expect(r.message).toContain("1383 of 1500");
        expect(r.message).toContain("estimated");
    });

    it("warns with custom stack roles even when the synth count does not fit", () => {
        const custom = {
            ...CONFIG,
            app: { ...CONFIG.app, iamRoleConfig: { useCustomVamsStackRoles: true } },
        };
        const { exec } = fakeExec({ roles: 950, quota: 1000 });
        expect(checkIamRoleHeadroom(custom, REGION, exec, {}).status).toBe("WARN");
        expect(checkIamRoleHeadroom(custom, REGION, exec, {}, 150).status).toBe("WARN");
    });

    it("passes when there is room", () => {
        const { exec } = fakeExec({ roles: 100, quota: 1000 });
        expect(checkIamRoleHeadroom(CONFIG, REGION, exec, {}).status).toBe("OK");
    });

    it("uses the synthesized count when given", () => {
        const { exec } = fakeExec({ roles: 900, quota: 1000 });
        expect(checkIamRoleHeadroom(CONFIG, REGION, exec, {}, 90).status).toBe("OK");
        expect(checkIamRoleHeadroom(CONFIG, REGION, exec, {}, 101).status).toBe("FAIL");
        expect(checkIamRoleHeadroom(CONFIG, REGION, exec, {}).status).toBe("WARN");
    });

    it("does not fail an update of an existing stack", () => {
        const { exec } = fakeExec({ roles: 990, quota: 1000, stack: true });
        expect(checkIamRoleHeadroom(CONFIG, REGION, exec, {}).status).toBe("OK");
    });

    it("warns, and does not fail, when the summary cannot be read", () => {
        const { exec } = fakeExec({ summaryFails: true });
        expect(checkIamRoleHeadroom(CONFIG, REGION, exec, {}).status).toBe("WARN");
    });

    it("warns when the summary lacks the values", () => {
        const { exec } = fakeExec({});
        expect(checkIamRoleHeadroom(CONFIG, REGION, exec, {}).status).toBe("WARN");
    });

    it("estimate is positive", () => {
        expect(ESTIMATED_ROLES_PER_STACK).toBeGreaterThan(0);
    });
});

describe("countSynthesizedRoles", () => {
    const write = (dir: string, name: string, types: string[]) =>
        fs.writeFileSync(
            path.join(dir, name),
            JSON.stringify({
                Resources: Object.fromEntries(types.map((t, i) => [`r${i}`, { Type: t }])),
            }),
        );

    it("counts roles in the stack and nested templates", () => {
        const dir = fs.mkdtempSync(path.join(os.tmpdir(), "cdkout-"));
        write(dir, "a.template.json", ["AWS::IAM::Role", "AWS::S3::Bucket"]);
        write(dir, "a.nested.template.json", ["AWS::IAM::Role", "AWS::IAM::Role"]);
        expect(countSynthesizedRoles(dir, 0)).toBe(3);
    });

    it("ignores a synth older than the configuration", () => {
        const dir = fs.mkdtempSync(path.join(os.tmpdir(), "cdkout-"));
        write(dir, "a.template.json", ["AWS::IAM::Role"]);
        expect(countSynthesizedRoles(dir, Date.now() + 100000)).toBeUndefined();
    });

    it("ignores a synth that does not hold this configuration's core stack", () => {
        const dir = fs.mkdtempSync(path.join(os.tmpdir(), "cdkout-"));
        write(dir, "other-core-x-us-east-1.template.json", ["AWS::IAM::Role"]);
        expect(countSynthesizedRoles(dir, 0, "vams-core-demo-us-east-1")).toBeUndefined();
        write(dir, "vams-core-demo-us-east-1.template.json", ["AWS::IAM::Role"]);
        expect(countSynthesizedRoles(dir, 0, "vams-core-demo-us-east-1")).toBe(2);
    });

    it("returns undefined for a missing directory", () => {
        expect(countSynthesizedRoles("/nonexistent-dir-x", 0)).toBeUndefined();
    });
});
