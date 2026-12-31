/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The uploadSession workflow trigger (#2933) in the synthesized templates. With upload sessions on, a standing
 * rule delivers the session completion event to the trigger dispatcher's own queue, the queue policy admits
 * that rule and no other, and the dispatcher's role gains two exact grants: UpdateItem on the asset uploads
 * table (the launch claim on the session head) and Query on the session files table. With upload sessions
 * off, none of those exist.
 */

import {
    Resource,
    SynthResult,
    TemplateName,
    actionsOf,
    resourcesOf,
    statementsOf,
    synthTemplate,
} from "../support/templateSynth";

import * as fs from "fs";
import * as path from "path";
import {
    UPLOAD_SESSION_DISPATCH_METRIC_NAMESPACE,
    UPLOAD_SESSION_FILES_NOT_LAUNCHED_METRIC,
} from "../../lib/lambdaBuilder/workflowFunctions";
import { buildTemplateConfig } from "../support/templateSynth";

jest.setTimeout(900_000);

const notLaunchedAlarms = (s: SynthResult): Resource[] =>
    s.where(
        "AWS::CloudWatch::Alarm",
        (r) => r.properties.MetricName === UPLOAD_SESSION_FILES_NOT_LAUNCHED_METRIC
    );

const TEMPLATES: TemplateName[] = ["commercial", "govcloud", "eusovereign"];
const DISPATCH_HANDLER = "handlers.workflows.sfn.workflowTriggerDispatch.lambda_handler";
const COMPLETED = "uploadSession.completed";

const off = (c: any) => {
    c.app.uploadSessions.enabled = false;
};
const kmsOn = (c: any) => {
    c.app.useKmsCmkEncryption.enabled = true;
};

const dispatcher = (s: SynthResult): Resource =>
    s
        .ofType("AWS::Lambda::Function")
        .find((r) => SynthResult.flatten(r.properties.Handler) === DISPATCH_HANDLER)!;

const TRIGGER_SERVICE_HANDLER = "handlers.workflows.workflowTriggerService.lambda_handler";
const triggerService = (s: SynthResult): Resource =>
    s
        .ofType("AWS::Lambda::Function")
        .find((r) => SynthResult.flatten(r.properties.Handler) === TRIGGER_SERVICE_HANDLER)!;
const sessionsFlag = (s: SynthResult): unknown =>
    triggerService(s).properties.Environment?.Variables?.UPLOAD_SESSIONS_ENABLED;

const sessionRules = (s: SynthResult): Resource[] =>
    s
        .ofType("AWS::Events::Rule")
        .filter((r) => JSON.stringify(r.properties.EventPattern ?? {}).includes(COMPLETED));

const eventsStatements = (s: SynthResult): any[] =>
    s
        .ofType("AWS::SQS::QueuePolicy")
        .filter((p) => p.logicalId.startsWith("WorkflowTriggerDispatchQueuePolicy"))
        .flatMap((p) => p.properties.PolicyDocument.Statement as any[])
        .filter((st) => JSON.stringify(st.Principal?.Service) === '"events.amazonaws.com"');

const tableGrants = (s: SynthResult, fun: Resource, action: string): any[] =>
    statementsOf(s, fun).filter(
        (st) => st.Effect === "Allow" && actionsOf(st).includes(`dynamodb:${action}`)
    );

describe.each(TEMPLATES)("upload session trigger (%s), upload sessions on", (name) => {
    let synth: SynthResult;
    beforeAll(() => {
        synth = synthTemplate(name, { nag: true });
    });

    test("an alarm watches the files a trigger did not launch, on the dispatcher's own metric", () => {
        const alarms = notLaunchedAlarms(synth);
        expect(alarms).toHaveLength(1);
        const p = alarms[0].properties;
        expect(p.Namespace).toBe(UPLOAD_SESSION_DISPATCH_METRIC_NAMESPACE);
        expect(p.Statistic).toBe("Sum");
        expect(p.Period).toBe(300);
        expect(p.Threshold).toBe(0);
        expect(p.ComparisonOperator).toBe("GreaterThanThreshold");
        expect(p.TreatMissingData).toBe("notBreaching");
        // The Deployment dimension the backend writes: the first segment of the resource-name prefix.
        const config = buildTemplateConfig(name);
        expect(p.Dimensions).toEqual([
            { Name: "Deployment", Value: `${config.name}-${config.app.baseStackName}` },
        ]);
    });

    test("the trigger service knows the feature is on, so it saves an uploadSession trigger", () => {
        expect(triggerService(synth)).toBeDefined();
        expect(sessionsFlag(synth)).toBe("true");
    });

    test("one rule delivers the completion event from this deployment's session source", () => {
        const rules = sessionRules(synth);
        expect(rules).toHaveLength(1);
        const pattern = rules[0].properties.EventPattern;
        expect(pattern["detail-type"]).toEqual([COMPLETED]);
        expect(JSON.stringify(pattern.source)).toContain(".uploadSession.");
        expect(JSON.stringify(pattern.source)).toContain("prefix");
        expect(rules[0].properties.Targets).toHaveLength(1);
    });

    test("the rule targets the dispatcher's queue, and the queue admits each rule by its own ARN", () => {
        const targetArn = JSON.stringify(sessionRules(synth)[0].properties.Targets[0].Arn);
        expect(targetArn).toContain("WorkflowTriggerDispatchQueue");
        const statements = eventsStatements(synth);
        // The file upload rule and the session rule.
        expect(statements).toHaveLength(2);
        for (const statement of statements) {
            expect(statement.Condition.ArnEquals["aws:SourceArn"]).toBeDefined();
            expect(statement.Condition.StringEquals["aws:SourceAccount"]).toBeDefined();
        }
        const sourceArns = statements.map((st) =>
            JSON.stringify(st.Condition.ArnEquals["aws:SourceArn"])
        );
        expect(new Set(sourceArns).size).toBe(2);
        expect(sourceArns.some((arn) => arn.includes("WorkflowUploadSessionTriggerRule"))).toBe(
            true
        );
    });

    test("the dispatcher claims on the uploads table and queries the files table, and no more", () => {
        const fun = dispatcher(synth);
        const updates = tableGrants(synth, fun, "UpdateItem").filter((st) =>
            JSON.stringify(st.Resource).includes("AssetUploadsStorageTable")
        );
        expect(updates).toHaveLength(1);
        expect(actionsOf(updates[0])).toEqual(["dynamodb:UpdateItem"]);
        expect(resourcesOf(updates[0]).join()).not.toContain("*");

        const queries = tableGrants(synth, fun, "Query").filter((st) =>
            JSON.stringify(st.Resource).includes("UploadSessionFilesStorageTable")
        );
        expect(queries).toHaveLength(1);
        expect(actionsOf(queries[0])).toEqual(["dynamodb:Query"]);
        // CDK merges the Query statements of one role; a wildcard may only be the index path of a table.
        expect(
            resourcesOf(queries[0]).filter((r) => r.includes("*") && !r.endsWith("/index/*"))
        ).toEqual([]);

        // Nothing else of either table: no read of the head, no write of a file item, no delete.
        const touching = statementsOf(synth, fun).filter(
            (st) =>
                st.Effect === "Allow" &&
                /AssetUploadsStorageTable|UploadSessionFilesStorageTable/.test(
                    JSON.stringify(st.Resource)
                )
        );
        expect(touching.flatMap((st) => actionsOf(st)).sort()).toEqual([
            "dynamodb:Query",
            "dynamodb:UpdateItem",
        ]);
    });

    test("the dispatcher may look up a launch by its execution group, on the group index only", () => {
        const fun = dispatcher(synth);
        const lookups = tableGrants(synth, fun, "Query").filter((st) =>
            JSON.stringify(st.Resource).includes("WorkflowExecutionsStorageTableV2")
        );
        expect(lookups).toHaveLength(1);
        expect(actionsOf(lookups[0])).toEqual(["dynamodb:Query"]);
        expect(resourcesOf(lookups[0]).join()).toContain("/index/*");
    });

    test("the dispatcher still has its file upload wiring", () => {
        const rules = synth
            .ofType("AWS::Events::Rule")
            .filter((r) =>
                JSON.stringify(r.properties.EventPattern ?? {}).includes("asset.file.uploaded")
            );
        expect(rules).toHaveLength(1);
    });

    test("no CDK Nag finding comes from the trigger", () => {
        const findings = synth.errors.filter(
            (e) =>
                !/AwsSolutions-COG8/.test(e.message) &&
                /WorkflowTriggerDispatch|UploadSessionTrigger/.test(e.message)
        );
        expect(findings).toEqual([]);
    });
});

describe.each(TEMPLATES)("upload session trigger (%s), upload sessions off", (name) => {
    let synth: SynthResult;
    beforeAll(() => {
        synth = synthTemplate(name, { mutate: off, mutateKey: "uploadSessionsOffTrigger" });
    });

    test("the trigger service does not carry the flag, so it refuses to save an uploadSession trigger", () => {
        expect(triggerService(synth)).toBeDefined();
        expect(sessionsFlag(synth)).toBeUndefined();
    });

    test("there is no files-not-launched alarm", () => {
        expect(notLaunchedAlarms(synth)).toEqual([]);
    });

    test("there is no session rule and the queue admits only the file upload rule", () => {
        expect(sessionRules(synth)).toHaveLength(0);
        expect(eventsStatements(synth)).toHaveLength(1);
    });

    test("the dispatcher has no grant on the session tables", () => {
        const fun = dispatcher(synth);
        const touching = statementsOf(synth, fun).filter(
            (st) =>
                st.Effect === "Allow" &&
                /AssetUploadsStorageTable|UploadSessionFilesStorageTable/.test(
                    JSON.stringify(st.Resource)
                )
        );
        expect(touching).toEqual([]);
    });
});

describe.each(TEMPLATES)("upload session trigger (%s) with the customer managed key", (name) => {
    let synth: SynthResult;
    beforeAll(() => {
        synth = synthTemplate(name, { mutate: kmsOn, mutateKey: "uploadSessionsTriggerKms" });
    });

    test("the queue policy statements stay scoped per rule", () => {
        expect(sessionRules(synth)).toHaveLength(1);
        expect(eventsStatements(synth)).toHaveLength(2);
    });

    test("the tables the new grants name are encrypted with the key, and the role may use it", () => {
        const fun = dispatcher(synth);
        const tables = synth
            .ofType("AWS::DynamoDB::Table")
            .filter((r) =>
                /^(AssetUploadsStorageTable|UploadSessionFilesStorageTable)/.test(r.logicalId)
            );
        expect(tables).toHaveLength(2);
        // Both tables use the deployment key. The files table is built in StorageResourcesBuilder2 (#3122), which
        // imports that key by ARN, so it names the key through the storage stack's key ARN Output.
        const keyOf = (logicalIdPrefix: string) =>
            JSON.stringify(
                tables.find((r) => r.logicalId.startsWith(logicalIdPrefix))!.properties
                    .SSESpecification?.KMSMasterKeyId
            );
        expect(keyOf("AssetUploadsStorageTable")).toMatch(
            /"Fn::GetAtt":\["VAMSEncryptionKMSKey[0-9A-F]{8}","Arn"\]/
        );
        expect(keyOf("UploadSessionFilesStorageTable")).toMatch(
            /^\{"Ref":"referenceto.*StorageResourcesBuilderVAMSEncryptionKMSKey[0-9A-F]{8}Arn"\}$/
        );

        const keyStatements = statementsOf(synth, fun).filter(
            (st) =>
                st.Effect === "Allow" &&
                actionsOf(st).includes("kms:Decrypt") &&
                actionsOf(st).includes("kms:GenerateDataKey*")
        );
        expect(keyStatements.length).toBeGreaterThan(0);
        // The statement names the key, not a wildcard resource.
        expect(resourcesOf(keyStatements[0]).join()).not.toBe("*");
    });
});

describe("the alarm's metric names match the dispatcher's", () => {
    test("namespace and metric name are the ones backend common/workflows/dispatchMetrics.py writes", () => {
        const source = fs.readFileSync(
            path.join(__dirname, "../../../backend/backend/common/workflows/dispatchMetrics.py"),
            "utf8"
        );
        expect(source).toContain(
            `METRIC_NAMESPACE = "${UPLOAD_SESSION_DISPATCH_METRIC_NAMESPACE}"`
        );
        expect(source).toContain(
            `UPLOAD_SESSION_FILES_NOT_LAUNCHED = "${UPLOAD_SESSION_FILES_NOT_LAUNCHED_METRIC}"`
        );
        expect(source).toContain('DEPLOYMENT_DIMENSION = "Deployment"');
    });
});
