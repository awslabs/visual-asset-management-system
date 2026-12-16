/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Two lifecycle defects of 2.7.0 found in the full review:
 *
 * 1. Uninstalling a deployment failed on the web app's access-log bucket ("bucket not empty"): its
 *    auto-delete step emptied it while the load balancer, CloudFront standard logs or the web bucket's
 *    server access logs could still deliver. The bucket is now kept on uninstall (RETAIN, no
 *    auto-delete step) in both web modes, with its versioning and lifecycle rule unchanged.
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

describe.each([
    ["ALB", albCell],
    ["CloudFront", undefined],
] as const)("%s: the web app access-log bucket is kept on uninstall", (mode, mutate) => {
    let s: SynthResult;

    beforeAll(() => {
        s = mutate
            ? synthTemplate("commercial", { mutateKey: "uninstall-alb", mutate })
            : synthTemplate("commercial");
    });

    const logBucket = () =>
        s
            .ofType("AWS::S3::Bucket")
            .find((b) => /^WebAppAccessLogsBucket[0-9A-F]{8}$/.test(b.logicalId))!;
    const webBucket = () =>
        s.ofType("AWS::S3::Bucket").find((b) => /^WebAppBucket[0-9A-F]{8}$/.test(b.logicalId))!;
    const autoDeleteStepsFor = (bucketId: string) =>
        s
            .ofType("Custom::S3AutoDeleteObjects")
            .filter(
                (r) => JSON.stringify(r.properties.BucketName) === JSON.stringify({ Ref: bucketId })
            );
    const tagKeys = (b: { properties: Record<string, any> }): string[] =>
        (b.properties.Tags ?? []).map((t: { Key: string }) => t.Key);

    it("[control] the cell has the web front it names and both web buckets", () => {
        expect(s.ofType("AWS::ElasticLoadBalancingV2::LoadBalancer").length).toBe(
            mode === "ALB" ? 1 : 0
        );
        expect(logBucket()).toBeDefined();
        expect(webBucket()).toBeDefined();
    });

    it("the log bucket is retained on delete and on replacement", () => {
        expect(logBucket().raw.DeletionPolicy).toBe("Retain");
        expect(logBucket().raw.UpdateReplacePolicy).toBe("Retain");
    });

    it("no delete step targets the log bucket, and it carries no auto-delete tag", () => {
        expect(autoDeleteStepsFor(logBucket().logicalId)).toEqual([]);
        expect(
            s
                .ofType("Custom::S3AutoDeleteObjects")
                .some((r) => /^WebAppAccessLogsBucket/.test(r.logicalId))
        ).toBe(false);
        expect(tagKeys(logBucket())).not.toContain("aws-cdk:auto-delete-objects");
        // The bucket keeps its stack tags. When the removed step's handler can read them (the
        // shipped policies refuse it, because the same update removes its grant), it finds a tag
        // set without the auto-delete tag and skips; a bucket with no tags would make that read fail.
        expect(tagKeys(logBucket())).toContain("vams:stackname");
    });

    it("no resource depends on a delete step for the log bucket", () => {
        const steps = new Set(s.ofType("Custom::S3AutoDeleteObjects").map((r) => r.logicalId));
        for (const lb of s.ofType("AWS::ElasticLoadBalancingV2::LoadBalancer")) {
            const deps = ([] as string[]).concat(lb.raw.DependsOn ?? []);
            expect(deps.filter((d) => steps.has(d))).toEqual([]);
        }
    });

    it("the log bucket keeps its versioning and 30-day lifecycle rule", () => {
        expect(logBucket().properties.VersioningConfiguration).toEqual({ Status: "Enabled" });
        expect(logBucket().properties.LifecycleConfiguration).toEqual({
            Rules: [
                {
                    ExpirationInDays: 30,
                    NoncurrentVersionExpiration: { NoncurrentDays: 30 },
                    Status: "Enabled",
                },
            ],
        });
    });

    it("[control] the web app bucket is still emptied and deleted on uninstall", () => {
        expect(webBucket().raw.DeletionPolicy).toBe("Delete");
        expect(autoDeleteStepsFor(webBucket().logicalId).length).toBe(1);
        expect(tagKeys(webBucket())).toContain("aws-cdk:auto-delete-objects");
    });

    it("the log bucket has a fixed name only with the ALB", () => {
        if (mode === "ALB") {
            expect(JSON.stringify(logBucket().properties.BucketName)).toContain(
                "-webappaccesslogs"
            );
        } else {
            expect(logBucket().properties.BucketName).toBeUndefined();
        }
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
