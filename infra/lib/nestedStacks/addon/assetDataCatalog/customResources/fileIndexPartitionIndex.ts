/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as cdk from "aws-cdk-lib";
import * as iam from "aws-cdk-lib/aws-iam";
import * as cr from "aws-cdk-lib/custom-resources";
import * as glue from "aws-cdk-lib/aws-glue";
import { Construct } from "constructs";
import { vamsAwsCustomResource } from "../../../../helper/customResourceRole";
import {
    ASSET_DATA_CATALOG_FILE_INDEX_TABLE,
    assetDataCatalogPartitionIndexName,
} from "../assetDataCatalogNames";
import { FILE_INDEX_PARTITION_KEYS } from "../fileIndexColumns";

export interface FileIndexPartitionIndexProps {
    readonly databaseName: string;
    /** The table the index is created on; the index is created after it exists. */
    readonly table: glue.CfnTable;
}

/**
 * Creates the partition index of `file_index`. `AWS::Glue::Table` has no partition-index property, so the
 * index is created with `glue:CreatePartitionIndex` at deploy time. The call is idempotent (an existing
 * index is ignored) and has no delete step: the index goes with the table. The call runs as the stack's
 * shared custom resource role, which receives the one statement below.
 * The index name carries a hash of the partition key list, so a later change of the key list creates a new index
 * (a table holds at most three) instead of being answered by `AlreadyExistsException` for the old one.
 */
export class FileIndexPartitionIndexConstruct extends Construct {
    constructor(scope: Construct, id: string, props: FileIndexPartitionIndexProps) {
        super(scope, id);
        const stack = cdk.Stack.of(this);
        const keyNames = FILE_INDEX_PARTITION_KEYS.map((key) => key.name);
        const indexName = assetDataCatalogPartitionIndexName(keyNames);

        const call: cr.AwsSdkCall = {
            service: "Glue",
            action: "createPartitionIndex",
            parameters: {
                CatalogId: stack.account,
                DatabaseName: props.databaseName,
                TableName: ASSET_DATA_CATALOG_FILE_INDEX_TABLE,
                PartitionIndex: {
                    IndexName: indexName,
                    Keys: keyNames,
                },
            },
            physicalResourceId: cr.PhysicalResourceId.of(indexName),
            // Deliberate: the create is idempotent, so a redeploy over an existing index is not an error. It also
            // means a table created before the index name carried the key hash keeps its earlier `db_asset_idx`
            // (Glue answers AlreadyExists for the same keys under the new name, and no second index is added).
            // Nothing reads the index name; Glue chooses the index by the partition keys of a query.
            ignoreErrorCodesMatching: "AlreadyExistsException",
        };

        const resource = vamsAwsCustomResource(this, "FileIndexPartitionIndex", {
            onCreate: call,
            onUpdate: call,
            installLatestAwsSdk: false,
            statements: [
                new iam.PolicyStatement({
                    // The Service Authorization Reference lists glue:UpdateTable as the dependent
                    // action of CreatePartitionIndex, on the same catalog, database and table
                    // resources. The call is the only one this role makes: the database and the
                    // table are created by CloudFormation under the deploying identity, and the
                    // resource has no delete step.
                    actions: ["glue:CreatePartitionIndex", "glue:UpdateTable"],
                    resources: [
                        stack.formatArn({ service: "glue", resource: "catalog" }),
                        stack.formatArn({
                            service: "glue",
                            resource: "database",
                            resourceName: props.databaseName,
                        }),
                        stack.formatArn({
                            service: "glue",
                            resource: "table",
                            resourceName: `${props.databaseName}/${ASSET_DATA_CATALOG_FILE_INDEX_TABLE}`,
                        }),
                    ],
                }),
            ],
        });
        resource.node.addDependency(props.table);
    }
}
