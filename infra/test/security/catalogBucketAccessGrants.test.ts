/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * `grantCatalogAccessToAllAssetBuckets`: the explicit S3 and KMS actions of the three catalog modes on every
 * eligible (same-Region) asset bucket, the scoped writes, the IAM5 suppressions and their limits.
 *
 * Records are added with `addS3AssetBucket`, never built by hand: a record has required fields the function
 * fills. A VAMS bucket (no region), an imported external bucket in the stack's Region (with a key) and an
 * external bucket in another Region (with another key) are registered; the last must appear nowhere.
 */

import * as cdk from "aws-cdk-lib";
import { Annotations, Match, Template } from "aws-cdk-lib/assertions";
import * as iam from "aws-cdk-lib/aws-iam";
import * as lambda from "aws-cdk-lib/aws-lambda";
import * as s3 from "aws-cdk-lib/aws-s3";
import { AwsSolutionsChecks } from "cdk-nag";
import * as fs from "fs";
import * as path from "path";
import {
    CATALOG_ACCESS_READ_NAG_REASON,
    CATALOG_ACCESS_WRITE_NAG_REASON,
    CatalogBucketAccessMode,
    catalogEligibleAssetBucketRecords,
    grantCatalogAccessToAllAssetBuckets,
} from "../../lib/helper/security";
import { addS3AssetBucket, getS3AssetBucketRecords } from "../../lib/helper/s3AssetBuckets";
import { newTestApp } from "../support/testApp";

const REGION = "us-east-1";
const ACCOUNT = "123456789012";
const KEY_SAME = `arn:aws:kms:${REGION}:222222222222:key/11111111-1111-1111-1111-111111111111`;
const KEY_OTHER = "arn:aws:kms:eu-west-1:222222222222:key/22222222-2222-2222-2222-222222222222";
const MODES: CatalogBucketAccessMode[] = ["queryRead", "catalogWrite", "subscriberRead"];

function register(stack: cdk.Stack, crossRegion = true): void {
    getS3AssetBucketRecords().length = 0;
    addS3AssetBucket(new s3.Bucket(stack, "AssetBucket"), "/", "db", undefined, undefined, true);
    addS3AssetBucket(
        s3.Bucket.fromBucketAttributes(stack, "External", {
            bucketArn: "arn:aws:s3:::vams-external-assets",
            account: "222222222222",
            region: REGION,
        }),
        "assets",
        "db",
        "222222222222",
        KEY_SAME,
        false,
        REGION
    );
    if (crossRegion) {
        addS3AssetBucket(
            s3.Bucket.fromBucketAttributes(stack, "Remote", {
                bucketArn: "arn:aws:s3:::vams-remote-assets",
                account: "222222222222",
                region: "eu-west-1",
            }),
            "/",
            "db",
            "222222222222",
            KEY_OTHER,
            false,
            "eu-west-1"
        );
    }
}

interface Built {
    stack: cdk.Stack;
    template: Template;
    functions: Record<string, lambda.Function>;
    role: iam.Role;
}

function build(options: { account?: string | undefined; crossRegion?: boolean } = {}): Built {
    const app = newTestApp();
    const stack = new cdk.Stack(app, "CatalogGrants", {
        env: { account: "account" in options ? options.account : ACCOUNT, region: REGION },
    });
    register(stack, options.crossRegion !== false);
    const functions: Record<string, lambda.Function> = {};
    for (const mode of MODES) {
        functions[mode] = new lambda.Function(stack, `Fn${mode}`, {
            runtime: lambda.Runtime.PYTHON_3_12,
            handler: "x.y",
            code: lambda.Code.fromInline("x"),
        });
        grantCatalogAccessToAllAssetBuckets(functions[mode], mode, REGION);
    }
    functions.probe = new lambda.Function(stack, "FnProbe", {
        runtime: lambda.Runtime.PYTHON_3_12,
        handler: "x.y",
        code: lambda.Code.fromInline("x"),
    });
    grantCatalogAccessToAllAssetBuckets(functions.probe, "queryRead", REGION, "probe reason");
    const role = new iam.Role(stack, "JobRole", {
        assumedBy: new iam.ServicePrincipal("ecs-tasks.amazonaws.com"),
    });
    grantCatalogAccessToAllAssetBuckets(role, "catalogWrite", REGION);
    return { stack, template: Template.fromStack(stack), functions, role };
}

const roleLogicalId = (b: Built, grantee: iam.IGrantable): string => {
    const role = (grantee as lambda.Function).role ?? (grantee as iam.Role);
    return b.stack.getLogicalId((role as iam.Role).node.defaultChild as cdk.CfnElement);
};

const policiesOf = (b: Built, grantee: iam.IGrantable): any[] => {
    const roleId = roleLogicalId(b, grantee);
    return [
        ...Object.values(b.template.findResources("AWS::IAM::Policy")),
        ...Object.values(b.template.findResources("AWS::IAM::ManagedPolicy")),
    ].filter((p: any) => JSON.stringify(p.Properties.Roles ?? []).includes(`"Ref":"${roleId}"`));
};

const statementsOf = (b: Built, grantee: iam.IGrantable): any[] =>
    policiesOf(b, grantee).flatMap((p: any) => {
        const st = p.Properties.PolicyDocument.Statement;
        return Array.isArray(st) ? st : [st];
    });

const withAction = (statements: any[], action: string): any[] =>
    statements.filter((s) => ([] as string[]).concat(s.Action).includes(action));
const resources = (statement: any): string[] =>
    ([] as any[]).concat(statement.Resource).map((r) => JSON.stringify(r));

describe("eligible records", () => {
    test("a bucket in another Region is not eligible; one in the deployment Region and one with no Region are", () => {
        const b = build();
        const eligible = catalogEligibleAssetBucketRecords(REGION);
        expect(eligible).toHaveLength(2);
        expect(getS3AssetBucketRecords()).toHaveLength(3);
        expect(catalogEligibleAssetBucketRecords("eu-west-1")).toHaveLength(2);
        expect(b.template).toBeDefined();
    });
});

describe.each(MODES)("mode %s", (mode) => {
    const b = build();
    const statements = statementsOf(b, b.functions[mode]);
    const text = JSON.stringify(statements);

    test("names both eligible buckets and their objects, and never the cross-Region bucket or its key", () => {
        expect(text).toContain("vams-external-assets");
        expect(text).toContain("AssetBucket");
        expect(text).not.toContain("vams-remote-assets");
        expect(text).not.toContain(KEY_OTHER);
        expect(text).toContain(KEY_SAME); // control
    });

    test("version listing, versioning and encryption reads sit on bucket ARNs only", () => {
        for (const action of [
            "s3:ListBucketVersions",
            "s3:GetBucketVersioning",
            "s3:GetEncryptionConfiguration",
        ]) {
            for (const s of withAction(statements, action)) {
                expect(s.Condition).toBeUndefined();
                for (const r of resources(s)) expect(r).not.toContain("/*");
            }
        }
    });

    test("the actions of the mode", () => {
        const has = (a: string) => withAction(statements, a).length > 0;
        expect(has("s3:ListBucketVersions")).toBe(mode !== "queryRead");
        expect(has("s3:GetBucketVersioning")).toBe(mode === "catalogWrite");
        expect(has("s3:GetEncryptionConfiguration")).toBe(mode === "catalogWrite");
        expect(has("kms:GenerateDataKey*")).toBe(mode === "catalogWrite");
        expect(has("kms:Decrypt") && has("kms:DescribeKey")).toBe(true);
        expect(has("s3:PutObject")).toBe(mode === "catalogWrite");
        expect(has("s3:GetObject") && has("s3:GetObjectVersion")).toBe(true);
    });
});

describe("catalogWrite scope", () => {
    test("every write names only the catalog folder of an asset", () => {
        const b = build();
        const writes = statementsOf(b, b.functions.catalogWrite).filter((s) =>
            ([] as string[])
                .concat(s.Action)
                .some((a) =>
                    ["s3:PutObject", "s3:PutObjectAcl", "s3:DeleteObjectVersion"].includes(a)
                )
        );
        expect(writes.length).toBeGreaterThan(0); // control
        // Two statements: the writes that carry an ACL, held to the one ACL VAMS sends, and the
        // version delete and multipart abort, whose requests carry no ACL key.
        const sorted = writes.map((s) => ([] as string[]).concat(s.Action).sort());
        expect(sorted).toEqual(
            expect.arrayContaining([
                ["s3:PutObject", "s3:PutObjectAcl"],
                ["s3:AbortMultipartUpload", "s3:DeleteObjectVersion"],
            ])
        );
        expect(writes).toHaveLength(2);
        for (const s of writes) {
            const acl = ([] as string[]).concat(s.Action).includes("s3:PutObjectAcl");
            expect(s.Condition).toEqual(
                acl ? { StringEquals: { "s3:x-amz-acl": "bucket-owner-full-control" } } : undefined
            );
            for (const r of resources(s)) expect(r).toContain("/*/.vams-catalog/*");
        }
    });

    test("a registration with a base prefix is held to it; one with none reaches the bucket root", () => {
        const b = build();
        const writes = statementsOf(b, b.functions.catalogWrite).filter((s) =>
            ([] as string[]).concat(s.Action).includes("s3:PutObject")
        );
        const all = writes.flatMap(resources).join("\n");
        // The external registration (base prefix "assets"): the prefix sits before the wildcard.
        expect(all).toContain("vams-external-assets/assets/*/.vams-catalog/*");
        expect(all).not.toContain("vams-external-assets/*/.vams-catalog/*");
        // The VAMS bucket (base prefix "/"): the bucket root.
        expect(all).toMatch(/AssetBucket[^\n]*\/\*\/\.vams-catalog\/\*/);
        expect(all).not.toContain("assets/*/.vams-catalog/*\n".repeat(2));
    });

    test("only catalogWrite holds AbortMultipartUpload", () => {
        const b = build();
        for (const mode of MODES) {
            expect(
                withAction(statementsOf(b, b.functions[mode]), "s3:AbortMultipartUpload").length > 0
            ).toBe(mode === "catalogWrite");
        }
    });

    test("a role grantee gets the same grant", () => {
        const b = build();
        expect(withAction(statementsOf(b, b.role), "s3:PutObject").length).toBeGreaterThan(0);
    });
});

describe("a deployment whose only record is cross-Region", () => {
    test("gets no S3 statement", () => {
        const app = newTestApp();
        const stack = new cdk.Stack(app, "OnlyRemote", {
            env: { account: ACCOUNT, region: REGION },
        });
        getS3AssetBucketRecords().length = 0;
        addS3AssetBucket(
            s3.Bucket.fromBucketAttributes(stack, "Remote", {
                bucketArn: "arn:aws:s3:::vams-remote-assets",
                account: "222222222222",
                region: "eu-west-1",
            }),
            "/",
            "db",
            "222222222222",
            KEY_OTHER,
            true,
            "eu-west-1"
        );
        const fn = new lambda.Function(stack, "Fn", {
            runtime: lambda.Runtime.PYTHON_3_12,
            handler: "x.y",
            code: lambda.Code.fromInline("x"),
        });
        grantCatalogAccessToAllAssetBuckets(fn, "catalogWrite", REGION);
        expect(JSON.stringify(Template.fromStack(stack).toJSON())).not.toContain(
            "s3:ListBucketVersions"
        );
    });
});

describe("suppressions", () => {
    const suppressionsOn = (b: Built, grantee: iam.IGrantable): any[] => {
        const rules: any[] = [];
        for (const p of policiesOf(b, grantee)) {
            rules.push(...((p.Metadata?.cdk_nag?.rules_to_suppress as any[]) ?? []));
        }
        return rules;
    };

    test("the mode's default reason and regexes, and a passed reason replaces it", () => {
        const b = build();
        const read = suppressionsOn(b, b.functions.queryRead).filter(
            (r) => r.id === "AwsSolutions-IAM5"
        );
        expect(read.map((r) => r.reason)).toEqual([CATALOG_ACCESS_READ_NAG_REASON]);
        expect(read[0].applies_to).toHaveLength(2);
        const write = suppressionsOn(b, b.functions.catalogWrite).filter(
            (r) => r.id === "AwsSolutions-IAM5"
        );
        expect(write.map((r) => r.reason)).toEqual([CATALOG_ACCESS_WRITE_NAG_REASON]);
        expect(write[0].applies_to).toHaveLength(4);
        expect(write[0].reason).toContain("base prefix");
        expect(write[0].reason).not.toMatch(/only each asset/i);
        const probe = suppressionsOn(b, b.functions.probe).filter(
            (r) => r.id === "AwsSolutions-IAM5"
        );
        expect(probe.map((r) => r.reason)).toEqual(["probe reason"]);
        expect(
            suppressionsOn(b, b.role).some((r) => r.reason === CATALOG_ACCESS_WRITE_NAG_REASON)
        ).toBe(true);
    });

    test("no entry lands on a Lambda function resource", () => {
        const b = build();
        for (const fn of Object.values(
            b.template.findResources("AWS::Lambda::Function")
        ) as any[]) {
            const ids = (fn.Metadata?.cdk_nag?.rules_to_suppress ?? []).map((r: any) => r.id);
            expect(ids).not.toContain("AwsSolutions-IAM5");
        }
    });

    const iam5Findings = (b: Built, extra?: (stack: cdk.Stack) => void) => {
        if (extra) extra(b.stack);
        cdk.Aspects.of(b.stack).add(new AwsSolutionsChecks());
        return Annotations.fromStack(b.stack)
            .findError("*", Match.stringLikeRegexp("AwsSolutions-IAM5"))
            .map((f) => f.entry.data as string);
    };
    const objectScope = /s3:::vams-external-assets\/|AssetBucket.*\.Arn>\/(\*|assets)/;

    test.each([[ACCOUNT], [undefined]])(
        "no IAM5 finding names an object scope of an eligible bucket (account %s)",
        (account) => {
            const b = build({ account: account as string | undefined });
            const findings = iam5Findings(b).filter((f) => objectScope.test(f));
            expect(findings).toEqual([]);
        }
    );

    test("a wildcard in the base prefix stays a finding (control)", () => {
        const b = build();
        const findings = iam5Findings(b, () => {
            (b.functions.catalogWrite as lambda.Function).addToRolePolicy(
                new iam.PolicyStatement({
                    actions: ["s3:PutObject"],
                    resources: ["arn:aws:s3:::vams-external-assets/*/*/.vams-catalog/*"],
                })
            );
        });
        expect(findings.some((f) => f.includes("vams-external-assets/*/*/.vams-catalog/*"))).toBe(
            true
        );
    });

    test.each([[ACCOUNT], [undefined]])(
        "a wildcard-bucket statement stays a finding (control, account %s)",
        (account) => {
            const b = build({ account: account as string | undefined });
            const findings = iam5Findings(b, (stack) => {
                (b.functions.catalogWrite as lambda.Function).addToRolePolicy(
                    new iam.PolicyStatement({
                        actions: ["s3:PutObject"],
                        resources: ["arn:aws:s3:::vams-*/*/.vams-catalog/*"],
                    })
                );
                void stack;
            });
            expect(findings.some((f) => f.includes("arn:aws:s3:::vams-*/*/.vams-catalog/*"))).toBe(
                true
            );
        }
    );
});

describe("the helper names no add-on", () => {
    test("exported names and reasons", () => {
        const pattern = /data.?catalog|physna|garnet|vntana|veerum|workstation/i;
        for (const value of [
            "grantCatalogAccessToAllAssetBuckets",
            "catalogEligibleAssetBucketRecords",
            "CatalogBucketAccessMode",
            "CATALOG_ACCESS_READ_NAG_REASON",
            "CATALOG_ACCESS_WRITE_NAG_REASON",
            CATALOG_ACCESS_READ_NAG_REASON,
            CATALOG_ACCESS_WRITE_NAG_REASON,
        ]) {
            expect(pattern.test(value)).toBe(false);
        }
        expect(pattern.test("assetDataCatalog")).toBe(true); // control
        const source = fs.readFileSync(
            path.resolve(__dirname, "../../lib/helper/security.ts"),
            "utf-8"
        );
        const start = source.indexOf("export type CatalogBucketAccessMode");
        const end = source.indexOf("Remove a temporary directory that carried a secret");
        expect(start).toBeGreaterThan(0);
        expect(pattern.test(source.slice(start, end))).toBe(false);
    });
});
