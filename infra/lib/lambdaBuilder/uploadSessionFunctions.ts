/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as lambda from "aws-cdk-lib/aws-lambda";
import * as eventsources from "aws-cdk-lib/aws-lambda-event-sources";
import * as iam from "aws-cdk-lib/aws-iam";
import * as cloudwatch from "aws-cdk-lib/aws-cloudwatch";
import * as dynamodb from "aws-cdk-lib/aws-dynamodb";
import * as apigateway from "aws-cdk-lib/aws-apigatewayv2";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as path from "path";
import { Construct } from "constructs";
import { Duration, Names } from "aws-cdk-lib";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import { LAMBDA_PYTHON_RUNTIME } from "../../config/config";
import { storageResources } from "../nestedStacks/storage/storageBuilder-nestedStack";
import {
    addIamNagSuppressions,
    globalLambdaEnvironmentsAndPermissions,
    grantExternalAssetBucketKmsKeys,
    grantPagingTokenSecretRead,
    kmsKeyLambdaPermissionAddToResourcePolicy,
    setupSecurityAndLoggingEnvironmentAndPermissions,
    suppressCdkNagDynamoStreamListWildcard,
    suppressCdkNagLambda,
    suppressCdkNagErrorsByGrantReadWrite,
    tagRuntimeBucketAccess,
} from "../helper/security";
import * as s3AssetBuckets from "../helper/s3AssetBuckets";
import * as Config from "../../config/config";
import { grantLargeObjectCopyStart } from "./assetFunctions";
import { UploadSessionQueues } from "../nestedStacks/apiLambda/constructs/uploadSessionQueues";

/**
 * The routes of the resumable upload session service (backend common/apiRoutes.py UPLOAD_SESSION_ROUTES,
 * one entry per route and method; `routePath` is the API Gateway template). `test/api/apiRouteBackendCdkParity.test.ts`
 * holds the two lists equal.
 */
export const UPLOAD_SESSION_ROUTES: ReadonlyArray<{
    routePath: string;
    method: apigateway.HttpMethod;
}> = [
    { routePath: "/uploads/sessions", method: apigateway.HttpMethod.GET },
    { routePath: "/uploads/sessions", method: apigateway.HttpMethod.POST },
    { routePath: "/uploads/sessions/{uploadId}", method: apigateway.HttpMethod.GET },
    { routePath: "/uploads/sessions/{uploadId}/cancel", method: apigateway.HttpMethod.POST },
    { routePath: "/uploads/sessions/{uploadId}/complete", method: apigateway.HttpMethod.POST },
    { routePath: "/uploads/sessions/{uploadId}/files", method: apigateway.HttpMethod.GET },
    { routePath: "/uploads/sessions/{uploadId}/files", method: apigateway.HttpMethod.POST },
    {
        routePath: "/uploads/sessions/{uploadId}/files/complete",
        method: apigateway.HttpMethod.POST,
    },
    {
        routePath: "/uploads/sessions/{uploadId}/files/{fileId}/skip",
        method: apigateway.HttpMethod.POST,
    },
    {
        routePath: "/uploads/sessions/{uploadId}/files/{fileId}/complete",
        method: apigateway.HttpMethod.POST,
    },
    {
        routePath: "/uploads/sessions/{uploadId}/files/{fileId}/parts/urls",
        method: apigateway.HttpMethod.POST,
    },
    { routePath: "/uploads/sessions/{uploadId}/parts/urls", method: apigateway.HttpMethod.POST },
];

/** The key prefix (under the bucket's baseAssetsPrefix) every staged session object lives under. */
export const UPLOAD_SESSION_STAGING_PREFIX = "temp-uploads/";

/** Records per stream batch of the cleanup function, retries of a failed batch before its dead-letter queue. */
export const UPLOAD_SESSION_CLEANUP_BATCH_SIZE = 10;
export const UPLOAD_SESSION_CLEANUP_RETRY_ATTEMPTS = 3;
/** The construct id prefix DynamoEventSource gives its mapping; the logical id of the stream mapping is pinned by it (S1-D1). */
export const UPLOAD_SESSION_CLEANUP_MAPPING_ID_PREFIX = "DynamoDBEventSource:";
/** The construct id prefix SqsEventSource gives its mapping; the logical id of the finaliser's mapping is pinned by it (S1-D1). */
export const UPLOAD_SESSION_FINALISER_MAPPING_ID_PREFIX = "SqsEventSource:";

/**
 * The finaliser consumer: messages per invocation, and its timeout. The queue's visibility timeout is six
 * times the timeout (spec section 12; storageBuilder UPLOAD_SESSION_FINALISER_VISIBILITY_TIMEOUT), so a
 * message that is still being worked is never delivered again.
 */
export const UPLOAD_SESSION_FINALISER_BATCH_SIZE = 5;
export const UPLOAD_SESSION_FINALISER_TIMEOUT = Duration.minutes(5);

/** The detail type of the event a session that has ended publishes; the uploadSession workflow trigger fires on it (#2933). */
export const UPLOAD_SESSION_COMPLETED_DETAIL_TYPE = "uploadSession.completed";
/** The EventBridge detail types the session functions publish on the orchestration bus (backend common/uploadSessionEvents.py). */
export const UPLOAD_SESSION_EVENT_DETAIL_TYPES = [
    UPLOAD_SESSION_COMPLETED_DETAIL_TYPE,
    "uploadSession.expired",
];
/** The suffix after the deployment's event source prefix of the Source of those events. */
export const UPLOAD_SESSION_EVENT_SOURCE_SUFFIX = ".uploadSession.*";
/** The same suffix without the wildcard, as a prefix match of an EventBridge rule's source. */
export const UPLOAD_SESSION_EVENT_SOURCE_PREFIX_SEGMENT = ".uploadSession.";

/** The environment variables that carry app.uploadSessions.* to the session service (read by common/uploadSessions.py). */
export function uploadSessionEnvironment(config: Config.Config): Record<string, string> {
    // getConfig() fills every key; the defaults cover a Config built without it (a test's synth of a
    // hand-edited config), so the function always carries a complete set.
    const block = { ...Config.UPLOAD_SESSIONS_DEFAULTS, ...(config.app.uploadSessions ?? {}) };
    return {
        UPLOAD_SESSIONS_EXPIRY_DAYS: String(block.expiryDays),
        UPLOAD_SESSIONS_MAX_OPEN_SESSIONS_PER_USER: String(block.maxOpenSessionsPerUser),
        UPLOAD_SESSIONS_DEFAULT_PART_SIZE_MIB: String(block.defaultPartSizeMiB),
        UPLOAD_SESSIONS_MAX_FILES_PER_SESSION: String(block.maxFilesPerSession),
        UPLOAD_SESSIONS_MAX_SESSION_BYTES_GIB: String(block.maxSessionBytesGiB),
        UPLOAD_SESSIONS_MAX_OPEN_BYTES_PER_USER_GIB: String(block.maxOpenBytesPerUserGiB),
        UPLOAD_SESSIONS_URL_EXPIRY_SECONDS: String(block.urlExpirySeconds),
        UPLOAD_SESSIONS_CLIENT_REQUESTS_PER_SECOND: String(block.clientRequestsPerSecond),
        UPLOAD_SESSIONS_MOVE_MAX_CONCURRENCY: String(block.moveMaxConcurrency),
    };
}

/** The orchestration bus the session events go to (the backend reads ORCHESTRATION_BUS_NAME and the prefix). */
export function uploadSessionEventEnvironment(
    storageResources: storageResources
): Record<string, string> {
    return {
        ORCHESTRATION_BUS_NAME: storageResources.eventBridge.orchestrationBus.eventBusName,
        ORCHESTRATION_EVENT_SOURCE_PREFIX: storageResources.eventBridge.eventSourcePrefix,
    };
}

/**
 * PutEvents on the orchestration bus, limited to the two events of an upload session: a request is allowed
 * only when every entry carries a Source under this deployment's prefix and one of the two detail types
 * (a PutEvents request carries a set of entries, so the condition keys are multi-valued and take
 * ForAllValues).
 */
export function grantUploadSessionEventPublish(
    fun: lambda.Function,
    storageResources: storageResources
): void {
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["events:PutEvents"],
            resources: [storageResources.eventBridge.orchestrationBus.eventBusArn],
            conditions: {
                "ForAllValues:StringLike": {
                    "events:source": `${storageResources.eventBridge.eventSourcePrefix}${UPLOAD_SESSION_EVENT_SOURCE_SUFFIX}`,
                },
                "ForAllValues:StringEquals": {
                    "events:detail-type": UPLOAD_SESSION_EVENT_DETAIL_TYPES,
                },
            },
        })
    );
}

/**
 * Grants named DynamoDB actions on one table, and on its indexes when `withIndexes` is true (a query on an
 * index is denied without the index ARN). Used where a function calls a few operations on a table and a
 * whole-table grant (read/write) would also allow deletes and batch writes.
 */
export function grantTableActions(
    fun: lambda.Function,
    table: dynamodb.ITable,
    actions: string[],
    withIndexes: boolean
): void {
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: actions.map((a) => `dynamodb:${a}`),
            resources: withIndexes
                ? [table.tableArn, `${table.tableArn}/index/*`]
                : [table.tableArn],
        })
    );
}

/** The object key pattern of the staged objects of one registered asset bucket (its prefix is "/" at the root). */
export function stagedObjectKeyPattern(bucketPrefix: string): string {
    const normalized = s3AssetBuckets.normalizeAssetBucketPrefix(bucketPrefix);
    return `${normalized === "/" ? "" : normalized}${UPLOAD_SESSION_STAGING_PREFIX}*`;
}

/**
 * The S3 actions on staged upload objects: the session routes stage, read, complete and delete them, and
 * create, list and abort their multipart uploads (`s3:PutObjectAcl` for the bucket-owner-full-control ACL the
 * multipart upload is created with, as the older upload function's `s3:PutObject*` grant covers). The cleanup
 * function only aborts, lists parts and deletes.
 */
export const STAGED_OBJECT_ACTIONS = {
    routes: [
        "s3:GetObject",
        "s3:GetObjectVersion",
        "s3:PutObject",
        "s3:PutObjectAcl",
        "s3:AbortMultipartUpload",
        "s3:ListMultipartUploadParts",
        "s3:DeleteObject",
        "s3:DeleteObjectVersion",
    ],
    cleanup: [
        "s3:AbortMultipartUpload",
        "s3:ListMultipartUploadParts",
        "s3:DeleteObject",
        "s3:DeleteObjectVersion",
    ],
};
/**
 * Bucket-level S3 actions that take the `s3:prefix` condition key (AWS Service Reference, Amazon S3: ListBucket
 * and ListBucketVersions): they are granted only for the staging prefix. Without a prefix S3 answers a missing
 * key with 403 instead of 404, which is what `s3:ListBucket` is here for.
 */
export const STAGED_PREFIX_BUCKET_ACTIONS = ["s3:ListBucket", "s3:ListBucketVersions"];
/**
 * Bucket-level actions with no `s3:prefix` condition key: listing a bucket's multipart uploads (the code
 * passes the staged key as the prefix, and no object key or version is returned beyond in-progress uploads)
 * and the bucket's Region.
 */
export const STAGED_BUCKET_ACTIONS = ["s3:ListBucketMultipartUploads", "s3:GetBucketLocation"];

/**
 * Grants a function access to the staged upload objects of every asset bucket, and to nothing else in
 * the bucket's objects: object actions are limited to `<baseAssetsPrefix>temp-uploads/*`, in one statement
 * for all buckets (so a deployment with many external buckets does not multiply the policy). ListBucket and
 * ListBucketVersions are limited by an `s3:prefix` condition to the same prefix (`StringLikeIfExists`: a
 * HeadObject request carries no prefix and still needs the list permission for its 404). KMS access to an
 * external bucket's key follows the other asset bucket grants.
 */
export function grantStagedUploadAccess(fun: lambda.Function, mode: "routes" | "cleanup"): void {
    const records = s3AssetBuckets.getS3AssetBucketRecords();
    if (records.length > 0) {
        fun.addToRolePolicy(
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: STAGED_OBJECT_ACTIONS[mode],
                resources: records.map((record) =>
                    record.bucket.arnForObjects(stagedObjectKeyPattern(record.prefix))
                ),
            })
        );
        // One statement per distinct staging prefix, each limited to that prefix.
        const patterns = Array.from(
            new Set(records.map((record) => stagedObjectKeyPattern(record.prefix)))
        );
        for (const pattern of patterns) {
            fun.addToRolePolicy(
                new iam.PolicyStatement({
                    effect: iam.Effect.ALLOW,
                    actions: STAGED_PREFIX_BUCKET_ACTIONS,
                    resources: records
                        .filter((record) => stagedObjectKeyPattern(record.prefix) === pattern)
                        .map((record) => record.bucket.bucketArn),
                    conditions: { StringLikeIfExists: { "s3:prefix": [pattern] } },
                })
            );
        }
        fun.addToRolePolicy(
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: STAGED_BUCKET_ACTIONS,
                resources: records.map((record) => record.bucket.bucketArn),
            })
        );
    }
    grantExternalAssetBucketKmsKeys(fun);
    // A bucket registered at run time admits the role by its access tags (#1735). Both modes write staged objects
    // (the routes create and complete them, the cleanup deletes them), so both carry the write tag.
    tagRuntimeBucketAccess(fun.role, "readWrite");
}

/**
 * The finaliser's access to the asset buckets: it reads the staged objects under `<prefix>temp-uploads/`,
 * writes the final object, and removes the staged one, all under the key prefix of each registered bucket
 * entry (an entry with a prefix reaches only that prefix; an entry at the bucket root reaches the bucket's
 * keys). Named actions, not the whole read/write family: the copy and head reads (GetObject,
 * GetObjectVersion), the final write (PutObject, PutObjectAcl for the bucket-owner-full-control ACL), the
 * deletes of staged objects and landed leftovers, and the multipart abort and part listing of its cleanup.
 * The bucket-level list actions have no prefix condition because HeadObject on a missing key needs them.
 */
export function grantFinaliserAssetBucketAccess(fun: lambda.Function): void {
    const records = s3AssetBuckets.getS3AssetBucketRecords();
    if (records.length > 0) {
        fun.addToRolePolicy(
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: FINALISER_OBJECT_ACTIONS,
                resources: records.map((record) => {
                    const normalized = s3AssetBuckets.normalizeAssetBucketPrefix(record.prefix);
                    return record.bucket.arnForObjects(normalized === "/" ? "*" : `${normalized}*`);
                }),
            })
        );
        fun.addToRolePolicy(
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: FINALISER_BUCKET_ACTIONS,
                resources: records.map((record) => record.bucket.bucketArn),
            })
        );
    }
    grantExternalAssetBucketKmsKeys(fun);
    // A bucket registered at run time admits the role by its access tags (#1735): the finaliser writes assets.
    tagRuntimeBucketAccess(fun.role, "readWrite");
    suppressFinaliserBucketGrants(fun);
}

/** The bucket actions of the finaliser: head and version listing of a key, and the leftover multipart sweep. */
export const FINALISER_BUCKET_ACTIONS = [
    "s3:ListBucket",
    "s3:ListBucketVersions",
    "s3:ListBucketMultipartUploads",
    "s3:GetBucketLocation",
];

/** The object actions of the finaliser (see grantFinaliserAssetBucketAccess). */
export const FINALISER_OBJECT_ACTIONS = [
    "s3:GetObject",
    "s3:GetObjectVersion",
    "s3:PutObject",
    "s3:PutObjectAcl",
    "s3:DeleteObject",
    "s3:DeleteObjectVersion",
    "s3:AbortMultipartUpload",
    "s3:ListMultipartUploadParts",
];

function suppressFinaliserBucketGrants(scope: Construct): void {
    suppressCdkNagErrorsByGrantReadWrite(scope);
    addIamNagSuppressions(scope, [
        {
            id: "AwsSolutions-IAM5",
            reason:
                "Objects under the key prefix of one registered asset bucket entry: the finaliser moves staged " +
                "upload files into the assets of that bucket, whose keys Amazon S3 expresses only as a prefix " +
                "wildcard. The grant names its actions and no other bucket.",
            appliesTo: [
                { regex: "/^Resource::<.*Bucket.*\\.Arn>/.*\\*$/g" },
                { regex: "/^Resource::arn:[a-z-]+:s3:::[^/\\*?]+/.*\\*$/g" },
            ],
        },
    ]);
}

function suppressStagedObjectGrants(scope: Construct): void {
    suppressCdkNagErrorsByGrantReadWrite(scope);
    addIamNagSuppressions(scope, [
        {
            id: "AwsSolutions-IAM5",
            reason:
                "Staged upload objects of one named asset bucket: the grant is limited to the key prefix " +
                "<baseAssetsPrefix>temp-uploads/, where upload sessions stage their files, so it reaches " +
                "no asset file. Amazon S3 expresses a key prefix only as a wildcard.",
            appliesTo: [
                { regex: "/^Resource::<.*Bucket.*\\.Arn>/.*temp-uploads/\\*$/g" },
                { regex: "/^Resource::arn:[a-z-]+:s3:::[^/\\*?]+/.*temp-uploads/\\*$/g" },
                { regex: "/^Action::s3:.*$/g" },
            ],
        },
    ]);
}

/**
 * The resumable upload session service (`handlers/assets/uploadSessionService.py`): one function for the
 * routes under `/uploads/sessions`, with a role of its own (it does not reuse the upload function's). Built
 * only when `app.uploadSessions.enabled` is true. The timeout equals the API Gateway integration timeout:
 * every route answers within its own 20 second budget, and a longer function would keep running after the
 * API answered 504.
 */
export function buildUploadSessionService(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const sessions = storageResources.uploadSessions;
    if (!sessions) {
        throw new Error(
            "buildUploadSessionService needs the upload session resources from the storage stack."
        );
    }
    const name = "uploadSessionService";
    const fun = new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        handler: `handlers.assets.${name}.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.seconds(config.app.api.apiGatewayRest.apiGatewayTimeoutTime),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? vpc
                : undefined, //Use VPC when flagged to use for all lambdas
        vpcSubnets:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? { subnets: subnets }
                : undefined,
        environment: {
            ...uploadSessionEnvironment(config),
            UPLOAD_SESSIONS_FINALISER_QUEUE_URL: sessions.finaliserQueue.queueUrl,
            ...uploadSessionEventEnvironment(storageResources),
        },
    });

    // Session heads (and their per-user, per-asset and rate-limit items) and file items: only the actions the
    // handler calls (read from its code: heads are queried by id and by the user index, written with a
    // conditional put and updated; file items are put, read, queried, updated and deleted, singly and in batches
    // when an asset removal clears a session). No scan, no table-wide read or write grant.
    grantTableActions(
        fun,
        storageResources.dynamo.assetUploadsStorageTable,
        ["PutItem", "Query", "UpdateItem"],
        true
    );
    grantTableActions(
        fun,
        sessions.filesStorageTable,
        ["BatchWriteItem", "DeleteItem", "GetItem", "PutItem", "Query", "UpdateItem"],
        false
    );
    // Tier 2 reads the stored asset; registration reads the database's extension rule and the bucket
    // registration (the Region-routing S3 client also resolves a bucket's Region through that table).
    grantTableActions(fun, storageResources.dynamo.assetStorageTable, ["GetItem", "Query"], true);
    grantTableActions(fun, storageResources.dynamo.databaseStorageTable, ["GetItem"], false);
    grantTableActions(
        fun,
        storageResources.dynamo.s3AssetBucketsStorageTable,
        ["GetItem", "Query"],
        true
    );
    // The finaliser's work ranges. Only sends: the consumer is another function.
    sessions.finaliserQueue.grantSendMessages(fun);
    grantPagingTokenSecretRead(fun, storageResources);
    // The session's expiry event, published by the call that cleans an expired session.
    grantUploadSessionEventPublish(fun, storageResources);

    grantStagedUploadAccess(fun, "routes");
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagLambda(fun);
    suppressStagedObjectGrants(scope);
    return fun;
}

/**
 * The stream cleanup function (`handlers/assets/uploadSessionCleanup.py`): DynamoDB removes a session
 * file item by time to live, and the item's old image reaches this function, which aborts the file's
 * multipart upload and deletes its staged object (expiry layer 5). Built only when
 * `app.uploadSessions.enabled` is true. It reads no table: everything it needs is on the old image. A
 * batch it cannot clean is retried, then dead-lettered (the cleanup dead-letter queue and its alarm, built in
 * the same stack by buildUploadSessionQueues).
 */
export function buildUploadSessionCleanup(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    queues: UploadSessionQueues,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const sessions = storageResources.uploadSessions;
    if (!sessions) {
        throw new Error(
            "buildUploadSessionCleanup needs the upload session resources from the storage stack."
        );
    }
    const name = "uploadSessionCleanup";
    const fun = new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        handler: `handlers.assets.${name}.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(2),
        memorySize: 512,
        vpc:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? vpc
                : undefined,
        vpcSubnets:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? { subnets: subnets }
                : undefined,
    });

    // Only the Region-routing S3 client's bucket Region lookup reads a table.
    storageResources.dynamo.s3AssetBucketsStorageTable.grantReadData(fun);
    grantStagedUploadAccess(fun, "cleanup");

    // Only removals DynamoDB made by time to live reach the function (the handler checks again).
    const filters = [
        lambda.FilterCriteria.filter({
            eventName: lambda.FilterRule.isEqual("REMOVE"),
            userIdentity: {
                type: lambda.FilterRule.isEqual("Service"),
                principalId: lambda.FilterRule.isEqual("dynamodb.amazonaws.com"),
            },
        }),
    ];
    const deadLetter = new eventsources.SqsDlq(queues.streamCleanupDlq);
    // GovCloud and EU Sovereign Lambda reject Tags on an event source mapping, which the high-level
    // addEventSource() stamps from the stack tags; there the mapping is built directly and its Tags
    // removed (test/partition/eventSourceMappingGovCloudTags.test.ts).
    if (config.app.govCloud.enabled) {
        sessions.filesStorageTable.grantStreamRead(fun);
        queues.streamCleanupDlq.grantSendMessages(fun);
        const esm = new lambda.EventSourceMapping(scope, "UploadSessionCleanupStreamEventSource", {
            eventSourceArn: sessions.filesStorageTable.tableStreamArn!,
            target: fun,
            startingPosition: lambda.StartingPosition.TRIM_HORIZON,
            batchSize: UPLOAD_SESSION_CLEANUP_BATCH_SIZE,
            bisectBatchOnError: true,
            retryAttempts: UPLOAD_SESSION_CLEANUP_RETRY_ATTEMPTS,
            reportBatchItemFailures: true,
            onFailure: deadLetter,
            filters,
        });
        (esm.node.defaultChild as lambda.CfnEventSourceMapping).addPropertyDeletionOverride("Tags");
    } else {
        // The mapping DynamoEventSource builds, under the construct id it built it with (S1-D1):
        // `DynamoDBEventSource:<unique id of the table's own node>`. The files table reaches this stack as a
        // handle with another node id, and an event source on the handle would get a new logical id, which an
        // upgrade over a deployed stack cannot create (Lambda allows one mapping per function and stream).
        sessions.filesStorageTable.grantStreamRead(fun);
        queues.streamCleanupDlq.grantSendMessages(fun);
        fun.addEventSourceMapping(
            `${UPLOAD_SESSION_CLEANUP_MAPPING_ID_PREFIX}${sessions.filesStorageTableNodeId}`,
            {
                eventSourceArn: sessions.filesStorageTable.tableStreamArn!,
                startingPosition: lambda.StartingPosition.TRIM_HORIZON,
                batchSize: UPLOAD_SESSION_CLEANUP_BATCH_SIZE,
                bisectBatchOnError: true,
                retryAttempts: UPLOAD_SESSION_CLEANUP_RETRY_ATTEMPTS,
                reportBatchItemFailures: true,
                onFailure: deadLetter,
                filters,
            }
        );
    }

    new cloudwatch.Alarm(scope, "UploadSessionStreamCleanupErrorsAlarm", {
        alarmName: `${config.name}-${config.app.baseStackName}-uploadSessionStreamCleanupErrors`,
        alarmDescription:
            "The upload session stream cleanup function raised errors. Files removed by time to live " +
            "may still hold a multipart upload or a staged object; check the function's logs and the cleanup " +
            "dead-letter queue (runbook: orphan multipart uploads).",
        metric: fun.metricErrors({ period: Duration.minutes(5), statistic: cloudwatch.Stats.SUM }),
        threshold: 0,
        comparisonOperator: cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
        evaluationPeriods: 1,
        treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
    });

    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagLambda(fun);
    suppressCdkNagDynamoStreamListWildcard(fun);
    suppressStagedObjectGrants(scope);
    return fun;
}

/**
 * The finaliser (`handlers/assets/uploadSessionFinaliser.py`): the consumer of the finaliser queue. It moves
 * staged session files into their asset, completes the multipart upload of a file over 1 GiB, runs the
 * delayed second cleanup pass of a cancelled session, settles a session and publishes its completion
 * event. Built only when `app.uploadSessions.enabled` is true.
 *
 * - Batch of 5 messages with partial-batch failure reporting (a failed message returns to the queue; after its
 *   receive count it lands in the finaliser dead-letter queue, which has an alarm).
 * - `maxConcurrency` (`app.uploadSessions.moveMaxConcurrency`, 2 to 20) caps the invocations the queue drives,
 *   so a 100,000-file session cannot take the account's concurrency. No concurrency is reserved for the function:
 *   reserved concurrency is taken from the account's unreserved pool, and an account with a low Lambda limit
 *   could not deploy a feature that is on by default.
 * - Timeout of 5 minutes against the queue's 30 minute visibility timeout.
 * - A file over the large object copy threshold (5 GiB) is handed to the copy engine, so the finaliser holds
 *   the starter grants (`grantLargeObjectCopyStart`); the engine reports back through this queue.
 * - Asset buckets: it writes a file's final object and reads the asset's keys to classify its type, so it holds
 *   the read/write grant the other upload functions hold. It makes no Casbin check: the permission was decided
 *   when the session was completed.
 */
export function buildUploadSessionFinaliser(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    queues: UploadSessionQueues,
    sendEmailFunction: lambda.IFunction,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const sessions = storageResources.uploadSessions;
    if (!sessions) {
        throw new Error(
            "buildUploadSessionFinaliser needs the upload session resources from the storage stack."
        );
    }
    const name = "uploadSessionFinaliser";
    const block = { ...Config.UPLOAD_SESSIONS_DEFAULTS, ...(config.app.uploadSessions ?? {}) };
    const fun = new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        handler: `handlers.assets.${name}.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: UPLOAD_SESSION_FINALISER_TIMEOUT,
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? vpc
                : undefined,
        vpcSubnets:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? { subnets: subnets }
                : undefined,
        environment: {
            ...uploadSessionEnvironment(config),
            UPLOAD_SESSIONS_FINALISER_QUEUE_URL: queues.finaliserQueue.queueUrl,
            ...uploadSessionEventEnvironment(storageResources),
            SEND_EMAIL_FUNCTION_NAME: sendEmailFunction.functionName,
        },
    });

    // Only the table actions the finaliser calls (AWS Service Reference, Amazon DynamoDB: GetItem, Query and
    // UpdateItem; no put, delete, batch or scan). Session heads and files: it reads, queries by session and
    // updates (claims, outcomes, settle, event claim). The asset: it reads it, queries its location index (the
    // locations of nested assets) and updates its type. The database and the bucket registration are read.
    grantTableActions(
        fun,
        storageResources.dynamo.assetUploadsStorageTable,
        ["Query", "UpdateItem"],
        false
    );
    grantTableActions(fun, sessions.filesStorageTable, ["GetItem", "Query", "UpdateItem"], false);
    grantTableActions(
        fun,
        storageResources.dynamo.assetStorageTable,
        ["GetItem", "Query", "UpdateItem"],
        true
    );
    grantTableActions(fun, storageResources.dynamo.databaseStorageTable, ["GetItem"], false);
    grantTableActions(
        fun,
        storageResources.dynamo.s3AssetBucketsStorageTable,
        ["GetItem", "Query"],
        true
    );
    // Consumes its queue, and sends the next range, a retry and the moves of a file it just staged.
    queues.finaliserQueue.grantConsumeMessages(fun);
    queues.finaliserQueue.grantSendMessages(fun);
    grantUploadSessionEventPublish(fun, storageResources);
    // One subscription email per settled session, as the upload completion sends one (invoke of that one function).
    sendEmailFunction.grantInvoke(fun);
    grantLargeObjectCopyStart(fun, storageResources, config);
    grantFinaliserAssetBucketAccess(fun);

    // GovCloud and EU Sovereign Lambda reject Tags on an event source mapping, which the high-level
    // addEventSource() stamps from the stack tags; there the mapping is built directly and its Tags
    // removed (test/partition/eventSourceMappingGovCloudTags.test.ts).
    if (config.app.govCloud.enabled) {
        const esm = new lambda.EventSourceMapping(scope, "UploadSessionFinaliserSqsEventSource", {
            eventSourceArn: queues.finaliserQueue.queueArn,
            target: fun,
            batchSize: UPLOAD_SESSION_FINALISER_BATCH_SIZE,
            // Emits FunctionResponseTypes: ["ReportBatchItemFailures"]; without it Lambda ignores the
            // handler's batchItemFailures and deletes the whole batch on a 200.
            reportBatchItemFailures: true,
            maxConcurrency: block.moveMaxConcurrency,
        });
        (esm.node.defaultChild as lambda.CfnEventSourceMapping).addPropertyDeletionOverride("Tags");
    } else {
        // The mapping SqsEventSource builds, under the construct id it would build it with:
        // `SqsEventSource:<unique id of the queue's node>`. The queue is built in this stack
        // (buildUploadSessionQueues), so its logical id follows the queue; the queue moved here from the storage
        // stack, which replaced it, and a new queue is a new event source, which Lambda accepts beside the old.
        queues.finaliserQueue.grantConsumeMessages(fun);
        fun.addEventSourceMapping(
            `${UPLOAD_SESSION_FINALISER_MAPPING_ID_PREFIX}${Names.nodeUniqueId(
                queues.finaliserQueue.node
            )}`,
            {
                eventSourceArn: queues.finaliserQueue.queueArn,
                batchSize: UPLOAD_SESSION_FINALISER_BATCH_SIZE,
                reportBatchItemFailures: true,
                maxConcurrency: block.moveMaxConcurrency,
            }
        );
    }

    new cloudwatch.Alarm(scope, "UploadSessionFinaliserErrorsAlarm", {
        alarmName: `${config.name}-${config.app.baseStackName}-uploadSessionFinaliserErrors`,
        alarmDescription:
            "The upload session finaliser raised errors. Staged files may be waiting to move into their assets; " +
            "check the function's logs and the finaliser dead-letter queue (runbook: stuck upload sessions).",
        metric: fun.metricErrors({ period: Duration.minutes(5), statistic: cloudwatch.Stats.SUM }),
        threshold: 0,
        comparisonOperator: cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
        evaluationPeriods: 1,
        treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
    });

    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagLambda(fun);
    suppressCdkNagErrorsByGrantReadWrite(scope);
    return fun;
}
