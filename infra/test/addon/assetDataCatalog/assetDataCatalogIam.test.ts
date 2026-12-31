/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The IAM of the five Asset Data Catalog stack functions (the design): what each role may call,
 * the exact DynamoDB statements of asset sync and the sweep, the sweep's standalone self-invoke policy,
 * the cdk-nag reasons and the inline policy size of every add-on role.
 *
 * Synth cannot prove an action list is sufficient; each statement is derived from the AWS Service Reference
 * and the sandbox smoke exercises each grant.
 */

import {
    DATA_CATALOG_CATALOG_WRITE_NAG_REASON,
    DATA_CATALOG_GLUE_TABLE_APPLIES_TO,
    DATA_CATALOG_GLUE_TABLE_NAG_REASON,
    DATA_CATALOG_QUERY_S3_NAG_REASON,
} from "../../../lib/nestedStacks/addon/assetDataCatalog/lambdaBuilder/assetDataCatalogFunctions";
import { LAMBDA_ENI_DENY_POLICY_ID } from "../../../lib/aspects/lambda-vpc-eni-permissions.aspect";
import { Resource, SynthResult, TemplateName } from "../../support/templateSynth";
import { assetDataCatalogGlueDatabaseName } from "../../../lib/nestedStacks/addon/assetDataCatalog/assetDataCatalogNames";
import { buildTemplateConfig } from "../../support/templateSynth";
import { roleInlineSize } from "../../support/iamPolicySize";
import { assetDataCatalogSynth, enableAssetDataCatalog } from "./support/assetDataCatalogSynth";

jest.setTimeout(900_000);

const ADDON_STACK = /AssetDataCatalogBuilderNestedStack/;
const HANDLER_PREFIX = "handlers.addon.assetDataCatalog.";
const WRITE = [
    "dynamodb:PutItem",
    "dynamodb:UpdateItem",
    "dynamodb:DeleteItem",
    "dynamodb:BatchWriteItem",
];
const FUNCTIONS = [
    "assetDataCatalogService",
    "dataCatalogQueryService",
    "assetDataCatalogFileSync",
    "assetDataCatalogAssetSync",
    "assetDataCatalogReconcileSweep",
] as const;
type FunctionName = (typeof FUNCTIONS)[number];

const inAddon = (resources: Resource[]) => resources.filter((r) => ADDON_STACK.test(r.stack));

function fnResource(s: SynthResult, name: FunctionName): Resource {
    const found = inAddon(s.ofType("AWS::Lambda::Function")).filter(
        (r) => r.properties.Handler === `${HANDLER_PREFIX}${name}.lambda_handler`
    );
    expect(found).toHaveLength(1);
    return found[0];
}

const roleIdOf = (fn: Resource): string => fn.properties.Role["Fn::GetAtt"][0];

/** Policies (inline and managed overflow) naming the role. */
function policyResources(s: SynthResult, roleId: string, types: string[]): Resource[] {
    return inAddon(types.flatMap((t) => s.ofType(t))).filter((p) =>
        JSON.stringify(p.properties.Roles ?? []).includes(`"${roleId}"`)
    );
}

interface Statement {
    actions: string[];
    resources: string[];
    raw: any;
}

/** Every statement of the role's policies, `Effect: Allow` only unless `all` is set. */
function statementsOf(s: SynthResult, name: FunctionName, all = false): Statement[] {
    const roleId = roleIdOf(fnResource(s, name));
    return policyResources(s, roleId, ["AWS::IAM::Policy", "AWS::IAM::ManagedPolicy"])
        .flatMap((p) => p.properties.PolicyDocument.Statement as any[])
        .filter((st) => all || st.Effect === "Allow")
        .map((st) => ({
            actions: ([] as string[]).concat(st.Action ?? []),
            resources: ([] as any[]).concat(st.Resource ?? []).map((r) => SynthResult.flatten(r)),
            raw: st,
        }));
}

const TABLES = {
    state: "AssetDataCatalogStateStorageTable",
    query: "AssetDataCatalogQueryStorageTable",
    asset: "AssetStorageTable",
    buckets: "S3AssetBucketsStorageTable",
    inputs: "WorkflowExecutionInputsStorageTable",
} as const;

/** The resources of the table's own ARN (no index). */
const onTable = (r: string, table: keyof typeof TABLES) =>
    r.includes(TABLES[table]) && !r.includes("/index/");
const onIndex = (r: string, table: keyof typeof TABLES, index: string) =>
    r.includes(TABLES[table]) && r.endsWith(`/index/${index}`);

/** The DynamoDB actions the statements grant on resources accepted by `match`. */
function dynamoActions(statements: Statement[], match: (resource: string) => boolean): string[] {
    const found = new Set<string>();
    for (const st of statements) {
        if (st.resources.some(match)) {
            for (const a of st.actions) if (a.startsWith("dynamodb:")) found.add(a);
        }
    }
    return [...found].sort();
}

function actionsOnResource(statements: Statement[], match: (resource: string) => boolean) {
    const found = new Set<string>();
    for (const st of statements) {
        if (st.resources.some(match)) st.actions.forEach((a) => found.add(a));
    }
    return [...found].sort();
}

const holds = (
    statements: Statement[],
    action: string,
    match: (r: string) => boolean = () => true
) => statements.some((st) => st.actions.includes(action) && st.resources.some(match));

/** The add-on on the shipped commercial template, with a control read of every role. */
let commercial: SynthResult;
beforeAll(() => {
    commercial = assetDataCatalogSynth("commercial");
});

describe("the query role", () => {
    test("reads Glue and runs Athena on its own workgroup only", () => {
        const st = statementsOf(commercial, "dataCatalogQueryService");
        const glue = st.filter((x) => x.actions.some((a) => a.startsWith("glue:")));
        expect(glue).toHaveLength(1);
        for (const action of ["glue:GetDatabase", "glue:GetTable", "glue:GetPartitions"]) {
            expect(glue[0].actions).toContain(action);
        }
        const db = assetDataCatalogGlueDatabaseName(
            buildTemplateConfig("commercial", enableAssetDataCatalog)
        );
        expect(glue[0].resources).toHaveLength(3);
        expect(glue[0].resources.some((r) => r.endsWith(":catalog"))).toBe(true);
        expect(glue[0].resources.some((r) => r.endsWith(`:database/${db}`))).toBe(true);
        expect(glue[0].resources.some((r) => r.endsWith(`:table/${db}/*`))).toBe(true);
        // No Glue write.
        expect(
            glue[0].actions.filter((a) => /Create|Delete|Update|Batch(Create|Delete)/.test(a))
        ).toEqual([]);

        const athena = st.filter((x) => x.actions.some((a) => a.startsWith("athena:")));
        expect(athena).toHaveLength(1);
        expect(athena[0].actions.sort()).toEqual([
            "athena:GetQueryExecution",
            "athena:GetQueryResults",
            "athena:GetQueryRuntimeStatistics",
            "athena:StartQueryExecution",
            "athena:StopQueryExecution",
        ]);
        expect(athena[0].resources).toHaveLength(1);
        expect(athena[0].resources[0]).toMatch(/:athena:[^:]+:[^:]+:workgroup\/vams-data-catalog-/);

        const results = st.filter((x) =>
            x.resources.some((r) => r.includes("AssetDataCatalogQueryResultsBucket"))
        );
        expect(results).toHaveLength(1);
        expect(results[0].actions.sort()).toEqual([
            "s3:AbortMultipartUpload",
            "s3:GetBucketLocation",
            "s3:GetObject",
            "s3:ListBucket",
            "s3:ListBucketMultipartUploads",
            "s3:ListMultipartUploadParts",
            "s3:PutObject",
        ]);
        // No write on an asset bucket and no version listing anywhere.
        expect(st.some((x) => x.actions.includes("s3:ListBucketVersions"))).toBe(false);
        expect(
            st.some(
                (x) =>
                    x.actions.includes("s3:PutObject") &&
                    x.resources.some((r) => !r.includes("AssetDataCatalogQueryResultsBucket"))
            )
        ).toBe(false);
    });
});

describe("table grants follow the design rows", () => {
    test("dataCatalogQueryService", () => {
        const st = statementsOf(commercial, "dataCatalogQueryService");
        // The query table is read and written by exact point calls: records, slots, counters, the reaper's
        // BatchGetItem and the terminal transaction's UpdateItem. No Query, no Scan, no BatchWriteItem.
        const queryTable = dynamoActions(st, (r) => onTable(r, "query"));
        expect(queryTable).toEqual([
            "dynamodb:BatchGetItem",
            "dynamodb:DeleteItem",
            "dynamodb:GetItem",
            "dynamodb:PutItem",
            "dynamodb:UpdateItem",
        ]);
        const state = dynamoActions(st, (r) => r.includes(TABLES.state));
        expect(state).toEqual(expect.arrayContaining(["dynamodb:GetItem", "dynamodb:Query"]));
        expect(state.filter((a) => WRITE.includes(a))).toEqual([]);
        expect(
            holds(st, "dynamodb:Query", (r) => r.includes(TABLES.state) && r.endsWith("/index/*"))
        ).toBe(true);
        const asset = dynamoActions(st, (r) => r.includes(TABLES.asset));
        expect(asset).toContain("dynamodb:GetItem");
        expect(asset.filter((a) => WRITE.includes(a))).toEqual([]);
    });

    test("assetDataCatalogService", () => {
        const st = statementsOf(commercial, "assetDataCatalogService");
        const state = dynamoActions(st, (r) => r.includes(TABLES.state));
        expect(state).toEqual(expect.arrayContaining(["dynamodb:GetItem", "dynamodb:Query"]));
        expect(state).toContain("dynamodb:UpdateItem");
        for (const a of ["dynamodb:PutItem", "dynamodb:DeleteItem", "dynamodb:BatchWriteItem"]) {
            expect(state).not.toContain(a);
        }
        const asset = dynamoActions(st, (r) => r.includes(TABLES.asset));
        expect(asset).toContain("dynamodb:GetItem");
        expect(asset.filter((a) => WRITE.includes(a))).toEqual([]);
    });

    test("file sync, asset sync and the sweep write the catalog-state table", () => {
        for (const name of [
            "assetDataCatalogFileSync",
            "assetDataCatalogAssetSync",
        ] as FunctionName[]) {
            const st = statementsOf(commercial, name);
            const actions = dynamoActions(st, (r) => onTable(r, "state"));
            expect(WRITE.every((a) => actions.includes(a))).toBe(true);
        }
        // The sweep updates and deletes rows but puts none and writes no batch (its own test pins the list).
        const sweep = dynamoActions(
            statementsOf(commercial, "assetDataCatalogReconcileSweep"),
            (r) => onTable(r, "state")
        );
        expect(sweep).toEqual(
            expect.arrayContaining(["dynamodb:UpdateItem", "dynamodb:DeleteItem"])
        );
        expect(sweep).not.toContain("dynamodb:PutItem");
        expect(sweep).not.toContain("dynamodb:BatchWriteItem");
    });

    test("no add-on function writes the asset, bucket or workflow input tables", () => {
        for (const name of FUNCTIONS) {
            const st = statementsOf(commercial, name);
            for (const table of ["asset", "buckets", "inputs"] as const) {
                const actions = dynamoActions(st, (r) => r.includes(TABLES[table]));
                expect([name, table, actions.filter((a) => WRITE.includes(a))]).toEqual([
                    name,
                    table,
                    [],
                ]);
            }
        }
    });
});

describe("asset sync and the sweep carry their exact DynamoDB statements", () => {
    const ASSET_SYNC = {
        state: ["dynamodb:GetItem", "dynamodb:Query", ...WRITE].sort(),
        asset: ["dynamodb:GetItem"],
        assetLocation: ["dynamodb:Query"],
        buckets: ["dynamodb:Query"],
        bucketsByName: ["dynamodb:Query"],
        inputsByAsset: ["dynamodb:Query"],
    };

    test("asset sync", () => {
        const st = statementsOf(commercial, "assetDataCatalogAssetSync");
        expect(dynamoActions(st, (r) => onTable(r, "state"))).toEqual(ASSET_SYNC.state);
        expect(dynamoActions(st, (r) => onTable(r, "asset"))).toEqual(ASSET_SYNC.asset);
        expect(dynamoActions(st, (r) => onIndex(r, "asset", "AssetLocationGSI"))).toEqual(
            ASSET_SYNC.assetLocation
        );
        expect(dynamoActions(st, (r) => onTable(r, "buckets"))).toEqual(ASSET_SYNC.buckets);
        expect(dynamoActions(st, (r) => onIndex(r, "buckets", "bucketNameGSI"))).toEqual(
            ASSET_SYNC.bucketsByName
        );
        expect(
            dynamoActions(st, (r) => onIndex(r, "inputs", "WorkflowExecInputsByAssetGSI"))
        ).toEqual(ASSET_SYNC.inputsByAsset);
        // The catalog-state table has no index grant, and no table has an index wildcard.
        expect(dynamoActions(st, (r) => r.includes(TABLES.state) && r.includes("/index/"))).toEqual(
            []
        );
        const dynamoResources = st
            .filter((x) => x.actions.some((a) => a.startsWith("dynamodb:")))
            .flatMap((x) => x.resources)
            .filter((r) => Object.values(TABLES).some((t) => r.includes(t)));
        expect(
            dynamoResources.filter((r) => /\/index\/(\*|assetIdGSI|BucketIdGSI)/.test(r))
        ).toEqual([]);
    });

    test("the sweep", () => {
        const st = statementsOf(commercial, "assetDataCatalogReconcileSweep");
        // No PutItem and no BatchWriteItem: the sweep reads, updates and deletes rows. Scan is the
        // `backfillDeregistered` request's, on the base table only; the indexes are only queried.
        expect(dynamoActions(st, (r) => onTable(r, "state"))).toEqual(
            [
                "dynamodb:GetItem",
                "dynamodb:Query",
                "dynamodb:UpdateItem",
                "dynamodb:DeleteItem",
                "dynamodb:Scan",
            ].sort()
        );
        for (const index of [
            "CatalogedAssetsGSI",
            "CatalogedAssetsByDatabaseGSI",
            "DeregisteredAssetsGSI",
        ]) {
            expect(dynamoActions(st, (r) => onIndex(r, "state", index))).toEqual([
                "dynamodb:Query",
            ]);
        }
        expect(dynamoActions(st, (r) => onTable(r, "asset"))).toEqual([
            "dynamodb:GetItem",
            "dynamodb:Scan",
        ]);
        expect(dynamoActions(st, (r) => onIndex(r, "asset", "AssetLocationGSI"))).toEqual([
            "dynamodb:Query",
        ]);
        expect(dynamoActions(st, (r) => onTable(r, "buckets"))).toEqual([
            "dynamodb:GetItem",
            "dynamodb:Query",
        ]);
        expect(dynamoActions(st, (r) => onIndex(r, "buckets", "bucketNameGSI"))).toEqual([
            "dynamodb:Query",
        ]);
        // No workflow-input table access and no index wildcard.
        expect(dynamoActions(st, (r) => r.includes(TABLES.inputs))).toEqual([]);
        const dynamoResources = st
            .filter((x) => x.actions.some((a) => a.startsWith("dynamodb:")))
            .flatMap((x) => x.resources)
            .filter((r) => Object.values(TABLES).some((t) => r.includes(t)));
        expect(
            dynamoResources.filter((r) => /\/index\/(\*|assetIdGSI|BucketIdGSI)/.test(r))
        ).toEqual([]);
    });

    test("control: the query role's table read keeps its index wildcard", () => {
        const st = statementsOf(commercial, "dataCatalogQueryService");
        expect(st.some((x) => x.resources.some((r) => r.endsWith("/index/*")))).toBe(true);
    });

    test("both read registrations by bucketId and the location index", () => {
        for (const name of [
            "assetDataCatalogAssetSync",
            "assetDataCatalogReconcileSweep",
        ] as const) {
            const st = statementsOf(commercial, name);
            expect(holds(st, "dynamodb:Query", (r) => onTable(r, "buckets"))).toBe(true);
            expect(holds(st, "dynamodb:Query", (r) => r.endsWith("/index/bucketNameGSI"))).toBe(
                true
            );
            expect(
                holds(
                    st,
                    "dynamodb:Query",
                    (r) => r.includes(TABLES.asset) && r.endsWith("/index/AssetLocationGSI")
                )
            ).toBe(true);
        }
    });

    test("file sync attributes keys through the asset and bucket tables' indexes", () => {
        const st = statementsOf(commercial, "assetDataCatalogFileSync");
        expect(
            holds(st, "dynamodb:Query", (r) => r.includes(TABLES.asset) && r.endsWith("/index/*"))
        ).toBe(true);
        expect(
            holds(st, "dynamodb:Query", (r) => r.includes(TABLES.buckets) && r.endsWith("/index/*"))
        ).toBe(true);
        expect(holds(st, "dynamodb:GetItem", (r) => onTable(r, "buckets"))).toBe(true);
        // No execution function is invoked; the one invoke is the prune function's.
        const invoked = st.filter((x) => x.actions.includes("lambda:InvokeFunction"));
        expect(invoked).toHaveLength(1);
        expect(invoked[0].resources.every((r) => r.startsWith("${assetDataCatalogPrune"))).toBe(
            true
        );
    });
});

describe("the network-interface Deny", () => {
    test("the statement helper leaves out the Deny the VPC aspect attaches", () => {
        const s = assetDataCatalogSynth("commercial", {
            mutate: (c: any) => {
                c.app.useGlobalVpc.enabled = true;
                c.app.useGlobalVpc.useForAllLambdas = false;
                c.app.addons.useAssetDataCatalog.catalog.useFargateExtractor = true;
            },
            mutateKey: "assetDataCatalogFargate",
        });
        const sweepRole = roleIdOf(fnResource(s, "assetDataCatalogReconcileSweep"));
        // Control: the aspect's policy names the sweep's role and holds the Deny.
        const denyPolicies = policyResources(s, sweepRole, ["AWS::IAM::Policy"]).filter((p) =>
            p.logicalId.includes(LAMBDA_ENI_DENY_POLICY_ID)
        );
        expect(denyPolicies).toHaveLength(1);
        const denies = denyPolicies[0].properties.PolicyDocument.Statement.filter(
            (st: any) => st.Effect === "Deny" && st.Sid === "DenyEniChangesByFunctionCode"
        );
        expect(denies).toHaveLength(1);
        // The helper keeps Allow statements only.
        const unfiltered = statementsOf(s, "assetDataCatalogReconcileSweep", true);
        expect(unfiltered.some((st) => st.raw.Effect === "Deny")).toBe(true);
        const helper = statementsOf(s, "assetDataCatalogReconcileSweep");
        expect(helper.some((st) => st.raw.Effect === "Deny")).toBe(false);
    });
});

describe("cross-calls and the sweep's self-invoke", () => {
    test("asset sync holds the abort cross-call and the Glue deregistration actions", () => {
        const st = statementsOf(commercial, "assetDataCatalogAssetSync");
        expect(holds(st, "lambda:InvokeFunction", (r) => /:function:/.test(r))).toBe(true);
        for (const a of [
            "glue:DeleteTable",
            "glue:BatchDeletePartition",
            // Glue also checks the single-partition action for the batch delete.
            "glue:DeletePartition",
            "glue:CreateTable",
            "glue:BatchCreatePartition",
        ]) {
            expect(holds(st, a)).toBe(true);
        }
        expect(
            holds(st, "dynamodb:Query", (r) => r.endsWith("/index/WorkflowExecInputsByAssetGSI"))
        ).toBe(true);
        expect(
            holds(st, "sqs:SendMessage", (r) => r.includes("AssetDataCatalogAssetSyncQueue"))
        ).toBe(true);
        expect(holds(st, "sqs:SendMessage", (r) => r.includes("CatalogLaunchQueue"))).toBe(true);
    });

    test("asset sync holds what the enable path calls, each on its own resource", () => {
        const st = statementsOf(commercial, "assetDataCatalogAssetSync");
        const aTables = (r: string) => /\/a_\*$/.test(r);
        const fileIndex = (r: string) => /\/file_index$/.test(r);
        // CreateTable only on the per-asset tables; the shared file_index table cannot be created or deleted.
        expect(holds(st, "glue:CreateTable", aTables)).toBe(true);
        expect(holds(st, "glue:CreateTable", fileIndex)).toBe(false);
        expect(holds(st, "glue:GetTable", aTables)).toBe(true);
        // The file_index descriptor is read and its partition is created.
        expect(holds(st, "glue:GetTable", fileIndex)).toBe(true);
        expect(holds(st, "glue:BatchCreatePartition", fileIndex)).toBe(true);
        expect(holds(st, "glue:BatchCreatePartition", aTables)).toBe(false);
        // The instance id.
        expect(holds(st, "glue:GetDatabase", (r) => /:database\//.test(r))).toBe(true);
        for (const a of ["s3:ListBucket", "s3:ListBucketVersions", "s3:GetObject"]) {
            expect([a, holds(st, a)]).toEqual([a, true]);
        }
        // It writes no object and changes no Glue table definition.
        for (const a of ["s3:PutObject", "s3:DeleteObject", "glue:UpdateTable"]) {
            expect([a, holds(st, a)]).toEqual([a, false]);
        }
    });

    test("the status route reads the Glue database's creation time", () => {
        const st = statementsOf(commercial, "assetDataCatalogService");
        const glue = st.filter((x) => x.actions.some((a) => a.startsWith("glue:")));
        expect(glue.flatMap((x) => x.actions).sort()).toEqual([
            "glue:GetDatabase",
            "glue:GetTable",
        ]);
    });

    test("asset sync's Glue grants cannot delete file_index and hold nothing unused", () => {
        const st = statementsOf(commercial, "assetDataCatalogAssetSync");
        expect(holds(st, "glue:DeleteTable", (r) => /\/a_\*$/.test(r))).toBe(true);
        expect(holds(st, "glue:DeleteTable", (r) => /\/file_index$/.test(r))).toBe(false);
        expect(holds(st, "glue:DeleteTable", (r) => /\/\*$/.test(r))).toBe(false);
        expect(holds(st, "glue:BatchDeletePartition", (r) => /\/file_index$/.test(r))).toBe(true);
        expect(holds(st, "glue:DeletePartition", (r) => /\/file_index$/.test(r))).toBe(true);
        expect(holds(st, "glue:GetPartitions")).toBe(false);
        expect(holds(st, "glue:GetTables")).toBe(true);
        expect(holds(st, "glue:GetDatabase")).toBe(true);
    });

    test("the sweep holds the details cross-call and may invoke itself", () => {
        const st = statementsOf(commercial, "assetDataCatalogReconcileSweep");
        expect(holds(st, "glue:DeletePartition")).toBe(true);
        expect(holds(st, "lambda:InvokeFunction", (r) => /:function:/.test(r))).toBe(true);
        expect(
            holds(st, "sqs:SendMessage", (r) => r.includes("AssetDataCatalogAssetSyncQueue"))
        ).toBe(true);
        expect(holds(st, "sqs:SendMessage", (r) => r.includes("CatalogLaunchQueue"))).toBe(true);
    });

    test("the sweep's self-invoke is a standalone policy, not a default-policy statement", () => {
        const sweep = fnResource(commercial, "assetDataCatalogReconcileSweep");
        const roleId = roleIdOf(sweep);
        const standalone = inAddon(commercial.ofType("AWS::IAM::Policy")).filter((p) =>
            p.logicalId.startsWith("assetDataCatalogReconcileSweepSelfInvokePolicy")
        );
        expect(standalone).toHaveLength(1);
        expect(standalone[0].properties.Roles).toEqual([{ Ref: roleId }]);
        const statements = standalone[0].properties.PolicyDocument.Statement;
        expect(statements).toHaveLength(1);
        expect(statements[0].Action).toBe("lambda:InvokeFunction");
        expect(statements[0].Resource).toEqual({ "Fn::GetAtt": [sweep.logicalId, "Arn"] });
        // Nothing in the role's default or overflow policy names the function itself.
        const others = policyResources(commercial, roleId, [
            "AWS::IAM::Policy",
            "AWS::IAM::ManagedPolicy",
        ]).filter((p) => p.logicalId !== standalone[0].logicalId);
        expect(others.length).toBeGreaterThan(0);
        for (const p of others) {
            expect(JSON.stringify(p.properties.PolicyDocument)).not.toContain(
                `"${sweep.logicalId}"`
            );
        }
    });

    test("only asset sync invokes the abort function; only the sweep invokes the details function", () => {
        const allInvokers = (name: FunctionName) =>
            statementsOf(commercial, name)
                .filter((x) => x.actions.includes("lambda:InvokeFunction"))
                .flatMap((x) => x.resources);
        // The prune function is invoked by file sync, asset sync and the sweep (assetDataCatalogPrune.test.ts).
        const isPrune = (r: string) => r.startsWith("${assetDataCatalogPrune");
        const invokers = (name: FunctionName) => allInvokers(name).filter((r) => !isPrune(r));
        for (const name of [
            "assetDataCatalogFileSync",
            "assetDataCatalogAssetSync",
            "assetDataCatalogReconcileSweep",
        ] as FunctionName[]) {
            expect(allInvokers(name).filter(isPrune)).toHaveLength(1);
        }
        // Asset sync: one named function. The sweep: one named function plus itself (the standalone policy).
        expect(invokers("assetDataCatalogAssetSync")).toHaveLength(1);
        const sweepInvokes = invokers("assetDataCatalogReconcileSweep");
        expect(sweepInvokes).toHaveLength(2);
        expect(
            sweepInvokes.filter((r) => r.startsWith("${assetDataCatalogReconcileSweep"))
        ).toHaveLength(1);
        expect(sweepInvokes).not.toContain(invokers("assetDataCatalogAssetSync")[0]);
        expect(invokers("assetDataCatalogAssetSync")[0]).toMatch(/executionService|execution/i);
        expect(sweepInvokes.some((r) => /executionDetails/.test(r))).toBe(true);
        for (const name of [
            "assetDataCatalogService",
            "dataCatalogQueryService",
            "assetDataCatalogFileSync",
        ] as FunctionName[]) {
            expect(invokers(name)).toEqual([]);
        }
    });
});

describe("KMS grants", () => {
    /** Every Allow statement on a `kms:` action in the add-on stack, with the role (or roles) it is attached to. */
    function addonKmsStatements(s: SynthResult): { roles: string; st: any }[] {
        const out: { roles: string; st: any }[] = [];
        for (const p of inAddon([
            ...s.ofType("AWS::IAM::Policy"),
            ...s.ofType("AWS::IAM::ManagedPolicy"),
        ])) {
            for (const st of (p.properties.PolicyDocument?.Statement ?? []) as any[]) {
                out.push({ roles: JSON.stringify(p.properties.Roles ?? []), st });
            }
        }
        for (const r of inAddon(s.ofType("AWS::IAM::Role"))) {
            for (const policy of (r.properties.Policies ?? []) as any[]) {
                for (const st of (policy.PolicyDocument?.Statement ?? []) as any[]) {
                    out.push({ roles: r.logicalId, st });
                }
            }
        }
        return out.filter(
            ({ st }) =>
                st.Effect === "Allow" &&
                ([] as string[]).concat(st.Action ?? []).some((a) => a.startsWith("kms:"))
        );
    }
    const viaOf = (st: any): string[] =>
        ([] as string[]).concat(st.Condition?.StringLike?.["kms:ViaService"] ?? []);

    const kmsOn = (c: any) => (c.app.useKmsCmkEncryption.enabled = true);
    const cells: [string, TemplateName, (c: any) => void][] = [
        ["commercial key on", "commercial", kmsOn],
        ["govcloud key on", "govcloud", kmsOn],
        [
            "commercial key on, VPC, Fargate extractor, CodeBuild",
            "commercial",
            (c: any) => {
                kmsOn(c);
                c.app.useGlobalVpc.enabled = true;
                c.app.addons.useAssetDataCatalog.catalog.useFargateExtractor = true;
                c.app.addons.useAssetDataCatalog.catalog.useCodeBuild = true;
            },
        ],
    ];

    test.each(cells)(
        "%s: no Allow on a key without kms:ViaService (no direct key call), Encrypt only via DynamoDB",
        (label, template, mutate) => {
            const s = assetDataCatalogSynth(template, {
                mutate,
                mutateKey: `kmsVia-${label.replace(/[^a-z]/gi, "")}`,
            });
            const statements = addonKmsStatements(s);
            // Control: the key statements were found (six backend roles alone hold 18 of them).
            expect(statements.length).toBeGreaterThanOrEqual(18);
            // One exemption, not an add-on role: CDK's BucketDeployment singleton of the core
            // `VamsSchemaRegistration` construct (shared by every registering pipeline, unchanged here) copies the
            // bundle into the auxiliary bucket at deploy and holds that bucket's key through CDK's own grant.
            const bucketDeployment = /CustomCDKBucketDeployment[0-9A-F]+ServiceRole/;
            const unconditioned = statements
                .filter(({ st }) => viaOf(st).length === 0)
                .map(({ roles, st }) => [roles, st.Action]);
            expect(unconditioned.filter(([roles]) => !bucketDeployment.test(roles))).toEqual([]);
            expect(unconditioned.length).toBeLessThanOrEqual(1);
            for (const { roles, st } of statements) {
                if (bucketDeployment.test(roles)) continue;
                const actions = ([] as string[]).concat(st.Action);
                const via = viaOf(st);
                for (const service of via) {
                    expect(service).toMatch(/^(dynamodb|s3|sqs|events|athena)\.\*$/);
                }
                if (actions.some((a) => a === "kms:Encrypt" || a === "kms:ReEncrypt*")) {
                    expect([roles, via]).toEqual([roles, ["dynamodb.*"]]);
                }
                if (actions.includes("kms:CreateGrant")) {
                    expect([
                        roles,
                        actions,
                        st.Condition.Bool?.["kms:GrantIsForAWSResource"],
                    ]).toEqual([roles, ["kms:CreateGrant"], "true"]);
                }
                for (const a of actions) {
                    expect([roles, a]).not.toEqual([roles, "kms:ListKeys"]);
                    expect([roles, a]).not.toEqual([roles, "kms:ListAliases"]);
                }
            }
        }
    );

    test("the six backend and launcher roles hold the key only through the services their handlers use", () => {
        const on = assetDataCatalogSynth("govcloud", { mutate: kmsOn, mutateKey: "kmsOn" });
        const off = assetDataCatalogSynth("commercial", {
            mutate: (c: any) => (c.app.useKmsCmkEncryption.enabled = false),
            mutateKey: "kmsOff",
        });
        const expected: Record<string, string[]> = {
            assetDataCatalogService: ["dynamodb.*", "s3.*", "sqs.*"],
            dataCatalogQueryService: ["athena.*", "dynamodb.*", "s3.*"],
            assetDataCatalogFileSync: ["dynamodb.*", "s3.*", "sqs.*"],
            assetDataCatalogAssetSync: ["dynamodb.*", "s3.*", "sqs.*"],
            assetDataCatalogReconcileSweep: ["dynamodb.*", "s3.*", "sqs.*"],
            catalogLauncher: ["dynamodb.*", "sqs.*"],
        };
        for (const [name, services] of Object.entries(expected)) {
            const fn = inAddon(on.ofType("AWS::Lambda::Function")).find(
                (f) => f.properties.Handler === `${HANDLER_PREFIX}${name}.lambda_handler`
            )!;
            const roleId = fn.properties.Role["Fn::GetAtt"][0];
            const mine = addonKmsStatements(on).filter(({ roles }) =>
                roles.includes(`"${roleId}"`)
            );
            const via = [...new Set(mine.flatMap(({ st }) => viaOf(st)))].sort();
            expect([name, via]).toEqual([name, services]);
            // Every statement is conditioned (no unconditioned Decrypt, Encrypt, GenerateDataKey or CreateGrant).
            expect([name, mine.filter(({ st }) => viaOf(st).length === 0)]).toEqual([name, []]);
            const offFn = inAddon(off.ofType("AWS::Lambda::Function")).find(
                (f) => f.properties.Handler === `${HANDLER_PREFIX}${name}.lambda_handler`
            )!;
            const offRole = offFn.properties.Role["Fn::GetAtt"][0];
            expect([
                name,
                addonKmsStatements(off).filter(({ roles }) => roles.includes(`"${offRole}"`)),
            ]).toEqual([name, []]);
        }
    });
});

describe("the cdk-nag suppressions carry the design reasons", () => {
    const suppressionsOf = (s: SynthResult, name: FunctionName) => {
        const roleId = roleIdOf(fnResource(s, name));
        return policyResources(s, roleId, ["AWS::IAM::Policy", "AWS::IAM::ManagedPolicy"]).flatMap(
            (p) =>
                ((p.raw?.Metadata?.cdk_nag?.rules_to_suppress ?? []) as any[]).map((r) => ({
                    policy: p.logicalId,
                    ...r,
                }))
        );
    };

    test("the three constants are one sentence each", () => {
        expect(DATA_CATALOG_QUERY_S3_NAG_REASON).toBe(
            "Athena reads catalog and in-place dataset objects with the query Lambda's identity through forward access sessions; there is no execution role."
        );
        expect(DATA_CATALOG_CATALOG_WRITE_NAG_REASON).toBe(
            "The catalog pipeline writes only inside each asset's .vams-catalog/ folder."
        );
        expect(DATA_CATALOG_GLUE_TABLE_NAG_REASON).toBe(
            "Per-asset tables are created at runtime; the scope is the add-on's own Glue database."
        );
        for (const reason of [
            DATA_CATALOG_QUERY_S3_NAG_REASON,
            DATA_CATALOG_CATALOG_WRITE_NAG_REASON,
            DATA_CATALOG_GLUE_TABLE_NAG_REASON,
        ]) {
            // The folder name `.vams-catalog` carries a dot of its own; it is not a sentence end.
            expect(reason.replace(/\.vams-catalog/g, "").match(/\./g)).toHaveLength(1);
            expect(reason.endsWith(".")).toBe(true);
        }
    });

    test("the Glue table wildcard regex accepts an account id and the pseudo-parameter", () => {
        const regex = DATA_CATALOG_GLUE_TABLE_APPLIES_TO("vams_data_catalog_abc");
        const body = regex.slice(1, regex.lastIndexOf("/"));
        const re = new RegExp(body);
        expect(
            re.test(
                "Resource::arn:<AWS::Partition>:glue:us-east-1:123456789012:table/vams_data_catalog_abc/*"
            )
        ).toBe(true);
        expect(
            re.test(
                "Resource::arn:<AWS::Partition>:glue:us-east-1:<AWS::AccountId>:table/vams_data_catalog_abc/*"
            )
        ).toBe(true);
        // Another database or a wildcard database stays a finding.
        expect(
            re.test("Resource::arn:<AWS::Partition>:glue:us-east-1:123456789012:table/other/*")
        ).toBe(false);
        expect(
            re.test("Resource::arn:<AWS::Partition>:glue:us-east-1:123456789012:table/*/*")
        ).toBe(false);
    });

    test("the query role's entries and the Glue entry of every function granted Glue", () => {
        const query = suppressionsOf(commercial, "dataCatalogQueryService");
        const s3 = query.filter((r) => r.reason === DATA_CATALOG_QUERY_S3_NAG_REASON);
        expect(s3.length).toBeGreaterThan(0);
        expect(JSON.stringify(s3.map((r) => r.applies_to))).toMatch(/Bucket/);
        for (const name of [
            "dataCatalogQueryService",
            "assetDataCatalogService",
            "assetDataCatalogAssetSync",
            "assetDataCatalogReconcileSweep",
        ] as FunctionName[]) {
            const glue = suppressionsOf(commercial, name).filter(
                (r) => r.reason === DATA_CATALOG_GLUE_TABLE_NAG_REASON
            );
            expect([name, glue.length > 0]).toEqual([name, true]);
        }
    });

    test("control: file sync's asset-bucket entry carries the default reason", () => {
        const sync = suppressionsOf(commercial, "assetDataCatalogFileSync");
        expect(sync.some((r) => r.reason === DATA_CATALOG_QUERY_S3_NAG_REASON)).toBe(false);
        expect(
            sync.some((r) => /Object ARNs of the named same-Region asset buckets/.test(r.reason))
        ).toBe(true);
    });
});

/** The IAM policy sizes, in two cells that cover the widest role set. */
const SIZE_CELLS: [string, TemplateName, (c: any) => void][] = [
    ["commercial", "commercial", () => undefined],
    [
        "govcloud",
        "govcloud",
        (c: any) => {
            c.app.useKmsCmkEncryption.enabled = true;
            c.app.useGlobalVpc.enabled = true;
            c.app.useGlobalVpc.useForAllLambdas = true;
            c.app.assetBuckets.externalAssetBuckets = [1, 2, 3].map((n) => ({
                bucketArn: `arn:aws-us-gov:s3:::external-assets-${n}`,
                baseAssetsPrefix: "/",
                defaultSyncDatabaseId: `external${n}`,
            }));
        },
    ],
    [
        "govcloud-10-buckets",
        "govcloud",
        (c: any) => {
            c.app.useKmsCmkEncryption.enabled = true;
            c.app.assetBuckets.externalAssetBuckets = Array.from({ length: 10 }, (_, i) => ({
                bucketArn: `arn:aws-us-gov:s3:::external-assets-${i + 1}`,
                baseAssetsPrefix: "/",
                defaultSyncDatabaseId: `external${i + 1}`,
            }));
        },
    ],
];
const OVERFLOW_LOGICAL_ID = /OverflowPolicy\d+[0-9A-F]{8}$/;

describe.each(SIZE_CELLS)("policy size: %s with the add-on on", (name, template, mutate) => {
    let s: SynthResult;
    beforeAll(() => {
        s =
            name === "commercial"
                ? commercial
                : assetDataCatalogSynth(template, { mutate, mutateKey: `iamSize-${name}` });
    });

    test("every managed policy under the add-on stack is a CDK overflow policy", () => {
        const managed = inAddon(s.ofType("AWS::IAM::ManagedPolicy"));
        expect(managed.filter((p) => !OVERFLOW_LOGICAL_ID.test(p.logicalId))).toEqual([]);
    });

    test("no add-on role holds more than two overflow policies", () => {
        const roles = inAddon(s.ofType("AWS::IAM::Role"));
        for (const role of roles) {
            const overflow = policyResources(s, role.logicalId, ["AWS::IAM::ManagedPolicy"]);
            expect([role.logicalId, overflow.length <= 2]).toEqual([role.logicalId, true]);
        }
    });

    test("each add-on role's inline policy size is logged and within the IAM limit", () => {
        const roles = inAddon(s.ofType("AWS::IAM::Role"));
        expect(roles.length).toBeGreaterThanOrEqual(5);
        const lines: string[] = [];
        for (const role of roles) {
            const size = roleInlineSize(s, role.logicalId, role.stack);
            const eniDeny = size.policies.find(([id]) => id.includes(LAMBDA_ENI_DENY_POLICY_ID));
            const total = size.total - (eniDeny ? eniDeny[1] : 0);
            lines.push(
                `[${name}] ${role.logicalId}: inline=${total} overflow=${size.managed.length}` +
                    (eniDeny ? ` eniDeny=${eniDeny[1]}` : "")
            );
            expect(total).toBeLessThanOrEqual(10240);
        }
        console.log(lines.join("\n"));
    });
});

describe("the sweep's and asset sync's Glue grants are scoped to the add-on database", () => {
    test("no Glue statement names another database or a wildcard database", () => {
        for (const name of FUNCTIONS) {
            const glue = statementsOf(commercial, name).filter((x) =>
                x.actions.some((a) => a.startsWith("glue:"))
            );
            for (const st of glue) {
                expect(st.resources.filter((r) => /:(database|table)\/(\*|[^v])/.test(r))).toEqual(
                    []
                );
                expect(st.actions.filter((a) => a === "glue:*")).toEqual([]);
            }
        }
    });

    test("the query role's actions on the catalog ARN stay read-only", () => {
        const st = statementsOf(commercial, "dataCatalogQueryService");
        expect(
            actionsOnResource(st, (r) => r.endsWith(":catalog")).filter((a) =>
                /Create|Delete|Update/.test(a)
            )
        ).toEqual([]);
    });
});
