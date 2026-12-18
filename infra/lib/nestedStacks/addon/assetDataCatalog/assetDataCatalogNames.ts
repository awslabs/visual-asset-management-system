/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Names the Asset Data Catalog add-on derives from the deployment, and the fixed names inside the Glue
 * database. The Glue database and the Athena workgroup take their names from a hash of the core stack
 * name and the account, so a re-enabled add-on reuses them. Changing the hash input renames both, so
 * the value is frozen once a deployment exists.
 */

import { createHash } from "crypto";
import * as Config from "../../../../config/config";
import { generateUniqueNameHash } from "../../../helper/security";

/** The 12-character hash behind the Glue database and workgroup names. */
export function assetDataCatalogNameHash(config: Config.Config): string {
    return generateUniqueNameHash(
        config.env.coreStackName,
        config.env.account,
        "assetDataCatalog",
        12
    );
}

/** The Glue database name. Glue names allow letters, digits and underscores. */
export function assetDataCatalogGlueDatabaseName(config: Config.Config): string {
    return "vams_data_catalog_" + assetDataCatalogNameHash(config);
}

/** The Athena workgroup name. */
export function assetDataCatalogWorkGroupName(config: Config.Config): string {
    return "vams-data-catalog-" + assetDataCatalogNameHash(config);
}

/** The name of the one table CloudFormation creates in the database. */
export const ASSET_DATA_CATALOG_FILE_INDEX_TABLE = "file_index";

/** The name stem of the partition index of the file index table. */
export const ASSET_DATA_CATALOG_FILE_INDEX_PARTITION_INDEX = "db_asset_idx";

/**
 * The partition index name for a list of partition keys: the stem and the first 8 hex characters of a SHA-256 of
 * the key names in order. A changed key list therefore names a new index, so `CreatePartitionIndex` is not
 * answered with `AlreadyExists` for an index over the old keys.
 */
export function assetDataCatalogPartitionIndexName(keyNames: string[]): string {
    const digest = createHash("sha256").update(keyNames.join("\u0000")).digest("hex").slice(0, 8);
    return `${ASSET_DATA_CATALOG_FILE_INDEX_PARTITION_INDEX}_${digest}`;
}

/** Name of the vended state-machine log group, shared with the catalog pipeline of a later slice. */
export function assetDataCatalogStateMachineLogGroupName(config: Config.Config): string {
    return (
        "/aws/vendedlogs/VAMSStateMachine-AssetDataCatalog" +
        generateUniqueNameHash(
            config.env.coreStackName,
            config.env.account,
            "AssetDataCatalog-StateMachineLogGroup",
            10
        )
    );
}

/** Name of the vended log group of the Fargate extractor's container. */
export function assetDataCatalogExtractLogGroupName(config: Config.Config): string {
    return (
        "/aws/vendedlogs/Pipelines/AssetDataCatalogExtract" +
        generateUniqueNameHash(
            config.env.coreStackName,
            config.env.account,
            "AssetDataCatalogExtractBatchJobLogGroup",
            10
        )
    );
}
