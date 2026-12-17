/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as dynamodb from "aws-cdk-lib/aws-dynamodb";
import * as kms from "aws-cdk-lib/aws-kms";
import { Construct } from "constructs";
import { ADDON_RESOURCE_PARAM_KEYS } from "../../../../common/addonResourceParamKeys";
import { storageResources } from "../../storage/storageBuilder-nestedStack";
import { addonDynamoDbTableDefaults, publishAddonResourceName } from "../addonStackHelpers";
import * as Config from "../../../../config/config";

/** Catalog state rows by the database that holds the cataloged asset (catalogedDatabaseId, assetId). */
export const CATALOGED_ASSETS_BY_DATABASE_INDEX = "CatalogedAssetsByDatabaseGSI";
/** Catalog state rows across every database, newest first (allListPartition, dateModified). */
export const CATALOGED_ASSETS_INDEX = "CatalogedAssetsGSI";
/**
 * Catalog state rows of deregistering and deregistered assets (deregisteredListPartition, dateModified). Sparse:
 * only those ASSET rows carry the key, so the reconcile sweep queries them instead of scanning every file row. A row
 * an earlier build left without the key is stamped by the sweep's `backfillDeregistered` request.
 */
export const DEREGISTERED_ASSETS_INDEX = "DeregisteredAssetsGSI";

/** The two DynamoDB tables the add-on owns. */
export interface AssetDataCatalogTables {
    /** Per-asset catalog state: partition `databaseId:assetId`, sort key `recordKey`. */
    assetDataCatalogStateStorageTable: dynamodb.Table;
    /** Query records: partition `queryKey`. */
    assetDataCatalogQueryStorageTable: dynamodb.Table;
}

/**
 * The storage resources the add-on's functions and pipeline receive: the core storage resources plus the
 * add-on's own tables, which live in the add-on stack and so exist only when the add-on is on.
 */
export type CatalogStorageResources = storageResources & {
    dynamo: storageResources["dynamo"] & AssetDataCatalogTables;
};

/** Adds the add-on's tables to the core storage resources. */
export function withCatalogTables(
    storage: storageResources,
    tables: AssetDataCatalogTables
): CatalogStorageResources {
    return { ...storage, dynamo: { ...storage.dynamo, ...tables } };
}

/**
 * Creates the add-on's two tables in `scope` (the add-on stack) and publishes their names under the add-on
 * resource-name keys. Auto-named and RETAIN like every VAMS table, so a disable of the add-on keeps the
 * records and a re-enable creates new tables. No stream, for the reason recorded beside
 * SyncTrackingOutboundStorageTable (the Garnet indexers route stream events by table-name substring). Both carry
 * a TTL on expiresAt; GSI sparseness comes from the records.
 */
export function buildAssetDataCatalogTables(
    scope: Construct,
    config: Config.Config,
    tableKmsKey: kms.IKey | undefined
): AssetDataCatalogTables {
    const tableDefaults = addonDynamoDbTableDefaults(tableKmsKey);

    const assetDataCatalogStateStorageTable = new dynamodb.Table(
        scope,
        "AssetDataCatalogStateStorageTable",
        {
            ...tableDefaults,
            partitionKey: { name: "databaseId:assetId", type: dynamodb.AttributeType.STRING },
            sortKey: { name: "recordKey", type: dynamodb.AttributeType.STRING },
            timeToLiveAttribute: "expiresAt",
        }
    );
    assetDataCatalogStateStorageTable.addGlobalSecondaryIndex({
        indexName: CATALOGED_ASSETS_BY_DATABASE_INDEX,
        partitionKey: { name: "catalogedDatabaseId", type: dynamodb.AttributeType.STRING },
        sortKey: { name: "assetId", type: dynamodb.AttributeType.STRING },
        projectionType: dynamodb.ProjectionType.ALL,
    });
    assetDataCatalogStateStorageTable.addGlobalSecondaryIndex({
        indexName: CATALOGED_ASSETS_INDEX,
        partitionKey: { name: "allListPartition", type: dynamodb.AttributeType.STRING },
        sortKey: { name: "dateModified", type: dynamodb.AttributeType.STRING },
        projectionType: dynamodb.ProjectionType.ALL,
    });
    assetDataCatalogStateStorageTable.addGlobalSecondaryIndex({
        indexName: DEREGISTERED_ASSETS_INDEX,
        partitionKey: { name: "deregisteredListPartition", type: dynamodb.AttributeType.STRING },
        sortKey: { name: "dateModified", type: dynamodb.AttributeType.STRING },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    const assetDataCatalogQueryStorageTable = new dynamodb.Table(
        scope,
        "AssetDataCatalogQueryStorageTable",
        {
            ...tableDefaults,
            partitionKey: { name: "queryKey", type: dynamodb.AttributeType.STRING },
            timeToLiveAttribute: "expiresAt",
        }
    );

    publishAddonResourceName(
        scope,
        config,
        ADDON_RESOURCE_PARAM_KEYS.dynamoTables.assetDataCatalogStateStorage,
        assetDataCatalogStateStorageTable.tableName
    );
    publishAddonResourceName(
        scope,
        config,
        ADDON_RESOURCE_PARAM_KEYS.dynamoTables.assetDataCatalogQueryStorage,
        assetDataCatalogQueryStorageTable.tableName
    );

    return { assetDataCatalogStateStorageTable, assetDataCatalogQueryStorageTable };
}
