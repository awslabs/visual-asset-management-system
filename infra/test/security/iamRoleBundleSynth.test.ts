/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * #2623, #2624: `vams-iam-role-bundle.json` from the whole app, the way an operator runs the two steps
 * of the pre-created roles workflow (precreatedVamsStackRolesSynth.test.ts): discovery with nothing
 * mapped, then mapped with every role of the report named.
 *
 * - The bundle exists only with `useCustomVamsStackRoles`; the report file CDK writes is unchanged.
 * - Partition comes from the synthesized ARNs in all three shipped templates.
 * - The roles passed to other services are named in discovery and in mapped mode.
 * - No token text, no `[object Object]`, and no `*` the report did not have.
 * - Every pseudo parameter token the report prints is a form `vams-iam-roles` resolves.
 * - `vams-iam-roles plan` exits 0 on the discovery and the mapped synth of each cell; a cell's `planGaps` names the
 *   roles whose statements it cannot plan yet, which are left out of that run (Python 3.12 or later; on CI a missing
 *   interpreter fails the file).
 * - The same input gives the same bytes.
 * - Writing the bundle changes no template: discovery and mapped templates equal a synth of the same
 *   configuration with the capture skipped.
 */

import * as cxapi from "aws-cdk-lib/cx-api";
import { spawnSync } from "child_process";
import * as crypto from "crypto";
import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import * as iamRoleBundle from "../../lib/helper/iamRoleBundle";
import { IamRoleBundle } from "../../lib/helper/iamRoleBundle";
import {
    SynthResult,
    TemplateName,
    comparableSynth,
    synthTemplate,
    writeIamRolesToolInput,
} from "../support/templateSynth";

const TOOL_DIR = path.join(__dirname, "..", "..", "..", "tools", "VamsIamRoles");

// The CDK CLI turns path metadata on; `vams-iam-roles` finds each construct reference's resource by it.
const CLI_CONTEXT = { [cxapi.PATH_METADATA_ENABLE_CONTEXT]: true };

/**
 * A Python the tool runs on (3.12 or later): `VAMS_IAM_ROLES_PYTHON`, else the first of python3.13, python3.12 and
 * python3 that is new enough. The tool needs nothing outside the standard library for `plan`.
 */
function toolPython(): string | undefined {
    const candidates = [process.env.VAMS_IAM_ROLES_PYTHON, "python3.13", "python3.12", "python3"];
    for (const candidate of candidates) {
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
    // On a CI runner the plan check must run; a missing interpreter is a failure, not a skip.
    throw new Error("No Python 3.12 or later found for vams-iam-roles; set VAMS_IAM_ROLES_PYTHON");
}
const testWithPython = PYTHON ? test : test.skip;

/**
 * `vams-iam-roles plan` on the files a synth writes, as an operator runs it on `cdk.out`; exit code and stderr.
 * `withoutStatementsOf` empties the policy statements (not the trust) of the report roles whose path it matches.
 */
function planWithTool(
    s: SynthResult,
    mapped: boolean,
    withoutStatementsOf: RegExp[] = []
): { status: number | null; stderr: string } {
    const directory = fs.mkdtempSync(path.join(os.tmpdir(), "vams-iam-roles-plan-"));
    try {
        const cdkOut = path.join(directory, "cdk.out");
        writeIamRolesToolInput(s, cdkOut);
        if (withoutStatementsOf.length > 0) {
            const report = {
                ...s.policyReport!,
                roles: s.policyReport!.roles.map((role) =>
                    withoutStatementsOf.some((gap) => gap.test(role.roleConstructPath))
                        ? { ...role, identityPolicyStatements: [], managedPolicyStatements: [] }
                        : role
                ),
            };
            fs.writeFileSync(path.join(cdkOut, "iam-policy-report.json"), JSON.stringify(report));
        }
        const args = [
            "-m",
            "vams_iam_roles",
            "plan",
            cdkOut,
            "--out",
            path.join(directory, "plan.json"),
        ];
        if (mapped) args.push("--mapped-report");
        const run = spawnSync(PYTHON as string, args, {
            cwd: TOOL_DIR,
            encoding: "utf8",
            env: { ...process.env, PYTHONPATH: TOOL_DIR },
        });
        return { status: run.status, stderr: run.stderr };
    } finally {
        fs.rmSync(directory, { recursive: true, force: true });
    }
}

// Up to eight full-app synths.
jest.setTimeout(1_800_000);

/** Every pipeline the template has a switch for, on; Splat Toolbox builds in CodeBuild (no local Dockerfile). */
function everyPipeline(c: any): void {
    c.app.useGlobalVpc.enabled = true;
    for (const value of Object.values(c.app.pipelines ?? {}) as any[]) {
        if (value && typeof value === "object" && "enabled" in value) value.enabled = true;
    }
    if (c.app.pipelines.useSplatToolbox) c.app.pipelines.useSplatToolbox.useCodeBuild = true;
    if (c.app.pipelines.usePointCloudLabeling)
        c.app.pipelines.usePointCloudLabeling.useCodeBuild = true;
}

interface Cell {
    name: string;
    template: TemplateName;
    partition: string;
    mutate?: (c: any) => void;
    /**
     * The roles whose policy statements hold a reference `vams-iam-roles plan` has no rule for yet (it exits 3 on
     * them). Every role `plan` names must match one of these and each must still be named, so a new gap or a closed
     * one fails the test; with these roles' statements removed, `plan` must then exit 0 on both synths (their trust
     * documents and every other role are still checked).
     */
    planGaps?: RegExp[];
}

const CELLS: Cell[] = [
    { name: "commercial", template: "commercial", partition: "aws" },
    { name: "govcloud", template: "govcloud", partition: "aws-us-gov" },
    { name: "eusovereign", template: "eusovereign", partition: "aws-eusc" },
    {
        name: "commercial-vpc",
        template: "commercial",
        partition: "aws",
        mutate: (c) => {
            c.app.useGlobalVpc.enabled = true;
            c.app.useGlobalVpc.useForAllLambdas = true;
        },
    },
    {
        name: "commercial-every-pipeline",
        template: "commercial",
        partition: "aws",
        mutate: everyPipeline,
        planGaps: [
            // AWS::BedrockAgentCore::Runtime AgentRuntimeArn
            /\/CadStepAgentPipeline\/invokeAgentRuntime\/ServiceRole$/,
            // AWS::EFS::FileSystem Arn and Ref, AWS::EFS::AccessPoint Ref
            /\/IsaacLabTrainingConstruct\/BatchJobRole$/,
            /\/CosmosPredictPipeline\/CosmosContainerJobRole$/,
            /\/ImageTo3dPipeline\/ImageTo3dContainerJobRole$/,
            // a CDK token in an ecs:RunTask resource
            /\/ModelOps\/ModelOpsProcessing-StateMachine\/Role$/,
        ],
    },
];

/** RESOLVED_PSEUDO_TOKENS of tools/VamsIamRoles/vams_iam_roles/resolver.py: the pseudo parameter tokens the tool resolves. */
function toolResolvedPseudoTokens(): string[] {
    const source = fs.readFileSync(
        path.join(__dirname, "..", "..", "..", "tools/VamsIamRoles/vams_iam_roles/resolver.py"),
        "utf8"
    );
    const tuple = /^RESOLVED_PSEUDO_TOKENS = \(([^)]*)\)/m.exec(source);
    expect(tuple).not.toBeNull();
    return [...(tuple as RegExpExecArray)[1].matchAll(/"([A-Za-z]+)"/g)].map((m) => m[1]);
}

/** STACK_ID_READ_ACTION_RE of the same file: the CloudFormation actions the tool resolves `AWS::StackId` for. */
function toolStackIdReadActions(): RegExp {
    const source = fs.readFileSync(
        path.join(__dirname, "..", "..", "..", "tools/VamsIamRoles/vams_iam_roles/resolver.py"),
        "utf8"
    );
    const pattern = /^STACK_ID_READ_ACTION_RE = re\.compile\(r"([^"]+)"/m.exec(source);
    expect(pattern).not.toBeNull();
    return new RegExp(`^(?:${(pattern as RegExpExecArray)[1]})$`);
}

const precreatedName = (constructPath: string): string =>
    `pc-${crypto.createHash("sha256").update(constructPath).digest("hex").slice(0, 12)}`;

function synthCell(
    cell: Cell,
    generateReportOnly: boolean,
    precreatedRoles: Record<string, string>,
    keySuffix = ""
): SynthResult {
    return synthTemplate(cell.template, {
        mutate: (c) => {
            cell.mutate?.(c);
            c.app.iamRoleConfig = { ...(c.app.iamRoleConfig ?? {}), useCustomVamsStackRoles: true };
            c.iamRoleCustomizationJSON = { vamsStacks: { generateReportOnly, precreatedRoles } };
        },
        mutateKey: `${cell.name}::bundle::${generateReportOnly ? "report" : "prevent"}${keySuffix}`,
        context: CLI_CONTEXT,
        // The determinism check needs a second real synth, not the cached first one.
        sharedCache: keySuffix === "" ? undefined : false,
    });
}

describe.each(CELLS)("IAM role bundle, $name", (cell) => {
    let discovery: SynthResult;
    let mapped: SynthResult;
    const mapping: Record<string, string> = {};

    beforeAll(() => {
        discovery = synthCell(cell, true, {});
        for (const role of discovery.policyReport?.roles ?? []) {
            if (role.missing)
                mapping[role.roleConstructPath] = precreatedName(role.roleConstructPath);
        }
        mapped = synthCell(cell, false, mapping);
    });

    const bundleOf = (s: SynthResult): IamRoleBundle => s.iamRoleBundle!;

    test("both steps write a complete bundle for the synthesized partition", () => {
        for (const [synth, mode] of [
            [discovery, "discovery"],
            [mapped, "mapped"],
        ] as const) {
            const bundle = bundleOf(synth);
            expect(bundle).toBeDefined();
            expect(bundle.schemaVersion).toBe(1);
            expect(bundle.mode).toBe(mode);
            expect(bundle.status).toBe("complete");
            expect(bundle.partialReasons).toEqual([]);
            expect(bundle.partition).toBe(cell.partition);
            expect(bundle.reportFile).toBe("iam-policy-report.json");
            expect(bundle.cdkLibVersion).toMatch(/^\d+\.\d+\.\d+/);
        }
    });

    test("the bundle lists exactly the roles of the report", () => {
        for (const synth of [discovery, mapped]) {
            const fromReport = (synth.policyReport?.roles ?? [])
                .map((r) => r.roleConstructPath)
                .sort((a, b) => a.localeCompare(b));
            expect(bundleOf(synth).roles.map((r) => r.path)).toEqual(fromReport);
        }
        const discoveryRoles = bundleOf(discovery).roles;
        expect(discoveryRoles.filter((r) => r.status === "to-create").length).toBeGreaterThan(50);
        expect(discoveryRoles.filter((r) => r.status === "to-create" && r.mappedName)).toEqual([]);
        const mappedRoles = bundleOf(mapped).roles;
        expect(mappedRoles.filter((r) => r.status === "to-create")).toEqual([]);
        for (const role of mappedRoles.filter((r) => r.status === "mapped")) {
            expect(role.mappedName).toBe(mapping[role.path]);
        }
    });

    test("the roles passed to other services are named, in discovery and in mapped mode", () => {
        for (const synth of [discovery, mapped]) {
            const passed = bundleOf(synth).passedRoles;
            const byGrantee = (suffix: string) => passed.filter((p) => p.passedBy.endsWith(suffix));
            expect(byGrantee("pipelineService/ServiceRole").map((p) => p.passedRolePath)).toEqual([
                expect.stringMatching(/\/lambdaPipelineRole$/),
            ]);
            expect(byGrantee("workflowService/ServiceRole").map((p) => p.passedRolePath)).toEqual([
                expect.stringMatching(/\/VAMSWorkflowIAMRole$/),
            ]);
        }
        // Mapped: every passed role has a path and the name its path was mapped to.
        const passed = bundleOf(mapped).passedRoles;
        expect(passed.length).toBeGreaterThan(1);
        for (const p of passed) {
            expect(p.passedRolePath).not.toBeNull();
            expect(p.mappedName).toBe(mapping[p.passedRolePath!]);
        }
        // Discovery has no names yet.
        for (const p of bundleOf(discovery).passedRoles) {
            expect(p.mappedName).toBeNull();
        }
    });

    test("no token text, no [object Object], and the report has none either", () => {
        for (const synth of [discovery, mapped]) {
            const text = synth.iamRoleBundleText!;
            expect(text).not.toMatch(/\$\{Token\[/);
            expect(text).not.toContain("[object Object]");
            expect(JSON.stringify(synth.policyReport)).not.toContain("[object Object]");
        }
    });

    test("every pseudo parameter token in the report is a form vams-iam-roles resolves", () => {
        // The report prints a pseudo parameter other than the account, partition and Region as its token
        // (`${Token[AWS.StackId.n]}`). vams-iam-roles resolves the ones in RESOLVED_PSEUDO_TOKENS only as a
        // whole Resource value of a statement of the role's own policy whose actions are all CloudFormation reads
        // (STACK_ID_READ_ACTION_RE) and that has no NotAction; any other stops `plan`.
        const resolved = toolResolvedPseudoTokens();
        const readAction = toolStackIdReadActions();
        for (const synth of [discovery, mapped]) {
            const unhandled: string[] = [];
            let tokens = 0;
            for (const role of synth.policyReport!.roles) {
                const own = (role.identityPolicyStatements as any[]).map(
                    (s) => [s, false] as const
                );
                const managed = (role.managedPolicyStatements as any[]).map(
                    (s) => [s, true] as const
                );
                [...own, ...managed].forEach(([stmt, isManaged], index) => {
                    const text = JSON.stringify(stmt);
                    tokens += (text.match(/\$\{Token\[/g) ?? []).length;
                    const actions = [stmt.Action ?? []].flat() as string[];
                    const resources = [stmt.Resource ?? []].flat() as unknown[];
                    for (const m of text.matchAll(/\$\{Token\[AWS\.([A-Za-z0-9]*)[^\]]*\]\}/g)) {
                        const handled =
                            /^\$\{Token\[AWS\.[A-Za-z]+\.[0-9]+\]\}$/.test(m[0]) &&
                            resolved.includes(m[1]) &&
                            !isManaged &&
                            stmt.NotAction === undefined &&
                            actions.length > 0 &&
                            actions.every((a) => readAction.test(a.toLowerCase())) &&
                            resources.includes(m[0]);
                        if (!handled)
                            unhandled.push(
                                `${role.roleConstructPath} statement ${index}: AWS::${m[1]}`
                            );
                    }
                });
            }
            expect(tokens).toBeGreaterThan(0); // the scan reads the report's token text
            expect(unhandled).toEqual([]);
        }
    });

    // The form check above mirrors one rule of the tool; this runs the tool itself, so a report that `plan`
    // refuses for any reason (an unresolved token or reference, an uncertain stack, the trust guard) fails here.
    testWithPython("vams-iam-roles plan exits 0 on the discovery and the mapped synth", () => {
        const gaps = cell.planGaps ?? [];
        if (gaps.length > 0) {
            const result = planWithTool(discovery, false);
            expect(result.status).toBe(3);
            const listed = /^error: (\d+) unresolved reference\(s\): (.*)$/m.exec(result.stderr);
            expect(listed).not.toBeNull();
            const causes = (listed as RegExpExecArray)[2].split("; ");
            expect(causes.length).toBe(Number((listed as RegExpExecArray)[1])); // none left unshown
            // Each cause names the role it is in: "<path> statement N: ...", "<path> statements: ..." or
            // "no rule for ... (first seen at <path> statement N)".
            const roles = causes.map((cause) => {
                const role = /(?:\(first seen at |^)([^\s()]+) statements?\b/.exec(cause);
                return role ? role[1] : `no role in: ${cause}`;
            });
            expect(roles.filter((role) => !gaps.some((gap) => gap.test(role)))).toEqual([]);
            expect(gaps.filter((gap) => !roles.some((role) => gap.test(role))).map(String)).toEqual(
                []
            );
        }
        for (const [synth, isMapped] of [
            [discovery, false],
            [mapped, true],
        ] as const) {
            const result = planWithTool(synth, isMapped, gaps);
            const mode = isMapped ? "mapped" : "discovery";
            expect(
                result.status === 0
                    ? `${mode}: exit 0`
                    : `${mode}: exit ${result.status}: ${result.stderr}`
            ).toBe(`${mode}: exit 0`);
        }
    });

    test("DynamoDB index tokens that resolve to nothing are listed, with a kind", () => {
        const unresolved = bundleOf(discovery).statements.flatMap((s) => s.unresolved);
        expect(
            unresolved.filter((u) => u.kind === "dynamodb-index-no-value").length
        ).toBeGreaterThan(100);
        for (const u of unresolved) {
            expect(u.kind).toMatch(/^[a-z][a-z0-9-]+$/);
            expect(typeof u.ref).toBe("string");
        }
    });

    test("each role has one bundle statement for each report statement, with its effect", () => {
        for (const synth of [discovery, mapped]) {
            const bundle = bundleOf(synth);
            for (const role of synth.policyReport!.roles) {
                const reported = role.identityPolicyStatements as any[];
                const held = bundle.statements.filter((s) => s.rolePath === role.roleConstructPath);
                expect(held.map((s) => s.index)).toEqual(reported.map((_, i) => i));
                held.forEach((s, i) => {
                    expect(s.resolved).toHaveLength(1);
                    expect(s.resolved[0].effect).toBe(reported[i].Effect);
                    expect(s.resolved[0].actions).toEqual([reported[i].Action].flat().sort());
                });
            }
        }
    });

    test("the Deny that the Lambda network interface aspect adds is in the bundle", () => {
        const deny = (synth: SynthResult) =>
            bundleOf(synth).statements.filter((s) => s.resolved.some((r) => r.effect === "Deny"));
        const reportDenies = discovery.policyReport!.roles.flatMap((r) =>
            (r.identityPolicyStatements as any[]).filter((s) => s.Effect === "Deny")
        );
        expect(deny(discovery)).toHaveLength(reportDenies.length);
        expect(deny(mapped)).toHaveLength(reportDenies.length);
    });

    test("a role CDK creates during synthesis is in the bundle with its statements", () => {
        const late = discovery.policyReport!.roles.filter((r) =>
            /Custom::S3AutoDeleteObjectsCustomResourceProvider\/Role$/.test(r.roleConstructPath)
        );
        expect(late.length).toBeGreaterThan(0);
        for (const role of late) {
            expect(bundleOf(discovery).roles.map((r) => r.path)).toContain(role.roleConstructPath);
            expect(
                bundleOf(discovery).statements.filter((s) => s.rolePath === role.roleConstructPath)
            ).toHaveLength((role.identityPolicyStatements as any[]).length);
        }
    });

    test("every statement keeps its effect, and conditions hold no CloudFormation intrinsic", () => {
        for (const synth of [discovery, mapped]) {
            for (const statement of bundleOf(synth).statements) {
                expect(statement.resolved.length).toBeGreaterThan(0);
                for (const entry of statement.resolved) {
                    expect(["Allow", "Deny"]).toContain(entry.effect);
                    expect(JSON.stringify(entry.conditions ?? {})).not.toMatch(
                        /"(Ref|Fn::[A-Za-z]+)"/
                    );
                }
            }
        }
    });

    test("the nameless role ARN is never a resolved resource", () => {
        for (const synth of [discovery, mapped]) {
            for (const statement of bundleOf(synth).statements) {
                for (const entry of statement.resolved) {
                    expect(entry.resources.filter((r) => /:iam::\d*:role$/.test(r))).toEqual([]);
                }
            }
        }
    });

    test("nothing is widened: a * in the bundle is a * in the report", () => {
        const report = discovery.policyReport!.roles;
        for (const statement of bundleOf(discovery).statements) {
            const wildcard = statement.resolved.some((r) => r.resources.includes("*"));
            if (!wildcard) continue;
            const role = report.find((r) => r.roleConstructPath === statement.rolePath)!;
            const original: any = (role.identityPolicyStatements as any[])[statement.index];
            expect([original.Resource].flat()).toContain("*");
        }
    });

    test("the passed-role statement still names no role in the report (the gap the bundle fills)", () => {
        const report = discovery.policyReport!.roles;
        const pipeline = report.find((r) =>
            r.roleConstructPath.endsWith("pipelineService/ServiceRole")
        );
        const text = JSON.stringify(pipeline!.identityPolicyStatements);
        expect(text).toMatch(/arn:\(PARTITION\):iam::\d+:role"/);
    });
});

describe("IAM role bundle, bytes and switch", () => {
    const cell = CELLS[0];

    test("two synths of one input write the same bytes", () => {
        const first = synthCell(cell, true, {});
        const second = synthCell(cell, true, {}, "::again");
        expect(second.iamRoleBundleText).toBe(first.iamRoleBundleText);
    });

    test("with the switch off, no bundle and no report are written", () => {
        const off = synthTemplate("commercial", {
            mutate: (c) => {
                c.app.iamRoleConfig = {
                    ...(c.app.iamRoleConfig ?? {}),
                    useCustomVamsStackRoles: false,
                };
            },
            mutateKey: "bundle::off",
        });
        expect(off.iamRoleBundleText).toBeUndefined();
        expect(off.policyReport).toBeUndefined();
    });

    test("the every-pipeline cell lists the Batch queue and job definition names, never as tokens", () => {
        const synth = synthCell(CELLS[4], true, {});
        const kinds = new Set(
            bundleOf(synth).statements.flatMap((s) => s.unresolved.map((u) => u.kind))
        );
        expect(kinds.has("batch-job-queue-name") || kinds.has("batch-job-definition-name")).toBe(
            true
        );
        expect(synth.iamRoleBundleText).not.toMatch(/\$\{Token\[/);
    });

    function bundleOf(s: SynthResult): IamRoleBundle {
        return s.iamRoleBundle!;
    }
});

/**
 * The same configuration synthesized with `captureIamRoleBundle` skipped: the templates the app gives
 * without the bundle. The spy is process-local, so this synth never uses the shared disk cache.
 */
function synthWithoutCapture(
    cell: Cell,
    generateReportOnly: boolean,
    precreatedRoles: Record<string, string>
): SynthResult {
    const spy = jest.spyOn(iamRoleBundle, "captureIamRoleBundle").mockReturnValue(undefined);
    try {
        return synthTemplate(cell.template, {
            mutate: (c) => {
                cell.mutate?.(c);
                c.app.iamRoleConfig = {
                    ...(c.app.iamRoleConfig ?? {}),
                    useCustomVamsStackRoles: true,
                };
                c.iamRoleCustomizationJSON = {
                    vamsStacks: { generateReportOnly, precreatedRoles },
                };
            },
            mutateKey: `${cell.name}::bundle::${
                generateReportOnly ? "report" : "prevent"
            }::no-capture`,
            context: CLI_CONTEXT,
            sharedCache: false,
        });
    } finally {
        spy.mockRestore();
    }
}

/** Each template, resource or other section that differs between two synths, after `comparableSynth`. */
function templateDifferences(a: SynthResult, b: SynthResult): string[] {
    const comparable = (value: unknown) => comparableSynth(JSON.stringify(value ?? null));
    const out: string[] = [];
    for (const stack of new Set([...Object.keys(a.templates), ...Object.keys(b.templates)])) {
        const left = a.templates[stack];
        const right = b.templates[stack];
        if (!left || !right) {
            out.push(`${stack}: in one synth only`);
            continue;
        }
        const ids = new Set([
            ...Object.keys(left.Resources ?? {}),
            ...Object.keys(right.Resources ?? {}),
        ]);
        for (const id of ids) {
            if (comparable(left.Resources?.[id]) !== comparable(right.Resources?.[id])) {
                out.push(`${stack}/${id}`);
            }
        }
        if (
            comparable({ ...left, Resources: undefined }) !==
            comparable({ ...right, Resources: undefined })
        ) {
            out.push(`${stack}: outside Resources`);
        }
    }
    return out.sort();
}

describe.each([CELLS[0], CELLS[1]])("IAM role bundle changes no template, $name", (cell) => {
    test("discovery templates equal a synth with the capture skipped", () => {
        const withBundle = synthCell(cell, true, {});
        expect(withBundle.iamRoleBundle?.mode).toBe("discovery");
        const without = synthWithoutCapture(cell, true, {});
        expect(without.iamRoleBundleText).toBeUndefined();
        expect(Object.keys(without.templates).length).toBeGreaterThan(1);
        expect(templateDifferences(withBundle, without)).toEqual([]);
    });

    test("mapped templates equal a synth with the capture skipped", () => {
        const mapping: Record<string, string> = {};
        for (const role of synthCell(cell, true, {}).policyReport?.roles ?? []) {
            if (role.missing)
                mapping[role.roleConstructPath] = precreatedName(role.roleConstructPath);
        }
        const withBundle = synthCell(cell, false, mapping);
        expect(withBundle.iamRoleBundle?.mode).toBe("mapped");
        const without = synthWithoutCapture(cell, false, mapping);
        expect(without.iamRoleBundleText).toBeUndefined();
        expect(templateDifferences(withBundle, without)).toEqual([]);
    });
});
