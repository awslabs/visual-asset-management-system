/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The resumable upload session service and its stream cleanup function (#1528) in the synthesized
 * templates: what each role may do, the stream mapping, the environment the limits travel in, the
 * errors alarm, and that nothing exists with `app.uploadSessions.enabled: false`. Every cell is also
 * checked for CDK Nag findings.
 */

import {
    Resource,
    SynthResult,
    TemplateName,
    actionsOf,
    statementsOf,
    synthTemplate,
} from "../support/templateSynth";
import {
    UPLOAD_SESSION_CLEANUP_BATCH_SIZE,
    UPLOAD_SESSION_CLEANUP_RETRY_ATTEMPTS,
    stagedObjectKeyPattern,
    uploadSessionEnvironment,
} from "../../lib/lambdaBuilder/uploadSessionFunctions";
import * as Config from "../../config/config";

jest.setTimeout(900_000);

const TEMPLATES: TemplateName[] = ["commercial", "govcloud", "eusovereign"];
const SERVICE_HANDLER = "handlers.assets.uploadSessionService.lambda_handler";
const CLEANUP_HANDLER = "handlers.assets.uploadSessionCleanup.lambda_handler";

const off = (c: any) => {
    c.app.uploadSessions.enabled = false;
};
const kmsOn = (c: any) => {
    c.app.useKmsCmkEncryption.enabled = true;
};
const kmsOff = (c: any) => {
    c.app.useKmsCmkEncryption.enabled = false;
};

function functionOf(synth: SynthResult, handler: string): Resource | undefined {
    return synth.ofType("AWS::Lambda::Function").find((r) => r.properties.Handler === handler);
}

const asList = (value: any): any[] =>
    Array.isArray(value) ? value : value === undefined ? [] : [value];
const actionsFrom = (statements: any[]): string[] => statements.flatMap((s) => actionsOf(s)).sort();
const resourcesText = (statement: any): string => JSON.stringify(asList(statement.Resource));

function nagFindings(synth: SynthResult) {
    // AwsSolutions-COG8 on the Cognito user pool of the restricted templates is not this feature's.
    return synth.errors.filter((e) => !/AwsSolutions-COG8/.test(e.message));
}

describe.each(TEMPLATES)("upload session functions (%s)", (name) => {
    let synth: SynthResult;
    let service: Resource;
    let cleanup: Resource;
    beforeAll(() => {
        synth = synthTemplate(name, { nag: true });
        service = functionOf(synth, SERVICE_HANDLER)!;
        cleanup = functionOf(synth, CLEANUP_HANDLER)!;
    });

    test("each function exists once and has a role of its own", () => {
        expect(service).toBeDefined();
        expect(cleanup).toBeDefined();
        const uploadFile = functionOf(synth, "handlers.assets.uploadFile.lambda_handler")!;
        const roles = [service, cleanup, uploadFile].map((f) => f.properties.Role["Fn::GetAtt"][0]);
        expect(new Set(roles).size).toBe(3);
    });

    test("the asset service may send the finaliser a cleanup message when it cancels sessions (S2-D8)", () => {
        const asset = functionOf(synth, "handlers.assets.assetService.lambda_handler")!;
        const variables = asset.properties.Environment.Variables;
        expect(variables.UPLOAD_SESSIONS_ENABLED).toBe("true");
        expect(variables.UPLOAD_SESSIONS_FINALISER_QUEUE_URL).toBeDefined();
        const sends = statementsOf(synth, asset).filter((st) =>
            actionsOf(st).includes("sqs:SendMessage")
        );
        expect(sends.length).toBeGreaterThan(0);
        expect(sends.every((st) => !JSON.stringify(st.Resource).includes('"*"'))).toBe(true);
    });

    test("the service carries the limits in its environment, the queue and the paging secret", () => {
        const variables = service.properties.Environment.Variables;
        const block = { ...Config.UPLOAD_SESSIONS_DEFAULTS };
        expect(variables.UPLOAD_SESSIONS_EXPIRY_DAYS).toBe(String(block.expiryDays));
        expect(variables.UPLOAD_SESSIONS_MAX_FILES_PER_SESSION).toBe(
            String(block.maxFilesPerSession)
        );
        expect(Object.keys(uploadSessionEnvironment({ app: {} } as any)).sort()).toEqual(
            Object.keys(variables)
                .filter(
                    (k) =>
                        k.startsWith("UPLOAD_SESSIONS_") &&
                        k !== "UPLOAD_SESSIONS_FINALISER_QUEUE_URL"
                )
                .sort()
        );
        expect(variables.UPLOAD_SESSIONS_FINALISER_QUEUE_URL).toBeDefined();
        expect(variables.PAGING_TOKEN_SECRET_ARN).toBeDefined();
        // The stream function reads only what the old image holds.
        expect(
            Object.keys(cleanup.properties.Environment?.Variables ?? {}).filter((k) =>
                k.startsWith("UPLOAD_SESSIONS_")
            )
        ).toEqual([]);
    });

    test("the service times out with the API integration, the cleanup function has two minutes", () => {
        expect(service.properties.Timeout).toBe(29);
        expect(cleanup.properties.Timeout).toBe(120);
    });

    test("the service role only sends to the finaliser queue and touches staged objects in the buckets", () => {
        const statements = statementsOf(synth, service);
        const sqs = statements.filter((s) =>
            asList(s.Action).some((a: string) => a.startsWith("sqs:"))
        );
        expect(sqs.length).toBeGreaterThan(0);
        for (const s of sqs) {
            expect(
                asList(s.Action).every(
                    (a: string) => a === "sqs:SendMessage" || a.startsWith("sqs:GetQueue")
                )
            ).toBe(true);
        }
        // Object-level S3 resources are limited to the staging prefix.
        const objectStatements = statements.filter((s) =>
            asList(s.Action).some((a: string) => /^s3:(Get|Put|Delete|Abort)/.test(a))
        );
        expect(objectStatements.length).toBeGreaterThan(0);
        for (const s of objectStatements) {
            const resources = asList(s.Resource).map((r) => JSON.stringify(r));
            for (const resource of resources) {
                if (/\/\*"?\}?\]?$/.test(resource) || resource.includes("/*")) {
                    expect(resource).toContain(stagedObjectKeyPattern("/").replace("*", ""));
                }
            }
        }
    });

    test("the service role holds no wildcard resource and no administrative action", () => {
        const statements = statementsOf(synth, service);
        const wildcards = statements
            .filter((s) => resourcesText(s) === '["*"]')
            .map((s) => actionsOf(s).join(","))
            // The network interface actions of a function in the VPC cannot name a resource.
            .filter(
                (actions) =>
                    !/^ec2:AssignPrivateIpAddresses,ec2:CreateNetworkInterface/.test(actions)
            );
        expect(wildcards).toEqual([]);
        for (const s of statements) {
            for (const action of asList(s.Action)) {
                expect(action).not.toMatch(/^(\*|s3:\*|dynamodb:\*|iam:|sts:AssumeRole)/);
            }
        }
    });

    test("the cleanup role reads the files table stream and cleans staged objects only", () => {
        const statements = statementsOf(synth, cleanup);
        const actions = actionsFrom(statements);
        for (const wanted of [
            "dynamodb:GetRecords",
            "dynamodb:GetShardIterator",
            "dynamodb:DescribeStream",
            "s3:AbortMultipartUpload",
            "s3:ListMultipartUploadParts",
            "s3:DeleteObject",
            "s3:DeleteObjectVersion",
            "s3:ListBucketMultipartUploads",
            "s3:ListBucketVersions",
            "sqs:SendMessage",
        ]) {
            expect(actions).toContain(wanted);
        }
        // It writes no object and reads no session or asset table.
        expect(actions).not.toContain("s3:PutObject");
        expect(actions).not.toContain("dynamodb:PutItem");
        expect(actions).not.toContain("dynamodb:UpdateItem");
        const objectStatements = statements.filter((s) =>
            asList(s.Action).some((a: string) =>
                ["s3:DeleteObject", "s3:AbortMultipartUpload"].includes(a)
            )
        );
        expect(objectStatements.length).toBeGreaterThan(0);
        for (const s of objectStatements) expect(resourcesText(s)).toContain("temp-uploads/");
    });

    test("listing a bucket is limited to the staging prefix by an s3:prefix condition", () => {
        for (const fn of [service, cleanup]) {
            const statements = statementsOf(synth, fn);
            const listing = statements.filter((st) =>
                actionsOf(st).some((a) => ["s3:ListBucket", "s3:ListBucketVersions"].includes(a))
            );
            expect(listing.length).toBeGreaterThan(0);
            for (const st of listing) {
                // Only these two actions take the condition key; nothing else rides in the statement.
                expect(actionsOf(st).sort()).toEqual(["s3:ListBucket", "s3:ListBucketVersions"]);
                const patterns = st.Condition?.StringLikeIfExists?.["s3:prefix"];
                expect(patterns).toBeDefined();
                for (const pattern of asList(patterns))
                    expect(pattern).toMatch(/temp-uploads\/\*$/);
            }
            // No other statement lists a bucket's keys or versions without the condition.
            const unconditioned = statements.filter(
                (st) =>
                    !st.Condition &&
                    actionsOf(st).some((a) =>
                        ["s3:ListBucket", "s3:ListBucketVersions", "s3:List*"].includes(a)
                    )
            );
            expect(unconditioned).toEqual([]);
        }
    });

    test("the stream mapping reads removals by the DynamoDB service and dead-letters failures", () => {
        const mappings = synth
            .ofType("AWS::Lambda::EventSourceMapping")
            .filter((r) => JSON.stringify(r.raw).includes("UploadSessionFilesStorageTable"));
        expect(mappings).toHaveLength(1);
        const props = mappings[0].properties;
        expect(props.StartingPosition).toBe("TRIM_HORIZON");
        expect(props.BatchSize).toBe(UPLOAD_SESSION_CLEANUP_BATCH_SIZE);
        expect(props.BisectBatchOnFunctionError).toBe(true);
        expect(props.MaximumRetryAttempts).toBe(UPLOAD_SESSION_CLEANUP_RETRY_ATTEMPTS);
        expect(props.FunctionResponseTypes).toEqual(["ReportBatchItemFailures"]);
        const pattern = JSON.stringify(props.FilterCriteria);
        expect(pattern).toContain("REMOVE");
        expect(pattern).toContain("dynamodb.amazonaws.com");
        expect(pattern).toContain("Service");
        expect(JSON.stringify(props.DestinationConfig.OnFailure)).toContain(
            "UploadSessionStreamCleanupDLQ"
        );
        expect(JSON.stringify(props.FunctionName)).toContain(cleanup.logicalId);
    });

    test("a partition that rejects tags on an event source mapping gets none", () => {
        const mapping = synth
            .ofType("AWS::Lambda::EventSourceMapping")
            .find((r) => JSON.stringify(r.raw).includes("UploadSessionFilesStorageTable"))!;
        if (name === "commercial") return;
        expect(mapping.properties.Tags).toBeUndefined();
    });

    test("an errors alarm watches the cleanup function", () => {
        const alarms = synth.where("AWS::CloudWatch::Alarm", (r) =>
            JSON.stringify(r.properties.AlarmName).includes("uploadSessionStreamCleanupErrors")
        );
        expect(alarms).toHaveLength(1);
        expect(alarms[0].properties.MetricName).toBe("Errors");
        expect(alarms[0].properties.Threshold).toBe(0);
        expect(JSON.stringify(alarms[0].properties.Dimensions)).toContain(cleanup.logicalId);
    });

    test("the config service carries the client limits and the asset service the cancel switch", () => {
        const config = functionOf(synth, "handlers.config.configService.lambda_handler")!;
        expect(
            config.properties.Environment.Variables.UPLOAD_SESSIONS_MAX_FILES_PER_SESSION
        ).toBeDefined();
        const assets = functionOf(synth, "handlers.assets.assetService.lambda_handler")!;
        expect(assets.properties.Environment.Variables.UPLOAD_SESSIONS_ENABLED).toBe("true");
    });

    test("CDK Nag reports nothing", () => {
        expect(nagFindings(synth)).toEqual([]);
    });
});

describe.each(TEMPLATES)("upload session functions with the feature off (%s)", (name) => {
    let synth: SynthResult;
    beforeAll(() => {
        synth = synthTemplate(name, {
            mutate: off,
            mutateKey: "upload-sessions-service-off",
            nag: true,
        });
    });

    test("no function, mapping, alarm or session route exists", () => {
        expect(functionOf(synth, SERVICE_HANDLER)).toBeUndefined();
        expect(functionOf(synth, CLEANUP_HANDLER)).toBeUndefined();
        expect(synth.grep("UploadSessionCleanupStreamEventSource")).toEqual([]);
        expect(synth.grep("uploadSessionStreamCleanupErrors")).toEqual([]);
        expect(synth.grep("/uploads/sessions")).toEqual([]);
    });

    test("the config service and the asset service carry nothing of the feature", () => {
        const config = functionOf(synth, "handlers.config.configService.lambda_handler")!;
        expect(
            Object.keys(config.properties.Environment.Variables).filter((k) =>
                k.startsWith("UPLOAD_SESSIONS_")
            )
        ).toEqual([]);
        const assets = functionOf(synth, "handlers.assets.assetService.lambda_handler")!;
        expect(assets.properties.Environment.Variables.UPLOAD_SESSIONS_ENABLED).toBeUndefined();
    });

    test("CDK Nag reports nothing", () => {
        expect(nagFindings(synth)).toEqual([]);
    });
});

describe("encryption cells", () => {
    test.each([
        ["with a customer managed key", kmsOn, "upload-sessions-service-kms-on"],
        ["without a customer managed key", kmsOff, "upload-sessions-service-kms-off"],
    ])("%s the service and cleanup roles synthesize and Nag is clean", (_label, mutate, key) => {
        const synth = synthTemplate("commercial", { mutate, mutateKey: key, nag: true });
        expect(functionOf(synth, SERVICE_HANDLER)).toBeDefined();
        expect(functionOf(synth, CLEANUP_HANDLER)).toBeDefined();
        expect(nagFindings(synth)).toEqual([]);
    });
});
