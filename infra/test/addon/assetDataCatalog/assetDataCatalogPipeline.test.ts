/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Asset Data Catalog catalog pipeline (spec 7.2, plan Task 35b): the state machine's states, routes, Map,
 * retrier and timeout chain read from the rendered ASL; the ten functions; each role's statements; the
 * Fargate job role; the registration; and a structural check of the whole ASL (every state reachable, every
 * Next, Default and Catch target exists, a terminal state is reachable from each state).
 *
 * The test imports nothing from the modules it tests except the reason constants: every value is read from the
 * synthesized templates. Synth cannot prove IAM or a change set: `iam-derivation.md` derives each action from
 * the AWS Service Reference and the live smoke runs each grant.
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

describe("the machine has the spec 7.2 states", () => {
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
    test("[attempt, state, machine, task] = [16200, 19800, 20700, 21600]", () => {
        const def = asl(fargate);
        const job = def.States.ExtractMap.ItemProcessor.States.FargateExtractJob;
        const jobDefs = inAddon(fargate.ofType("AWS::Batch::JobDefinition"));
        expect(jobDefs).toHaveLength(1);
        const attempt = jobDefs[0].properties.Timeout.AttemptDurationSeconds;
        const state = job.TimeoutSeconds;
        const machineTimeout = def.TimeoutSeconds;
        const bundle = JSON.parse(fs.readFileSync(path.join(BUNDLE, "pipeline.json"), "utf-8"));
        const task = Number(bundle.executionConfig.taskTimeout);
        expect([attempt, state, machineTimeout, task]).toEqual([16200, 19800, 20700, 21600]);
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
        expect(child.ExtractFileTask.Catch).toEqual([
            { ErrorEquals: ["States.Timeout"], ResultPath: "$.error", Next: "ExtractTimeoutPass" },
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
        // SizeChoice has no Default on purpose (an unknown route is an error the Map catches).
        expect(checkGraph(child.States, child.StartAt)).toEqual(["SizeChoice: no Default"]);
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
                "DATASET_CATALOG_STATE_STORAGE_TABLE_NAME",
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
            expect(has(sts, a, isTable("DatasetCatalogStateStorageTable"))).toBe(true);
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
        // The plan files go to the auxiliary bucket's pipelines/ prefix only; no write on an asset bucket.
        const puts = sts.filter((st) => st.actions.includes("s3:PutObject"));
        expect(puts).toHaveLength(1);
        expect(puts[0].resources.every((r) => r.endsWith("/pipelines/*"))).toBe(true);
        expect(JSON.stringify(puts[0].raw)).toContain("AssetAuxiliary");
        expect(actions(sts).has("s3:DeleteObjectVersion")).toBe(false);
        for (const a of ["dynamodb:GetItem", "dynamodb:Query", "dynamodb:UpdateItem"]) {
            expect(has(sts, a, isTable("DatasetCatalogStateStorageTable"))).toBe(true);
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

describe("the five later steps take the spec 3.5 catalogWrite row", () => {
    const LATER = [
        "claimAndRoute.lambda_handler",
        "extractFile.lambda_handler",
        "collectFargateResult.lambda_handler",
        "commitCatalog.lambda_handler",
        "writeReport.lambda_handler",
    ];
    test("writes only under */catalog/* on the asset buckets (adapted plan test)", () => {
        // Adapted from the plan's "every catalog role has PutObject on */catalog/*": only these five, whose
        // handlers will write catalog parts, carry it; the five handlers that exist get their own calls only.
        for (const handler of ALL_HANDLERS) {
            const sts = fnStatements(commercial, handler);
            const catalogPut = has(sts, "s3:PutObject", (r) => r.endsWith("/catalog/*"));
            expect([handler, catalogPut]).toEqual([handler, LATER.includes(handler)]);
            for (const st of sts) {
                if (!st.actions.some((a) => ["s3:PutObject", "s3:DeleteObjectVersion"].includes(a)))
                    continue;
                for (const r of st.resources) {
                    expect(r.endsWith("/catalog/*") || r.endsWith("/pipelines/*")).toBe(true);
                }
            }
        }
        for (const handler of LATER) {
            const sts = fnStatements(commercial, handler);
            const versions = sts.filter((st) => st.actions.includes("s3:ListBucketVersions"));
            expect(versions.length).toBeGreaterThan(0);
            for (const st of versions) {
                expect(st.raw.Condition).toBeUndefined();
                expect(st.resources.every((r) => !r.endsWith("/*"))).toBe(true);
            }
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
                        /:glue:.*:(catalog|database\/vams_data_catalog_[a-z0-9]+|table\/vams_data_catalog_[a-z0-9]+\/\*)$/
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

    test("no asset-bucket write reaches past catalog/ or the run-I/O area on any role", () => {
        for (const handler of ALL_HANDLERS) {
            for (const st of fnStatements(commercial, handler)) {
                if (!st.actions.includes("s3:PutObject")) continue;
                for (const r of st.resources.filter((x) => ASSET_BUCKET.test(x))) {
                    // catalog/ parts, or the results path of the run-I/O area (WriteReportTask only).
                    const runIo = r.endsWith("pipelines/*");
                    expect(r.endsWith("/catalog/*") || runIo).toBe(true);
                    if (runIo) expect(handler).toBe("writeReport.lambda_handler");
                }
            }
        }
    });
});

describe("the Fargate job role", () => {
    test("catalogWrite, state table, auxiliary bucket; no token, queue or Glue action", () => {
        const jobDef = inAddon(fargate.ofType("AWS::Batch::JobDefinition"))[0];
        const roleId = jobDef.properties.ContainerProperties.JobRoleArn["Fn::GetAtt"][0];
        const sts = roleStatements(fargate, roleId);
        expect(has(sts, "s3:GetObjectVersion")).toBe(true);
        expect(has(sts, "s3:PutObject", (r) => r.endsWith("/catalog/*"))).toBe(true);
        const versions = sts.filter((st) => st.actions.includes("s3:ListBucketVersions"));
        expect(versions.length).toBeGreaterThan(0);
        expect(versions.every((st) => st.raw.Condition === undefined)).toBe(true);
        for (const a of ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem"]) {
            expect(has(sts, a, isTable("DatasetCatalogStateStorageTable"))).toBe(true);
        }
        expect(has(sts, "s3:PutObject", (r) => r.endsWith("/pipelines/*"))).toBe(true);
        for (const a of ["states:SendTaskSuccess", "states:SendTaskFailure", "sqs:SendMessage"]) {
            expect(actions(sts).has(a)).toBe(false);
        }
        expect([...actions(sts)].filter((a) => a.startsWith("glue:"))).toEqual([]);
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
