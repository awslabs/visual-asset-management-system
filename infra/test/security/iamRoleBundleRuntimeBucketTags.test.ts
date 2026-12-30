/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The run-time bucket access tags of pre-created roles, in the IAM role bundle (#1735).
 *
 * With app.iamRoleConfig.useCustomVamsStackRoles, VAMS creates no role and AWS CDK's tags never reach one, so the
 * bundle lists the tags each pre-created role must carry and `vams-iam-roles` sets them. With
 * app.assetBuckets.runtimeRegistration on:
 * - the roles that carry tags in the bundle are the roles AWS CDK tags in the same configuration without
 *   pre-created roles: the same number with the read tag and the same number with the write tag;
 * - each carries `vams:stackname` = the core stack's name and the read tag, a writer also the write tag, and no
 *   other tag;
 * - pins: the asset create function writes, the download function reads, the validation function writes, the
 *   validation canary role carries no tag;
 * - both steps (discovery and mapped) carry the same tags; the bundle stays complete.
 * - `vams-iam-roles plan` on each step's files exits 0 and puts the same tags on the same roles of its plan;
 * - both steps name the validation role as the role the canary trusts (`trustedRoles`), and the discovery plan writes
 *   the validation role's planned ARN into the canary's trust, so it passes the trust guard;
 * - with other Regions, the cross-Region forwarding role is in both steps' bundles and plans (service principal trust).
 * With the switch off no role in the bundle carries tags.
 */

import * as cxapi from "aws-cdk-lib/cx-api";
import { spawnSync } from "child_process";
import * as crypto from "crypto";
import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import { IamRoleBundle } from "../../lib/helper/iamRoleBundle";
import { runtimeBucketContributionTagKeys } from "../../common/addonRuntimeBucketAccess";
import { SynthResult, synthTemplate, writeIamRolesToolInput } from "../support/templateSynth";

const TOOL_DIR = path.join(__dirname, "..", "..", "..", "tools", "VamsIamRoles");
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

jest.setTimeout(1_800_000);

const READ = "vams:assetBucketsRead";
const WRITE = "vams:assetBucketsWrite";
const STACK = "vams:stackname";

const switchOn = (c: any) => {
    c.app.assetBuckets.runtimeRegistration = { enabled: true, regions: [], maxBuckets: 25 };
};

function precreated(
    on: boolean,
    generateReportOnly: boolean,
    precreatedRoles: Record<string, string>
): SynthResult {
    return synthTemplate("commercial", {
        mutate: (c) => {
            if (on) switchOn(c);
            c.app.iamRoleConfig = { ...(c.app.iamRoleConfig ?? {}), useCustomVamsStackRoles: true };
            c.iamRoleCustomizationJSON = { vamsStacks: { generateReportOnly, precreatedRoles } };
        },
        mutateKey: `runtimeBucketBundleTags-${on ? "on" : "off"}-${
            generateReportOnly ? "report" : "prevent"
        }`,
        context: CLI_CONTEXT,
    });
}

const precreatedName = (constructPath: string): string =>
    `pc-${crypto.createHash("sha256").update(constructPath).digest("hex").slice(0, 12)}`;

const taggedOf = (bundle: IamRoleBundle) => bundle.roles.filter((r) => r.tags !== undefined);

describe("switch on, pre-created roles", () => {
    let discovery: IamRoleBundle;
    let mapped: IamRoleBundle;
    let created: SynthResult;
    let discoverySynth: SynthResult;
    let mappedSynth: SynthResult;

    beforeAll(() => {
        discoverySynth = precreated(true, true, {});
        discovery = discoverySynth.iamRoleBundle!;
        const mapping: Record<string, string> = {};
        for (const role of discoverySynth.policyReport?.roles ?? []) {
            if (role.missing)
                mapping[role.roleConstructPath] = precreatedName(role.roleConstructPath);
        }
        mappedSynth = precreated(true, false, mapping);
        mapped = mappedSynth.iamRoleBundle!;
        // The same configuration with roles AWS CDK creates (the safety-net test's cell, shared by the cache).
        created = synthTemplate("commercial", {
            mutate: switchOn,
            mutateKey: "runtimeBucketAccessTags-commercial",
        });
    });

    test("[control] both steps write a complete bundle with many roles", () => {
        for (const bundle of [discovery, mapped]) {
            expect([bundle.status, bundle.partialReasons]).toEqual(["complete", []]);
            expect(bundle.roles.length).toBeGreaterThan(100);
        }
    });

    test("the tagged roles are as many as AWS CDK tags without pre-created roles", () => {
        const cdkTags = created
            .ofType("AWS::IAM::Role")
            .map((r) =>
                Object.fromEntries(
                    ((r.properties.Tags ?? []) as any[]).map((t) => [t.Key, t.Value])
                )
            );
        const cdkRead = cdkTags.filter((t) => t[READ] === "true").length;
        const cdkWrite = cdkTags.filter((t) => t[WRITE] === "true").length;
        expect(cdkRead).toBeGreaterThan(40);
        for (const bundle of [discovery, mapped]) {
            const tagged = taggedOf(bundle);
            expect(tagged.filter((r) => r.tags![READ] === "true").length).toBe(cdkRead);
            expect(tagged.filter((r) => r.tags![WRITE] === "true").length).toBe(cdkWrite);
        }
    });

    test("each tagged role carries the core stack's name and the read tag, and no other tag", () => {
        for (const bundle of [discovery, mapped]) {
            for (const role of taggedOf(bundle)) {
                // An add-on's contribution tag (add-on lane, #3315) may come beside the core tags, never alone.
                const keys = Object.keys(role.tags!)
                    .filter((key) => !runtimeBucketContributionTagKeys().includes(key))
                    .sort();
                expect([role.path, keys]).toEqual([
                    role.path,
                    role.tags![WRITE] ? [STACK, READ, WRITE].sort() : [STACK, READ].sort(),
                ]);
                expect([role.path, role.tags![STACK], role.tags![READ]]).toEqual([
                    role.path,
                    role.path.split("/")[0],
                    "true",
                ]);
                expect(role.status).not.toBe("service-linked");
            }
        }
    });

    test("the catalog tiers are listed for the pre-created catalog roles, with the read tag and never the write tag", () => {
        for (const bundle of [discovery, mapped]) {
            const tiers = taggedOf(bundle)
                .filter((r) => r.tags!["vams:assetBucketsCatalog"] !== undefined)
                .map((r) => {
                    expect(r.tags![READ]).toBe("true");
                    expect(r.tags![WRITE]).toBeUndefined();
                    return r.tags!["vams:assetBucketsCatalog"];
                })
                .sort();
            expect(tiers).toEqual(["gate", "schema", "stage", "write", "write"]);
        }
    });

    test("pins: create writes, download reads, validation writes, the canary and the rules reconcile carry no tag", () => {
        const byPath = (re: RegExp) => {
            const found = discovery.roles.filter((r) => re.test(r.path));
            expect([re.source, found.length]).toEqual([re.source, 1]);
            return found[0];
        };
        expect(byPath(/\/createAsset\/ServiceRole$/).tags?.[WRITE]).toBe("true");
        const download = byPath(/\/downloadAsset\/ServiceRole$/);
        expect([download.tags?.[READ], download.tags?.[WRITE]]).toEqual(["true", undefined]);
        expect(byPath(/\/bucketValidation\/ServiceRole$/).tags?.[WRITE]).toBe("true");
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
        expect([run.status, run.status === 0 ? "" : run.output.slice(0, 3000)]).toEqual([0, ""]);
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
            const validation = roles.find((r) => /\/bucketValidation\/ServiceRole$/.test(r.path));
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
});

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
        const bundle = precreated(false, true, {}).iamRoleBundle!;
        // [control] the bundle lists the roles.
        expect(bundle.roles.length).toBeGreaterThan(100);
        expect(taggedOf(bundle).map((r) => r.path)).toEqual([]);
    });
});
