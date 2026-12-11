/*
 * Asset Data Catalog add-on nested stack: the data plane (Glue database and file index table, Athena
 * workgroup, query results bucket and the vended log groups) and the compute around it (five backend
 * functions, the catalog launcher, the two subscriber queues, two schedules, nine routes and five alarms).
 *
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as cdk from "aws-cdk-lib";
import { NestedStack, RemovalPolicy } from "aws-cdk-lib";
import * as apigwv2 from "aws-cdk-lib/aws-apigatewayv2";
import * as athena from "aws-cdk-lib/aws-athena";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as events from "aws-cdk-lib/aws-events";
import * as targets from "aws-cdk-lib/aws-events-targets";
import * as glue from "aws-cdk-lib/aws-glue";
import * as kms from "aws-cdk-lib/aws-kms";
import * as lambda from "aws-cdk-lib/aws-lambda";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import * as eventsources from "aws-cdk-lib/aws-lambda-event-sources";
import * as logs from "aws-cdk-lib/aws-logs";
import * as s3 from "aws-cdk-lib/aws-s3";
import * as subscriptions from "aws-cdk-lib/aws-sns-subscriptions";
import * as sqs from "aws-cdk-lib/aws-sqs";
import { NagSuppressions } from "cdk-nag";
import { Construct } from "constructs";
import { ADDON_RESOURCE_PARAM_KEYS } from "../../../../common/addonResourceParamKeys";
import * as Config from "../../../../config/config";
import {
    SYSTEM_ASSET_DATA_CATALOG_CATALOG_PIPELINE_ID,
    SYSTEM_ASSET_DATA_CATALOG_CATALOG_TEMPLATE_ID,
    SYSTEM_ASSET_DATA_CATALOG_CATALOG_WORKFLOW_ID,
    SYSTEM_WORKFLOW_DATABASE_ID,
} from "../../../../common/addonSystemPipelines";
import { functionMetricAlarm, queueBacklogAlarm } from "../../../helper/operationalAlarms";
import { requireTLSAndAdditionalPolicyAddToResourcePolicy } from "../../../helper/security";
import { RouteRegistry, attachFunctionToApi } from "../../apiLambda/apiRouteRegistry";
import { storageResources } from "../../storage/storageBuilder-nestedStack";
import { publishAddonResourceName } from "../addonStackHelpers";
import {
    ASSET_DATA_CATALOG_FILE_INDEX_TABLE,
    assetDataCatalogExtractLogGroupName,
    assetDataCatalogGlueDatabaseName,
    assetDataCatalogStateMachineLogGroupName,
    assetDataCatalogWorkGroupName,
} from "./assetDataCatalogNames";
import { CatalogLauncherConstruct } from "./constructs/catalogLauncher-construct";
import {
    AssetDataCatalogFunctionProps,
    buildAssetDataCatalogAssetSyncFunction,
    buildAssetDataCatalogFileSyncFunction,
    buildAssetDataCatalogReconcileSweepFunction,
    buildAssetDataCatalogServiceFunction,
    buildDataCatalogQueryServiceFunction,
} from "./lambdaBuilder/assetDataCatalogFunctions";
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
    /**
     * Whether the two subscriber mappings (file and asset events) read their queues. The functions are
     * handler shells until the subscriber slice lands, and a shell reports every record as failed, so the
     * default stack would dead-letter every event and keep the subscriber DLQ alarms raised. The later
     * slice that replaces the shells passes `true` (or flips `SUBSCRIBER_MAPPINGS_ENABLED`). The launcher
     * mapping is always enabled.
     */
    subscribersEnabled?: boolean;
}

/** The default of `subscribersEnabled`: off while the subscriber functions are shells. */
export const SUBSCRIBER_MAPPINGS_ENABLED = false;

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

        this.buildCompute(props);
    }

    /**
     * The functions, queues, launcher, schedules, routes and alarms. Every resource here is inert at
     * idle: no provisioned concurrency, no always-on compute, schedules that invoke a shell.
     */
    private buildCompute(props: AssetDataCatalogBuilderNestedStackProps) {
        const config = props.config;
        const catalogConfig = config.app.addons.useAssetDataCatalog;
        const storage = props.storageResources;
        const inVpc = config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas;
        const vpc = inVpc ? props.vpc : undefined;
        const subnets = inVpc ? props.isolatedSubnets : undefined;

        const encryption = {
            encryption: storage.encryption.kmsKey
                ? sqs.QueueEncryption.KMS
                : sqs.QueueEncryption.SQS_MANAGED,
            encryptionMasterKey: storage.encryption.kmsKey,
            enforceSSL: true,
        };

        // Queues are auto-named: a retained orphan from a failed teardown never collides with a redeploy.
        // Three deliveries, spaced by the 960 s visibility timeout, before a batch moves to its DLQ.
        const fileSyncDlq = new sqs.Queue(this, "AssetDataCatalogFileSyncDLQ", {
            retentionPeriod: cdk.Duration.days(14),
            ...encryption,
        });
        const fileSyncQueue = new sqs.Queue(this, "AssetDataCatalogFileSyncQueue", {
            visibilityTimeout: cdk.Duration.seconds(960),
            ...encryption,
            deadLetterQueue: { queue: fileSyncDlq, maxReceiveCount: 3 },
        });
        const assetSyncDlq = new sqs.Queue(this, "AssetDataCatalogAssetSyncDLQ", {
            retentionPeriod: cdk.Duration.days(14),
            ...encryption,
        });
        const assetSyncQueue = new sqs.Queue(this, "AssetDataCatalogAssetSyncQueue", {
            visibilityTimeout: cdk.Duration.seconds(960),
            ...encryption,
            deadLetterQueue: { queue: assetSyncDlq, maxReceiveCount: 3 },
        });
        NagSuppressions.addResourceSuppressions(
            [fileSyncDlq, assetSyncDlq],
            [
                {
                    id: "AwsSolutions-SQS3",
                    reason: "This queue is the dead-letter queue of an Asset Data Catalog subscriber queue: the terminal destination for messages the consumer could not process, so a redrive policy of its own would only defer the same failure to a further queue.",
                },
            ],
            true
        );
        storage.sns.fileIndexerSnsTopic.addSubscription(
            new subscriptions.SqsSubscription(fileSyncQueue)
        );
        storage.sns.assetIndexerSnsTopic.addSubscription(
            new subscriptions.SqsSubscription(assetSyncQueue)
        );

        // The launcher: its queue, DLQ, function, mapping and grants.
        const launcher = new CatalogLauncherConstruct(this, "AssetDataCatalogLauncher", {
            config,
            storageResources: storage,
            lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
            vpc,
            subnets,
            executeWorkflowV2FunctionName: props.executeWorkflowV2FunctionName,
            workflowDatabaseId: SYSTEM_WORKFLOW_DATABASE_ID,
            workflowId: SYSTEM_ASSET_DATA_CATALOG_CATALOG_WORKFLOW_ID,
            pipelineId: SYSTEM_ASSET_DATA_CATALOG_CATALOG_PIPELINE_ID,
            templateId: SYSTEM_ASSET_DATA_CATALOG_CATALOG_TEMPLATE_ID,
            maxConcurrency: catalogConfig.launcher.maxConcurrency,
            conflictPolicy: { fileVersion: "drop", wholeAsset: "defer" },
            requiredAssetCapabilities: ["dataCatalogued"],
        });

        const base: Omit<AssetDataCatalogFunctionProps, "environment"> = {
            config,
            storageResources: storage,
            lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
            vpc,
            subnets,
        };
        const commonEnvironment = {
            ASSET_DATA_CATALOG_GLUE_DATABASE: this.glueDatabaseName,
            ASSET_DATA_CATALOG_WORKGROUP: this.workGroupName,
            ASSET_DATA_CATALOG_LAUNCHER_QUEUE_URL: launcher.queue.queueUrl,
            ASSET_DATA_CATALOG_ASSET_SYNC_QUEUE_URL: assetSyncQueue.queueUrl,
        };
        const service = buildAssetDataCatalogServiceFunction(this, {
            ...base,
            environment: commonEnvironment,
        });
        const queryService = buildDataCatalogQueryServiceFunction(this, {
            ...base,
            environment: commonEnvironment,
        });
        const fileSync = buildAssetDataCatalogFileSyncFunction(this, {
            ...base,
            environment: commonEnvironment,
        });
        const assetSync = buildAssetDataCatalogAssetSyncFunction(this, {
            ...base,
            environment: {
                ...commonEnvironment,
                EXECUTION_ABORT_FUNCTION_NAME: props.executionAbortFunctionName,
            },
        });
        const sweep = buildAssetDataCatalogReconcileSweepFunction(this, {
            ...base,
            environment: {
                ...commonEnvironment,
                EXECUTION_DETAILS_FUNCTION_NAME: props.executionDetailsFunctionName,
            },
        });

        // One mapping per subscriber queue. GovCloud and EU Sovereign Lambda reject `Tags` on a mapping, so
        // the restricted branch builds the L1 and deletes the property CDK's tag propagation would set.
        const subscribersEnabled = props.subscribersEnabled ?? SUBSCRIBER_MAPPINGS_ENABLED;
        const consume = (idPrefix: string, queue: sqs.Queue, fn: lambda.Function) => {
            const settings = {
                enabled: subscribersEnabled,
                batchSize: 10,
                maxBatchingWindow: cdk.Duration.seconds(3),
                reportBatchItemFailures: true,
            };
            if (config.app.govCloud.enabled) {
                const esm = new lambda.EventSourceMapping(this, `${idPrefix}SqsEventSource`, {
                    eventSourceArn: queue.queueArn,
                    target: fn,
                    ...settings,
                });
                (esm.node.defaultChild as lambda.CfnEventSourceMapping).addPropertyDeletionOverride(
                    "Tags"
                );
                queue.grantConsumeMessages(fn);
            } else {
                fn.addEventSource(new eventsources.SqsEventSource(queue, settings));
            }
        };
        consume("AssetDataCatalogFileSync", fileSyncQueue, fileSync);
        consume("AssetDataCatalogAssetSync", assetSyncQueue, assetSync);

        // Schedules. Both invoke a shell until the handlers ship; neither runs a pipeline.
        const sweepRule = new events.Rule(this, "AssetDataCatalogReconcileSweepSchedule", {
            schedule: events.Schedule.rate(
                cdk.Duration.hours(catalogConfig.catalog.reconcileSweepIntervalHours)
            ),
            targets: [
                new targets.LambdaFunction(sweep, {
                    event: events.RuleTargetInput.fromObject({ operation: "both" }),
                }),
            ],
        });
        const reaperRule = new events.Rule(this, "AssetDataCatalogQueryReaperSchedule", {
            schedule: events.Schedule.rate(cdk.Duration.minutes(5)),
            targets: [
                new targets.LambdaFunction(queryService, {
                    event: events.RuleTargetInput.fromObject({ operation: "reapQueries" }),
                }),
            ],
        });

        // A rule can fire as soon as it exists, so its target's invoke permission must exist first, or the
        // first scheduled invocation after creation is lost.
        const afterInvokePermission = (rule: events.Rule) => {
            // The target adds its permission under the rule, so the rule's own subtree holds it.
            const permissions = rule.node
                .findAll()
                .filter(
                    (child) =>
                        child instanceof lambda.CfnPermission &&
                        child.principal === "events.amazonaws.com"
                ) as lambda.CfnPermission[];
            if (permissions.length !== 1) {
                throw new Error(`${rule.node.id}: expected one invoke permission under the rule`);
            }
            (rule.node.defaultChild as events.CfnRule).addDependency(permissions[0]);
        };
        afterInvokePermission(sweepRule);
        afterInvokePermission(reaperRule);

        // Routes (A1 to A9, ten route-methods).
        const base_ = "/addon/data-catalog";
        const asset = `${base_}/database/{databaseId}/assets/{assetId}`;
        const routes: [lambda.Function, string, apigwv2.HttpMethod][] = [
            [service, `${asset}/status`, apigwv2.HttpMethod.GET],
            [service, `${asset}/schema`, apigwv2.HttpMethod.GET],
            [service, `${asset}/reprocess`, apigwv2.HttpMethod.POST],
            [queryService, `${asset}/queries`, apigwv2.HttpMethod.POST],
            [service, `${base_}/database/{databaseId}/schema`, apigwv2.HttpMethod.GET],
            [queryService, `${base_}/database/{databaseId}/queries`, apigwv2.HttpMethod.POST],
            [queryService, `${base_}/queries/{queryId}`, apigwv2.HttpMethod.GET],
            [queryService, `${base_}/queries/{queryId}`, apigwv2.HttpMethod.DELETE],
            [queryService, `${base_}/queries/{queryId}/results`, apigwv2.HttpMethod.GET],
            [queryService, `${base_}/queries/{queryId}/resolve`, apigwv2.HttpMethod.POST],
        ];
        for (const [fn, routePath, method] of routes) {
            attachFunctionToApi(this, fn, { routePath, method, registry: props.registry });
        }

        // Alarms: five, with no action. VAMS has no notification topic; operators attach their own.
        const next =
            "Inspect the function's CloudWatch Logs; redrive the DLQ after the cause is fixed.";
        queueBacklogAlarm(this, {
            config,
            id: "AssetDataCatalogLauncherDLQAlarm",
            nameSuffix: "assetDataCatalogLauncherDLQ",
            description:
                'Redrive: run assetDataCatalogReconcileSweep with {"operation": "enqueue"}, then purge the queue.',
            queue: launcher.dlq,
        });
        queueBacklogAlarm(this, {
            config,
            id: "AssetDataCatalogFileSyncDLQAlarm",
            nameSuffix: "assetDataCatalogFileSyncDLQ",
            description: next,
            queue: fileSyncDlq,
        });
        queueBacklogAlarm(this, {
            config,
            id: "AssetDataCatalogAssetSyncDLQAlarm",
            nameSuffix: "assetDataCatalogAssetSyncDLQ",
            description: next,
            queue: assetSyncDlq,
        });
        functionMetricAlarm(this, {
            config,
            id: "AssetDataCatalogAssetSyncRecursionDroppedAlarm",
            nameSuffix: "assetDataCatalogAssetSyncRecursionDropped",
            description: next,
            fn: assetSync,
            metricName: "RecursiveInvocationsDropped",
        });
        functionMetricAlarm(this, {
            config,
            id: "AssetDataCatalogReconcileSweepErrorsAlarm",
            nameSuffix: "assetDataCatalogReconcileSweepErrors",
            description: next,
            fn: sweep,
            metricName: "Errors",
        });
    }
}
