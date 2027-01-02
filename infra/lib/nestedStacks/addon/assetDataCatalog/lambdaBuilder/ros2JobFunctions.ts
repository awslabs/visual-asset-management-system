/*
 * Asset Data Catalog add-on: the ROS 2 job function. It is the backend of the three ROS 2 job kinds of the core Jobs
 * framework (the core jobs service invokes it for launch, reconcile, cancel and an output's download link) and
 * serves the two add-on-only routes, a job's outputs page and its promotion.
 *
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { Stack } from "aws-cdk-lib";
import * as batch from "aws-cdk-lib/aws-batch";
import * as iam from "aws-cdk-lib/aws-iam";
import * as lambda from "aws-cdk-lib/aws-lambda";
import { Construct } from "constructs";
import * as Config from "../../../../../config/config";
import { assetDataCatalogRos2JobEnvironment } from "../../../../../config/addon/assetDataCatalogRos2Config";
import { ADDON_PIPELINE_TAG_VALUES } from "../../../../../common/addonPipelineTagValues";
import {
    CATALOG_OBJECT_ACL,
    addIamNagSuppressions,
    catalogBasePrefix,
    catalogEligibleAssetBucketRecords,
    grantCatalogAccessToAllAssetBuckets,
} from "../../../../helper/security";
import { pipelineJobTags } from "../../../pipelines/constructs/pipelineJobTags";
import {
    AssetDataCatalogFunctionProps,
    buildAssetDataCatalogBackendFunction,
    dynamoStatement,
    grantCatalogTable,
} from "./assetDataCatalogFunctions";

/** The auxiliary-bucket prefix of the job requests and results the launcher writes and reads. */
export const ROS2_JOB_AUX_PREFIX = "pipelines/system-asset-data-catalog/ros2/";

/**
 * The add-on-only job routes, under `/addon/data-catalog/database/{databaseId}/assets/{assetId}`. Start, list, read
 * and cancel are the core `/jobs` routes (kinds `addon.assetDataCatalog.ros2.*`).
 */
export const ROS2_JOB_ROUTE_SUFFIXES: [string, "GET" | "POST" | "DELETE"][] = [
    ["/jobs/{jobId}/outputs", "GET"],
    ["/jobs/{jobId}/promote", "POST"],
];

export interface Ros2JobFunctionProps extends AssetDataCatalogFunctionProps {
    ros2Job: { jobDefinitionPhysicalName: string; jobQueue: batch.JobQueue };
}

/**
 * The launcher's own function and role. It exists only while a ROS 2 compute sub-switch is on (the default
 * configuration adds no role). A role of its own, rather than more grants on the catalog service function, because
 * its grants are of another kind: it submits and terminates Batch jobs, writes job requests into the auxiliary
 * bucket and writes promoted files anywhere in an asset folder, none of which the read-mostly service function
 * should hold.
 */
export function buildRos2JobFunction(
    scope: Construct,
    props: Ros2JobFunctionProps
): lambda.Function {
    const { config } = props;
    const stack = Stack.of(scope);
    const jobTags = pipelineJobTags(config, ADDON_PIPELINE_TAG_VALUES.assetDataCatalog);
    const jobDefinitionArn = stack.formatArn({
        service: "batch",
        resource: "job-definition",
        resourceName: props.ros2Job.jobDefinitionPhysicalName,
    });
    const fn = buildAssetDataCatalogBackendFunction(
        scope,
        { name: "dataCatalogRos2Jobs", kind: "api" },
        {
            ...props,
            environment: {
                ...props.environment,
                ...assetDataCatalogRos2JobEnvironment(config),
                ASSET_AUXILIARY_BUCKET_NAME:
                    props.storageResources.s3.assetAuxiliaryBucket.bucketName,
                ASSET_DATA_CATALOG_ROS2_JOB_DEFINITION_ARN: jobDefinitionArn,
                ASSET_DATA_CATALOG_ROS2_JOB_QUEUE_ARN: props.ros2Job.jobQueue.jobQueueArn,
                ASSET_DATA_CATALOG_ROS2_JOB_TAGS: JSON.stringify(jobTags),
            },
        }
    );
    grantRos2JobFunction(fn, props, jobDefinitionArn, jobTags);
    return fn;
}

/** The launcher's grants. Every statement names its resources; the wildcards are justified below. */
export function grantRos2JobFunction(
    fn: lambda.Function,
    props: Ros2JobFunctionProps,
    jobDefinitionArn: string,
    jobTags: Record<string, string>
): void {
    const { config, storageResources: storage } = props;
    const stack = Stack.of(fn);
    const dynamo = storage.dynamo;
    const region = config.env.region;
    const jobArn = stack.formatArn({ service: "batch", resource: "job", resourceName: "*" });

    // DynamoDB: the asset row, the bucket registration and the job rows in the catalog-state table.
    grantCatalogTable(fn, dynamo.assetStorageTable.tableArn, { indexes: true });
    grantCatalogTable(fn, dynamo.s3AssetBucketsStorageTable.tableArn, { indexes: false });
    grantCatalogTable(fn, dynamo.assetDataCatalogStateStorageTable.tableArn, {
        indexes: false,
        write: true,
    });
    // An output's download link is refused for a quarantined asset, as a core file download is: the guard reads
    // the asset's compliance state row with one GetItem, only while the block is on.
    if (config.app.compliance.quarantineBlocksDownload) {
        fn.addToRolePolicy(
            dynamoStatement(
                ["dynamodb:GetItem"],
                [dynamo.complianceAssetStateStorageTable.tableArn]
            )
        );
    }

    // Asset buckets: read objects and versions (resolve the bag's version, read the outputs), and write new
    // objects anywhere under a registration's base prefix (a promoted file lands in a folder the user names). No
    // delete. The handler confines each write to the asset's own folder outside `.vams-catalog/`.
    grantCatalogAccessToAllAssetBuckets(fn, "subscriberRead", region);
    const records = catalogEligibleAssetBucketRecords(region);
    if (records.length > 0) {
        fn.addToRolePolicy(
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: ["s3:PutObject", "s3:PutObjectAcl"],
                resources: records.map((record) =>
                    record.bucket.arnForObjects(`${catalogBasePrefix(record.prefix)}*`)
                ),
                conditions: { StringEquals: { "s3:x-amz-acl": CATALOG_OBJECT_ACL } },
            })
        );
    }

    // Auxiliary bucket: the job request it writes and the result it reads, under the ROS 2 prefix only. The list
    // grant is there so that a result the job never wrote answers 404 (NoSuchKey), not 403: without s3:ListBucket
    // S3 hides whether a key exists. It is limited to the same prefix by the s3:prefix condition.
    const aux = storage.s3.assetAuxiliaryBucket;
    fn.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["s3:ListBucket"],
            resources: [aux.bucketArn],
            conditions: { StringLike: { "s3:prefix": [`${ROS2_JOB_AUX_PREFIX}*`] } },
        })
    );
    fn.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["s3:PutObject", "s3:GetObject"],
            resources: [aux.arnForObjects(`${ROS2_JOB_AUX_PREFIX}*`)],
        })
    );

    // Batch: submit to the ROS 2 job definition (any revision) and the queue; describe (no resource type); tag a
    // job at submit and terminate one, both only for this deployment's catalog jobs. A SubmitJob that carries tags
    // is also authorised for batch:TagResource on the job definition and the queue it names (as
    // pipelineJobTags.ts batchJobTaggingStatement does with wildcards), so the tag grant names this job
    // definition (any revision) and this queue, not only job/*.
    fn.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["batch:SubmitJob"],
            resources: [
                jobDefinitionArn,
                `${jobDefinitionArn}:*`,
                props.ros2Job.jobQueue.jobQueueArn,
            ],
        })
    );
    const tagConditions = (prefix: string) =>
        Object.fromEntries(
            Object.entries(jobTags).map(([key, value]) => [`${prefix}${key}`, value])
        );
    fn.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["batch:TagResource"],
            resources: [
                jobArn,
                jobDefinitionArn,
                `${jobDefinitionArn}:*`,
                props.ros2Job.jobQueue.jobQueueArn,
            ],
            conditions: { StringEquals: tagConditions("aws:RequestTag/") },
        })
    );
    fn.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["batch:TerminateJob"],
            resources: [jobArn],
            conditions: { StringEquals: tagConditions("aws:ResourceTag/") },
        })
    );
    fn.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["batch:DescribeJobs"],
            resources: ["*"],
        })
    );

    addIamNagSuppressions(fn, [
        {
            id: "AwsSolutions-IAM5",
            reason:
                "The ROS 2 job launcher: batch:DescribeJobs has no resource type; a job id is generated at submit, so " +
                "TagResource and TerminateJob name job/* limited to this deployment's catalog jobs by their " +
                "vams:pipeline and vams:stackname tags; SubmitJob names the ROS 2 job definition with any revision; " +
                "the auxiliary-bucket grants (objects, and ListBucket by s3:prefix) are limited to the ROS 2 job prefix; and the asset-bucket write names each " +
                "registration's base prefix because a promoted file lands in a folder the user names, which the " +
                "handler confines to the asset's own folder outside .vams-catalog/ (no delete is granted).",
            appliesTo: [
                "Resource::*",
                { regex: "/^Resource::arn:<AWS::Partition>:batch:.*:job/\\*$/g" },
                { regex: "/^Resource::arn:<AWS::Partition>:batch:.*:job-definition/.*:\\*$/g" },
                {
                    regex: "/^Resource::<.*Bucket.*\\.Arn>/pipelines/system-asset-data-catalog/ros2/\\*$/g",
                },
                {
                    regex: "/^Resource::<(?:[^<>/\\*?]+)?Bucket(?:[^<>/\\*?]+)?\\.Arn>/(?:[^\\*?]+/)?\\*$/g",
                },
                { regex: "/^Resource::arn:[a-z-]+:s3:::[^/\\*?]+/(?:[^\\*?]+/)?\\*$/g" },
            ],
        },
    ]);
}
