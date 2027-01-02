/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Every API Lambda role stays at or under 90% of IAM's 10,240-character inline policy quota, in every
 * deployment cell that changes a role's policies.
 *
 * IAM refuses a role update whose inline policies add up to more than 10,240 characters, and
 * CloudFormation then rolls the whole stack back. The sizes grow with the deployment: every DynamoDB
 * table ARN carries the stack name, the GovCloud and EU Sovereign partition and Region names are
 * longer, a customer managed key adds KMS statements, and an enabled execution type adds its grants.
 * A role that fits in a commercial synth can therefore fail a GovCloud deploy, which no environment
 * here can try. This test is the check those partitions get.
 *
 * The budget is 9,216 (90%). The margin covers about 35 more stack-name characters across the ~28
 * table ARNs the largest roles reference. A role already above it is named in BUDGET_EXCEPTIONS with
 * a reason and a ceiling of its own; that list may only shrink.
 *
 * Sizes are estimates (see ../support/iamPolicySize.ts). Each cell's table is printed so a PR can
 * quote it; set VAMS_IAM_BUDGET_REPORT to a file path to also write the figures as JSON.
 */

import * as fs from "fs";
import { LAMBDA_ENI_DENY_POLICY_ID } from "../../lib/aspects/lambda-vpc-eni-permissions.aspect";
import { SynthResult, TemplateName, synthTemplate } from "../support/templateSynth";

/** Whether the synth emitted a nested template for the construct. */
const hasNestedTemplate = (s: SynthResult, construct: string): boolean =>
    Object.keys(s.templates).some(
        (key) =>
            key.endsWith(".nested") && key.replace(/[0-9A-F]{8}\.nested$/, "").endsWith(construct)
    );
import {
    IAM_INLINE_POLICY_LIMIT,
    IAM_MANAGED_POLICY_LIMIT,
    RoleInlineSize,
    nestedTemplateKeyFor,
    roleInlineSizesInStack,
} from "../support/iamPolicySize";

jest.setTimeout(900_000);

/** 90% of the IAM limit. */
const INLINE_POLICY_BUDGET = 9216;
/**
 * 90% of IAM's per-managed-policy limit, for a managed policy still on one of these roles. VAMS creates
 * none (noCustomerManagedPolicies.test.ts); the one left is CDK's overflow policy on the asset service
 * role, a waived exception (#1264) named there in WAIVED_OVERFLOW_POLICIES.
 */
const MANAGED_POLICY_BUDGET = 5530;

interface Cell {
    name: string;
    template: TemplateName;
    mutate?: (c: any) => void;
    /**
     * A cell with Download as Zip on. The zip download service registers no terminal callback (a job
     * follows its run by the stored execution id), so the three terminal-writer roles' inline sizes
     * must equal those of the named twin (feature off) and they carry no callback invoke policy.
     */
    zipOnTwinOf?: string;
}

/** Download as Zip on; its zipArchive pipeline requires the global VPC (Lambdas stay outside it). */
function enableZipDownloads(c: any): void {
    c.app.pipelines.useZipDownloads.enabled = true;
    c.app.useGlobalVpc.enabled = true;
}

/**
 * The shipped templates, the commercial template with a customer managed key, and a commercial
 * worst case: a customer managed key, the Deadline Cloud execution type (commercial only) and every
 * Lambda in the VPC.
 */
const CELLS: Cell[] = [
    { name: "commercial", template: "commercial" },
    {
        name: "commercial-cmk",
        template: "commercial",
        mutate: (c) => {
            c.app.useKmsCmkEncryption.enabled = true;
        },
    },
    { name: "govcloud", template: "govcloud" },
    { name: "eusovereign", template: "eusovereign" },
    {
        name: "commercial-worst",
        template: "commercial",
        mutate: (c) => {
            c.app.useKmsCmkEncryption.enabled = true;
            c.app.pipelines.deadlineCloudExecutionTypeEnabled = true;
            c.app.useGlobalVpc.enabled = true;
            c.app.useGlobalVpc.useForAllLambdas = true;
            // The quarantine block adds a state-table read to the download, copy and execute roles.
            c.app.compliance.quarantineBlocksDownload = true;
        },
    },
    {
        name: "commercial-zip",
        template: "commercial",
        mutate: enableZipDownloads,
        zipOnTwinOf: "commercial",
    },
    {
        name: "govcloud-zip",
        template: "govcloud",
        mutate: enableZipDownloads,
        zipOnTwinOf: "govcloud",
    },
    {
        name: "eusovereign-zip",
        template: "eusovereign",
        mutate: enableZipDownloads,
        zipOnTwinOf: "eusovereign",
    },
    {
        name: "commercial-worst-zip",
        template: "commercial",
        mutate: (c) => {
            c.app.useKmsCmkEncryption.enabled = true;
            c.app.pipelines.deadlineCloudExecutionTypeEnabled = true;
            c.app.useGlobalVpc.enabled = true;
            c.app.useGlobalVpc.useForAllLambdas = true;
            c.app.compliance.quarantineBlocksDownload = true;
            c.app.pipelines.useZipDownloads.enabled = true;
        },
        zipOnTwinOf: "commercial-worst",
    },
];

/** The roles of the three functions that run the system pipeline terminal writers. */
const TERMINAL_WRITER_ROLES = [
    "processWorkflowExecutionOutputServiceRole",
    "handleExecutionErrorServiceRole",
    "executionServiceServiceRole",
];

/** The nested stacks whose roles this budget covers: every API Lambda. */
const API_STACKS = ["ApiBuilder", "ApiBuilder2", "ApiBuilder3", "ApiBuilder4"];

/**
 * Roles above the budget in at least one cell, keyed by the role's logical id prefix (the Lambda's
 * construct id followed by "ServiceRole"). Each has a ceiling it must stay under in every cell, and an
 * entry whose role is back under the budget everywhere fails, so it is removed. Add to this list only
 * with a reason the reviewer accepts; MAX_EXCEPTIONS pins its length.
 */
const BUDGET_EXCEPTIONS: Record<string, { ceiling: number; reason: string }> = {
    // Empty since #1499: with the ARN size estimate in cdk.json, CDK moves what does not fit a role's
    // inline budget into its generated overflow policies, so the end-state handler (was 9,550) and the
    // asset service (was 9,300) are back under the budget in every cell.
};
const MAX_EXCEPTIONS = 0;

const synthCell = (cell: Cell): SynthResult =>
    cell.mutate
        ? synthTemplate(cell.template, { mutate: cell.mutate, mutateKey: cell.name })
        : synthTemplate(cell.template);

function exceptionFor(roleId: string): { ceiling: number; reason: string } | undefined {
    const key = Object.keys(BUDGET_EXCEPTIONS).find((prefix) =>
        new RegExp(`^${prefix}[0-9A-F]{8}$`).test(roleId)
    );
    return key ? BUDGET_EXCEPTIONS[key] : undefined;
}

const report: Record<string, Record<string, number>> = {};

afterAll(() => {
    const target = process.env.VAMS_IAM_BUDGET_REPORT;
    if (target) {
        fs.writeFileSync(target, JSON.stringify(report, null, 2));
    }
});

test("the exception list does not grow", () => {
    expect(Object.keys(BUDGET_EXCEPTIONS).length).toBeLessThanOrEqual(MAX_EXCEPTIONS);
});

describe.each(CELLS)("API Lambda role inline policy budget ($name)", (cell) => {
    let sizes: RoleInlineSize[];

    beforeAll(() => {
        const synth = synthCell(cell);
        // ApiBuilder3 (audit log search) is built only when app.auditLogging.search.enabled, so the
        // EU Sovereign cells, where the template turns it off, have two API stacks.
        const present = API_STACKS.filter(
            (construct) => construct !== "ApiBuilder3" || hasNestedTemplate(synth, construct)
        );
        sizes = present
            .flatMap((construct) =>
                roleInlineSizesInStack(synth, nestedTemplateKeyFor(synth, construct))
            )
            .sort((a, b) => b.total - a.total);
        report[cell.name] = Object.fromEntries(sizes.map((s) => [s.roleId, s.total]));
        for (const s of sizes) {
            for (const [policyId, size] of s.managed) {
                report[cell.name][`${s.roleId}:${policyId}`] = size;
            }
            const eniDeny = s.policies.find(([id]) => id.includes(LAMBDA_ENI_DENY_POLICY_ID));
            if (eniDeny) report[cell.name][`${s.roleId}:${ENI_DENY_KEY}`] = eniDeny[1];
        }
        console.log(
            `[${cell.name}] API Lambda role inline policy estimates (budget ${INLINE_POLICY_BUDGET}, ` +
                `limit ${IAM_INLINE_POLICY_LIMIT}):\n` +
                sizes
                    .slice(0, 15)
                    .map((s) => `  ${String(s.total).padStart(6)}  ${s.roleId}`)
                    .join("\n")
        );
    });

    test("the API stacks emit Lambda roles with inline policies (control)", () => {
        expect(sizes.length).toBeGreaterThan(40);
        expect(sizes[0].total).toBeGreaterThan(1000);
    });

    test("every role is at or under the budget, or under its named exception's ceiling", () => {
        const over = sizes
            .filter((s) => {
                const exception = exceptionFor(s.roleId);
                return s.total > (exception ? exception.ceiling : INLINE_POLICY_BUDGET);
            })
            .map(
                (s) =>
                    `${cell.name} ${s.roleId}: ${s.total} > ${
                        exceptionFor(s.roleId)?.ceiling ?? INLINE_POLICY_BUDGET
                    }; largest statements: ` +
                    s.largestStatements.map(([n, actions]) => `${n} [${actions}]`).join("; ")
            );
        expect(over).toEqual([]);
    });

    test("every customer managed policy on these roles is at or under its own budget", () => {
        const over = sizes.flatMap((s) =>
            s.managed
                .filter(([, size]) => size > MANAGED_POLICY_BUDGET)
                .map(
                    ([policyId, size]) =>
                        `${cell.name} ${s.roleId} ${policyId}: ${size} > ${MANAGED_POLICY_BUDGET} ` +
                        `(limit ${IAM_MANAGED_POLICY_LIMIT})`
                )
        );
        expect(over).toEqual([]);
    });
});

/**
 * Report key of a role's network interface Deny, which the VPC adds to the role of a function outside it
 * (lib/aspects/lambda-vpc-eni-permissions.aspect.ts).
 */
const ENI_DENY_KEY = "eniDeny";

/** A role's inline total without the network interface Deny. */
const withoutEniDeny = (sizes: Record<string, number>, roleId: string): number =>
    sizes[roleId] - (sizes[`${roleId}:${ENI_DENY_KEY}`] ?? 0);

/** Construct id of the terminal writers' callback invoke policy (lambdaBuilder/systemPipelineCallbacks.ts). */
const CALLBACK_INVOKE_POLICY_ID = "SystemPipelineCallbackInvokePolicy";

test.each(CELLS.filter((c) => c.zipOnTwinOf))(
    "Download as Zip adds nothing to the terminal writers' roles ($name)",
    (cell) => {
        // Runs after the cells above have filled the report.
        const registered = report[cell.name];
        const base = report[cell.zipOnTwinOf!];
        for (const prefix of TERMINAL_WRITER_ROLES) {
            const re = new RegExp(`^${prefix}[0-9A-F]{8}$`);
            const roleId = Object.keys(registered).find((k) => re.test(k));
            expect(roleId).toBeDefined();
            // The zip cells turn the VPC on, which adds the network interface Deny; that is the VPC's.
            expect(withoutEniDeny(registered, roleId!)).toBe(withoutEniDeny(base, roleId!));
            // No terminal callback is registered, so no callback invoke policy is attached.
            expect(
                Object.keys(registered).some(
                    (k) => k.startsWith(`${roleId}:`) && k.includes(CALLBACK_INVOKE_POLICY_ID)
                )
            ).toBe(false);
        }
    }
);

test("every exception is still above the budget in some cell", () => {
    // Runs after the cells above have filled the report.
    const stale = Object.keys(BUDGET_EXCEPTIONS).filter((prefix) => {
        const re = new RegExp(`^${prefix}[0-9A-F]{8}$`);
        return !Object.values(report).some((cell) =>
            Object.entries(cell).some(
                ([roleId, size]) => re.test(roleId) && size > INLINE_POLICY_BUDGET
            )
        );
    });
    expect(stale).toEqual([]);
});
