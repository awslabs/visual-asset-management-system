/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * T1 tier: the two Asset Data Catalog tables across every shipped config template.
 *
 * Both live in the add-on stack, so a deployment with the add-on off holds neither. They follow the add-on
 * table settings (retained, auto-named, on-demand, point-in-time recovery, the VAMS customer managed key
 * when `app.useKmsCmkEncryption.enabled`), carry TTL on `expiresAt`, have no stream, and publish their names
 * under the add-on resource-name keys.
 */

import { ADDON_RESOURCE_PARAM_KEYS } from "../../../common/addonResourceParamKeys";
import { RESOURCE_PARAM_KEYS } from "../../../common/resourceParamKeys";
import {
    CATALOGED_ASSETS_BY_DATABASE_INDEX,
    CATALOGED_ASSETS_INDEX,
    DEREGISTERED_ASSETS_INDEX,
} from "../../../lib/nestedStacks/addon/assetDataCatalog/assetDataCatalogTables";
import {
    ALL_TEMPLATES,
    RESTRICTED_TEMPLATES,
    Resource,
    SynthResult,
    synthTemplate,
} from "../../support/templateSynth";
import { assetDataCatalogSynth, disableAssetDataCatalog } from "./support/assetDataCatalogSynth";

jest.setTimeout(600_000);

const keyNames = (r: Resource): string =>
    ((r.properties.KeySchema ?? []) as any[]).map((k) => k.AttributeName).join(",");

function oneTable(s: SynthResult, keys: string): Resource {
    const found = s.where("AWS::DynamoDB::Table", (r) => keyNames(r) === keys);
    if (found.length !== 1) {
        throw new Error(`${s.name}: expected one table keyed ${keys}, found ${found.length}`);
    }
    return found[0];
}
const catalogTable = (s: SynthResult) => oneTable(s, "databaseId:assetId,recordKey");
const queryTable = (s: SynthResult) => oneTable(s, "queryKey");

const sortedAttrs = (r: Resource) =>
    [...(r.properties.AttributeDefinitions as any[])].sort((a, b) =>
        a.AttributeName.localeCompare(b.AttributeName)
    );
const TTL = { AttributeName: "expiresAt", Enabled: true };

describe("Asset Data Catalog tables", () => {
    test.each(ALL_TEMPLATES)("%s: the catalog-state table, its keys and TTL", (name) => {
        const table = catalogTable(assetDataCatalogSynth(name));
        expect(table.logicalId).toMatch(/^AssetDataCatalogStateStorageTable/);
        expect(sortedAttrs(table)).toEqual(
            [
                "allListPartition",
                "assetId",
                "catalogedDatabaseId",
                "databaseId:assetId",
                "dateModified",
                "deregisteredListPartition",
                "recordKey",
            ].map((n) => ({ AttributeName: n, AttributeType: "S" }))
        );
        expect(table.properties.TimeToLiveSpecification).toEqual(TTL);
        expect(table.properties.StreamSpecification).toBeUndefined();
    });

    test.each(ALL_TEMPLATES)("%s: its three indexes", (name) => {
        const table = catalogTable(assetDataCatalogSynth(name));
        const gsis = [...(table.properties.GlobalSecondaryIndexes as any[])].sort((a, b) =>
            a.IndexName.localeCompare(b.IndexName)
        );
        expect(gsis).toEqual(
            [
                {
                    IndexName: CATALOGED_ASSETS_BY_DATABASE_INDEX,
                    KeySchema: [
                        { AttributeName: "catalogedDatabaseId", KeyType: "HASH" },
                        { AttributeName: "assetId", KeyType: "RANGE" },
                    ],
                    Projection: { ProjectionType: "ALL" },
                },
                {
                    IndexName: DEREGISTERED_ASSETS_INDEX,
                    KeySchema: [
                        { AttributeName: "deregisteredListPartition", KeyType: "HASH" },
                        { AttributeName: "dateModified", KeyType: "RANGE" },
                    ],
                    Projection: { ProjectionType: "ALL" },
                },
                {
                    IndexName: CATALOGED_ASSETS_INDEX,
                    KeySchema: [
                        { AttributeName: "allListPartition", KeyType: "HASH" },
                        { AttributeName: "dateModified", KeyType: "RANGE" },
                    ],
                    Projection: { ProjectionType: "ALL" },
                },
            ].sort((a, b) => a.IndexName.localeCompare(b.IndexName))
        );
    });

    test("the index names are the ones the plan fixes", () => {
        expect(CATALOGED_ASSETS_BY_DATABASE_INDEX).toBe("CatalogedAssetsByDatabaseGSI");
        expect(CATALOGED_ASSETS_INDEX).toBe("CatalogedAssetsGSI");
        expect(DEREGISTERED_ASSETS_INDEX).toBe("DeregisteredAssetsGSI");
    });

    test.each(ALL_TEMPLATES)("%s: the query table", (name) => {
        const table = queryTable(assetDataCatalogSynth(name));
        expect(table.logicalId).toMatch(/^AssetDataCatalogQueryStorageTable/);
        expect(table.properties.AttributeDefinitions).toEqual([
            { AttributeName: "queryKey", AttributeType: "S" },
        ]);
        expect(table.properties.GlobalSecondaryIndexes).toBeUndefined();
        expect(table.properties.TimeToLiveSpecification).toEqual(TTL);
        expect(table.properties.StreamSpecification).toBeUndefined();
    });

    test.each(ALL_TEMPLATES)(
        "%s: both retained on delete and replace, no TableName, on-demand, point-in-time recovery",
        (name) => {
            const s = assetDataCatalogSynth(name);
            for (const table of [catalogTable(s), queryTable(s)]) {
                expect(table.raw.DeletionPolicy).toBe("Retain");
                expect(table.raw.UpdateReplacePolicy).toBe("Retain");
                expect(table.properties.TableName).toBeUndefined();
                expect(table.properties.BillingMode).toBe("PAY_PER_REQUEST");
                expect(
                    table.properties.PointInTimeRecoverySpecification?.PointInTimeRecoveryEnabled
                ).toBe(true);
            }
        }
    );

    test.each(RESTRICTED_TEMPLATES)(
        "%s: both encrypted with the VAMS customer managed key",
        (name) => {
            const s = assetDataCatalogSynth(name);
            for (const table of [catalogTable(s), queryTable(s)]) {
                expect(table.properties.SSESpecification?.SSEEnabled).toBe(true);
                expect(table.properties.SSESpecification?.SSEType).toBe("KMS");
                expect(
                    SynthResult.flatten(table.properties.SSESpecification?.KMSMasterKeyId)
                ).toMatch(/\S/);
            }
        }
    );

    test("commercial ships the customer managed key off, so neither table names a key", () => {
        const s = assetDataCatalogSynth("commercial");
        for (const table of [catalogTable(s), queryTable(s)]) {
            expect(table.properties.SSESpecification?.KMSMasterKeyId).toBeUndefined();
        }
    });

    test("the SSM keys sit in the add-on lane and not in the core lane", () => {
        expect(ADDON_RESOURCE_PARAM_KEYS.dynamoTables.assetDataCatalogStateStorage).toBe(
            "addon/dynamoTables/assetDataCatalogStateStorage"
        );
        expect(ADDON_RESOURCE_PARAM_KEYS.dynamoTables.assetDataCatalogQueryStorage).toBe(
            "addon/dynamoTables/assetDataCatalogQueryStorage"
        );
        expect(Object.keys(RESOURCE_PARAM_KEYS.dynamoTables).join(" ")).not.toMatch(
            /assetDataCatalog|dataset/i
        );
    });
});

describe("the add-on publishes both table names", () => {
    const paramsEndingWith = (s: SynthResult, suffix: string) =>
        s.where("AWS::SSM::Parameter", (r) =>
            SynthResult.flatten(r.properties.Name).endsWith(`/${suffix}`)
        );

    test.each(ALL_TEMPLATES)("%s: exactly one parameter per table key", (name) => {
        const s = assetDataCatalogSynth(name);
        for (const key of [
            ADDON_RESOURCE_PARAM_KEYS.dynamoTables.assetDataCatalogStateStorage,
            ADDON_RESOURCE_PARAM_KEYS.dynamoTables.assetDataCatalogQueryStorage,
        ]) {
            expect(paramsEndingWith(s, key)).toHaveLength(1);
        }
    });
});

describe("the add-on off creates no catalog table", () => {
    test.each(ALL_TEMPLATES)("%s: no catalog table, index or parameter", (name) => {
        const s = synthTemplate(name, {
            mutate: disableAssetDataCatalog,
            mutateKey: "assetDataCatalogOff",
        });
        expect(
            s.where("AWS::DynamoDB::Table", (r) => keyNames(r) === "databaseId:assetId,recordKey")
        ).toEqual([]);
        expect(s.where("AWS::DynamoDB::Table", (r) => keyNames(r) === "queryKey")).toEqual([]);
        expect(s.grep("AssetDataCatalogStateStorage")).toEqual([]);
        expect(s.grep("AssetDataCatalogQueryStorage")).toEqual([]);
        expect(s.grep("assetDataCatalogStateStorage")).toEqual([]);
        expect(s.grep("assetDataCatalogQueryStorage")).toEqual([]);
        expect(s.grep("CatalogedAssetsGSI")).toEqual([]);
    });
});
