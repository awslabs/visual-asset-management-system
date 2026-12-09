/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Miris upload pipeline's timeouts, failure routes, IAM shape, environment and registration. The
 * state machine outlasts the Batch attempt, so an end state always reports and releases the claim; an
 * EventBridge rule covers the ends no state reaches.
 */

import * as fs from "fs";
import * as path from "path";
import { Template } from "aws-cdk-lib/assertions";
import {
    MIRIS_DEPENDENCY_MANIFEST_PREFIX,
    MIRIS_NESTED_LOCATIONS_OBJECT_KEYS,
    MIRIS_NESTED_LOCATIONS_PREFIX,
} from "../../lib/nestedStacks/addon/miris/upload/lambdaBuilder/mirisUploadFunctions";
import { SynthResult } from "../support/templateSynth";
import {
    MIRIS_UPLOAD_CONTAINER_OVERHEAD_SECONDS,
    MIRIS_UPLOAD_END_REPORT_MARGIN_SECONDS,
    MIRIS_UPLOAD_MEMORY_MIB,
    MIRIS_UPLOAD_ORCHESTRATION_MARGIN_SECONDS,
} from "../../lib/nestedStacks/addon/miris/upload/constructs/mirisUpload-construct";
import { parseAsl, singleStateMachine } from "../support/asl";
import {
    MIRIS_TEST_SECRET_ARN,
    MirisUploadHarness,
    makeMirisUploadHarness,
} from "./mirisUploadHarness";

const PIPELINE_DIR = path.resolve(
    __dirname,
    "../../../backendPipelines/addon/conversion/mirisUpload"
);
const HANDLER_STEMS = [
    "vamsExecuteMirisUpload",
    "mirisUploadGate",
    "openPipeline",
    "constructPipeline",
    "pipelineEnd",
];

let harness: MirisUploadHarness;
let template: Template;
let resources: Record<string, any>;

beforeAll(() => {
    harness = makeMirisUploadHarness("MirisUploadPipelineStack");
    template = Template.fromStack(harness.stack);
    resources = template.toJSON().Resources;
});

const byType = (type: string) =>
    Object.entries(resources).filter(([, r]) => r.Type === type) as [string, any][];

const roleId = (fragment: string): string => {
    const ids = byType("AWS::IAM::Role")
        .map(([id]) => id)
        .filter((id) => id.includes(fragment));
    expect(ids).toHaveLength(1);
    return ids[0];
};

const functionOf = (handler: string): [string, any] => {
    const fns = byType("AWS::Lambda::Function").filter(([, r]) => r.Properties.Handler === handler);
    expect(fns).toHaveLength(1);
    return fns[0];
};

const lambdaRoleId = (handler: string): string =>
    functionOf(handler)[1].Properties.Role["Fn::GetAtt"][0];

const envOf = (handler: string): Record<string, any> =>
    functionOf(handler)[1].Properties.Environment?.Variables ?? {};

/** Every statement attached to a role: its inline Policies and any AWS::IAM::Policy naming it. */
const statementsOf = (id: string): any[] => [
    ...(resources[id].Properties.Policies ?? []).flatMap((p: any) => p.PolicyDocument.Statement),
    ...byType("AWS::IAM::Policy")
        .filter(([, p]) => JSON.stringify(p.Properties.Roles ?? []).includes(`"${id}"`))
        .flatMap(([, p]) => p.Properties.PolicyDocument.Statement),
];

const actionsOf = (statement: any): string[] => [statement.Action].flat();

const auxBucketId = (): string =>
    Object.keys(template.findResources("AWS::S3::Bucket")).find((id) =>
        id.startsWith("AssetAuxiliaryBucket")
    )!;

describe("Miris upload timeouts", () => {
    const attemptSeconds = (): number => {
        const jobDefinitions = byType("AWS::Batch::JobDefinition");
        expect(jobDefinitions).toHaveLength(1);
        return jobDefinitions[0][1].Properties.Timeout.AttemptDurationSeconds;
    };

    test("the Batch attempt is the Miris processing wait plus the container overhead", () => {
        const taskTimeoutSeconds =
            harness.config.app.addons.useMirisStreaming.upload.taskTimeoutSeconds;
        expect(taskTimeoutSeconds).toBeGreaterThan(0);
        expect(attemptSeconds()).toBe(taskTimeoutSeconds + MIRIS_UPLOAD_CONTAINER_OVERHEAD_SECONDS);
    });

    test("the state machine outlasts the Batch attempt by the orchestration margin", () => {
        // The top-level TimeoutSeconds of the ASL is the execution timeout.
        const executionSeconds = parseAsl(singleStateMachine(template)).TimeoutSeconds;
        expect(MIRIS_UPLOAD_ORCHESTRATION_MARGIN_SECONDS).toBeGreaterThanOrEqual(900);
        expect(executionSeconds).toBe(attemptSeconds() + MIRIS_UPLOAD_ORCHESTRATION_MARGIN_SECONDS);
    });

    test("the container is given the execution's start, both time limits and its memory", () => {
        const asl = parseAsl(singleStateMachine(template));
        const environment: { Name: string; Value?: string; "Value.$"?: string }[] =
            asl.States.SubmitMirisUploadBatchJob.Parameters.ContainerOverrides.Environment;
        const byName = Object.fromEntries(environment.map((e) => [e.Name, e]));
        expect(byName.MIRIS_UPLOAD_EXECUTION_START_TIME).toEqual({
            Name: "MIRIS_UPLOAD_EXECUTION_START_TIME",
            "Value.$": "$$.Execution.StartTime",
        });
        expect(byName.MIRIS_UPLOAD_EXECUTION_TIMEOUT_SECONDS.Value).toBe(
            String(asl.TimeoutSeconds)
        );
        expect(byName.MIRIS_UPLOAD_ATTEMPT_DURATION_SECONDS.Value).toBe(String(attemptSeconds()));
        expect(byName.VAMS_TASK_MEMORY_MIB.Value).toBe(String(MIRIS_UPLOAD_MEMORY_MIB));
    });

    test("the container is given the name of the file release function", () => {
        const environment: { Name: string }[] = parseAsl(singleStateMachine(template)).States
            .SubmitMirisUploadBatchJob.Parameters.ContainerOverrides.Environment;
        expect(environment.map((e) => e.Name)).toContain("MIRIS_UPLOAD_FILE_RELEASE_FUNCTION_NAME");
        // The value is the function's own name (a Ref to it in the definition).
        const [releaseId] = functionOf("handlers.addon.miris.uploadFileRelease.lambda_handler");
        expect(JSON.stringify(singleStateMachine(template))).toContain(
            JSON.stringify({ Ref: releaseId })
        );
    });

    test("a pending claim goes stale once the state machine's limit and the end-report margin pass", () => {
        const executionSeconds = parseAsl(singleStateMachine(template)).TimeoutSeconds;
        expect(MIRIS_UPLOAD_END_REPORT_MARGIN_SECONDS).toBeGreaterThanOrEqual(600);
        expect(envOf("mirisUploadGate.lambda_handler").MIRIS_UPLOAD_CLAIM_STALE_SECONDS).toBe(
            String(executionSeconds + MIRIS_UPLOAD_END_REPORT_MARGIN_SECONDS)
        );
    });

    test("the workflow task timeout in the vamsSchema bundle covers the state machine", () => {
        const pipeline = JSON.parse(
            fs.readFileSync(path.join(PIPELINE_DIR, "vamsSchema", "pipeline.json"), "utf-8")
        );
        const executionSeconds = parseAsl(singleStateMachine(template)).TimeoutSeconds;
        expect(Number(pipeline.executionConfig.taskTimeout)).toBeGreaterThan(executionSeconds);
    });
});

describe("Miris upload state machine and failure routes", () => {
    test("the Batch state is a cancellable .sync submission that keeps the claim fields", () => {
        const state = parseAsl(singleStateMachine(template)).States.SubmitMirisUploadBatchJob;
        expect(state.Resource).toContain("batch:submitJob.sync");
        // DISCARD renders as a null ResultPath.
        expect(state.ResultPath).toBeNull();
        expect(state.Next).toBe("MirisUploadEnd");
        const actions = statementsOf(roleId("InnerStateMachineRole")).flatMap(actionsOf);
        expect(actions).toEqual(
            expect.arrayContaining(["batch:TerminateJob", "batch:DescribeJobs"])
        );
    });

    test("both work states catch into the failure end task with the error under $.error", () => {
        const states = parseAsl(singleStateMachine(template)).States;
        for (const name of ["ConstructPipelineTask", "SubmitMirisUploadBatchJob"]) {
            expect(states[name].Catch).toEqual([
                {
                    ErrorEquals: ["States.ALL"],
                    ResultPath: "$.error",
                    Next: "MirisUploadEndFailure",
                },
            ]);
        }
        expect(states.MirisUploadEndFailure.Next).toBe("MirisUploadFail");
        expect(states.MirisUploadFail.Type).toBe("Fail");
    });

    test("an EventBridge rule runs the end Lambda when the inner execution ends unreported", () => {
        const stateMachineId = byType("AWS::StepFunctions::StateMachine")[0][0];
        const [endFunctionId] = functionOf("pipelineEnd.lambda_handler");

        const rules = byType("AWS::Events::Rule").filter(([, r]) =>
            JSON.stringify(r.Properties.EventPattern ?? {}).includes("aws.states")
        );
        expect(rules).toHaveLength(1);
        const rule = rules[0][1].Properties;

        // Scoped to this pipeline's own state machine, not every execution in the account.
        expect(rule.EventPattern).toEqual({
            source: ["aws.states"],
            "detail-type": ["Step Functions Execution Status Change"],
            detail: {
                status: expect.arrayContaining(["ABORTED", "FAILED", "TIMED_OUT"]),
                stateMachineArn: [{ Ref: stateMachineId }],
            },
        });
        expect(rule.EventPattern.detail.status).toHaveLength(3);
        expect(rule.Targets).toEqual([
            expect.objectContaining({
                Arn: { "Fn::GetAtt": [endFunctionId, "Arn"] },
                RetryPolicy: { MaximumRetryAttempts: 2 },
            }),
        ]);

        // EventBridge may invoke the end Lambda.
        const permissions = byType("AWS::Lambda::Permission").filter(
            ([, p]) =>
                p.Properties.Principal === "events.amazonaws.com" &&
                JSON.stringify(p.Properties.FunctionName).includes(endFunctionId)
        );
        expect(permissions).toHaveLength(1);
    });

    test("the end tasks hand the end Lambda the status, the error and the claim fields", () => {
        const states = parseAsl(singleStateMachine(template)).States;
        const claim = {
            "externalSfnTaskToken.$": "$.externalSfnTaskToken",
            "databaseId.$": "$.databaseId",
            "assetId.$": "$.assetId",
            "claimFingerprint.$": "$.claimFingerprint",
            "inputOutputS3AssetAuxiliaryFilesPath.$": "$.inputOutputS3AssetAuxiliaryFilesPath",
        };
        expect(states.MirisUploadEnd.Parameters.Payload).toEqual({ ...claim, status: "success" });
        expect(states.MirisUploadEndFailure.Parameters.Payload).toEqual({
            ...claim,
            status: "failed",
            "errorType.$": "$.error.Error",
            "errorCause.$": "$.error.Cause",
            "ambiguousRootReportS3Uri.$": "$.ambiguousRootReportS3Uri",
        });
    });

    test("the state machine logs ALL without execution data to a vended group, traced", () => {
        const sm = singleStateMachine(template);
        expect(sm.TracingConfiguration).toEqual({ Enabled: true });
        expect(sm.LoggingConfiguration.Level).toBe("ALL");
        expect(sm.LoggingConfiguration.IncludeExecutionData).toBe(false);
        const groupId =
            sm.LoggingConfiguration.Destinations[0].CloudWatchLogsLogGroup.LogGroupArn[
                "Fn::GetAtt"
            ][0];
        const group = resources[groupId].Properties;
        expect(JSON.stringify(group.LogGroupName)).toContain(
            "/aws/vendedlogs/VAMSStateMachine-MirisUpload"
        );
        expect(group.RetentionInDays).toBe(365);
    });
});

test("the job definition is a Fargate job with 4 GiB for parsing text USD", () => {
    const jd = byType("AWS::Batch::JobDefinition")[0][1].Properties;
    expect(jd.PlatformCapabilities).toEqual(["FARGATE"]);
    expect(jd.ContainerProperties.ResourceRequirements).toEqual(
        expect.arrayContaining([
            { Type: "VCPU", Value: "1" },
            { Type: "MEMORY", Value: "4096" },
        ])
    );
    expect(jd.ContainerProperties.EphemeralStorage).toEqual({ SizeInGiB: 21 });
});

describe("Miris upload IAM", () => {
    test("no role in the pipeline grants the s3:HeadObject pseudo-action", () => {
        // HeadObject is authorized by s3:GetObject; s3:HeadObject is not an IAM action.
        expect(JSON.stringify(resources)).not.toContain("s3:HeadObject");
    });

    test("the container roles make no Step Functions call and touch the auxiliary bucket only for manifests and the nested-locations object", () => {
        for (const id of [roleId("ContainerJobRole"), roleId("ContainerExecutionRole")]) {
            const statements = statementsOf(id);
            expect(statements.flatMap(actionsOf).filter((a) => a.startsWith("states:"))).toEqual(
                []
            );
            const aux = statements.filter((s) => JSON.stringify(s).includes(auxBucketId()));
            if (id === roleId("ContainerExecutionRole")) {
                expect(aux).toEqual([]);
                continue;
            }
            // A write-only statement on exactly the manifest prefix, and a read-only one on exactly the
            // runs' nested-locations object.
            const auxObject = (suffix: string) => ({
                "Fn::Join": ["", [{ "Fn::GetAtt": [auxBucketId(), "Arn"] }, suffix]],
            });
            expect(aux.map((s) => [actionsOf(s), s.Resource])).toEqual([
                [["s3:PutObject"], auxObject(`/${MIRIS_DEPENDENCY_MANIFEST_PREFIX}/*`)],
                [["s3:GetObject"], auxObject(`/${MIRIS_NESTED_LOCATIONS_OBJECT_KEYS}`)],
            ]);
        }
        // The execution role pulls the image and writes logs only.
        const execution = roleId("ContainerExecutionRole");
        expect(resources[execution].Properties.Policies ?? []).toEqual([]);
        expect(
            statementsOf(execution)
                .flatMap(actionsOf)
                .filter((a) => /^(s3|secretsmanager):/.test(a))
        ).toEqual([]);
    });

    test("the job role writes only s3:PutObject, under the run-output area or the manifest prefix", () => {
        const statements = statementsOf(roleId("ContainerJobRole"));
        const s3Actions = new Set(
            statements.flatMap(actionsOf).filter((a: string) => a.startsWith("s3:"))
        );
        expect([...s3Actions].sort()).toEqual([
            "s3:GetObject",
            "s3:GetObjectVersion",
            "s3:ListBucket",
            "s3:PutObject",
        ]);

        const writes = statements.filter((s) => actionsOf(s).includes("s3:PutObject"));
        expect(writes.length).toBeGreaterThan(0);
        for (const s of writes) {
            // Write and read never share a statement, so the write scope stays its own.
            expect(actionsOf(s)).toEqual(["s3:PutObject"]);
            for (const resource of [s.Resource].flat()) {
                expect(JSON.stringify(resource)).toMatch(
                    /\/pipelines\/\*"|\/pipelines\/miris-upload\/manifests\/\*"/
                );
            }
        }
    });

    test("the job role reads the nested-locations object and no other auxiliary-bucket key it does not write", () => {
        const reads = statementsOf(roleId("ContainerJobRole")).filter((s) =>
            [s.Resource].flat().some((r: unknown) => /nested-locations/.test(JSON.stringify(r)))
        );
        expect(reads).toHaveLength(1);
        expect(actionsOf(reads[0])).toEqual(["s3:GetObject"]);
        const resources = [reads[0].Resource].flat();
        expect(resources).toHaveLength(1);
        expect(SynthResult.flatten(resources[0])).toMatch(
            /AssetAuxiliaryBucket[A-Za-z0-9]*\.?Arn\W.*\/pipelines\/miris-upload\/nested-locations\/\*$/
        );
    });

    test("the nested-locations prefix is the one the pipeline writes under", () => {
        const source = fs.readFileSync(
            path.join(PIPELINE_DIR, "lambda", "assetNesting.py"),
            "utf-8"
        );
        expect(source).toContain(`NESTED_LOCATIONS_PREFIX = "${MIRIS_NESTED_LOCATIONS_PREFIX}"`);
        expect(MIRIS_NESTED_LOCATIONS_OBJECT_KEYS).toBe(`${MIRIS_NESTED_LOCATIONS_PREFIX}/*`);
    });

    test("the manifest prefix is the one the container writes under", () => {
        const source = fs.readFileSync(
            path.join(PIPELINE_DIR, "container", "dependency_manifest.py"),
            "utf-8"
        );
        expect(source).toContain(`MANIFEST_PREFIX = "${MIRIS_DEPENDENCY_MANIFEST_PREFIX}"`);
    });

    test("the job role reads the Integration Key secret it is configured with, and nothing else", () => {
        const secretStatements = statementsOf(roleId("ContainerJobRole")).filter((s) =>
            actionsOf(s).includes("secretsmanager:GetSecretValue")
        );
        expect(secretStatements).toHaveLength(1);
        expect(secretStatements[0].Resource).toBe(MIRIS_TEST_SECRET_ARN);
        // No Lambda reads the secret: the container fetches the key itself.
        for (const stem of HANDLER_STEMS) {
            expect(
                statementsOf(lambdaRoleId(`${stem}.lambda_handler`)).flatMap(actionsOf)
            ).not.toContain("secretsmanager:GetSecretValue");
        }
    });

    test("the construct Lambda touches no S3 bucket", () => {
        const actions = statementsOf(lambdaRoleId("constructPipeline.lambda_handler"))
            .flatMap(actionsOf)
            .filter((a: string) => a.startsWith("s3:"));
        expect(actions).toEqual([]);
    });

    test("the gate lists the asset buckets, writes objects only under the claim prefix and reads the nested-locations object", () => {
        const statements = statementsOf(lambdaRoleId("mirisUploadGate.lambda_handler"));
        const listing = statements.filter((s) => actionsOf(s).includes("s3:ListBucket"));
        expect(listing).toHaveLength(1);
        // Bucket ARNs only: a listing grant carries no object wildcard.
        expect(actionsOf(listing[0])).toEqual(["s3:ListBucket"]);
        for (const resource of [listing[0].Resource].flat()) {
            expect(JSON.stringify(resource)).not.toContain("*");
            expect(JSON.stringify(resource)).not.toContain(auxBucketId());
        }
        const objectStatements = statements.filter((s) =>
            actionsOf(s).some((a: string) => a.startsWith("s3:") && a !== "s3:ListBucket")
        );
        expect(objectStatements.length).toBeGreaterThan(0);
        for (const s of objectStatements) {
            const resource = JSON.stringify(s.Resource);
            if (resource.includes(MIRIS_NESTED_LOCATIONS_OBJECT_KEYS)) {
                expect(actionsOf(s)).toEqual(["s3:GetObject"]);
            } else {
                expect(resource).toContain("/locks/miris-upload/*");
            }
        }
    });

    test("the end Lambda reads asset-bucket objects only as the ambiguous_root report", () => {
        const reads = statementsOf(lambdaRoleId("pipelineEnd.lambda_handler")).filter(
            (s) =>
                actionsOf(s).includes("s3:GetObject") &&
                !JSON.stringify(s.Resource).includes(auxBucketId())
        );
        expect(reads).toHaveLength(1);
        expect(actionsOf(reads[0])).toEqual(["s3:GetObject"]);
        const objects = [reads[0].Resource].flat();
        expect(objects.length).toBeGreaterThan(0);
        for (const resource of objects) {
            expect(JSON.stringify(resource)).toMatch(/\/pipelines\/\*\/ambiguous_root\.json"/);
        }
    });

    test("the open Lambda lists nothing and starts only its own state machine", () => {
        const statements = statementsOf(lambdaRoleId("openPipeline.lambda_handler"));
        expect(statements.flatMap(actionsOf)).not.toContain("s3:ListBucket");
        const stateMachineId = byType("AWS::StepFunctions::StateMachine")[0][0];
        const starts = statements.filter((s) => actionsOf(s).includes("states:StartExecution"));
        expect(starts).toHaveLength(1);
        expect(starts[0].Resource).toEqual({ Ref: stateMachineId });
    });

    test("vamsExecute reads the asset record and invokes the open and gate Lambdas only", () => {
        const statements = statementsOf(lambdaRoleId("vamsExecuteMirisUpload.lambda_handler"));
        expect(statements.flatMap(actionsOf)).toContain("dynamodb:GetItem");
        const invokes = statements.filter((s) => actionsOf(s).includes("lambda:InvokeFunction"));
        expect(invokes).toHaveLength(1);
        const [openId] = functionOf("openPipeline.lambda_handler");
        const [gateId] = functionOf("mirisUploadGate.lambda_handler");
        expect([invokes[0].Resource].flat()).toEqual([
            { "Fn::GetAtt": [openId, "Arn"] },
            { "Fn::GetAtt": [gateId, "Arn"] },
        ]);
    });

    test("the job role invokes the file release function and no other function", () => {
        const invokes = statementsOf(roleId("ContainerJobRole")).filter((s) =>
            actionsOf(s).some((a) => a.startsWith("lambda:"))
        );
        expect(invokes).toHaveLength(1);
        expect(actionsOf(invokes[0])).toEqual(["lambda:InvokeFunction"]);
        const [releaseId] = functionOf("handlers.addon.miris.uploadFileRelease.lambda_handler");
        expect([invokes[0].Resource].flat()).toEqual([{ "Fn::GetAtt": [releaseId, "Arn"] }]);
    });

    test("the file release function runs the backend code, reads assets and writes audit records only", () => {
        const [, fn] = functionOf("handlers.addon.miris.uploadFileRelease.lambda_handler");
        expect(fn.Properties.Timeout).toBe(300);
        // The container waits longer than the function can run, so a slow release is answered, never
        // invoked a second time (each released invocation writes its audit records).
        const container = fs.readFileSync(
            path.join(
                __dirname,
                "../../../backendPipelines/addon/conversion/mirisUpload/container/__main__.py"
            ),
            "utf8"
        );
        const readTimeout = Number(/^RELEASE_READ_TIMEOUT_SECONDS = (\d+)$/m.exec(container)?.[1]);
        expect(readTimeout).toBeGreaterThan(fn.Properties.Timeout);
        const actions = new Set(
            statementsOf(
                lambdaRoleId("handlers.addon.miris.uploadFileRelease.lambda_handler")
            ).flatMap(actionsOf)
        );
        expect(actions).toContain("logs:PutLogEvents");
        expect(actions).toContain("dynamodb:GetItem");
        expect(actions).toContain("s3:GetObject*");
        // It reads the run's workflow execution and its inputs, to check the run's user and asset.
        const tableReads = JSON.stringify(
            statementsOf(
                lambdaRoleId("handlers.addon.miris.uploadFileRelease.lambda_handler")
            ).filter((s) => actionsOf(s).includes("dynamodb:Query"))
        );
        expect(tableReads).toMatch(/WorkflowExecutionsStorageTableV2/);
        expect(tableReads).toMatch(/WorkflowExecutionInputsStorageTable/);
        // It writes no object, record or table row, and invokes or signals nothing.
        expect(
            [...actions].filter((a) =>
                /^(s3:(Put|Delete)|dynamodb:(Put|Update|Delete|BatchWrite)|lambda:|states:|secretsmanager:)/.test(
                    a
                )
            )
        ).toEqual([]);
    });

    test("every task-token grant is scoped to this account and Region", () => {
        const grants = HANDLER_STEMS.flatMap((stem) =>
            statementsOf(lambdaRoleId(`${stem}.lambda_handler`)).filter((s) =>
                actionsOf(s).some((a) => a.startsWith("states:SendTask"))
            )
        );
        // Control: vamsExecute, the gate, openPipeline and pipelineEnd each report on a token.
        expect(grants).toHaveLength(4);
        for (const grant of grants) {
            const resource = JSON.stringify(grant.Resource);
            expect(resource).toContain(":states:us-east-1:123456789012:*");
        }
    });

    test("each container-role IAM5 suppression the pipeline authors names what it applies to", () => {
        const ownRules = (id: string, reason: RegExp) =>
            (resources[id].Metadata?.cdk_nag?.rules_to_suppress ?? []).filter(
                (r: any) => r.id === "AwsSolutions-IAM5" && reason.test(r.reason)
            );

        const jobRules = ownRules(roleId("ContainerJobRole"), /pipelines\/ run-output area/);
        expect(jobRules).toHaveLength(1);
        // A blanket IAM5 suppression would hide any wildcard added to the role later.
        expect(jobRules[0].applies_to.length).toBeGreaterThan(0);
        for (const target of jobRules[0].applies_to) {
            expect(typeof target).toBe("object");
            expect(target.regex.startsWith("/^")).toBe(true);
            expect(target.regex.endsWith("$/g")).toBe(true);
        }

        const executionRules = ownRules(
            roleId("ContainerExecutionRole"),
            /ecr:GetAuthorizationToken/
        );
        expect(executionRules).toHaveLength(1);
        expect(executionRules[0].applies_to).toEqual(["Resource::*"]);
    });
});

describe("Miris upload execution-ended rule", () => {
    test("its target retries twice and sends what it cannot deliver to an encrypted dead-letter queue", () => {
        const rules = byType("AWS::Events::Rule").filter(([id]) =>
            id.startsWith("MirisUploadPipelineMirisUploadExecutionEndedRule")
        );
        expect(rules).toHaveLength(1);
        const [target] = rules[0][1].Properties.Targets;
        expect(target.RetryPolicy.MaximumRetryAttempts).toBe(2);
        const [queueId] = target.DeadLetterConfig.Arn["Fn::GetAtt"];
        const queue = resources[queueId];
        expect(queue.Type).toBe("AWS::SQS::Queue");
        expect(
            queue.Properties.SqsManagedSseEnabled ?? queue.Properties.KmsMasterKeyId
        ).toBeTruthy();
    });

    test("an alarm with no action watches the dead-letter queue", () => {
        const rules = byType("AWS::Events::Rule").filter(([id]) =>
            id.startsWith("MirisUploadPipelineMirisUploadExecutionEndedRule")
        );
        const [queueId] = rules[0][1].Properties.Targets[0].DeadLetterConfig.Arn["Fn::GetAtt"];
        const alarms = byType("AWS::CloudWatch::Alarm").filter(([, a]) =>
            JSON.stringify(a.Properties.Dimensions ?? []).includes(queueId)
        );
        expect(alarms).toHaveLength(1);
        const [, alarm] = alarms[0];
        expect(alarm.Properties).toMatchObject({
            MetricName: "ApproximateNumberOfMessagesVisible",
            Namespace: "AWS/SQS",
            Threshold: 0,
            ComparisonOperator: "GreaterThanThreshold",
            TreatMissingData: "notBreaching",
        });
        expect(alarm.Properties.AlarmName).toMatch(/-mirisUploadEndRuleDLQ$/);
        expect(alarm.Properties.AlarmActions).toBeUndefined();
    });

    test("an event pipelineEnd fails to handle reaches the same dead-letter queue", () => {
        // EventBridge invokes pipelineEnd asynchronously, so its DeadLetterConfig covers only events it
        // could not deliver; a delivered event that pipelineEnd fails on goes to the async failure
        // destination, which must be the queue the alarm watches.
        const rules = byType("AWS::Events::Rule").filter(([id]) =>
            id.startsWith("MirisUploadPipelineMirisUploadExecutionEndedRule")
        );
        const [queueId] = rules[0][1].Properties.Targets[0].DeadLetterConfig.Arn["Fn::GetAtt"];
        const [endId] = functionOf("pipelineEnd.lambda_handler");
        const configs = byType("AWS::Lambda::EventInvokeConfig").filter(
            ([, c]) => c.Properties.FunctionName?.Ref === endId
        );
        expect(configs).toHaveLength(1);
        const [, config] = configs[0];
        expect(config.Properties.MaximumRetryAttempts).toBe(2);
        expect(config.Properties.DestinationConfig.OnFailure.Destination["Fn::GetAtt"]).toEqual([
            queueId,
            "Arn",
        ]);
        const sends = statementsOf(lambdaRoleId("pipelineEnd.lambda_handler")).filter((s) =>
            actionsOf(s).includes("sqs:SendMessage")
        );
        expect(JSON.stringify(sends)).toContain(queueId);
    });
});

describe("Miris upload auxiliary-bucket grants", () => {
    const CLAIM_OBJECTS = "${AUX}/locks/miris-upload/*";

    /** A resource rendered as text, with the auxiliary bucket's ARN as ${AUX}. */
    const render = (value: any): string => {
        if (typeof value === "string") return value;
        if (Array.isArray(value)) return value.map(render).join("");
        if (value?.["Fn::Join"]) return value["Fn::Join"][1].map(render).join(value["Fn::Join"][0]);
        if (value?.["Fn::GetAtt"]) {
            const [id, attribute] = value["Fn::GetAtt"];
            return id === auxBucketId() && attribute === "Arn"
                ? "${AUX}"
                : `\${${id}.${attribute}}`;
        }
        return JSON.stringify(value);
    };

    /** Each S3 statement of the handler's role that names the auxiliary bucket, normalized. */
    const auxStatements = (handler: string) =>
        statementsOf(lambdaRoleId(handler))
            .map((s) => ({
                actions: actionsOf(s)
                    .filter((a) => a.startsWith("s3:"))
                    .sort(),
                resources: [s.Resource].flat().map(render).sort(),
                condition: s.Condition,
            }))
            .filter((s) => s.actions.length > 0 && s.resources.some((r) => r.includes("${AUX}")))
            .sort((a, b) => JSON.stringify(a).localeCompare(JSON.stringify(b)));

    const claimObjects = (actions: string[]) => ({
        actions,
        resources: [CLAIM_OBJECTS],
        condition: undefined,
    });
    const readDelete = claimObjects(["s3:DeleteObject", "s3:GetObject"]);
    const nestedLocationsObject = (actions: string[]) => ({
        actions,
        resources: [`\${AUX}/${MIRIS_NESTED_LOCATIONS_OBJECT_KEYS}`],
        condition: undefined,
    });

    test.each([
        [
            "mirisUploadGate",
            [
                claimObjects(["s3:GetObject", "s3:PutObject"]),
                nestedLocationsObject(["s3:GetObject"]),
            ],
        ],
        ["openPipeline", [readDelete]],
        ["vamsExecuteMirisUpload", [readDelete, nestedLocationsObject(["s3:PutObject"])]],
        [
            "pipelineEnd",
            [
                readDelete,
                {
                    actions: ["s3:ListBucket"],
                    resources: ["${AUX}"],
                    condition: { StringLike: { "s3:prefix": ["locks/miris-upload/*"] } },
                },
                // A successful run marks its claim completed.
                claimObjects(["s3:PutObject"]),
            ],
        ],
    ])(
        "%s touches the auxiliary bucket only under the claim prefix and the runs' nested-locations object",
        (stem, expected) => {
            expect(auxStatements(`${stem}.lambda_handler`)).toEqual(expected);
        }
    );

    test("no Lambda can delete an object version or delete with a wildcard action", () => {
        for (const stem of HANDLER_STEMS) {
            const actions = statementsOf(lambdaRoleId(`${stem}.lambda_handler`)).flatMap(actionsOf);
            expect([stem, actions.filter((a) => /^s3:DeleteObject(Version|\*)/.test(a))]).toEqual([
                stem,
                [],
            ]);
        }
    });
});

describe("Miris upload Lambda environment", () => {
    test("the construct Lambda reads the add-on settings; three Lambdas get the extensions", () => {
        const miris = harness.config.app.addons.useMirisStreaming;
        expect(envOf("constructPipeline.lambda_handler")).toEqual(
            expect.objectContaining({
                MIRIS_API_BASE_URL: miris.mirisApiBaseUrl,
                MIRIS_API_KEY_SECRET_ARN: MIRIS_TEST_SECRET_ARN,
                MIRIS_UPLOAD_TASK_TIMEOUT_SECONDS: String(miris.upload.taskTimeoutSeconds),
                MIRIS_UPLOAD_MAX_ASSET_SIZE_BYTES: String(miris.upload.maxAssetSizeBytes),
            })
        );
        for (const stem of ["mirisUploadGate", "openPipeline", "constructPipeline"]) {
            expect(envOf(`${stem}.lambda_handler`).ALLOWED_INPUT_FILEEXTENSIONS).toBe(
                miris.upload.triggerExtensions
            );
        }
    });

    test("vamsExecute names the open and gate Lambdas and the asset table, and no cross-Region list", () => {
        const env = envOf("vamsExecuteMirisUpload.lambda_handler");
        const [openId] = functionOf("openPipeline.lambda_handler");
        const [gateId] = functionOf("mirisUploadGate.lambda_handler");
        const tableId = Object.keys(template.findResources("AWS::DynamoDB::Table"))[0];
        expect(env.OPEN_PIPELINE_FUNCTION_NAME).toEqual({ Ref: openId });
        expect(env.MIRIS_UPLOAD_GATE_FUNCTION_NAME).toEqual({ Ref: gateId });
        expect(env.ASSET_STORAGE_TABLE_NAME).toEqual({ Ref: tableId });
        // The pipeline runs same-Region only; the handler refuses a remote input itself.
        expect(env.CROSS_REGION_S3_ENDPOINT_REGIONS).toBeUndefined();
        // The quarantine block is off in this harness, so the compliance state is not read.
        expect(env.COMPLIANCE_QUARANTINE_BLOCKS_DOWNLOAD).toBeUndefined();
        expect(env.COMPLIANCE_ASSET_STATE_STORAGE_TABLE_NAME).toBeUndefined();
    });

    test.each(HANDLER_STEMS)(
        "every os.environ[...] key %s.py reads at import is set by its builder",
        (stem) => {
            const source = fs.readFileSync(
                path.join(PIPELINE_DIR, "lambda", `${stem}.py`),
                "utf-8"
            );
            const required = Array.from(source.matchAll(/os\.environ\["([A-Z_]+)"\]/g))
                .map((m) => m[1])
                // Set by the Lambda runtime.
                .filter((key) => key !== "AWS_REGION");
            const env = envOf(`${stem}.lambda_handler`);
            for (const key of required) {
                expect([stem, key, key in env]).toEqual([stem, key, true]);
            }
        }
    );
});

describe("Miris upload registration", () => {
    let registration: Template;

    beforeAll(() => {
        const h = makeMirisUploadHarness("MirisUploadRegistrationStack", {
            mutate: (c) => {
                c.app.addons.useMirisStreaming.upload.autoRegisterWithVAMS = true;
                c.app.addons.useMirisStreaming.upload.autoRegisterAutoTriggerOnFileUpload = false;
            },
        });
        registration = Template.fromStack(h.stack);
    });

    test("registers the bundle under the pipeline id the bundle's trigger names", () => {
        // Control: registration is off in the harness default.
        expect(template.findResources("AWS::CloudFormation::CustomResource")).toEqual({});
        const resourcesByType = Object.values(
            registration.findResources("AWS::CloudFormation::CustomResource")
        ) as any[];
        expect(resourcesByType).toHaveLength(1);
        const props = resourcesByType[0].Properties;
        expect(JSON.parse(props.idOverrides)).toEqual({
            pipelineId: "miris-upload",
            workflowId: "miris-upload",
        });
        expect(props.triggerEnabled).toBe("false");
        // The workflow task times out with the claim's stale window, which the override follows.
        const executionSeconds = parseAsl(singleStateMachine(template)).TimeoutSeconds;
        expect(JSON.parse(props.executionConfigOverrides)).toEqual({
            taskTimeout: String(executionSeconds + MIRIS_UPLOAD_END_REPORT_MARGIN_SECONDS),
        });

        const workflow = JSON.parse(
            fs.readFileSync(path.join(PIPELINE_DIR, "vamsSchema", "workflow.json"), "utf-8")
        );
        const composites = workflow.triggers.flatMap((t: any) =>
            Object.keys(t.defaultTemplateIds ?? {})
        );
        expect(composites).toContain("GLOBAL:miris-upload");
    });

    test("the bundle's own task timeout is the window of the default configuration", () => {
        // A registration made without CDK's override (by hand, or from a copy of the bundle) keeps the
        // bundle value, so it is the default configuration's window rather than a much longer wait.
        const commercial = JSON.parse(
            fs.readFileSync(
                path.join(__dirname, "../../config/config.template.commercial.json"),
                "utf-8"
            )
        );
        const defaultTaskTimeout =
            commercial.app.addons.useMirisStreaming.upload.taskTimeoutSeconds;
        const pipeline = JSON.parse(
            fs.readFileSync(path.join(PIPELINE_DIR, "vamsSchema", "pipeline.json"), "utf-8")
        );
        expect(pipeline.executionConfig.taskTimeout).toBe(
            String(
                defaultTaskTimeout +
                    MIRIS_UPLOAD_CONTAINER_OVERHEAD_SECONDS +
                    MIRIS_UPLOAD_ORCHESTRATION_MARGIN_SECONDS +
                    MIRIS_UPLOAD_END_REPORT_MARGIN_SECONDS
            )
        );
    });
});
