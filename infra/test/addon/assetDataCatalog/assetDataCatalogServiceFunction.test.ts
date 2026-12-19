/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The `assetDataCatalogService` function (the asset status, schema, reprocess and database schema routes) and the `dataCatalogQueryService`
 * function: the environment names the handlers read, the table reads the service holds beside the baseline
 * grants, and the compliance quarantine setting the query scope module requires (it answers 503 on an unset
 * value, so the query function carries "true" or "false", and while "true" the one `BatchGetItem` statement; the
 * service function counts assets and reads no quarantine state).
 *
 * Synth cannot prove an action list is sufficient; each statement is derived from the AWS Service Reference
 * and the sandbox smoke exercises each grant.
 */

import { SynthResult, Resource } from "../../support/templateSynth";
import { assetDataCatalogSynth } from "./support/assetDataCatalogSynth";

jest.setTimeout(900_000);

const ADDON_STACK = /AssetDataCatalogBuilderNestedStack/;
const HANDLER_PREFIX = "handlers.addon.assetDataCatalog.";
type FunctionName = "assetDataCatalogService" | "dataCatalogQueryService";

const inAddon = (resources: Resource[]) => resources.filter((r) => ADDON_STACK.test(r.stack));

function fnResource(s: SynthResult, name: FunctionName): Resource {
    const found = inAddon(s.ofType("AWS::Lambda::Function")).filter(
        (r) => r.properties.Handler === `${HANDLER_PREFIX}${name}.lambda_handler`
    );
    expect(found).toHaveLength(1);
    return found[0];
}

interface Statement {
    actions: string[];
    resources: string[];
}

/** Every Allow statement of the role's inline and managed policies. */
function statementsOf(s: SynthResult, name: FunctionName): Statement[] {
    const roleId = fnResource(s, name).properties.Role["Fn::GetAtt"][0];
    return inAddon(["AWS::IAM::Policy", "AWS::IAM::ManagedPolicy"].flatMap((t) => s.ofType(t)))
        .filter((p) => JSON.stringify(p.properties.Roles ?? []).includes(`"${roleId}"`))
        .flatMap((p) => p.properties.PolicyDocument.Statement as any[])
        .filter((st) => st.Effect === "Allow")
        .map((st) => ({
            actions: ([] as string[]).concat(st.Action ?? []),
            resources: ([] as any[]).concat(st.Resource ?? []).map((r) => SynthResult.flatten(r)),
        }));
}

const environmentOf = (s: SynthResult, name: FunctionName): Record<string, any> =>
    fnResource(s, name).properties.Environment?.Variables ?? {};

const actionsOn = (statements: Statement[], match: (resource: string) => boolean): string[] =>
    [...new Set(statements.filter((st) => st.resources.some(match)).flatMap((st) => st.actions))]
        .filter((a) => a.startsWith("dynamodb:"))
        .sort();

const onTable = (name: string) => (resource: string) =>
    resource.includes(name) && !resource.includes("/index/");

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

describe("assetDataCatalogService environment", () => {
    test("carries the names the handler reads", () => {
        const env = environmentOf(commercial, "assetDataCatalogService");
        expect(Object.keys(env)).toEqual(
            expect.arrayContaining([
                "ASSET_DATA_CATALOG_LAUNCHER_QUEUE_URL",
                "ASSET_DATA_CATALOG_GLUE_DATABASE",
                "DATA_CATALOG_QUERY_MAX_ASSETS_PER_DATABASE_QUERY",
            ])
        );
        expect(env.DATA_CATALOG_QUERY_MAX_ASSETS_PER_DATABASE_QUERY).toBe("5000");
    });
});

describe("assetDataCatalogService table reads", () => {
    test("reads the S3 asset buckets table and the databases table, and writes neither", () => {
        const st = statementsOf(commercial, "assetDataCatalogService");
        for (const table of ["S3AssetBucketsStorageTable", "DatabaseStorageTable"]) {
            const actions = actionsOn(st, (r) => r.includes(table));
            expect(actions).toEqual(expect.arrayContaining(["dynamodb:GetItem", "dynamodb:Query"]));
            expect(actions.filter((a) => /Put|Update|Delete|BatchWrite/.test(a))).toEqual([]);
        }
    });

    test("writes only the catalog-state table (UpdateItem for the pending reprocess) and never the asset table", () => {
        const st = statementsOf(commercial, "assetDataCatalogService");
        expect(actionsOn(st, onTable("AssetDataCatalogStateStorageTable"))).toEqual(
            expect.arrayContaining(["dynamodb:UpdateItem", "dynamodb:Query"])
        );
        expect(
            actionsOn(st, (r) => r.includes("AssetStorageTable")).filter((a) =>
                /Put|Update|Delete|BatchWrite/.test(a)
            )
        ).toEqual([]);
    });

    test("holds no object write and no version listing on any bucket", () => {
        const st = statementsOf(commercial, "assetDataCatalogService");
        for (const action of ["s3:PutObject", "s3:ListBucketVersions"]) {
            expect(st.some((x) => x.actions.includes(action))).toBe(false);
        }
        expect(st.some((x) => x.actions.some((a) => a.startsWith("s3:DeleteObject")))).toBe(false);
        // Positive control: the pre-flight and the HeadObject need ListBucket and GetObject.
        expect(st.some((x) => x.actions.includes("s3:ListBucket"))).toBe(true);
        expect(st.some((x) => x.actions.includes("s3:GetObject"))).toBe(true);
    });

    test("sends to the launcher queue and calls no Lambda", () => {
        const st = statementsOf(commercial, "assetDataCatalogService");
        expect(st.some((x) => x.actions.includes("sqs:SendMessage"))).toBe(true);
        expect(st.some((x) => x.actions.includes("lambda:InvokeFunction"))).toBe(false);
    });
});

describe("the compliance quarantine setting of the query function", () => {
    // The service function counts assets (database schema route) and reads no quarantine state, so it holds neither the variable nor the read.
    const BOTH: FunctionName[] = ["dataCatalogQueryService"];

    test("assetDataCatalogService carries no quarantine variable and no compliance table read", () => {
        for (const synth of [commercial, quarantineOn]) {
            expect(
                environmentOf(synth, "assetDataCatalogService")
                    .COMPLIANCE_QUARANTINE_BLOCKS_DOWNLOAD
            ).toBeUndefined();
            expect(
                actionsOn(statementsOf(synth, "assetDataCatalogService"), (r) =>
                    r.includes("ComplianceAssetStateStorageTable")
                )
            ).toEqual([]);
        }
    });

    test.each(BOTH)(
        '%s carries exactly "false" while the block is off, and no table read',
        (name) => {
            const env = environmentOf(commercial, name);
            expect(env.COMPLIANCE_QUARANTINE_BLOCKS_DOWNLOAD).toBe("false");
            expect(env.COMPLIANCE_ASSET_STATE_STORAGE_TABLE_NAME).toBeUndefined();
            const st = statementsOf(commercial, name);
            expect(actionsOn(st, (r) => r.includes("ComplianceAssetStateStorageTable"))).toEqual(
                []
            );
        }
    );

    test.each(BOTH)(
        '%s carries "true", the table name and one BatchGetItem (no query, no index) while it is on',
        (name) => {
            const env = environmentOf(quarantineOn, name);
            expect(env.COMPLIANCE_QUARANTINE_BLOCKS_DOWNLOAD).toBe("true");
            expect(env.COMPLIANCE_ASSET_STATE_STORAGE_TABLE_NAME).toBeDefined();
            const st = statementsOf(quarantineOn, name);
            const compliance = st.filter((x) =>
                x.resources.some((r) => r.includes("ComplianceAssetStateStorageTable"))
            );
            expect(compliance).toHaveLength(1);
            expect(compliance[0].actions).toEqual(["dynamodb:BatchGetItem"]);
            expect(compliance[0].resources.every((r) => !r.includes("/index/"))).toBe(true);
        }
    );

    test.each(["assetDataCatalogFileSync", "assetDataCatalogAssetSync"] as const)(
        "the worker %s carries no quarantine variable",
        (name) => {
            const found = inAddon(commercial.ofType("AWS::Lambda::Function")).filter(
                (r) => r.properties.Handler === `${HANDLER_PREFIX}${name}.lambda_handler`
            );
            expect(found).toHaveLength(1);
            expect(
                found[0].properties.Environment?.Variables?.COMPLIANCE_QUARANTINE_BLOCKS_DOWNLOAD
            ).toBeUndefined();
        }
    );
});
