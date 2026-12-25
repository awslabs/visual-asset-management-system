/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * How the S3 asset buckets table populator is built in the storage stack (#1735): its handler is the
 * backend module handlers/buckets/crPopulateS3AssetBucketsTable.py (an S3 code asset, not inline code)
 * with the common layer; it writes its system audit records to the deployment's own audit actions log
 * group, named in AUDIT_LOG_ACTIONS, and may write to no other audit log group; it is told whether run-time
 * bucket registration is on (RUNTIME_BUCKET_REGISTRATION_ENABLED, for the switch-off guard); it stays
 * outside the VPC; and its construct id is unchanged, so the role path the IAM roles tool names stays the
 * same.
 */

import {
    ALL_TEMPLATES,
    SynthResult,
    actionsOf,
    lambdaByHandler,
    resourcesOf,
    statementsOf,
    synthTemplate,
} from "../support/templateSynth";

jest.setTimeout(600_000);

const HANDLER = "handlers.buckets.crPopulateS3AssetBucketsTable.lambda_handler";

test.each([
    [false, "false"],
    [true, "true"],
])(
    "RUNTIME_BUCKET_REGISTRATION_ENABLED follows app.assetBuckets.runtimeRegistration.enabled (%s)",
    (enabled, value) => {
        const s = synthTemplate("commercial", {
            mutate: (c) => {
                c.app.assetBuckets.runtimeRegistration = { enabled, regions: [], maxBuckets: 30 };
            },
            mutateKey: `runtime-buckets-${enabled}`,
        });
        const fn = lambdaByHandler(s, HANDLER);
        expect(fn.properties.Environment.Variables.RUNTIME_BUCKET_REGISTRATION_ENABLED).toBe(value);
    }
);

describe.each(ALL_TEMPLATES)("table populator wiring (%s)", (name) => {
    let s: SynthResult;
    beforeAll(() => {
        s = synthTemplate(name);
    });

    test("the handler is the backend module, from a code asset, with the common layer", () => {
        const fn = lambdaByHandler(s, HANDLER);
        expect(fn.logicalId.startsWith("PopulateS3AssetBucketsTableLambda")).toBe(true);
        expect(fn.properties.Code.ZipFile).toBeUndefined();
        expect(fn.properties.Code.S3Bucket).toBeDefined();
        expect(fn.properties.Layers).toHaveLength(1);
        expect(fn.properties.VpcConfig).toBeUndefined();
        expect(
            s.grep("index.lambda_handler").filter((r) => r.type === "AWS::Lambda::Function")
        ).toEqual([]);
    });

    test("AUDIT_LOG_ACTIONS names the storage stack's audit actions log group", () => {
        const fn = lambdaByHandler(s, HANDLER);
        const value = fn.properties.Environment?.Variables?.AUDIT_LOG_ACTIONS;
        expect(value).toEqual({ Ref: expect.stringMatching(/^ActionsAuditLogGroup/) });
    });

    test("its audit grant is CreateLogStream and PutLogEvents on the actions group's streams only", () => {
        const fn = lambdaByHandler(s, HANDLER);
        const logs = statementsOf(s, fn).filter((st) =>
            actionsOf(st).some((action) => action.startsWith("logs:"))
        );
        expect(logs).toHaveLength(1);
        expect(actionsOf(logs[0]).sort()).toEqual(["logs:CreateLogStream", "logs:PutLogEvents"]);
        const resources = resourcesOf(logs[0]);
        expect(resources).toHaveLength(1);
        expect(resources[0]).toMatch(/^\$\{ActionsAuditLogGroup[0-9A-F]+\.Arn\}:\*$/);
        // No SSM resource-name read: the log group name comes from the environment.
        expect(
            statementsOf(s, fn).filter((st) => actionsOf(st).some((a) => a.startsWith("ssm:")))
        ).toEqual([]);
    });
});
