/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * T1 tier: the two dataset catalog tables across every shipped config template.
 *
 * Both are created unconditionally in the storage stack (so their records survive an add-on disable),
 * follow the storage builder's shared table settings (retained, auto-named, on-demand, point-in-time
 * recovery, the VAMS customer managed key when `app.useKmsCmkEncryption.enabled`), carry TTL on
 * `expiresAt`, have no stream, and publish their names as resource-name SSM parameters.
 */

import { RESOURCE_PARAM_KEYS } from "../../common/resourceParamKeys";
import {
    CATALOGED_ASSETS_BY_DATABASE_INDEX,
    CATALOGED_ASSETS_INDEX,
    DEREGISTERED_ASSETS_INDEX,
} from "../../lib/nestedStacks/storage/storageBuilder-nestedStack";
import {
    ALL_TEMPLATES,
    RESTRICTED_TEMPLATES,
    Resource,
    SynthResult,
    synthTemplate,
} from "../support/templateSynth";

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

describe("dataset catalog storage tables", () => {
    test.each(ALL_TEMPLATES)("%s: the catalog-state table, its keys and TTL", (name) => {
        const table = catalogTable(synthTemplate(name));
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
        const table = catalogTable(synthTemplate(name));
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
        const table = queryTable(synthTemplate(name));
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
            const s = synthTemplate(name);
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
            const s = synthTemplate(name);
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
        const s = synthTemplate("commercial");
        for (const table of [catalogTable(s), queryTable(s)]) {
            expect(table.properties.SSESpecification?.KMSMasterKeyId).toBeUndefined();
        }
    });

    test("the SSM keys are the core resource-name paths", () => {
        expect(RESOURCE_PARAM_KEYS.dynamoTables.assetDataCatalogStateStorage).toBe(
            "dynamoTables/assetDataCatalogStateStorage"
        );
        expect(RESOURCE_PARAM_KEYS.dynamoTables.assetDataCatalogQueryStorage).toBe(
            "dynamoTables/assetDataCatalogQueryStorage"
        );
    });
});

describe("ResourceNamesBuilder publishes both table names", () => {
    const paramsEndingWith = (s: SynthResult, suffix: string) =>
        s.where("AWS::SSM::Parameter", (r) =>
            SynthResult.flatten(r.properties.Name).endsWith(`/resourceNames/${suffix}`)
        );

    test.each(ALL_TEMPLATES)("%s: exactly one parameter per table key", (name) => {
        const s = synthTemplate(name);
        for (const key of [
            RESOURCE_PARAM_KEYS.dynamoTables.assetDataCatalogStateStorage,
            RESOURCE_PARAM_KEYS.dynamoTables.assetDataCatalogQueryStorage,
        ]) {
            expect(paramsEndingWith(s, key)).toHaveLength(1);
        }
    });
});
