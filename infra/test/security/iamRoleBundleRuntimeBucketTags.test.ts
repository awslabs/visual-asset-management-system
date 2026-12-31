/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The run-time bucket access tags of pre-created roles, in the IAM role bundle (#1735).
 *
 * With app.iamRoleConfig.useCustomVamsStackRoles, VAMS creates no role and AWS CDK's tags never reach one, so the
 * bundle lists the tags each pre-created role must carry and `vams-iam-roles` sets them. A bucket registered at run
 * time admits the deployment's roles only through the bucket and key policy that `common/bucketAccessPolicy.py`
 * generates: `aws:PrincipalTag/<STACK_TAG>` equal to the core stack's name and `aws:PrincipalTag/<READ_TAG>` or
 * `<WRITE_TAG>` equal to "true". The tag keys below are read from that module, so a key that stops matching on
 * either side fails here. With app.assetBuckets.runtimeRegistration on, for the commercial, AWS GovCloud (US) and
 * AWS European Sovereign Cloud templates:
 * - the roles that carry tags in the bundle are the roles AWS CDK tags in the same configuration without
 *   pre-created roles, by construct path, with the same stack, read and write tags (some write, not all);
 * - each carries the stack tag = the core stack's name and the read tag, a writer also the write tag, and no
 *   other tag; the stack name is the one the bucket service and the validation function put in the generated
 *   policy (`RUNTIME_BUCKET_ACCESS_POLICY_CONTEXT`), which also says the roles are pre-created and sets no role
 *   name prefix;
 * - pins: the asset create function writes, the download function reads, the validation function writes, the
 *   validation canary role and the rules reconcile role carry no tag;
 * - both steps (discovery and mapped) carry the same tags; the bundle stays complete;
 * - `vams-iam-roles plan` on each step's files exits 0 and puts the same tags on the same roles of its plan;
 * - both steps name the validation role as the role the canary trusts (`trustedRoles`), and the discovery plan writes
 *   the validation role's planned ARN into the canary's trust, so it passes the trust guard.
 * With other Regions (commercial), the cross-Region forwarding role is in both steps' bundles and plans (service
 * principal trust). With the switch off no role in the bundle carries tags.
 *
 * The plan of a reduced real synth of the same setting is pinned as the tool's golden cell
 * `commercial-runtime-buckets`, and backend/tests/common/test_bucketAccessPolicyPrecreatedGolden.py checks that the
 * generated policy admits exactly the roles its plan tags.
 */

import * as cxapi from "aws-cdk-lib/cx-api";
import { spawnSync } from "child_process";
import * as crypto from "crypto";
import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import { STACK_CORE_DESCRIPTION } from "../../config/config";
import { IamRoleBundle } from "../../lib/helper/iamRoleBundle";
import {
    Resource,
    SynthResult,
    TemplateName,
    lambdaByHandler,
    synthTemplate,
    writeIamRolesToolInput,
} from "../support/templateSynth";

const TOOL_DIR = path.join(__dirname, "..", "..", "..", "tools", "VamsIamRoles");
const ACCESS_POLICY_SOURCE = path.join(
    __dirname,
    "..",
    "..",
    "..",
    "backend",
    "backend",
    "common",
    "bucketAccessPolicy.py"
);
// The CDK CLI turns path metadata on; `vams-iam-roles` finds each construct reference's resource by it.
const CLI_CONTEXT = { [cxapi.PATH_METADATA_ENABLE_CONTEXT]: true };

/** A Python 3.12 or later for the tool (as iamRoleBundleSynth.test.ts finds it); undefined when there is none. */
function toolPython(): string | undefined {
    for (const candidate of [
        process.env.VAMS_IAM_ROLES_PYTHON,
        "python3.13",
        "python3.12",
        "python3",
    ]) {
        if (!candidate) continue;
        const probe = spawnSync(
            candidate,
            ["-c", "import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)"],
            { encoding: "utf8" }
        );
        if (probe.status === 0) return candidate;
    }
    return undefined;
}
const PYTHON = toolPython();
if (!PYTHON && process.env.CI) {
    throw new Error("No Python 3.12 or later found for vams-iam-roles; set VAMS_IAM_ROLES_PYTHON");
}
const testWithPython = PYTHON ? test : test.skip;

/** `vams-iam-roles plan` on a synth's files: exit code, output and the plan. */
function planWithTool(
    s: SynthResult,
    mapped: boolean
): { status: number | null; output: string; plan?: any } {
    const directory = fs.mkdtempSync(path.join(os.tmpdir(), "vams-iam-roles-tags-"));
    try {
        const cdkOut = path.join(directory, "cdk.out");
        writeIamRolesToolInput(s, cdkOut);
        // The tool reads the VAMS version from a stack description and uses the bundle's tags only from a synth of
        // that version. The harness names its core stack for the test; bin/infra.ts gives it STACK_CORE_DESCRIPTION.
        // A commercial synth also has the API origin verification stack, which carries the version; the
        // restricted partitions (Application Load Balancer) have none, so the core stack gets bin/infra.ts's text.
        for (const stackKey of Object.keys(s.templates)) {
            const file = path.join(cdkOut, `${stackKey}.template.json`);
            const template = JSON.parse(fs.readFileSync(file, "utf8"));
            if (String(template.Description ?? "").startsWith("T1 synth assertion stack")) {
                template.Description = STACK_CORE_DESCRIPTION;
                fs.writeFileSync(file, JSON.stringify(template));
            }
        }
        const out = path.join(directory, "plan.json");
        const args = ["-m", "vams_iam_roles", "plan", cdkOut, "--out", out];
        if (mapped) args.push("--mapped-report");
        const run = spawnSync(PYTHON as string, args, {
            cwd: TOOL_DIR,
            encoding: "utf8",
            env: { ...process.env, PYTHONPATH: TOOL_DIR },
        });
        const plan = fs.existsSync(out) ? JSON.parse(fs.readFileSync(out, "utf8")) : undefined;
        return { status: run.status, output: `${run.stdout}${run.stderr}`, plan };
    } finally {
        fs.rmSync(directory, { recursive: true, force: true });
    }
}

/**
 * The tag keys and the value the generated access of a run-time bucket keys on, read from
 * `common/bucketAccessPolicy.py`: its `STACK_TAG`, `READ_TAG` and `WRITE_TAG` constants, and the "true" of the
 * access tag condition in `_principal_conditions`.
 */
function policyTagKeys(): { stack: string; read: string; write: string; value: string } {
    const source = fs.readFileSync(ACCESS_POLICY_SOURCE, "utf8");
    const constant = (name: string): string => {
        const found = new RegExp(`^${name} = "([^"]+)"$`, "m").exec(source);
        if (!found) throw new Error(`${name} not found in ${ACCESS_POLICY_SOURCE}`);
        return found[1];
    };
    const value = /f"aws:PrincipalTag\/\{tag\}": "([^"]+)"/.exec(source);
    if (!value)
        throw new Error(`the access tag condition value not found in ${ACCESS_POLICY_SOURCE}`);
    return {
        stack: constant("STACK_TAG"),
        read: constant("READ_TAG"),
        write: constant("WRITE_TAG"),
        value: value[1],
    };
}

jest.setTimeout(1_800_000);

const POLICY = policyTagKeys();
const READ = POLICY.read;
const WRITE = POLICY.write;
const STACK = POLICY.stack;
const TRUE = POLICY.value;

const VALIDATION = "handlers.buckets.bucketValidation.lambda_handler";
const BUCKET_SERVICE = "handlers.buckets.bucketService.lambda_handler";

const switchOn = (c: any) => {
    c.app.assetBuckets.runtimeRegistration = { enabled: true, regions: [], maxBuckets: 25 };
};

function precreated(
    name: TemplateName,
    on: boolean,
    generateReportOnly: boolean,
    precreatedRoles: Record<string, string>
): SynthResult {
    return synthTemplate(name, {
        mutate: (c) => {
            if (on) switchOn(c);
            c.app.iamRoleConfig = { ...(c.app.iamRoleConfig ?? {}), useCustomVamsStackRoles: true };
            c.iamRoleCustomizationJSON = { vamsStacks: { generateReportOnly, precreatedRoles } };
        },
        mutateKey: `runtimeBucketBundleTags-${name}-${on ? "on" : "off"}-${
            generateReportOnly ? "report" : "prevent"
        }`,
        context: CLI_CONTEXT,
    });
}

const precreatedName = (constructPath: string): string =>
    `pc-${crypto.createHash("sha256").update(constructPath).digest("hex").slice(0, 12)}`;

const taggedOf = (bundle: IamRoleBundle) => bundle.roles.filter((r) => r.tags !== undefined);

/** The generated access's deployment values a function carries, as parsed JSON (references left as text). */
function accessPolicyContext(fn: Resource): Record<string, unknown> {
    const value = fn.properties.Environment?.Variables?.RUNTIME_BUCKET_ACCESS_POLICY_CONTEXT;
    expect(value).toBeDefined();
    const parts: unknown[] = typeof value === "string" ? [value] : value["Fn::Join"][1];
    return JSON.parse(
        // A reference sits inside a JSON string of the joined text.
        parts.map((part) => (typeof part === "string" ? part : "@@ref@@")).join("")
    );
}

test("[control] the generated access keys on three distinct tags and the value true", () => {
    expect(new Set([STACK, READ, WRITE]).size).toBe(3);
    for (const key of [STACK, READ, WRITE]) expect(key).toMatch(/^vams:/);
    expect(TRUE).toBe("true");
});

describe.each(["commercial", "govcloud", "eusovereign"] as TemplateName[])(
    "switch on, pre-created roles (%s)",
    (name) => {
        let discovery: IamRoleBundle;
        let mapped: IamRoleBundle;
        let created: SynthResult;
        let discoverySynth: SynthResult;
        let mappedSynth: SynthResult;

        beforeAll(() => {
            discoverySynth = precreated(name, true, true, {});
            discovery = discoverySynth.iamRoleBundle!;
            const mapping: Record<string, string> = {};
            for (const role of discoverySynth.policyReport?.roles ?? []) {
                if (role.missing)
                    mapping[role.roleConstructPath] = precreatedName(role.roleConstructPath);
            }
            mappedSynth = precreated(name, true, false, mapping);
            mapped = mappedSynth.iamRoleBundle!;
            // The same configuration with roles AWS CDK creates, with path metadata so each role's construct path
            // can be compared with the bundle's.
            created = synthTemplate(name, {
                mutate: switchOn,
                mutateKey: `runtimeBucketAccessTags-${name}-paths`,
                context: CLI_CONTEXT,
            });
        });

        test("[control] both steps write a complete bundle with many roles", () => {
            for (const bundle of [discovery, mapped]) {
                expect([bundle.status, bundle.partialReasons]).toEqual(["complete", []]);
                expect(bundle.roles.length).toBeGreaterThan(100);
            }
        });

        test("the tagged roles are the roles AWS CDK tags without pre-created roles, with the same tags", () => {
            // Each role AWS CDK gives the read tag, by its construct path, with its stack, read and write tags.
            const cdkTagged: Record<string, Record<string, string>> = {};
            for (const r of created.ofType("AWS::IAM::Role")) {
                const tags: Record<string, string> = Object.fromEntries(
                    ((r.properties.Tags ?? []) as any[]).map((t) => [
                        t.Key,
                        SynthResult.flatten(t.Value),
                    ])
                );
                if (tags[READ] !== TRUE) continue;
                const cdkPath = String(r.raw.Metadata?.["aws:cdk:path"] ?? "");
                expect([r.logicalId, cdkPath]).toEqual([r.logicalId, expect.stringMatching(/\//)]);
                cdkTagged[cdkPath.replace(/\/Resource$/, "")] = Object.fromEntries(
                    [STACK, READ, WRITE].filter((k) => k in tags).map((k) => [k, tags[k]])
                );
            }
            const cdkRead = Object.keys(cdkTagged).length;
            const cdkWrite = Object.values(cdkTagged).filter((t) => t[WRITE] === TRUE).length;
            // [control] The restricted partitions' templates turn fewer pipelines on; some roles only read.
            expect(cdkRead).toBeGreaterThan(name === "commercial" ? 40 : 20);
            expect(cdkWrite).toBeGreaterThan(0);
            expect(cdkWrite).toBeLessThan(cdkRead);
            for (const bundle of [discovery, mapped]) {
                expect(Object.fromEntries(taggedOf(bundle).map((r) => [r.path, r.tags]))).toEqual(
                    cdkTagged
                );
            }
        });

        test("each tagged role carries the core stack's name and the read tag, and no other tag", () => {
            for (const bundle of [discovery, mapped]) {
                for (const role of taggedOf(bundle)) {
                    const keys = Object.keys(role.tags!).sort();
                    expect([role.path, keys]).toEqual([
                        role.path,
                        role.tags![WRITE] ? [STACK, READ, WRITE].sort() : [STACK, READ].sort(),
                    ]);
                    expect([role.path, role.tags![STACK], role.tags![READ]]).toEqual([
                        role.path,
                        role.path.split("/")[0],
                        TRUE,
                    ]);
                    if (role.tags![WRITE] !== undefined) {
                        expect([role.path, role.tags![WRITE]]).toEqual([role.path, TRUE]);
                    }
                    expect(role.status).not.toBe("service-linked");
                }
            }
        });

        test("the tags name the stack the registration functions put in the generated policy", () => {
            const stacks = new Set(taggedOf(discovery).map((r) => r.tags![STACK]));
            expect(stacks.size).toBe(1);
            for (const handler of [VALIDATION, BUCKET_SERVICE]) {
                const context = accessPolicyContext(lambdaByHandler(discoverySynth, handler));
                expect([handler, context.stackName]).toEqual([handler, [...stacks][0]]);
                // Pre-created roles: no role name condition (the owner chooses the names).
                expect([context.precreatedRoles, context.roleNamePrefix]).toEqual([true, ""]);
            }
        });

        test("pins: create writes, download reads, validation writes, the canary and the rules reconcile carry no tag", () => {
            const byPath = (re: RegExp) => {
                const found = discovery.roles.filter((r) => re.test(r.path));
                expect([re.source, found.length]).toEqual([re.source, 1]);
                return found[0];
            };
            expect(byPath(/\/createAsset\/ServiceRole$/).tags?.[WRITE]).toBe(TRUE);
            const download = byPath(/\/downloadAsset\/ServiceRole$/);
            expect([download.tags?.[READ], download.tags?.[WRITE]]).toEqual([TRUE, undefined]);
            expect(byPath(/\/bucketValidation\/ServiceRole$/).tags?.[WRITE]).toBe(TRUE);
            expect(byPath(/\/bucketValidationCanaryRole$/).tags).toBeUndefined();
            // Its one Amazon S3 read is granted by the bucket policy statement that names its role.
            expect(byPath(/\/runtimeBucketRules\/ServiceRole$/).tags).toBeUndefined();
        });

        /** The tool's plan of one step: it exits 0 and puts the bundle's tags on the same roles. */
        const expectPlanCarriesTheTags = (
            synth: SynthResult,
            bundle: IamRoleBundle,
            isMapped: boolean
        ) => {
            const run = planWithTool(synth, isMapped);
            expect([run.status, run.status === 0 ? "" : run.output.slice(0, 3000)]).toEqual([
                0,
                "",
            ]);
            const planTags = Object.fromEntries(
                (run.plan.roles as any[]).filter((r) => r.tags).map((r) => [r.path, r.tags])
            );
            const bundleTags = Object.fromEntries(taggedOf(bundle).map((r) => [r.path, r.tags]));
            expect(planTags).toEqual(bundleTags);
        };

        testWithPython(
            "the tool's plan of the mapped step puts the bundle's tags on the same roles",
            () => {
                expectPlanCarriesTheTags(mappedSynth, mapped, true);
            }
        );

        testWithPython(
            "the tool's plan of the discovery step puts the bundle's tags on the same roles",
            () => {
                expectPlanCarriesTheTags(discoverySynth, discovery, false);
            }
        );

        test("both steps name the validation role as the role the canary trusts", () => {
            for (const bundle of [discovery, mapped]) {
                const entries = (bundle.trustedRoles ?? []).filter((t) =>
                    /\/bucketValidationCanaryRole$/.test(t.trustingRolePath)
                );
                expect(entries.map((t) => t.trustedRolePath.replace(/.*\//, ""))).toEqual([
                    "ServiceRole",
                ]);
                expect(entries[0].trustedRolePath).toMatch(/\/bucketValidation\/ServiceRole$/);
                expect(entries[0].mappedName).toBe(
                    bundle === mapped ? precreatedName(entries[0].trustedRolePath) : null
                );
            }
        });

        testWithPython(
            "the discovery plan's canary trust is the validation role's planned ARN, exactly",
            () => {
                const run = planWithTool(discoverySynth, false);
                expect([run.status, run.status === 0 ? "" : run.output.slice(0, 3000)]).toEqual([
                    0,
                    "",
                ]);
                const roles = run.plan.roles as any[];
                const canary = roles.find((r) => /\/bucketValidationCanaryRole$/.test(r.path));
                const validation = roles.find((r) =>
                    /\/bucketValidation\/ServiceRole$/.test(r.path)
                );
                const statements = canary.trust.Statement as any[];
                expect(statements.map((st) => st.Principal)).toEqual([
                    {
                        AWS: `arn:${run.plan.generatedFrom.partition}:iam::${run.plan.generatedFrom.account}:role/${validation.name}`,
                    },
                ]);
            }
        );

        test("both steps carry the same tags", () => {
            const tagsByPath = (bundle: IamRoleBundle) =>
                Object.fromEntries(taggedOf(bundle).map((r) => [r.path, r.tags]));
            expect(tagsByPath(mapped)).toEqual(tagsByPath(discovery));
        });
    }
);

describe("switch on with other Regions, pre-created roles", () => {
    // The cross-Region stack's forwarding role (Amazon S3 events of another Region to the deployment Region's bus) is
    // a role of the report like any other: listed in both steps, and planned with its service principal trust.
    const FORWARD = /\/RuntimeBucketEventsForwardRole$/;
    let discoverySynth: SynthResult;
    let mappedSynth: SynthResult;

    const withRegions = (generateReportOnly: boolean, precreatedRoles: Record<string, string>) =>
        synthTemplate("commercial", {
            mutate: (c) => {
                c.app.assetBuckets.runtimeRegistration = {
                    enabled: true,
                    regions: ["us-west-2"],
                    maxBuckets: 25,
                };
                c.app.iamRoleConfig = {
                    ...(c.app.iamRoleConfig ?? {}),
                    useCustomVamsStackRoles: true,
                };
                c.iamRoleCustomizationJSON = {
                    vamsStacks: { generateReportOnly, precreatedRoles },
                };
            },
            mutateKey: `runtimeBucketBundleTags-regions-${
                generateReportOnly ? "report" : "prevent"
            }`,
            context: CLI_CONTEXT,
        });

    beforeAll(() => {
        discoverySynth = withRegions(true, {});
        const mapping: Record<string, string> = {};
        for (const role of discoverySynth.policyReport?.roles ?? []) {
            if (role.missing)
                mapping[role.roleConstructPath] = precreatedName(role.roleConstructPath);
        }
        mappedSynth = withRegions(false, mapping);
    });

    test("both steps list the forwarding role in a complete bundle", () => {
        for (const synth of [discoverySynth, mappedSynth]) {
            const bundle = synth.iamRoleBundle!;
            expect([bundle.status, bundle.partialReasons]).toEqual(["complete", []]);
            const forward = bundle.roles.filter((r) => FORWARD.test(r.path));
            expect(forward.map((r) => r.status)).toEqual([
                synth === discoverySynth ? "to-create" : "mapped",
            ]);
            // It reaches no asset bucket, so it carries no access tag.
            expect(forward[0].tags).toBeUndefined();
        }
    });

    testWithPython("the tool plans the forwarding role in both steps", () => {
        for (const [synth, isMapped] of [
            [discoverySynth, false],
            [mappedSynth, true],
        ] as Array<[SynthResult, boolean]>) {
            const run = planWithTool(synth, isMapped);
            expect([run.status, run.status === 0 ? "" : run.output.slice(0, 3000)]).toEqual([
                0,
                "",
            ]);
            const forward = (run.plan.roles as any[]).filter((r) => FORWARD.test(r.path));
            expect(forward.length).toBe(1);
            expect((forward[0].trust.Statement as any[]).map((st) => st.Principal.Service)).toEqual(
                ["events.amazonaws.com"]
            );
        }
    });
});

describe("switch off, pre-created roles", () => {
    test("no role in the bundle carries tags", () => {
        const bundle = precreated("commercial", false, true, {}).iamRoleBundle!;
        // [control] the bundle lists the roles.
        expect(bundle.roles.length).toBeGreaterThan(100);
        expect(taggedOf(bundle).map((r) => r.path)).toEqual([]);
    });
});
