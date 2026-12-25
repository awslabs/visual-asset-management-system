/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The validation of buckets registered at run time, CDK side (#1735, spec 6).
 *
 * With app.assetBuckets.runtimeRegistration off, nothing of it is synthesized in any shipped template: no
 * validation function, canary role, parameter, web bucket name or environment variable. With it on, in
 * ApiBuilder3 beside the bucket routes:
 * - the validation function: 15 minutes, reserved concurrency 2, outside the VPC, asynchronous invokes not
 *   retried and dropped after 15 minutes, both access tags, no Amazon S3 statement, `sts:AssumeRole` on the
 *   canary role only, table reads and one UpdateItem limited by `dynamodb:Attributes`, its name published;
 * - the canary role: trusted only by the validation function's role (its exact ARN), no permission policy
 *   of any kind and no access tag;
 * - the bucket service: invokes that one function, is given its name and the access-log bucket's name;
 * - the web stack publishes the web app's bucket and its access-log bucket as deploy-time values.
 */

import {
    ACCOUNT,
    ALL_TEMPLATES,
    Resource,
    SynthResult,
    TemplateName,
    actionsOf,
    lambdaByHandler,
    policiesAttachedTo,
    resolveReference,
    resourcesOf,
    roleIdOf,
    statementsOf,
    synthTemplate,
} from "../support/templateSynth";
import { RESOURCE_PARAM_KEYS } from "../../common/resourceParamKeys";

jest.setTimeout(1_800_000);

const VALIDATION = "handlers.buckets.bucketValidation.lambda_handler";
const BUCKET_SERVICE = "handlers.buckets.bucketService.lambda_handler";
const RULES_RECONCILE = "handlers.buckets.runtimeBucketRules.lambda_handler";
const WRITE_ATTRIBUTES = [
    "bucketId",
    "bucketName:baseAssetsPrefix",
    "validation",
    "isVersioningEnabled",
];
const VALIDATION_PATH = /bucketValidation|bucketService/;

const switchOn = (c: any) => {
    c.app.assetBuckets.runtimeRegistration = { enabled: true, regions: [], maxBuckets: 25 };
};
const hardened = (c: any) => {
    c.app.useKmsCmkEncryption.enabled = true;
    c.app.useGlobalVpc.enabled = true;
    // The owner's sandbox rule: VPC cells keep useForAllLambdas off.
    c.app.useGlobalVpc.useForAllLambdas = false;
    c.app.useWaf = true;
    switchOn(c);
};

const env = (fn: Resource): Record<string, any> => fn.properties.Environment?.Variables ?? {};
const flat = (v: unknown): string => SynthResult.flatten(v);
const roleOf = (s: SynthResult, fn: Resource): Resource =>
    s.resources.find((r) => r.stack === fn.stack && r.logicalId === roleIdOf(fn)) as Resource;
const tagsOf = (role: Resource): Record<string, string> =>
    Object.fromEntries(((role.properties.Tags ?? []) as any[]).map((t) => [t.Key, flat(t.Value)]));
const canaryOf = (s: SynthResult): Resource[] =>
    s.where("AWS::IAM::Role", (r) => r.logicalId.startsWith("bucketValidationCanaryRole"));
const parameterNamed = (s: SynthResult, key: string): Resource[] =>
    s.where("AWS::SSM::Parameter", (r) => flat(r.properties.Name).endsWith(`/${key}`));

describe.each(ALL_TEMPLATES)("switch off: no validation resource (%s)", (name) => {
    let s: SynthResult;
    beforeAll(() => {
        s = synthTemplate(name);
    });

    test("no validation function, canary role, parameter or variable", () => {
        expect(
            s.where("AWS::Lambda::Function", (r) => flat(r.properties.Handler) === VALIDATION)
        ).toEqual([]);
        expect(canaryOf(s)).toEqual([]);
        expect(
            s.grep(
                /bucketValidation|BUCKET_VALIDATION_|VAMS_ACCESS_LOGS_BUCKET_NAME|RUNTIME_BUCKET_ACCESS_POLICY_CONTEXT/
            )
        ).toEqual([]);
        expect(parameterNamed(s, RESOURCE_PARAM_KEYS.lambdaFunctions.bucketValidation)).toEqual([]);
        expect(parameterNamed(s, RESOURCE_PARAM_KEYS.web.bucketName)).toEqual([]);
        expect(parameterNamed(s, RESOURCE_PARAM_KEYS.web.accessLogsBucketName)).toEqual([]);
    });
});

// Synth only: every Lambda in the VPC (owner rule: no deployed cell uses it), the one cell where the
// validation function goes into the VPC, beside the bucket sync functions whose access it checks.
const allLambdasVpc = (c: any) => {
    hardened(c);
    c.app.useGlobalVpc.useForAllLambdas = true;
};
const IN_VPC_CELLS = ["commercial-allLambdasVpc"];

const cells: [string, TemplateName, (c: any) => void][] = [
    ...ALL_TEMPLATES.map((t): [string, TemplateName, (c: any) => void] => [t, t, switchOn]),
    ["commercial-hardened", "commercial", hardened],
    ["commercial-allLambdasVpc", "commercial", allLambdasVpc],
];

describe.each(cells)("switch on (%s)", (cell, name, mutate) => {
    let s: SynthResult;
    let fn: Resource;
    let role: Resource;
    beforeAll(() => {
        s = synthTemplate(name, { mutate, mutateKey: `p1s5-validation-${cell}`, nag: true });
        fn = lambdaByHandler(s, VALIDATION);
        role = roleOf(s, fn);
    });

    test("CDK Nag: no finding on the validation function, its canary or the bucket service", () => {
        // GovCloud and EU Sovereign carry AwsSolutions-COG8 (the Cognito user pool) today, unrelated.
        const findings = s.errors.map((e) => `${e.path}: ${e.message.slice(0, 120)}`);
        expect(findings.filter((f) => VALIDATION_PATH.test(f))).toEqual([]);
        expect(findings.filter((f) => !/COG8/.test(f))).toEqual([]);
    });

    test("the function: ApiBuilder3, 15 minutes, concurrency 2, in the VPC only with useForAllLambdas, its environment", () => {
        expect(fn.stack).toMatch(/ApiBuilder3/);
        expect(fn.properties.Timeout).toBe(900);
        expect(fn.properties.ReservedConcurrentExecutions).toBe(2);
        if (IN_VPC_CELLS.includes(cell)) {
            // The bucket service and the validation run where the shared bucket sync functions run.
            expect(fn.properties.VpcConfig?.SubnetIds?.length).toBeGreaterThan(0);
            expect(flat(fn.properties.VpcConfig.SubnetIds)).toBe(
                flat(lambdaByHandler(s, BUCKET_SERVICE).properties.VpcConfig.SubnetIds)
            );
            // The rules reconcile stays outside: it calls the EventBridge API of other Regions.
            expect(lambdaByHandler(s, RULES_RECONCILE).properties.VpcConfig).toBeUndefined();
        } else {
            expect(fn.properties.VpcConfig).toBeUndefined();
        }
        const vars = env(fn);
        expect(vars.DEPLOYMENT_ACCOUNT_ID).toBe(ACCOUNT);
        const canary = canaryOf(s);
        expect(canary).toHaveLength(1);
        expect(resolveReference(s, fn.stack, vars.BUCKET_VALIDATION_CANARY_ROLE_ARN)).toBe(
            canary[0]
        );
        expect(resolveReference(s, fn.stack, vars.VAMS_ACCESS_LOGS_BUCKET_NAME)?.logicalId).toMatch(
            /^AccessLogsBucket/
        );
    });

    test("an asynchronous invoke is not retried and is dropped after 15 minutes", () => {
        const configs = s.where(
            "AWS::Lambda::EventInvokeConfig",
            (r) => r.stack === fn.stack && flat(r.properties.FunctionName).includes(fn.logicalId)
        );
        expect(configs).toHaveLength(1);
        expect(configs[0].properties.MaximumRetryAttempts).toBe(0);
        expect(configs[0].properties.MaximumEventAgeInSeconds).toBe(900);
    });

    test("its role carries both access tags and holds no Amazon S3 statement", () => {
        const tags = tagsOf(role);
        expect(tags["vams:assetBucketsRead"]).toBe("true");
        expect(tags["vams:assetBucketsWrite"]).toBe("true");
        const statements = statementsOf(s, fn);
        expect(statements.filter((st) => actionsOf(st).some((a) => a.startsWith("s3:")))).toEqual(
            []
        );
        expect(JSON.stringify(statements)).not.toMatch(/s3:::/);
    });

    test("it may assume the canary role and nothing else", () => {
        const sts = statementsOf(s, fn).filter((st) =>
            actionsOf(st).some((a) => a.startsWith("sts:"))
        );
        expect(sts).toHaveLength(1);
        expect(actionsOf(sts[0])).toEqual(["sts:AssumeRole"]);
        expect(sts[0].Resource).toEqual({ "Fn::GetAtt": [canaryOf(s)[0].logicalId, "Arn"] });
    });

    test("the bucket table: reads, and one UpdateItem limited to the attributes a run writes", () => {
        const table = statementsOf(s, fn).filter((st) =>
            resourcesOf(st).some((r) => /S3AssetBucketsStorageTable/.test(r))
        );
        const reads = table.filter((st) => actionsOf(st).includes("dynamodb:GetItem"));
        expect(reads).toHaveLength(1);
        expect(actionsOf(reads[0]).sort()).toEqual(["dynamodb:GetItem", "dynamodb:Query"]);
        const writes = table.filter((st) => actionsOf(st).includes("dynamodb:UpdateItem"));
        expect(writes).toHaveLength(1);
        expect(actionsOf(writes[0])).toEqual(["dynamodb:UpdateItem"]);
        // The table's ARN (a reference to the storage stack's output), not an index.
        expect(resourcesOf(writes[0])).toEqual([
            expect.stringMatching(/S3AssetBucketsStorageTable[0-9A-F]+Arn\}$/),
        ]);
        expect(writes[0].Condition).toEqual({
            "ForAllValues:StringEquals": { "dynamodb:Attributes": WRITE_ATTRIBUTES },
            StringEqualsIfExists: { "dynamodb:ReturnValues": "NONE" },
        });
        const otherWrites = table.filter((st) =>
            actionsOf(st).some((a) => /PutItem|DeleteItem|BatchWrite|TransactWrite|Scan/.test(a))
        );
        expect(otherWrites).toEqual([]);
    });

    test("the canary role: trusted only by the validation role, no policy, no access tag", () => {
        const [canary] = canaryOf(s);
        const trust = canary.properties.AssumeRolePolicyDocument.Statement;
        expect(trust).toEqual([
            {
                Action: "sts:AssumeRole",
                Effect: "Allow",
                Principal: { AWS: { "Fn::GetAtt": [role.logicalId, "Arn"] } },
            },
        ]);
        expect(canary.properties.Policies).toBeUndefined();
        expect(canary.properties.ManagedPolicyArns).toBeUndefined();
        expect(canary.properties.PermissionsBoundary).toBeUndefined();
        expect(policiesAttachedTo(s, canary.logicalId, canary.stack)).toEqual([]);
        expect(
            s.where("AWS::IAM::ManagedPolicy", (r) =>
                JSON.stringify(r.properties.Roles ?? []).includes(canary.logicalId)
            )
        ).toEqual([]);
        const tags = tagsOf(canary);
        expect(tags["vams:assetBucketsRead"]).toBeUndefined();
        expect(tags["vams:assetBucketsWrite"]).toBeUndefined();
        // It keeps the stack tag every core role carries, so a policy that admits the stack's roles by
        // that tag alone (without the access tags) is caught too.
        expect(tags["vams:stackname"]).toBeDefined();
    });

    test("the bucket service invokes that one function and is given its name", () => {
        const service = lambdaByHandler(s, BUCKET_SERVICE);
        const vars = env(service);
        expect(vars.BUCKET_VALIDATION_FUNCTION_NAME).toEqual({ Ref: fn.logicalId });
        expect(
            resolveReference(s, service.stack, vars.VAMS_ACCESS_LOGS_BUCKET_NAME)?.logicalId
        ).toMatch(/^AccessLogsBucket/);
        const invokes = statementsOf(s, service).filter((st) =>
            actionsOf(st).includes("lambda:InvokeFunction")
        );
        const targets = invokes.flatMap((st) =>
            Array.isArray(st.Resource) ? st.Resource : [st.Resource]
        );
        expect(targets).toContainEqual({ "Fn::GetAtt": [fn.logicalId, "Arn"] });
    });

    test("the function name is published under the resource-name prefix", () => {
        const [parameter, ...more] = parameterNamed(
            s,
            RESOURCE_PARAM_KEYS.lambdaFunctions.bucketValidation
        );
        expect(more).toEqual([]);
        expect(parameter.stack).toBe(fn.stack);
        expect(parameter.properties.Value).toEqual({ Ref: fn.logicalId });
    });

    test("the web stack publishes the web app's bucket and its access-log bucket", () => {
        const web = s.ofType("AWS::S3::Bucket").filter((r) => /StaticWeb/.test(r.stack));
        if (web.length === 0) {
            // A deployment with no web app has neither bucket and publishes neither name.
            expect(parameterNamed(s, RESOURCE_PARAM_KEYS.web.bucketName)).toEqual([]);
            return;
        }
        for (const [key, bucket] of [
            [RESOURCE_PARAM_KEYS.web.bucketName, /^WebAppBucket/],
            [RESOURCE_PARAM_KEYS.web.accessLogsBucketName, /^WebAppAccessLogsBucket/],
        ] as const) {
            const parameters = parameterNamed(s, key);
            expect(parameters).toHaveLength(1);
            expect(parameters[0].stack).toMatch(/StaticWeb/);
            expect(
                resolveReference(s, parameters[0].stack, parameters[0].properties.Value)?.logicalId
            ).toMatch(bucket);
        }
    });
});
