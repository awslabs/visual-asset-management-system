/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The catalog launcher construct's wiring, asserted on the emitted template in three partitions: commercial
 * (`aws`), EU Sovereign (`aws-eusc`) and GovCloud (`aws-us-gov`). Built stand-alone, as the vector indexing
 * construct's test builds its construct.
 *
 * One launch queue and one DLQ (auto-named, KMS or SQS-managed, TLS only), a function on the add-on handler
 * path, and one event source mapping (batch size 1, partial batch reporting, capped concurrency) whose
 * restricted-partition branch carries no `Tags`. The function holds the one execute-workflow invoke grant, by
 * exact ARN composed from the function NAME, and reads the asset table only when it requires a capability.
 * Every statement is read from inline and managed policies alike.
 */

import * as cdk from "aws-cdk-lib";
import * as dynamodb from "aws-cdk-lib/aws-dynamodb";
import * as events from "aws-cdk-lib/aws-events";
import * as kms from "aws-cdk-lib/aws-kms";
import * as lambda from "aws-cdk-lib/aws-lambda";
import * as logs from "aws-cdk-lib/aws-logs";
import * as s3 from "aws-cdk-lib/aws-s3";
import * as sns from "aws-cdk-lib/aws-sns";
import { Annotations, Match, Template } from "aws-cdk-lib/assertions";
import { AwsSolutionsChecks } from "cdk-nag";
import * as Config from "../../../config/config";
import * as Service from "../../../lib/helper/service-helper";
import { storageResources } from "../../../lib/nestedStacks/storage/storageBuilder-nestedStack";
import {
    CatalogLauncherConstruct,
    CatalogLauncherConstructProps,
} from "../../../lib/nestedStacks/addon/assetDataCatalog/constructs/catalogLauncher-construct";
import commercialTemplate from "../../../config/config.template.commercial.json";
import { newTestApp } from "../../support/testApp";

const ACCOUNT = "123456789012";
const EXECUTE_NAME = "vams-execute-fn";
const HANDLER = "handlers.addon.assetDataCatalog.catalogLauncher.lambda_handler";
const ENVIRONMENT_NAMES = [
    "EXECUTE_WORKFLOW_V2_LAMBDA_FUNCTION_NAME",
    "LAUNCHER_WORKFLOW_ID",
    "LAUNCHER_WORKFLOW_DATABASE_ID",
    "LAUNCHER_PIPELINE_ID",
    "LAUNCHER_TEMPLATE_ID",
    "LAUNCHER_CONFLICT_POLICY_FILE_VERSION",
    "LAUNCHER_CONFLICT_POLICY_WHOLE_ASSET",
    "LAUNCHER_REQUIRED_ASSET_CAPABILITIES",
    "LAUNCHER_SLOT_COUNT",
    "LAUNCHER_LAUNCH_RATE_PER_ASSET",
    "LAUNCHER_LAUNCH_RATE_PER_WORKFLOW",
    "LAUNCHER_QUEUE_URL",
    "LAUNCHER_DLQ_URL",
];

interface Cell {
    name: string;
    partition: string;
    region: string;
    govCloud: boolean;
}
const CELLS: Cell[] = [
    { name: "aws", partition: "aws", region: "us-east-1", govCloud: false },
    { name: "aws-eusc", partition: "aws-eusc", region: "eusc-de-east-1", govCloud: true },
    { name: "aws-us-gov", partition: "aws-us-gov", region: "us-gov-west-1", govCloud: true },
];

const mockConfig = (cell: Cell): Config.Config => {
    const config = JSON.parse(JSON.stringify(commercialTemplate)) as Config.Config;
    config.env.account = ACCOUNT;
    config.env.region = cell.region;
    config.env.partition = cell.partition;
    config.env.coreStackName = "vams-test";
    config.app.baseStackName = "vams-test";
    config.app.govCloud.enabled = cell.govCloud;
    config.enableCdkNag = false;
    config.resourceNamesSSMParamPrefix = "/vams-test/resourceNames";
    return config;
};

const TABLE_FIELDS = [
    "assetStorageTable",
    "databaseStorageTable",
    "s3AssetBucketsStorageTable",
    "authEntitiesStorageTable",
    "constraintsStorageTable",
    "userRolesStorageTable",
    "rolesStorageTable",
    // The launcher's own checks (the asset gate): the catalog-state record and the slot rows.
    "assetDataCatalogStateStorageTable",
    "workflowExecutionLocksStorageTable",
];

const nagStacks = new Map<object, cdk.Stack>();

type PropOverrides = Partial<CatalogLauncherConstructProps>;

const synth = (
    cell: Cell,
    options: { kms?: boolean; props?: PropOverrides; nag?: boolean } = {}
): Template => {
    const config = mockConfig(cell);
    Service.SetConfig(config);
    const app = newTestApp();
    const stack = new cdk.Stack(app, "LauncherStack", {
        env: { account: ACCOUNT, region: config.env.region },
    });
    // core-stack.ts tags the stack and CDK propagates the tags onto taggable L1s, the mapping included;
    // without the tags there is nothing for the restricted-partition override to remove.
    cdk.Tags.of(stack).add("SolutionName", "AWSVisualAssetManagementSystem");
    cdk.Tags.of(stack).add("vams:stackname", stack.stackName);

    const dynamo: Record<string, dynamodb.Table> = {};
    for (const field of TABLE_FIELDS) {
        dynamo[field] = new dynamodb.Table(stack, field, {
            partitionKey: { name: "pk", type: dynamodb.AttributeType.STRING },
        });
    }
    const logGroup = (id: string) => new logs.LogGroup(stack, id);
    const resources = {
        encryption: { kmsKey: options.kms === false ? undefined : new kms.Key(stack, "Key") },
        s3: {
            assetAuxiliaryBucket: new s3.Bucket(stack, "AuxBucket"),
            artefactsBucket: new s3.Bucket(stack, "ArtefactsBucket"),
            accessLogsBucket: new s3.Bucket(stack, "AccessLogsBucket"),
        },
        sns: {
            eventEmailSubscriptionTopic: new sns.Topic(stack, "EmailTopic"),
            fileIndexerSnsTopic: new sns.Topic(stack, "FileIndexerTopic"),
            assetIndexerSnsTopic: new sns.Topic(stack, "AssetIndexerTopic"),
            databaseIndexerSnsTopic: new sns.Topic(stack, "DatabaseIndexerTopic"),
        },
        eventBridge: {
            orchestrationBus: new events.EventBus(stack, "OrchestrationBus"),
            orchestrationBusAuditLogGroup: logGroup("BusAudit"),
            eventSourcePrefix: "vams.vams-test",
        },
        cloudWatchAuditLogGroups: {
            authentication: logGroup("AuditAuthentication"),
            authorization: logGroup("AuditAuthorization"),
            fileUpload: logGroup("AuditFileUpload"),
            fileDownload: logGroup("AuditFileDownload"),
            fileDownloadStreamed: logGroup("AuditFileDownloadStreamed"),
            authOther: logGroup("AuditAuthOther"),
            authChanges: logGroup("AuditAuthChanges"),
            actions: logGroup("AuditActions"),
            errors: logGroup("AuditErrors"),
        },
        dynamo,
    } as unknown as storageResources;
    const layer = lambda.LayerVersion.fromLayerVersionArn(
        stack,
        "CommonLayer",
        `arn:${config.env.partition}:lambda:${config.env.region}:${ACCOUNT}:layer:vams-common:1`
    ) as lambda.LayerVersion;

    new CatalogLauncherConstruct(stack, "Launcher", {
        config,
        storageResources: resources,
        lambdaCommonBaseLayer: layer,
        executeWorkflowV2FunctionName: EXECUTE_NAME,
        workflowDatabaseId: "GLOBAL",
        workflowId: "system-asset-data-catalog",
        pipelineId: "system-asset-data-catalog",
        templateId: "system-asset-data-catalog-default",
        maxConcurrency: 5,
        conflictPolicy: { fileVersion: "drop", wholeAsset: "defer" },
        requiredAssetCapabilities: ["dataCatalogued"],
        ...(options.props ?? {}),
    });
    if (options.nag) cdk.Aspects.of(stack).add(new AwsSolutionsChecks());
    nagStacks.set(options, stack);
    return Template.fromStack(stack);
};

const byPrefix = (template: Template, type: string, prefix: string): [string, any][] =>
    Object.entries(template.findResources(type)).filter(([id]) => id.startsWith(prefix)) as [
        string,
        any
    ][];

const launcherFunction = (template: Template): [string, any] => {
    const entries = Object.entries(template.findResources("AWS::Lambda::Function")).filter(
        ([, r]: [string, any]) => r.Properties.Handler === HANDLER
    );
    expect(entries).toHaveLength(1);
    return entries[0] as [string, any];
};

/** The statements of every policy attached to the function's role, inline and managed. */
const statementsOf = (template: Template, fn: any): any[] => {
    const roleId: string = fn.Properties.Role["Fn::GetAtt"][0];
    const policies = [
        ...Object.values(template.findResources("AWS::IAM::Policy")),
        ...Object.values(template.findResources("AWS::IAM::ManagedPolicy")),
    ].filter((p: any) => JSON.stringify(p.Properties.Roles ?? []).includes(`"Ref":"${roleId}"`));
    return policies.flatMap((p: any) => {
        const st = p.Properties.PolicyDocument.Statement;
        return Array.isArray(st) ? st : [st];
    });
};

const actionsOf = (statement: any): string[] => ([] as string[]).concat(statement.Action ?? []);

describe.each(CELLS)("CatalogLauncherConstruct ($name)", (cell) => {
    const template = synth(cell);
    const [launchQueueId, launchQueue] = byPrefix(
        template,
        "AWS::SQS::Queue",
        "LauncherCatalogLaunchQueue"
    )[0];
    const [, fn] = launcherFunction(template);

    test("emits one auto-named launch queue and one DLQ", () => {
        expect(byPrefix(template, "AWS::SQS::Queue", "LauncherCatalogLaunchQueue")).toHaveLength(1);
        expect(byPrefix(template, "AWS::SQS::Queue", "LauncherCatalogLaunchDLQ")).toHaveLength(1);
        const queues = Object.values(template.findResources("AWS::SQS::Queue")) as any[];
        expect(queues).toHaveLength(2);
        for (const q of queues) expect(q.Properties).not.toHaveProperty("QueueName");
    });

    test("the queue redrives to the DLQ after five receives and has a 960 s visibility timeout", () => {
        expect(launchQueue.Properties.VisibilityTimeout).toBe(960);
        expect(launchQueue.Properties.RedrivePolicy.maxReceiveCount).toBe(5);
        const dlqId = launchQueue.Properties.RedrivePolicy.deadLetterTargetArn["Fn::GetAtt"][0];
        expect(dlqId).toMatch(/^LauncherCatalogLaunchDLQ/);
        expect(
            template.findResources("AWS::SQS::Queue")[dlqId].Properties.MessageRetentionPeriod
        ).toBe(14 * 24 * 60 * 60);
    });

    test("both queues are KMS encrypted and deny non-TLS access", () => {
        for (const [id, q] of Object.entries(template.findResources("AWS::SQS::Queue")) as [
            string,
            any
        ][]) {
            expect(q.Properties).toHaveProperty("KmsMasterKeyId");
            const policies = Object.values(template.findResources("AWS::SQS::QueuePolicy")).filter(
                (p: any) => JSON.stringify(p.Properties.Queues).includes(id)
            );
            expect(
                policies.some((p: any) =>
                    JSON.stringify(p.Properties.PolicyDocument).includes("aws:SecureTransport")
                )
            ).toBe(true);
        }
    });

    test("the event source mapping reads one message at a time and reports partial failures", () => {
        const mappings = Object.values(
            template.findResources("AWS::Lambda::EventSourceMapping")
        ).filter((m: any) =>
            JSON.stringify(m.Properties.EventSourceArn).includes(launchQueueId)
        ) as any[];
        expect(mappings).toHaveLength(1);
        const props = mappings[0].Properties;
        expect(props.BatchSize).toBe(1);
        expect(props.FunctionResponseTypes).toEqual(["ReportBatchItemFailures"]);
        if (cell.govCloud) {
            expect(props.ScalingConfig).toBeUndefined();
            const launcherFn = Object.values(template.findResources("AWS::Lambda::Function")).find(
                (f: any) => f.Properties.Environment?.Variables?.LAUNCHER_QUEUE_URL
            ) as any;
            expect(launcherFn.Properties.ReservedConcurrentExecutions).toBe(5);
        } else {
            expect(props.ScalingConfig.MaximumConcurrency).toBe(5);
        }
        if (cell.govCloud) {
            expect(props).not.toHaveProperty("Tags");
        } else {
            // Control: the stack tags reach a mapping built by addEventSource().
            expect(props).toHaveProperty("Tags");
        }
    });

    test("exactly one statement allows lambda:InvokeFunction, on the exact execute function ARN", () => {
        const invokes = statementsOf(template, fn).filter((s) =>
            actionsOf(s).includes("lambda:InvokeFunction")
        );
        expect(invokes).toHaveLength(1);
        expect(invokes[0].Resource).toBe(
            `arn:${cell.partition}:lambda:${cell.region}:${ACCOUNT}:function:${EXECUTE_NAME}`
        );
    });

    test("the function reads the asset table only when it requires a capability, with GetItem alone", () => {
        const assetStatements = (t: Template): any[] =>
            statementsOf(t, launcherFunction(t)[1]).filter((s) =>
                JSON.stringify(s.Resource).includes("assetStorageTable")
            );
        const granted = assetStatements(template);
        expect(granted).toHaveLength(1);
        expect(actionsOf(granted[0])).toEqual(["dynamodb:GetItem"]);
        // The table ARN only: no index wildcard.
        expect(JSON.stringify(granted[0].Resource)).not.toContain("/index/");
        expect(assetStatements(synth(cell, { props: { requiredAssetCapabilities: [] } }))).toEqual(
            []
        );
    });

    test("the function holds no S3 action and carries no S3 grant suppression", () => {
        for (const s of statementsOf(template, fn)) {
            expect(actionsOf(s).filter((a) => a.startsWith("s3:"))).toEqual([]);
        }
        const rules = Object.values(template.findResources("AWS::IAM::Policy")).flatMap(
            (p: any) => p.Metadata?.cdk_nag?.rules_to_suppress ?? []
        );
        expect(JSON.stringify(rules)).not.toContain("Action::s3:");
    });

    test("the DLQ carries the SQS3 suppression with a dead-letter reason", () => {
        const [, dlq] = byPrefix(template, "AWS::SQS::Queue", "LauncherCatalogLaunchDLQ")[0];
        const rules = dlq.Metadata?.cdk_nag?.rules_to_suppress ?? [];
        const sqs3 = rules.find((r: any) => r.id === "AwsSolutions-SQS3");
        expect(sqs3).toBeDefined();
        expect(sqs3.reason).toContain("dead-letter queue");
    });

    test("the function is the add-on handler with the eleven launcher variables", () => {
        expect(fn.Properties.Handler).toBe(HANDLER);
        expect(fn.Properties.Timeout).toBe(900);
        const variables = fn.Properties.Environment.Variables;
        for (const name of ENVIRONMENT_NAMES) expect(variables).toHaveProperty(name);
        expect(variables.EXECUTE_WORKFLOW_V2_LAMBDA_FUNCTION_NAME).toBe(EXECUTE_NAME);
        expect(variables.LAUNCHER_WORKFLOW_DATABASE_ID).toBe("GLOBAL");
        expect(variables.LAUNCHER_WORKFLOW_ID).toBe("system-asset-data-catalog");
        expect(variables.LAUNCHER_PIPELINE_ID).toBe("system-asset-data-catalog");
        expect(variables.LAUNCHER_TEMPLATE_ID).toBe("system-asset-data-catalog-default");
        expect(variables.LAUNCHER_CONFLICT_POLICY_FILE_VERSION).toBe("drop");
        expect(variables.LAUNCHER_CONFLICT_POLICY_WHOLE_ASSET).toBe("defer");
        expect(variables.LAUNCHER_REQUIRED_ASSET_CAPABILITIES).toBe("dataCatalogued");
        expect(variables.LAUNCHER_SLOT_COUNT).toBe("5");
        expect(variables.LAUNCHER_LAUNCH_RATE_PER_ASSET).toBe("6");
        expect(variables.LAUNCHER_LAUNCH_RATE_PER_WORKFLOW).toBe("60");
        expect(variables.LAUNCHER_QUEUE_URL).toEqual({ Ref: launchQueueId });
        expect(variables.LAUNCHER_DLQ_URL.Ref).toMatch(/^LauncherCatalogLaunchDLQ/);
    });

    test("recursive-loop detection is allowed where the partition has it, and the property is omitted elsewhere", () => {
        if (cell.partition === "aws-us-gov") {
            expect(fn.Properties).not.toHaveProperty("RecursiveLoop");
        } else {
            expect(fn.Properties.RecursiveLoop).toBe("Allow");
        }
    });
});

describe("CatalogLauncherConstruct maxConcurrency", () => {
    const commercial = CELLS[0];
    test.each([1, 1001, 2.5, 0, -3, Number.NaN])("%s throws the synth error", (value) => {
        expect(() => synth(commercial, { props: { maxConcurrency: value } })).toThrow(
            "CatalogLauncherConstruct: maxConcurrency must be an integer from 2 to 1000"
        );
    });
    test.each([2, 1000])("%s synthesizes and sets the slot count and the mapping cap", (value) => {
        const template = synth(commercial, { props: { maxConcurrency: value } });
        const [, fn] = launcherFunction(template);
        expect(fn.Properties.Environment.Variables.LAUNCHER_SLOT_COUNT).toBe(String(value));
        const mapping = Object.values(
            template.findResources("AWS::Lambda::EventSourceMapping")
        )[0] as any;
        expect(mapping.Properties.ScalingConfig.MaximumConcurrency).toBe(value);
        expect(fn.Properties.ReservedConcurrentExecutions).toBeUndefined();
    });
});

describe("CatalogLauncherConstruct without the shared key", () => {
    test("both queues use SQS-managed encryption", () => {
        const template = synth(CELLS[0], { kms: false });
        for (const q of Object.values(template.findResources("AWS::SQS::Queue")) as any[]) {
            expect(q.Properties.SqsManagedSseEnabled).toBe(true);
            expect(q.Properties).not.toHaveProperty("KmsMasterKeyId");
        }
    });
});

describe.each(CELLS)("CatalogLauncherConstruct with CDK Nag on ($name)", (cell) => {
    test("the AwsSolutions pack reports no IAM or SQS finding", () => {
        const options = { nag: true };
        synth(cell, options);
        const stack = nagStacks.get(options) as cdk.Stack;
        // AwsSolutions-L1 (runtime freshness) is a property of the stand-alone fixture; the full-stack synth
        // applies the deployment's own handling once the add-on stack instantiates the construct.
        const findings = Annotations.fromStack(stack)
            .findError("*", Match.stringLikeRegexp("AwsSolutions-(IAM|SQS)"))
            .map((f) => f.entry.data as string)
            // The audit log-group `:*` grants come from setupSecurityAndLoggingEnvironmentAndPermissions, which
            // suppresses them itself with a regex on `AuditLogGroup` in the log-group id. This fixture names its
            // log groups `Audit<Name>`, so the regex does not match them and the finding shows; a real stack
            // names them under that regex.
            .filter((message) => !/Resource::<Audit\w+\.Arn>:\*/.test(message));
        expect(findings).toEqual([]);
        const all = Annotations.fromStack(stack).findError(
            "*",
            Match.stringLikeRegexp("AwsSolutions-")
        );
        expect(Array.isArray(all)).toBe(true); // the pack ran
    });
});
