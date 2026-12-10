/*
 * Asset Data Catalog add-on nested stack: the data plane (Glue database and file index table, Athena
 * workgroup, query results bucket and the vended log groups).
 *
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as cdk from "aws-cdk-lib";
import { NestedStack, RemovalPolicy } from "aws-cdk-lib";
import * as athena from "aws-cdk-lib/aws-athena";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as glue from "aws-cdk-lib/aws-glue";
import * as kms from "aws-cdk-lib/aws-kms";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import * as logs from "aws-cdk-lib/aws-logs";
import * as s3 from "aws-cdk-lib/aws-s3";
import { Construct } from "constructs";
import { ADDON_RESOURCE_PARAM_KEYS } from "../../../../common/addonResourceParamKeys";
import * as Config from "../../../../config/config";
import { requireTLSAndAdditionalPolicyAddToResourcePolicy } from "../../../helper/security";
import { RouteRegistry } from "../../apiLambda/apiRouteRegistry";
import { storageResources } from "../../storage/storageBuilder-nestedStack";
import { publishAddonResourceName } from "../addonStackHelpers";
import {
    ASSET_DATA_CATALOG_FILE_INDEX_TABLE,
    assetDataCatalogExtractLogGroupName,
    assetDataCatalogGlueDatabaseName,
    assetDataCatalogStateMachineLogGroupName,
    assetDataCatalogWorkGroupName,
} from "./assetDataCatalogNames";
import { FileIndexPartitionIndexConstruct } from "./customResources/fileIndexPartitionIndex";
import { FILE_INDEX_COLUMNS, FILE_INDEX_PARTITION_KEYS } from "./fileIndexColumns";

export interface AssetDataCatalogBuilderNestedStackProps extends cdk.StackProps {
    config: Config.Config;
    storageResources: storageResources;
    vpc: ec2.IVpc;
    vpceSecurityGroup?: ec2.ISecurityGroup;
    isolatedSubnets: ec2.ISubnet[];
    lambdaCommonBaseLayer: LayerVersion;
    registry: RouteRegistry;
    // Names of the ApiBuilder2 functions the add-on invokes (strings only, so nothing but a name
    // crosses the stack boundary).
    executeWorkflowV2FunctionName: string;
    importGlobalPipelineWorkflowV2FunctionName: string;
    executionAbortFunctionName: string;
    executionDetailsFunctionName: string;
}

const PARQUET_INPUT_FORMAT = "org.apache.hadoop.hive.ql.io.parquet.MapredParquetInputFormat";
const PARQUET_OUTPUT_FORMAT = "org.apache.hadoop.hive.ql.io.parquet.MapredParquetOutputFormat";
const PARQUET_SERDE = "org.apache.hadoop.hive.ql.io.parquet.serde.ParquetHiveSerDe";

export class AssetDataCatalogBuilderNestedStack extends NestedStack {
    public readonly glueDatabaseName: string;
    public readonly workGroupName: string;
    public readonly fileIndexTable: glue.CfnTable;
    public readonly resultsBucket: s3.Bucket;
    public readonly kmsKey?: kms.IKey;
    public readonly stateMachineLogGroup: logs.LogGroup;
    public readonly fargateExtractLogGroup?: logs.LogGroup;

    constructor(parent: Construct, name: string, props: AssetDataCatalogBuilderNestedStackProps) {
        super(parent, name);

        const config = props.config;
        const catalogConfig = config.app.addons.useAssetDataCatalog;

        // The shared key, imported by ARN: a grant on an imported key writes no statement into the
        // storage stack's key policy, so the storage stack gains no reference to this stack.
        const sharedKmsKey = props.storageResources.encryption.kmsKey;
        this.kmsKey =
            config.app.useKmsCmkEncryption.enabled && sharedKmsKey
                ? kms.Key.fromKeyArn(this, "AssetDataCatalogKmsKeyRef", sharedKmsKey.keyArn)
                : undefined;

        // Glue database. databaseInput.name only: databaseName is not portable across partitions.
        this.glueDatabaseName = assetDataCatalogGlueDatabaseName(config);
        const database = new glue.CfnDatabase(this, "AssetDataCatalogGlueDatabase", {
            catalogId: cdk.Aws.ACCOUNT_ID,
            databaseInput: {
                name: this.glueDatabaseName,
                description: "VAMS asset data catalog",
            },
        });

        // file_index: one explicit partition per catalogued asset, registered at runtime. No table
        // location: each partition carries its own.
        this.fileIndexTable = new glue.CfnTable(this, "AssetDataCatalogFileIndexTable", {
            catalogId: cdk.Aws.ACCOUNT_ID,
            databaseName: this.glueDatabaseName,
            tableInput: {
                name: ASSET_DATA_CATALOG_FILE_INDEX_TABLE,
                tableType: "EXTERNAL_TABLE",
                parameters: {
                    "partition_filtering.enabled": "true",
                    classification: "parquet",
                },
                partitionKeys: FILE_INDEX_PARTITION_KEYS.map((key) => ({
                    name: key.name,
                    type: key.type,
                })),
                storageDescriptor: {
                    columns: FILE_INDEX_COLUMNS.map((column) => ({
                        name: column.name,
                        type: column.type,
                    })),
                    inputFormat: PARQUET_INPUT_FORMAT,
                    outputFormat: PARQUET_OUTPUT_FORMAT,
                    serdeInfo: { serializationLibrary: PARQUET_SERDE },
                },
            },
        });
        this.fileIndexTable.addDependency(database);

        new FileIndexPartitionIndexConstruct(this, "FileIndexPartitionIndexConstruct", {
            databaseName: this.glueDatabaseName,
            table: this.fileIndexTable,
        });

        // Query results bucket. RETAIN and auto-named: each disable of the add-on leaves one bucket.
        this.resultsBucket = new s3.Bucket(this, "AssetDataCatalogQueryResultsBucket", {
            encryption: this.kmsKey ? s3.BucketEncryption.KMS : s3.BucketEncryption.S3_MANAGED,
            encryptionKey: this.kmsKey,
            bucketKeyEnabled: this.kmsKey ? true : undefined,
            enforceSSL: true,
            blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
            serverAccessLogsBucket: props.storageResources.s3.accessLogsBucket,
            serverAccessLogsPrefix: "asset-data-catalog-results/",
            lifecycleRules: [
                {
                    enabled: true,
                    expiration: cdk.Duration.days(catalogConfig.query.resultsRetentionDays),
                    abortIncompleteMultipartUploadAfter: cdk.Duration.days(1),
                },
            ],
            removalPolicy: RemovalPolicy.RETAIN,
        });
        requireTLSAndAdditionalPolicyAddToResourcePolicy(this.resultsBucket, config);
        // The bucket is retained when the add-on is disabled, so its policy (the TLS-only deny) is
        // retained with it; otherwise the retained bucket would lose the deny with the stack.
        this.resultsBucket.policy?.applyRemovalPolicy(RemovalPolicy.RETAIN);

        publishAddonResourceName(
            this,
            config,
            ADDON_RESOURCE_PARAM_KEYS.s3Buckets.assetDataCatalogQueryResults,
            this.resultsBucket.bucketName
        );

        // Athena workgroup.
        this.workGroupName = assetDataCatalogWorkGroupName(config);
        new athena.CfnWorkGroup(this, "AssetDataCatalogWorkGroup", {
            name: this.workGroupName,
            state: "ENABLED",
            recursiveDeleteOption: true,
            workGroupConfiguration: {
                engineVersion: { selectedEngineVersion: "Athena engine version 3" },
                enforceWorkGroupConfiguration: true,
                publishCloudWatchMetricsEnabled: true,
                bytesScannedCutoffPerQuery: catalogConfig.query.bytesScannedCutoffPerQuery,
                resultConfiguration: {
                    outputLocation: `s3://${this.resultsBucket.bucketName}/athena/`,
                    expectedBucketOwner: cdk.Aws.ACCOUNT_ID,
                    encryptionConfiguration: this.kmsKey
                        ? { encryptionOption: "SSE_KMS", kmsKey: this.kmsKey.keyArn }
                        : { encryptionOption: "SSE_S3" },
                },
            },
        });

        // Vended log groups the catalog pipeline of a later slice writes to. Named, so a copy left
        // behind by a failed stack deletion blocks re-creation (the add-on's uninstall page says how
        // to remove it).
        this.stateMachineLogGroup = new logs.LogGroup(
            this,
            "AssetDataCatalogStateMachineLogGroup",
            {
                logGroupName: assetDataCatalogStateMachineLogGroupName(config),
                encryptionKey: this.kmsKey,
                retention: logs.RetentionDays.ONE_YEAR,
                removalPolicy: RemovalPolicy.DESTROY,
            }
        );

        if (catalogConfig.catalog.useFargateExtractor) {
            this.fargateExtractLogGroup = new logs.LogGroup(
                this,
                "AssetDataCatalogExtractBatchJobLogGroup",
                {
                    logGroupName: assetDataCatalogExtractLogGroupName(config),
                    encryptionKey: this.kmsKey,
                    retention: logs.RetentionDays.ONE_YEAR,
                    removalPolicy: RemovalPolicy.DESTROY,
                }
            );
        }
    }
}
