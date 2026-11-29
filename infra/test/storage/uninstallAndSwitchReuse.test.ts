/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Two lifecycle defects of 2.7.0 found in the full review:
 *
 * 1. Uninstalling an ALB deployment failed on the ALB access-log bucket ("bucket not empty"). The
 *    load balancer keeps delivering logs, and CloudFormation deleted the bucket's auto-delete step in
 *    parallel with the load balancer, so the step emptied the bucket while logs were still arriving. The
 *    auto-delete step now depends on the load balancer, which makes CloudFormation delete the load
 *    balancer first. The log bucket is also not versioned in an ALB deployment, so no delete markers
 *    outlive the step.
 * 2. Turning `app.auditLogging.search.enabled` off and on left a retained, unreferenced
 *    AuditLogQueriesStorageTable behind on every cycle and created a new one. The table now stays in the
 *    stack whatever the switch says; only the Lambda, routes and the SSM table-name parameter follow it.
 */

import { synthTemplate, SynthResult, TemplateName } from "../support/templateSynth";

const albCell = (c: any) => {
    c.app.useCloudFront.enabled = false;
    c.app.useAlb.enabled = true;
    c.app.useAlb.usePublicSubnet = false;
    c.app.useGlobalVpc.enabled = true;
};

const dependsOn = (r: { raw: Record<string, any> }): string[] =>
    ([] as string[]).concat(r.raw.DependsOn ?? []);

describe("ALB access-log bucket and uninstall order", () => {
    let alb: SynthResult;
    let cloudFront: SynthResult;

    beforeAll(() => {
        alb = synthTemplate("commercial", { mutateKey: "uninstall-alb", mutate: albCell });
        cloudFront = synthTemplate("commercial");
    });

    const logBucket = (s: SynthResult) =>
        s
            .ofType("AWS::S3::Bucket")
            .find((b) => /^WebAppAccessLogsBucket[0-9A-F]{8}$/.test(b.logicalId));
    const autoDelete = (s: SynthResult) =>
        s
            .ofType("Custom::S3AutoDeleteObjects")
            .find((r) =>
                /^WebAppAccessLogsBucketAutoDeleteObjectsCustomResource/.test(r.logicalId)
            );

    it("[control] the ALB cell has an ALB and the log bucket's auto-delete step", () => {
        expect(alb.ofType("AWS::ElasticLoadBalancingV2::LoadBalancer").length).toBe(1);
        expect(logBucket(alb)).toBeDefined();
        expect(autoDelete(alb)).toBeDefined();
    });

    it("the auto-delete step depends on the load balancer, so the balancer is deleted first", () => {
        const albLogicalId = alb.ofType("AWS::ElasticLoadBalancingV2::LoadBalancer")[0].logicalId;
        expect(dependsOn(autoDelete(alb)!)).toContain(albLogicalId);
        expect(
            dependsOn(autoDelete(alb)!).some((d) => /^WebAppAccessLogsBucketPolicy/.test(d))
        ).toBe(true);
    });

    it("the ALB log bucket is not versioned", () => {
        expect(logBucket(alb)!.properties.VersioningConfiguration).toBeUndefined();
    });

    it("[control] the CloudFront cell has no ALB and keeps its versioned log bucket", () => {
        expect(cloudFront.ofType("AWS::ElasticLoadBalancingV2::LoadBalancer").length).toBe(0);
        expect(logBucket(cloudFront)!.properties.VersioningConfiguration).toEqual({
            Status: "Enabled",
        });
    });
});

describe.each(["commercial", "eusovereign"] as TemplateName[])(
    "%s: audit log search switch keeps its table",
    (templateName) => {
        const tablesOf = (s: SynthResult) =>
            s
                .ofType("AWS::DynamoDB::Table")
                .filter((t) => /AuditLogQueriesStorageTable/.test(t.logicalId));
        const paramFor = (s: SynthResult) =>
            s
                .ofType("AWS::SSM::Parameter")
                .filter((p) =>
                    JSON.stringify(p.properties.Name ?? "").includes("auditLogQueriesStorage")
                );

        let on: SynthResult;
        let off: SynthResult;

        beforeAll(() => {
            on = synthTemplate(templateName, {
                mutateKey: "audit-search-on",
                mutate: (c: any) => {
                    c.app.auditLogging = {
                        ...(c.app.auditLogging ?? {}),
                        search: { ...(c.app.auditLogging?.search ?? {}), enabled: true },
                    };
                },
            });
            off = synthTemplate(templateName, {
                mutateKey: "audit-search-off",
                mutate: (c: any) => {
                    c.app.auditLogging = {
                        ...(c.app.auditLogging ?? {}),
                        search: { ...(c.app.auditLogging?.search ?? {}), enabled: false },
                    };
                },
            });
        });

        it("the table exists with the switch on and with it off, under the same logical id", () => {
            expect(tablesOf(off).length).toBe(1);
            expect(tablesOf(on).length).toBe(1);
            expect(tablesOf(off)[0].logicalId).toBe(tablesOf(on)[0].logicalId);
        });

        it("the table is retained, so an upgrade or a toggle never drops its rows", () => {
            expect(tablesOf(off)[0].raw.DeletionPolicy).toBe("Retain");
            expect(tablesOf(on)[0].raw.DeletionPolicy).toBe("Retain");
        });

        it("only the switch-on stack publishes the table name and builds the audit routes", () => {
            expect(paramFor(on).length).toBe(1);
            expect(paramFor(off).length).toBe(0);
            const auditFns = (s: SynthResult) =>
                s
                    .ofType("AWS::Lambda::Function")
                    .filter((f) => /auditLogService|AuditLog/i.test(f.logicalId));
            expect(auditFns(on).length).toBeGreaterThan(0);
            expect(auditFns(off).length).toBe(0);
        });
    }
);
