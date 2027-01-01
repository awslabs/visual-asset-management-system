/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The compute of the Asset Data Catalog add-on stack: five backend functions, two subscriber queues
 * and their mappings, the catalog launcher instance, two schedules and five alarms, synthesized from
 * the shipped templates in each partition.
 */

import {
    ALL_TEMPLATES,
    Resource,
    SynthResult,
    TemplateName,
    buildTemplateConfig,
} from "../../support/templateSynth";
import { dataCatalogConfigEnvironment } from "../../../lib/nestedStacks/addon/assetDataCatalog/lambdaBuilder/assetDataCatalogFunctions";
import { assetDataCatalogSynth, enableAssetDataCatalog } from "./support/assetDataCatalogSynth";

jest.setTimeout(900_000);

const ADDON_STACK = /AssetDataCatalogBuilderNestedStack/;
const HANDLER_PREFIX = "handlers.addon.assetDataCatalog.";
const FUNCTIONS = [
    "assetDataCatalogService",
    "dataCatalogQueryService",
    "assetDataCatalogFileSync",
    "assetDataCatalogAssetSync",
    "assetDataCatalogReconcileSweep",
];

const inAddon = (resources: Resource[]): Resource[] =>
    resources.filter((r) => ADDON_STACK.test(r.stack));
const only = (resources: Resource[]): Resource => {
    expect(resources).toHaveLength(1);
    return resources[0];
};
const fn = (s: SynthResult, name: string): Resource =>
    only(
        inAddon(s.ofType("AWS::Lambda::Function")).filter(
            (r) => r.properties.Handler === `${HANDLER_PREFIX}${name}.lambda_handler`
        )
    );
const refsTo = (value: unknown, logicalId: string): boolean =>
    JSON.stringify(value ?? null).includes(`"${logicalId}"`);
const BACKLOG_SUFFIXES = [
    "assetDataCatalogLaunchBacklog",
    "assetDataCatalogLaunchAge",
    "assetDataCatalogLag",
];
const alarms = (s: SynthResult): Resource[] => inAddon(s.ofType("AWS::CloudWatch::Alarm"));
const env = (r: Resource): Record<string, any> => r.properties.Environment?.Variables ?? {};
const dimension = (r: Resource, name: string): any =>
    (r.properties.Dimensions ?? []).find((d: any) => d.Name === name)?.Value;
const configOf = (name: TemplateName) => buildTemplateConfig(name, enableAssetDataCatalog);

describe("the functions", () => {
    test.each(ALL_TEMPLATES)(
        "the five backend functions exist with their handlers on %s",
        (name) => {
            const s = assetDataCatalogSynth(name);
            for (const f of FUNCTIONS) fn(s, f);
        }
    );

    test("the queue consumers and the sweep run for 900 seconds, the services for 29", () => {
        const s = assetDataCatalogSynth("commercial");
        for (const f of FUNCTIONS.slice(2)) expect(fn(s, f).properties.Timeout).toBe(900);
        for (const f of FUNCTIONS.slice(0, 2)) expect(fn(s, f).properties.Timeout).toBe(29);
    });

    test.each(ALL_TEMPLATES)(
        "only the sweep opts out of recursive-loop detection, where the partition has it, on %s",
        (name) => {
            const s = assetDataCatalogSynth(name);
            const sweep = fn(s, "assetDataCatalogReconcileSweep");
            if (name === "govcloud") {
                expect("RecursiveLoop" in sweep.properties).toBe(false);
            } else {
                expect(sweep.properties.RecursiveLoop).toBe("Allow");
            }
            for (const f of FUNCTIONS.filter((x) => x !== "assetDataCatalogReconcileSweep")) {
                expect("RecursiveLoop" in fn(s, f).properties).toBe(false);
            }
        }
    );

    test("functions carry the synth-time configuration", () => {
        const s = assetDataCatalogSynth("commercial");
        const expected = dataCatalogConfigEnvironment(configOf("commercial"));
        expect(Object.keys(expected)).toHaveLength(17);
        expect(expected.DATA_CATALOG_QUERY_SCOPED_CREDENTIALS).toBe("enforce");
        expect(expected.DATA_CATALOG_LAUNCHER_BATCHING_WINDOW_SECONDS).toBe("60");
        expect(expected.DATA_CATALOG_QUERY_MAX_QUERY_RUNTIME_SECONDS).toBe("600");
        expect(expected.DATA_CATALOG_CATALOG_USE_FARGATE_EXTRACTOR).toBe("false");
        const glueName = only(s.ofType("AWS::Glue::Database")).properties.DatabaseInput.Name;
        for (const f of FUNCTIONS) {
            const variables = env(fn(s, f));
            const dataCatalogKeys = Object.keys(variables)
                .filter((k) => k.startsWith("DATA_CATALOG_"))
                .sort();
            // The query function alone also carries its scoped-session settings (#3188).
            const sessionKeys =
                f === "dataCatalogQueryService"
                    ? ["DATA_CATALOG_QUERY_RESULTS_LOCATION", "DATA_CATALOG_QUERY_ROLE_ARN"]
                    : [];
            expect(dataCatalogKeys).toEqual([...Object.keys(expected), ...sessionKeys].sort());
            for (const [k, v] of Object.entries(expected)) expect(variables[k]).toBe(v);
            expect(variables.ASSET_DATA_CATALOG_GLUE_DATABASE).toBe(glueName);
            for (const k of [
                "ASSET_DATA_CATALOG_WORKGROUP",
                "ASSET_DATA_CATALOG_LAUNCHER_QUEUE_URL",
                "ASSET_DATA_CATALOG_ASSET_SYNC_QUEUE_URL",
            ]) {
                expect(variables[k]).toBeDefined();
            }
        }
        const abort = env(fn(s, "assetDataCatalogAssetSync")).EXECUTION_ABORT_FUNCTION_NAME;
        const details = env(
            fn(s, "assetDataCatalogReconcileSweep")
        ).EXECUTION_DETAILS_FUNCTION_NAME;
        expect(abort).toBeDefined();
        expect(details).toBeDefined();
        expect(JSON.stringify(abort)).not.toBe(JSON.stringify(details));
        for (const f of FUNCTIONS.filter(
            (x) => x !== "assetDataCatalogAssetSync" && x !== "assetDataCatalogReconcileSweep"
        )) {
            expect(env(fn(s, f)).EXECUTION_ABORT_FUNCTION_NAME).toBeUndefined();
            expect(env(fn(s, f)).EXECUTION_DETAILS_FUNCTION_NAME).toBeUndefined();
        }
        expect(
            env(fn(s, "assetDataCatalogReconcileSweep")).EXECUTION_ABORT_FUNCTION_NAME
        ).toBeUndefined();
        expect(
            env(fn(s, "assetDataCatalogAssetSync")).EXECUTION_DETAILS_FUNCTION_NAME
        ).toBeUndefined();
    });

    test("no function sets provisioned concurrency or reserved concurrency", () => {
        const s = assetDataCatalogSynth("commercial");
        expect(inAddon(s.ofType("AWS::Lambda::Version"))).toEqual([]);
        expect(inAddon(s.ofType("AWS::Lambda::Alias"))).toEqual([]);
        for (const f of FUNCTIONS) {
            expect(fn(s, f).properties.ReservedConcurrentExecutions).toBeUndefined();
        }
    });
});

describe("with every Lambda in the global VPC", () => {
    test("the five functions and the launcher run in the isolated subnets", () => {
        const s = assetDataCatalogSynth("commercial", {
            mutate: (c: any) => {
                c.app.useGlobalVpc.enabled = true;
                c.app.useGlobalVpc.useForAllLambdas = true;
            },
            mutateKey: "functionsInVpc",
        });
        const all = [...FUNCTIONS.map((f) => fn(s, f))];
        all.push(
            only(
                inAddon(s.ofType("AWS::Lambda::Function")).filter(
                    (r) =>
                        r.properties.Handler === `${HANDLER_PREFIX}catalogLauncher.lambda_handler`
                )
            )
        );
        expect(all).toHaveLength(6);
        for (const f of all) expect(f.properties.VpcConfig?.SubnetIds?.length).toBeGreaterThan(0);
        // Control: without the rule none is in the VPC.
        const off = assetDataCatalogSynth("commercial");
        for (const f of FUNCTIONS) expect(fn(off, f).properties.VpcConfig).toBeUndefined();
    });
});

describe("the subscriber queues", () => {
    test.each(ALL_TEMPLATES)("follow the Physna settings on %s", (name) => {
        const s = assetDataCatalogSynth(name);
        const queues = inAddon(s.ofType("AWS::SQS::Queue"));
        const dlqIds = new Set<string>();
        for (const q of queues) {
            const target = q.properties.RedrivePolicy?.deadLetterTargetArn?.["Fn::GetAtt"]?.[0];
            if (target) dlqIds.add(target);
        }
        // Launcher, file sync and asset sync.
        expect(dlqIds.size).toBe(3);
        expect(queues).toHaveLength(6);
        for (const q of queues) {
            expect(q.properties.QueueName).toBeUndefined();
            if (dlqIds.has(q.logicalId)) {
                expect(q.properties.MessageRetentionPeriod).toBe(1209600);
            }
            if (/^AssetDataCatalog(FileSync|AssetSync)Queue/.test(q.logicalId)) {
                expect(q.properties.VisibilityTimeout).toBe(960);
                // The consumers that reserved concurrency can throttle (the launcher and asset sync in the
                // restricted partitions) get five receives; file sync has no cap and keeps three.
                const expected = /AssetSyncQueue/.test(q.logicalId) ? 5 : 3;
                expect(q.properties.RedrivePolicy.maxReceiveCount).toBe(expected);
            }
            if (/LauncherCatalogLaunchQueue/.test(q.logicalId)) {
                expect(q.properties.RedrivePolicy.maxReceiveCount).toBe(5);
            }
            const kms = q.properties.KmsMasterKeyId !== undefined;
            const sse = q.properties.SqsManagedSseEnabled === true;
            expect(kms || sse).toBe(true);
            if (name === "govcloud") expect(kms).toBe(true);
        }
        const subscriptions = inAddon(s.ofType("AWS::SNS::Subscription"));
        expect(subscriptions).toHaveLength(2);
    });

    test.each(ALL_TEMPLATES)(
        "the ESMs batch 10 records within 3 seconds and report item failures on %s",
        (name) => {
            const s = assetDataCatalogSynth(name);
            const sync = ["assetDataCatalogFileSync", "assetDataCatalogAssetSync"].map(
                (f) => fn(s, f).logicalId
            );
            const mappings = inAddon(s.ofType("AWS::Lambda::EventSourceMapping")).filter((m) =>
                sync.some((id) => refsTo(m.properties.FunctionName, id))
            );
            expect(mappings).toHaveLength(2);
            for (const m of mappings) {
                expect(m.properties.BatchSize).toBe(10);
                expect(m.properties.MaximumBatchingWindowInSeconds).toBe(3);
                expect(m.properties.FunctionResponseTypes).toEqual(["ReportBatchItemFailures"]);
                // The subscriber mappings read their queues by default (SUBSCRIBER_MAPPINGS_ENABLED = true).
                expect(m.properties.Enabled).not.toBe(false);
            }
        }
    );
});

describe("the reconcile storm is bounded", () => {
    // The sweep sends one reconcile body per asset when the add-on is switched on over existing assets. Asset
    // sync calls Glue, S3 and DynamoDB for each, so its mapping caps the concurrent invocations; file sync, which
    // follows user uploads, is not capped. Lambda's ScalingConfig on an SQS mapping is unconfirmed in GovCloud and
    // EU Sovereign, so the launcher and asset-sync mappings carry none there and the same number is the function's
    // reserved concurrency instead (the restricted-partition validation decides whether ScalingConfig works there).
    test.each(ALL_TEMPLATES)("the asset sync mapping's cap on %s", (name) => {
        const s = assetDataCatalogSynth(name);
        const mappingOf = (f: string) =>
            only(
                inAddon(s.ofType("AWS::Lambda::EventSourceMapping")).filter((m) =>
                    refsTo(m.properties.FunctionName, fn(s, f).logicalId)
                )
            );
        const restricted = configOf(name).app.govCloud.enabled;
        const cap = mappingOf("assetDataCatalogAssetSync").properties.ScalingConfig;
        const reserved = (f: string) => fn(s, f).raw.Properties.ReservedConcurrentExecutions;
        if (restricted) {
            expect(cap).toBeUndefined();
            expect(reserved("assetDataCatalogAssetSync")).toBe(5);
        } else {
            expect(cap.MaximumConcurrency).toBe(5);
            expect(reserved("assetDataCatalogAssetSync")).toBeUndefined();
        }
        expect(mappingOf("assetDataCatalogFileSync").properties.ScalingConfig).toBeUndefined();
        expect(reserved("assetDataCatalogFileSync")).toBeUndefined();
    });

    test.each(ALL_TEMPLATES)(
        "the launcher mapping and function carry the same cap rule on %s",
        (name) => {
            const s = assetDataCatalogSynth(name);
            const launcher = only(
                inAddon(s.ofType("AWS::Lambda::Function")).filter(
                    (r) =>
                        r.properties.Handler === `${HANDLER_PREFIX}catalogLauncher.lambda_handler`
                )
            );
            const esm = only(
                inAddon(s.ofType("AWS::Lambda::EventSourceMapping")).filter((m) =>
                    refsTo(m.properties.FunctionName, launcher.logicalId)
                )
            );
            if (configOf(name).app.govCloud.enabled) {
                expect(esm.properties.ScalingConfig).toBeUndefined();
                expect(launcher.properties.ReservedConcurrentExecutions).toBe(5);
            } else {
                expect(esm.properties.ScalingConfig.MaximumConcurrency).toBe(5);
                expect(launcher.properties.ReservedConcurrentExecutions).toBeUndefined();
            }
        }
    );

    test("control: the restricted templates are among the ones synthesized", () => {
        expect(
            ALL_TEMPLATES.filter((n) => configOf(n).app.govCloud.enabled).length
        ).toBeGreaterThan(1);
        expect(
            ALL_TEMPLATES.filter((n) => !configOf(n).app.govCloud.enabled).length
        ).toBeGreaterThan(0);
    });

    test.each(ALL_TEMPLATES)(
        "the sweep is told whether the subscriber mappings are on, on %s",
        (name) => {
            const s = assetDataCatalogSynth(name);
            expect(
                env(fn(s, "assetDataCatalogReconcileSweep")).ASSET_DATA_CATALOG_SUBSCRIBERS_ENABLED
            ).toBe("true");
        }
    );
});

describe("the consumers' IAM exists before their mappings", () => {
    // Lambda checks the execution role's SQS permissions when it creates a mapping, and neither synth nor
    // Nag can see a missing action or a missing ordering. The mapping names the function, and the function
    // waits for its role's policy, which must hold the consume actions on the queue.
    test.each(ALL_TEMPLATES)("on %s", (name) => {
        const s = assetDataCatalogSynth(name);
        // A role's statements that do not fit its default policy move to CDK's overflow managed policy, which
        // the function also waits for, so both kinds count.
        const policies = inAddon([
            ...s.ofType("AWS::IAM::Policy"),
            ...s.ofType("AWS::IAM::ManagedPolicy"),
        ]);
        const queues = inAddon(s.ofType("AWS::SQS::Queue"));
        const launcher = only(
            inAddon(s.ofType("AWS::Lambda::Function")).filter(
                (r) => r.properties.Handler === `${HANDLER_PREFIX}catalogLauncher.lambda_handler`
            )
        );
        const consumers = ["assetDataCatalogFileSync", "assetDataCatalogAssetSync"].map((f) =>
            fn(s, f)
        );
        consumers.push(launcher);
        expect(consumers).toHaveLength(3);
        for (const consumer of consumers) {
            const depends = ([] as string[]).concat(consumer.raw.DependsOn ?? []);
            const held = policies.filter((p) => depends.includes(p.logicalId));
            expect(held.length).toBeGreaterThan(0);
            const consume = held
                .flatMap((p) => p.properties.PolicyDocument.Statement as any[])
                .filter(
                    (st: any) =>
                        JSON.stringify(st.Action).includes("sqs:ReceiveMessage") &&
                        JSON.stringify(st.Action).includes("sqs:DeleteMessage") &&
                        JSON.stringify(st.Action).includes("sqs:GetQueueAttributes")
                );
            expect(consume).toHaveLength(1);
            const mapping = only(
                inAddon(s.ofType("AWS::Lambda::EventSourceMapping")).filter((m) =>
                    refsTo(m.properties.FunctionName, consumer.logicalId)
                )
            );
            const queueId = mapping.properties.EventSourceArn["Fn::GetAtt"][0];
            expect(queues.map((q) => q.logicalId)).toContain(queueId);
            expect(consume[0].Resource["Fn::GetAtt"][0]).toBe(queueId);
        }
    });
});

describe("the launcher instance", () => {
    test("is the data catalog instance", () => {
        const s = assetDataCatalogSynth("commercial");
        const launcher = only(
            inAddon(s.ofType("AWS::Lambda::Function")).filter(
                (r) => r.properties.Handler === `${HANDLER_PREFIX}catalogLauncher.lambda_handler`
            )
        );
        const v = env(launcher);
        expect(v.LAUNCHER_WORKFLOW_ID).toBe("system-asset-data-catalog");
        expect(v.LAUNCHER_PIPELINE_ID).toBe("system-asset-data-catalog");
        expect(v.LAUNCHER_WORKFLOW_DATABASE_ID).toBe("GLOBAL");
        expect(v.LAUNCHER_TEMPLATE_ID).toBe("system-asset-data-catalog-default");
        expect(v.LAUNCHER_CONFLICT_POLICY_FILE_VERSION).toBe("drop");
        expect(v.LAUNCHER_CONFLICT_POLICY_WHOLE_ASSET).toBe("defer");
        expect(v.LAUNCHER_REQUIRED_ASSET_CAPABILITIES).toBe("dataCatalogued");
        expect(v.LAUNCHER_SLOT_COUNT).toBe("5");
        expect(v.LAUNCHER_LAUNCH_RATE_PER_ASSET).toBe("6");
        expect(v.LAUNCHER_LAUNCH_RATE_PER_WORKFLOW).toBe("60");
        expect(v.LAUNCHER_QUEUE_URL.Ref).toBeDefined();
        expect(v.LAUNCHER_DLQ_URL.Ref).toBeDefined();
        expect("LAUNCHER_GROUP_ID_FORMAT" in v).toBe(false);
        expect("LAUNCHER_ALLOWED_TRIGGER_TYPES" in v).toBe(false);
        const esm = only(
            inAddon(s.ofType("AWS::Lambda::EventSourceMapping")).filter((m) =>
                refsTo(m.properties.FunctionName, launcher.logicalId)
            )
        );
        expect(esm.properties.ScalingConfig.MaximumConcurrency).toBe(5); // commercial template
        // The launcher mapping is always enabled.
        expect(esm.properties.Enabled).not.toBe(false);
    });
});

describe("the schedules", () => {
    test("the sweep runs every reconcileSweepIntervalHours and the reaper every five minutes", () => {
        const s = assetDataCatalogSynth("commercial");
        const rules = inAddon(s.ofType("AWS::Events::Rule"));
        expect(rules).toHaveLength(2);
        const bySchedule = (expr: string) =>
            only(rules.filter((r) => r.properties.ScheduleExpression === expr));
        const sweep = bySchedule("rate(1 day)"); // CDK renders 24 hours as one day;
        const reaper = bySchedule("rate(5 minutes)");
        expect(JSON.parse(sweep.properties.Targets[0].Input)).toEqual({ operation: "both" });
        expect(
            refsTo(
                sweep.properties.Targets[0].Arn,
                fn(s, "assetDataCatalogReconcileSweep").logicalId
            )
        ).toBe(true);
        expect(JSON.parse(reaper.properties.Targets[0].Input)).toEqual({
            operation: "reapQueries",
        });
        expect(
            refsTo(reaper.properties.Targets[0].Arn, fn(s, "dataCatalogQueryService").logicalId)
        ).toBe(true);
        // Enabled schedules that invoke shells: no always-on compute.
        for (const r of rules) expect(r.properties.State).toBe("ENABLED");
    });

    test.each(ALL_TEMPLATES)("each rule waits for its target's invoke permission on %s", (name) => {
        const s = assetDataCatalogSynth(name);
        const permissions = inAddon(s.ofType("AWS::Lambda::Permission")).filter(
            (p) => p.properties.Principal === "events.amazonaws.com"
        );
        expect(permissions).toHaveLength(2);
        for (const rule of inAddon(s.ofType("AWS::Events::Rule"))) {
            const depends = ([] as string[]).concat(rule.raw.DependsOn ?? []);
            const own = permissions.filter((p) =>
                JSON.stringify(p.properties.SourceArn).includes(rule.properties.Name)
            );
            expect(own).toHaveLength(1);
            expect(depends).toContain(own[0].logicalId);
        }
    });

    test("a different interval reaches the sweep rule", () => {
        const s = assetDataCatalogSynth("commercial", {
            mutate: (c: any) => {
                c.app.addons.useAssetDataCatalog.catalog.reconcileSweepIntervalHours = 12;
            },
            mutateKey: "sweep12",
        });
        const expressions = inAddon(s.ofType("AWS::Events::Rule")).map(
            (r) => r.properties.ScheduleExpression
        );
        expect(expressions.sort()).toEqual(["rate(12 hours)", "rate(5 minutes)"]);
    });
});

describe("the alarms", () => {
    const SUFFIXES = [
        "assetDataCatalogLauncherDLQ",
        "assetDataCatalogFileSyncDLQ",
        "assetDataCatalogAssetSyncDLQ",
        "assetDataCatalogAssetSyncRecursionDropped",
        "assetDataCatalogReconcileSweepErrors",
    ];

    test.each(ALL_TEMPLATES)("five named DLQ and function alarms with no action on %s", (name) => {
        const s = assetDataCatalogSynth(name);
        const config = configOf(name);
        const found = alarms(s).filter(
            (a) => !BACKLOG_SUFFIXES.some((x) => a.properties.AlarmName.endsWith(x))
        );
        expect(found.map((a) => a.properties.AlarmName).sort()).toEqual(
            SUFFIXES.map((x) => `${config.name}-${config.app.baseStackName}-${x}`).sort()
        );
        for (const a of found) {
            expect(a.properties.Statistic).toBe("Maximum");
            expect(a.properties.Period).toBe(300);
            expect(a.properties.Threshold).toBe(0);
            expect(a.properties.ComparisonOperator).toBe("GreaterThanThreshold");
            expect(a.properties.EvaluationPeriods).toBe(1);
            expect(a.properties.TreatMissingData).toBe("notBreaching");
            expect(a.properties.AlarmActions).toBeUndefined();
            expect(a.properties.AlarmDescription).toMatch(/redrive|Redrive/);
        }
    });

    // Throughput item 6: the launch backlog (delayed + visible), the oldest visible launch and the catalog lag.
    test.each(ALL_TEMPLATES)(
        "the launch backlog, launch age and catalog lag alarms on %s",
        (name) => {
            const s = assetDataCatalogSynth(name);
            const config = configOf(name);
            const named = (suffix: string) => {
                const found = alarms(s).filter(
                    (a) =>
                        a.properties.AlarmName ===
                        `${config.name}-${config.app.baseStackName}-${suffix}`
                );
                expect(found).toHaveLength(1);
                return found[0];
            };
            const backlog = named("assetDataCatalogLaunchBacklog");
            expect(backlog.properties.Threshold).toBe(500);
            const expressions = (backlog.properties.Metrics as any[])
                .map((m) => m.Expression)
                .filter(Boolean);
            expect(expressions).toEqual(["delayed + visible"]);
            const metricNames = (backlog.properties.Metrics as any[])
                .filter((m) => m.MetricStat)
                .map((m) => m.MetricStat.Metric.MetricName)
                .sort();
            expect(metricNames).toEqual([
                "ApproximateNumberOfMessagesDelayed",
                "ApproximateNumberOfMessagesVisible",
            ]);
            const age = named("assetDataCatalogLaunchAge");
            expect([age.properties.MetricName, age.properties.Threshold]).toEqual([
                "ApproximateAgeOfOldestMessage",
                900,
            ]);
            const lag = named("assetDataCatalogLag");
            expect([
                lag.properties.Namespace,
                lag.properties.MetricName,
                lag.properties.Threshold,
            ]).toEqual(["VAMS/AssetDataCatalog", "CatalogLagSeconds", 3600]);
            expect(
                refsTo(
                    dimension(lag, "FunctionName"),
                    only(
                        inAddon(s.ofType("AWS::Lambda::Function")).filter((r) =>
                            r.logicalId.includes("AssetDataCatalogCommitCatalog")
                        )
                    ).logicalId
                )
            ).toBe(true);
            for (const a of [backlog, age, lag]) {
                expect(a.properties.EvaluationPeriods).toBe(3);
                expect(a.properties.AlarmActions).toBeUndefined();
                expect(a.properties.TreatMissingData).toBe("notBreaching");
            }
        }
    );

    test.each(ALL_TEMPLATES)("every add-on DLQ has exactly one depth alarm on %s", (name) => {
        const s = assetDataCatalogSynth(name);
        const dlqIds = new Set<string>();
        for (const q of inAddon(s.ofType("AWS::SQS::Queue"))) {
            const target = q.properties.RedrivePolicy?.deadLetterTargetArn?.["Fn::GetAtt"]?.[0];
            if (target) dlqIds.add(target);
        }
        expect(dlqIds.size).toBe(3);
        for (const id of dlqIds) {
            const matching = alarms(s).filter(
                (a) =>
                    a.properties.MetricName === "ApproximateNumberOfMessagesVisible" &&
                    dimension(a, "QueueName")?.["Fn::GetAtt"]?.[0] === id
            );
            expect(matching).toHaveLength(1);
        }
    });

    test.each(ALL_TEMPLATES)("only asset sync has a recursion alarm on %s", (name) => {
        const s = assetDataCatalogSynth(name);
        const recursion = alarms(s).filter(
            (a) => a.properties.MetricName === "RecursiveInvocationsDropped"
        );
        expect(recursion).toHaveLength(1);
        expect(
            refsTo(
                dimension(recursion[0], "FunctionName"),
                fn(s, "assetDataCatalogAssetSync").logicalId
            )
        ).toBe(true);
        const errors = alarms(s).filter((a) => a.properties.MetricName === "Errors");
        expect(errors).toHaveLength(1);
        expect(
            refsTo(
                dimension(errors[0], "FunctionName"),
                fn(s, "assetDataCatalogReconcileSweep").logicalId
            )
        ).toBe(true);
    });

    test.each(ALL_TEMPLATES)("the add-on creates no notification path on %s", (name) => {
        const s = assetDataCatalogSynth(name);
        expect(inAddon(s.ofType("AWS::SNS::Topic"))).toEqual([]);
        expect(inAddon(s.ofType("AWS::SNS::Subscription"))).toHaveLength(2);
        const keyPolicies = s.ofType("AWS::KMS::Key");
        for (const k of keyPolicies) {
            expect(JSON.stringify(k.properties.KeyPolicy)).not.toContain(
                "cloudwatch.amazonaws.com"
            );
        }
        if (name === "govcloud") expect(keyPolicies.length).toBeGreaterThan(0);
    });
});
