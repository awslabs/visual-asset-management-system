/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Asset Data Catalog catalog pipeline: the state machine's states, routes, Map,
 * retrier and timeout chain read from the rendered ASL; the ten functions; each role's statements; the
 * Fargate job role; the registration; and a structural check of the whole ASL (every state reachable, every
 * Next, Default and Catch target exists, a terminal state is reachable from each state).
 *
 * The test imports nothing from the modules it tests except the reason constants: every value is read from the
 * synthesized templates. Synth cannot prove IAM or a change set: `iam-derivation.md` derives each action from
 * the AWS Service Reference and the live runs each grant.
 */

import * as fs from "fs";
import * as path from "path";
import { Resource, SynthResult, TemplateName } from "../../support/templateSynth";
import { roleInlineSize } from "../../support/iamPolicySize";
import { assetDataCatalogSynth } from "./support/assetDataCatalogSynth";

jest.setTimeout(900_000);

const ADDON_STACK = /AssetDataCatalogBuilderNestedStack/;
const REPO = path.join(__dirname, "..", "..", "..", "..");
const BUNDLE = path.join(REPO, "backendPipelines", "system", "assetDataCatalog", "vamsSchema");

const ZIP_HANDLERS = [
    "vamsExecuteAssetDataCatalogPipeline.lambda_handler",
    "openPipeline.lambda_handler",
    "claimAndRoute.lambda_handler",
    "collectFargateResult.lambda_handler",
    "writeReport.lambda_handler",
    "pipelineEnd.lambda_handler",
];
const IMAGE_HANDLERS = [
    "catalogGate.lambda_handler",
    "resolveSchema.lambda_handler",
    "extractFile.lambda_handler",
    "commitCatalog.lambda_handler",
];
const ALL_HANDLERS = [...ZIP_HANDLERS, ...IMAGE_HANDLERS];

const inAddon = (resources: Resource[]) => resources.filter((r) => ADDON_STACK.test(r.stack));

/** The handler a function runs: `Handler` (zip) or the image `CMD` (image). */
const handlerOf = (fn: Resource): string =>
    fn.properties.Handler ?? fn.properties.ImageConfig?.Command?.[0] ?? "";

function catalogFunction(s: SynthResult, handler: string): Resource {
    const found = inAddon(s.ofType("AWS::Lambda::Function")).filter(
        (f) => handlerOf(f) === handler
    );
    expect(found).toHaveLength(1);
    return found[0];
}

/** The state machine's definition, with each token replaced so it parses. */
function asl(s: SynthResult): any {
    const machines = inAddon(s.ofType("AWS::StepFunctions::StateMachine"));
    expect(machines).toHaveLength(1);
    const definition = machines[0].properties.DefinitionString;
    if (typeof definition === "string") return JSON.parse(definition);
    const [separator, parts] = definition["Fn::Join"] as [string, any[]];
    return JSON.parse(parts.map((p) => (typeof p === "string" ? p : "CFN_TOKEN")).join(separator));
}

const machine = (s: SynthResult) => inAddon(s.ofType("AWS::StepFunctions::StateMachine"))[0];

interface Statement {
    actions: string[];
    resources: string[];
    raw: any;
}

/** The `Allow` statements of a role, from its inline policies and every policy that names it. */
function roleStatements(s: SynthResult, roleId: string): Statement[] {
    const policies = inAddon([
        ...s.ofType("AWS::IAM::Policy"),
        ...s.ofType("AWS::IAM::ManagedPolicy"),
    ]).filter((p) => JSON.stringify(p.properties.Roles ?? []).includes(`"${roleId}"`));
    const role = inAddon(s.ofType("AWS::IAM::Role")).find((r) => r.logicalId === roleId);
    const docs = [
        ...policies.map((p) => p.properties.PolicyDocument),
        ...((role?.properties.Policies ?? []) as any[]).map((p) => p.PolicyDocument),
    ];
    return docs
        .flatMap((d) => (d?.Statement ?? []) as any[])
        .filter((st) => st.Effect === "Allow")
        .map((st) => ({
            actions: ([] as string[]).concat(st.Action ?? []),
            resources: ([] as any[]).concat(st.Resource ?? []).map((r) => SynthResult.flatten(r)),
            raw: st,
        }));
}

const roleOf = (fn: Resource): string => fn.properties.Role["Fn::GetAtt"][0];
const fnStatements = (s: SynthResult, handler: string) =>
    roleStatements(s, roleOf(catalogFunction(s, handler)));
const actions = (sts: Statement[]) => new Set(sts.flatMap((st) => st.actions));
const has = (sts: Statement[], action: string, match: (r: string) => boolean = () => true) =>
    sts.some((st) => st.actions.includes(action) && st.resources.some(match));

const FARGATE = {
    mutate: (c: any) => {
        c.app.useGlobalVpc.enabled = true;
        c.app.addons.useAssetDataCatalog.catalog.useFargateExtractor = true;
    },
    mutateKey: "assetDataCatalogFargate",
};

let commercial: SynthResult;
let fargate: SynthResult;
beforeAll(() => {
    commercial = assetDataCatalogSynth("commercial");
    fargate = assetDataCatalogSynth("commercial", FARGATE);
});

describe("the machine has the documented states", () => {
    test("top-level states, choices and the timeout", () => {
        const def = asl(commercial);
        expect(Object.keys(def.States).sort()).toEqual(
            [
                "CatalogGateTask",
                "ResolveSchemaTask",
                "ExtractChoice",
                "ExtractMap",
                "NoItemsPass",
                "CommitTask",
                "WriteReportTask",
                "PipelineEndTask",
                "HandleCatalogError",
                "GateOutcomeChoice",
                "ResolveOutcomeChoice",
                "CommitOutcomeChoice",
            ].sort()
        );
        expect(def.StartAt).toBe("CatalogGateTask");
        const s = def.States;
        expect(s.ExtractChoice.Choices).toEqual([
            { Variable: "$.itemCount", NumericGreaterThan: 0, Next: "ExtractMap" },
        ]);
        expect(s.ExtractChoice.Default).toBe("NoItemsPass");
        expect(s.NoItemsPass.Type).toBe("Pass");
        expect(s.NoItemsPass.Next).toBe("CommitTask");
        expect(s.ExtractMap.Next).toBe("CommitTask");
        expect(def.TimeoutSeconds).toBe(20700);
        for (const [choice, next] of [
            ["GateOutcomeChoice", "ResolveSchemaTask"],
            ["ResolveOutcomeChoice", "ExtractChoice"],
            ["CommitOutcomeChoice", "WriteReportTask"],
        ]) {
            expect(s[choice].Choices).toEqual([
                { Variable: "$.outcome", IsPresent: true, Next: "WriteReportTask" },
            ]);
            expect(s[choice].Default).toBe(next);
        }
        expect(s.CatalogGateTask.Next).toBe("GateOutcomeChoice");
        expect(s.ResolveSchemaTask.Next).toBe("ResolveOutcomeChoice");
        expect(s.CommitTask.Next).toBe("CommitOutcomeChoice");
        expect(s.WriteReportTask.Next).toBe("PipelineEndTask");
        expect(s.PipelineEndTask.End).toBe(true);
    });

    test("every Lambda task but CommitTask takes $ and returns its Payload", () => {
        const s = asl(commercial).States;
        for (const name of [
            "CatalogGateTask",
            "ResolveSchemaTask",
            "WriteReportTask",
            "PipelineEndTask",
        ]) {
            expect(s[name].OutputPath).toBe("$.Payload");
            expect(s[name].Parameters["Payload.$"]).toBe("$");
        }
    });
});

describe("the timeout chain nests", () => {
    test("[attempt, state, machine, task] = [6300, 7200, 20700, 21600]", () => {
        const def = asl(fargate);
        const job = def.States.ExtractMap.ItemProcessor.States.FargateExtractJob;
        const jobDefs = inAddon(fargate.ofType("AWS::Batch::JobDefinition"));
        expect(jobDefs).toHaveLength(1);
        const attempt = jobDefs[0].properties.Timeout.AttemptDurationSeconds;
        const state = job.TimeoutSeconds;
        const machineTimeout = def.TimeoutSeconds;
        const bundle = JSON.parse(fs.readFileSync(path.join(BUNDLE, "pipeline.json"), "utf-8"));
        const task = Number(bundle.executionConfig.taskTimeout);
        expect([attempt, state, machineTimeout, task]).toEqual([6300, 7200, 20700, 21600]);
        expect(attempt).toBeLessThanOrEqual(state);
        expect(state + 900).toBeLessThanOrEqual(machineTimeout);
        expect(machineTimeout).toBeLessThan(task);
        expect(job.Parameters.Timeout).toBeUndefined();
        expect(
            (job.Catch as any[]).some(
                (c) =>
                    c.ErrorEquals.includes("States.ALL") || c.ErrorEquals.includes("States.Timeout")
            )
        ).toBe(true);
    });

    test("the Fargate job retries only an infrastructure fault, three attempts", () => {
        const jobDef = inAddon(fargate.ofType("AWS::Batch::JobDefinition"))[0];
        expect(jobDef.properties.RetryStrategy.Attempts).toBe(3);
        expect(jobDef.properties.ContainerProperties.ResourceRequirements).toEqual(
            expect.arrayContaining([
                { Type: "VCPU", Value: "4" },
                { Type: "MEMORY", Value: "16384" },
            ])
        );
        expect(jobDef.properties.ContainerProperties.EphemeralStorage.SizeInGiB).toBe(200);
        const env = jobDef.properties.ContainerProperties.Environment as any[];
        expect(env).toEqual(expect.arrayContaining([{ Name: "CATALOG_RUN_MODE", Value: "batch" }]));
    });

    test("without the Fargate arm there is no Batch resource and the machine keeps its timeout", () => {
        for (const type of [
            "AWS::Batch::JobDefinition",
            "AWS::Batch::JobQueue",
            "AWS::Batch::ComputeEnvironment",
        ]) {
            expect(inAddon(commercial.ofType(type))).toHaveLength(0);
        }
        expect(asl(commercial).TimeoutSeconds).toBe(20700);
    });
});

describe("ExtractMap runs standard children", () => {
    test.each([
        ["without the Fargate arm", false],
        ["with the Fargate arm", true],
    ])("%s", (_label, withFargate) => {
        const s = withFargate ? fargate : commercial;
        const map = asl(s).States.ExtractMap;
        expect(map.ItemProcessor.ProcessorConfig).toEqual({
            Mode: "DISTRIBUTED",
            ExecutionType: "STANDARD",
        });
        expect(map.MaxConcurrency).toBe(10);
        expect(map.ToleratedFailurePercentage ?? 0).toBe(0);
        expect(map.ItemReader.Resource).toMatch(/:states:::s3:getObject$/);
        expect(map.ItemReader.ReaderConfig.InputType).toBe("JSON");
        expect(map.ItemReader.Parameters["Key.$"]).toBe("$.planKey");
        expect(map.ResultWriter.Parameters.Bucket).toBeDefined();
        expect(map.ResultWriter.Parameters["Prefix.$"]).toBe("$.mapResultKeyPrefix");
        expect(map.ItemSelector).toEqual({
            "item.$": "$$.Map.Item.Value",
            "run.$": "$.run",
            "databaseId.$": "$.databaseId",
            "assetId.$": "$.assetId",
            "changeUserId.$": "$.changeUserId",
            "workflowExecutionId.$": "$.workflowExecutionId",
            "auxRunPrefix.$": "$.auxRunPrefix",
            "schema.$": "$.schema",
        });
        const child = map.ItemProcessor.States;
        const expected = [
            "ClaimAndRouteTask",
            "SizeChoice",
            "ExtractFileTask",
            "SkipTooLargePass",
            "SkippedClaimedPass",
            "UnknownRoutePass",
            "ExtractTimeoutPass",
            "ExtractErrorPass",
        ];
        if (withFargate)
            expected.push("FargateExtractJob", "FargateJobFailedPass", "CollectFargateResultTask");
        expect(Object.keys(child).sort()).toEqual(expected.sort());
        expect(map.ItemProcessor.StartAt).toBe("ClaimAndRouteTask");

        const route = (value: string, next: string) => ({
            Variable: "$.route",
            StringEquals: value,
            Next: next,
        });
        expect(child.SizeChoice.Choices).toEqual([
            route("lambda", "ExtractFileTask"),
            ...(withFargate ? [route("fargate", "FargateExtractJob")] : []),
            route("tooLarge", "SkipTooLargePass"),
            route("skippedClaimed", "SkippedClaimedPass"),
        ]);
        // An unknown route records one failed item instead of failing the Map (tolerated failure 0).
        expect(child.SizeChoice.Default).toBe("UnknownRoutePass");
        const params = (reason: string, status: string) => ({
            status,
            reason,
            "relativeFileKey.$": "$.item.relativeFileKey",
            "versionId.$": "$.item.versionId",
        });
        expect(child.SkipTooLargePass.Parameters).toEqual(
            params("fileTooLargeForLambda", "skipped")
        );
        expect(child.SkippedClaimedPass.Parameters).toEqual(params("skippedClaimed", "skipped"));
        expect(child.ExtractTimeoutPass.Parameters).toEqual(params("extractTimeout", "failed"));
        expect(child.ExtractErrorPass.Parameters).toEqual(params("extractError", "failed"));
        expect(child.UnknownRoutePass.Parameters).toEqual(params("extractRouteUnknown", "failed"));
        // The Lambda extraction has its own bound, so a hung invocation raises States.Timeout inside the child.
        expect(child.ExtractFileTask.TimeoutSeconds).toBe(930);
        expect(child.ClaimAndRouteTask.TimeoutSeconds).toBe(90);
        // The item cap: the ItemReader's backstop equals the value resolveSchema plans to.
        const resolveEnv = catalogFunction(s, "resolveSchema.lambda_handler").properties.Environment
            .Variables;
        expect(map.ItemReader.ReaderConfig.MaxItems).toBe(
            Number(resolveEnv.DATA_CATALOG_RUN_ITEMS_MAX) +
                Number(resolveEnv.DATA_CATALOG_RUN_FARGATE_ITEMS_MAX)
        );
        expect(child.ExtractFileTask.Catch).toEqual([
            {
                ErrorEquals: ["States.Timeout", "Sandbox.Timedout"],
                ResultPath: "$.error",
                Next: "ExtractTimeoutPass",
            },
            { ErrorEquals: ["States.ALL"], ResultPath: "$.error", Next: "ExtractErrorPass" },
        ]);
        expect(child.ClaimAndRouteTask.Catch).toEqual([
            { ErrorEquals: ["States.ALL"], ResultPath: "$.error", Next: "ExtractErrorPass" },
        ]);
        if (withFargate) {
            const job = child.FargateExtractJob;
            expect(job.Resource).toMatch(/:states:::batch:submitJob\.sync$/);
            expect(job.Parameters.Tags).toEqual({
                "vams:stackname": expect.any(String),
                "vams:pipeline": "assetDataCatalog",
            });
            expect(job.Parameters.ContainerOverrides.Environment).toEqual(
                expect.arrayContaining([
                    { Name: "CATALOG_ITEM_S3_URI", "Value.$": "$.itemS3Uri" },
                    { Name: "CATALOG_RESULT_S3_URI", "Value.$": "$.resultS3Uri" },
                ])
            );
            expect(job.ResultPath).toBeNull();
            expect(job.Next).toBe("CollectFargateResultTask");
            expect(job.Catch).toEqual([
                {
                    ErrorEquals: ["States.ALL"],
                    ResultPath: "$.error",
                    Next: "FargateJobFailedPass",
                },
            ]);
            expect(child.FargateJobFailedPass.Parameters).toEqual(
                params("fargateJobFailed", "failed")
            );
            expect(child.CollectFargateResultTask.Parameters["Payload.$"]).toBe("$");
            // The revision-less job definition ARN.
            expect(JSON.stringify(job.Parameters.JobDefinition)).not.toMatch(/:\d+"$/);
        }
    });
});

describe("CommitTask retries a held lease", () => {
    test("the retrier and the payload", () => {
        const commit = asl(commercial).States.CommitTask;
        expect(commit.Retry).toEqual(
            expect.arrayContaining([
                {
                    ErrorEquals: ["CommitLeaseHeld"],
                    IntervalSeconds: 15,
                    BackoffRate: 2,
                    MaxDelaySeconds: 300,
                    MaxAttempts: 12,
                },
            ])
        );
        // The replay retrier: a step after the guard that raised is run again, bounded, and the
        // retrier names an error only the handler raises (never a timeout or States.ALL).
        expect(commit.Retry).toEqual(
            expect.arrayContaining([
                {
                    ErrorEquals: ["CommitReplayPending"],
                    IntervalSeconds: 10,
                    BackoffRate: 2,
                    MaxAttempts: 2,
                },
            ])
        );
        const replayAt = commit.Retry.findIndex((r: any) =>
            r.ErrorEquals.includes("CommitReplayPending")
        );
        const leaseAt = commit.Retry.findIndex((r: any) =>
            r.ErrorEquals.includes("CommitLeaseHeld")
        );
        expect(replayAt).toBeGreaterThan(leaseAt);
        expect(commit.Parameters.Payload["state.$"]).toBe("$");
        expect(commit.Parameters.Payload["retryCount.$"]).toBe("$$.State.RetryCount");
        // The only Lambda task whose payload is not $.
        const others = Object.entries(asl(commercial).States).filter(
            ([name, st]: [string, any]) =>
                name !== "CommitTask" && st.Type === "Task" && st.Parameters?.Payload !== undefined
        );
        expect(others).toEqual([]);
    });
});

describe("every step but PipelineEndTask catches into HandleCatalogError", () => {
    test("the catches", () => {
        const s = asl(commercial).States;
        for (const name of [
            "CatalogGateTask",
            "ResolveSchemaTask",
            "ExtractMap",
            "CommitTask",
            "WriteReportTask",
        ]) {
            expect(s[name].Catch).toEqual([
                { ErrorEquals: ["States.ALL"], ResultPath: "$.error", Next: "HandleCatalogError" },
            ]);
        }
        expect(s.HandleCatalogError.Type).toBe("Pass");
        expect(s.HandleCatalogError.Next).toBe("PipelineEndTask");
        expect(s.PipelineEndTask.Catch).toBeUndefined();
    });
});

/** Every state's successors: Next, Default, each Choice's Next and each Catch's Next. */
function successors(state: any): string[] {
    const out: string[] = [];
    if (state.Next) out.push(state.Next);
    if (state.Default) out.push(state.Default);
    for (const c of state.Choices ?? []) out.push(c.Next);
    for (const c of state.Catch ?? []) out.push(c.Next);
    return out;
}

function checkGraph(states: Record<string, any>, startAt: string): string[] {
    const problems: string[] = [];
    const names = new Set(Object.keys(states));
    if (!names.has(startAt)) problems.push(`StartAt ${startAt} is not a state`);
    for (const [name, st] of Object.entries(states)) {
        for (const next of successors(st)) {
            if (!names.has(next)) problems.push(`${name} -> ${next} is not a state`);
        }
        const terminal = st.End === true || ["Succeed", "Fail"].includes(st.Type);
        if (!terminal && successors(st).length === 0) problems.push(`${name} has no way out`);
        if (st.Type === "Choice" && !st.Default) {
            // A Choice with no Default raises States.NoChoiceMatched, which the enclosing Map catches.
            problems.push(`${name}: no Default`);
        }
    }
    const seen = new Set<string>();
    const queue = [startAt];
    while (queue.length) {
        const n = queue.shift()!;
        if (seen.has(n) || !states[n]) continue;
        seen.add(n);
        queue.push(...successors(states[n]));
    }
    for (const n of names) if (!seen.has(n)) problems.push(`${n} is unreachable`);
    return problems;
}

describe("the ASL is structurally sound", () => {
    test.each([
        ["without the Fargate arm", false],
        ["with the Fargate arm", true],
    ])("%s: reachable, every target exists, bounded", (_label, withFargate) => {
        const s = withFargate ? fargate : commercial;
        const def = asl(s);
        expect(checkGraph(def.States, def.StartAt)).toEqual([]);
        const child = def.States.ExtractMap.ItemProcessor;
        expect(checkGraph(child.States, child.StartAt)).toEqual([]);
        // Every Task state has its own bound, so each Catch on States.ALL also catches its timeout.
        const allTasks = [
            ...Object.entries(def.States),
            ...(Object.entries(child.States) as [string, any][]),
        ].filter(([, st]: [string, any]) => st.Type === "Task");
        expect(
            allTasks
                .filter(([, st]: [string, any]) => st.TimeoutSeconds === undefined)
                .map(([n]) => n)
        ).toEqual([]);
        // No unbounded Map concurrency anywhere.
        expect(def.States.ExtractMap.MaxConcurrency).toBeGreaterThan(0);
        expect(def.States.ExtractMap.MaxConcurrency).toBeLessThanOrEqual(100);
        // Every Task state's own TimeoutSeconds, where set, is inside the machine's.
        const tasks = [
            ...Object.values(def.States),
            ...(Object.values(child.States) as any[]),
        ].filter((st: any) => st.Type === "Task");
        for (const st of tasks as any[]) {
            if (st.TimeoutSeconds !== undefined)
                expect(st.TimeoutSeconds + 900).toBeLessThanOrEqual(def.TimeoutSeconds);
        }
        // The definition is far below the 1 MB definition limit.
        expect(JSON.stringify(def).length).toBeLessThan(64 * 1024);
    });
});

describe("the ten functions", () => {
    test("one function per handler, no fixed names, the image shape", () => {
        for (const handler of ALL_HANDLERS) {
            const fn = catalogFunction(commercial, handler);
            expect(fn.properties.FunctionName).toBeUndefined();
        }
        for (const handler of IMAGE_HANDLERS) {
            const fn = catalogFunction(commercial, handler);
            expect(fn.properties.PackageType).toBe("Image");
            expect(fn.properties.Architectures).toEqual(["x86_64"]);
        }
        for (const handler of ZIP_HANDLERS) {
            const fn = catalogFunction(commercial, handler);
            expect(fn.properties.Layers).toHaveLength(1);
        }
        const extract = catalogFunction(commercial, "extractFile.lambda_handler");
        expect(extract.properties.MemorySize).toBe(4096);
        expect(extract.properties.EphemeralStorage.Size).toBe(10240);
        expect(extract.properties.Timeout).toBe(900);
        expect(catalogFunction(commercial, "catalogGate.lambda_handler").properties.Timeout).toBe(
            300
        );
        // openPipeline ends well before vamsExecute's own timeout and its 910 s read timeout.
        expect(catalogFunction(commercial, "openPipeline.lambda_handler").properties.Timeout).toBe(
            300
        );
        expect(
            catalogFunction(commercial, "vamsExecuteAssetDataCatalogPipeline.lambda_handler")
                .properties.Timeout
        ).toBe(900);
    });

    test("every image function shares one image asset", () => {
        const images = IMAGE_HANDLERS.map((h) =>
            JSON.stringify(catalogFunction(commercial, h).properties.Code.ImageUri)
        );
        expect(new Set(images).size).toBe(1);
    });

    test("the environment every catalog function carries, and no key map", () => {
        for (const handler of ALL_HANDLERS) {
            const env = catalogFunction(commercial, handler).properties.Environment.Variables;
            for (const key of [
                "ASSET_DATA_CATALOG_STATE_STORAGE_TABLE_NAME",
                "ASSET_STORAGE_TABLE_NAME",
                "S3_ASSET_BUCKETS_STORAGE_TABLE_NAME",
                "WORKFLOW_EXECUTION_STORAGE_TABLE_V2_NAME",
                "ASSET_DATA_CATALOG_GLUE_DATABASE",
                "ASSET_AUXILIARY_BUCKET_NAME",
                "DATA_CATALOG_CATALOG_MAX_LAMBDA_EXTRACT_FILE_SIZE_MB",
                "DATA_CATALOG_CATALOG_USE_FARGATE_EXTRACTOR",
            ]) {
                expect(env[key]).toBeDefined();
            }
            expect(env.DATA_CATALOG_CONDITIONAL_COPY_SUPPORTED).toBe("true");
            expect(env.DATA_CATALOG_BUCKET_KMS_KEY_ARNS).toBeUndefined();
            // Lambda caps a function's environment at 4 KB.
            expect(JSON.stringify(env).length).toBeLessThan(4096);
        }
        expect(JSON.stringify(asl(commercial))).not.toContain("bucketKmsKeyArns");
        const commit = catalogFunction(commercial, "commitCatalog.lambda_handler");
        expect(
            commit.properties.Environment.Variables.ASSET_DATA_CATALOG_ASSET_SYNC_QUEUE_URL
        ).toBeDefined();
    });

    test("the conditional copy is off outside aws", () => {
        const gov = assetDataCatalogSynth("govcloud");
        const env = catalogFunction(gov, "catalogGate.lambda_handler").properties.Environment
            .Variables;
        expect(env.DATA_CATALOG_CONDITIONAL_COPY_SUPPORTED).toBe("false");
    });
});

describe("logging", () => {
    test("level ALL, no execution data, one destination; tracing as the repo's pipelines", () => {
        const sm = machine(commercial).properties;
        expect(sm.LoggingConfiguration.Level).toBe("ALL");
        expect(sm.LoggingConfiguration.IncludeExecutionData).toBe(false);
        expect(sm.LoggingConfiguration.Destinations).toHaveLength(1);
        expect(JSON.stringify(sm.LoggingConfiguration.Destinations[0])).toContain(
            "AssetDataCatalogStateMachineLogGroup"
        );
        expect(sm.TracingConfiguration.Enabled).toBe(true);
    });

    test("the Fargate job writes to the add-on's extract log group", () => {
        const jobDef = inAddon(fargate.ofType("AWS::Batch::JobDefinition"))[0];
        const log = jobDef.properties.ContainerProperties.LogConfiguration;
        expect(log.LogDriver).toBe("awslogs");
        expect(JSON.stringify(log.Options["awslogs-group"])).toContain(
            "AssetDataCatalogExtractBatchJobLogGroup"
        );
    });

    test("the construct source sets no logs literal of its own", () => {
        const src = fs.readFileSync(
            path.join(
                __dirname,
                "../../../lib/nestedStacks/addon/assetDataCatalog/catalogPipeline/assetDataCatalog-construct.ts"
            ),
            "utf-8"
        );
        expect(src).toContain("logs: stateMachineLogs(");
        expect(src).not.toContain("includeExecutionData");
        expect(src).not.toMatch(/new tasks\.BatchSubmitJob\(/);
        expect(src).not.toMatch(/grantBatchStateTimeoutCleanup/);
    });
});

const ASSET_BUCKET = /AssetBucket|assetBucket/;
const AUX_RUN_OBJECT = /\/pipelines\/system-asset-data-catalog\/\*\/catalog-(plan|fargate)\//;
const isTable = (name: string) => (r: string) => r.includes(name) && !r.includes("/index/");

describe("least privilege of the five functions whose handlers exist", () => {
    test("the gate", () => {
        const sts = fnStatements(commercial, "catalogGate.lambda_handler");
        expect(has(sts, "s3:GetBucketVersioning")).toBe(true);
        expect(has(sts, "s3:GetEncryptionConfiguration")).toBe(true);
        expect(has(sts, "s3:ListBucket")).toBe(true);
        expect(has(sts, "s3:GetObject")).toBe(true);
        expect(has(sts, "dynamodb:Query", (r) => r.endsWith("/index/AssetLocationGSI"))).toBe(true);
        expect(has(sts, "dynamodb:Query", (r) => r.includes("/index/*"))).toBe(false);
        for (const a of ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem"]) {
            expect(has(sts, a, isTable("AssetDataCatalogStateStorageTable"))).toBe(true);
        }
        for (const a of [
            "s3:PutObject",
            "s3:DeleteObjectVersion",
            "s3:GetBucketEncryption",
            "dynamodb:Scan",
            "dynamodb:DeleteItem",
        ]) {
            expect(actions(sts).has(a)).toBe(false);
        }
    });

    test("resolveSchema", () => {
        const sts = fnStatements(commercial, "resolveSchema.lambda_handler");
        for (const a of [
            "s3:ListBucketVersions",
            "s3:ListBucket",
            "s3:GetObject",
            "s3:GetObjectVersion",
        ]) {
            expect(actions(sts).has(a)).toBe(true);
        }
        // The plan files go to the auxiliary bucket's pipelines/ prefix; the only asset-bucket write is the
        // stamped .vams-catalog/schema.json.
        const puts = sts.filter((st) => st.actions.includes("s3:PutObject"));
        expect(puts).toHaveLength(2);
        const aux = puts.filter((st) => JSON.stringify(st.raw).includes("AssetAuxiliary"));
        expect(aux).toHaveLength(1);
        expect(
            aux[0].resources.every((r) => r.endsWith("/pipelines/system-asset-data-catalog/*"))
        ).toBe(true);
        const schemaWrite = puts.filter((st) => st !== aux[0]);
        expect(
            schemaWrite[0].resources.every((r) => r.endsWith("/*/.vams-catalog/schema.json"))
        ).toBe(true);
        expect(actions(sts).has("s3:DeleteObjectVersion")).toBe(false);
        for (const a of ["dynamodb:GetItem", "dynamodb:Query", "dynamodb:UpdateItem"]) {
            expect(has(sts, a, isTable("AssetDataCatalogStateStorageTable"))).toBe(true);
        }
        expect(has(sts, "dynamodb:PutItem")).toBe(false);
    });

    test("openPipeline, pipelineEnd and vamsExecute", () => {
        const open = fnStatements(commercial, "openPipeline.lambda_handler");
        expect(has(open, "states:StartExecution")).toBe(true);
        expect(has(open, "events:PutEvents")).toBe(true);
        expect(has(open, "states:SendTaskFailure")).toBe(true);
        expect(actions(open).has("states:SendTaskSuccess")).toBe(false);
        expect(actions(open).has("s3:GetObject")).toBe(false);

        const end = fnStatements(commercial, "pipelineEnd.lambda_handler");
        expect(has(end, "states:SendTaskSuccess")).toBe(true);
        expect(has(end, "states:SendTaskFailure")).toBe(true);
        expect([...actions(end)].filter((a) => a.startsWith("batch:"))).toEqual([]);
        expect(
            catalogFunction(commercial, "pipelineEnd.lambda_handler").properties.Environment
                .Variables.BATCH_JOB_QUEUES
        ).toBeUndefined();

        const vx = fnStatements(commercial, "vamsExecuteAssetDataCatalogPipeline.lambda_handler");
        expect(has(vx, "lambda:InvokeFunction")).toBe(true);
        expect(has(vx, "states:SendTaskFailure")).toBe(true);
        expect(has(vx, "s3:GetObject", (r) => r.endsWith("pipelines/*"))).toBe(true);
        expect(actions(vx).has("states:StartExecution")).toBe(false);
        expect(
            catalogFunction(commercial, "vamsExecuteAssetDataCatalogPipeline.lambda_handler")
                .properties.Environment.Variables.OPEN_PIPELINE_FUNCTION_NAME
        ).toBeDefined();
    });

    test("task tokens are scoped to the account and Region and held by three roles only", () => {
        for (const handler of ALL_HANDLERS) {
            const sts = fnStatements(commercial, handler);
            const holds =
                actions(sts).has("states:SendTaskFailure") ||
                actions(sts).has("states:SendTaskSuccess");
            const expected = [
                "vamsExecuteAssetDataCatalogPipeline.lambda_handler",
                "openPipeline.lambda_handler",
                "pipelineEnd.lambda_handler",
            ].includes(handler);
            expect([handler, holds]).toEqual([handler, expected]);
            for (const st of sts.filter((x) =>
                x.actions.some((a) => a.startsWith("states:SendTask"))
            )) {
                expect(st.resources).toEqual([expect.stringMatching(/:states:.*:.*:\*$/)]);
            }
        }
    });
});

describe("the item cap bounds the Map below the machine timeout", () => {
    /**
     * The most one Task state can take: its own bound plus the waits of every retrier on it (the Step Functions
     * defaults where a field is absent). A retrier that matches a timeout would run a timed-out attempt again, so
     * none may.
     */
    function cost(state: any): number {
        expect(state.TimeoutSeconds).toBeGreaterThan(0);
        let waits = 0;
        for (const r of (state.Retry ?? []) as any[]) {
            for (const e of ["States.ALL", "States.Timeout", "Sandbox.Timedout"]) {
                expect(r.ErrorEquals).not.toContain(e);
            }
            for (let i = 0; i < (r.MaxAttempts ?? 3); i++) {
                waits += Math.min(
                    (r.IntervalSeconds ?? 1) * (r.BackoffRate ?? 2) ** i,
                    r.MaxDelaySeconds ?? Infinity
                );
            }
        }
        return state.TimeoutSeconds + waits;
    }

    /** The worst case of a run: every state at its bound and every retrier at its waits, no slack. */
    function worstCase(def: any, env: Record<string, string>) {
        const s = def.States;
        const top = [
            "CatalogGateTask",
            "ResolveSchemaTask",
            "CommitTask",
            "WriteReportTask",
            "PipelineEndTask",
        ];
        const nonMap = top.map((n) => cost(s[n])).reduce((a: number, b: number) => a + b, 0);
        const child = s.ExtractMap.ItemProcessor.States;
        const lambdaItem = cost(child.ClaimAndRouteTask) + cost(child.ExtractFileTask);
        const concurrency = s.ExtractMap.MaxConcurrency;
        const lambdaItems = Number(env.DATA_CATALOG_RUN_ITEMS_MAX);
        const fargateItems = Number(env.DATA_CATALOG_RUN_FARGATE_ITEMS_MAX);
        expect(s.ExtractMap.ItemReader.ReaderConfig.MaxItems).toBe(lambdaItems + fargateItems);
        // At most one Fargate-routed item per slot, in the first wave.
        expect(fargateItems).toBeLessThanOrEqual(concurrency);
        const fargateWave =
            fargateItems > 0
                ? cost(child.ClaimAndRouteTask) +
                  cost(child.FargateExtractJob) +
                  cost(child.CollectFargateResultTask)
                : 0;
        const map = fargateWave + Math.ceil(lambdaItems / concurrency) * lambdaItem;
        return { total: nonMap + map, nonMap, map, lambdaItems, fargateItems };
    }

    test("the cap, the budget and the Python default agree", () => {
        const def = asl(commercial);
        const env = catalogFunction(commercial, "resolveSchema.lambda_handler").properties
            .Environment.Variables;
        const w = worstCase(def, env);
        // No slack: the worst case is inside the machine timeout.
        expect(w.total).toBeLessThanOrEqual(def.TimeoutSeconds);
        expect([w.lambdaItems, w.fargateItems]).toEqual([130, 0]);
        // Each of the commit's two replays does a few calls the ASL sum does not count (it counts the waits): at
        // 120 s each they still fit inside the machine timeout with the cap's 13 waves.
        expect(w.total + 2 * 120).toBeLessThanOrEqual(def.TimeoutSeconds);
        // Control: one more wave would not fit.
        expect(w.total + 1048).toBeGreaterThan(def.TimeoutSeconds);
        // Every Lambda state has the short service-error retrier, not CDK's default of 6 attempts.
        const child = def.States.ExtractMap.ItemProcessor.States;
        for (const st of [...Object.values(def.States), ...Object.values(child)] as any[]) {
            if (
                st.Type !== "Task" ||
                !String(JSON.stringify(st.Resource)).includes("lambda:invoke")
            )
                continue;
            const service = (st.Retry as any[]).filter((r) =>
                r.ErrorEquals.includes("Lambda.ServiceException")
            );
            expect(service).toEqual([
                expect.objectContaining({ MaxAttempts: 3, IntervalSeconds: 2, BackoffRate: 2 }),
            ]);
        }
        const constants = fs.readFileSync(
            path.join(REPO, "backendPipelines/system/assetDataCatalog/lambda/catalogConstants.py"),
            "utf-8"
        );
        expect(/^RUN_ITEMS_MAX_DEFAULT = (\d+)$/m.exec(constants)?.[1]).toBe(String(w.lambdaItems));
        expect(/^CATALOG_STATE_MACHINE_TIMEOUT_SECONDS = (\d+)$/m.exec(constants)?.[1]).toBe(
            String(def.TimeoutSeconds)
        );
    });

    test("with the Fargate extractor: a second cap, and the worst case still fits", () => {
        const def = asl(fargate);
        const env = catalogFunction(fargate, "resolveSchema.lambda_handler").properties.Environment
            .Variables;
        const w = worstCase(def, env);
        expect([w.lambdaItems, w.fargateItems]).toEqual([60, 10]);
        expect(w.total).toBeLessThanOrEqual(def.TimeoutSeconds);
        expect(w.total + 1048).toBeGreaterThan(def.TimeoutSeconds);
        // The Batch state bound and the job's attempt both fit one Fargate item inside the Map's budget.
        const job = def.States.ExtractMap.ItemProcessor.States.FargateExtractJob;
        expect(job.TimeoutSeconds).toBe(7200);
    });

    test("the cap follows the Map concurrency", () => {
        const wide = assetDataCatalogSynth("commercial", {
            mutate: (c: any) =>
                (c.app.addons.useAssetDataCatalog.catalog.distributedMapMaxConcurrency = 100),
            mutateKey: "catalogConcurrency100",
        });
        const env = catalogFunction(wide, "resolveSchema.lambda_handler").properties.Environment
            .Variables;
        const w = worstCase(asl(wide), env);
        expect(w.lambdaItems).toBe(1300);
        expect(w.total).toBeLessThanOrEqual(asl(wide).TimeoutSeconds);
    });
});

describe("the five later steps take the catalogWrite row", () => {
    const LATER = [
        "claimAndRoute.lambda_handler",
        "extractFile.lambda_handler",
        "collectFargateResult.lambda_handler",
        "commitCatalog.lambda_handler",
        "writeReport.lambda_handler",
    ];
    test("writes only under */.vams-catalog/* on the asset buckets (adapted plan test)", () => {
        // Adapted from the plan's "every catalog role has PutObject on */.vams-catalog/*": only the two steps that
        // write catalog parts carry it (extract stages them, commit prunes them); only the commit deletes versions.
        const WRITERS = ["extractFile.lambda_handler", "commitCatalog.lambda_handler"];
        for (const handler of ALL_HANDLERS) {
            const sts = fnStatements(commercial, handler);
            const catalogPut = has(
                sts,
                "s3:PutObject",
                (r) => r.endsWith("/.vams-catalog/*") || r.endsWith("/.vams-catalog/tables/*")
            );
            expect([handler, catalogPut]).toEqual([handler, WRITERS.includes(handler)]);
            expect([handler, actions(sts).has("s3:DeleteObjectVersion")]).toEqual([
                handler,
                handler === "commitCatalog.lambda_handler",
            ]);
            for (const st of sts) {
                if (!st.actions.some((a) => ["s3:PutObject", "s3:DeleteObjectVersion"].includes(a)))
                    continue;
                for (const r of st.resources) {
                    const schemaFile =
                        handler === "resolveSchema.lambda_handler" &&
                        r.endsWith("/*/.vams-catalog/schema.json");
                    expect(
                        r.endsWith("/.vams-catalog/*") ||
                            r.endsWith("/.vams-catalog/tables/*") ||
                            r.endsWith("/pipelines/*") ||
                            r.endsWith("/pipelines/system-asset-data-catalog/*") ||
                            AUX_RUN_OBJECT.test(r) ||
                            schemaFile
                    ).toBe(true);
                }
            }
        }
        for (const handler of WRITERS) {
            const sts = fnStatements(commercial, handler);
            const versions = sts.filter((st) => st.actions.includes("s3:ListBucketVersions"));
            expect(versions.length).toBeGreaterThan(0);
            for (const st of versions) {
                expect(st.raw.Condition).toBeUndefined();
                expect(st.resources.every((r) => !r.endsWith("/*"))).toBe(true);
            }
        }
    });

    test("the three bookkeeping steps reach no asset bucket's catalog folders", () => {
        for (const handler of [
            "claimAndRoute.lambda_handler",
            "collectFargateResult.lambda_handler",
            "writeReport.lambda_handler",
        ]) {
            const sts = fnStatements(commercial, handler);
            const reach = sts.some((st) =>
                st.resources.some((r) => r.endsWith("/.vams-catalog/*"))
            );
            expect([handler, reach]).toEqual([handler, false]);
        }
    });

    test("one-role grants: Glue on commit, the asset sync queue on commit, the execution table on claim", () => {
        for (const handler of ALL_HANDLERS) {
            const sts = fnStatements(commercial, handler);
            expect([handler, has(sts, "sqs:SendMessage")]).toEqual([
                handler,
                handler === "commitCatalog.lambda_handler",
            ]);
            const glue = sts.filter((st) => st.actions.some((a) => a.startsWith("glue:")));
            expect([handler, glue.length > 0]).toEqual([
                handler,
                handler === "commitCatalog.lambda_handler",
            ]);
            for (const st of glue) {
                for (const r of st.resources) {
                    expect(r).toMatch(
                        /:glue:.*:(catalog|database\/vams_data_catalog_[a-z0-9]+|table\/vams_data_catalog_[a-z0-9]+\/(a_\*|file_index))$/
                    );
                }
            }
            expect([
                handler,
                has(sts, "dynamodb:GetItem", (r) => r.includes("WorkflowExecutionsStorageTableV2")),
            ]).toEqual([handler, handler === "claimAndRoute.lambda_handler"]);
        }
    });

    test("no catalog role is granted batch:TagResource; the machine role is, with the Fargate arm", () => {
        for (const handler of ALL_HANDLERS) {
            expect(actions(fnStatements(fargate, handler)).has("batch:TagResource")).toBe(false);
        }
        const smRole = machine(fargate).properties.RoleArn["Fn::GetAtt"][0];
        const sm = roleStatements(fargate, smRole);
        const tag = sm.filter((st) => st.actions.includes("batch:TagResource"));
        expect(tag).toHaveLength(1);
        expect(tag[0].raw.Condition.StringEquals["aws:RequestTag/vams:pipeline"]).toBe(
            "assetDataCatalog"
        );
        expect(has(sm, "batch:SubmitJob")).toBe(true);
        const plain = roleStatements(
            commercial,
            machine(commercial).properties.RoleArn["Fn::GetAtt"][0]
        );
        expect([...actions(plain)].filter((a) => a.startsWith("batch:"))).toEqual([]);
    });

    test("no asset-bucket write reaches past .vams-catalog/ or the run-I/O area on any role", () => {
        for (const handler of ALL_HANDLERS) {
            for (const st of fnStatements(commercial, handler)) {
                if (!st.actions.includes("s3:PutObject")) continue;
                for (const r of st.resources.filter((x) => ASSET_BUCKET.test(x))) {
                    // .vams-catalog/ parts, or the results path of the run-I/O area (WriteReportTask only).
                    const runIo = r.endsWith("pipelines/*");
                    const schemaFile = r.endsWith("/*/.vams-catalog/schema.json");
                    expect(
                        r.endsWith("/.vams-catalog/*") ||
                            r.endsWith("/.vams-catalog/tables/*") ||
                            runIo ||
                            schemaFile
                    ).toBe(true);
                    if (runIo) expect(handler).toBe("writeReport.lambda_handler");
                    if (schemaFile) expect(handler).toBe("resolveSchema.lambda_handler");
                }
            }
        }
    });

    test("the extractor Lambda writes staged parts only: base prefix, any asset, then .vams-catalog/tables/", () => {
        const sts = fnStatements(commercial, "extractFile.lambda_handler");
        const writes = sts.filter(
            (st) =>
                st.actions.some((a) =>
                    ["s3:PutObject", "s3:PutObjectAcl", "s3:AbortMultipartUpload"].includes(a)
                ) && st.resources.some((r) => ASSET_BUCKET.test(r))
        );
        expect(writes.length).toBeGreaterThan(0);
        for (const st of writes) {
            for (const r of st.resources.filter((x) => ASSET_BUCKET.test(x))) {
                // `<bucket>/<base prefix>*/.vams-catalog/tables/*`, never the whole .vams-catalog/ segment.
                expect(r).toMatch(/\/\*\/\.vams-catalog\/tables\/\*$/);
            }
            expect(st.actions).not.toContain("s3:DeleteObjectVersion");
        }
    });

    test("resolveSchema writes only .vams-catalog/schema.json of an asset bucket, with its ACL", () => {
        const sts = fnStatements(commercial, "resolveSchema.lambda_handler");
        const writes = sts.filter(
            (st) =>
                st.actions.includes("s3:PutObject") &&
                st.resources.some((r) => ASSET_BUCKET.test(r))
        );
        expect(writes.length).toBe(1);
        expect([...writes[0].actions].sort()).toEqual(["s3:PutObject", "s3:PutObjectAcl"]);
        for (const r of writes[0].resources)
            expect(r.endsWith("/*/.vams-catalog/schema.json")).toBe(true);
        expect(actions(sts).has("s3:DeleteObjectVersion")).toBe(false);
    });
});

describe("the Fargate job role", () => {
    test("catalogStage, its own run objects; no DynamoDB, token, queue or Glue action", () => {
        const jobDef = inAddon(fargate.ofType("AWS::Batch::JobDefinition"))[0];
        const roleId = jobDef.properties.ContainerProperties.JobRoleArn["Fn::GetAtt"][0];
        const sts = roleStatements(fargate, roleId);
        expect(has(sts, "s3:GetObjectVersion")).toBe(true);
        expect(has(sts, "s3:PutObject", (r) => r.endsWith("/.vams-catalog/tables/*"))).toBe(true);
        expect(
            has(
                sts,
                "s3:PutObject",
                (r) => r.endsWith("/.vams-catalog/*") && !r.endsWith("/tables/*")
            )
        ).toBe(false);
        expect(actions(sts).has("s3:DeleteObjectVersion")).toBe(false);
        const versions = sts.filter((st) => st.actions.includes("s3:ListBucketVersions"));
        expect(versions.length).toBeGreaterThan(0);
        expect(versions.every((st) => st.raw.Condition === undefined)).toBe(true);
        expect([...actions(sts)].filter((a) => a.startsWith("dynamodb:"))).toEqual([]);
        const auxPuts = sts.filter(
            (st) =>
                st.actions.includes("s3:PutObject") &&
                st.resources.some((r) => AUX_RUN_OBJECT.test(r))
        );
        expect(auxPuts.flatMap((st) => st.resources)).toEqual([
            expect.stringMatching(
                /\/pipelines\/system-asset-data-catalog\/\*\/catalog-fargate\/\*\/result\.json$/
            ),
        ]);
        expect(has(sts, "s3:PutObject", (r) => r.endsWith("/pipelines/*"))).toBe(false);
        for (const a of ["states:SendTaskSuccess", "states:SendTaskFailure", "sqs:SendMessage"]) {
            expect(actions(sts).has(a)).toBe(false);
        }
        expect([...actions(sts)].filter((a) => a.startsWith("glue:"))).toEqual([]);
    });
});

describe("the commit, report and end roles hold exactly their handlers' calls", () => {
    test("commit: the Glue calls glueRegistration.py makes and their dependents, add-on database only", () => {
        const sts = fnStatements(commercial, "commitCatalog.lambda_handler");
        const glue = [...actions(sts)].filter((a) => a.startsWith("glue:")).sort();
        expect(glue).toEqual(
            [
                "glue:BatchCreatePartition",
                "glue:BatchDeletePartition",
                "glue:BatchUpdatePartition",
                "glue:CreateTable",
                "glue:DeletePartition",
                "glue:DeleteTable",
                "glue:GetTable",
                "glue:UpdatePartition",
                "glue:UpdateTable",
            ].sort()
        );
        // The source reads no Glue action the role does not hold, and holds none it does not call.
        const source = fs.readFileSync(
            path.join(REPO, "backendPipelines/system/assetDataCatalog/lambda/glueRegistration.py"),
            "utf-8"
        );
        const called = new Set(
            [...source.matchAll(/glue\.([a-z_]+)\(/g)].map((m) =>
                m[1].replace(/(^|_)([a-z])/g, (_x: string, _u: string, c: string) =>
                    c.toUpperCase()
                )
            )
        );
        // Each call's own action plus the actions Glue also authorises for it.
        const DEPENDENT: Record<string, string[]> = {
            BatchUpdatePartition: ["UpdatePartition"],
            BatchDeletePartition: ["DeletePartition"],
        };
        const needed = new Set<string>();
        for (const c of called) {
            needed.add(`glue:${c}`);
            for (const d of DEPENDENT[c] ?? []) needed.add(`glue:${d}`);
        }
        expect([...needed].sort()).toEqual(glue);
    });

    test("commit: table calls only on the per-asset tables, partition calls only on file_index", () => {
        const sts = fnStatements(commercial, "commitCatalog.lambda_handler");
        const glue = sts.filter((st) => st.actions.some((a) => a.startsWith("glue:")));
        expect(glue).toHaveLength(2);
        const tables = glue.find((st) => st.actions.includes("glue:CreateTable"))!;
        const partitions = glue.find((st) => st.actions.includes("glue:BatchCreatePartition"))!;
        expect(tables.actions.some((a) => a.includes("Partition"))).toBe(false);
        expect(partitions.actions.some((a) => a.endsWith("Table"))).toBe(false);
        expect(tables.resources.filter((r) => r.includes(":table/"))).toEqual([
            expect.stringMatching(/:table\/vams_data_catalog_[a-z0-9]+\/a_\*$/),
        ]);
        expect(partitions.resources.filter((r) => r.includes(":table/"))).toEqual([
            expect.stringMatching(/:table\/vams_data_catalog_[a-z0-9]+\/file_index$/),
        ]);
    });

    test("commit: lists only the catalog runs' prefix of the auxiliary bucket, and reads no asset row", () => {
        const sts = fnStatements(commercial, "commitCatalog.lambda_handler");
        const lists = sts.filter(
            (st) =>
                st.actions.includes("s3:ListBucket") &&
                JSON.stringify(st.raw).includes("AssetAuxiliary")
        );
        expect(lists).toHaveLength(1);
        expect(lists[0].raw.Condition.StringLike["s3:prefix"]).toEqual([
            "pipelines/system-asset-data-catalog/*/*",
        ]);
        expect(has(sts, "dynamodb:GetItem", isTable("AssetStorageTable"))).toBe(false);
        expect(has(sts, "dynamodb:Query", isTable("S3AssetBuckets"))).toBe(false);
        for (const a of ["dynamodb:BatchWriteItem", "dynamodb:UpdateItem", "dynamodb:DeleteItem"]) {
            expect(has(sts, a, isTable("AssetDataCatalogStateStorageTable"))).toBe(true);
        }
    });

    test("report: one UpdateItem on the catalog state, reads under pipelines/, writes only the results", () => {
        const sts = fnStatements(commercial, "writeReport.lambda_handler");
        const dynamo = [...actions(sts)].filter((a) => a.startsWith("dynamodb:"));
        expect(dynamo).toEqual(["dynamodb:UpdateItem"]);
        expect(has(sts, "dynamodb:UpdateItem", isTable("AssetDataCatalogStateStorageTable"))).toBe(
            true
        );
        const auxPuts = sts.filter(
            (st) =>
                st.actions.includes("s3:PutObject") &&
                JSON.stringify(st.raw).includes("AssetAuxiliary")
        );
        expect(auxPuts).toEqual([]);
    });

    test("pipelineEnd: the claim release and the openRuns end stamp on the catalog state, nothing more", () => {
        const sts = fnStatements(commercial, "pipelineEnd.lambda_handler");
        const dynamo = [...actions(sts)].filter((a) => a.startsWith("dynamodb:")).sort();
        expect(dynamo).toEqual([
            "dynamodb:DeleteItem",
            "dynamodb:GetItem",
            "dynamodb:Query",
            "dynamodb:UpdateItem",
        ]);
        for (const st of sts.filter((x) => x.actions.some((a) => a.startsWith("dynamodb:")))) {
            expect(st.resources.every(isTable("AssetDataCatalogStateStorageTable"))).toBe(true);
        }
    });
});

describe("the roles that parse untrusted files", () => {
    const PARSERS = ["extractFile.lambda_handler", "collectFargateResult.lambda_handler"];
    test("hold no DynamoDB action and reach only their own run objects in the auxiliary bucket", () => {
        for (const handler of PARSERS) {
            const sts = fnStatements(commercial, handler);
            expect([handler, [...actions(sts)].filter((a) => a.startsWith("dynamodb:"))]).toEqual([
                handler,
                [],
            ]);
            for (const st of sts) {
                for (const r of st.resources.filter((x) => /AssetAuxiliary/.test(x))) {
                    expect([handler, AUX_RUN_OBJECT.test(r)]).toEqual([handler, true]);
                }
            }
        }
        const extract = fnStatements(commercial, "extractFile.lambda_handler");
        expect(
            extract
                .filter((st) => st.resources.some((r) => AUX_RUN_OBJECT.test(r)))
                .map((st) => [
                    st.actions,
                    st.resources.map((r) => r.replace(/^.*\/pipelines\//, "")),
                ])
        ).toEqual([[["s3:GetObject"], ["system-asset-data-catalog/*/catalog-plan/schema.json"]]]);
        const collect = fnStatements(commercial, "collectFargateResult.lambda_handler");
        expect(
            collect
                .filter((st) => st.resources.some((r) => AUX_RUN_OBJECT.test(r)))
                .map((st) => [
                    st.actions,
                    st.resources.map((r) => r.replace(/^.*\/pipelines\//, "")),
                ])
        ).toEqual([
            [["s3:GetObject"], ["system-asset-data-catalog/*/catalog-fargate/*/result.json"]],
        ]);
    });

    test("claimAndRoute holds exactly the claim calls and the Fargate item write", () => {
        const sts = fnStatements(commercial, "claimAndRoute.lambda_handler");
        const dynamo = sts.filter((st) => st.actions.some((a) => a.startsWith("dynamodb:")));
        const byTable = dynamo.map((st) => [
            [...st.actions].sort(),
            st.resources.some((r) => r.includes("AssetDataCatalogStateStorageTable"))
                ? "state"
                : "executions",
        ]);
        expect(byTable).toEqual(
            expect.arrayContaining([
                [["dynamodb:GetItem", "dynamodb:PutItem"], "state"],
                [["dynamodb:GetItem"], "executions"],
            ])
        );
        expect(dynamo).toHaveLength(2);
        const puts = sts.filter((st) => st.actions.includes("s3:PutObject"));
        expect(
            puts.flatMap((st) => st.resources.map((r) => r.replace(/^.*\/pipelines\//, "")))
        ).toEqual(["system-asset-data-catalog/*/catalog-fargate/*/item.json"]);
    });

    test("every PutObjectAcl and catalog-folder PutObject allows only bucket-owner-full-control", () => {
        for (const handler of ALL_HANDLERS) {
            for (const st of fnStatements(commercial, handler)) {
                // The writes into an asset's .vams-catalog/ folder; writeReport's run-I/O results are not catalog objects.
                const assetWrite =
                    st.actions.includes("s3:PutObject") &&
                    st.resources.some((r) => ASSET_BUCKET.test(r) && /\/\.vams-catalog\//.test(r));
                if (!st.actions.includes("s3:PutObjectAcl") && !assetWrite) continue;
                expect([handler, st.raw.Condition]).toEqual([
                    handler,
                    { StringEquals: { "s3:x-amz-acl": "bucket-owner-full-control" } },
                ]);
            }
        }
    });
});

describe("the Fargate job carries the names its modules read at import", () => {
    test("every os.environ[...] read of a module the container runs is set on the job definition", () => {
        const dir = path.join(REPO, "backendPipelines/system/assetDataCatalog/lambda");
        // The zip-only entry modules never run in the image's batch mode, and neither does the commit handler
        // (an image function whose asset sync queue URL is set on its own function only; fargateExtract.py imports
        // none of these).
        const ZIP_ONLY = new Set([
            "vamsExecuteAssetDataCatalogPipeline.py",
            "openPipeline.py",
            "pipelineEnd.py",
            "catalogImageBuildWait.py",
            "commitCatalog.py",
        ]);
        const required = new Set<string>();
        for (const f of fs.readdirSync(dir).filter((n) => n.endsWith(".py") && !ZIP_ONLY.has(n))) {
            const text = fs.readFileSync(path.join(dir, f), "utf-8");
            for (const m of text.matchAll(/^[A-Z_]+ = os\.environ\["([A-Z0-9_]+)"\]/gm))
                required.add(m[1]);
        }
        // Control: the gate's and the schema step's names are read at import.
        expect([...required]).toEqual(
            expect.arrayContaining([
                "ASSET_STORAGE_TABLE_NAME",
                "ASSET_DATA_CATALOG_STATE_STORAGE_TABLE_NAME",
                "ASSET_AUXILIARY_BUCKET_NAME",
            ])
        );
        const jobDef = inAddon(fargate.ofType("AWS::Batch::JobDefinition"))[0];
        const env = Object.fromEntries(
            (jobDef.properties.ContainerProperties.Environment as any[]).map((e) => [
                e.Name,
                e.Value,
            ])
        );
        for (const name of required) expect([name, env[name] !== undefined]).toEqual([name, true]);
        // The job's environment is the Lambda functions' plus the batch run mode.
        const lambdaEnv = catalogFunction(fargate, "extractFile.lambda_handler").properties
            .Environment.Variables;
        for (const name of Object.keys(lambdaEnv))
            expect([name, env[name] !== undefined]).toEqual([name, true]);
        expect(env.CATALOG_RUN_MODE).toBe("batch");
    });
});

describe("the deployment key and Parameter Store", () => {
    test.each([
        ["key on", "commercial-kms"],
        ["key on, Fargate", "fargate-kms"],
    ])("%s: no direct key use, grants only for AWS resources, no SSM", (_label, cell) => {
        const s =
            cell === "commercial-kms"
                ? assetDataCatalogSynth("commercial", {
                      mutate: (c: any) => (c.app.useKmsCmkEncryption.enabled = true),
                      mutateKey: "catalogKms",
                  })
                : assetDataCatalogSynth("commercial", {
                      mutate: (c: any) => {
                          c.app.useKmsCmkEncryption.enabled = true;
                          c.app.useGlobalVpc.enabled = true;
                          c.app.addons.useAssetDataCatalog.catalog.useFargateExtractor = true;
                      },
                      mutateKey: "catalogKmsFargate",
                  });
        const roles: [string, Statement[]][] = ALL_HANDLERS.map((h) => [h, fnStatements(s, h)]);
        roles.push([
            "stateMachine",
            roleStatements(s, machine(s).properties.RoleArn["Fn::GetAtt"][0]),
        ]);
        if (cell === "fargate-kms") {
            const jobDef = inAddon(s.ofType("AWS::Batch::JobDefinition"))[0];
            roles.push([
                "fargateJob",
                roleStatements(
                    s,
                    jobDef.properties.ContainerProperties.JobRoleArn["Fn::GetAtt"][0]
                ),
            ]);
        }
        let viaService = 0;
        for (const [name, sts] of roles) {
            for (const st of sts) {
                const kmsActions = st.actions.filter((a) => a.startsWith("kms:"));
                const ssm = st.actions.filter((a) => a.startsWith("ssm:"));
                expect([name, ssm]).toEqual([name, []]);
                if (kmsActions.length === 0) continue;
                expect([
                    name,
                    kmsActions.filter((a) => ["kms:ListKeys", "kms:ListAliases"].includes(a)),
                ]).toEqual([name, []]);
                const onSharedKey = st.resources.some(
                    (r) => /Key|KmsKey|kms:.*:key\//.test(r) && !/111122223333/.test(r)
                );
                if (kmsActions.includes("kms:CreateGrant")) {
                    expect([name, st.raw.Condition?.Bool?.["kms:GrantIsForAWSResource"]]).toEqual([
                        name,
                        "true",
                    ]);
                } else if (onSharedKey && kmsActions.some((a) => a !== "kms:Decrypt")) {
                    expect([
                        name,
                        st.raw.Condition?.StringLike?.["kms:ViaService"] !== undefined,
                    ]).toEqual([name, true]);
                    viaService += 1;
                }
            }
        }
        // Control: the key statements were read.
        expect(viaService).toBeGreaterThanOrEqual(8);
        // Encrypt and ReEncrypt only through DynamoDB (its documented set), never for S3, SQS or EventBridge use.
        for (const [name, sts] of roles) {
            for (const st of sts) {
                if (!st.actions.some((a) => a === "kms:Encrypt" || a === "kms:ReEncrypt*"))
                    continue;
                expect([name, st.raw.Condition?.StringLike?.["kms:ViaService"]]).toEqual([
                    name,
                    ["dynamodb.*"],
                ]);
            }
        }
        for (const name of [
            "vamsExecuteAssetDataCatalogPipeline.lambda_handler",
            "openPipeline.lambda_handler",
            "stateMachine",
        ]) {
            const sts = roles.find(([n]) => n === name)![1];
            expect([name, sts.some((st) => st.actions.includes("kms:Encrypt"))]).toEqual([
                name,
                false,
            ]);
        }
    });
});

describe("the Batch grants of the machine role are scoped to the extractor", () => {
    test("TerminateJob only on jobs with this deployment's catalog tags; SubmitJob only on its job definition and queue", () => {
        const roleId = machine(fargate).properties.RoleArn["Fn::GetAtt"][0];
        const all = inAddon([...fargate.ofType("AWS::IAM::Policy")])
            .filter((p) => JSON.stringify(p.properties.Roles ?? []).includes(`"${roleId}"`))
            .flatMap((p) => p.properties.PolicyDocument.Statement as any[]);
        const terminate = all.filter((st) =>
            ([] as string[]).concat(st.Action).includes("batch:TerminateJob")
        );
        expect(terminate).toHaveLength(1);
        expect(terminate[0].Condition.StringEquals["aws:ResourceTag/vams:pipeline"]).toBe(
            "assetDataCatalog"
        );
        expect(terminate[0].Condition.StringEquals["aws:ResourceTag/vams:stackname"]).toBeDefined();
        const submitDeny = all.filter(
            (st) =>
                st.Effect === "Deny" &&
                ([] as string[]).concat(st.Action).includes("batch:SubmitJob")
        );
        expect(submitDeny).toHaveLength(1);
        const notResources = []
            .concat(submitDeny[0].NotResource)
            .map((r) => SynthResult.flatten(r));
        expect(notResources.some((r) => /job-definition\/AssetDataCatalogExtract/.test(r))).toBe(
            true
        );
        expect(
            notResources.some((r) => /job-definition\/AssetDataCatalogExtract.*:\*$/.test(r))
        ).toBe(true);
    });
});

describe("the state machine role reaches only the auxiliary bucket's pipelines/ prefix", () => {
    test("a Deny on every other object key", () => {
        const roleId = machine(commercial).properties.RoleArn["Fn::GetAtt"][0];
        const policies = inAddon([...commercial.ofType("AWS::IAM::Policy")]).filter((p) =>
            JSON.stringify(p.properties.Roles ?? []).includes(`"${roleId}"`)
        );
        const denies = policies
            .flatMap((p) => p.properties.PolicyDocument.Statement as any[])
            .filter((st) => st.Effect === "Deny");
        expect(denies).toHaveLength(1);
        expect([].concat(denies[0].Action)).toEqual(
            expect.arrayContaining(["s3:GetObject", "s3:PutObject"])
        );
        expect(SynthResult.flatten(denies[0].NotResource)).toMatch(/\/pipelines\/\*$/);
    });
});

describe("the image builds in AWS CodeBuild with catalog.useCodeBuild", () => {
    test("one project, the four image functions and the Fargate job use its repository and wait for its build", () => {
        const s = assetDataCatalogSynth("commercial", {
            mutate: (c: any) => {
                c.app.useGlobalVpc.enabled = true;
                c.app.addons.useAssetDataCatalog.catalog.useFargateExtractor = true;
                c.app.addons.useAssetDataCatalog.catalog.useCodeBuild = true;
            },
            mutateKey: "catalogCodeBuild",
        });
        expect(inAddon(s.ofType("AWS::CodeBuild::Project"))).toHaveLength(1);
        const repos = inAddon(s.ofType("AWS::ECR::Repository"));
        expect(repos).toHaveLength(1);
        const build = inAddon(s.ofType("AWS::CloudFormation::CustomResource")).filter((r) =>
            JSON.stringify(r.properties).includes("SourceHash")
        );
        expect(build).toHaveLength(1);
        for (const handler of IMAGE_HANDLERS) {
            const fn = catalogFunction(s, handler);
            expect(JSON.stringify(fn.properties.Code.ImageUri)).toContain(repos[0].logicalId);
            expect([].concat(fn.raw.DependsOn ?? [])).toContain(build[0].logicalId);
        }
        const jobDef = inAddon(s.ofType("AWS::Batch::JobDefinition"))[0];
        expect(JSON.stringify(jobDef.properties.ContainerProperties.Image)).toContain(
            repos[0].logicalId
        );
        // The Lambda service principal pulls only for functions of this account (confused-deputy guard).
        const lambdaPulls = (repos[0].properties.RepositoryPolicyText.Statement as any[]).filter(
            (st) => JSON.stringify(st.Principal ?? {}).includes("lambda.amazonaws.com")
        );
        expect(lambdaPulls).toHaveLength(1);
        expect([].concat(lambdaPulls[0].Action).sort()).toEqual([
            "ecr:BatchGetImage",
            "ecr:GetDownloadUrlForLayer",
        ]);
        expect(lambdaPulls[0].Condition.StringEquals["aws:SourceAccount"]).toBeDefined();
        expect(SynthResult.flatten(lambdaPulls[0].Condition.ArnLike["aws:SourceArn"])).toMatch(
            /:lambda:.*:function:\*$/
        );
        // Off by default: no project, the local image asset.
        expect(inAddon(commercial.ofType("AWS::CodeBuild::Project"))).toHaveLength(0);
    });
});

describe("registration wiring", () => {
    test("openPipeline's environment and the registration custom resource", () => {
        const env = catalogFunction(commercial, "openPipeline.lambda_handler").properties
            .Environment.Variables;
        for (const key of [
            "CATALOG_STATE_MACHINE_ARN",
            "ORCHESTRATION_BUS_NAME",
            "STATE_MACHINE_LOG_GROUP_NAME",
            "STATE_MACHINE_LOG_GROUP_ARN",
            "CATALOG_FUNCTION_NAMES",
        ]) {
            expect(env[key]).toBeDefined();
        }
        for (const key of [
            "BATCH_JOB_DEFINITION_NAME",
            "BATCH_JOB_LOG_GROUP_NAME",
            "BATCH_JOB_LOG_GROUP_ARN",
        ]) {
            expect(env[key]).toBeUndefined();
        }
        const fenv = catalogFunction(fargate, "openPipeline.lambda_handler").properties.Environment
            .Variables;
        for (const key of [
            "BATCH_JOB_DEFINITION_NAME",
            "BATCH_JOB_LOG_GROUP_NAME",
            "BATCH_JOB_LOG_GROUP_ARN",
        ]) {
            expect(fenv[key]).toBeDefined();
        }
        // The state names CATALOG_FUNCTION_NAMES carries are the ASL's.
        const names = JSON.stringify(env.CATALOG_FUNCTION_NAMES);
        for (const state of [
            "CatalogGateTask",
            "ResolveSchemaTask",
            "CommitTask",
            "WriteReportTask",
            "PipelineEndTask",
        ]) {
            expect(names).toContain(state);
        }

        const registrations = inAddon(
            commercial.ofType("AWS::CloudFormation::CustomResource")
        ).filter((r) => JSON.stringify(r.properties).includes("bundleS3Keys"));
        expect(registrations).toHaveLength(1);
        const props = registrations[0].properties;
        expect(JSON.parse(props.idOverrides)).toEqual({
            pipelineId: "system-asset-data-catalog",
            pipelineDatabaseId: "GLOBAL",
            workflowId: "system-asset-data-catalog",
            workflowDatabaseId: "GLOBAL",
        });
        const vx = catalogFunction(
            commercial,
            "vamsExecuteAssetDataCatalogPipeline.lambda_handler"
        );
        expect(JSON.stringify(props.resourceOverrides)).toContain(vx.logicalId);
        expect(props.triggerEnabled).toBeUndefined();
    });

    test("the registration stores the launcher's launch limits, set again on every deploy", () => {
        const registration = inAddon(
            commercial.ofType("AWS::CloudFormation::CustomResource")
        ).filter((r) => JSON.stringify(r.properties).includes("bundleS3Keys"))[0];
        expect(JSON.parse(registration.properties.launchRateOverride)).toEqual({
            perAssetPerMinute: 6,
            perWorkflowPerMinute: 60,
        });
        // The bundle itself declares none: a bundle value could not be switched off by the configuration
        // (a limit of 0 sends no override), so the default lives in the add-on's configuration.
        const workflow = JSON.parse(fs.readFileSync(path.join(BUNDLE, "workflow.json"), "utf-8"));
        expect(workflow.systemConfig).not.toHaveProperty("launchRate");
    });

    test("the bundle carries no secret, no account and no Region", () => {
        for (const file of [
            "pipeline.json",
            "workflow.json",
            "templates/system-asset-data-catalog-default.json",
        ]) {
            const text = fs.readFileSync(path.join(BUNDLE, file), "utf-8");
            expect(text).not.toMatch(/\d{12}|arn:aws|us-east-1|secret|token/i);
        }
    });
});

describe("policy size", () => {
    test.each<[string, TemplateName, (c: any) => void]>([
        ["commercial, key on", "commercial", (c) => (c.app.useKmsCmkEncryption.enabled = true)],
        [
            "govcloud, key on, 8 external buckets",
            "govcloud",
            (c) => {
                c.app.useKmsCmkEncryption.enabled = true;
                c.app.assetBuckets = c.app.assetBuckets ?? {};
                const external = [];
                for (let i = 0; i < 8; i++) {
                    external.push({
                        bucketArn: `arn:aws-us-gov:s3:::data-catalog-ext-${i}`,
                        baseAssetsPrefix: `assets${i}/`,
                        defaultSyncDatabaseId: `ext-db-${i}`,
                        bucketKmsKeyArn: `arn:aws-us-gov:kms:us-gov-west-1:111122223333:key/k${i}`,
                    });
                }
                c.app.assetBuckets.externalAssetBuckets = external;
            },
        ],
    ])("%s: every catalog role fits the inline budget", (label, name, mutate) => {
        const s = assetDataCatalogSynth(name, { mutate, mutateKey: `catalogPolicySize::${label}` });
        const rows: string[] = [];
        for (const handler of ALL_HANDLERS) {
            const fn = catalogFunction(s, handler);
            const size = roleInlineSize(s, roleOf(fn), fn.stack);
            rows.push(`${handler}: inline ${size.total} managed ${JSON.stringify(size.managed)}`);
            // A role takes 10,240 bytes of inline policy; CDK moves the rest into at most two overflow policies.
            expect([handler, size.total <= 10240]).toEqual([handler, true]);
            expect([handler, size.managed.length <= 2]).toEqual([handler, true]);
        }
        // eslint-disable-next-line no-console
        console.log(`catalog role inline sizes (${label}):\n${rows.join("\n")}`);
    });
});
