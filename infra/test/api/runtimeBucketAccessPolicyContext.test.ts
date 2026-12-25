/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The deployment values of the generated access of a run-time bucket, CDK side (#1735, spec 7).
 *
 * With app.assetBuckets.runtimeRegistration on, the bucket service (which answers
 * `GET /buckets/{bucketId}/accessPolicy`) and the validation function (which compares a bucket's policy with
 * the generated statements) carry `RUNTIME_BUCKET_ACCESS_POLICY_CONTEXT`: the partition and account, the core
 * stack's name (the value of every role's `vams:stackname` tag), the validation role's and the rules reconcile
 * role's ARNs (references to those roles), no role name prefix unless the CDK context sets
 * `environments.aws.IamRoleNamePrefix` (none with pre-created roles), and the presigned-URL network
 * restrictions. With the switch off the value is in no template (runtimeBucketValidation.test.ts); the
 * `GET /buckets/{bucketId}/accessPolicy` route is pinned by runtimeBucketsSwitch.test.ts and
 * apiRouteBackendCdkParity.test.ts.
 */

import * as fs from "fs";
import * as path from "path";
import {
    ACCOUNT,
    Resource,
    SynthResult,
    TemplateName,
    lambdaByHandler,
    resolveReference,
    roleIdOf,
    synthTemplate,
} from "../support/templateSynth";
import {
    RUNTIME_BUCKET_ADDITIONAL_STATEMENT_MAX_CHARS,
    configuredAdditionalStatement,
} from "../../lib/lambdaBuilder/bucketFunctions";

jest.setTimeout(1_800_000);

const VALIDATION = "handlers.buckets.bucketValidation.lambda_handler";
const BUCKET_SERVICE = "handlers.buckets.bucketService.lambda_handler";
const RULES_RECONCILE = "handlers.buckets.runtimeBucketRules.lambda_handler";

const switchOn = (c: any) => {
    c.app.assetBuckets.runtimeRegistration = { enabled: true, regions: [], maxBuckets: 25 };
};
const flat = (v: unknown): string => SynthResult.flatten(v);
const env = (fn: Resource): Record<string, any> => fn.properties.Environment?.Variables ?? {};
const roleOf = (s: SynthResult, fn: Resource): Resource =>
    s.resources.find((r) => r.stack === fn.stack && r.logicalId === roleIdOf(fn)) as Resource;
const tagsOf = (role: Resource): Record<string, string> =>
    Object.fromEntries(((role.properties.Tags ?? []) as any[]).map((t) => [t.Key, flat(t.Value)]));

/** The context of a function: the parsed JSON, each reference in its CloudFormation form. */
function accessPolicyContext(fn: Resource): Record<string, any> {
    const value = env(fn).RUNTIME_BUCKET_ACCESS_POLICY_CONTEXT;
    expect(value).toBeDefined();
    const parts: unknown[] = typeof value === "string" ? [value] : value["Fn::Join"][1];
    const refs: unknown[] = [];
    const text = parts
        .map((part) => (typeof part === "string" ? part : `@@${refs.push(part) - 1}@@`))
        .join("");
    const parsed = JSON.parse(text);
    for (const [key, item] of Object.entries(parsed)) {
        const match = typeof item === "string" ? /^@@(\d+)@@$/.exec(item) : null;
        if (match) parsed[key] = refs[Number(match[1])];
    }
    return parsed;
}

const withRestrictions = (c: any) => {
    switchOn(c);
    c.app.assetBuckets.presignedUrlNetworkRestrictions = {
        allowedIpRanges: ["192.0.2.0/24"],
        allowedVpceIds: [],
    };
};

describe.each([
    ["commercial", "commercial", switchOn],
    ["govcloud", "govcloud", switchOn],
    ["commercial-presigned-restrictions", "commercial", withRestrictions],
] as [string, TemplateName, (c: any) => void][])("switch on (%s)", (cell, name, mutate) => {
    let s: SynthResult;
    beforeAll(() => {
        s = synthTemplate(name, { mutate, mutateKey: `p1s10-access-context-${cell}` });
    });

    test("both functions carry the values, naming the validation and rules reconcile roles", () => {
        const validation = lambdaByHandler(s, VALIDATION);
        const service = lambdaByHandler(s, BUCKET_SERVICE);
        const validationRole = roleOf(s, validation);
        const rulesRole = roleOf(s, lambdaByHandler(s, RULES_RECONCILE));
        for (const fn of [validation, service]) {
            const context = accessPolicyContext(fn);
            expect(context.accountId).toBe(ACCOUNT);
            expect(flat(context.partition)).toMatch(/Partition|^aws/);
            // The core stack's name: the vams:stackname tag every core role carries.
            expect(context.stackName).toBe(tagsOf(validationRole)["vams:stackname"]);
            expect(context.validationRoleArn).toEqual({
                "Fn::GetAtt": [validationRole.logicalId, "Arn"],
            });
            const rulesRef = resolveReference(s, fn.stack, context.rulesRoleArn);
            expect([rulesRef?.stack, rulesRef?.logicalId]).toEqual([
                rulesRole.stack,
                rulesRole.logicalId,
            ]);
            expect([context.roleNamePrefix, context.precreatedRoles]).toEqual(["", false]);
            expect(context.presignedAllowedIpRanges).toEqual(
                cell === "commercial-presigned-restrictions" ? ["192.0.2.0/24"] : []
            );
            expect(context.additionalStatement).toBeUndefined();
        }
    });
});

describe("switch on with an IAM role name prefix in the CDK context", () => {
    test("both functions' context carries the prefix", () => {
        const cdkJson = JSON.parse(
            fs.readFileSync(path.join(__dirname, "..", "..", "cdk.json"), "utf8")
        );
        const environments = JSON.parse(JSON.stringify(cdkJson.context.environments));
        environments.aws = { ...(environments.aws ?? {}), IamRoleNamePrefix: "vamsprod" };
        const s = synthTemplate("commercial", {
            mutate: switchOn,
            mutateKey: "p1s10-access-context-role-prefix",
            context: { environments },
        });
        for (const handler of [VALIDATION, BUCKET_SERVICE]) {
            expect(accessPolicyContext(lambdaByHandler(s, handler)).roleNamePrefix).toBe(
                "vamsprod"
            );
        }
    });
});

// A Deny as an organisation often adds it, with the Resource the configuration file names.
const ADDITIONAL = {
    Sid: "CustomerDenyOutsideOrg",
    Effect: "Deny",
    Principal: "*",
    Action: "s3:*",
    Resource: ["arn:aws:s3:::example/*"],
    Condition: { StringNotEquals: { "aws:PrincipalOrgID": "o-exampleorgid" } },
};
const ADDITIONAL_AS_PASSED = {
    Effect: "Deny",
    Principal: "*",
    Action: "s3:*",
    Condition: { StringNotEquals: { "aws:PrincipalOrgID": "o-exampleorgid" } },
};

describe("the additional bucket policy statement, as configured", () => {
    test("leaves out Sid, Resource and NotResource and does not change the config", () => {
        const config: any = { s3AdditionalBucketPolicyJSON: { ...ADDITIONAL, NotResource: "x" } };
        expect(JSON.parse(configuredAdditionalStatement(config))).toEqual(ADDITIONAL_AS_PASSED);
        expect(config.s3AdditionalBucketPolicyJSON.Resource).toEqual(ADDITIONAL.Resource);
        expect(
            configuredAdditionalStatement({ s3AdditionalBucketPolicyJSON: undefined } as any)
        ).toBe("");
    });

    test("measures the cap without the Resource the storage stack sets", () => {
        // The storage stack puts its bucket ARNs on the shared object; a long Resource does not count.
        const config: any = {
            s3AdditionalBucketPolicyJSON: {
                ...ADDITIONAL,
                Resource: Array.from({ length: 200 }, (_, i) => `arn:aws:s3:::bucket-${i}/*`),
            },
        };
        expect(configuredAdditionalStatement(config).length).toBeLessThanOrEqual(
            RUNTIME_BUCKET_ADDITIONAL_STATEMENT_MAX_CHARS
        );
    });

    test("both functions carry it with no reference to a bucket of another stack", () => {
        const s = synthTemplate("commercial", {
            mutate: (c: any) => {
                switchOn(c);
                c.s3AdditionalBucketPolicyJSON = JSON.parse(JSON.stringify(ADDITIONAL));
            },
            mutateKey: "p1s11-access-context-additional",
        });
        for (const handler of [VALIDATION, BUCKET_SERVICE]) {
            const fn = lambdaByHandler(s, handler);
            const context = accessPolicyContext(fn);
            expect(context.additionalStatement).toEqual(ADDITIONAL_AS_PASSED);
            expect(context.additionalStatementOmitted).toBeUndefined();
            const text = JSON.stringify(env(fn).RUNTIME_BUCKET_ACCESS_POLICY_CONTEXT);
            const refs = (text.match(/"Ref":"[^"]+"|"Fn::GetAtt":\["[^"]+"/g) || []).filter(
                (r) => !/AWS::Partition|AWS::AccountId|bucketValidation|runtimeBucketRules/.test(r)
            );
            expect(refs).toEqual([]);
            expect(text).not.toContain("example/*");
        }
    });
});
