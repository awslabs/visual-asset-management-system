/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The RapidPipeline EKS cluster creation role may create the service-linked roles of Amazon EKS and of
 * its managed node groups and no others. The CDK grants `iam:CreateServiceLinkedRole` on every resource
 * with no `iam:AWSServiceName` condition, in one statement with the EC2 read actions the handler uses.
 *
 * Checked in every shipped template with the pipeline switched on, and over the whole synth: no IAM
 * policy anywhere grants the action without a service condition.
 */

import * as cxapi from "aws-cdk-lib/cx-api";
import * as crypto from "crypto";
import {
    EKS_SERVICE_LINKED_ROLE_SERVICE_NAMES,
    scopeServiceLinkedRoleCreation,
} from "../../lib/helper/serviceLinkedRoleScope";
import { SynthResult, synthTemplate, TemplateName, expectAbsent } from "../support/templateSynth";

const TEMPLATES: TemplateName[] = ["commercial", "govcloud", "eusovereign"];

const withEks = (c: any) => {
    // EKS needs the global VPC; the restricted templates already enable it.
    if (!c.app.useGlobalVpc.enabled) c.app.useGlobalVpc.enabled = true;
    c.app.pipelines.useRapidPipeline.useEks.enabled = true;
    c.app.pipelines.useRapidPipeline.useEks.ecrContainerImageURI =
        "709825985650.dkr.ecr.us-east-1.amazonaws.com/vendor/product:0.0.1";
};

const asList = (value: any): string[] => (Array.isArray(value) ? value : [value]);

const slrStatements = (s: SynthResult) =>
    s
        .ofType("AWS::IAM::Policy")
        .flatMap((policy) =>
            (policy.properties.PolicyDocument.Statement as any[])
                .filter((st) => asList(st.Action).includes("iam:CreateServiceLinkedRole"))
                .map((statement) => ({ logicalId: policy.logicalId, statement }))
        );

describe("the EKS cluster creation role creates only the EKS service-linked roles", () => {
    test.each(TEMPLATES)("%s", (template) => {
        const s = synthTemplate(template, { mutate: withEks, mutateKey: "eks-slr-scope" });
        const all = slrStatements(s);
        expectAbsent(
            "iam:CreateServiceLinkedRole without iam:AWSServiceName",
            all.filter((e) => !e.statement.Condition?.StringEquals?.["iam:AWSServiceName"]),
            { description: "the synth grants the action", count: all.length }
        );

        const eks = all.filter((e) => e.logicalId.includes("EksClusterCreationRole"));
        expect(eks).toHaveLength(1);
        expect(eks[0].statement.Action).toBe("iam:CreateServiceLinkedRole");
        expect(eks[0].statement.Condition.StringEquals["iam:AWSServiceName"]).toEqual([
            "eks.amazonaws.com",
            "eks-nodegroup.amazonaws.com",
        ]);

        // The other actions of the original statement stay granted
        const creationPolicy = s
            .ofType("AWS::IAM::Policy")
            .find((p) => p.logicalId.includes("EksClusterCreationRole"))!;
        const actions = (creationPolicy.properties.PolicyDocument.Statement as any[]).flatMap(
            (st) => asList(st.Action)
        );
        expect(actions).toEqual(expect.arrayContaining(["iam:GetRole", "ec2:DescribeSubnets"]));
    });
});

describe("scopeServiceLinkedRoleCreation", () => {
    const document = {
        Version: "2012-10-17",
        Statement: [
            {
                Effect: "Allow",
                Action: ["iam:GetRole", "iam:CreateServiceLinkedRole"],
                Resource: "*",
            },
            { Effect: "Allow", Action: "s3:GetObject", Resource: "arn:x" },
        ],
    };

    test("splits the action out and conditions it", () => {
        const scoped = scopeServiceLinkedRoleCreation(document, ["a.amazonaws.com"]);
        expect(scoped.Statement).toEqual([
            { Effect: "Allow", Action: "iam:GetRole", Resource: "*" },
            {
                Effect: "Allow",
                Action: "iam:CreateServiceLinkedRole",
                Resource: "*",
                Condition: { StringEquals: { "iam:AWSServiceName": ["a.amazonaws.com"] } },
            },
            document.Statement[1],
        ]);
    });

    test("fails when the policy no longer carries the action", () => {
        expect(() =>
            scopeServiceLinkedRoleCreation({ Statement: [document.Statement[1]] }, ["a"])
        ).toThrow(/iam:CreateServiceLinkedRole/);
    });
});

describe("service names", () => {
    test("are the documented service-linked role service names, whatever the partition", () => {
        expect(EKS_SERVICE_LINKED_ROLE_SERVICE_NAMES).toEqual([
            "eks.amazonaws.com",
            "eks-nodegroup.amazonaws.com",
        ]);
    });
});

describe("with pre-created VAMS stack roles", () => {
    const CLI_CONTEXT = { [cxapi.PATH_METADATA_ENABLE_CONTEXT]: true };
    const precreatedName = (constructPath: string): string =>
        `pc-${crypto.createHash("sha256").update(constructPath).digest("hex").slice(0, 12)}`;
    const synthCell = (
        template: TemplateName,
        generateReportOnly: boolean,
        precreatedRoles: Record<string, string>
    ) =>
        synthTemplate(template, {
            mutate: (c: any) => {
                withEks(c);
                c.app.iamRoleConfig = {
                    ...(c.app.iamRoleConfig ?? {}),
                    useCustomVamsStackRoles: true,
                };
                c.iamRoleCustomizationJSON = {
                    vamsStacks: { generateReportOnly, precreatedRoles },
                };
            },
            mutateKey: `eks-slr-scope-precreated-${generateReportOnly}`,
            context: CLI_CONTEXT,
            sharedCache: false,
        });

    test.each(TEMPLATES)("%s synthesizes with every role pre-created", (template) => {
        const mapping: Record<string, string> = {};
        for (const role of synthCell(template, true, {}).policyReport?.roles ?? []) {
            if (role.missing)
                mapping[role.roleConstructPath] = precreatedName(role.roleConstructPath);
        }
        expect(Object.keys(mapping).some((p) => p.includes("CreationRole"))).toBe(true);
        expect(() => synthCell(template, false, mapping)).not.toThrow();
    });
});
