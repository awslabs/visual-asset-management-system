/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * #1287: a provisioned OpenSearch domain publishes its slow search, slow index and application logs
 * to three log groups that carry their own resource policy. The CDK `Domain` `logging` prop is not
 * used, because it creates an account-level CloudWatch Logs resource policy (`ESLogGroupPolicy`),
 * and an account holds at most 10 of those per Region.
 */

import { Resource, SynthResult, TemplateName, synthTemplate } from "../support/templateSynth";

jest.setTimeout(1_800_000);

const PROVISIONED = (c: any) => {
    c.app.openSearch.useServerless.enabled = false;
    c.app.useGlobalVpc.enabled = true;
    c.app.openSearch.useProvisioned.enabled = true;
};
const SERVERLESS = (c: any) => {
    c.app.openSearch.useServerless.enabled = true;
    c.app.openSearch.useProvisioned.enabled = false;
};
const OFF = (c: any) => {
    c.app.openSearch.useServerless.enabled = false;
    c.app.openSearch.useProvisioned.enabled = false;
};

const PROVISIONED_CELLS: { name: string; template: TemplateName; cmk?: boolean }[] = [
    { name: "commercial", template: "commercial" },
    { name: "commercial + CMK", template: "commercial", cmk: true },
    { name: "govcloud", template: "govcloud" },
    { name: "eusovereign", template: "eusovereign" },
];

describe.each(PROVISIONED_CELLS)("provisioned OpenSearch log publishing, $name", (cell) => {
    let synth: SynthResult;
    beforeAll(() => {
        synth = synthTemplate(cell.template, {
            mutate: (c) => {
                PROVISIONED(c);
                if (cell.cmk) c.app.useKmsCmkEncryption.enabled = true;
            },
            mutateKey: `os-log-policy::provisioned::${cell.cmk ? "cmk" : "default"}`,
        });
    });

    const groups = (): Resource[] =>
        synth.where(
            "AWS::Logs::LogGroup",
            (r) =>
                typeof r.properties.LogGroupName === "string" &&
                r.properties.LogGroupName.startsWith("/aws/OpenSearchService/domains/")
        );

    test("no account-level CloudWatch Logs resource policy is synthesized", () => {
        expect(synth.countOfType("AWS::Logs::ResourcePolicy")).toBe(0);
        expect(synth.countOfType("Custom::CloudwatchLogResourcePolicy")).toBe(0);
        expect(synth.grep(/ESLogGroupPolicy/)).toEqual([]);
    });

    test("three log groups, each with its own scoped policy for the OpenSearch principal", () => {
        const found = groups();
        expect(found).toHaveLength(3);
        const kinds = found.map((g) => g.properties.LogGroupName.split("/").pop()).sort();
        expect(kinds).toEqual(["application-logs", "index-logs", "search-logs"]);
        for (const group of found) {
            const doc = group.properties.ResourcePolicyDocument;
            expect(doc.Statement).toHaveLength(1);
            const [st] = doc.Statement;
            expect(st.Effect).toBe("Allow");
            expect(st.Principal).toEqual({
                Service: expect.stringMatching(/^(es|opensearchservice)\.amazonaws/),
            });
            expect([...st.Action].sort()).toEqual(["logs:CreateLogStream", "logs:PutLogEvents"]);
            // literal name, never a Ref to the group itself (circular)
            expect(JSON.stringify(doc)).not.toContain(group.logicalId);
            expect(SynthResult.flatten(st.Resource)).toMatch(
                new RegExp(`:log-group:${group.properties.LogGroupName}:\\*$`)
            );
            expect(Object.keys(st.Condition.StringEquals)).toEqual(["aws:SourceAccount"]);
            expect(SynthResult.flatten(st.Condition.ArnLike["aws:SourceArn"])).toMatch(
                /:es:.*:domain\/\*$/
            );
            expect(group.properties.RetentionInDays).toBe(365);
            if (cell.cmk) expect(group.properties.KmsKeyId).toBeDefined();
        }
    });

    test("the stack's custom resource role may delete the legacy account-level policy, and only that", () => {
        // An upgrade from before v2.7.0 deletes the old ESLogGroupPolicy custom resource; its delete runs as
        // this role and needs logs:DeleteResourcePolicy, or the account-level policy stays behind.
        const holders = synth
            .ofType("AWS::IAM::Policy")
            .filter((p) => JSON.stringify(p.raw).includes("logs:DeleteResourcePolicy"));
        expect(holders).toHaveLength(1);
        const roleId = holders[0].properties.Roles[0].Ref as string;
        expect(roleId).toContain("VamsAwsCustomResourceRole");
        const statements: any[] = holders[0].properties.PolicyDocument.Statement;
        const logsActions = statements
            .flatMap((s) => (Array.isArray(s.Action) ? s.Action : [s.Action]))
            .filter((a: string) => a.startsWith("logs:"));
        expect(logsActions).toEqual(["logs:DeleteResourcePolicy"]);
        const grant = statements.find((s) => JSON.stringify(s.Action).includes("logs:"));
        expect(grant.Resource).toBe("*");
        // the role is the one the custom resource provider function runs as
        const provider = synth.where("AWS::Lambda::Function", (r) =>
            /^AWS679f53fac002430cb0da5b7982bd2287/.test(r.logicalId)
        );
        expect(provider.map((f) => f.properties.Role["Fn::GetAtt"][0])).toContain(roleId);
    });

    test("the domain publishes all three logs to those groups and depends on them", () => {
        const domains = synth.ofType("AWS::OpenSearchService::Domain");
        expect(domains).toHaveLength(1);
        const options = domains[0].properties.LogPublishingOptions;
        expect(Object.keys(options).sort()).toEqual([
            "ES_APPLICATION_LOGS",
            "INDEX_SLOW_LOGS",
            "SEARCH_SLOW_LOGS",
        ]);
        const groupIds = groups().map((g) => g.logicalId);
        for (const o of Object.values(options) as any[]) {
            expect(o.Enabled).toBe(true);
            expect(groupIds).toContain(o.CloudWatchLogsLogGroupArn["Fn::GetAtt"][0]);
        }
        const dependsOn: string[] = domains[0].raw.DependsOn ?? [];
        for (const id of groupIds) expect(dependsOn).toContain(id);
    });
});

describe.each(["commercial", "govcloud", "eusovereign"] as TemplateName[])(
    "cdk-nag on a provisioned domain with the log policy suppression removed, %s",
    (template) => {
        test("no nag error is reported for the OpenSearch construct", () => {
            const synth = synthTemplate(template, {
                mutate: PROVISIONED,
                mutateKey: "os-log-policy::nag",
                nag: true,
            });
            const findings = synth.errors.filter((e) =>
                /OpenSearch|AOS|VamsAwsCustomResourceRole/.test(e.path)
            );
            expect(findings).toEqual([]);
        });
    }
);

describe.each([
    ["serverless", SERVERLESS],
    ["opensearch off", OFF],
])("no provisioned log groups or account-level policy: %s", (name, mutate) => {
    test("synth has neither", () => {
        const synth = synthTemplate("commercial", {
            mutate: mutate as (c: any) => void,
            mutateKey: `os-log-policy::${name}`,
        });
        expect(synth.countOfType("AWS::OpenSearchService::Domain")).toBe(0);
        expect(synth.countOfType("AWS::Logs::ResourcePolicy")).toBe(0);
        expect(synth.countOfType("Custom::CloudwatchLogResourcePolicy")).toBe(0);
        expect(synth.grep(/\/aws\/OpenSearchService\/domains\//)).toEqual([]);
    });
});
