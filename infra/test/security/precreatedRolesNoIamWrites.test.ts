/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * #2180: with pre-created VAMS stack roles, no resource of the deployment writes IAM policy onto a
 * pre-created role, and every statement a deploy-time `AwsCustomResource` call needs is in the IAM policy
 * report for whoever creates the roles.
 *
 * `AwsCustomResource` with a `policy` attaches a `CustomResourcePolicy` (`AWS::IAM::Policy`) to its
 * provider role, an IAM write the deploy role of a pre-created-roles deployment usually cannot make. VAMS
 * calls it through `vamsAwsCustomResource`, which gives the call the stack's one VAMS-owned role and puts
 * the statements on that role, where role customization reports them.
 *
 * The deploy step maps exactly the roles the report step listed. EC2 instance profiles (the GPU Batch
 * pipelines) name an instance role and are not IAM policies; they are listed in the pre-created roles
 * documentation (`INSTANCE_PROFILE_PIPELINES` below pins the list).
 */

import * as crypto from "crypto";
import * as fs from "fs";
import * as path from "path";
import { Resource, SynthResult, TemplateName, synthTemplate } from "../support/templateSynth";

jest.setTimeout(1_800_000);

/** Every pipeline the template has a switch for, on; Splat Toolbox builds in CodeBuild (no local Dockerfile). */
function everyPipeline(c: any): void {
    c.app.useGlobalVpc.enabled = true;
    const sopBom = c.app.pipelines?.useGenAiVideoSopBom;
    if (sopBom && !sopBom.bedrockModelId) {
        sopBom.bedrockModelId =
            c.env.partition === "aws-us-gov"
                ? "us-gov.anthropic.claude-sonnet-4-5-20250929-v1:0"
                : "eu.anthropic.claude-sonnet-4-5-20250929-v1:0";
    }
    for (const value of Object.values(c.app.pipelines ?? {}) as any[]) {
        if (value && typeof value === "object" && "enabled" in value) value.enabled = true;
    }
    if (c.app.pipelines.useSplatToolbox) c.app.pipelines.useSplatToolbox.useCodeBuild = true;
    // 3D Basic native CAD: the default GPU mode creates an instance profile; it needs the Batch tier.
    const basic = c.app.pipelines.useConversion3dBasic;
    if (basic) {
        basic.batchTier = { ...(basic.batchTier ?? {}), enabled: true };
        basic.nvidiaCadConverter = {
            ...(basic.nvidiaCadConverter ?? {}),
            enabled: true,
            cpuOnlyWithLicense: false,
            useCodeBuild: true,
        };
    }
    if (c.app.pipelines.usePointCloudLabeling)
        c.app.pipelines.usePointCloudLabeling.useCodeBuild = true;
}

interface Cell {
    name: string;
    template: TemplateName;
    mutate: (c: any) => void;
}

const CELLS: Cell[] = [
    { name: "govcloud-every-pipeline", template: "govcloud", mutate: everyPipeline },
    { name: "eusovereign-every-pipeline", template: "eusovereign", mutate: everyPipeline },
    {
        name: "commercial-every-pipeline-provisioned-search",
        template: "commercial",
        mutate: (c) => {
            everyPipeline(c);
            c.app.openSearch.useServerless.enabled = false;
            c.app.openSearch.useProvisioned.enabled = true;
        },
    },
];

const precreatedName = (constructPath: string): string =>
    `pc-${crypto.createHash("sha256").update(constructPath).digest("hex").slice(0, 12)}`;

function synthPrecreated(
    cell: Cell,
    generateReportOnly: boolean,
    precreatedRoles: Record<string, string>
): SynthResult {
    return synthTemplate(cell.template, {
        mutate: (c) => {
            cell.mutate(c);
            c.app.iamRoleConfig = { ...(c.app.iamRoleConfig ?? {}), useCustomVamsStackRoles: true };
            c.iamRoleCustomizationJSON = { vamsStacks: { generateReportOnly, precreatedRoles } };
        },
        mutateKey: `${cell.name}::noiamwrites::${generateReportOnly ? "report" : "prevent"}`,
    });
}

/**
 * The one custom resource the AWS CDK `opensearchservice.Domain` creates for itself (its access policy).
 * It takes no role, so it attaches a `CustomResourcePolicy` to the stack's provider role. Only a
 * provisioned OpenSearch domain has it. The statement is in the IAM policy report; the deploy role needs
 * `iam:PutRolePolicy` on that one role, which the pre-created roles documentation says. The domain's
 * CloudWatch Logs resource policy is gone: log publishing uses log-group-scoped policies (#1287).
 */
const CDK_OPENSEARCH_DOMAIN_POLICY = /AOSOpenSearchDomainAccessPolicy[0-9a-f]*CustomResourcePolicy/;

/** `AWS::IAM::Policy` and `AWS::IAM::ManagedPolicy` resources whose `Roles` name a pre-created role. */
function policiesNamingRoles(s: SynthResult, names: Set<string>): Resource[] {
    const names_ = (r: Resource) =>
        ((r.properties.Roles ?? []) as unknown[]).some(
            (role) => typeof role === "string" && names.has(role)
        );
    return [...s.ofType("AWS::IAM::Policy"), ...s.ofType("AWS::IAM::ManagedPolicy")].filter(names_);
}

/**
 * The pipelines whose GPU Batch compute environment creates an `AWS::IAM::InstanceProfile` for the
 * mapped instance role. An instance profile is not a policy on a pre-created role, but creating it needs
 * `iam:CreateInstanceProfile`, `iam:AddRoleToInstanceProfile` and `iam:PassRole`; the pre-created roles
 * documentation lists them. Pinned so a new pipeline that adds one updates the documentation.
 */
const INSTANCE_PROFILE_PIPELINE_STACKS = [
    "Cosmos3",
    "CosmosPredict",
    "CosmosReason",
    "CosmosTransfer",
    "Gr00tFinetune",
    "IsaacLab",
    "Conversion3dBasic",
    "ModelOps",
    "PointCloudLabeling",
    "RapidPipeline",
    "SplatToolbox",
];

describe("AwsCustomResource is only created through vamsAwsCustomResource", () => {
    const LIB = path.join(__dirname, "..", "..", "lib");

    function* tsFiles(dir: string): Generator<string> {
        for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
            const full = path.join(dir, entry.name);
            if (entry.isDirectory()) yield* tsFiles(full);
            else if (entry.name.endsWith(".ts")) yield full;
        }
    }

    test("no construct passes an AwsCustomResourcePolicy (it attaches an IAM policy at deploy time)", () => {
        const offenders = [...tsFiles(LIB)]
            .filter((file) =>
                /AwsCustomResourcePolicy\s*\.\s*(fromStatements|fromSdkCalls)/.test(
                    fs.readFileSync(file, "utf-8")
                )
            )
            .map((file) => path.relative(LIB, file));
        expect(offenders).toEqual([]);
    });
});

describe.each(CELLS)("pre-created roles carry no IAM writes, $name", (cell) => {
    let report: SynthResult;
    let prevent: SynthResult;
    const mapping: Record<string, string> = {};

    beforeAll(() => {
        report = synthPrecreated(cell, true, {});
        for (const role of report.policyReport?.roles ?? []) {
            mapping[role.roleConstructPath] = precreatedName(role.roleConstructPath);
        }
        prevent = synthPrecreated(cell, false, mapping);
    });

    test("no IAM policy or managed policy names a pre-created role (no exemption)", () => {
        expect(Object.keys(mapping).length).toBeGreaterThan(50);
        const named = policiesNamingRoles(prevent, new Set(Object.values(mapping)))
            .filter((r) => !CDK_OPENSEARCH_DOMAIN_POLICY.test(r.logicalId))
            .map((r) => `${r.stack}:${r.logicalId}`);
        expect(named).toEqual([]);
    });

    test("the custom-resource roles are in the report, one per stack that calls AwsCustomResource", () => {
        const paths = (report.policyReport?.roles ?? []).map((r) => r.roleConstructPath);
        const crRoles = paths.filter((p) => /\/VamsAwsCustomResourceRole$/.test(p));
        // feature switches, Isaac Lab, static web (Cognito config); + search with provisioned OpenSearch
        expect(crRoles.length).toBeGreaterThanOrEqual(3);
    });

    test("no AwsCustomResource provider role is created outside the report", () => {
        // The singleton provider function of every stack that calls AwsCustomResource runs as a role the
        // report lists: with every role mapped, the deploy synth has no IAM role at all.
        expect(prevent.countOfType("AWS::IAM::Role")).toBe(0);
        const providers = prevent.where("AWS::Lambda::Function", (r) =>
            /^AWS679f53fac002430cb0da5b7982bd2287/.test(r.logicalId)
        );
        expect(providers.length).toBeGreaterThanOrEqual(3);
        for (const provider of providers) {
            expect(JSON.stringify(provider.properties.Role)).toContain(":role/pc-");
        }
    });

    test("every custom-resource statement is reported on the role the provider runs as", () => {
        const roles = (report.policyReport?.roles ?? []).filter((r) =>
            /\/VamsAwsCustomResourceRole$/.test(r.roleConstructPath)
        );
        expect(roles.length).toBeGreaterThanOrEqual(3);
        const actions = JSON.stringify(roles);
        // the feature switch rows and Isaac Lab cluster settings (the Cognito app client update exists only with a custom web domain)
        expect(actions).toContain("dynamodb:PutItem");
        expect(actions).toContain("ecs:UpdateClusterSettings");
    });

    test("the GPU pipelines' instance profiles are the documented list", () => {
        const profiles = prevent
            .ofType("AWS::IAM::InstanceProfile")
            .map((r) => r.stack)
            .filter((stack) =>
                INSTANCE_PROFILE_PIPELINE_STACKS.some((name) => stack.includes(name))
            );
        expect(profiles.length).toBeGreaterThan(0);
        // the native CAD converter's instance profile (default GPU mode) is one of them
        expect(profiles.some((s) => s.includes("Conversion3dBasic"))).toBe(true);
    });
});
