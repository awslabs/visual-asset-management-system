/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The `dataCatalogQueryService` function (the query start and status routes and the five-minute reaper): the deltas the query lifecycle
 * adds to the grants of the add-on stack, and the environment names its handler reads at import. The handler
 * starts, observes and stops Athena queries as the caller's scope, so each statement is checked for what it
 * grants and what it does not.
 *
 * Synth cannot prove an action list is sufficient; each statement is derived from the AWS Service Reference
 * and the sandbox smoke exercises each grant.
 */

import { SynthResult, Resource } from "../../support/templateSynth";
import { assetDataCatalogSynth } from "./support/assetDataCatalogSynth";

jest.setTimeout(900_000);

const ADDON_STACK = /AssetDataCatalogBuilderNestedStack/;
const HANDLER = "handlers.addon.assetDataCatalog.dataCatalogQueryService.lambda_handler";

const inAddon = (resources: Resource[]) => resources.filter((r) => ADDON_STACK.test(r.stack));

function queryFunction(s: SynthResult): Resource {
    const found = inAddon(s.ofType("AWS::Lambda::Function")).filter(
        (r) => r.properties.Handler === HANDLER
    );
    expect(found).toHaveLength(1);
    return found[0];
}

interface Statement {
    actions: string[];
    resources: string[];
    raw: any;
}

function statementsOf(s: SynthResult, fn: Resource): Statement[] {
    const roleId = fn.properties.Role["Fn::GetAtt"][0];
    return inAddon(["AWS::IAM::Policy", "AWS::IAM::ManagedPolicy"].flatMap((t) => s.ofType(t)))
        .filter((p) => JSON.stringify(p.properties.Roles ?? []).includes(`"${roleId}"`))
        .flatMap((p) => p.properties.PolicyDocument.Statement as any[])
        .filter((st) => st.Effect === "Allow")
        .map((st) => ({
            actions: ([] as string[]).concat(st.Action ?? []),
            resources: ([] as any[]).concat(st.Resource ?? []).map((r) => SynthResult.flatten(r)),
            raw: st,
        }));
}

const dynamoActionsOn = (statements: Statement[], table: string): string[] =>
    [
        ...new Set(
            statements
                .filter((st) => st.resources.some((r) => r.includes(table)))
                .flatMap((st) => st.actions)
        ),
    ]
        .filter((a) => a.startsWith("dynamodb:"))
        .sort();

const WRITES = /Put|Update|Delete|BatchWrite/;

let commercial: SynthResult;
let quarantineOn: SynthResult;
beforeAll(() => {
    commercial = assetDataCatalogSynth("commercial");
    quarantineOn = assetDataCatalogSynth("commercial", {
        mutate: (c: any) => {
            c.app.compliance.quarantineBlocksDownload = true;
        },
        mutateKey: "quarantineBlocksDownload",
    });
});

describe("the query function role", () => {
    test("belongs to this function alone", () => {
        const fn = queryFunction(commercial);
        const roleId = fn.properties.Role["Fn::GetAtt"][0];
        const others = inAddon(commercial.ofType("AWS::Lambda::Function")).filter(
            (r) => r !== fn && r.properties.Role?.["Fn::GetAtt"]?.[0] === roleId
        );
        expect(others).toEqual([]);
    });

    test("may read the runtime statistics of a query on the add-on workgroup only", () => {
        const statements = statementsOf(commercial, queryFunction(commercial));
        const holders = statements.filter((st) =>
            st.actions.includes("athena:GetQueryRuntimeStatistics")
        );
        expect(holders).toHaveLength(1);
        expect(holders[0].resources).toHaveLength(1);
        expect(holders[0].resources[0]).toMatch(
            /:athena:[^:]+:[^:]+:workgroup\/vams-data-catalog-/
        );
        // The ARN is built from the stack's partition, never a literal one.
        expect(JSON.stringify(holders[0].raw.Resource)).toContain("AWS::Partition");
        expect(JSON.stringify(holders[0].raw.Resource)).not.toContain("arn:aws:");
        // Every Athena action is on that one resource, and none names a wildcard resource.
        for (const st of statements.filter((x) => x.actions.some((a) => a.startsWith("athena:")))) {
            expect(st.resources).toHaveLength(1);
            expect(st.resources[0]).not.toBe("*");
        }
    });

    test("holds exactly Query on the S3 asset buckets table and GetItem on the databases table, on the table ARN only", () => {
        const statements = statementsOf(commercial, queryFunction(commercial));
        expect(dynamoActionsOn(statements, "S3AssetBucketsStorageTable")).toEqual([
            "dynamodb:Query",
        ]);
        expect(dynamoActionsOn(statements, "DatabaseStorageTable")).toEqual(["dynamodb:GetItem"]);
        for (const table of ["S3AssetBucketsStorageTable", "DatabaseStorageTable"]) {
            const resources = statements
                .flatMap((st) => st.resources)
                .filter((r) => r.includes(table));
            expect(resources.length).toBeGreaterThan(0);
            expect(resources.filter((r) => r.includes("/index/") || r.endsWith("*"))).toEqual([]);
        }
    });

    test("holds exactly GetItem on the jobs table, on the table ARN only", () => {
        const statements = statementsOf(commercial, queryFunction(commercial));
        expect(dynamoActionsOn(statements, "JobsStorageTable")).toEqual(["dynamodb:GetItem"]);
        const resources = statements
            .flatMap((st) => st.resources)
            .filter((r) => r.includes("JobsStorageTable"));
        expect(resources.length).toBeGreaterThan(0);
        expect(resources.filter((r) => r.includes("/index/") || r.endsWith("*"))).toEqual([]);
    });

    test("holds exactly the five point calls on the query-state table, with no Query, Scan or BatchWriteItem and no index", () => {
        const statements = statementsOf(commercial, queryFunction(commercial));
        expect(dynamoActionsOn(statements, "AssetDataCatalogQueryStorageTable")).toEqual([
            "dynamodb:BatchGetItem",
            "dynamodb:DeleteItem",
            "dynamodb:GetItem",
            "dynamodb:PutItem",
            "dynamodb:UpdateItem",
        ]);
        const resources = statements
            .flatMap((st) => st.resources)
            .filter((r) => r.includes("AssetDataCatalogQueryStorageTable"));
        expect(resources.filter((r) => r.includes("/index/") || r.endsWith("*"))).toEqual([]);
    });

    test("never writes the asset, catalog-state or compliance tables", () => {
        const statements = statementsOf(quarantineOn, queryFunction(quarantineOn));
        for (const table of [
            "AssetStorageTable",
            "AssetDataCatalogStateStorageTable",
            "ComplianceAssetStateStorageTable",
        ]) {
            const actions = dynamoActionsOn(statements, table).filter((a) => WRITES.test(a));
            expect(actions).toEqual([]);
        }
    });

    test("holds no asset-bucket write and no version listing", () => {
        // The results bucket is the one bucket the function writes (the workgroup's output); every other statement
        // is on the asset buckets.
        const statements = statementsOf(commercial, queryFunction(commercial)).filter(
            (st) => !st.resources.some((r) => r.includes("AssetDataCatalogQueryResultsBucket"))
        );
        for (const action of ["s3:PutObject", "s3:ListBucketVersions"]) {
            expect(statements.some((x) => x.actions.includes(action))).toBe(false);
        }
        expect(statements.some((x) => x.actions.some((a) => a.startsWith("s3:DeleteObject")))).toBe(
            false
        );
        // Control: the schema.json read of the asset query start route needs GetObject.
        expect(statements.some((x) => x.actions.includes("s3:GetObject"))).toBe(true);
    });
});

describe("the query function environment", () => {
    test("carries the names the handler reads at import, with the shipped defaults", () => {
        const env = queryFunction(commercial).properties.Environment?.Variables ?? {};
        expect(env).toMatchObject({
            DATA_CATALOG_QUERY_MAX_CONCURRENT_QUERIES: "5",
            DATA_CATALOG_QUERY_MAX_CONCURRENT_QUERIES_PER_USER: "2",
            DATA_CATALOG_QUERY_MAX_QUERY_RUNTIME_SECONDS: "600",
            DATA_CATALOG_QUERY_RESULT_REUSE_MAX_AGE_MINUTES: "0",
            DATA_CATALOG_QUERY_RESULTS_RETENTION_DAYS: "7",
            DATA_CATALOG_QUERY_MAX_BYTES_SCANNED_PER_USER_PER_HOUR: "107374182400",
            DATA_CATALOG_QUERY_MAX_ASSETS_PER_DATABASE_QUERY: "5000",
            DATA_CATALOG_QUERY_BYTES_SCANNED_CUTOFF_PER_QUERY: "10737418240",
        });
        expect(env.JOBS_STORAGE_TABLE_NAME).toBeDefined();
        expect(typeof env.ASSET_DATA_CATALOG_WORKGROUP).toBe("string");
        expect(typeof env.ASSET_DATA_CATALOG_GLUE_DATABASE).toBe("string");
    });

    test("carries exactly the quarantine setting the scope module requires, and reads the compliance table only while it is on", () => {
        const off = queryFunction(commercial).properties.Environment.Variables;
        expect(off.COMPLIANCE_QUARANTINE_BLOCKS_DOWNLOAD).toBe("false");
        expect(
            dynamoActionsOn(
                statementsOf(commercial, queryFunction(commercial)),
                "ComplianceAssetStateStorageTable"
            )
        ).toEqual([]);

        const on = queryFunction(quarantineOn).properties.Environment.Variables;
        expect(on.COMPLIANCE_QUARANTINE_BLOCKS_DOWNLOAD).toBe("true");
        expect(
            dynamoActionsOn(
                statementsOf(quarantineOn, queryFunction(quarantineOn)),
                "ComplianceAssetStateStorageTable"
            )
        ).toEqual(["dynamodb:BatchGetItem"]);
    });
});
