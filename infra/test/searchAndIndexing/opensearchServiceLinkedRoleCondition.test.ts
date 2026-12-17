/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The deploy-time custom resource that creates the OpenSearch service-linked role may only create
 * that role: its iam:CreateServiceLinkedRole grant carries an iam:AWSServiceName condition equal to
 * the service principal the createServiceLinkedRole call passes (the same value in every partition).
 */

import { Resource, SynthResult, TemplateName, synthTemplate } from "../support/templateSynth";

jest.setTimeout(1_800_000);

const SERVICE_NAME = "opensearchservice.amazonaws.com";

const PROVISIONED = (c: any) => {
    c.app.openSearch.useServerless.enabled = false;
    c.app.useGlobalVpc.enabled = true;
    c.app.openSearch.useProvisioned.enabled = true;
};
const SERVERLESS = (c: any) => {
    c.app.openSearch.useServerless.enabled = true;
    c.app.openSearch.useProvisioned.enabled = false;
};

const slrStatements = (s: SynthResult): any[] =>
    s
        .ofType("AWS::IAM::Policy")
        .flatMap((p: Resource) => p.properties.PolicyDocument?.Statement ?? [])
        .filter((st: any) =>
            ([] as string[]).concat(st.Action).includes("iam:CreateServiceLinkedRole")
        );

describe.each(["commercial", "govcloud", "eusovereign"] as TemplateName[])(
    "OpenSearch service-linked role grant, %s",
    (template) => {
        test("provisioned: CreateServiceLinkedRole is limited to the OpenSearch service principal", () => {
            const s = synthTemplate(template, { mutate: PROVISIONED, mutateKey: "slr::prov" });
            const stmts = slrStatements(s);
            expect(stmts.length).toBe(1);
            const call = JSON.stringify(s.templates); // the call parameter is a JSON string inside the template
            expect(call).toContain(`AWSServiceName\\":\\"${SERVICE_NAME}`);
            expect(stmts[0].Condition).toEqual({
                StringEquals: { "iam:AWSServiceName": SERVICE_NAME },
            });
        });

        // OpenSearch Serverless is not offered in the EU Sovereign Cloud
        const serverlessTest = template === "eusovereign" ? test.skip : test;
        serverlessTest("serverless: no CreateServiceLinkedRole grant is synthesized", () => {
            const s = synthTemplate(template, { mutate: SERVERLESS, mutateKey: "slr::serverless" });
            expect(slrStatements(s).length).toBe(0);
        });
    }
);
