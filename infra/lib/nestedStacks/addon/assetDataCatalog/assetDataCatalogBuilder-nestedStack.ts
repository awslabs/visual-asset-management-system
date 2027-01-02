/*
 * Asset Data Catalog add-on nested stack: the data plane (Glue database and file index table, Athena
 * workgroup, query results bucket and the vended log groups) and the compute around it (five backend
 * functions, the catalog launcher, the catalog pipeline, the two subscriber queues, two schedules, nine routes
 * and five alarms).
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
import * as iam from "aws-cdk-lib/aws-iam";
import * as kms from "aws-cdk-lib/aws-kms";
import * as lambda from "aws-cdk-lib/aws-lambda";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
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
import { catalogBacklogAlarms } from "./assetDataCatalogBacklogAlarms";
import {
    SELF_WRITER_PRINCIPALS_ENV,
    selfWriterPrincipals,
} from "./assetDataCatalogSelfWriteFilter";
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
import { AssetDataCatalogConstruct } from "./catalogPipeline/assetDataCatalog-construct";
import { CatalogLauncherConstruct } from "./constructs/catalogLauncher-construct";
import {
    addCatalogSqsEventSource,
    capConcurrencyWithReservation,
    AssetDataCatalogFunctionProps,
    buildAssetDataCatalogAssetSyncFunction,
    buildAssetDataCatalogFileSyncFunction,
    buildAssetDataCatalogPruneFunction,
    buildAssetDataCatalogReconcileSweepFunction,
    buildAssetDataCatalogServiceFunction,
    buildDataCatalogQueryServiceFunction,
    grantAssetDataCatalogFunctions,
    grantCatalogQueueConsume,
    grantPruneInvoke,
} from "./lambdaBuilder/assetDataCatalogFunctions";
import { FileIndexPartitionIndexConstruct } from "./customResources/fileIndexPartitionIndex";
import { ROS2_JOB_ROUTE_SUFFIXES, buildRos2JobFunction } from "./lambdaBuilder/ros2JobFunctions";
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
     * Whether the two subscriber mappings (file and asset events) read their queues. Defaults to
     * `SUBSCRIBER_MAPPINGS_ENABLED` (`true`): with the mappings off, a default deploy catalogs nothing, because
     * an asset given the capability stays `notEnabled`. Pass `false` to create the mappings disabled. The
     * launcher mapping is always enabled.
     */
    subscribersEnabled?: boolean;
}

/** The default of `subscribersEnabled`: the subscriber mappings read their queues. */
export const SUBSCRIBER_MAPPINGS_ENABLED = true;

/** The most concurrent asset sync invocations the queue's mapping starts. */
export const ASSET_SYNC_MAX_CONCURRENCY = 5;

/**
 * A schedule rule's name: unique per deployment (the construct path starts at the top-level stack) and
 * within EventBridge's 64-character limit, with a hash suffix. Fixed rather than generated by
 * CloudFormation so its ARN is known without a reference to the rule.
 */
export function assetDataCatalogRuleName(rule: Construct): string {
    return cdk.Names.uniqueResourceName(rule, {
        maxLength: 64,
        separator: "-",
        allowedSpecialCharacters: "-",
    });
}

/**
 * The `file_index` table's own Location: an empty prefix of the results bucket that nothing writes to. Glue needs a
 * table Location before it adds a partition; every asset's partition names its own folder in the asset's bucket.
 */
export const FILE_INDEX_TABLE_LOCATION_PREFIX = "file_index/";

const PARQUET_INPUT_FORMAT = "org.apache.hadoop.hive.ql.io.parquet.MapredParquetInputFormat";
const PARQUET_OUTPUT_FORMAT = "org.apache.hadoop.hive.ql.io.parquet.MapredParquetOutputFormat";
const PARQUET_SERDE = "org.apache.hadoop.hive.ql.io.parquet.serde.ParquetHiveSerDe";

export class AssetDataCatalogBuilderNestedStack extends NestedStack {
    public readonly glueDatabaseName: string;
    public readonly workGroupName: string;
    public readonly fileIndexTable: glue.CfnTable;
    public readonly resultsBucket: s3.Bucket;
    /** The add-on's own DynamoDB tables (catalog state, query records). */
    public readonly kmsKey?: kms.IKey;
    public readonly stateMachineLogGroup: logs.LogGroup;
    public readonly fargateExtractLogGroup?: logs.LogGroup;
    /** The catalog system pipeline (state machine, functions, registration). */
    public catalogPipeline!: AssetDataCatalogConstruct;
    /** The ROS 2 job launcher, while a ROS 2 compute sub-switch is on. */
    public ros2JobFunction?: lambda.Function;
    /** The query function: the backend of the addon.assetDataCatalog.query job kind and the results routes. */
    public queryFunction!: lambda.Function;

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

        // The state and query tables are core storage resources (infra/CLAUDE.md "Add-on state tables in core").

        // Glue database. databaseInput.name only: databaseName is not portable across partitions.
        this.glueDatabaseName = assetDataCatalogGlueDatabaseName(config);
        const database = new glue.CfnDatabase(this, "AssetDataCatalogGlueDatabase", {
            catalogId: cdk.Aws.ACCOUNT_ID,
            databaseInput: {
                name: this.glueDatabaseName,
                description: "VAMS asset data catalog",
            },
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

        // file_index: one explicit partition per catalogued asset, registered at runtime; each partition
        // carries its own Location. The table itself must have a Location too: Glue refuses to add a
        // partition to a table without one ("Cannot add partition to a table without location"). It names an empty prefix of the add-on's own results bucket that nothing writes to
        // (Athena writes under `athena/`), so a query that matches no partition reads nothing.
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
                    location: `s3://${this.resultsBucket.bucketName}/${FILE_INDEX_TABLE_LOCATION_PREFIX}`,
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

        // Vended log groups the catalog pipeline writes to. Named, so a copy left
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
        // File sync: three deliveries, spaced by the 960 s visibility timeout, before a batch moves to its DLQ.
        // Asset sync: five, because reserved concurrency alone caps it in GovCloud and EU Sovereign and each
        // throttled delivery counts as a receive.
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
            deadLetterQueue: { queue: assetSyncDlq, maxReceiveCount: 5 },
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
            ASSET_DATA_CATALOG_STATE_STORAGE_TABLE_NAME:
                storage.dynamo.assetDataCatalogStateStorageTable.tableName,
            ASSET_DATA_CATALOG_QUERY_STORAGE_TABLE_NAME:
                storage.dynamo.assetDataCatalogQueryStorageTable.tableName,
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
        this.queryFunction = queryService;
        // A job's launch, status and cancel take the owner from the job's own row: read access to the jobs table
        // (GetItem on the table's ARN alone, no index, no key statement: decryption rides the function's existing shared-key
        // grant) and its name.
        const jobsTable = storage.dynamo.jobsStorageTable;
        if (!jobsTable) {
            throw new Error(
                "The Asset Data Catalog query function needs the jobs table of the second storage stack."
            );
        }
        queryService.addEnvironment("JOBS_STORAGE_TABLE_NAME", jobsTable.tableName);
        queryService.addToRolePolicy(
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: ["dynamodb:GetItem"],
                resources: [jobsTable.tableArn],
            })
        );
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
                // When the subscriber mappings are off (`subscribersEnabled: false`) nothing reads the asset sync
                // queue, so the sweep sends no reconcile body (a body would wait in the queue and be sent again).
                ASSET_DATA_CATALOG_SUBSCRIBERS_ENABLED:
                    props.subscribersEnabled ?? SUBSCRIBER_MAPPINGS_ENABLED ? "true" : "false",
            },
        });

        // The catalog system pipeline: built here, after the log groups and the asset sync queue exist.
        this.catalogPipeline = new AssetDataCatalogConstruct(this, "AssetDataCatalogPipeline", {
            config,
            storageResources: storage,
            lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
            vpc: props.vpc,
            isolatedSubnets: props.isolatedSubnets,
            vpceSecurityGroup: props.vpceSecurityGroup,
            kmsKey: this.kmsKey,
            importGlobalPipelineWorkflowV2FunctionName:
                props.importGlobalPipelineWorkflowV2FunctionName,
            glueDatabaseName: this.glueDatabaseName,
            assetSyncQueue,
            stateMachineLogGroup: this.stateMachineLogGroup,
            fargateExtractLogGroup: this.fargateExtractLogGroup,
        });

        // The prune function: built after the pipeline so it runs the pipeline's image. File sync, asset
        // sync and the sweep read its name and may invoke it.
        const prune = buildAssetDataCatalogPruneFunction(this, config, {
            storageResources: storage,
            vpc: props.vpc,
            isolatedSubnets: props.isolatedSubnets,
            kmsKey: this.kmsKey,
            glueDatabaseName: this.glueDatabaseName,
            assetSyncQueue,
            imageCode: this.catalogPipeline.imageCode,
        });
        if (this.catalogPipeline.imageBuild) {
            prune.node.addDependency(this.catalogPipeline.imageBuild);
        }
        for (const caller of [fileSync, assetSync, sweep]) {
            grantPruneInvoke(caller, prune);
        }
        // The file subscriber skips the catalog's own object creations before any read.
        fileSync.addEnvironment(
            SELF_WRITER_PRINCIPALS_ENV,
            selfWriterPrincipals([...this.catalogPipeline.writerFunctions, prune], config)
        );

        grantAssetDataCatalogFunctions(this, {
            config,
            storageResources: storage,
            glueDatabaseName: this.glueDatabaseName,
            workGroupName: this.workGroupName,
            resultsBucket: this.resultsBucket,
            launcherQueue: launcher.queue,
            assetSyncQueue,
            executionAbortFunctionName: props.executionAbortFunctionName,
            executionDetailsFunctionName: props.executionDetailsFunctionName,
            functions: {
                assetDataCatalogService: service,
                dataCatalogQueryService: queryService,
                assetDataCatalogFileSync: fileSync,
                assetDataCatalogAssetSync: assetSync,
                assetDataCatalogReconcileSweep: sweep,
            },
        });

        // One mapping per subscriber queue. GovCloud and EU Sovereign Lambda reject `Tags` on a mapping, so
        // the restricted branch builds the L1 and deletes the property CDK's tag propagation would set.
        const subscribersEnabled = props.subscribersEnabled ?? SUBSCRIBER_MAPPINGS_ENABLED;
        const consume = (
            idPrefix: string,
            queue: sqs.Queue,
            fn: lambda.Function,
            maxConcurrency?: number
        ) => {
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
                grantCatalogQueueConsume(fn, queue);
                if (maxConcurrency !== undefined) {
                    capConcurrencyWithReservation(fn, maxConcurrency);
                }
            } else {
                addCatalogSqsEventSource(fn, queue, {
                    ...settings,
                    ...(maxConcurrency === undefined ? {} : { maxConcurrency }),
                });
            }
        };
        consume("AssetDataCatalogFileSync", fileSyncQueue, fileSync);
        // Asset sync is the consumer of the sweep's reconcile bodies, which arrive in thousands when the add-on is
        // switched on over existing assets. Each one calls Glue, S3 and DynamoDB, so the mapping caps the
        // concurrent invocations (the minimum a mapping accepts is 2). In GovCloud and EU Sovereign
        // Lambda's `ScalingConfig` on an SQS mapping is unconfirmed (the add-on is off there by default and the
        // stack must still deploy), so the launcher and asset-sync mappings carry none there and the same number
        // is the function's reserved concurrency instead.
        consume("AssetDataCatalogAssetSync", assetSyncQueue, assetSync, ASSET_SYNC_MAX_CONCURRENCY);

        // Schedules. The sweep and the query reaper are handlers; neither runs a pipeline.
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
        // first scheduled invocation after creation is lost. The permission CDK adds names the rule by a
        // reference to it, which would make "the rule depends on the permission" a cycle. So the rule gets
        // a fixed name and the permission names it by the ARN built from that name (the pattern of
        // buildWorkflowStatusChangeRule), and then the rule can depend on the permission.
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
            const cfnRule = rule.node.defaultChild as events.CfnRule;
            cfnRule.name = assetDataCatalogRuleName(rule);
            permissions[0].sourceArn = cdk.Stack.of(this).formatArn({
                service: "events",
                resource: "rule",
                resourceName: cfnRule.name,
            });
            cfnRule.addDependency(permissions[0]);
        };
        afterInvokePermission(sweepRule);
        afterInvokePermission(reaperRule);

        // Routes (six catalog routes, six route-methods). A query starts on the two query routes, which the core jobs
        // service serves as the query kind's create routes (infra/common/addonJobKinds.ts createRoutes).
        const base_ = "/addon/data-catalog";
        const asset = `${base_}/database/{databaseId}/assets/{assetId}`;
        const routes: [lambda.Function, string, apigwv2.HttpMethod][] = [
            [service, `${asset}/status`, apigwv2.HttpMethod.GET],
            [service, `${asset}/schema`, apigwv2.HttpMethod.GET],
            [service, `${asset}/reprocess`, apigwv2.HttpMethod.POST],
            [service, `${base_}/database/{databaseId}/schema`, apigwv2.HttpMethod.GET],
            [queryService, `${base_}/queries/{queryId}/results`, apigwv2.HttpMethod.GET],
            [queryService, `${base_}/queries/{queryId}/resolve`, apigwv2.HttpMethod.POST],
        ];
        // The ROS 2 job function: it and its two add-on routes (outputs, promote) exist only while a ROS 2 compute
        // sub-switch is on (the pipeline then builds the ROS 2 job definition). The core jobs service invokes it for
        // the three ROS 2 job kinds; the add-on lane grants that invoke (infra/common/addonJobKinds.ts).
        if (this.catalogPipeline.ros2Job) {
            this.ros2JobFunction = buildRos2JobFunction(this, {
                ...base,
                environment: {
                    ASSET_DATA_CATALOG_STATE_STORAGE_TABLE_NAME:
                        storage.dynamo.assetDataCatalogStateStorageTable.tableName,
                },
                ros2Job: this.catalogPipeline.ros2Job,
            });
            for (const [suffix, method] of ROS2_JOB_ROUTE_SUFFIXES) {
                routes.push([
                    this.ros2JobFunction,
                    `${asset}${suffix}`,
                    method as apigwv2.HttpMethod,
                ]);
            }
        }
        for (const [fn, routePath, method] of routes) {
            attachFunctionToApi(this, fn, { routePath, method, registry: props.registry });
        }

        // Alarms: eight, with no action (the three launch backlog and lag alarms are in assetDataCatalogBacklogAlarms.ts).
        // VAMS has no notification topic; operators attach their own.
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
        catalogBacklogAlarms(this, config, launcher.queue, this.catalogPipeline?.commitFunction);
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
