/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The CDK side of the ingest of buckets registered at run time (#1735; other Regions forward their events).
 *
 * With app.assetBuckets.runtimeRegistration off, nothing of it is synthesized in any shipped template: no
 * queue, rule, function, parameter, environment variable or access tag. With it on:
 * - the run-time created and deleted queues (each with a dead-letter queue, encrypted with the deployment
 *   key when useKmsCmkEncryption is on), each queue policy admitting EventBridge for exactly the rules of
 *   its kind in the deployment Region and account;
 * - ceil(maxBuckets / 25) rule pairs on the default bus, created with the sentinel pattern the backend
 *   reconcile writes for an empty list, targeting the queues, each depending on its queue's policy;
 * - the two shared bucket sync functions (no bucket in their environment, no grant on any bucket, both
 *   access tags, the probe write limited by dynamodb:Attributes);
 * - the rules reconcile: reserved concurrency 1, hourly, rule writes on the deployment's rules of every
 *   Region only (one exact rule-name pattern per Region), a Scan of the bucket table only, no access tag (it
 *   reads a bucket's notification setting through the bucket policy statement that names its role), the
 *   inputs of the rule names in its environment, its name published;
 * - the callers: the bucket service and the table populator invoke that one function and are given its
 *   name; the populator runs after the rules; createAsset sends to the run-time created queue;
 * - every bucket sync function is told the switch is on, and the static ones carry both access tags;
 * - per other Region of `regions`: the cross-Region stack holds that Region's rule pairs, sent to the
 *   deployment Region's default bus through a role that trusts only EventBridge acting for those rules of
 *   this account; the VPC's cross-Region S3 endpoints include the Region.
 * The limits at the largest configuration are in runtimeBucketRuleLimits.test.ts.
 */

import * as fs from "fs";
import * as path from "path";
import {
    ALL_TEMPLATES,
    ACCOUNT,
    Resource,
    SynthResult,
    TemplateName,
    actionsOf,
    handlerOf,
    lambdaByHandler,
    resolveReference,
    resourcesOf,
    roleIdOf,
    statementsOf,
    synthTemplate,
} from "../support/templateSynth";
import {
    RUNTIME_BUCKET_RULE_BUCKET_LIMIT,
    RUNTIME_BUCKET_RULE_SENTINEL,
    runtimeBucketRuleName,
} from "../../lib/helper/runtimeBucketRules";
import { RUNTIME_BUCKET_HEALTH_ALARMS } from "../../lib/nestedStacks/storage/runtimeBucketIngest";

jest.setTimeout(1_800_000);

const RULES_HANDLER = "handlers.buckets.runtimeBucketRules.lambda_handler";
const SYNC_CREATED = "handlers.indexing.sqsBucketSync.lambda_handler_created";
const SYNC_DELETED = "handlers.indexing.sqsBucketSync.lambda_handler_deleted";
const POPULATOR = "handlers.buckets.crPopulateS3AssetBucketsTable.lambda_handler";
const BUCKET_SERVICE = "handlers.buckets.bucketService.lambda_handler";
const CREATE_ASSET = "handlers.assets.createAsset.lambda_handler";
const PROBE_ATTRIBUTES = ["bucketId", "bucketName:baseAssetsPrefix", "validation"];
/** Construct paths of the resources this feature adds. */
const RUNTIME_INGEST_PATH =
    /runtimeBucket|RuntimeBucket|sqsBucketSync-(created|deleted)-runtime|bucketService|xregion/;

const switchOn =
    (regions: string[] = [], maxBuckets = 30) =>
    (c: any) => {
        c.app.assetBuckets.runtimeRegistration = { enabled: true, regions, maxBuckets };
    };
const hardened = (c: any) => {
    c.app.useKmsCmkEncryption.enabled = true;
    c.app.useGlobalVpc.enabled = true;
    // The owner's sandbox rule: VPC cells keep useForAllLambdas off.
    c.app.useGlobalVpc.useForAllLambdas = false;
    c.app.useWaf = true;
};
const regionsCell = (c: any) => {
    c.app.useGlobalVpc.enabled = true;
    c.app.useGlobalVpc.useForAllLambdas = false;
    c.app.useGlobalVpc.addVpcEndpoints = true;
    c.app.useGlobalVpc.addCrossRegionS3Endpoints = true;
    switchOn(["us-west-2", "eu-west-1"])(c);
};

const env = (fn: Resource): Record<string, any> => fn.properties.Environment?.Variables ?? {};
const flat = (v: unknown): string => SynthResult.flatten(v);
const storageOf = (s: SynthResult, logicalPrefix: string, type: string): Resource[] =>
    s.where(
        type,
        (r) => r.stack.includes("StorageResourcesBuilder") && r.logicalId.startsWith(logicalPrefix)
    );
const sharedFunctions = (s: SynthResult): Resource[] =>
    s.where(
        "AWS::Lambda::Function",
        (r) =>
            [SYNC_CREATED, SYNC_DELETED].includes(handlerOf(r)) &&
            env(r).ASSET_BUCKET_NAME === undefined
    );
const roleOf = (s: SynthResult, fn: Resource): Resource =>
    s.resources.find((r) => r.stack === fn.stack && r.logicalId === roleIdOf(fn)) as Resource;
const tagsOf = (role: Resource): Record<string, string> =>
    Object.fromEntries(((role.properties.Tags ?? []) as any[]).map((t) => [t.Key, flat(t.Value)]));
const ruleArn = (region: string, name: string): string =>
    `arn:\${AWS::Partition}:events:${region}:${ACCOUNT}:rule/${name}`;
const names = (kind: "Created" | "Deleted", pairs: number): string[] =>
    Array.from({ length: pairs }, (_, i) => `vams-t1-commercial-rtBuckets${kind}-${i}`);
/** The rule-name pattern that matches exactly the template's rule names (one digit of pair index). */
const namePattern = (template: string = "commercial"): string =>
    `vams-t1-${template}-rtBuckets???????-?`;

describe.each(ALL_TEMPLATES)("switch off: nothing of the run-time ingest (%s)", (name) => {
    let s: SynthResult;
    beforeAll(() => {
        s = synthTemplate(name);
    });

    test("no queue, rule, function, parameter or cross-Region rule", () => {
        expect(s.grep(/runtimeBucketSync|rtBuckets(Created|Deleted)|runtimeBucketRules/)).toEqual(
            []
        );
        expect(s.where("AWS::Lambda::Function", (r) => handlerOf(r) === RULES_HANDLER)).toEqual([]);
        expect(sharedFunctions(s)).toEqual([]);
        expect(s.grep("RuntimeBucketEventsForwardRole")).toEqual([]);
        // The health alarms come with the switch, as the dead-letter alarms do.
        expect(
            s.grep(/UnreadableIndexerMessages|unreadableIndexerMessages|runtimeBucketRulesProblems/)
        ).toEqual([]);
    });

    test("no new variable and no access tag on any resource", () => {
        expect(s.grep("RUNTIME_BUCKET_REGISTRATION_ENABLED").map((r) => r.logicalId)).toEqual([
            // The populator is told the switch is off (a deploy that turns it off while run-time
            // registrations are active fails).
            expect.stringMatching(/^PopulateS3AssetBucketsTableLambda/),
        ]);
        expect(s.grep(/RUNTIME_BUCKET_RULES|RUNTIME_BUCKET_SYNC_CREATED_QUEUE_URL/)).toEqual([]);
        expect(s.grep(/vams:assetBuckets(Read|Write)/)).toEqual([]);
    });
});

describe.each(ALL_TEMPLATES)("switch on (%s)", (name: TemplateName) => {
    let s: SynthResult;
    beforeAll(() => {
        s = synthTemplate(name, {
            mutate: switchOn(),
            mutateKey: "runtime-ingest-on",
            nag: true,
        });
    });

    test("CDK Nag: no finding on a run-time ingest resource, and the same findings as with the switch off", () => {
        // GovCloud and EU Sovereign carry a finding of their own today (AwsSolutions-COG8, in the
        // Cognito user pool), unrelated to this feature.
        const findings = (r: SynthResult) =>
            r.errors.map((e) => `${e.path}: ${e.message.slice(0, 120)}`).sort();
        const off = synthTemplate(name, { nag: true });
        expect(findings(s)).toEqual(findings(off));
        expect(findings(s).filter((f) => RUNTIME_INGEST_PATH.test(f))).toEqual([]);
    });

    test("two queues, each with a dead-letter queue after three receives", () => {
        const queues = storageOf(s, "runtimeBucketSync", "AWS::SQS::Queue");
        const byName = Object.fromEntries(
            queues
                .filter((q) => q.properties.QueueName)
                .map((q) => [flat(q.properties.QueueName), q])
        );
        expect(Object.keys(byName).sort()).toEqual(
            [
                `vams-t1-${name}-runtimeBucketSyncCreated`,
                `vams-t1-${name}-runtimeBucketSyncDeleted`,
            ].sort()
        );
        for (const q of Object.values(byName)) {
            expect(q.properties.RedrivePolicy.maxReceiveCount).toBe(3);
            expect(q.properties.VisibilityTimeout).toBe(960);
        }
        expect(queues).toHaveLength(4);
    });

    test("one alarm per health count, with the dead-letter alarms' settings, on this deployment's counts", () => {
        const alarms = s.where(
            "AWS::CloudWatch::Alarm",
            (r) => r.stack.includes("StorageResourcesBuilder") && !!r.properties.Metrics
        );
        const byName = Object.fromEntries(alarms.map((a) => [flat(a.properties.AlarmName), a]));
        expect(Object.keys(byName).sort()).toEqual(
            [
                `vams-t1-${name}-runtimeBucketRulesProblems`,
                `vams-t1-${name}-unreadableIndexerMessages`,
            ].sort()
        );
        const dlqAlarm = s.where("AWS::CloudWatch::Alarm", (r) =>
            flat(r.properties.AlarmName ?? "").endsWith("-runtimeBucketSyncCreatedDLQ")
        )[0];
        for (const health of RUNTIME_BUCKET_HEALTH_ALARMS) {
            const alarm = byName[`vams-t1-${name}-${health.name}`].properties;
            for (const setting of [
                "Threshold",
                "ComparisonOperator",
                "EvaluationPeriods",
                "TreatMissingData",
            ]) {
                expect([setting, alarm[setting]]).toEqual([setting, dlqAlarm.properties[setting]]);
            }
            expect(alarm.Threshold).toBe(0);
            expect(alarm.TreatMissingData).toBe("notBreaching");
            const queries = alarm.Metrics as any[];
            const expression = queries.find((q) => q.Expression);
            expect(expression.ReturnData).not.toBe(false);
            const metrics = queries.filter((q) => q.MetricStat);
            expect(expression.Expression).toBe(`SUM([${metrics.map((q) => q.Id).join(", ")}])`);
            expect(metrics).toHaveLength(health.values.length);
            expect(metrics.length).toBeLessThanOrEqual(10); // CloudWatch: 10 metrics per alarm
            for (const [index, query] of metrics.entries()) {
                expect(query.ReturnData).toBe(false);
                expect(query.MetricStat.Period).toBe(300);
                expect(query.MetricStat.Stat).toBe("Maximum");
                expect(query.MetricStat.Metric.Namespace).toBe(health.namespace);
                expect(query.MetricStat.Metric.MetricName).toBe(health.metricName);
                expect(
                    Object.fromEntries(
                        (query.MetricStat.Metric.Dimensions as any[]).map((d) => [
                            d.Name,
                            flat(d.Value),
                        ])
                    )
                ).toEqual({
                    // The bucket sync functions' resource-name prefix's first segment.
                    Deployment: `vams-t1-${name}`,
                    [health.dimension]: health.values[index],
                });
            }
        }
        // The Deployment value is the one the functions report (vamsObjectTags.metric_deployment).
        const [rules] = s.where("AWS::Lambda::Function", (r) => handlerOf(r) === RULES_HANDLER);
        expect(flat(env(rules).VAMS_RESOURCE_PARAM_PREFIX).split("/")[1]).toBe(`vams-t1-${name}`);
    });

    test("each queue policy admits EventBridge for exactly the rules of its kind", () => {
        const region = s.region;
        for (const kind of ["Created", "Deleted"] as const) {
            const [policy] = storageOf(
                s,
                `runtimeBucketSync${kind}Policy`,
                "AWS::SQS::QueuePolicy"
            );
            const allows = (policy.properties.PolicyDocument.Statement as any[]).filter(
                (st) => st.Effect === "Allow"
            );
            expect(allows).toHaveLength(1);
            const [allow] = allows;
            expect(allow.Principal).toEqual({ Service: "events.amazonaws.com" });
            expect(actionsOf(allow)).toEqual(["sqs:SendMessage"]);
            expect(resourcesOf(allow)).toEqual([
                expect.stringMatching(
                    new RegExp(`^\\$\\{runtimeBucketSync${kind}[0-9A-F]+\\.Arn\\}$`)
                ),
            ]);
            expect(allow.Condition.StringEquals).toEqual({ "aws:SourceAccount": ACCOUNT });
            expect(allow.Condition.ArnEquals["aws:SourceArn"].map(flat)).toEqual(
                names(kind, 2).map((n) => ruleArn(region, n.replace("commercial", name)))
            );
        }
    });

    test("ceil(30/25) = 2 rule pairs with the sentinel, targeting their queue, after its policy", () => {
        const rules = storageOf(s, "RuntimeBucket", "AWS::Events::Rule").filter(
            (r) => !r.logicalId.startsWith("RuntimeBucketRulesHourly")
        );
        expect(rules).toHaveLength(4);
        for (const rule of rules) {
            const kind = rule.logicalId.startsWith("RuntimeBucketCreated") ? "Created" : "Deleted";
            expect(rule.properties.EventPattern).toEqual({
                source: ["aws.s3"],
                "detail-type": [kind === "Created" ? "Object Created" : "Object Deleted"],
                detail: { bucket: { name: [RUNTIME_BUCKET_RULE_SENTINEL] } },
            });
            expect(rule.properties.EventBusName).toBeUndefined();
            expect(rule.properties.Targets).toHaveLength(1);
            expect(flat(rule.properties.Targets[0].Arn)).toMatch(
                new RegExp(`^\\$\\{runtimeBucketSync${kind}[0-9A-F]+\\.Arn\\}$`)
            );
            expect(rule.raw.DependsOn).toEqual([
                expect.stringMatching(new RegExp(`^runtimeBucketSync${kind}Policy`)),
            ]);
        }
        expect(rules.map((r) => flat(r.properties.Name)).sort()).toEqual(
            [...names("Created", 2), ...names("Deleted", 2)]
                .map((n) => n.replace("commercial", name))
                .sort()
        );
    });

    test("the shared bucket sync functions serve any registration and reach no bucket by grant", () => {
        const shared = sharedFunctions(s);
        expect(shared.map(handlerOf).sort()).toEqual([SYNC_CREATED, SYNC_DELETED]);
        for (const fn of shared) {
            const vars = env(fn);
            expect(vars.ASSET_BUCKET_PREFIX).toBeUndefined();
            expect(vars.DEFAULT_DATABASE_ID).toBeUndefined();
            expect(vars.RUNTIME_BUCKET_REGISTRATION_ENABLED).toBe("true");
            const statements = statementsOf(s, fn);
            // No identity grant on any bucket: the run-time buckets' policies admit the access tags.
            expect(
                statements.filter((st) => actionsOf(st).some((a) => a.startsWith("s3:")))
            ).toEqual([]);
            expect(JSON.stringify(statements)).not.toContain("s3:::");
            expect(tagsOf(roleOf(s, fn))).toMatchObject({
                "vams:assetBucketsRead": "true",
                "vams:assetBucketsWrite": "true",
                "vams:stackname": `vams-t1-${name}`,
            });
            const probe = statements.filter(
                (st) => st.Condition?.["ForAllValues:StringEquals"]?.["dynamodb:Attributes"]
            );
            expect(probe).toHaveLength(1);
            expect(actionsOf(probe[0])).toEqual(["dynamodb:UpdateItem"]);
            expect(resourcesOf(probe[0])).toEqual([
                expect.stringMatching(/^\$\{S3AssetBucketsStorageTable[0-9A-F]+\.Arn\}$/),
            ]);
            expect(probe[0].Condition).toEqual({
                "ForAllValues:StringEquals": { "dynamodb:Attributes": PROBE_ATTRIBUTES },
                StringEqualsIfExists: { "dynamodb:ReturnValues": "NONE" },
            });
            // Every other write on the bucket table would bypass that limit.
            const tableWrites = statements.filter(
                (st) =>
                    st !== probe[0] &&
                    resourcesOf(st).some((r) => /S3AssetBucketsStorageTable/.test(r)) &&
                    actionsOf(st).some((a) => /PutItem|UpdateItem|DeleteItem|BatchWrite/.test(a))
            );
            expect(tableWrites).toEqual([]);
        }
        const created = shared.find((fn) => handlerOf(fn) === SYNC_CREATED) as Resource;
        expect(flat(env(created).BUCKET_SYNC_CREATED_QUEUE_URL)).toMatch(
            /^\$\{runtimeBucketSyncCreated[0-9A-F]+\}$/
        );
        const mappings = s.where("AWS::Lambda::EventSourceMapping", (r) =>
            r.logicalId.startsWith("SQSEventSourceRuntimeBucketSync")
        );
        expect(mappings).toHaveLength(2);
        for (const mapping of mappings) {
            expect(mapping.properties.FunctionResponseTypes).toEqual(["ReportBatchItemFailures"]);
            expect(mapping.properties.BatchSize).toBe(10);
        }
    });

    test("every static bucket sync function is told the switch is on and carries both access tags", () => {
        const statics = s.where(
            "AWS::Lambda::Function",
            (r) =>
                [SYNC_CREATED, SYNC_DELETED].includes(handlerOf(r)) &&
                env(r).ASSET_BUCKET_NAME !== undefined
        );
        expect(statics.length).toBeGreaterThan(0);
        for (const fn of statics) {
            expect(env(fn).RUNTIME_BUCKET_REGISTRATION_ENABLED).toBe("true");
            // It writes the VAMS object tags, so it reads and writes a bucket registered at run time.
            const tags = tagsOf(roleOf(s, fn));
            expect([tags["vams:assetBucketsRead"], tags["vams:assetBucketsWrite"]]).toEqual([
                "true",
                "true",
            ]);
        }
    });

    test("the rules reconcile: concurrency 1, hourly, its rules only, a table scan, no access tag", () => {
        const fn = lambdaByHandler(s, RULES_HANDLER);
        expect(fn.properties.ReservedConcurrentExecutions).toBe(1);
        expect(fn.properties.VpcConfig).toBeUndefined();
        const vars = env(fn);
        // The inputs of the rule names: the function rebuilds the names (backend rule_name).
        expect(JSON.parse(vars.RUNTIME_BUCKET_RULES)).toEqual({
            ruleNameBase: `vams-t1-${name}`,
            pairs: 2,
            regions: [s.region],
        });
        expect(vars.DEPLOYMENT_ACCOUNT_ID).toBe(ACCOUNT);
        expect(flat(vars.S3_ASSET_BUCKETS_STORAGE_TABLE_NAME)).toMatch(
            /^\$\{S3AssetBucketsStorageTable[0-9A-F]+\}$/
        );
        const statements = statementsOf(s, fn);
        const events = statements.filter((st) =>
            actionsOf(st).some((a) => a.startsWith("events:"))
        );
        expect(events).toHaveLength(1);
        expect(actionsOf(events[0]).sort()).toEqual(["events:DescribeRule", "events:PutRule"]);
        expect(resourcesOf(events[0])).toEqual([ruleArn(s.region, namePattern(name))]);
        const bucketTable = statements.filter((st) =>
            resourcesOf(st).some((r) => /S3AssetBucketsStorageTable/.test(r))
        );
        expect(bucketTable).toHaveLength(1);
        expect(actionsOf(bucketTable[0])).toEqual(["dynamodb:Scan"]);
        expect(resourcesOf(bucketTable[0])).toEqual([
            expect.stringMatching(/^\$\{S3AssetBucketsStorageTable[0-9A-F]+\.Arn\}$/),
        ]);
        expect(statements.filter((st) => actionsOf(st).some((a) => a.startsWith("s3:")))).toEqual(
            []
        );
        // No access tag: its one Amazon S3 read (the notification setting) is granted by the bucket
        // policy's VamsRulesInspect statement, which names this role by its ARN.
        const tags = tagsOf(roleOf(s, fn));
        expect(tags["vams:assetBucketsRead"]).toBeUndefined();
        expect(tags["vams:assetBucketsWrite"]).toBeUndefined();

        const [hourly] = storageOf(s, "RuntimeBucketRulesHourly", "AWS::Events::Rule");
        expect(hourly.properties.ScheduleExpression).toBe("rate(1 hour)");
        expect(hourly.properties.Targets[0].Arn).toEqual({ "Fn::GetAtt": [fn.logicalId, "Arn"] });

        const [parameter] = storageOf(
            s,
            "ResourceNameParamRuntimeBucketRules",
            "AWS::SSM::Parameter"
        );
        expect(parameter.properties.Name).toBe(
            `/vams-t1-${name}/resourceNames/lambdaFunctions/runtimeBucketRules`
        );
        expect(parameter.properties.Value).toEqual({ Ref: fn.logicalId });
    });

    test("the populator and the bucket service invoke that one function and are given its name", () => {
        const rules = lambdaByHandler(s, RULES_HANDLER);
        const populator = lambdaByHandler(s, POPULATOR);
        expect(env(populator).RUNTIME_BUCKET_RULES_FUNCTION_NAME).toEqual({ Ref: rules.logicalId });
        const populatorInvoke = statementsOf(s, populator).filter((st) =>
            actionsOf(st).includes("lambda:InvokeFunction")
        );
        expect(populatorInvoke).toHaveLength(1);
        expect(populatorInvoke[0].Resource).toEqual({ "Fn::GetAtt": [rules.logicalId, "Arn"] });

        // The custom resource runs after CloudFormation wrote the deployment Region's rules, so its
        // reconcile request restores patterns a rule update reset to the sentinel.
        const [resource] = s.where(
            "AWS::CloudFormation::CustomResource",
            (r) => r.logicalId === "PopulateS3AssetBucketsTable"
        );
        const ruleIds = storageOf(s, "RuntimeBucket", "AWS::Events::Rule")
            .filter((r) => !r.logicalId.startsWith("RuntimeBucketRulesHourly"))
            .map((r) => r.logicalId);
        expect(resource.raw.DependsOn).toEqual(expect.arrayContaining(ruleIds));

        const service = lambdaByHandler(s, BUCKET_SERVICE);
        expect(
            resolveReference(s, service.stack, env(service).RUNTIME_BUCKET_RULES_FUNCTION_NAME)
                ?.logicalId
        ).toBe(rules.logicalId);
        const invoke = statementsOf(s, service).filter((st) =>
            actionsOf(st).includes("lambda:InvokeFunction")
        );
        expect(invoke).toHaveLength(1);
        expect(actionsOf(invoke[0])).toEqual(["lambda:InvokeFunction"]);
        // CDK merges the invoke of the validation function (#1735 validation, its own test) into the
        // same statement: exactly these two functions.
        const targets = ([] as unknown[])
            .concat(invoke[0].Resource)
            .map((target) => resolveReference(s, service.stack, target)?.logicalId);
        expect(targets).toHaveLength(2);
        expect(targets).toContain(rules.logicalId);
        expect(targets).toContainEqual(expect.stringMatching(/^bucketValidation[0-9A-F]{8}$/));
    });

    test("createAsset sends to the run-time created queue", () => {
        const fn = lambdaByHandler(s, CREATE_ASSET);
        const queue = resolveReference(s, fn.stack, env(fn).RUNTIME_BUCKET_SYNC_CREATED_QUEUE_URL);
        expect(queue?.logicalId).toMatch(/^runtimeBucketSyncCreated[0-9A-F]+$/);
        const sends = statementsOf(s, fn).filter((st) => actionsOf(st).includes("sqs:SendMessage"));
        expect(sends.flatMap(resourcesOf)).toContain(
            `arn:${s.partition}:sqs:${s.region}:${ACCOUNT}:vams-t1-${name}-runtimeBucketSyncCreated`
        );
    });
});

describe("hardened cell (CMK, VPC on, useForAllLambdas off), switch on", () => {
    let s: SynthResult;
    beforeAll(() => {
        s = synthTemplate("commercial", {
            mutate: (c) => (hardened(c), switchOn()(c)),
            mutateKey: "runtime-ingest-hardened",
            nag: true,
        });
    });

    test("CDK Nag reports no unsuppressed finding", () => {
        expect(s.errors).toEqual([]);
    });

    test("every run-time queue is encrypted with the deployment key", () => {
        const queues = storageOf(s, "runtimeBucketSync", "AWS::SQS::Queue");
        expect(queues).toHaveLength(4);
        for (const q of queues) {
            expect(flat(q.properties.KmsMasterKeyId)).toMatch(/VAMSEncryptionKMSKey/);
            expect(q.properties.SqsManagedSseEnabled).toBeUndefined();
        }
    });

    test("the shared functions and the reconcile stay outside the VPC", () => {
        for (const fn of [...sharedFunctions(s), lambdaByHandler(s, RULES_HANDLER)]) {
            expect(fn.properties.VpcConfig).toBeUndefined();
        }
    });
});

describe("regions cell: two other Regions, VPC on", () => {
    const OTHERS = ["us-west-2", "eu-west-1"];
    let s: SynthResult;
    beforeAll(() => {
        s = synthTemplate("commercial", {
            mutate: regionsCell,
            mutateKey: "runtime-ingest-regions",
            nag: true,
        });
    });

    test("CDK Nag reports no unsuppressed finding", () => {
        expect(s.errors).toEqual([]);
    });

    test("the secure config service carries the other Regions for the web app's Region list", () => {
        const config = s.where(
            "AWS::Lambda::Function",
            (r) => r.properties.Handler === "handlers.config.configService.lambda_handler"
        );
        expect(config).toHaveLength(1);
        const environment = config[0].properties.Environment.Variables;
        expect(environment.RUNTIME_BUCKET_REGISTRATION_ENABLED).toBe("true");
        expect(environment.RUNTIME_BUCKET_REGIONS).toBe(OTHERS.join(","));
    });

    test.each(OTHERS)(
        "the cross-Region stack of %s holds its rule pairs, sent to the deployment bus",
        (region) => {
            const stack = `vams-xregion-t1-commercial-${region}`;
            const rules = s.where("AWS::Events::Rule", (r) => r.stack === stack);
            expect(rules.map((r) => flat(r.properties.Name)).sort()).toEqual(
                [...names("Created", 2), ...names("Deleted", 2)].sort()
            );
            const roles = s.where("AWS::IAM::Role", (r) => r.stack === stack);
            expect(roles).toHaveLength(1);
            const [role] = roles;
            for (const rule of rules) {
                expect(rule.properties.EventPattern.detail).toEqual({
                    bucket: { name: [RUNTIME_BUCKET_RULE_SENTINEL] },
                });
                expect(rule.properties.Targets).toHaveLength(1);
                expect(flat(rule.properties.Targets[0].Arn)).toBe(
                    `arn:\${AWS::Partition}:events:${s.region}:${ACCOUNT}:event-bus/default`
                );
                expect(rule.properties.Targets[0].RoleArn).toEqual({
                    "Fn::GetAtt": [role.logicalId, "Arn"],
                });
            }
            // Trust: only the EventBridge service, for these rules of this account (hard rule 28).
            const trust = role.properties.AssumeRolePolicyDocument.Statement;
            expect(trust).toHaveLength(1);
            expect(trust[0].Principal).toEqual({ Service: "events.amazonaws.com" });
            expect(trust[0].Action).toBe("sts:AssumeRole");
            expect(trust[0].Condition.StringEquals).toEqual({ "aws:SourceAccount": ACCOUNT });
            expect(trust[0].Condition.ArnEquals).toBeUndefined();
            expect(trust[0].Condition.ArnLike["aws:SourceArn"].map(flat)).toEqual([
                ruleArn(region, namePattern()),
            ]);
            const policies = s.where(
                "AWS::IAM::Policy",
                (p) =>
                    p.stack === stack &&
                    (p.properties.Roles ?? []).some((ref: any) => ref?.Ref === role.logicalId)
            );
            const statements = policies.flatMap((p) => p.properties.PolicyDocument.Statement);
            expect(statements).toHaveLength(1);
            expect(actionsOf(statements[0])).toEqual(["events:PutEvents"]);
            expect(resourcesOf(statements[0])).toEqual([
                `arn:\${AWS::Partition}:events:${s.region}:${ACCOUNT}:event-bus/default`,
            ]);
        }
    );

    test("the reconcile rewrites every Region's rules; the deployment Region's group lists them all", () => {
        const fn = lambdaByHandler(s, RULES_HANDLER);
        // The deployment Region first: the backend rebuilds its group to list every Region's buckets.
        expect(JSON.parse(env(fn).RUNTIME_BUCKET_RULES)).toEqual({
            ruleNameBase: "vams-t1-commercial",
            pairs: 2,
            regions: [s.region, ...OTHERS],
        });
        const events = statementsOf(s, fn).filter((st) => actionsOf(st).includes("events:PutRule"));
        expect(resourcesOf(events[0]).sort()).toEqual(
            [s.region, ...OTHERS].map((region) => ruleArn(region, namePattern())).sort()
        );
    });

    test("the VPC reaches Amazon S3 in each run-time Region through a cross-Region endpoint", () => {
        for (const region of OTHERS) {
            expect(
                s.where("AWS::EC2::VPCEndpoint", (r) =>
                    r.logicalId.startsWith(`S3CrossRegionEndpoint${region.replace(/-/g, "")}`)
                )
            ).toHaveLength(1);
        }
    });
});

describe("cross-Region stacks of the run-time Regions in other cells", () => {
    const stackOf = (s: SynthResult, region: string) =>
        s.resources.filter((r) => r.stack === `vams-xregion-t1-commercial-${region}`);

    test("with customer managed keys, a stack that holds only the rules gets no key and no topic suppression", () => {
        const s = synthTemplate("commercial", {
            mutate: (c) => (hardened(c), regionsCell(c)),
            mutateKey: "runtime-ingest-regions-hardened",
            nag: true,
        });
        expect(s.errors).toEqual([]);
        const resources = stackOf(s, "us-west-2");
        expect(resources.map((r) => r.type).sort()).toEqual([
            "AWS::Events::Rule",
            "AWS::Events::Rule",
            "AWS::Events::Rule",
            "AWS::Events::Rule",
            "AWS::IAM::Policy",
            "AWS::IAM::Role",
        ]);
        // The bucket-notification suppressions describe topics and their handler, not these resources.
        expect(JSON.stringify(resources.map((r) => r.raw.Metadata ?? {}))).not.toMatch(
            /SNS2|SNSEncryptedKMS|IAMNoInlinePolicy/
        );
    });

    test("with the switch off, listed Regions get no stack and no endpoint", () => {
        const s = synthTemplate("commercial", {
            mutate: (c) => {
                regionsCell(c);
                c.app.assetBuckets.runtimeRegistration.enabled = false;
            },
            mutateKey: "runtime-ingest-regions-off",
        });
        expect(Object.keys(s.templates).filter((k) => k.includes("xregion"))).toEqual([]);
        expect(
            s.where("AWS::EC2::VPCEndpoint", (r) => r.logicalId.startsWith("S3CrossRegionEndpoint"))
        ).toEqual([]);
        expect(s.grep(/rtBuckets(Created|Deleted)/)).toEqual([]);
    });

    test("a Region with an external bucket keeps one stack, with its topics, its key and the rules", () => {
        const s = synthTemplate("commercial", {
            mutate: (c) => {
                c.app.useKmsCmkEncryption.enabled = true;
                regionsCell(c);
                c.app.assetBuckets.externalAssetBuckets = [
                    {
                        bucketArn: `arn:${c.env.partition}:s3:::remote-assets-0`,
                        baseAssetsPrefix: "/",
                        defaultSyncDatabaseId: "remote0",
                        bucketRegion: "us-west-2",
                    },
                ];
            },
            mutateKey: "runtime-ingest-regions-external",
            nag: true,
        });
        expect(s.errors).toEqual([]);
        expect(
            Object.keys(s.templates)
                .filter((k) => k.includes("xregion"))
                .sort()
        ).toEqual(["vams-xregion-t1-commercial-eu-west-1", "vams-xregion-t1-commercial-us-west-2"]);
        const resources = stackOf(s, "us-west-2");
        expect(resources.filter((r) => r.type === "AWS::SNS::Topic")).toHaveLength(2);
        expect(resources.filter((r) => r.type === "AWS::KMS::Key")).toHaveLength(1);
        expect(resources.filter((r) => r.type === "AWS::Events::Rule")).toHaveLength(4);
        expect(stackOf(s, "eu-west-1").filter((r) => r.type === "AWS::KMS::Key")).toEqual([]);
        expect(
            s.where("AWS::EC2::VPCEndpoint", (r) => r.logicalId.startsWith("S3CrossRegionEndpoint"))
        ).toHaveLength(2);
    });
});

describe("the fixed values the backend reconcile shares", () => {
    const backend = fs.readFileSync(
        path.join(__dirname, "../../../backend/backend/handlers/buckets/runtimeBucketRules.py"),
        "utf8"
    );

    test("the bucket limit per rule and the sentinel name are the backend's", () => {
        expect(backend).toMatch(
            new RegExp(`^RULE_BUCKET_LIMIT = ${RUNTIME_BUCKET_RULE_BUCKET_LIMIT}$`, "m")
        );
        expect(backend).toMatch(
            new RegExp(`^SENTINEL_BUCKET_NAME = "${RUNTIME_BUCKET_RULE_SENTINEL}"$`, "m")
        );
    });

    test("a rule name stays within 64 characters and unique per deployment", () => {
        const long = { name: "vams", app: { baseStackName: "x".repeat(70) + "-us-east-1" } } as any;
        const other = {
            name: "vams",
            app: { baseStackName: "y".repeat(70) + "-us-east-1" },
        } as any;
        const a = runtimeBucketRuleName(long, "created", 9);
        expect(a.length).toBeLessThanOrEqual(64);
        expect(a).toMatch(/^[.\-_A-Za-z0-9]+-rtBucketsCreated-9$/);
        expect(runtimeBucketRuleName(other, "created", 9)).not.toBe(a);
        expect(
            runtimeBucketRuleName(
                { name: "vams", app: { baseStackName: "prod-us-east-1" } } as any,
                "deleted",
                0
            )
        ).toBe("vams-prod-us-east-1-rtBucketsDeleted-0");
    });
});
