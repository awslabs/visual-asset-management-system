/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as s3 from "aws-cdk-lib/aws-s3";
import * as dynamodb from "aws-cdk-lib/aws-dynamodb";
import * as s3deployment from "aws-cdk-lib/aws-s3-deployment";
import * as sns from "aws-cdk-lib/aws-sns";
import * as kms from "aws-cdk-lib/aws-kms";
import * as secretsmanager from "aws-cdk-lib/aws-secretsmanager";
import * as iam from "aws-cdk-lib/aws-iam";
import * as logs from "aws-cdk-lib/aws-logs";
import * as events from "aws-cdk-lib/aws-events";
import * as cdk from "aws-cdk-lib";
import { Duration, Names, RemovalPolicy, NestedStack, Validations } from "aws-cdk-lib";
import { BlockPublicAccess } from "aws-cdk-lib/aws-s3";
import { Construct } from "constructs";
import {
    suppressCdkNagErrorsByGrantReadWrite,
    requireTLSAndAdditionalPolicyAddToResourcePolicy,
    addPresignedUrlNetworkRestrictionsToBucketPolicy,
    generateUniqueNameHash,
} from "../../helper/security";
import { NagSuppressions } from "cdk-nag";
import * as Config from "../../../config/config";
import { kmsKeyPolicyStatementPrincipalGenerator } from "../../helper/security";
import * as s3AssetBuckets from "../../helper/s3AssetBuckets";
import { createPopulateS3AssetBucketsTableCustomResource } from "./customResources/populateS3AssetBucketsTable";
import * as lambda from "aws-cdk-lib/aws-lambda";
import * as sqs from "aws-cdk-lib/aws-sqs";
import * as cr from "aws-cdk-lib/custom-resources";
import * as cloudwatch from "aws-cdk-lib/aws-cloudwatch";
import { SqsSubscription } from "aws-cdk-lib/aws-sns-subscriptions";
import {
    buildComplianceJobQueue,
    buildComplianceTriggerQueue,
} from "../../lambdaBuilder/complianceFunctions";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import { Service, Partition } from "../../helper/service-helper";
import {
    buildSqsBucketSyncFunction,
    buildAssetLocationIndexMarkerFunction,
    buildFileIndexerSnsQueuingFunction,
    buildAssetIndexerSnsQueuingFunction,
    buildDatabaseIndexerSnsQueuingFunction,
} from "../../lambdaBuilder/indexingFunctions";
import { RESOURCE_PARAM_KEYS } from "../../../common/resourceParamKeys";
import { ResourceNameRegistry } from "../resourceNames/resourceNameRegistry";
import { topicDestinationFor } from "../../helper/bucketNotificationTopicDestination";

/** Attribute that holds the embedding vector (a list of numbers) on a vector embeddings item. */
const VECTOR_ATTRIBUTE_NAME = "embedding";

/**
 * Equality-filter attributes of the vector index; every item writes all seven as strings. The
 * SearchSchema is fixed for the life of an index, so every attribute a search may filter on is
 * declared here (segmentKind is "none" on a whole-file item, "videoTime" or "textChunk" on a segment).
 */
const VECTOR_INDEX_FILTER_ATTRIBUTES = [
    "databaseId",
    "isLatest",
    "isArchived",
    "fileClass",
    "fileExt",
    "embeddingModelId",
    "segmentKind",
] as const;

/** Non-key attributes projected into the vector index, so a search hit needs no base-table read. */
const VECTOR_INDEX_PROJECTED_ATTRIBUTES = [
    "databaseId",
    "assetId",
    "filePath",
    "versionId",
    "isLatest",
    "isArchived",
    "fileClass",
    "fileExt",
    "embeddingModelId",
    "fileSize",
    "contentType",
    "indexedAt",
    "sourceModalities",
    "previewFileKey",
    "segmentKey",
    "segmentKind",
    "segmentLabel",
    "segmentStartMs",
    "segmentEndMs",
] as const;

/**
 * KEYS_ONLY index of WorkflowExecutionLocksStorageTable on the holder (workflowExecutionId): the lock rows
 * one execution holds, which a terminal release deletes along with the keys it rebuilds from the
 * execution's input rows. Mirrored as HOLDER_INDEX_NAME in backend/backend/common/workflows/executionLocks.py.
 */
export const WORKFLOW_EXECUTION_LOCKS_HOLDER_INDEX = "WorkflowExecutionLocksByHolderGSI";

/**
 * Index of AssetStorageTable on each asset row's bucket name and stored location (locationBucket,
 * locationKey). Mirrored as LOCATION_INDEX_NAME in backend/backend/common/assetLocations.py; every function
 * whose code reads it holds dynamodb:Query on it (infra/test/storage/assetLocationIndexReaderGrants.test.ts).
 */
export const ASSET_LOCATION_INDEX = "AssetLocationGSI";
// Asset rows by bucket registration (bucketId, assetId).
export const ASSET_BUCKET_ID_INDEX = "BucketIdGSI";
// Construct id of the custom resource that writes the S3 asset buckets table (bucket registrations).
const ASSET_BUCKETS_TABLE_POPULATOR_ID = "PopulateS3AssetBucketsTable";

/**
 * Index of LargeObjectCopyJobsStorageTable on workflowExecutionId: the copy jobs of one workflow
 * execution (batch rows do not carry the attribute). Mirrored as WORKFLOW_EXECUTION_ID_INDEX in
 * backend/backend/common/largeObjectCopy.py.
 */
export const LARGE_OBJECT_COPY_JOBS_EXECUTION_INDEX = "WorkflowExecutionIdIndex";

/**
 * Index of ZipDownloadRequestsStorageTable on userAssetKey (`userId#databaseId#assetId`): one user's
 * Download as Zip jobs for one asset. Mirrored as USER_ASSET_INDEX in
 * backend/backend/handlers/assets/zipDownloadService.py.
 */
export const ZIP_DOWNLOAD_USER_ASSET_INDEX = "UserAssetIndex";
export const ZIP_DOWNLOAD_ASSET_INDEX = "AssetIndex";

/**
 * Sparse index of AuditLogQueriesStorageTable on openKey (the constant "open", written only while a
 * search holds a concurrency slot and removed when it ends): lists the open searches for the
 * VAMS-wide and per-user caps. Must equal OPEN_INDEX in backend/backend/handlers/audit/auditLogService.py.
 */
export const AUDIT_LOG_OPEN_QUERIES_INDEX = "OpenQueriesIndex";

/**
 * Receives of a finaliser queue message before it is dead-lettered. A move is repeat-safe (every step is
 * conditional), so a few attempts ride out a throttled call; 5 matches the other work queues.
 */
export const UPLOAD_SESSION_FINALISER_MAX_RECEIVE_COUNT = 5;
/**
 * Retention of the finaliser queue. SQS counts a dead-lettered message's age from its first enqueue, so the
 * source queue keeps 4 days and a message dead-lettered at the end still has 10 days in its 14-day
 * dead-letter queue (the SQS maximum).
 */
export const UPLOAD_SESSION_FINALISER_QUEUE_RETENTION = Duration.days(4);
/** Visibility timeout of the finaliser queue: six times the 5-minute consumer timeout (spec section 12). */
export const UPLOAD_SESSION_FINALISER_VISIBILITY_TIMEOUT = Duration.minutes(30);
/** Oldest-message age on the finaliser queue above which the age alarm fires (spec section 12). */
export const UPLOAD_SESSION_FINALISER_MAX_AGE_ALARM_MINUTES = 30;

/**
 * Top-level auxiliary-bucket prefix of Download as Zip archives. Mirrored as
 * AUXILIARY_PREPARED_DOWNLOADS_PREFIX in backend/backend/common/s3PathPatterns.py.
 */
export const PREPARED_DOWNLOADS_PREFIX = "vams.preparedDownloads/";

/**
 * Days a Download as Zip job and its prepared archive are kept: a fixed 7, not configuration. The
 * vams.preparedDownloads/ lifecycle rule expires archives after this many days, and the job row's
 * expiresAt (the zip download requests table's TTL) is createdAt plus the same days. Mirrored as
 * ZIP_DOWNLOAD_RETENTION_DAYS in backend/backend/common/zipDownloads.py.
 */
export const ZIP_DOWNLOAD_RETENTION_DAYS = 7;

/**
 * Index of MetadataSchemaStorageTableV2 on "databaseId:metadataEntityType": the schemas of one database
 * and entity type, which every schema read path queries. Named in
 * backend/backend/common/metadataSchemaValidation.py (load_enabled_schemas) and granted by exact ARN
 * where a handler only needs that query.
 */
export const METADATA_SCHEMA_DATABASE_ENTITY_TYPE_INDEX = "DatabaseIdMetadataEntityTypeIndex";

export interface storageResources {
    encryption: {
        kmsKey?: kms.IKey;
        // The per-deployment secret the API listings derive their continuation-token key from
        // (backend common/pagingToken.py). Read only by the listing Lambdas
        // (helper/security.ts grantPagingTokenSecretRead).
        pagingTokenSecret: secretsmanager.ISecret;
    };
    s3: {
        //Asset buckets are now tracked in s3AssetBuckets.ts global utility for ease of permissioning
        assetAuxiliaryBucket: s3.Bucket;
        artefactsBucket: s3.Bucket;
        accessLogsBucket: s3.Bucket;
    };
    sns: {
        //Created/Deleted notification events are now tracked in s3AssetBuckets.ts global utility for ease of assignment
        eventEmailSubscriptionTopic: sns.Topic;
        fileIndexerSnsTopic: sns.Topic;
        assetIndexerSnsTopic: sns.Topic;
        databaseIndexerSnsTopic: sns.Topic;
    };
    sqs: {
        // The compliance trigger's queue, subscribed to the asset and file indexer topics here so it
        // exists before the stacks that change what the request Lambdas record (buildComplianceTriggerQueue).
        complianceTriggerQueue: sqs.Queue;
        // The compliance job queue and its dead-letter queue (buildComplianceJobQueue): the jobs
        // that continue themselves (a deleted database's move, a database binding change applied
        // in the background) run from it in the compliance job Lambda.
        complianceJobQueue: sqs.Queue;
        complianceJobDLQ: sqs.Queue;
    };
    // Resumable upload sessions (#1528). Present only when app.uploadSessions.enabled is true; nothing
    // here exists otherwise. The routes, the finaliser consumer and the stream cleanup function come
    // in later slices and attach to these resources.
    uploadSessions?: {
        // The files table and the finaliser queue are handles (see where they are built): a reading stack
        // builds the table ARN and the queue URL, so neither adds a CloudFormation Output to this stack.
        // PK uploadId, SK fileId; TTL expiresAt; stream (old image); no GSIs. One item per session file.
        filesStorageTable: dynamodb.ITable;
        // The unique id of the files table's own construct node. The stream cleanup function's event source
        // mapping is named from it (`DynamoDBEventSource:<id>`), so building it from this string keeps the
        // mapping's CloudFormation logical id what it was before the table became a handle: a changed id
        // creates the new mapping before the old one is deleted, and Lambda allows one mapping per function
        // and stream.
        filesStorageTableNodeId: string;
        // Work ranges for the move of staged files into their assets, and its dead-letter queue.
        finaliserQueue: sqs.IQueue;
        // The unique id of the finaliser queue's own construct node. The finaliser's SQS event source mapping is
        // named from it (`SqsEventSource:<id>`), so building the mapping from this string keeps its CloudFormation
        // logical id what it was before the queue became a handle (see `filesStorageTableNodeId`).
        finaliserQueueNodeId: string;
        finaliserDlq: sqs.Queue;
        // Dead-letter target of the files table stream's cleanup function (an on-failure destination).
        streamCleanupDlq: sqs.Queue;
    };
    cloudWatchAuditLogGroups: {
        authentication: logs.LogGroup;
        authorization: logs.LogGroup;
        fileUpload: logs.LogGroup;
        fileDownload: logs.LogGroup;
        fileDownloadStreamed: logs.LogGroup;
        authOther: logs.LogGroup;
        authChanges: logs.LogGroup;
        actions: logs.LogGroup;
        errors: logs.LogGroup;
    };
    eventBridge: {
        orchestrationBus: events.EventBus;
        orchestrationBusAuditLogGroup: logs.LogGroup;
        eventSourcePrefix: string;
    };
    dynamo: {
        appFeatureEnabledStorageTable: dynamodb.Table;
        assetLinksStorageTableV2: dynamodb.Table;
        assetLinksMetadataStorageTable: dynamodb.Table;
        assetStorageTable: dynamodb.Table;
        assetUploadsStorageTable: dynamodb.Table;
        assetVersionsStorageTable: dynamodb.Table;
        assetFileVersionsStorageTable: dynamodb.Table;
        assetFileMetadataVersionsStorageTable: dynamodb.Table;
        authEntitiesStorageTable: dynamodb.Table;
        commentStorageTable: dynamodb.Table;
        constraintsStorageTable: dynamodb.Table;
        databaseStorageTable: dynamodb.Table;
        metadataSchemaStorageTableV2: dynamodb.Table;
        databaseMetadataStorageTable: dynamodb.Table;
        assetFileMetadataStorageTable: dynamodb.Table;
        assetFileVersionHistoryStorageTable: dynamodb.Table;
        assetHistoryStorageTable: dynamodb.Table;
        syncTrackingOutboundStorageTable: dynamodb.Table;
        fileAttributeStorageTable: dynamodb.Table;
        pipelineStorageTable: dynamodb.Table;
        rolesStorageTable: dynamodb.Table;
        s3AssetBucketsStorageTable: dynamodb.Table;
        subscriptionsStorageTable: dynamodb.Table;
        tagStorageTable: dynamodb.Table;
        tagTypeStorageTable: dynamodb.Table;
        tagStorageTableLegacy: dynamodb.Table;
        tagTypeStorageTableLegacy: dynamodb.Table;
        userRolesStorageTable: dynamodb.Table;
        userStorageTable: dynamodb.Table;
        workflowExecutionsStorageTable: dynamodb.Table;
        workflowExecutionsStorageTableV2: dynamodb.Table;
        pipelineExecutionsStorageTable: dynamodb.Table;
        pipelineExecutionInputFilesStorageTable: dynamodb.Table;
        pipelineExecutionInputMetadataStorageTable: dynamodb.Table;
        pipelineExecutionInputConfigurationStorageTable: dynamodb.Table;
        pipelineExecutionOutputFilesStorageTable: dynamodb.Table;
        pipelineExecutionOutputMetadataStorageTable: dynamodb.Table;
        pipelineExecutionOutputResultsStorageTable: dynamodb.Table;
        pipelineExecutionLogsStorageTable: dynamodb.Table;
        workflowExecutionInputsStorageTable: dynamodb.Table;
        workflowExecutionConfigurationStorageTable: dynamodb.Table;
        workflowStorageTable: dynamodb.Table;
        apiKeyStorageTable: dynamodb.Table;
        // Pipeline + workflow V2 data model tables
        pipelineStorageTableV2: dynamodb.Table;
        pipelineTemplatesStorageTable: dynamodb.Table;
        pipelineTemplateTagSchemaStorageTable: dynamodb.Table;
        workflowStorageTableV2: dynamodb.Table;
        workflowTriggersStorageTable: dynamodb.Table;
        workflowExecutionLocksStorageTable: dynamodb.Table; // PK lockKey; TTL expiresAt; one row per concurrency lock a running execution holds
        // Run cap and fair queue (PK lane, SK sortKey; TTL expiresAt): counter, group, queued and running-slot rows.
        // Built whatever app.workflows.executionQueue.enabled says (reused when the queue is turned off and on).
        workflowExecutionQueueStorageTable: dynamodb.Table;
        // Vector search tables
        vectorEmbeddingsStorageTable: dynamodb.Table;
        largeObjectCopyJobsStorageTable: dynamodb.Table; // PK jobId; TTL expiresAt; copy jobs + ingestion batch rows of the large object copy engine
        zipDownloadRequestsStorageTable: dynamodb.Table; // PK userId, SK requestId; GSIs UserAssetIndex, AssetIndex; TTL expiresAt; Download as Zip jobs
        auditLogQueriesStorageTable?: dynamodb.Table; // PK queryId; sparse GSI OpenQueriesIndex; TTL expiresAt; audit log search handles. Built whatever app.auditLogging.search.enabled says (reused when search is turned off and on)
        // Compliance tables
        complianceSchemaStorageTable: dynamodb.Table;
        complianceAssetStateStorageTable: dynamodb.Table;
        complianceEvaluationStorageTable: dynamodb.Table;
        complianceCascadeStorageTable: dynamodb.Table;
        complianceAuditStorageTable: dynamodb.Table;
    };
}

export class StorageResourcesBuilderNestedStack extends NestedStack {
    public storageResources: storageResources;
    // The asset bucket registrations whose layout set in the configuration differs from the stored one
    // (the table populator's LayoutWarnings, "none" when every one matches). The core stack publishes it
    // as the AssetBucketLayoutWarnings output, which cdk deploy prints.
    public assetBucketLayoutWarnings: string;

    constructor(
        parent: Construct,
        name: string,
        config: Config.Config,
        lambdaCommonBaseLayer: LayerVersion,
        vpc: ec2.IVpc,
        subnets: ec2.ISubnet[],
        resourceNameRegistry: ResourceNameRegistry,
        crossRegionBucketTopics: s3AssetBuckets.CrossRegionBucketTopics = {}
    ) {
        super(parent, name);

        this.storageResources = storageResourcesBuilder(
            this,
            config,
            lambdaCommonBaseLayer,
            vpc,
            subnets,
            resourceNameRegistry,
            crossRegionBucketTopics
        );
        const bucketTablePopulator = this.node.findChild(
            ASSET_BUCKETS_TABLE_POPULATOR_ID
        ) as cdk.CustomResource;
        this.assetBucketLayoutWarnings = bucketTablePopulator.getAttString("LayoutWarnings");

        // Nag suppressions. Delegated to the shared helper, which carries one individually justified
        // entry per wildcard SHAPE that a CDK grant produces — an S3 object ARN, a DynamoDB index ARN, a
        // Lambda qualifier ARN, a Step Functions execution ARN.
        //
        // This used to be an inline `/^Resource::.*/g` entry applied to the whole stack with a reason
        // that described only the CDK bucket deployment. The scope is everything this stack owns: the
        // KMS key, every DynamoDB table, the asset and auxiliary buckets, the SNS topics and the
        // bucket-sync queues — so the repository's primary IAM guardrail was off for all of them under a
        // justification that covered one construct.
        suppressCdkNagErrorsByGrantReadWrite(this);

        if (!this.storageResources.encryption.kmsKey) {
            NagSuppressions.addResourceSuppressions(
                this,
                [
                    {
                        id: "AwsSolutions-SNS2",
                        reason: "Encryption not provided due to customer configuration of not wanting to use a KMS encryption key in VAMS",
                    },
                ],
                true
            );
        }

        //Write final outputs
        const assetBucketRecords = s3AssetBuckets.getS3AssetBucketRecords();
        let assetBucketIndex = 0;
        for (const record of assetBucketRecords) {
            const assetBucketOutput = new cdk.CfnOutput(
                this,
                "AssetBucketNameOutput" + assetBucketIndex,
                {
                    value: record.bucket.bucketName,
                    description: "S3 bucket for asset storage - IndexCount:" + assetBucketIndex,
                }
            );
            assetBucketIndex = assetBucketIndex + 1;
        }

        const assetAuxiliaryBucketOutput = new cdk.CfnOutput(
            this,
            "AssetAuxiliaryBucketNameOutput",
            {
                value: this.storageResources.s3.assetAuxiliaryBucket.bucketName,
                description:
                    "S3 bucket for auto-generated auxiliary working objects associated with asset storage to include auto-generated previews, visualizer files, temporary storage for pipelines",
            }
        );

        const artefactsBucketOutput = new cdk.CfnOutput(this, "ArtefactsBucketNameOutput", {
            value: this.storageResources.s3.artefactsBucket.bucketName,
            description: "S3 bucket for artefacts",
        });
    }
}

export function storageResourcesBuilder(
    scope: Construct,
    config: Config.Config,
    lambdaCommonBaseLayer: LayerVersion,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[],
    resourceNameRegistry: ResourceNameRegistry,
    crossRegionBucketTopics: s3AssetBuckets.CrossRegionBucketTopics = {}
): storageResources {
    //Import or generate new encryption keys
    let kmsEncryptionKey: kms.IKey | undefined = undefined;
    // Tracks whether VAMS created the key (resource policy is mutable) versus
    // imported it by ARN (resource policy changes are a no-op).
    let vamsGeneratedKmsKey = false;
    if (config.app.useKmsCmkEncryption.enabled) {
        if (
            config.app.useKmsCmkEncryption.optionalExternalCmkArn &&
            config.app.useKmsCmkEncryption.optionalExternalCmkArn != "" &&
            config.app.useKmsCmkEncryption.optionalExternalCmkArn != "UNDEFINED"
        ) {
            kmsEncryptionKey = kms.Key.fromKeyArn(
                scope,
                "VAMSEncryptionKMSKey",
                config.app.useKmsCmkEncryption.optionalExternalCmkArn
            );
        } else {
            vamsGeneratedKmsKey = true;
            // RETAIN so the key outlives a stack teardown and the RETAINed tables and buckets it
            // encrypts stay decryptable. The key carries no kms.Alias and is addressed only by its
            // generated key id/ARN, so a retained key never collides with the one a redeploy creates.
            // Deleting it is a deliberate operator step once the retained data is no longer needed.
            kmsEncryptionKey = new kms.Key(scope, "VAMSEncryptionKMSKey", {
                description: "VAMS Generated KMS Encryption key",
                enableKeyRotation: true,
                removalPolicy: cdk.RemovalPolicy.RETAIN,
            });

            //Add policy
            kmsEncryptionKey.addToResourcePolicy(
                kmsKeyPolicyStatementPrincipalGenerator(config, kmsEncryptionKey)
            );
        }
    }

    const dynamodbDefaultProps: Partial<dynamodb.TableProps> = {
        // Regarding DynamoDB contributorInsightsEnabled setting:
        // - there is a low quota on the number of tables that can use this setting:
        //      https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/Limits.html
        // Note: contributor insights is disabled (by default) to avoid reaching rule limits
        // on tables (LimitExceededException) during regular deployments.
        //
        contributorInsightsSpecification: {
            enabled: false,
        },
        pointInTimeRecoverySpecification: {
            pointInTimeRecoveryEnabled: true,
        },
        // RETAIN so DynamoDB tables survive a stack teardown and protect their data. All VAMS
        // tables are auto-named (no explicit tableName), so retained orphans never collide with
        // the freshly-named tables a redeploy creates.
        removalPolicy: RemovalPolicy.RETAIN,
        billingMode: dynamodb.BillingMode.PAY_PER_REQUEST,
        encryption: config.app.useKmsCmkEncryption.enabled
            ? dynamodb.TableEncryption.CUSTOMER_MANAGED
            : dynamodb.TableEncryption.AWS_MANAGED,
        encryptionKey: config.app.useKmsCmkEncryption.enabled ? kmsEncryptionKey : undefined,
    };

    const s3DefaultProps: Partial<s3.BucketProps> = {
        // Uncomment the next two lines to enable auto deletion of objects for easier cleanup of test environments.
        // autoDeleteObjects: true,
        // removalPolicy: RemovalPolicy.DESTROY,
        blockPublicAccess: BlockPublicAccess.BLOCK_ALL,
        versioned: true,
        encryption: config.app.useKmsCmkEncryption.enabled
            ? s3.BucketEncryption.KMS
            : s3.BucketEncryption.S3_MANAGED,
        encryptionKey: config.app.useKmsCmkEncryption.enabled ? kmsEncryptionKey : undefined,
        bucketKeyEnabled: config.app.useKmsCmkEncryption.enabled ? true : false,
        objectOwnership: s3.ObjectOwnership.OBJECT_WRITER,
    };

    const accessLogsBucket = new s3.Bucket(scope, "AccessLogsBucket", {
        ...s3DefaultProps,
        lifecycleRules: [
            {
                enabled: true,
                expiration: Duration.days(90),
                noncurrentVersionExpiration: Duration.days(90),
            },
        ],
    });
    requireTLSAndAdditionalPolicyAddToResourcePolicy(accessLogsBucket, config);

    NagSuppressions.addResourceSuppressions(accessLogsBucket, [
        {
            id: "AwsSolutions-S1",
            reason: "This is an access logs bucket, we do not want access logs to be reporting to itself, causing a loop.",
        },
    ]);

    // Check if asset buckets are defined in config
    let assetBucket: s3.Bucket | undefined = undefined;

    //Create new asset bucket based on configuration
    if (config.app.assetBuckets.createNewBucket) {
        // Create default bucket as before
        assetBucket = new s3.Bucket(scope, "AssetBucket", {
            ...s3DefaultProps,
            // S3 Transfer Acceleration (#1610); the property is omitted, not false, when off so the
            // template of an upgraded deployment is unchanged.
            ...(Config.createdBucketAccelerated(config.app.assetBuckets)
                ? { transferAcceleration: true }
                : {}),
            cors: [
                {
                    allowedOrigins: ["*"],
                    allowedHeaders: ["*"],
                    allowedMethods: [
                        s3.HttpMethods.GET,
                        s3.HttpMethods.PUT,
                        s3.HttpMethods.POST,
                        s3.HttpMethods.HEAD,
                    ],
                    // Expose range/streaming headers for file streaming
                    exposedHeaders: [
                        "ETag",
                        "Accept-Ranges",
                        "Content-Range",
                        "Content-Length",
                        "Content-Encoding",
                    ],
                },
            ],
            lifecycleRules: [
                {
                    enabled: true,
                    // max(7, app.uploadSessions.expiryDays): 7 at the default, so an existing
                    // deployment's rule is unchanged. A resumable session lives expiryDays, so an
                    // incomplete multipart upload must outlive it. Applies whatever
                    // app.uploadSessions.enabled says, so turning the feature off never shortens it.
                    abortIncompleteMultipartUploadAfter: Duration.days(
                        Config.uploadSessionsMultipartAbortDays(
                            config.app.uploadSessions?.expiryDays ??
                                Config.UPLOAD_SESSIONS_DEFAULTS.expiryDays
                        )
                    ),
                },
                // Staged uploads (temp-uploads/<upload tag>/<final key>) that were never finalized: an
                // upload's record is completable for 7 days and an accepted large file is copied
                // from its staged object within that window, so the expiry leaves a wide margin
                // (max(30, expiryDays + 7) days: 30 at the default). A resumable session's staged
                // file is held at most expiryDays and its record outlives that by the TTL grace. The
                // bucket is versioned, so the expiry only writes a delete marker: the noncurrent
                // expiry reclaims the storage and the expired delete markers go with it. The prefix
                // is reserved for new assets since 2.6.8; an asset created there by an earlier release
                // loses its files to this rule, and the migration's bucketsAndAssetLifecycleReport step
                // lists such assets (stagingPrefixAsset).
                {
                    enabled: true,
                    prefix: Config.UPLOAD_STAGING_PREFIX,
                    expiration: Duration.days(
                        Config.uploadSessionsStagedExpiryDays(
                            config.app.uploadSessions?.expiryDays ??
                                Config.UPLOAD_SESSIONS_DEFAULTS.expiryDays
                        )
                    ),
                    noncurrentVersionExpiration: Duration.days(1),
                },
                {
                    enabled: true,
                    prefix: Config.UPLOAD_STAGING_PREFIX,
                    expiredObjectDeleteMarker: true,
                },
            ],
            serverAccessLogsBucket: accessLogsBucket,
            serverAccessLogsPrefix: "asset-bucket-logs/",
        });
        requireTLSAndAdditionalPolicyAddToResourcePolicy(assetBucket, config);
        addPresignedUrlNetworkRestrictionsToBucketPolicy(
            assetBucket,
            config.app.assetBuckets.presignedUrlNetworkRestrictions
        );

        // The created bucket is the default UNLESS an imported external bucket is marked default.
        const anyExternalIsDefault = (config.app.assetBuckets.externalAssetBuckets || []).some(
            (b) => b && b.isDefault
        );
        // Add to global array with default prefix '/'
        const createdBucketRecord = s3AssetBuckets.addS3AssetBucket(
            assetBucket,
            "/",
            config.app.assetBuckets.defaultNewBucketSyncDatabaseId,
            undefined,
            undefined,
            !anyExternalIsDefault,
            undefined,
            Config.createdBucketAccelerated(config.app.assetBuckets),
            config.app.assetBuckets.tagSyncedObjects !== false,
            {
                assetLayout: config.app.assetBuckets.assetLayout,
                autoCreateAssets: config.app.assetBuckets.autoCreateAssets,
                autoCreateDatabases: config.app.assetBuckets.autoCreateDatabases,
            }
        );
        // The registration row records the key that encrypts the bucket. It is the deployment's own
        // key, which the roles already use, so it is not added as kmsKeyArn (that drives the grants of
        // external keys).
        if (config.app.useKmsCmkEncryption.enabled && kmsEncryptionKey) {
            createdBucketRecord.registrationKmsKeyArn = kmsEncryptionKey.keyArn;
        }
        createdBucketRecord.createdBucket = true;
    }

    //Load external buckets based on configuration
    if (
        config.app.assetBuckets.externalAssetBuckets &&
        config.app.assetBuckets.externalAssetBuckets.length > 0
    ) {
        // A single bucket ARN may be registered under multiple (non-overlapping)
        // prefixes. Each unique ARN must be imported exactly once: a single IBucket
        // instance accumulates all of its addEventNotification calls into one S3
        // notification configuration with multiple prefix-filtered topic entries.
        // Importing the same ARN twice would create duplicate construct IDs and
        // racing notification custom resources that overwrite each other.
        const importedBucketsByArn = new Map<string, s3.IBucket>();

        // Look up each bucket and add to global array
        for (const bucketConfig of config.app.assetBuckets.externalAssetBuckets) {
            if (
                !bucketConfig.defaultSyncDatabaseId ||
                bucketConfig.defaultSyncDatabaseId == "" ||
                bucketConfig.defaultSyncDatabaseId == "UNDEFINED"
            ) {
                throw new Error(
                    `External bucket ${bucketConfig.bucketArn} is missing defaultSyncDatabaseId`
                );
            }

            //If bucketConfig.baseAssetsPrefix doesn't end in a slash, error
            if (
                bucketConfig.baseAssetsPrefix &&
                bucketConfig.baseAssetsPrefix != "" &&
                bucketConfig.baseAssetsPrefix != "/" &&
                !bucketConfig.baseAssetsPrefix.endsWith("/")
            ) {
                throw new Error(
                    `External bucket ${bucketConfig.bucketArn} baseAssetsPrefix must end in a slash`
                );
            }

            // Normalize optional cross-account / encryption fields
            const bucketAccountId =
                bucketConfig.bucketAccountId &&
                bucketConfig.bucketAccountId != "" &&
                bucketConfig.bucketAccountId != "UNDEFINED"
                    ? bucketConfig.bucketAccountId
                    : undefined;
            const bucketRegion =
                bucketConfig.bucketRegion &&
                bucketConfig.bucketRegion != "" &&
                bucketConfig.bucketRegion != "UNDEFINED"
                    ? bucketConfig.bucketRegion
                    : undefined;
            const bucketKmsKeyArn =
                bucketConfig.bucketKmsKeyArn &&
                bucketConfig.bucketKmsKeyArn != "" &&
                bucketConfig.bucketKmsKeyArn != "UNDEFINED"
                    ? bucketConfig.bucketKmsKeyArn
                    : undefined;

            // Import each unique bucket ARN only once and reuse the instance for
            // every prefix registered against it.
            let bucket = importedBucketsByArn.get(bucketConfig.bucketArn);
            if (!bucket) {
                // Import the bucket account-aware so CDK treats it as cross-account when
                // an owning account is provided (drives correct event-notification source
                // handling and region resolution). Falls back to same-account behavior
                // when no account is given.
                bucket = s3.Bucket.fromBucketAttributes(
                    scope,
                    `ImportedAssetBucket-${bucketConfig.bucketArn}`,
                    {
                        bucketArn: bucketConfig.bucketArn,
                        account: bucketAccountId,
                        region: bucketRegion,
                    }
                );

                // VAMS only applies bucket-level resource policies to buckets it owns.
                // For imported (potentially cross-account) buckets this is a no-op; the
                // bucket owner applies TLS/additional policies (see external-s3 docs).
                // Apply once per unique bucket.
                requireTLSAndAdditionalPolicyAddToResourcePolicy(bucket, config);

                importedBucketsByArn.set(bucketConfig.bucketArn, bucket);
            }

            s3AssetBuckets.addS3AssetBucket(
                bucket,
                bucketConfig.baseAssetsPrefix,
                bucketConfig.defaultSyncDatabaseId,
                bucketAccountId,
                bucketKmsKeyArn,
                !!bucketConfig.isDefault,
                bucketRegion && bucketRegion != config.env.region ? bucketRegion : undefined,
                bucketConfig.useS3TransferAcceleration === true,
                bucketConfig.tagSyncedObjects !== false,
                {
                    assetLayout: bucketConfig.assetLayout,
                    autoCreateAssets: bucketConfig.autoCreateAssets,
                    autoCreateDatabases: bucketConfig.autoCreateDatabases,
                }
            );
        }
    }

    // When VAMS generated its own CMK and there are cross-account external buckets in the
    // deployment Region, the S3 service in the bucket's account must be able to generate data
    // keys with the VAMS key to encrypt notifications published to the VAMS-owned SNS topics.
    // Add an additive statement scoped to those external accounts. (No-op when the key was
    // imported by ARN or when there are no such buckets, so existing deployments without
    // externals see no key-policy change. A bucket in another Region publishes to topics
    // encrypted with that Region's key, which carries its own statement.)
    if (vamsGeneratedKmsKey && kmsEncryptionKey) {
        const externalBucketAccountIds = Array.from(
            new Set(
                s3AssetBuckets
                    .getS3AssetBucketRecords()
                    .filter((record) => !record.region)
                    .map((record) => record.accountId)
                    .filter((accountId): accountId is string => !!accountId)
            )
        );

        if (externalBucketAccountIds.length > 0) {
            kmsEncryptionKey.addToResourcePolicy(
                new iam.PolicyStatement({
                    sid: "AllowExternalBucketS3Notifications",
                    effect: iam.Effect.ALLOW,
                    principals: [Service("S3").Principal],
                    actions: ["kms:GenerateDataKey*", "kms:Decrypt"],
                    resources: ["*"],
                    conditions: {
                        StringEquals: { "aws:SourceAccount": externalBucketAccountIds },
                    },
                })
            );
        }
    }

    /**
     * Create SNS topics
     */

    // Helper function to create SNS topics with proper policies
    function createSNSTopicWithPolicy(
        constructScope: Construct,
        id: string,
        encryptionKey: kms.IKey | undefined
    ): sns.Topic {
        // Create the topic
        const topic = new sns.Topic(constructScope, id, {
            masterKey: encryptionKey, //Key undefined if not using KMS
            enforceSSL: true,
        });

        return topic;
    }

    // Create per-bucket SNS topics and add event notifications
    const assetBucketRecords = s3AssetBuckets.getS3AssetBucketRecords();
    let index = 0;
    for (const record of assetBucketRecords) {
        // A bucket in another Region has its topics and notification configuration in that
        // Region (CrossRegionBucketNotificationsStack): Amazon S3 delivers notifications only to
        // a destination in the bucket's Region. Import those topics so the queue subscriptions
        // below attach to them; CDK derives the subscription Region from the topic ARN.
        if (record.region) {
            const topicKey = s3AssetBuckets.crossRegionTopicKey(
                record.bucket.bucketArn,
                record.prefix
            );
            const topicArns = crossRegionBucketTopics[topicKey];
            if (!topicArns) {
                throw new Error(
                    `Cross-Region asset bucket ${record.bucket.bucketName} (${
                        record.region
                    }, prefix ${
                        record.prefix || "/"
                    }) has no notification topics. Build the app through bin/infra.ts so the ` +
                        `per-Region notification stack is created before the core stack.`
                );
            }
            record.snsS3ObjectCreatedTopic = sns.Topic.fromTopicArn(
                scope,
                `${config.app.baseStackName}-S3ObjectCreatedTopic-${index}`,
                topicArns.createdTopicArn
            );
            index = index + 1;
            record.snsS3ObjectDeletedTopic = sns.Topic.fromTopicArn(
                scope,
                `${config.app.baseStackName}-S3ObjectRemovedTopic-${index}`,
                topicArns.removedTopicArn
            );
            index = index + 1;
            console.log(
                `Imported ${record.region} event notification topics for bucket ${
                    record.bucket.bucketName
                } with prefix ${record.prefix || "/"}`
            );
            continue;
        }

        // Create bucket-specific SNS topics
        const createdTopic = createSNSTopicWithPolicy(
            scope,
            `${config.app.baseStackName}-S3ObjectCreatedTopic-${index}`,
            kmsEncryptionKey
        );
        index = index + 1;

        const removedTopic = createSNSTopicWithPolicy(
            scope,
            `${config.app.baseStackName}-S3ObjectRemovedTopic-${index}`,
            kmsEncryptionKey
        );
        index = index + 1;

        // Store the topics in the bucket record
        record.snsS3ObjectCreatedTopic = createdTopic;
        record.snsS3ObjectDeletedTopic = removedTopic;

        // Use the prefix from the bucket record
        const prefix = record.prefix || "/";

        //S3 Event notifications doesn't like "/" for prefix filters (doesn't error but doesn't work either)
        //Assume no prefix in this scenario
        if (prefix == "/") {
            // Add event notifications using the bucket-specific topics
            record.bucket.addEventNotification(
                s3.EventType.OBJECT_CREATED,
                topicDestinationFor(createdTopic, record.accountId)
            );

            record.bucket.addEventNotification(
                s3.EventType.OBJECT_REMOVED,
                topicDestinationFor(removedTopic, record.accountId)
            );
        } else {
            // Add event notifications using the bucket-specific topics
            record.bucket.addEventNotification(
                s3.EventType.OBJECT_CREATED,
                topicDestinationFor(createdTopic, record.accountId),
                { prefix: prefix }
            );

            record.bucket.addEventNotification(
                s3.EventType.OBJECT_REMOVED,
                topicDestinationFor(removedTopic, record.accountId),
                { prefix: prefix }
            );
        }

        // For cross-account buckets, explicitly allow the S3 service to publish to
        // the topics on behalf of the external bucket. CDK derives the SourceAccount
        // from the importing stack account, which is the VAMS account and would not
        // match an external bucket's account, so the auto-added condition can drop
        // notifications silently. Scope the grant to the external bucket ARN/account.
        if (record.accountId) {
            for (const topic of [createdTopic, removedTopic]) {
                topic.addToResourcePolicy(
                    new iam.PolicyStatement({
                        effect: iam.Effect.ALLOW,
                        principals: [Service("S3").Principal],
                        actions: ["SNS:Publish"],
                        resources: [topic.topicArn],
                        conditions: {
                            ArnLike: { "aws:SourceArn": record.bucket.bucketArn },
                            StringEquals: { "aws:SourceAccount": record.accountId },
                        },
                    })
                );
            }
        }

        console.log(
            `Added per-bucket event notifications for bucket ${record.bucket.bucketName} with prefix ${prefix}`
        );
    }

    // Event Email Subscription Topic
    const EventEmailSubscriptionTopic = createSNSTopicWithPolicy(
        scope,
        "EventEmailSubscriptionTopic",
        kmsEncryptionKey
    );

    // Create SNS topics for indexer queuing
    const FileIndexerSnsTopic = createSNSTopicWithPolicy(
        scope,
        "FileIndexerSnsTopic",
        kmsEncryptionKey
    );

    const AssetIndexerSnsTopic = createSNSTopicWithPolicy(
        scope,
        "AssetIndexerSnsTopic",
        kmsEncryptionKey
    );

    const DatabaseIndexerSnsTopic = createSNSTopicWithPolicy(
        scope,
        "DatabaseIndexerSnsTopic",
        kmsEncryptionKey
    );

    // The compliance trigger's queue and its two topic subscriptions live here, not with the trigger
    // in ApiBuilder2: this stack updates before ApiBuilder (whose request Lambdas no longer record
    // metadata and link changes) and ApiBuilder2 (whose event source starts the trigger reading), so
    // the indexer messages of every change made while those stacks update wait in the queue.
    const ComplianceTriggerQueue = buildComplianceTriggerQueue(
        scope,
        { assetIndexerSnsTopic: AssetIndexerSnsTopic, fileIndexerSnsTopic: FileIndexerSnsTopic },
        kmsEncryptionKey
    );
    // The compliance job queue lives here too, so the database service (ApiBuilder) and the binding
    // service, trigger and job Lambda (ApiBuilder2) reference it from the stack they already depend on.
    const ComplianceJobQueues = buildComplianceJobQueue(scope, kmsEncryptionKey);

    /**
     * Create CloudWatch Log Groups for Audit Logging
     */
    const auditLogGroups = {
        authentication: new logs.LogGroup(scope, "AuthenticationAuditLogGroup", {
            logGroupName:
                "/aws/vendedlogs/VAMSAuditAuthentication-" +
                generateUniqueNameHash(
                    config.env.coreStackName,
                    config.env.account,
                    "VAMSAuditAuthentication",
                    10
                ),
            retention: logs.RetentionDays.ONE_YEAR,
            removalPolicy: cdk.RemovalPolicy.DESTROY,
            encryptionKey: config.app.useKmsCmkEncryption.enabled ? kmsEncryptionKey : undefined,
        }),
        authorization: new logs.LogGroup(scope, "AuthorizationAuditLogGroup", {
            logGroupName:
                "/aws/vendedlogs/VAMSAuditAuthorization-" +
                generateUniqueNameHash(
                    config.env.coreStackName,
                    config.env.account,
                    "VAMSAuditAuthorization",
                    10
                ),
            retention: logs.RetentionDays.ONE_YEAR,
            removalPolicy: cdk.RemovalPolicy.DESTROY,
            encryptionKey: config.app.useKmsCmkEncryption.enabled ? kmsEncryptionKey : undefined,
        }),
        fileUpload: new logs.LogGroup(scope, "FileUploadAuditLogGroup", {
            logGroupName:
                "/aws/vendedlogs/VAMSAuditFileUpload-" +
                generateUniqueNameHash(
                    config.env.coreStackName,
                    config.env.account,
                    "VAMSAuditFileUpload",
                    10
                ),
            retention: logs.RetentionDays.ONE_YEAR,
            removalPolicy: cdk.RemovalPolicy.DESTROY,
            encryptionKey: config.app.useKmsCmkEncryption.enabled ? kmsEncryptionKey : undefined,
        }),
        fileDownload: new logs.LogGroup(scope, "FileDownloadAuditLogGroup", {
            logGroupName:
                "/aws/vendedlogs/VAMSAuditFileDownload-" +
                generateUniqueNameHash(
                    config.env.coreStackName,
                    config.env.account,
                    "VAMSAuditFileDownload",
                    10
                ),
            retention: logs.RetentionDays.ONE_YEAR,
            removalPolicy: cdk.RemovalPolicy.DESTROY,
            encryptionKey: config.app.useKmsCmkEncryption.enabled ? kmsEncryptionKey : undefined,
        }),
        fileDownloadStreamed: new logs.LogGroup(scope, "FileDownloadStreamedAuditLogGroup", {
            logGroupName:
                "/aws/vendedlogs/VAMSAuditFileDownloadStreamed-" +
                generateUniqueNameHash(
                    config.env.coreStackName,
                    config.env.account,
                    "VAMSAuditFileDownloadStreamed",
                    10
                ),
            retention: logs.RetentionDays.ONE_YEAR,
            removalPolicy: cdk.RemovalPolicy.DESTROY,
            encryptionKey: config.app.useKmsCmkEncryption.enabled ? kmsEncryptionKey : undefined,
        }),
        authOther: new logs.LogGroup(scope, "AuthOtherAuditLogGroup", {
            logGroupName:
                "/aws/vendedlogs/VAMSAuditAuthOther-" +
                generateUniqueNameHash(
                    config.env.coreStackName,
                    config.env.account,
                    "VAMSAuditAuthOther",
                    10
                ),
            retention: logs.RetentionDays.ONE_YEAR,
            removalPolicy: cdk.RemovalPolicy.DESTROY,
            encryptionKey: config.app.useKmsCmkEncryption.enabled ? kmsEncryptionKey : undefined,
        }),
        authChanges: new logs.LogGroup(scope, "AuthChangesAuditLogGroup", {
            logGroupName:
                "/aws/vendedlogs/VAMSAuditAuthChanges-" +
                generateUniqueNameHash(
                    config.env.coreStackName,
                    config.env.account,
                    "VAMSAuditAuthChanges",
                    10
                ),
            retention: logs.RetentionDays.ONE_YEAR,
            removalPolicy: cdk.RemovalPolicy.DESTROY,
            encryptionKey: config.app.useKmsCmkEncryption.enabled ? kmsEncryptionKey : undefined,
        }),
        actions: new logs.LogGroup(scope, "ActionsAuditLogGroup", {
            logGroupName:
                "/aws/vendedlogs/VAMSAuditActions-" +
                generateUniqueNameHash(
                    config.env.coreStackName,
                    config.env.account,
                    "VAMSAuditActions",
                    10
                ),
            retention: logs.RetentionDays.ONE_YEAR,
            removalPolicy: cdk.RemovalPolicy.DESTROY,
            encryptionKey: config.app.useKmsCmkEncryption.enabled ? kmsEncryptionKey : undefined,
        }),
        errors: new logs.LogGroup(scope, "ErrorsAuditLogGroup", {
            logGroupName:
                "/aws/vendedlogs/VAMSAuditErrors-" +
                generateUniqueNameHash(
                    config.env.coreStackName,
                    config.env.account,
                    "VAMSAuditErrors",
                    10
                ),
            retention: logs.RetentionDays.ONE_YEAR,
            removalPolicy: cdk.RemovalPolicy.DESTROY,
            encryptionKey: config.app.useKmsCmkEncryption.enabled ? kmsEncryptionKey : undefined,
        }),
    };

    /**
     * Create EventBridge Orchestration Bus
     */

    // Deployment-unique bus name and event source prefix so multiple deployments can coexist in a region
    const orchestrationBusName = `${config.name}-${config.app.baseStackName}-orchestration`;
    const eventSourcePrefix = `${config.name}.${config.app.baseStackName}`;
    // The one detail-type a pipeline publishes to register its sub-processes and log sources
    // (handlers/workflows/sfn/registerPipelineExecution.py; the standing rule in workflowFunctions.ts).
    const PIPELINE_REGISTER_DETAIL_TYPE = "pipeline.execution.register";

    const orchestrationBus = new events.EventBus(scope, "OrchestrationBus", {
        eventBusName: orchestrationBusName,
    });

    // KMS encryption is only settable on the underlying CfnEventBus. Event bus CMK encryption
    // is only supported in the commercial partition; elsewhere (GovCloud, EU Sovereign Cloud)
    // the KmsKeyIdentifier property is rejected by CloudFormation and the bus falls back to
    // EventBridge's default AWS-owned-key encryption at rest.
    if (config.app.useKmsCmkEncryption.enabled && kmsEncryptionKey && Partition() === "aws") {
        const cfnBus = orchestrationBus.node.defaultChild as events.CfnEventBus;
        cfnBus.kmsKeyIdentifier = kmsEncryptionKey.keyArn;
    }

    // Audit log group for the orchestration bus. The name is a synth-time literal so the log group's own
    // resource policy below can name it without a Ref to itself.
    const orchestrationBusAuditLogGroupName =
        "/aws/vendedlogs/VAMSOrchestrationBusAudit-" +
        generateUniqueNameHash(
            config.env.coreStackName,
            config.env.account,
            "VAMSOrchestrationBusAudit",
            10
        );
    const orchestrationBusAuditLogGroup = new logs.LogGroup(
        scope,
        "OrchestrationBusAuditLogGroup",
        {
            logGroupName: orchestrationBusAuditLogGroupName,
            retention: logs.RetentionDays.ONE_YEAR,
            removalPolicy: cdk.RemovalPolicy.DESTROY,
            encryptionKey: config.app.useKmsCmkEncryption.enabled ? kmsEncryptionKey : undefined,
        }
    );

    // Audit rule: route all events from this deployment's sources to the audit log group
    const orchestrationBusAuditRule = new events.Rule(scope, "OrchestrationBusAuditRule", {
        eventBus: orchestrationBus,
        eventPattern: {
            source: events.Match.prefix(eventSourcePrefix),
        },
    });

    // EventBridge needs a CloudWatch Logs resource policy to write to the audit log group. The CDK
    // aws-events-targets CloudWatchLogGroup target creates an ACCOUNT-level policy per stack
    // (Custom::CloudwatchLogResourcePolicy), and an account holds at most 10 of those per Region, which
    // capped VAMS at 10 deployments per Region (#1266). Instead, the grant is the log group's own resource
    // policy (AWS::Logs::LogGroup ResourcePolicyDocument): it does not count against the account-level
    // limit and is created, updated and deleted with the log group, so one stack's uninstall never touches
    // another stack's grant. The target is bound by ARN so no account-level policy is created. The source
    // rule is matched by the deployment-unique bus name (rule/<bus>/*), not by the rule's own ARN, which
    // would make the log group depend on the rule that already depends on it.
    const auditStack = cdk.Stack.of(scope);
    const orchestrationBusAuditLogGroupArn = auditStack.formatArn({
        service: "logs",
        resource: "log-group",
        arnFormat: cdk.ArnFormat.COLON_RESOURCE_NAME,
        resourceName: orchestrationBusAuditLogGroupName,
    });
    const cfnOrchestrationBusAuditLogGroup = orchestrationBusAuditLogGroup.node
        .defaultChild as logs.CfnLogGroup;
    cfnOrchestrationBusAuditLogGroup.resourcePolicyDocument = new iam.PolicyDocument({
        statements: [
            new iam.PolicyStatement({
                sid: "OrchestrationBusAuditRuleWrite",
                effect: iam.Effect.ALLOW,
                principals: [Service("EVENTS").Principal],
                actions: ["logs:CreateLogStream", "logs:PutLogEvents"],
                resources: [`${orchestrationBusAuditLogGroupArn}:*`],
                conditions: {
                    StringEquals: { "aws:SourceAccount": auditStack.account },
                    ArnLike: {
                        "aws:SourceArn": auditStack.formatArn({
                            service: "events",
                            resource: "rule",
                            resourceName: `${orchestrationBusName}/*`,
                        }),
                    },
                },
            }),
        ],
    });

    orchestrationBusAuditRule.addTarget({
        bind: (): events.RuleTargetConfig => ({ arn: orchestrationBusAuditLogGroupArn }),
    });

    // Externally owned pipeline bridges publish registration events onto this bus. IAM accepts no
    // wildcard in a Principal and binds an exact role principal to that role's unique id (a bridge role
    // recreated on its side would be silently denied), so the bridge account root is the principal
    // carrying an aws:PrincipalArn condition on the operator-declared role ARN pattern — the condition
    // is the grant. The same bus carries the deployment's own file-upload trigger events, so the grant
    // is further bound to the one detail-type a bridge may publish and to the per-execution source
    // pipelines register under (eventSourcePrefix.execution.<id>.pipeline.<id>); a listed role cannot
    // start a workflow or publish under the deployment's own trigger source. One statement per entry;
    // no entries, no policy resource.
    const externalPipelineBridges = config.app.pipelines.externalPipelineBridges ?? [];
    externalPipelineBridges.forEach((bridge, index) => {
        orchestrationBus.addToResourcePolicy(
            new iam.PolicyStatement({
                sid: `ExternalPipelineBridge${index}`,
                effect: iam.Effect.ALLOW,
                principals: [
                    new iam.ArnPrincipal(`arn:${Partition()}:iam::${bridge.accountId}:root`),
                ],
                actions: ["events:PutEvents"],
                resources: [orchestrationBus.eventBusArn],
                conditions: {
                    StringEquals: { "events:detail-type": [PIPELINE_REGISTER_DETAIL_TYPE] },
                    StringLike: {
                        "aws:PrincipalArn": [bridge.roleArnPattern],
                        "events:source": [`${eventSourcePrefix}.execution.*.pipeline.*`],
                    },
                },
            })
        );
    });

    const assetAuxiliaryBucket = new s3.Bucket(scope, "AssetAuxiliaryBucket", {
        ...s3DefaultProps,
        // The auxiliary bucket follows the effective default asset bucket (#1610): the backend
        // presigns its URLs for the accelerate host exactly when that bucket is accelerated.
        ...(Config.effectiveDefaultBucketAccelerated(config.app.assetBuckets)
            ? { transferAcceleration: true }
            : {}),
        cors: [
            {
                allowedOrigins: ["*"],
                allowedHeaders: ["*"],
                allowedMethods: [
                    s3.HttpMethods.GET,
                    s3.HttpMethods.PUT,
                    s3.HttpMethods.POST,
                    s3.HttpMethods.HEAD,
                ],
                exposedHeaders: ["ETag"],
            },
        ],
        lifecycleRules: [
            {
                enabled: true,
                abortIncompleteMultipartUploadAfter: Duration.days(14),
            },
            // The asset export service's staged payloads (vams.assetExports/<databaseId>/<assetId>/
            // <id>.json), one per export response too large to return inline. The service never
            // deletes one: the client reads it through a presigned URL, possibly more than once, until
            // the URL expires. The expiry outlives the longest lifetime a presigned URL can have, so it
            // never removes a payload a live URL still points at. The bucket is versioned, so the
            // expiry only writes a delete marker: the noncurrent expiry reclaims the storage, and the
            // expired delete markers go with it. The abort rule above covers the prefix too. The
            // prefix carries a dot, which no database ID can, so these rules never reach the preview
            // and viewer data keyed under {databaseId}/. Always on, because the export API always is.
            {
                enabled: true,
                prefix: Config.ASSET_EXPORT_STAGING_PREFIX,
                expiration: Duration.days(Config.ASSET_EXPORT_STAGING_EXPIRATION_DAYS),
                noncurrentVersionExpiration: Duration.days(1),
            },
            {
                enabled: true,
                prefix: Config.ASSET_EXPORT_STAGING_PREFIX,
                expiredObjectDeleteMarker: true,
            },
            // The video SOP/BOM pipeline's scratch objects (pipelines/<pipelineId>/<executionId>/...:
            // definition document, extracted audio, Transcribe output, analysis artefacts). A run deletes
            // its own on success and its pipelineEnd Lambda deletes them on failure; the objects a
            // crashed run leaves behind expire here. The bucket is versioned, so a delete only writes a
            // delete marker: the noncurrent expiry is what reclaims the storage, and the expired
            // delete markers go with it. Other pipelines' working prefixes are untouched. A lifecycle
            // filter takes a literal prefix, so these rules cover runs under the registered pipeline id
            // only; a workflow step with its own jobName writes under pipelines/<jobName>/, which no rule
            // here expires.
            ...(config.app.pipelines.useGenAiVideoSopBom?.enabled
                ? [
                      {
                          enabled: true,
                          prefix: "pipelines/genai-video-sop-bom/",
                          expiration: Duration.days(30),
                          noncurrentVersionExpiration: Duration.days(1),
                      },
                      {
                          enabled: true,
                          prefix: "pipelines/genai-video-sop-bom/",
                          expiredObjectDeleteMarker: true,
                      },
                  ]
                : []),
            // The RapidPipeline EKS run-ended markers, one empty object per Kubernetes job, written by
            // the pipeline's handler when a run ends. A marker only has to outlive a job-create
            // invocation still running when it is written (the handler's 15-minute timeout), and the
            // handler never deletes one, so a day is ample. Noncurrent versions and expired delete
            // markers go with it, as above.
            ...(config.app.pipelines.useRapidPipeline.useEks.enabled
                ? [
                      {
                          enabled: true,
                          prefix: "pipelines/rapid-pipeline-eks/run-ended/",
                          expiration: Duration.days(1),
                          noncurrentVersionExpiration: Duration.days(1),
                      },
                      {
                          enabled: true,
                          prefix: "pipelines/rapid-pipeline-eks/run-ended/",
                          expiredObjectDeleteMarker: true,
                      },
                      // The run-jobs records, one empty object per job name the handler builds, kept
                      // under the execution's name. The cleanup after a stopped execution reads them
                      // at most the state machine timeout (6 hours), an hour of EventBridge delivery
                      // and an hour of Lambda's asynchronous retries (both pinned in the RapidPipeline
                      // EKS construct) after they are written, so a day is ample here too.
                      {
                          enabled: true,
                          prefix: "pipelines/rapid-pipeline-eks/run-jobs/",
                          expiration: Duration.days(1),
                          noncurrentVersionExpiration: Duration.days(1),
                      },
                      {
                          enabled: true,
                          prefix: "pipelines/rapid-pipeline-eks/run-jobs/",
                          expiredObjectDeleteMarker: true,
                      },
                  ]
                : []),
            // The ModelOps staged inputs: a copy of a non-current input version, which the
            // third-party handler reads because it cannot take a version. The pipeline's
            // pipelineEnd deletes every version of the copy when the run ends; a copy a crashed run
            // leaves expires here. The handler reads it within the state machine's 5-hour timeout,
            // so a day is ample. Noncurrent versions and expired delete markers go with it, as above.
            ...(config.app.pipelines.useModelOps?.enabled
                ? [
                      {
                          enabled: true,
                          prefix: Config.MODELOPS_STAGED_INPUT_PREFIX,
                          expiration: Duration.days(1),
                          noncurrentVersionExpiration: Duration.days(1),
                      },
                      {
                          enabled: true,
                          prefix: Config.MODELOPS_STAGED_INPUT_PREFIX,
                          expiredObjectDeleteMarker: true,
                      },
                  ]
                : []),
            // Download as Zip archives and their manifests
            // (vams.preparedDownloads/<databaseId>/<assetId>/<userHash>/<requestId>/), expired after
            // ZIP_DOWNLOAD_RETENTION_DAYS (7). Deployed whatever app.pipelines.useZipDownloads.enabled says, so turning the
            // feature off never orphans an archive. Any incomplete upload under the prefix is aborted
            // after a day (the bucket-wide rule above waits 14): the backstop for an upload a cancelled
            // or failed job left open that neither the read-time reconcile nor the delayed sweep
            // aborted (no terminal callback finalizes a job). Every other auxiliary object lives under
            // <databaseId>/, and a database id has no dot, so these rules never match a database's data.
            {
                id: "PreparedDownloadsExpiration",
                enabled: true,
                prefix: PREPARED_DOWNLOADS_PREFIX,
                expiration: Duration.days(ZIP_DOWNLOAD_RETENTION_DAYS),
                noncurrentVersionExpiration: Duration.days(1),
                abortIncompleteMultipartUploadAfter: Duration.days(1),
            },
            {
                id: "PreparedDownloadsDeleteMarkers",
                enabled: true,
                prefix: PREPARED_DOWNLOADS_PREFIX,
                expiredObjectDeleteMarker: true,
            },
        ],
        serverAccessLogsBucket: accessLogsBucket,
        serverAccessLogsPrefix: "assetAuxiliary-bucket-logs/",
    });
    requireTLSAndAdditionalPolicyAddToResourcePolicy(assetAuxiliaryBucket, config);
    addPresignedUrlNetworkRestrictionsToBucketPolicy(
        assetAuxiliaryBucket,
        config.app.assetBuckets.presignedUrlNetworkRestrictions
    );

    const artefactsBucket = new s3.Bucket(scope, "ArtefactsBucket", {
        ...s3DefaultProps,
        serverAccessLogsBucket: accessLogsBucket,
        serverAccessLogsPrefix: "artefacts-bucket-logs/",
    });
    requireTLSAndAdditionalPolicyAddToResourcePolicy(artefactsBucket, config);

    new s3deployment.BucketDeployment(scope, "DeployArtefacts", {
        sources: [s3deployment.Source.asset("./lib/artefacts")],
        destinationBucket: artefactsBucket,
        // This deployment owns the bucket root and prunes anything absent from ./lib/artefacts. The
        // pipeline schema bundles live in the same bucket under vamsSchema/, uploaded by a separate
        // per-registration deployment, so they are excluded from the prune — otherwise refreshing an
        // artefact deletes every bundle while the registration resources still expect to read them.
        // addon/ is reserved for the trees the add-on stacks upload under addon/<addon>/, and is
        // excluded for the same reason.
        exclude: ["vamsSchema/*", "addon/*"],
    });

    //S3 Buckets handling for assets
    const s3AssetBucketsStorageTable = new dynamodb.Table(scope, "S3AssetBucketsStorageTable", {
        ...dynamodbDefaultProps,
        partitionKey: {
            name: "bucketId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "bucketName:baseAssetsPrefix",
            type: dynamodb.AttributeType.STRING,
        },
        //Columns: bucketName, baseAssetsPrefix, isVersioningEnabled
    });

    s3AssetBucketsStorageTable.addGlobalSecondaryIndex({
        indexName: "bucketNameGSI",
        partitionKey: {
            name: "bucketName",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "baseAssetsPrefix",
            type: dynamodb.AttributeType.STRING,
        },
    });

    // Legacy comment table (V1, keyed by assetId alone) — kept as the source of the v2.6 to v2.7
    // commentSubscriptionKeys migration step, not used by Lambda handlers
    const commentStorageTableV1 = new dynamodb.Table(scope, "CommentStorageTable", {
        ...dynamodbDefaultProps,
        partitionKey: {
            name: "assetId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "assetVersionId:commentId",
            type: dynamodb.AttributeType.STRING,
        },
    });

    // Comments of one asset, keyed by its database and asset id. A soft-deleted comment moves to the
    // "<databaseId>:<assetId>#deleted" partition. The comment's target (the asset version today) is
    // an attribute, listed through the local secondary index; an LSI can only be defined when the
    // table is created.
    const commentStorageTable = new dynamodb.Table(scope, "CommentStorageTableV2", {
        ...dynamodbDefaultProps,
        partitionKey: {
            name: "databaseId:assetId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "commentId",
            type: dynamodb.AttributeType.STRING,
        },
    });

    commentStorageTable.addLocalSecondaryIndex({
        indexName: "AssetVersionIdLSI",
        sortKey: {
            name: "assetVersionId",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    const appFeatureEnabledStorageTable = new dynamodb.Table(
        scope,
        "AppFeatureEnabledStorageTable",
        {
            ...dynamodbDefaultProps,
            partitionKey: {
                name: "featureName",
                type: dynamodb.AttributeType.STRING,
            },
        }
    );

    const assetStorageTable = new dynamodb.Table(scope, "AssetStorageTable", {
        ...dynamodbDefaultProps,
        partitionKey: {
            name: "databaseId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "assetId",
            type: dynamodb.AttributeType.STRING,
        },
        // Both images: the stream relay (handlers/indexing/snsQueuing.py) flags a MODIFY that changed only the
        // compliance provenance stamp so the asset indexers skip it (common/assetProvenance.py).
        stream: dynamodb.StreamViewType.NEW_AND_OLD_IMAGES,
    });

    assetStorageTable.addGlobalSecondaryIndex({
        indexName: ASSET_BUCKET_ID_INDEX,
        partitionKey: {
            name: "bucketId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "assetId",
            type: dynamodb.AttributeType.STRING,
        },
    });

    // Create a custom resource to populate the S3AssetBucketsStorageTable with bucket information.
    // Pass the newly created bucket as a dependency if we created one, and the asset table, whose
    // bucketId index tells which of two rows for one registration assets reference.
    const newlyCreatedBucket = assetBucket
        ? assetBucket instanceof s3.Bucket
            ? assetBucket
            : undefined
        : undefined;
    createPopulateS3AssetBucketsTableCustomResource(
        scope,
        ASSET_BUCKETS_TABLE_POPULATOR_ID,
        s3AssetBucketsStorageTable,
        newlyCreatedBucket,
        { table: assetStorageTable, bucketIdIndexName: ASSET_BUCKET_ID_INDEX }
    );

    assetStorageTable.addGlobalSecondaryIndex({
        indexName: "assetIdGSI",
        partitionKey: {
            name: "assetId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "databaseId",
            type: dynamodb.AttributeType.STRING,
        },
    });

    // Asset rows by bucket name and stored location (backend/backend/common/assetLocations.py)
    assetStorageTable.addGlobalSecondaryIndex({
        indexName: ASSET_LOCATION_INDEX,
        partitionKey: {
            name: "locationBucket",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "locationKey",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.INCLUDE,
        nonKeyAttributes: ["bucketId"],
    });

    const databaseStorageTable = new dynamodb.Table(scope, "DatabaseStorageTable", {
        ...dynamodbDefaultProps,
        partitionKey: {
            name: "databaseId",
            type: dynamodb.AttributeType.STRING,
        },
        stream: dynamodb.StreamViewType.NEW_IMAGE,
    });

    const pipelineStorageTable = new dynamodb.Table(scope, "PipelineStorageTable", {
        ...dynamodbDefaultProps,
        partitionKey: {
            name: "databaseId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "pipelineId",
            type: dynamodb.AttributeType.STRING,
        },
    });

    const workflowStorageTable = new dynamodb.Table(scope, "WorkflowStorageTable", {
        ...dynamodbDefaultProps,
        partitionKey: {
            name: "databaseId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "workflowId",
            type: dynamodb.AttributeType.STRING,
        },
    });

    // ----------------------------------------------------------------------
    // Pipeline + Workflow Storage Overhaul (V2 data model).
    // Pipelines and workflows are database-scoped: the partition key is the
    // databaseId and the sort key is the entity id, so (databaseId, id) is unique
    // even when an id is overridden to a known value, and a database's entities
    // list with a native Query. Templates, the template tag schema, triggers, and
    // the output-asset execution index hang off these entities. All tables follow
    // the shared dynamodbDefaultProps (RETAIN, KMS, PITR, auto-named).
    // ----------------------------------------------------------------------

    const pipelineStorageTableV2 = new dynamodb.Table(scope, "PipelineStorageTableV2", {
        ...dynamodbDefaultProps,
        partitionKey: { name: "databaseId", type: dynamodb.AttributeType.STRING },
        sortKey: { name: "pipelineId", type: dynamodb.AttributeType.STRING },
    });
    // List not-archived pipelines within a database ordered by last modified.
    pipelineStorageTableV2.addGlobalSecondaryIndex({
        indexName: "PipelinesByDatabaseGSI",
        partitionKey: { name: "databaseId", type: dynamodb.AttributeType.STRING },
        sortKey: { name: "dateModified", type: dynamodb.AttributeType.STRING },
        projectionType: dynamodb.ProjectionType.ALL,
    });
    // List a database's pipelines within a category.
    pipelineStorageTableV2.addGlobalSecondaryIndex({
        indexName: "PipelinesByCategoryGSI",
        partitionKey: { name: "databaseId:category", type: dynamodb.AttributeType.STRING },
        sortKey: { name: "pipelineId", type: dynamodb.AttributeType.STRING },
        projectionType: dynamodb.ProjectionType.ALL,
    });
    // Global (cross-database) pipeline list: constant partition + dateModified, so the "all
    // pipelines" list is a single query instead of a table scan.
    pipelineStorageTableV2.addGlobalSecondaryIndex({
        indexName: "PipelinesByDateGSI",
        partitionKey: { name: "allListPartition", type: dynamodb.AttributeType.STRING },
        sortKey: { name: "dateModified", type: dynamodb.AttributeType.STRING },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    // One row per (pipeline, template). Composite PK matches the pipeline table so a
    // database-scoped pipeline's templates are unambiguous; SK is the template id.
    const pipelineTemplatesStorageTable = new dynamodb.Table(
        scope,
        "PipelineTemplatesStorageTable",
        {
            ...dynamodbDefaultProps,
            partitionKey: {
                name: "pipelineDatabaseId:pipelineId",
                type: dynamodb.AttributeType.STRING,
            },
            sortKey: { name: "templateId", type: dynamodb.AttributeType.STRING },
        }
    );

    // One row per template holding its tag-field definitions inline as a JSON string
    // (mirrors MetadataSchemaStorageTableV2: UUID PK + composite owner SK + owner GSI).
    // Kept separate from the template row so a lengthy tag schema does not consume the
    // template row's size budget.
    const pipelineTemplateTagSchemaStorageTable = new dynamodb.Table(
        scope,
        "PipelineTemplateTagSchemaStorageTable",
        {
            ...dynamodbDefaultProps,
            partitionKey: { name: "tagSchemaId", type: dynamodb.AttributeType.STRING },
            sortKey: {
                name: "pipelineDatabaseId:pipelineId:templateId",
                type: dynamodb.AttributeType.STRING,
            },
        }
    );
    // Resolve a template's tag schema by its owner composite key.
    pipelineTemplateTagSchemaStorageTable.addGlobalSecondaryIndex({
        indexName: "TagSchemaByTemplateGSI",
        partitionKey: {
            name: "pipelineDatabaseId:pipelineId:templateId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: { name: "tagSchemaId", type: dynamodb.AttributeType.STRING },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    const workflowStorageTableV2 = new dynamodb.Table(scope, "WorkflowStorageTableV2", {
        ...dynamodbDefaultProps,
        partitionKey: { name: "databaseId", type: dynamodb.AttributeType.STRING },
        sortKey: { name: "workflowId", type: dynamodb.AttributeType.STRING },
    });
    workflowStorageTableV2.addGlobalSecondaryIndex({
        indexName: "WorkflowsByDatabaseGSI",
        partitionKey: { name: "databaseId", type: dynamodb.AttributeType.STRING },
        sortKey: { name: "dateModified", type: dynamodb.AttributeType.STRING },
        projectionType: dynamodb.ProjectionType.ALL,
    });
    workflowStorageTableV2.addGlobalSecondaryIndex({
        indexName: "WorkflowsByCategoryGSI",
        partitionKey: { name: "databaseId:category", type: dynamodb.AttributeType.STRING },
        sortKey: { name: "workflowId", type: dynamodb.AttributeType.STRING },
        projectionType: dynamodb.ProjectionType.ALL,
    });
    // Global (cross-database) workflow list: constant partition + dateModified, so the "all
    // workflows" list is a single query instead of a table scan.
    workflowStorageTableV2.addGlobalSecondaryIndex({
        indexName: "WorkflowsByDateGSI",
        partitionKey: { name: "allListPartition", type: dynamodb.AttributeType.STRING },
        sortKey: { name: "dateModified", type: dynamodb.AttributeType.STRING },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    // One row per (workflow, trigger). Composite PK matches the workflow table; SK is the trigger type
    // for a workflow's FIRST trigger of that type, or "type#triggerId" for an additional one — a
    // workflow may carry several triggers of one type, each with its own file filters and default
    // templates. A by-type GSI lets the upload dispatcher find candidate workflows without scanning;
    // file-filter evaluation runs after the lookup.
    const workflowTriggersStorageTable = new dynamodb.Table(scope, "WorkflowTriggersStorageTable", {
        ...dynamodbDefaultProps,
        partitionKey: {
            name: "workflowDatabaseId:workflowId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: { name: "triggerType", type: dynamodb.AttributeType.STRING },
    });
    // Partitioned on triggerBaseType — the BARE type, carried separately from the sort key. A lookup by
    // type is an exact match, so a suffixed sort-key value ("fileUpload#7f3a91") would land in its own
    // partition and that trigger would never fire.
    //
    // Named ByBaseType rather than keying on the sort key because DynamoDB cannot change an existing
    // index's key schema: CloudFormation rejects it outright with "Cannot update GSI's properties other
    // than Provisioned Throughput ... You can create a new GSI with a different name."
    workflowTriggersStorageTable.addGlobalSecondaryIndex({
        indexName: "TriggersByBaseTypeGSI",
        partitionKey: { name: "triggerBaseType", type: dynamodb.AttributeType.STRING },
        sortKey: {
            name: "workflowDatabaseId:workflowId",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    const workflowExecutionsStorageTable = new dynamodb.Table(
        scope,
        "WorkflowExecutionsStorageTable",
        {
            ...dynamodbDefaultProps,
            partitionKey: {
                name: "databaseId:assetId",
                type: dynamodb.AttributeType.STRING,
            },
            sortKey: {
                name: "executionId",
                type: dynamodb.AttributeType.STRING,
            },
        }
    );

    workflowExecutionsStorageTable.addLocalSecondaryIndex({
        indexName: "WorkflowLSI",
        sortKey: {
            name: "workflowDatabaseId:workflowId",
            type: dynamodb.AttributeType.STRING,
        },
    });

    workflowExecutionsStorageTable.addGlobalSecondaryIndex({
        indexName: "WorkflowGSI",
        partitionKey: {
            name: "workflowDatabaseId:workflowId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "executionId",
            type: dynamodb.AttributeType.STRING,
        },
    });

    workflowExecutionsStorageTable.addGlobalSecondaryIndex({
        indexName: "ExecutionIdGSI",
        partitionKey: {
            name: "workflowId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "executionId",
            type: dynamodb.AttributeType.STRING,
        },
    });

    // ----------------------------------------------------------------------
    // Workflow Execution Storage Overhaul (V2 data model).
    // Executions are workflow-keyed; asset/database linkage lives in the
    // workflow/pipeline input tables. The legacy WorkflowExecutionsStorageTable
    // above is retained intact as the migration source.
    // ----------------------------------------------------------------------

    const workflowExecutionsStorageTableV2 = new dynamodb.Table(
        scope,
        "WorkflowExecutionsStorageTableV2",
        {
            ...dynamodbDefaultProps,
            partitionKey: { name: "workflowExecutionId", type: dynamodb.AttributeType.STRING },
            sortKey: {
                name: "workflowDatabaseId:workflowId",
                type: dynamodb.AttributeType.STRING,
            },
        }
    );
    workflowExecutionsStorageTableV2.addGlobalSecondaryIndex({
        indexName: "WorkflowExecutionsByWorkflowGSI",
        partitionKey: {
            name: "workflowDatabaseId:workflowId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: { name: "executionStartDate", type: dynamodb.AttributeType.STRING },
        projectionType: dynamodb.ProjectionType.ALL,
    });
    // Sparse GSI over executionGroupId (present only on grouped executions), so abort-by-group can
    // enumerate every active execution in a group without scanning the table.
    workflowExecutionsStorageTableV2.addGlobalSecondaryIndex({
        indexName: "WorkflowExecutionsByGroupGSI",
        partitionKey: { name: "executionGroupId", type: dynamodb.AttributeType.STRING },
        sortKey: { name: "executionStartDate", type: dynamodb.AttributeType.STRING },
        projectionType: dynamodb.ProjectionType.ALL,
    });
    // Global newest-first listing GSI. Every main row carries a constant partition attribute
    // (allListPartition = "execution") with executionStartDate as the sort key, so the global
    // executions list is a single QUERY (ScanIndexForward=false) bounded by a filterStartDate
    // key-condition
    workflowExecutionsStorageTableV2.addGlobalSecondaryIndex({
        indexName: "WorkflowExecutionsByDateGSI",
        partitionKey: { name: "allListPartition", type: dynamodb.AttributeType.STRING },
        sortKey: { name: "executionStartDate", type: dynamodb.AttributeType.STRING },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    const pipelineExecutionsStorageTable = new dynamodb.Table(
        scope,
        "PipelineExecutionsStorageTable",
        {
            ...dynamodbDefaultProps,
            partitionKey: { name: "pipelineExecutionId", type: dynamodb.AttributeType.STRING },
            sortKey: { name: "workflowExecutionId", type: dynamodb.AttributeType.STRING },
        }
    );
    pipelineExecutionsStorageTable.addGlobalSecondaryIndex({
        indexName: "PipelineExecByWorkflowExecGSI",
        partitionKey: { name: "workflowExecutionId", type: dynamodb.AttributeType.STRING },
        sortKey: { name: "pipelineDatabaseId:pipelineId", type: dynamodb.AttributeType.STRING },
        projectionType: dynamodb.ProjectionType.ALL,
    });
    pipelineExecutionsStorageTable.addGlobalSecondaryIndex({
        indexName: "PipelineExecChainGSI",
        partitionKey: { name: "workflowExecutionId", type: dynamodb.AttributeType.STRING },
        sortKey: { name: "from_pipeline_execution_id", type: dynamodb.AttributeType.STRING },
        projectionType: dynamodb.ProjectionType.ALL,
    });
    pipelineExecutionsStorageTable.addGlobalSecondaryIndex({
        indexName: "PipelineExecEndStateGSI",
        partitionKey: { name: "workflowExecutionId", type: dynamodb.AttributeType.STRING },
        sortKey: { name: "endStatePipeline", type: dynamodb.AttributeType.STRING },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    const pipelineExecutionInputFilesStorageTable = new dynamodb.Table(
        scope,
        "PipelineExecutionInputFilesStorageTable",
        {
            ...dynamodbDefaultProps,
            partitionKey: { name: "pipelineExecutionId", type: dynamodb.AttributeType.STRING },
            sortKey: {
                name: "databaseId:assetId:inputAssetFileKey",
                type: dynamodb.AttributeType.STRING,
            },
        }
    );
    pipelineExecutionInputFilesStorageTable.addGlobalSecondaryIndex({
        indexName: "InputFilesByAssetGSI",
        partitionKey: { name: "databaseId:assetId", type: dynamodb.AttributeType.STRING },
        sortKey: { name: "pipelineExecutionId", type: dynamodb.AttributeType.STRING },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    const pipelineExecutionInputMetadataStorageTable = new dynamodb.Table(
        scope,
        "PipelineExecutionInputMetadataStorageTable",
        {
            ...dynamodbDefaultProps,
            partitionKey: { name: "pipelineExecutionId", type: dynamodb.AttributeType.STRING },
            sortKey: {
                name: "databaseId:assetId:filePath",
                type: dynamodb.AttributeType.STRING,
            },
        }
    );

    const pipelineExecutionInputConfigurationStorageTable = new dynamodb.Table(
        scope,
        "PipelineExecutionInputConfigurationStorageTable",
        {
            ...dynamodbDefaultProps,
            partitionKey: { name: "pipelineExecutionId", type: dynamodb.AttributeType.STRING },
            sortKey: { name: "recordType", type: dynamodb.AttributeType.STRING },
        }
    );

    const pipelineExecutionOutputFilesStorageTable = new dynamodb.Table(
        scope,
        "PipelineExecutionOutputFilesStorageTable",
        {
            ...dynamodbDefaultProps,
            partitionKey: { name: "pipelineExecutionId", type: dynamodb.AttributeType.STRING },
            sortKey: {
                name: "fileType:relativeFilePath",
                type: dynamodb.AttributeType.STRING,
            },
        }
    );

    const pipelineExecutionOutputMetadataStorageTable = new dynamodb.Table(
        scope,
        "PipelineExecutionOutputMetadataStorageTable",
        {
            ...dynamodbDefaultProps,
            partitionKey: { name: "pipelineExecutionId", type: dynamodb.AttributeType.STRING },
            sortKey: {
                name: "targetFilePath:metadataKey",
                type: dynamodb.AttributeType.STRING,
            },
        }
    );

    const pipelineExecutionOutputResultsStorageTable = new dynamodb.Table(
        scope,
        "PipelineExecutionOutputResultsStorageTable",
        {
            ...dynamodbDefaultProps,
            partitionKey: { name: "pipelineExecutionId", type: dynamodb.AttributeType.STRING },
            sortKey: { name: "relativeFilePath", type: dynamodb.AttributeType.STRING },
        }
    );

    const pipelineExecutionLogsStorageTable = new dynamodb.Table(
        scope,
        "PipelineExecutionLogsStorageTable",
        {
            ...dynamodbDefaultProps,
            partitionKey: { name: "pipelineExecutionId", type: dynamodb.AttributeType.STRING },
            sortKey: { name: "logType", type: dynamodb.AttributeType.STRING },
        }
    );

    const workflowExecutionInputsStorageTable = new dynamodb.Table(
        scope,
        "WorkflowExecutionInputsStorageTable",
        {
            ...dynamodbDefaultProps,
            partitionKey: { name: "workflowExecutionId", type: dynamodb.AttributeType.STRING },
            sortKey: {
                name: "databaseId:assetId:inputAssetFileKey",
                type: dynamodb.AttributeType.STRING,
            },
        }
    );
    workflowExecutionInputsStorageTable.addGlobalSecondaryIndex({
        indexName: "WorkflowExecInputsByAssetGSI",
        partitionKey: { name: "databaseId:assetId", type: dynamodb.AttributeType.STRING },
        sortKey: { name: "executionStartDate", type: dynamodb.AttributeType.STRING },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    const workflowExecutionConfigurationStorageTable = new dynamodb.Table(
        scope,
        "WorkflowExecutionConfigurationStorageTable",
        {
            ...dynamodbDefaultProps,
            partitionKey: { name: "workflowExecutionId", type: dynamodb.AttributeType.STRING },
            sortKey: { name: "recordType", type: dynamodb.AttributeType.STRING },
        }
    );

    // Workflow Execution Locks — one row per lock a running execution holds under its workflow's
    // concurrencyRestriction: perAsset locks the input asset, perInputFile the input file, and
    // perInputFileVersion the exact file version. PK lockKey (`{workflowDatabaseId}:{workflowId}|
    // {scope}|{scopeKey}`); attributes workflowExecutionId, lockScope, acquiredAt, expiresAt. Acquire is a
    // conditional put so two launches racing for one scope cannot both proceed; expiresAt is the TTL
    // attribute (epoch seconds), so a lock whose release path never ran expires on its own. One KEYS_ONLY
    // index on the holder lists the rows one execution holds for its release; no stream.
    const workflowExecutionLocksStorageTable = new dynamodb.Table(
        scope,
        "WorkflowExecutionLocksStorageTable",
        {
            ...dynamodbDefaultProps,
            partitionKey: {
                name: "lockKey",
                type: dynamodb.AttributeType.STRING,
            },
            timeToLiveAttribute: "expiresAt",
        }
    );
    workflowExecutionLocksStorageTable.addGlobalSecondaryIndex({
        indexName: WORKFLOW_EXECUTION_LOCKS_HOLDER_INDEX,
        partitionKey: { name: "workflowExecutionId", type: dynamodb.AttributeType.STRING },
        projectionType: dynamodb.ProjectionType.KEYS_ONLY,
    });

    // Workflow Execution Queue — the run cap and fair queue (backend common/workflows/executionQueue.py). PK lane
    // (user or system), SK sortKey: one COUNTER row per lane (inFlight, queued, vclock), one GROUP# row per
    // fairness group, one Q# row per queued run in promotion order and one RUN# row per running slot. Every
    // change is one TransactWriteItems. expiresAt is the TTL attribute (epoch seconds); no stream, no index.
    //
    // The table stays in the stack whatever app.workflows.executionQueue.enabled says, like the audit log
    // queries table: it is retained on removal, so a table that followed the switch would leave a retained,
    // unreferenced copy behind on every off-and-on cycle. It is empty and costs nothing idle (on-demand).
    // Only the promoter, the rules, the grants, the queue environment and the SSM table-name parameter follow
    // the switch, so with the queue off no function can reach it.
    const workflowExecutionQueueStorageTable = new dynamodb.Table(
        scope,
        "WorkflowExecutionQueueStorageTable",
        {
            ...dynamodbDefaultProps,
            partitionKey: { name: "lane", type: dynamodb.AttributeType.STRING },
            sortKey: { name: "sortKey", type: dynamodb.AttributeType.STRING },
            timeToLiveAttribute: "expiresAt",
        }
    );

    // Large Object Copy Jobs — the large object copy engine's state. One row per copy job (PK jobId:
    // `{executionId or uploadId}#{hash of the relative key}`): status, the destination multipart upload
    // id, the planned part size and count, the job's Step Functions execution ARN and its outcome. One
    // row per workflow ingestion batch (PK `batch#{executionId}`): the number of jobs it waits on, the
    // number that finished, the waiting state's task token and the finalize context. expiresAt is the TTL
    // attribute (epoch seconds, 30 days after a row's last write). The index on workflowExecutionId lists
    // an execution's jobs for its finalize step and for the abort and error paths, which stop them.
    const largeObjectCopyJobsStorageTable = new dynamodb.Table(
        scope,
        "LargeObjectCopyJobsStorageTable",
        {
            ...dynamodbDefaultProps,
            partitionKey: {
                name: "jobId",
                type: dynamodb.AttributeType.STRING,
            },
            timeToLiveAttribute: "expiresAt",
        }
    );
    largeObjectCopyJobsStorageTable.addGlobalSecondaryIndex({
        indexName: LARGE_OBJECT_COPY_JOBS_EXECUTION_INDEX,
        partitionKey: { name: "workflowExecutionId", type: dynamodb.AttributeType.STRING },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    // Zip Download Requests — Download as Zip jobs, one row per job, owned by the user who asked for it
    // (PK userId = the authenticated caller, SK requestId = time-sortable id, so a reverse query lists
    // newest first). UserAssetIndex (PK userAssetKey = `userId#databaseId#assetId`) lists one user's
    // jobs for one asset; AssetIndex (PK assetKey = `databaseId#assetId`) lists every user's jobs for one
    // asset (the Download Queue's shared view; written on each job from creation). expiresAt (epoch seconds) is the TTL: createdAt + ZIP_DOWNLOAD_RETENTION_DAYS (7),
    // the same retention as the vams.preparedDownloads/ lifecycle rule. Deployed whether or not the feature
    // is enabled, so turning it off leaves existing jobs readable until they expire.
    const zipDownloadRequestsStorageTable = new dynamodb.Table(
        scope,
        "ZipDownloadRequestsStorageTable",
        {
            ...dynamodbDefaultProps,
            partitionKey: { name: "userId", type: dynamodb.AttributeType.STRING },
            sortKey: { name: "requestId", type: dynamodb.AttributeType.STRING },
            timeToLiveAttribute: "expiresAt",
        }
    );
    zipDownloadRequestsStorageTable.addGlobalSecondaryIndex({
        indexName: ZIP_DOWNLOAD_USER_ASSET_INDEX,
        partitionKey: { name: "userAssetKey", type: dynamodb.AttributeType.STRING },
        sortKey: { name: "requestId", type: dynamodb.AttributeType.STRING },
        projectionType: dynamodb.ProjectionType.ALL,
    });
    // Added to an existing table in place (one GSI per table update; never add a second index in the
    // same release as this one).
    zipDownloadRequestsStorageTable.addGlobalSecondaryIndex({
        indexName: ZIP_DOWNLOAD_ASSET_INDEX,
        partitionKey: { name: "assetKey", type: dynamodb.AttributeType.STRING },
        sortKey: { name: "requestId", type: dynamodb.AttributeType.STRING },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    // Audit Log Queries — one row per audit log search (PK queryId, a UUID the service generates; the owner
    // is the userId attribute). Holds the validated filters, the CloudWatch Logs Insights query id, the
    // status, the deadline and the poll lease. OpenQueriesIndex (PK openKey = "open") is sparse: a row is
    // in it only while its search holds a concurrency slot, so counting the index counts the open
    // searches against app.auditLogging.search.maxConcurrentQueries. expiresAt (epoch seconds) is the TTL,
    // app.auditLogging.search.handleRetentionMinutes after the last use of the search (the service writes
    // it and treats a row past it as not found). The row also holds the contains terms of a search until
    // the search is stopped or exported. The Lambda and routes that use it are built only when
    // app.auditLogging.search.enabled is true (the default); access is decided by authorization. Encrypted with the shared CMK when
    // app.useKmsCmkEncryption is on (dynamodbDefaultProps); removal policy RETAIN like every VAMS table,
    // and auto-named (no explicit tableName), so a retained table never collides with a redeploy.
    //
    // The table stays in the stack whatever app.auditLogging.search.enabled says, like the vector
    // embeddings table. It holds only short-lived handles (TTL), costs nothing idle (on-demand), and
    // keeping it means turning search off and on again reuses it instead of leaving a retained table
    // behind and creating a new one on every cycle. Only the Lambda, routes, grants and the SSM
    // table-name parameter follow the switch.
    const auditLogQueriesStorageTable = new dynamodb.Table(scope, "AuditLogQueriesStorageTable", {
        ...dynamodbDefaultProps,
        partitionKey: { name: "queryId", type: dynamodb.AttributeType.STRING },
        timeToLiveAttribute: "expiresAt",
    });
    auditLogQueriesStorageTable.addGlobalSecondaryIndex({
        indexName: AUDIT_LOG_OPEN_QUERIES_INDEX,
        partitionKey: { name: "openKey", type: dynamodb.AttributeType.STRING },
        sortKey: { name: "createdAtEpoch", type: dynamodb.AttributeType.NUMBER },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    // Resumable upload sessions (#1528). Built only when app.uploadSessions.enabled is true: with it off
    // none of these exist and the asset bucket lifecycle rules keep their values (they depend only on
    // expiryDays, whose default reproduces today's rules).
    //
    // UploadSessionFilesStorageTable: one item per file of a session (PK uploadId = the session id,
    // SK fileId = derived from the normalised relative key). No GSIs: every read is by session. The
    // session head stays in AssetUploadsStorageTable, which gets no index or other change. expiresAt
    // (epoch seconds) is the TTL, the session's logical expiry plus UPLOAD_SESSIONS_TTL_GRACE_DAYS, so a
    // record outlives the cleanup of its S3 state. The stream carries the old image so the cleanup
    // function can abort the multipart upload and delete the staged object of an item DynamoDB removed.
    // Encrypted with the shared CMK when app.useKmsCmkEncryption is on (dynamodbDefaultProps); RETAIN
    // like every VAMS table, auto-named.
    let uploadSessionResources: storageResources["uploadSessions"] = undefined;
    if (Config.isUploadSessionsEnabled(config)) {
        const uploadSessionFilesStorageTable = new dynamodb.Table(
            scope,
            "UploadSessionFilesStorageTable",
            {
                ...dynamodbDefaultProps,
                partitionKey: { name: "uploadId", type: dynamodb.AttributeType.STRING },
                sortKey: { name: "fileId", type: dynamodb.AttributeType.STRING },
                timeToLiveAttribute: "expiresAt",
                stream: dynamodb.StreamViewType.OLD_IMAGE,
            }
        );

        // Dead-letter queues. A message left in one needs an operator: the alarms below signal it and
        // the runbook (docs, troubleshooting) says how to redrive it. Moves are repeat-safe.
        const uploadSessionQueueEncryption = {
            encryption: kmsEncryptionKey
                ? sqs.QueueEncryption.KMS
                : sqs.QueueEncryption.SQS_MANAGED,
            encryptionMasterKey: kmsEncryptionKey,
            enforceSSL: true,
        };
        const uploadSessionFinaliserDlq = new sqs.Queue(scope, "UploadSessionFinaliserDLQ", {
            ...uploadSessionQueueEncryption,
            retentionPeriod: Duration.days(14),
        });
        const uploadSessionStreamCleanupDlq = new sqs.Queue(
            scope,
            "UploadSessionStreamCleanupDLQ",
            {
                ...uploadSessionQueueEncryption,
                retentionPeriod: Duration.days(14),
            }
        );
        NagSuppressions.addResourceSuppressions(
            [uploadSessionFinaliserDlq, uploadSessionStreamCleanupDlq],
            [
                {
                    id: "AwsSolutions-SQS3",
                    reason: "A dead-letter queue is the end of the path: a message here has failed its retries and needs an operator, signalled by the alarm on this queue. A queue behind it would only move the same message.",
                },
            ]
        );
        // Finaliser queue: one message is a work range {uploadId, afterFileId, limit} of staged files to
        // move into their assets (not one message per file, so a 100,000-file session is not 100,000
        // messages). The visibility timeout is six times the 5-minute consumer timeout. Senders are the
        // session routes' Lambda (a later slice) through an identity policy; no EventBridge rule feeds it,
        // so its queue policy holds only the TLS-only deny.
        const uploadSessionFinaliserQueue = new sqs.Queue(scope, "UploadSessionFinaliserQueue", {
            ...uploadSessionQueueEncryption,
            visibilityTimeout: UPLOAD_SESSION_FINALISER_VISIBILITY_TIMEOUT,
            // 4 days (the SQS default). SQS ages a message from its first enqueue, not from the move to the
            // dead-letter queue, so the dead-letter queue (14 days, the SQS maximum) must outlive the source
            // queue: a range dead-lettered at the end of its 4 days still has 10 days for an operator.
            retentionPeriod: UPLOAD_SESSION_FINALISER_QUEUE_RETENTION,
            deadLetterQueue: {
                queue: uploadSessionFinaliserDlq,
                maxReceiveCount: UPLOAD_SESSION_FINALISER_MAX_RECEIVE_COUNT,
            },
        });

        const uploadSessionAlarmBase = `${config.name}-${config.app.baseStackName}-uploadSession`;
        new cloudwatch.Alarm(scope, "UploadSessionFinaliserDlqAlarm", {
            alarmName: `${uploadSessionAlarmBase}FinaliserDLQ`,
            alarmDescription:
                "An upload session move range failed its retries and is in the finaliser dead-letter queue. " +
                "Fix the cause, then redrive the messages to the finaliser queue (a move is safe to repeat).",
            metric: uploadSessionFinaliserDlq.metricApproximateNumberOfMessagesVisible({
                period: Duration.minutes(5),
                statistic: cloudwatch.Stats.MAXIMUM,
            }),
            threshold: 0,
            comparisonOperator: cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            evaluationPeriods: 1,
            treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
        });
        new cloudwatch.Alarm(scope, "UploadSessionFinaliserQueueAgeAlarm", {
            alarmName: `${uploadSessionAlarmBase}FinaliserQueueAge`,
            alarmDescription:
                `The oldest upload session move range has waited more than ${UPLOAD_SESSION_FINALISER_MAX_AGE_ALARM_MINUTES} ` +
                "minutes in the finaliser queue: the consumer is slow, throttled or stopped. Check its errors and " +
                "concurrency (app.uploadSessions.moveMaxConcurrency).",
            metric: uploadSessionFinaliserQueue.metricApproximateAgeOfOldestMessage({
                period: Duration.minutes(5),
                statistic: cloudwatch.Stats.MAXIMUM,
            }),
            threshold: UPLOAD_SESSION_FINALISER_MAX_AGE_ALARM_MINUTES * 60,
            comparisonOperator: cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            evaluationPeriods: 1,
            treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
        });
        new cloudwatch.Alarm(scope, "UploadSessionStreamCleanupDlqAlarm", {
            alarmName: `${uploadSessionAlarmBase}StreamCleanupDLQ`,
            alarmDescription:
                "An upload session record was removed by DynamoDB time to live but its multipart upload or " +
                "staged object could not be cleaned up. The message holds the stream record; abort the " +
                "upload and delete the staged object by hand (runbook: orphan multipart uploads), then delete it.",
            metric: uploadSessionStreamCleanupDlq.metricApproximateNumberOfMessagesVisible({
                period: Duration.minutes(5),
                statistic: cloudwatch.Stats.MAXIMUM,
            }),
            threshold: 0,
            comparisonOperator: cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            evaluationPeriods: 1,
            treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
        });

        // Handles for the other nested stacks. The files table handle is built from the table name (its Ref,
        // already exported for its SSM name) and the stream ARN, so a reading stack formats the table ARN
        // with its own partition, Region and account; the finaliser queue handle is built from the queue
        // ARN, so the URL is derived from it (Arn.split and AWS::URLSuffix). Neither the table ARN nor the
        // queue URL is a second Output (limit in test/api/apiStackCeilings.test.ts). Grants and keys are
        // unchanged.
        uploadSessionResources = {
            filesStorageTable: dynamodb.Table.fromTableAttributes(
                scope,
                "UploadSessionFilesStorageTableHandle",
                {
                    tableName: uploadSessionFilesStorageTable.tableName,
                    tableStreamArn: uploadSessionFilesStorageTable.tableStreamArn,
                    encryptionKey: config.app.useKmsCmkEncryption.enabled
                        ? kmsEncryptionKey
                        : undefined,
                }
            ),
            finaliserQueue: sqs.Queue.fromQueueAttributes(
                scope,
                "UploadSessionFinaliserQueueHandle",
                {
                    queueArn: uploadSessionFinaliserQueue.queueArn,
                    keyArn: kmsEncryptionKey?.keyArn,
                }
            ),
            filesStorageTableNodeId: Names.nodeUniqueId(uploadSessionFilesStorageTable.node),
            finaliserQueueNodeId: Names.nodeUniqueId(uploadSessionFinaliserQueue.node),
            finaliserDlq: uploadSessionFinaliserDlq,
            streamCleanupDlq: uploadSessionStreamCleanupDlq,
        };
    }

    // Executions by OUTPUT asset. An asset's execution history is the union of runs that read it and
    // runs that wrote to it, and the latter cannot be found any other way: a results-only or
    // generate-from-nothing pipeline (inputFileArity 'none') has no input rows at all, so its output
    // target is its only asset association. The partition attribute is written only on configuration
    // rows whose outputLocationType is 'asset', which keeps the index off results-only executions.
    workflowExecutionConfigurationStorageTable.addGlobalSecondaryIndex({
        indexName: "WorkflowExecConfigByOutputAssetGSI", // pragma: allowlist secret
        partitionKey: {
            name: "outputDatabaseId:outputAssetId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: { name: "executionStartDate", type: dynamodb.AttributeType.STRING },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    //old
    const metadataStorageTableLegacy = new dynamodb.Table(scope, "MetadataStorageTable", {
        ...dynamodbDefaultProps,
        partitionKey: {
            name: "databaseId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "assetId",
            type: dynamodb.AttributeType.STRING,
        },
        stream: dynamodb.StreamViewType.NEW_IMAGE,
    });

    const databaseMetadataStorageTable = new dynamodb.Table(
        scope,
        "DatabaseMetadataStorageTableV2",
        {
            ...dynamodbDefaultProps,
            partitionKey: {
                name: "metadataKey",
                type: dynamodb.AttributeType.STRING,
            },
            sortKey: {
                name: "databaseId",
                type: dynamodb.AttributeType.STRING,
            },
            stream: dynamodb.StreamViewType.NEW_IMAGE,
        }
    );

    // GSI for querying by database
    databaseMetadataStorageTable.addGlobalSecondaryIndex({
        indexName: "DatabaseIdIndex",
        partitionKey: {
            name: "databaseId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "metadataKey",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    const assetFileMetadataStorageTable = new dynamodb.Table(
        scope,
        "AssetFileMetadataStorageTableV2",
        {
            ...dynamodbDefaultProps,
            partitionKey: {
                name: "metadataKey",
                type: dynamodb.AttributeType.STRING,
            },
            sortKey: {
                name: "databaseId:assetId:filePath",
                type: dynamodb.AttributeType.STRING,
            },
            // The old image is what a REMOVE record carries: the compliance trigger reads the
            // assets of a deleted row from it (and, for a metadata row, whether a workflow
            // execution deleted it). The stream relay drops it from INSERT and MODIFY records,
            // so their messages are no larger than before.
            stream: dynamodb.StreamViewType.NEW_AND_OLD_IMAGES,
        }
    );

    // GSI for querying by database/asset/file
    assetFileMetadataStorageTable.addGlobalSecondaryIndex({
        indexName: "DatabaseIdAssetIdFilePathIndex",
        partitionKey: {
            name: "databaseId:assetId:filePath",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "metadataKey",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    // GSI for querying all metadata across an asset (without file path)
    assetFileMetadataStorageTable.addGlobalSecondaryIndex({
        indexName: "DatabaseIdAssetIdIndex",
        partitionKey: {
            name: "databaseId:assetId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "metadataKey",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    // Asset File Version History — one record per (file, S3 version) change event.
    // Captures change provenance (who/what/how) stamped as vams-change* S3
    // metadata and ingested by sqsBucketSync. PK is the composite
    // databaseId:assetId:filePath (matching the AssetFileMetadata convention);
    // SK is the S3 VersionId ("null" for non-versioned buckets). The
    // DatabaseIdAssetIdIndex GSI supports "all history for an asset" lookups.
    const assetFileVersionHistoryStorageTable = new dynamodb.Table(
        scope,
        "AssetFileVersionHistoryStorageTable",
        {
            ...dynamodbDefaultProps,
            partitionKey: {
                name: "databaseId:assetId:filePath",
                type: dynamodb.AttributeType.STRING,
            },
            sortKey: {
                name: "versionId",
                type: dynamodb.AttributeType.STRING,
            },
        }
    );

    // GSI for querying all version-history records across an asset.
    assetFileVersionHistoryStorageTable.addGlobalSecondaryIndex({
        indexName: "DatabaseIdAssetIdIndex",
        partitionKey: {
            name: "databaseId:assetId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "versionId",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    // Sparse GSI for resolving which asset file versions a workflow execution produced.
    // Only records carrying changeWorkflowExecutionId (workflow-produced versions) are
    // indexed; direct uploads and other change sources are absent from this index.
    assetFileVersionHistoryStorageTable.addGlobalSecondaryIndex({
        indexName: "WorkflowExecutionIdIndex",
        partitionKey: {
            name: "changeWorkflowExecutionId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "databaseId:assetId:filePath",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    // Asset History — one record per asset lifecycle operation (create, edit,
    // archive, unarchive, permanent delete). PK is the composite
    // databaseId:assetId; SK is the timestamp-prefixed historyRecordId, queried
    // with ScanIndexForward=false for newest-first. Records are permanent and
    // survive asset permanent deletes.
    const assetHistoryStorageTable = new dynamodb.Table(scope, "AssetHistoryStorageTable", {
        ...dynamodbDefaultProps,
        partitionKey: {
            name: "databaseId:assetId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "historyRecordId",
            type: dynamodb.AttributeType.STRING,
        },
    });

    // Sync Tracking Outbound — one record per outbound synchronization of a
    // VAMS object (database, asset, assetFile) to an external system (e.g.
    // Physna, Garnet Framework). PK is the hierarchical object identifier
    // (databaseId | databaseId:assetId | databaseId:assetId:/filePath); SK is
    // the timestamp-prefixed syncRecordId, queried with ScanIndexForward=false
    // for newest-first. Append-only; no stream (the Garnet indexers route
    // stream events by table-name substring and must never see this table).
    const syncTrackingOutboundStorageTable = new dynamodb.Table(
        scope,
        "SyncTrackingOutboundStorageTable",
        {
            ...dynamodbDefaultProps,
            partitionKey: {
                name: "objectId",
                type: dynamodb.AttributeType.STRING,
            },
            sortKey: {
                name: "syncRecordId",
                type: dynamodb.AttributeType.STRING,
            },
        }
    );

    // GSIs for narrowing sync records by database, database+system, and system.
    syncTrackingOutboundStorageTable.addGlobalSecondaryIndex({
        indexName: "DatabaseIdIndex",
        partitionKey: {
            name: "databaseId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "syncRecordId",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.ALL,
    });
    syncTrackingOutboundStorageTable.addGlobalSecondaryIndex({
        indexName: "DatabaseSystemIndex",
        partitionKey: {
            name: "databaseId:systemType:systemUniqueId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "syncRecordId",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.ALL,
    });
    syncTrackingOutboundStorageTable.addGlobalSecondaryIndex({
        indexName: "SystemIndex",
        partitionKey: {
            name: "systemType:systemUniqueId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "syncRecordId",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    const fileAttributeStorageTable = new dynamodb.Table(scope, "FileAttributeStorageTableV2", {
        ...dynamodbDefaultProps,
        partitionKey: {
            name: "attributeKey",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "databaseId:assetId:filePath",
            type: dynamodb.AttributeType.STRING,
        },
        // The old image is what a REMOVE record carries: the compliance trigger reads the
        // assets of a deleted row from it (and, for a metadata row, whether a workflow
        // execution deleted it). The stream relay drops it from INSERT and MODIFY records,
        // so their messages are no larger than before.
        stream: dynamodb.StreamViewType.NEW_AND_OLD_IMAGES,
    });

    // GSI for querying by database/asset/file
    fileAttributeStorageTable.addGlobalSecondaryIndex({
        indexName: "DatabaseIdAssetIdFilePathIndex",
        partitionKey: {
            name: "databaseId:assetId:filePath",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "attributeKey",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    // GSI for querying all attributes across an asset (without file path)
    fileAttributeStorageTable.addGlobalSecondaryIndex({
        indexName: "DatabaseIdAssetIdIndex",
        partitionKey: {
            name: "databaseId:assetId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "attributeKey",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    //Old
    const metadataSchemaStorageTableLegacy = new dynamodb.Table(
        scope,
        "MetadataSchemaStorageTable",
        {
            ...dynamodbDefaultProps,

            partitionKey: {
                name: "databaseId",
                type: dynamodb.AttributeType.STRING,
            },
            sortKey: {
                name: "field",
                type: dynamodb.AttributeType.STRING,
            },
        }
    );

    const metadataSchemaStorageTableV2 = new dynamodb.Table(scope, "MetadataSchemaStorageTableV2", {
        ...dynamodbDefaultProps,

        partitionKey: {
            name: "metadataSchemaId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "databaseId:metadataEntityType",
            type: dynamodb.AttributeType.STRING,
        },
    });

    // GSI for querying by database/metadataEntityType
    metadataSchemaStorageTableV2.addGlobalSecondaryIndex({
        indexName: METADATA_SCHEMA_DATABASE_ENTITY_TYPE_INDEX,
        partitionKey: {
            name: "databaseId:metadataEntityType",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "metadataSchemaId",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    // GSI for querying by metadataEntityType
    metadataSchemaStorageTableV2.addGlobalSecondaryIndex({
        indexName: "MetadataEntityTypeIndex",
        partitionKey: {
            name: "metadataEntityType",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "metadataSchemaId",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    // GSI for querying by database
    metadataSchemaStorageTableV2.addGlobalSecondaryIndex({
        indexName: "DatabaseIdIndex",
        partitionKey: {
            name: "databaseId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "metadataSchemaId",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    const tagStorageTable = new dynamodb.Table(scope, "TagStorageTable", {
        ...dynamodbDefaultProps,
        partitionKey: {
            name: "tagName",
            type: dynamodb.AttributeType.STRING,
        },
    });

    const tagTypeStorageTable = new dynamodb.Table(scope, "TagTypeStorageTable", {
        ...dynamodbDefaultProps,
        partitionKey: {
            name: "tagTypeName",
            type: dynamodb.AttributeType.STRING,
        },
    });

    // Per-database namespaced tag tables (PK=databaseId, "GLOBAL" for global tags).
    const tagStorageTableV2 = new dynamodb.Table(scope, "TagStorageTableV2", {
        ...dynamodbDefaultProps,
        partitionKey: {
            name: "databaseId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "tagName",
            type: dynamodb.AttributeType.STRING,
        },
    });

    // GSI for cross-database lookups by tag name
    tagStorageTableV2.addGlobalSecondaryIndex({
        indexName: "tagNameIndex",
        partitionKey: {
            name: "tagName",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    const tagTypeStorageTableV2 = new dynamodb.Table(scope, "TagTypeStorageTableV2", {
        ...dynamodbDefaultProps,
        partitionKey: {
            name: "databaseId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "tagTypeName",
            type: dynamodb.AttributeType.STRING,
        },
    });

    // GSI for cross-database lookups by tag type name
    tagTypeStorageTableV2.addGlobalSecondaryIndex({
        indexName: "tagTypeNameIndex",
        partitionKey: {
            name: "tagTypeName",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    // Legacy subscription table (V1, entity keyed by its id alone) — kept as the source of the
    // v2.6 to v2.7 commentSubscriptionKeys migration step, not used by Lambda handlers
    const subscriptionsStorageTableV1 = new dynamodb.Table(scope, "SubscriptionsStorageTable", {
        ...dynamodbDefaultProps,
        partitionKey: {
            name: "eventName",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "entityName_entityId",
            type: dynamodb.AttributeType.STRING,
        },
    });

    // Subscriptions keyed by the entity's database and id: "<entityName>:<databaseId>:<entityId>"
    // (entity names and database ids never contain ':'; an asset id may).
    const subscriptionsStorageTable = new dynamodb.Table(scope, "SubscriptionsStorageTableV2", {
        ...dynamodbDefaultProps,
        partitionKey: {
            name: "eventName",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "entityName:databaseId:entityId",
            type: dynamodb.AttributeType.STRING,
        },
    });

    const rolesStorageTable = new dynamodb.Table(scope, "RolesStorageTable", {
        ...dynamodbDefaultProps,
        partitionKey: {
            name: "roleName",
            type: dynamodb.AttributeType.STRING,
        },
    });

    const userRolesStorageTable = new dynamodb.Table(scope, "UserRolesStorageTable", {
        ...dynamodbDefaultProps,
        partitionKey: {
            name: "userId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "roleName",
            type: dynamodb.AttributeType.STRING,
        },
    });

    // User listing GSI. Every user-role row carries a constant partition attribute
    // (allListPartition = "userRole") and a per-user sort attribute (userListKey =
    // "<createdOn>#<userId>", the same on all of a user's rows), so GET /user-roles is a single
    // QUERY per page. A row written without them is left out of the index; the listing Lambda
    // adds the attributes to such rows (backend/common/userRoleListing.py).
    userRolesStorageTable.addGlobalSecondaryIndex({
        indexName: "UserRolesByCreatedOnGSI",
        partitionKey: {
            name: "allListPartition",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "userListKey",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    const userStorageTable = new dynamodb.Table(scope, "UserStorageTable", {
        ...dynamodbDefaultProps,
        partitionKey: {
            name: "userId",
            type: dynamodb.AttributeType.STRING,
        },
    });

    const authEntitiesTable = new dynamodb.Table(scope, "AuthEntitiesTable", {
        ...dynamodbDefaultProps,
        partitionKey: {
            name: "entityType",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "sk",
            type: dynamodb.AttributeType.STRING,
        },
    });

    // New optimized constraints table with GSIs for efficient querying
    const constraintsStorageTable = new dynamodb.Table(scope, "ConstraintsStorageTable", {
        ...dynamodbDefaultProps,
        partitionKey: {
            name: "constraintId",
            type: dynamodb.AttributeType.STRING,
        },
        // No sort key - simple primary key for direct constraint lookups
    });

    // GSI for querying constraints by groupId (role-based permissions)
    constraintsStorageTable.addGlobalSecondaryIndex({
        indexName: "GroupPermissionsIndex",
        partitionKey: {
            name: "groupId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "objectType",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    // GSI for querying constraints by userId (user-specific permissions)
    constraintsStorageTable.addGlobalSecondaryIndex({
        indexName: "UserPermissionsIndex",
        partitionKey: {
            name: "userId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "objectType",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    // GSI for querying constraints by objectType (admin/management queries)
    constraintsStorageTable.addGlobalSecondaryIndex({
        indexName: "ObjectTypeIndex",
        partitionKey: {
            name: "objectType",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "constraintId",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    const assetLinksStorageTableV2 = new dynamodb.Table(scope, "AssetLinksStorageTableV2.2", {
        ...dynamodbDefaultProps,
        partitionKey: {
            name: "assetLinkId",
            type: dynamodb.AttributeType.STRING,
        },
        // The old image is what a REMOVE record carries: the compliance trigger, the search indexer
        // and the Garnet indexer read the assets of a deleted link from it (the table's key names
        // only the link). The stream relay drops it from INSERT and MODIFY records, so their
        // messages are no larger than before.
        stream: dynamodb.StreamViewType.NEW_AND_OLD_IMAGES,
    });

    assetLinksStorageTableV2.addGlobalSecondaryIndex({
        indexName: "fromAssetGSI",
        partitionKey: {
            name: "fromAssetDatabaseId:fromAssetId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "toAssetDatabaseId:toAssetId",
            type: dynamodb.AttributeType.STRING,
        },
    });

    assetLinksStorageTableV2.addGlobalSecondaryIndex({
        indexName: "toAssetGSI",
        partitionKey: {
            name: "toAssetDatabaseId:toAssetId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "fromAssetDatabaseId:fromAssetId",
            type: dynamodb.AttributeType.STRING,
        },
    });

    const assetLinksMetadataStorageTable = new dynamodb.Table(
        scope,
        "AssetLinksMetadataStorageTable",
        {
            ...dynamodbDefaultProps,
            partitionKey: {
                name: "assetLinkId",
                type: dynamodb.AttributeType.STRING,
            },
            sortKey: {
                name: "metadataKey",
                type: dynamodb.AttributeType.STRING,
            },
            // The old image is what a REMOVE record carries: the compliance trigger reads the
            // assets of a deleted row from it (and, for a metadata row, whether a workflow
            // execution deleted it). The stream relay drops it from INSERT and MODIFY records,
            // so their messages are no larger than before.
            stream: dynamodb.StreamViewType.NEW_AND_OLD_IMAGES,
        }
    );

    // Legacy tables (V1) — kept for data migration, not used by Lambda handlers
    const assetFileVersionsStorageTableV1 = new dynamodb.Table(
        scope,
        "AssetFileVersionsStorageTable",
        {
            ...dynamodbDefaultProps,
            partitionKey: {
                name: "assetId:assetVersionId",
                type: dynamodb.AttributeType.STRING,
            },
            sortKey: {
                name: "fileKey",
                type: dynamodb.AttributeType.STRING,
            },
        }
    );

    const assetVersionsStorageTableV1 = new dynamodb.Table(scope, "AssetVersionsStorageTable", {
        ...dynamodbDefaultProps,
        partitionKey: {
            name: "assetId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "assetVersionId",
            type: dynamodb.AttributeType.STRING,
        },
    });

    // V2 tables — new key schemas with databaseId scoping
    const assetVersionsStorageTable = new dynamodb.Table(scope, "AssetVersionsStorageTableV2", {
        ...dynamodbDefaultProps,
        partitionKey: {
            name: "databaseId:assetId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "assetVersionId",
            type: dynamodb.AttributeType.STRING,
        },
    });

    const assetFileVersionsStorageTable = new dynamodb.Table(
        scope,
        "AssetFileVersionsStorageTableV2",
        {
            ...dynamodbDefaultProps,
            partitionKey: {
                name: "databaseId:assetId:assetVersionId",
                type: dynamodb.AttributeType.STRING,
            },
            sortKey: {
                name: "fileKey",
                type: dynamodb.AttributeType.STRING,
            },
        }
    );

    // GSI for querying all file versions across asset versions within a database+asset
    assetFileVersionsStorageTable.addGlobalSecondaryIndex({
        indexName: "databaseIdAssetIdIndex",
        partitionKey: {
            name: "databaseId:assetId",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    const assetFileMetadataVersionsStorageTable = new dynamodb.Table(
        scope,
        "AssetFileMetadataVersionsStorageTable",
        {
            ...dynamodbDefaultProps,
            partitionKey: {
                name: "databaseId:assetId:assetVersionId",
                type: dynamodb.AttributeType.STRING,
            },
            sortKey: {
                name: "type:filePath:metadataKey",
                type: dynamodb.AttributeType.STRING,
            },
        }
    );

    // GSI for querying all metadata versions across asset versions within a database+asset
    assetFileMetadataVersionsStorageTable.addGlobalSecondaryIndex({
        indexName: "databaseIdAssetIdIndex",
        partitionKey: {
            name: "databaseId:assetId",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    const assetUploadsStorageTable = new dynamodb.Table(scope, "AssetUploadsStorageTable", {
        ...dynamodbDefaultProps,
        partitionKey: {
            name: "uploadId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "assetId",
            type: dynamodb.AttributeType.STRING,
        },
        // Upload records carry expiresAt in epoch seconds; DynamoDB removes them once it passes
        timeToLiveAttribute: "expiresAt",
    });

    assetUploadsStorageTable.addGlobalSecondaryIndex({
        indexName: "AssetIdGSI",
        partitionKey: {
            name: "assetId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "uploadId",
            type: dynamodb.AttributeType.STRING,
        },
    });

    assetUploadsStorageTable.addGlobalSecondaryIndex({
        indexName: "DatabaseIdGSI",
        partitionKey: {
            name: "databaseId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "uploadId",
            type: dynamodb.AttributeType.STRING,
        },
    });

    assetUploadsStorageTable.addGlobalSecondaryIndex({
        indexName: "UserIdGSI",
        partitionKey: {
            name: "UserId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "createdAt",
            type: dynamodb.AttributeType.STRING,
        },
    });

    const apiKeyStorageTable = new dynamodb.Table(scope, "ApiKeyStorageTable", {
        ...dynamodbDefaultProps,
        partitionKey: {
            name: "apiKeyId",
            type: dynamodb.AttributeType.STRING,
        },
    });

    apiKeyStorageTable.addGlobalSecondaryIndex({
        indexName: "apiKeyHashIndex",
        partitionKey: {
            name: "apiKeyHash",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    apiKeyStorageTable.addGlobalSecondaryIndex({
        indexName: "userIdIndex",
        partitionKey: {
            name: "userId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "apiKeyId",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    // Vector Embeddings — one item per (file, S3 version) embedding plus one per segment (video time
    // window or text chunk) of a version, written only by the vector indexer in the search stack. PK
    // is the composite databaseId:assetId; SK is the fileVersionKey (hash-bounded file path + "#" +
    // S3 VersionId, "null" on unversioned buckets, + "#" + segment key on a segment item), so one
    // Query covers an asset, begins_with covers a file's items across versions, and a longer
    // begins_with covers one version's segments. No streams, TTL, or GSIs.
    //
    // Created in every deployment, vector search on or off; only its vector index follows the switch.
    // It holds items only after vector search has been enabled, and keeping it while the feature is
    // off preserves the embeddings across an off-on cycle: a table gated on the switch would be
    // retained on the way off (RETAIN) and a new, empty one created on the way back on, orphaning the
    // embeddings and re-billing every file's analysis on the reindex. It also keeps its resource-name
    // parameter and backend constant independent of the switch.
    const vectorEmbeddingsStorageTable = new dynamodb.Table(scope, "VectorEmbeddingsStorageTable", {
        ...dynamodbDefaultProps,
        partitionKey: {
            name: "databaseId:assetId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "fileVersionKey",
            type: dynamodb.AttributeType.STRING,
        },
    });

    // The vector index and its filter attributes exist only while vector search is enabled. The L2
    // Table has no typed VectorIndexes property, so the index is a raw property override on the
    // CfnTable, and AttributeDefinitions is overridden in full because CreateTable rejects a
    // SearchSchema attribute that is declared without an index using it. The SearchSchema cannot be
    // changed after the index is created; a new filter attribute means a new index name. Both
    // overrides should become the typed property once aws-cdk-lib ships one.
    if (config.app.vectorSearch.enabled) {
        const cfnVectorTable = vectorEmbeddingsStorageTable.node.defaultChild as dynamodb.CfnTable;
        cfnVectorTable.addPropertyOverride("AttributeDefinitions", [
            { AttributeName: "databaseId:assetId", AttributeType: "S" },
            { AttributeName: "fileVersionKey", AttributeType: "S" },
            ...VECTOR_INDEX_FILTER_ATTRIBUTES.map((name) => ({
                AttributeName: name,
                AttributeType: "S",
            })),
        ]);
        cfnVectorTable.addPropertyOverride("VectorIndexes", [
            {
                IndexName: config.vectorIndexName,
                VectorAttribute: { AttributeName: VECTOR_ATTRIBUTE_NAME },
                Dimensions:
                    config.app.pipelines.useSystemGenAiMetadata.bedrockModels.embeddingDimensions,
                DistanceFunction: "COSINE",
                Projection: {
                    ProjectionType: "INCLUDE",
                    NonKeyAttributes: [...VECTOR_INDEX_PROJECTED_ATTRIBUTES],
                },
                SearchSchema: VECTOR_INDEX_FILTER_ATTRIBUTES.map((name) => ({
                    AttributeName: name,
                    SearchSchemaElementType: "INLINE_FILTER",
                })),
            },
        ]);
        // CloudFormation creates, updates, and drift-checks VectorIndexes, but the published resource
        // schema and the bundled CloudFormation-Validate rules do not list the property, so the
        // validator's schema warning is acknowledged here.
        Validations.of(cfnVectorTable).acknowledge({
            id: "CloudFormation-Validate::F3002",
            reason: "AWS::DynamoDB::Table.VectorIndexes is accepted by CloudFormation but absent from the published resource schema; the VAMS vector embeddings table needs the index and the L2 Table has no typed property for it.",
        });
    }

    ///DEPRECATED TABLES - KEPT FOR DATA MIGRATION PURPOSES

    const assetLinksStorageTableDeprecated = new dynamodb.Table(scope, "AssetLinksStorageTable", {
        ...dynamodbDefaultProps,
        partitionKey: {
            name: "assetIdFrom",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "assetIdTo",
            type: dynamodb.AttributeType.STRING,
        },
    });

    assetLinksStorageTableDeprecated.addGlobalSecondaryIndex({
        indexName: "AssetIdFromGSI",
        partitionKey: {
            name: "assetIdFrom",
            type: dynamodb.AttributeType.STRING,
        },
    });

    assetLinksStorageTableDeprecated.addGlobalSecondaryIndex({
        indexName: "AssetIdToGSI",
        partitionKey: {
            name: "assetIdTo",
            type: dynamodb.AttributeType.STRING,
        },
    });

    /////////////////////////////////////////////////////////////////////////////
    // Compliance Tables
    /////////////////////////////////////////////////////////////////////////////

    const complianceSchemaStorageTable = new dynamodb.Table(scope, "ComplianceSchemaStorageTable", {
        ...dynamodbDefaultProps,
        partitionKey: {
            name: "schemaName",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "internalVersion",
            type: dynamodb.AttributeType.NUMBER,
        },
    });

    complianceSchemaStorageTable.addGlobalSecondaryIndex({
        indexName: "DatabaseIdIndex",
        partitionKey: {
            name: "databaseId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "schemaName",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    // The latest version of each schema, by name: only a schema's latest version row carries
    // `latestVersion` (always "latest"; a save moves it to the new version in one transaction), so
    // the schema listing reads one row per schema and pages by name.
    complianceSchemaStorageTable.addGlobalSecondaryIndex({
        indexName: "LatestVersionIndex",
        partitionKey: {
            name: "latestVersion",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "schemaName",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    const complianceAssetStateStorageTable = new dynamodb.Table(
        scope,
        "ComplianceAssetStateStorageTable",
        {
            ...dynamodbDefaultProps,
            partitionKey: {
                name: "databaseId",
                type: dynamodb.AttributeType.STRING,
            },
            sortKey: {
                name: "assetId",
                type: dynamodb.AttributeType.STRING,
            },
        }
    );

    complianceAssetStateStorageTable.addGlobalSecondaryIndex({
        indexName: "SchemaNameIndex",
        partitionKey: {
            name: "schemaName",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "complianceState",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    // Cross-database listing of assets in one compliance state (the quarantine list) as a paged query.
    complianceAssetStateStorageTable.addGlobalSecondaryIndex({
        indexName: "ComplianceStateIndex",
        partitionKey: {
            name: "complianceState",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "databaseId",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    // A database's assets by name, for the database compliance overview's name sort. The sort key
    // `assetNameSort` is the lowercased name (the asset id for an asset without one) with the id
    // appended, written with the row and kept current by the trigger. The only new index of the
    // asset-state table in its update: a table accepts one GSI creation per CloudFormation update.
    complianceAssetStateStorageTable.addGlobalSecondaryIndex({
        indexName: "DatabaseAssetNameIndex",
        partitionKey: {
            name: "databaseId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "assetNameSort",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    const complianceEvaluationStorageTable = new dynamodb.Table(
        scope,
        "ComplianceEvaluationStorageTable",
        {
            ...dynamodbDefaultProps,
            partitionKey: {
                name: "evaluationId",
                type: dynamodb.AttributeType.STRING,
            },
        }
    );

    complianceEvaluationStorageTable.addGlobalSecondaryIndex({
        indexName: "AssetIndex",
        partitionKey: {
            name: "databaseId:assetId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "evaluatedAt",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    complianceEvaluationStorageTable.addGlobalSecondaryIndex({
        indexName: "ExecutionIdIndex",
        partitionKey: {
            name: "executionId",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    // Sparse: only the tracking row of a pipeline rule waiting for a running execution of its
    // workflow carries `waitingWorkflowKey` (`<workflowDatabaseId>:<workflowId>`), so the workflow
    // callback finds a workflow's waiting rules, oldest first, when one of its executions ends.
    complianceEvaluationStorageTable.addGlobalSecondaryIndex({
        indexName: "PipelineRuleWaitIndex",
        partitionKey: {
            name: "waitingWorkflowKey",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "waitingSince",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    const complianceCascadeStorageTable = new dynamodb.Table(
        scope,
        "ComplianceCascadeStorageTable",
        {
            ...dynamodbDefaultProps,
            partitionKey: {
                name: "cascadeId",
                type: dynamodb.AttributeType.STRING,
            },
        }
    );

    complianceCascadeStorageTable.addGlobalSecondaryIndex({
        indexName: "StateIndex",
        partitionKey: {
            name: "state",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "createdAt",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    const complianceAuditStorageTable = new dynamodb.Table(scope, "ComplianceAuditStorageTable", {
        ...dynamodbDefaultProps,
        partitionKey: {
            name: "entryId",
            type: dynamodb.AttributeType.STRING,
        },
    });

    complianceAuditStorageTable.addGlobalSecondaryIndex({
        indexName: "AssetIndex",
        partitionKey: {
            name: "databaseId:assetId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "timestamp",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    complianceAuditStorageTable.addGlobalSecondaryIndex({
        indexName: "EventTypeIndex",
        partitionKey: {
            name: "eventType",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "timestamp",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    // Global newest-first listing GSI. Every audit row carries a constant partition attribute
    // (allListPartition = "audit") with timestamp as the sort key, so the unfiltered audit listing
    // is a single QUERY (ScanIndexForward=false) bounded by an optional timestamp key-condition.
    complianceAuditStorageTable.addGlobalSecondaryIndex({
        indexName: "AuditByDateGSI",
        partitionKey: {
            name: "allListPartition",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "timestamp",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    // One database's audit entries, newest first: the listing filtered by `databaseId`, and the
    // listing of a caller who may read only some databases (one query per database, merged by
    // time), so other databases' entries never take a page's place. Every audit row carries its
    // `databaseId` (a deleted database's history `<databaseId>#deleted`, `*` on schema-level
    // entries), so on an existing table DynamoDB backfills it in place; a row with none is left out.
    complianceAuditStorageTable.addGlobalSecondaryIndex({
        indexName: "DatabaseIndex",
        partitionKey: {
            name: "databaseId",
            type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
            name: "timestamp",
            type: dynamodb.AttributeType.STRING,
        },
        projectionType: dynamodb.ProjectionType.ALL,
    });

    // The secret the API listings derive their continuation-token key from (backend
    // common/pagingToken.py: HKDF-SHA256 of this value, AES-256-GCM). Generated by Secrets Manager at
    // create, never in the template or a Lambda environment; encrypted with the deployment's CMK when
    // there is one. Auto-named and removed with the stack: nothing depends on it once the stack is
    // gone, and a token issued under an earlier value is refused, so the client restarts its listing.
    // The CMK is passed by ARN, not as the key object: with the object, CDK adds a key-policy statement
    // for the secret that this stack does not need. The key policy's account statement already lets
    // IAM decide, and the reading Lambdas hold kms:Decrypt on the key
    // (kmsKeyLambdaPermissionAddToResourcePolicy).
    const pagingTokenSecret = new secretsmanager.Secret(scope, "PagingTokenSecret", {
        description: "Key material for the continuation tokens of the VAMS API listings",
        encryptionKey:
            config.app.useKmsCmkEncryption.enabled && kmsEncryptionKey
                ? kms.Key.fromKeyArn(scope, "PagingTokenSecretKmsKeyRef", kmsEncryptionKey.keyArn)
                : undefined,
        generateSecretString: {
            excludePunctuation: true,
            passwordLength: 64,
        },
        removalPolicy: cdk.RemovalPolicy.DESTROY,
    });
    NagSuppressions.addResourceSuppressions(pagingTokenSecret, [
        {
            id: "AwsSolutions-SMG4",
            reason: "Key material for short-lived listing continuation tokens (each expires 24 hours after it is issued). No rotation schedule: a new value only makes outstanding tokens invalid, so clients restart the listing; an operator can write a new value at any time.",
        },
    ]);

    ///DEPRECATED TABLES

    //Build storage resources object
    const storageResources = {
        encryption: {
            kmsKey: kmsEncryptionKey,
            pagingTokenSecret: pagingTokenSecret,
        },
        s3: {
            assetAuxiliaryBucket: assetAuxiliaryBucket,
            artefactsBucket: artefactsBucket,
            accessLogsBucket: accessLogsBucket,
        },
        sns: {
            eventEmailSubscriptionTopic: EventEmailSubscriptionTopic,
            fileIndexerSnsTopic: FileIndexerSnsTopic,
            assetIndexerSnsTopic: AssetIndexerSnsTopic,
            databaseIndexerSnsTopic: DatabaseIndexerSnsTopic,
        },
        sqs: {
            complianceTriggerQueue: ComplianceTriggerQueue,
            complianceJobQueue: ComplianceJobQueues.queue,
            complianceJobDLQ: ComplianceJobQueues.deadLetterQueue,
        },
        uploadSessions: uploadSessionResources,
        cloudWatchAuditLogGroups: auditLogGroups,
        eventBridge: {
            orchestrationBus: orchestrationBus,
            orchestrationBusAuditLogGroup: orchestrationBusAuditLogGroup,
            eventSourcePrefix: eventSourcePrefix,
        },
        dynamo: {
            appFeatureEnabledStorageTable: appFeatureEnabledStorageTable,
            assetLinksStorageTableV2: assetLinksStorageTableV2,
            assetLinksMetadataStorageTable: assetLinksMetadataStorageTable,
            assetStorageTable: assetStorageTable,
            assetUploadsStorageTable: assetUploadsStorageTable,
            assetFileVersionsStorageTable: assetFileVersionsStorageTable,
            assetFileMetadataVersionsStorageTable: assetFileMetadataVersionsStorageTable,
            assetVersionsStorageTable: assetVersionsStorageTable,
            commentStorageTable: commentStorageTable,
            constraintsStorageTable: constraintsStorageTable,
            pipelineStorageTable: pipelineStorageTable,
            databaseStorageTable: databaseStorageTable,
            workflowStorageTable: workflowStorageTable,
            workflowExecutionsStorageTable: workflowExecutionsStorageTable,
            workflowExecutionsStorageTableV2: workflowExecutionsStorageTableV2,
            pipelineExecutionsStorageTable: pipelineExecutionsStorageTable,
            pipelineExecutionInputFilesStorageTable: pipelineExecutionInputFilesStorageTable,
            pipelineExecutionInputMetadataStorageTable: pipelineExecutionInputMetadataStorageTable,
            pipelineExecutionInputConfigurationStorageTable:
                pipelineExecutionInputConfigurationStorageTable,
            pipelineExecutionOutputFilesStorageTable: pipelineExecutionOutputFilesStorageTable,
            pipelineExecutionOutputMetadataStorageTable:
                pipelineExecutionOutputMetadataStorageTable,
            pipelineExecutionOutputResultsStorageTable: pipelineExecutionOutputResultsStorageTable,
            pipelineExecutionLogsStorageTable: pipelineExecutionLogsStorageTable,
            workflowExecutionInputsStorageTable: workflowExecutionInputsStorageTable,
            workflowExecutionConfigurationStorageTable: workflowExecutionConfigurationStorageTable,
            metadataSchemaStorageTableV2: metadataSchemaStorageTableV2,
            databaseMetadataStorageTable: databaseMetadataStorageTable,
            assetFileMetadataStorageTable: assetFileMetadataStorageTable,
            assetFileVersionHistoryStorageTable: assetFileVersionHistoryStorageTable,
            assetHistoryStorageTable: assetHistoryStorageTable,
            syncTrackingOutboundStorageTable: syncTrackingOutboundStorageTable,
            fileAttributeStorageTable: fileAttributeStorageTable,
            authEntitiesStorageTable: authEntitiesTable,
            tagStorageTable: tagStorageTableV2,
            tagTypeStorageTable: tagTypeStorageTableV2,
            tagStorageTableLegacy: tagStorageTable,
            tagTypeStorageTableLegacy: tagTypeStorageTable,
            s3AssetBucketsStorageTable: s3AssetBucketsStorageTable,
            subscriptionsStorageTable: subscriptionsStorageTable,
            rolesStorageTable: rolesStorageTable,
            userRolesStorageTable: userRolesStorageTable,
            userStorageTable: userStorageTable,
            apiKeyStorageTable: apiKeyStorageTable,
            // Pipeline + workflow V2 data model tables
            pipelineStorageTableV2: pipelineStorageTableV2,
            pipelineTemplatesStorageTable: pipelineTemplatesStorageTable,
            pipelineTemplateTagSchemaStorageTable: pipelineTemplateTagSchemaStorageTable,
            workflowStorageTableV2: workflowStorageTableV2,
            workflowTriggersStorageTable: workflowTriggersStorageTable,
            workflowExecutionLocksStorageTable: workflowExecutionLocksStorageTable,
            workflowExecutionQueueStorageTable: workflowExecutionQueueStorageTable,
            // Vector search tables
            vectorEmbeddingsStorageTable: vectorEmbeddingsStorageTable,
            largeObjectCopyJobsStorageTable: largeObjectCopyJobsStorageTable,
            zipDownloadRequestsStorageTable: zipDownloadRequestsStorageTable,
            auditLogQueriesStorageTable: auditLogQueriesStorageTable,
            // Compliance tables
            complianceSchemaStorageTable: complianceSchemaStorageTable,
            complianceAssetStateStorageTable: complianceAssetStateStorageTable,
            complianceEvaluationStorageTable: complianceEvaluationStorageTable,
            complianceCascadeStorageTable: complianceCascadeStorageTable,
            complianceAuditStorageTable: complianceAuditStorageTable,
        },
    };

    /////////////////////////////////////////////////////////////////////////////
    // Create SNS Queuing Lambdas
    /////////////////////////////////////////////////////////////////////////////

    // Failure handling shared by every SNS queuing stream mapping. snsQueuing reports the records
    // it could not publish in batchItemFailures, which a mapping reads only with
    // reportBatchItemFailures; bisectBatchOnError splits a batch that fails outright, and the retry
    // bound keeps one failing batch from holding its shard for the stream's 24-hour retention.
    const indexingStreamFailureHandling = {
        reportBatchItemFailures: true,
        bisectBatchOnError: true,
        retryAttempts: 10,
    };

    // Create file indexer SNS queuing Lambda
    const fileIndexerSnsQueuingFunction = buildFileIndexerSnsQueuingFunction(
        scope,
        lambdaCommonBaseLayer,
        storageResources,
        config,
        vpc,
        subnets
    );

    // Setup event source mapping for file indexer SNS queuing with GovCloud support
    if (config.app.govCloud.enabled) {
        // Subscribe assetFileMetadataStorageTable to fileIndexerSns
        const esmFileIndexerAssetFileMetadata = new lambda.EventSourceMapping(
            scope,
            "FileIndexerSnsQueuingAssetFileMetadataStream",
            {
                target: fileIndexerSnsQueuingFunction,
                eventSourceArn: assetFileMetadataStorageTable.tableStreamArn,
                startingPosition: lambda.StartingPosition.TRIM_HORIZON,
                batchSize: 100,
                ...indexingStreamFailureHandling,
            }
        );
        const cfnEsmFileIndexerAssetFileMetadata = esmFileIndexerAssetFileMetadata.node
            .defaultChild as lambda.CfnEventSourceMapping;
        cfnEsmFileIndexerAssetFileMetadata.addPropertyDeletionOverride("Tags");

        // Subscribe fileAttributeStorageTable to fileIndexerSns
        const esmFileIndexerFileAttribute = new lambda.EventSourceMapping(
            scope,
            "FileIndexerSnsQueuingFileAttributeStream",
            {
                target: fileIndexerSnsQueuingFunction,
                eventSourceArn: fileAttributeStorageTable.tableStreamArn,
                startingPosition: lambda.StartingPosition.TRIM_HORIZON,
                batchSize: 100,
                ...indexingStreamFailureHandling,
            }
        );
        const cfnEsmFileIndexerFileAttribute = esmFileIndexerFileAttribute.node
            .defaultChild as lambda.CfnEventSourceMapping;
        cfnEsmFileIndexerFileAttribute.addPropertyDeletionOverride("Tags");
    } else {
        // Subscribe assetFileMetadataStorageTable to fileIndexerSns
        const esmFileIndexerAssetFileMetadataNonGov = new lambda.EventSourceMapping(
            scope,
            "FileIndexerSnsQueuingAssetFileMetadataStream",
            {
                target: fileIndexerSnsQueuingFunction,
                eventSourceArn: assetFileMetadataStorageTable.tableStreamArn,
                startingPosition: lambda.StartingPosition.TRIM_HORIZON,
                batchSize: 100,
                ...indexingStreamFailureHandling,
            }
        );

        // Subscribe fileAttributeStorageTable to fileIndexerSns
        const esmFileIndexerFileAttributeNonGov = new lambda.EventSourceMapping(
            scope,
            "FileIndexerSnsQueuingFileAttributeStream",
            {
                target: fileIndexerSnsQueuingFunction,
                eventSourceArn: fileAttributeStorageTable.tableStreamArn,
                startingPosition: lambda.StartingPosition.TRIM_HORIZON,
                batchSize: 100,
                ...indexingStreamFailureHandling,
            }
        );
    }

    // Create asset indexer SNS queuing Lambda
    const assetIndexerSnsQueuingFunction = buildAssetIndexerSnsQueuingFunction(
        scope,
        lambdaCommonBaseLayer,
        storageResources,
        config,
        vpc,
        subnets
    );

    // Setup event source mappings for asset indexer SNS queuing with GovCloud support
    // Asset table stream
    if (config.app.govCloud.enabled) {
        const esmAssetIndexerAsset = new lambda.EventSourceMapping(
            scope,
            "AssetIndexerSnsQueuingAssetStream",
            {
                target: assetIndexerSnsQueuingFunction,
                eventSourceArn: assetStorageTable.tableStreamArn,
                startingPosition: lambda.StartingPosition.TRIM_HORIZON,
                batchSize: 100,
                ...indexingStreamFailureHandling,
            }
        );
        const cfnEsmAssetIndexerAsset = esmAssetIndexerAsset.node
            .defaultChild as lambda.CfnEventSourceMapping;
        cfnEsmAssetIndexerAsset.addPropertyDeletionOverride("Tags");
    } else {
        const esmAssetIndexerAssetNonGov = new lambda.EventSourceMapping(
            scope,
            "AssetIndexerSnsQueuingAssetStream",
            {
                target: assetIndexerSnsQueuingFunction,
                eventSourceArn: assetStorageTable.tableStreamArn,
                startingPosition: lambda.StartingPosition.TRIM_HORIZON,
                batchSize: 100,
                ...indexingStreamFailureHandling,
            }
        );
    }

    // Metadata table stream
    if (config.app.govCloud.enabled) {
        // Subscribe assetFileMetadataStorageTable to assetIndexerSns
        const esmAssetIndexerAssetFileMetadata = new lambda.EventSourceMapping(
            scope,
            "AssetIndexerSnsQueuingAssetFileMetadataStream",
            {
                target: assetIndexerSnsQueuingFunction,
                eventSourceArn: assetFileMetadataStorageTable.tableStreamArn,
                startingPosition: lambda.StartingPosition.TRIM_HORIZON,
                batchSize: 100,
                ...indexingStreamFailureHandling,
            }
        );
        const cfnEsmAssetIndexerAssetFileMetadata = esmAssetIndexerAssetFileMetadata.node
            .defaultChild as lambda.CfnEventSourceMapping;
        cfnEsmAssetIndexerAssetFileMetadata.addPropertyDeletionOverride("Tags");
    } else {
        // Subscribe assetFileMetadataStorageTable to assetIndexerSns
        const esmAssetIndexerAssetFileMetadataNonGov = new lambda.EventSourceMapping(
            scope,
            "AssetIndexerSnsQueuingAssetFileMetadataStream",
            {
                target: assetIndexerSnsQueuingFunction,
                eventSourceArn: assetFileMetadataStorageTable.tableStreamArn,
                startingPosition: lambda.StartingPosition.TRIM_HORIZON,
                batchSize: 100,
                ...indexingStreamFailureHandling,
            }
        );
    }

    // Asset links table stream
    if (config.app.govCloud.enabled) {
        const esmAssetIndexerLinks = new lambda.EventSourceMapping(
            scope,
            "AssetIndexerSnsQueuingAssetLinksStream",
            {
                target: assetIndexerSnsQueuingFunction,
                eventSourceArn: assetLinksStorageTableV2.tableStreamArn,
                startingPosition: lambda.StartingPosition.TRIM_HORIZON,
                batchSize: 100,
                ...indexingStreamFailureHandling,
            }
        );
        const cfnEsmAssetIndexerLinks = esmAssetIndexerLinks.node
            .defaultChild as lambda.CfnEventSourceMapping;
        cfnEsmAssetIndexerLinks.addPropertyDeletionOverride("Tags");

        const esmAssetIndexerLinksMetadata = new lambda.EventSourceMapping(
            scope,
            "AssetIndexerSnsQueuingAssetLinksMetadataStream",
            {
                target: assetIndexerSnsQueuingFunction,
                eventSourceArn: assetLinksMetadataStorageTable.tableStreamArn,
                startingPosition: lambda.StartingPosition.TRIM_HORIZON,
                batchSize: 100,
                ...indexingStreamFailureHandling,
            }
        );
        const cfnEsmAssetIndexerLinksMetadata = esmAssetIndexerLinksMetadata.node
            .defaultChild as lambda.CfnEventSourceMapping;
        cfnEsmAssetIndexerLinksMetadata.addPropertyDeletionOverride("Tags");
    } else {
        const esmAssetIndexerLinksNonGov = new lambda.EventSourceMapping(
            scope,
            "AssetIndexerSnsQueuingAssetLinksStream",
            {
                target: assetIndexerSnsQueuingFunction,
                eventSourceArn: assetLinksStorageTableV2.tableStreamArn,
                startingPosition: lambda.StartingPosition.TRIM_HORIZON,
                batchSize: 100,
                ...indexingStreamFailureHandling,
            }
        );

        const esmAssetIndexerLinksMetadataNonGov = new lambda.EventSourceMapping(
            scope,
            "AssetIndexerSnsQueuingAssetLinksMetadataStream",
            {
                target: assetIndexerSnsQueuingFunction,
                eventSourceArn: assetLinksMetadataStorageTable.tableStreamArn,
                startingPosition: lambda.StartingPosition.TRIM_HORIZON,
                batchSize: 100,
                ...indexingStreamFailureHandling,
            }
        );
    }

    // Create database indexer SNS queuing Lambda
    const databaseIndexerSnsQueuingFunction = buildDatabaseIndexerSnsQueuingFunction(
        scope,
        lambdaCommonBaseLayer,
        storageResources,
        config,
        vpc,
        subnets
    );

    // Setup event source mapping for database indexer SNS queuing with GovCloud support
    //Database Table + Database Metadata Table
    if (config.app.govCloud.enabled) {
        const esmDatabaseTableIndexerSns = new lambda.EventSourceMapping(
            scope,
            "DatabaseTableIndexerSnsQueuingDatabaseStreamv2",
            {
                target: databaseIndexerSnsQueuingFunction,
                eventSourceArn: databaseStorageTable.tableStreamArn,
                startingPosition: lambda.StartingPosition.TRIM_HORIZON,
                batchSize: 100,
                ...indexingStreamFailureHandling,
            }
        );
        const cfnEsmDatabaseTableIndexerSns = esmDatabaseTableIndexerSns.node
            .defaultChild as lambda.CfnEventSourceMapping;
        cfnEsmDatabaseTableIndexerSns.addPropertyDeletionOverride("Tags");

        const esmDatabaseMetadataIndexerSns = new lambda.EventSourceMapping(
            scope,
            "DatabaseMetadataIndexerSnsQueuingDatabaseStreamv2",
            {
                target: databaseIndexerSnsQueuingFunction,
                eventSourceArn: databaseMetadataStorageTable.tableStreamArn,
                startingPosition: lambda.StartingPosition.TRIM_HORIZON,
                batchSize: 100,
                ...indexingStreamFailureHandling,
            }
        );
        const cfnEsmDatabaseMetadataIndexerSns = esmDatabaseMetadataIndexerSns.node
            .defaultChild as lambda.CfnEventSourceMapping;
        cfnEsmDatabaseMetadataIndexerSns.addPropertyDeletionOverride("Tags");
    } else {
        const esmDatabaseTableIndexerSnsNonGov = new lambda.EventSourceMapping(
            scope,
            "DatabaseTableIndexerSnsQueuingDatabaseStreamv2",
            {
                target: databaseIndexerSnsQueuingFunction,
                eventSourceArn: databaseStorageTable.tableStreamArn,
                startingPosition: lambda.StartingPosition.TRIM_HORIZON,
                batchSize: 100,
                ...indexingStreamFailureHandling,
            }
        );

        const esmDatabaseMetadataIndexerSnsNonGov = new lambda.EventSourceMapping(
            scope,
            "DatabaseMetadataTableIndexerSnsQueuingDatabaseStreamv2",
            {
                target: databaseIndexerSnsQueuingFunction,
                eventSourceArn: databaseMetadataStorageTable.tableStreamArn,
                startingPosition: lambda.StartingPosition.TRIM_HORIZON,
                batchSize: 100,
                ...indexingStreamFailureHandling,
            }
        );
    }

    /////////////////////////////////////////////////////////////////////////////
    // Setup S3 bucket sync and indexing (moved from searchBuilder)
    /////////////////////////////////////////////////////////////////////////////

    // Loop through each asset bucket and setup S3 event notifications sync
    let bucketSyncIndex = 0;
    // Receives before a bucket-sync record is dead-lettered. Matches the indexer queues'
    // `indexerQueueMaxReceiveCount` in searchBuilder, so a record that cannot be processed reaches a
    // DLQ after the same number of attempts wherever it entered VAMS.
    const bucketSyncQueueMaxReceiveCount = 3;
    // Bucket-sync dead-letter queues, covered by the AwsSolutions-SQS3 suppression below.
    const bucketSyncDlqs: sqs.Queue[] = [];

    // Rejected-record queue: a direct write that bucket sync cannot attribute by rule (today, two live
    // assets that both hold its location) is logged at ERROR and sent here instead of being attributed
    // to either. One queue per deployment, read by operators: they fix the cause and redrive the record
    // to its bucket's created-events queue. Only the created-events functions may send to it.
    const bucketSyncRejectedQueue = new sqs.Queue(scope, "bucketSyncRejectedQueue", {
        retentionPeriod: cdk.Duration.days(14),
        encryption: kmsEncryptionKey ? sqs.QueueEncryption.KMS : sqs.QueueEncryption.SQS_MANAGED,
        encryptionMasterKey: kmsEncryptionKey,
        enforceSSL: true,
    });
    new cloudwatch.Alarm(scope, "bucketSyncRejectedQueueAlarm", {
        alarmName: `${config.name}-${config.app.baseStackName}-bucketSyncRejected`,
        alarmDescription:
            "S3 object-created events that VAMS bucket sync could not attribute to one asset (two assets " +
            "hold the same location) are in this queue. Resolve the overlapping assets, then redrive the " +
            "messages to the bucket's created-events queue.",
        metric: bucketSyncRejectedQueue.metricApproximateNumberOfMessagesVisible({
            period: Duration.minutes(5),
            statistic: cloudwatch.Stats.MAXIMUM,
        }),
        threshold: 0,
        comparisonOperator: cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
        evaluationPeriods: 1,
        treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
    });
    NagSuppressions.addResourceSuppressions(
        bucketSyncRejectedQueue,
        [
            {
                id: "AwsSolutions-SQS3",
                reason: "This queue holds S3 notifications that bucket sync rejected by rule, for an operator to review and redrive. It is the end of that record's path; a dead-letter queue of its own would only move the same record to a further queue.",
            },
        ],
        true
    );

    const bucketRecords = s3AssetBuckets.getS3AssetBucketRecords();
    // A bucket instance can appear in multiple records (same bucket, different
    // prefixes). The sync-queue construct IDs are derived from the bucket instance,
    // so they would collide across those records. Keep the original construct ID for
    // the first registration of each bucket (preserves existing logical IDs / no diff
    // for single-registration deployments) and add a per-occurrence suffix for any
    // additional prefix registrations of the same bucket.
    const bucketSyncOccurrence = new Map<s3.IBucket, number>();
    for (const record of bucketRecords) {
        const bucketOccurrence = bucketSyncOccurrence.get(record.bucket) ?? 0;
        bucketSyncOccurrence.set(record.bucket, bucketOccurrence + 1);
        const bucketSyncIdSuffix = bucketOccurrence === 0 ? "" : `-${bucketOccurrence}`;

        // Dead-letter queue for the created-events queue.
        //
        // Without one, a message the event source cannot land is retried until the 4-day retention
        // expires, and nothing surfaces it: MEASURED on a live deployment, 15 messages cycled every
        // 960 seconds for 14 hours with Errors and Throttles both zero and NOT ONE log line, because
        // AWS Lambda's recursive-loop detection was dropping the invocations before the handler ran.
        // A dropped invocation never deletes its message. The only signals were the
        // RecursiveInvocationsDropped metric and the in-flight depth.
        //
        // One DLQ per source queue, and one pair per registered bucket, so a poison record stays
        // attributable to the bucket and the direction (created vs deleted) it arrived on.
        const onS3ObjectCreatedDlq = new sqs.Queue(
            scope,
            "bucketSyncCreatedDLQ--" + record.bucket + bucketSyncIdSuffix,
            {
                retentionPeriod: cdk.Duration.days(14),
                encryption: kmsEncryptionKey
                    ? sqs.QueueEncryption.KMS
                    : sqs.QueueEncryption.SQS_MANAGED,
                encryptionMasterKey: kmsEncryptionKey,
                enforceSSL: true,
            }
        );
        bucketSyncDlqs.push(onS3ObjectCreatedDlq);

        // A record in this DLQ is a file VAMS never processed: no search entry, no version-history row,
        // no fileUpload trigger. Nothing self-heals, so the alarm is the signal to redrive the DLQ.
        // No alarm action: VAMS has no notification topic, so operators attach their own.
        new cloudwatch.Alarm(
            scope,
            "bucketSyncCreatedDLQAlarm--" + record.bucket + bucketSyncIdSuffix,
            {
                alarmName: `${config.name}-${config.app.baseStackName}-bucketSyncCreatedDLQ--${bucketSyncIndex}`,
                alarmDescription:
                    "S3 object-created events that the VAMS bucket-sync function could not process " +
                    "are in this dead-letter queue. Redrive it to the source queue after fixing the cause.",
                metric: onS3ObjectCreatedDlq.metricApproximateNumberOfMessagesVisible({
                    period: Duration.minutes(5),
                    statistic: cloudwatch.Stats.MAXIMUM,
                }),
                threshold: 0,
                comparisonOperator: cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
                evaluationPeriods: 1,
                treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
            }
        );

        // Create SQS queue for S3 object created events
        const onS3ObjectCreatedQueueName = `${config.name}-${config.app.baseStackName}-bucketSyncCreated--${bucketSyncIndex}`;
        const onS3ObjectCreatedQueue = new sqs.Queue(
            scope,
            "bucketSyncCreated--" + record.bucket + bucketSyncIdSuffix,
            {
                queueName: onS3ObjectCreatedQueueName,
                visibilityTimeout: cdk.Duration.seconds(960), // Corresponding function's is 900
                encryption: kmsEncryptionKey
                    ? sqs.QueueEncryption.KMS
                    : sqs.QueueEncryption.SQS_MANAGED,
                encryptionMasterKey: kmsEncryptionKey,
                enforceSSL: true,
                deadLetterQueue: {
                    queue: onS3ObjectCreatedDlq,
                    maxReceiveCount: bucketSyncQueueMaxReceiveCount,
                },
            }
        );

        // Create Lambda for bucket sync (created events)
        const sqsBucketSyncFunctionCreated = buildSqsBucketSyncFunction(
            scope,
            lambdaCommonBaseLayer,
            storageResources,
            record.bucket.bucketName,
            record.prefix,
            record.defaultSyncDatabaseId,
            "created",
            bucketSyncIndex,
            config,
            vpc,
            subnets,
            bucketSyncRejectedQueue
        );

        // Subscribe SQS queue to SNS topic
        if (record.snsS3ObjectCreatedTopic) {
            record.snsS3ObjectCreatedTopic.addSubscription(
                new SqsSubscription(onS3ObjectCreatedQueue)
            );
        }

        onS3ObjectCreatedQueue.grantConsumeMessages(sqsBucketSyncFunctionCreated);
        // An imported folder's existing objects are sent to this same queue, a page per message, and
        // processed like the S3 events it carries (sqsBucketSync.import_folder). Its only send grant.
        onS3ObjectCreatedQueue.grantSendMessages(sqsBucketSyncFunctionCreated);
        sqsBucketSyncFunctionCreated.addEnvironment(
            "BUCKET_SYNC_CREATED_QUEUE_URL",
            onS3ObjectCreatedQueue.queueUrl
        );
        // createAsset sends an import request for the files already at a bucketExistingKey to this
        // queue: the URL goes onto the registration row, the name into createAsset's send grant.
        record.syncCreatedQueueName = onS3ObjectCreatedQueueName;
        record.syncCreatedQueueUrl = onS3ObjectCreatedQueue.queueUrl;

        // Setup event source mapping with GovCloud support
        if (config.app.govCloud.enabled) {
            const esmCreated = new lambda.EventSourceMapping(
                scope,
                `SQSEventSourceBucketSyncCreated-${bucketSyncIndex}`,
                {
                    eventSourceArn: onS3ObjectCreatedQueue.queueArn,
                    target: sqsBucketSyncFunctionCreated,
                    batchSize: 10,
                    maxBatchingWindow: cdk.Duration.seconds(3),
                    reportBatchItemFailures: true,
                }
            );
            const cfnEsm = esmCreated.node.defaultChild as lambda.CfnEventSourceMapping;
            cfnEsm.addPropertyDeletionOverride("Tags");
        } else {
            const esmCreatedNonGov = new lambda.EventSourceMapping(
                scope,
                `SQSEventSourceBucketSyncCreated-${bucketSyncIndex}`,
                {
                    eventSourceArn: onS3ObjectCreatedQueue.queueArn,
                    target: sqsBucketSyncFunctionCreated,
                    batchSize: 10,
                    maxBatchingWindow: cdk.Duration.seconds(3),
                    reportBatchItemFailures: true,
                }
            );
        }

        bucketSyncIndex = bucketSyncIndex + 1;

        // Dead-letter queue for the deleted-events queue. Same reasoning as the created side above.
        const onS3ObjectDeletedDlq = new sqs.Queue(
            scope,
            "bucketSyncDeletedDLQ--" + record.bucket + bucketSyncIdSuffix,
            {
                retentionPeriod: cdk.Duration.days(14),
                encryption: kmsEncryptionKey
                    ? sqs.QueueEncryption.KMS
                    : sqs.QueueEncryption.SQS_MANAGED,
                encryptionMasterKey: kmsEncryptionKey,
                enforceSSL: true,
            }
        );
        bucketSyncDlqs.push(onS3ObjectDeletedDlq);

        // A record in this DLQ is a delete VAMS never processed: the file's search entry and metadata
        // stay behind for an object that no longer exists. Same alarm as the created side.
        new cloudwatch.Alarm(
            scope,
            "bucketSyncDeletedDLQAlarm--" + record.bucket + bucketSyncIdSuffix,
            {
                alarmName: `${config.name}-${config.app.baseStackName}-bucketSyncDeletedDLQ--${bucketSyncIndex}`,
                alarmDescription:
                    "S3 object-deleted events that the VAMS bucket-sync function could not process " +
                    "are in this dead-letter queue. Redrive it to the source queue after fixing the cause.",
                metric: onS3ObjectDeletedDlq.metricApproximateNumberOfMessagesVisible({
                    period: Duration.minutes(5),
                    statistic: cloudwatch.Stats.MAXIMUM,
                }),
                threshold: 0,
                comparisonOperator: cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
                evaluationPeriods: 1,
                treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
            }
        );

        // Create SQS queue for S3 object deleted events
        const onS3ObjectDeletedQueue = new sqs.Queue(
            scope,
            "bucketSyncDeleted--" + record.bucket + bucketSyncIdSuffix,
            {
                queueName: `${config.name}-${config.app.baseStackName}-bucketSyncDeleted--${bucketSyncIndex}`,
                visibilityTimeout: cdk.Duration.seconds(960), // Corresponding function's is 900
                encryption: kmsEncryptionKey
                    ? sqs.QueueEncryption.KMS
                    : sqs.QueueEncryption.SQS_MANAGED,
                encryptionMasterKey: kmsEncryptionKey,
                enforceSSL: true,
                deadLetterQueue: {
                    queue: onS3ObjectDeletedDlq,
                    maxReceiveCount: bucketSyncQueueMaxReceiveCount,
                },
            }
        );

        // Create Lambda for bucket sync (deleted events)
        const sqsBucketSyncFunctionRemoved = buildSqsBucketSyncFunction(
            scope,
            lambdaCommonBaseLayer,
            storageResources,
            record.bucket.bucketName,
            record.prefix,
            record.defaultSyncDatabaseId,
            "deleted",
            bucketSyncIndex,
            config,
            vpc,
            subnets
        );

        // Subscribe SQS queue to SNS topic
        if (record.snsS3ObjectDeletedTopic) {
            record.snsS3ObjectDeletedTopic.addSubscription(
                new SqsSubscription(onS3ObjectDeletedQueue)
            );
        }

        onS3ObjectDeletedQueue.grantConsumeMessages(sqsBucketSyncFunctionRemoved);

        // Setup event source mapping with GovCloud support
        if (config.app.govCloud.enabled) {
            const esmDeleted = new lambda.EventSourceMapping(
                scope,
                `SQSEventSourceBucketSyncDeleted-${bucketSyncIndex}`,
                {
                    eventSourceArn: onS3ObjectDeletedQueue.queueArn,
                    target: sqsBucketSyncFunctionRemoved,
                    batchSize: 10,
                    maxBatchingWindow: cdk.Duration.seconds(3),
                    reportBatchItemFailures: true,
                }
            );
            const cfnEsm = esmDeleted.node.defaultChild as lambda.CfnEventSourceMapping;
            cfnEsm.addPropertyDeletionOverride("Tags");
        } else {
            const esmDeletedNonGov = new lambda.EventSourceMapping(
                scope,
                `SQSEventSourceBucketSyncDeleted-${bucketSyncIndex}`,
                {
                    eventSourceArn: onS3ObjectDeletedQueue.queueArn,
                    target: sqsBucketSyncFunctionRemoved,
                    batchSize: 10,
                    maxBatchingWindow: cdk.Duration.seconds(3),
                    reportBatchItemFailures: true,
                }
            );
        }

        bucketSyncIndex = bucketSyncIndex + 1;
    }

    // Readiness marker of the asset location index for a new deployment: written once, on Create, and
    // only when the asset table was created by this deployment and holds no row. An upgrade gets no
    // marker from here; the operator runs the index backfill, which writes it. Deleting the resource
    // (removing the stack, or deploying a release without it) deletes the marker, whoever wrote it.
    // The construct id is pinned by test/storage/bucketSyncRejectedQueueAndIndexMarker.test.ts: a new
    // logical id would replace the resource, and the replaced one's Delete would remove the marker.
    const assetLocationIndexMarkerName =
        config.resourceNamesSSMParamPrefix.replace(/\/$/, "") +
        "/dataMigrations/assetLocationIndex";
    const assetLocationIndexMarkerFunction = buildAssetLocationIndexMarkerFunction(
        scope,
        lambdaCommonBaseLayer,
        storageResources,
        config,
        vpc,
        subnets,
        assetLocationIndexMarkerName
    );
    const assetLocationIndexMarkerProvider = new cr.Provider(
        scope,
        "AssetLocationIndexMarkerProvider",
        { onEventHandler: assetLocationIndexMarkerFunction }
    );
    const assetLocationIndexMarker = new cdk.CustomResource(scope, "AssetLocationIndexMarker", {
        serviceToken: assetLocationIndexMarkerProvider.serviceToken,
        properties: {
            assetTableName: storageResources.dynamo.assetStorageTable.tableName,
            markerParameterName: assetLocationIndexMarkerName,
            // A table created more than this long before the resource is not this deployment's.
            newTableWindowSeconds: "3600",
        },
    });
    assetLocationIndexMarker.node.addDependency(storageResources.dynamo.assetStorageTable);

    /// Register fixed resource names for SSM publication by the ResourceNames builder stack

    const resourceNameParamValues: { [paramKey: string]: string } = {
        [RESOURCE_PARAM_KEYS.dynamoTables.appFeatureEnabledStorage]:
            storageResources.dynamo.appFeatureEnabledStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.assetLinksStorageV2]:
            storageResources.dynamo.assetLinksStorageTableV2.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.assetLinksMetadataStorage]:
            storageResources.dynamo.assetLinksMetadataStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.assetStorage]:
            storageResources.dynamo.assetStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.assetUploadsStorage]:
            storageResources.dynamo.assetUploadsStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.assetVersionsStorage]:
            storageResources.dynamo.assetVersionsStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.assetFileVersionsStorage]:
            storageResources.dynamo.assetFileVersionsStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.assetFileVersionHistoryStorage]:
            storageResources.dynamo.assetFileVersionHistoryStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.assetHistoryStorage]:
            storageResources.dynamo.assetHistoryStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.syncTrackingOutboundStorage]:
            storageResources.dynamo.syncTrackingOutboundStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.assetFileMetadataVersionsStorage]:
            storageResources.dynamo.assetFileMetadataVersionsStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.assetFileMetadataStorage]:
            storageResources.dynamo.assetFileMetadataStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.authEntitiesStorage]:
            storageResources.dynamo.authEntitiesStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.commentStorage]:
            storageResources.dynamo.commentStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.constraintsStorage]:
            storageResources.dynamo.constraintsStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.databaseStorage]:
            storageResources.dynamo.databaseStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.metadataSchemaStorageV2]:
            storageResources.dynamo.metadataSchemaStorageTableV2.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.databaseMetadataStorage]:
            storageResources.dynamo.databaseMetadataStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.fileAttributeStorage]:
            storageResources.dynamo.fileAttributeStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.pipelineStorage]:
            storageResources.dynamo.pipelineStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.rolesStorage]:
            storageResources.dynamo.rolesStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.s3AssetBucketsStorage]:
            storageResources.dynamo.s3AssetBucketsStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.subscriptionsStorage]:
            storageResources.dynamo.subscriptionsStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.tagStorage]:
            storageResources.dynamo.tagStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.tagTypeStorage]:
            storageResources.dynamo.tagTypeStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.userRolesStorage]:
            storageResources.dynamo.userRolesStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.userStorage]:
            storageResources.dynamo.userStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.workflowExecutionsStorage]:
            storageResources.dynamo.workflowExecutionsStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.apiKeyStorage]:
            storageResources.dynamo.apiKeyStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.workflowStorage]:
            storageResources.dynamo.workflowStorageTable.tableName,
        // Workflow-execution V2 data model tables
        [RESOURCE_PARAM_KEYS.dynamoTables.workflowExecutionsStorageV2]:
            storageResources.dynamo.workflowExecutionsStorageTableV2.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.workflowExecutionInputsStorage]:
            storageResources.dynamo.workflowExecutionInputsStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.workflowExecutionConfigurationStorage]:
            storageResources.dynamo.workflowExecutionConfigurationStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.pipelineExecutionsStorage]:
            storageResources.dynamo.pipelineExecutionsStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.pipelineExecutionInputFilesStorage]:
            storageResources.dynamo.pipelineExecutionInputFilesStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.pipelineExecutionInputMetadataStorage]:
            storageResources.dynamo.pipelineExecutionInputMetadataStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.pipelineExecutionInputConfigurationStorage]:
            storageResources.dynamo.pipelineExecutionInputConfigurationStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.pipelineExecutionOutputFilesStorage]:
            storageResources.dynamo.pipelineExecutionOutputFilesStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.pipelineExecutionOutputMetadataStorage]:
            storageResources.dynamo.pipelineExecutionOutputMetadataStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.pipelineExecutionOutputResultsStorage]:
            storageResources.dynamo.pipelineExecutionOutputResultsStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.pipelineExecutionLogsStorage]:
            storageResources.dynamo.pipelineExecutionLogsStorageTable.tableName,
        // Pipeline + workflow V2 data model tables
        [RESOURCE_PARAM_KEYS.dynamoTables.pipelineStorageV2]:
            storageResources.dynamo.pipelineStorageTableV2.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.pipelineTemplatesStorage]:
            storageResources.dynamo.pipelineTemplatesStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.pipelineTemplateTagSchemaStorage]:
            storageResources.dynamo.pipelineTemplateTagSchemaStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.workflowStorageV2]:
            storageResources.dynamo.workflowStorageTableV2.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.workflowTriggersStorage]:
            storageResources.dynamo.workflowTriggersStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.workflowExecutionLocksStorage]:
            storageResources.dynamo.workflowExecutionLocksStorageTable.tableName,
        // Published whatever the queue switch says, like the table itself: a run still QUEUED when the
        // queue is turned off is aborted (and its status read) through this name.
        [RESOURCE_PARAM_KEYS.dynamoTables.workflowExecutionQueueStorage]:
            storageResources.dynamo.workflowExecutionQueueStorageTable.tableName,
        // Vector search tables
        [RESOURCE_PARAM_KEYS.dynamoTables.vectorEmbeddingsStorage]:
            storageResources.dynamo.vectorEmbeddingsStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.largeObjectCopyJobsStorage]:
            storageResources.dynamo.largeObjectCopyJobsStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.zipDownloadRequestsStorage]:
            storageResources.dynamo.zipDownloadRequestsStorageTable.tableName,
        // Only when audit log search is on: the handle table is always built, but nothing reads it otherwise.
        ...(storageResources.dynamo.auditLogQueriesStorageTable &&
        Config.isAuditSearchEnabled(config)
            ? {
                  [RESOURCE_PARAM_KEYS.dynamoTables.auditLogQueriesStorage]:
                      storageResources.dynamo.auditLogQueriesStorageTable.tableName,
              }
            : {}),
        // Only when upload sessions are enabled: the files table does not exist otherwise.
        ...(storageResources.uploadSessions
            ? {
                  [RESOURCE_PARAM_KEYS.dynamoTables.uploadSessionFilesStorage]:
                      storageResources.uploadSessions.filesStorageTable.tableName,
              }
            : {}),
        // Compliance tables
        [RESOURCE_PARAM_KEYS.dynamoTables.complianceSchemaStorage]:
            storageResources.dynamo.complianceSchemaStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.complianceAssetStateStorage]:
            storageResources.dynamo.complianceAssetStateStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.complianceEvaluationStorage]:
            storageResources.dynamo.complianceEvaluationStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.complianceCascadeStorage]:
            storageResources.dynamo.complianceCascadeStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTables.complianceAuditStorage]:
            storageResources.dynamo.complianceAuditStorageTable.tableName,
        [RESOURCE_PARAM_KEYS.s3Buckets.assetAuxiliary]:
            storageResources.s3.assetAuxiliaryBucket.bucketName,
        [RESOURCE_PARAM_KEYS.s3Buckets.artefacts]: storageResources.s3.artefactsBucket.bucketName,
        [RESOURCE_PARAM_KEYS.cloudwatchLogGroups.auditAuthentication]:
            storageResources.cloudWatchAuditLogGroups.authentication.logGroupName,
        [RESOURCE_PARAM_KEYS.cloudwatchLogGroups.auditAuthorization]:
            storageResources.cloudWatchAuditLogGroups.authorization.logGroupName,
        [RESOURCE_PARAM_KEYS.cloudwatchLogGroups.auditFileUpload]:
            storageResources.cloudWatchAuditLogGroups.fileUpload.logGroupName,
        [RESOURCE_PARAM_KEYS.cloudwatchLogGroups.auditFileDownload]:
            storageResources.cloudWatchAuditLogGroups.fileDownload.logGroupName,
        [RESOURCE_PARAM_KEYS.cloudwatchLogGroups.auditFileDownloadStreamed]:
            storageResources.cloudWatchAuditLogGroups.fileDownloadStreamed.logGroupName,
        [RESOURCE_PARAM_KEYS.cloudwatchLogGroups.auditAuthOther]:
            storageResources.cloudWatchAuditLogGroups.authOther.logGroupName,
        [RESOURCE_PARAM_KEYS.cloudwatchLogGroups.auditAuthChanges]:
            storageResources.cloudWatchAuditLogGroups.authChanges.logGroupName,
        [RESOURCE_PARAM_KEYS.cloudwatchLogGroups.auditActions]:
            storageResources.cloudWatchAuditLogGroups.actions.logGroupName,
        [RESOURCE_PARAM_KEYS.cloudwatchLogGroups.auditErrors]:
            storageResources.cloudWatchAuditLogGroups.errors.logGroupName,
        // Integration surface — resolved by externally owned pipeline bridge stacks, not handlers. The
        // workflow role ARN and import function name of the same surface are published late-bound by
        // ApiBuilder2, which builds after this registry is materialized.
        [RESOURCE_PARAM_KEYS.integration.orchestrationBusArn]:
            storageResources.eventBridge.orchestrationBus.eventBusArn,
        [RESOURCE_PARAM_KEYS.integration.orchestrationEventSourcePrefix]:
            storageResources.eventBridge.eventSourcePrefix,
        // Deprecated tables — published for data-migration tooling only
        [RESOURCE_PARAM_KEYS.dynamoTablesLegacy.assetVersionsStorageV1]:
            assetVersionsStorageTableV1.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTablesLegacy.assetFileVersionsStorageV1]:
            assetFileVersionsStorageTableV1.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTablesLegacy.assetLinksStorage]:
            assetLinksStorageTableDeprecated.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTablesLegacy.metadataStorage]:
            metadataStorageTableLegacy.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTablesLegacy.metadataSchemaStorage]:
            metadataSchemaStorageTableLegacy.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTablesLegacy.tagStorage]:
            storageResources.dynamo.tagStorageTableLegacy.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTablesLegacy.tagTypeStorage]:
            storageResources.dynamo.tagTypeStorageTableLegacy.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTablesLegacy.commentStorageV1]: commentStorageTableV1.tableName,
        [RESOURCE_PARAM_KEYS.dynamoTablesLegacy.subscriptionsStorageV1]:
            subscriptionsStorageTableV1.tableName,
    };
    Object.entries(resourceNameParamValues).forEach(([paramKey, value]) => {
        resourceNameRegistry.register({ paramKey, value });
    });

    // Scoped to the bucket-sync dead-letter queues rather than the stack: every bucket-sync source queue
    // carries a redrive policy, so a source queue added here later without one is still reported.
    if (bucketSyncDlqs.length > 0) {
        NagSuppressions.addResourceSuppressions(
            bucketSyncDlqs,
            [
                {
                    id: "AwsSolutions-SQS3",
                    reason: "This queue is the dead-letter queue of a bucket-sync source queue and so terminates that queue's redrive chain; a redrive policy of its own would only move the same failed S3 notification to a further queue.",
                },
            ],
            true
        );
    }

    //Return final storage resource object
    return storageResources;
}
