/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * External asset bucket registrations with a base prefix. With the Nag pack on, the
 * whole app synthesizes with no unsuppressed finding (a Nag error fails `cdk synth`), the schema-file grant names
 * each registration's prefix, nothing in it widens to the bucket root, and the roles that parse untrusted files
 * still hold no DynamoDB action, in the default, key-on and Fargate cells.
 */

import { Resource, SynthResult, synthTemplate } from "../../support/templateSynth";
import { enableAssetDataCatalog } from "./support/assetDataCatalogSynth";
import { CATALOG_SCHEMA_NAG_APPLIES_TO } from "../../../lib/nestedStacks/addon/assetDataCatalog/lambdaBuilder/catalogPipelineFunctions";

jest.setTimeout(900_000);

const IN_ADDON_STACK = /AssetDataCatalogBuilderNestedStack/;

/** The synth helper's own config type (its mutate callback's parameter). */
type SynthConfig = Parameters<
    NonNullable<NonNullable<Parameters<typeof synthTemplate>[1]>["mutate"]>
>[0];

/** One IAM policy statement as the template holds it. */
interface IamStatement {
    Effect?: string;
    Action?: string | string[];
    Resource?: unknown;
    Condition?: unknown;
}

/** Prefixed registrations in several shapes: nested, with a leading slash, with regex metacharacters, root (config
 * validation requires the trailing slash). */
const REGISTRATIONS = [
    { bucket: "p10a-ext-nested", prefix: "assets/team-a/", expected: "assets/team-a/" },
    { bucket: "p10a-ext-leading", prefix: "/raw/2024/", expected: "raw/2024/" },
    { bucket: "p10a-ext-special", prefix: "data.v1+(x)/", expected: "data.v1+(x)/" },
    { bucket: "p10a-ext-root", prefix: "/", expected: "" },
];

function withRegistrations(c: SynthConfig, kms: boolean): void {
    enableAssetDataCatalog(c);
    if (kms) c.app.useKmsCmkEncryption.enabled = true;
    c.app.assetBuckets = c.app.assetBuckets ?? {};
    c.app.assetBuckets.externalAssetBuckets = REGISTRATIONS.map((r, i) => ({
        bucketArn: `arn:aws:s3:::${r.bucket}`,
        baseAssetsPrefix: r.prefix,
        defaultSyncDatabaseId: `p10a-ext-${i}`,
        ...(kms ? { bucketKmsKeyArn: `arn:aws:kms:us-east-1:111122223333:key/k${i}` } : {}),
    }));
}

const handlerOf = (fn: Resource): string =>
    fn.properties.Handler ?? fn.properties.ImageConfig?.Command?.[0] ?? "";

function statementsOfRole(s: SynthResult, roleId: string): IamStatement[] {
    const inAddon = (rs: Resource[]) => rs.filter((r) => IN_ADDON_STACK.test(r.stack));
    const policies = inAddon([
        ...s.ofType("AWS::IAM::Policy"),
        ...s.ofType("AWS::IAM::ManagedPolicy"),
    ]).filter((p) => JSON.stringify(p.properties.Roles ?? []).includes(`"${roleId}"`));
    return policies.flatMap(
        (p) => (p.properties.PolicyDocument?.Statement ?? []) as IamStatement[]
    );
}

function functionStatements(s: SynthResult, handler: string): IamStatement[] {
    const fn = s
        .ofType("AWS::Lambda::Function")
        .filter((f) => IN_ADDON_STACK.test(f.stack) && handlerOf(f) === handler);
    expect(fn).toHaveLength(1);
    return statementsOfRole(s, fn[0].properties.Role["Fn::GetAtt"][0]);
}

const actionsOf = (st: IamStatement): string[] => ([] as string[]).concat(st.Action ?? []);
const resourcesOf = (st: IamStatement): string[] =>
    ([] as unknown[]).concat(st.Resource ?? []).map((r) => SynthResult.flatten(r));

const CELLS: [string, boolean, boolean][] = [
    ["default", false, false],
    ["deployment key on", true, false],
    ["Fargate extractor and key", true, true],
];

describe("prefixed external asset bucket registrations", () => {
    test.each(CELLS)("%s: no Nag error anywhere in the app", (label, kms, fargate) => {
        const s = synthTemplate("commercial", {
            nag: true,
            mutate: (c: SynthConfig) => {
                withRegistrations(c, kms);
                if (fargate) {
                    c.app.useGlobalVpc.enabled = true;
                    c.app.addons.useAssetDataCatalog.catalog.useFargateExtractor = true;
                }
            },
            mutateKey: `p10aPrefixed-${label}`,
        });
        // A Nag error makes `cdk synth` exit 1; none may remain, in the add-on stack or elsewhere.
        expect(s.errors.map((e) => `${e.path}: ${e.message}`)).toEqual([]);
        expect(s.infos.some((i) => IN_ADDON_STACK.test(i.path))).toBe(true);

        const writes = functionStatements(s, "resolveSchema.lambda_handler").filter(
            (st) =>
                actionsOf(st).includes("s3:PutObject") &&
                resourcesOf(st).some((r) => r.endsWith("/.vams-catalog/schema.json"))
        );
        expect(writes).toHaveLength(1);
        const resources = resourcesOf(writes[0]);
        for (const r of REGISTRATIONS) {
            expect(resources).toContain(
                `arn:aws:s3:::${r.bucket}/${r.expected}*/.vams-catalog/schema.json`
            );
        }
        // The prefixed buckets are never reached at their root.
        for (const r of REGISTRATIONS.filter((x) => x.expected)) {
            expect(resources).not.toContain(`arn:aws:s3:::${r.bucket}/*/.vams-catalog/schema.json`);
        }
        expect(writes[0].Condition).toEqual({
            StringEquals: { "s3:x-amz-acl": "bucket-owner-full-control" },
        });

        // The roles that parse files hold no DynamoDB action in this cell either.
        const parsers = ["extractFile.lambda_handler", "collectFargateResult.lambda_handler"];
        for (const handler of parsers) {
            const dynamo = functionStatements(s, handler)
                .flatMap(actionsOf)
                .filter((a) => a.startsWith("dynamodb:"));
            expect([handler, dynamo]).toEqual([handler, []]);
        }
        if (fargate) {
            const job = s
                .ofType("AWS::Batch::JobDefinition")
                .filter((j) => IN_ADDON_STACK.test(j.stack));
            expect(job).toHaveLength(1);
            const roleId = job[0].properties.ContainerProperties.JobRoleArn["Fn::GetAtt"][0];
            const dynamo = statementsOfRole(s, roleId)
                .flatMap(actionsOf)
                .filter((a) => a.startsWith("dynamodb:"));
            expect(dynamo).toEqual([]);
        }
    });

    test("the schema-file suppression matches a literal prefix and nothing wider", () => {
        const regexes = CATALOG_SCHEMA_NAG_APPLIES_TO.map((entry) => {
            const body = entry.regex.replace(/^\//, "").replace(/\/g$/, "");
            return new RegExp(body);
        });
        const matches = (finding: string) => regexes.some((r) => r.test(finding));
        for (const ok of [
            "Resource::arn:aws:s3:::b/*/.vams-catalog/schema.json",
            "Resource::arn:aws:s3:::b/assets/team-a/*/.vams-catalog/schema.json",
            "Resource::arn:aws-us-gov:s3:::b/data.v1+(x)/*/.vams-catalog/schema.json",
            "Resource::<AssetBucket1D025086.Arn>/*/.vams-catalog/schema.json",
            "Resource::<AssetBucket1D025086.Arn>/raw/2024/*/.vams-catalog/schema.json",
        ]) {
            expect([ok, matches(ok)]).toEqual([ok, true]);
        }
        for (const wide of [
            "Resource::arn:aws:s3:::b/*",
            "Resource::arn:aws:s3:::b/*/*/.vams-catalog/schema.json",
            "Resource::arn:aws:s3:::b/a?/*/.vams-catalog/schema.json",
            "Resource::arn:aws:s3:::*/.vams-catalog/schema.json",
            "Resource::arn:aws:s3:::b/*/.vams-catalog/*",
            "Resource::arn:aws:s3:::b/assets/*/x/*/.vams-catalog/schema.json",
        ]) {
            expect([wide, matches(wide)]).toEqual([wide, false]);
        }
    });
});

describe("the schema-file Nag suppression patterns", () => {
    const patterns = CATALOG_SCHEMA_NAG_APPLIES_TO.map(({ regex }) => {
        const body = regex.slice(1, regex.lastIndexOf("/"));
        return new RegExp(body);
    });
    const covered = (finding: string): boolean => patterns.some((p) => p.test(finding));

    test.each([
        "Resource::<AssetBucketE94B8138.Arn>/*/.vams-catalog/schema.json",
        "Resource::<referencetoStackAssetBucketE94B8138Arn.Arn>/assets/team-a/*/.vams-catalog/schema.json",
        "Resource::arn:aws:s3:::my-bucket/*/.vams-catalog/schema.json",
        "Resource::arn:aws-us-gov:s3:::my-bucket/raw/2024/*/.vams-catalog/schema.json",
        "Resource::arn:aws-eusc:s3:::my-bucket/data.v1+(x)/*/.vams-catalog/schema.json",
    ])("covers %s", (finding) => {
        expect(covered(finding)).toBe(true);
    });

    test.each([
        "Resource::<x*/Bucket.Arn>/*/.vams-catalog/schema.json",
        "Resource::<Asset?Bucket.Arn>/*/.vams-catalog/schema.json",
        "Resource::<AssetBucket.Arn>/assets/*/*/.vams-catalog/schema.json",
        "Resource::<AssetBucket.Arn>/a?b/*/.vams-catalog/schema.json",
        "Resource::<AssetBucket.Arn>/*",
        "Resource::<AssetBucket.Arn>/*/.vams-catalog/*",
        "Resource::<AssetBucket.Arn>/*/.vams-catalog/schema.json/extra",
        "Resource::<Key.Arn>/*/.vams-catalog/schema.json",
        "Resource::arn:aws:s3:::*/*/.vams-catalog/schema.json",
        "Resource::arn:aws:s3:::my-bucket/assets/*/*/.vams-catalog/schema.json",
        "Resource::*",
    ])("does not cover %s", (finding) => {
        expect(covered(finding)).toBe(false);
    });
});
