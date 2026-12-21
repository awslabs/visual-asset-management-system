import * as iam from "aws-cdk-lib/aws-iam";
import * as s3 from "aws-cdk-lib/aws-s3";
import * as sns from "aws-cdk-lib/aws-sns";
import * as crypto from "crypto";
import * as kms from "aws-cdk-lib/aws-kms";
import * as lambda from "aws-cdk-lib/aws-lambda";
import * as Config from "../../config/config";
import { Construct } from "constructs";
import { Service } from "../helper/service-helper";
import { NagSuppressions } from "cdk-nag";
import { storageResources } from "../nestedStacks/storage/storageBuilder-nestedStack";

// Define interface for bucket records
export interface S3AssetBucketRecord {
    bucket: s3.IBucket;
    prefix: string;
    defaultSyncDatabaseId: string;
    snsS3ObjectCreatedTopic: sns.ITopic | undefined;
    snsS3ObjectDeletedTopic: sns.ITopic | undefined;
    // Account that owns the bucket. Undefined for VAMS-owned buckets (same account).
    accountId: string | undefined;
    // Region the bucket lives in. Undefined for buckets in the deployment Region; set for an
    // external bucket in another Region, whose notification topics live in that Region.
    region: string | undefined;
    // KMS key ARN the bucket is encrypted with, if a customer managed key is used.
    // Used to grant the VAMS Lambda/pipeline roles access to a cross-account key.
    kmsKeyArn: string | undefined;
    // The key recorded on the registration row (bucketKmsKeyArn) when it is not kmsKeyArn: the
    // deployment's own key for the bucket VAMS creates, which needs no extra grant.
    registrationKmsKeyArn?: string;
    // Marks this bucket record as the VAMS default asset bucket (houses all pipeline template
    // data + execution-time run I/O under the pipelines/ prefix). Exactly one record is default.
    isDefault: boolean;
    // S3 Transfer Acceleration is requested for this bucket (#1610). The table populator writes it
    // to the row and verifies the bucket has acceleration enabled.
    isAccelerated: boolean;
    // Bucket sync writes the two VAMS object tags on the file versions it syncs from this record.
    tagSyncedObjects: boolean;
    // This record's bucket-sync created-events queue, set when the storage stack creates it: the queue
    // name (a literal, for ARNs in other stacks) and its URL (written onto the registration row).
    syncCreatedQueueName?: string;
    syncCreatedQueueUrl?: string;
    // The folder layout a new registration row gets (#1979), and whether the entry set it. The table
    // populator writes it only on a row it creates; a stored row keeps its own layout.
    assetLayout: string;
    layoutExplicit: boolean;
    // Bucket sync's direct-write settings, written on every deployment.
    autoCreateAssets: boolean;
    autoCreateDatabases: boolean;
    // The bucket this deployment creates (app.assetBuckets), not an app.assetBuckets.externalAssetBuckets
    // entry. The table populator names the setting to change from it in a refusal.
    createdBucket?: boolean;
}

/** The layout settings of one asset bucket entry (the created bucket's or an external entry's). */
export interface S3AssetBucketLayoutSettings {
    assetLayout?: string | null;
    autoCreateAssets?: boolean;
    autoCreateDatabases?: boolean;
}

// Global array to store bucket records
export const s3AssetBucketRecords: S3AssetBucketRecord[] = [];

// Function to add a bucket to the global array
export function addS3AssetBucket(
    bucket: s3.IBucket,
    prefix: string,
    defaultSyncDatabaseId: string,
    accountId?: string,
    kmsKeyArn?: string,
    isDefault?: boolean,
    region?: string,
    isAccelerated?: boolean,
    tagSyncedObjects?: boolean,
    layoutSettings?: S3AssetBucketLayoutSettings
): S3AssetBucketRecord {
    const layout = Config.assetLayoutOf(layoutSettings);
    const record: S3AssetBucketRecord = {
        bucket,
        prefix,
        defaultSyncDatabaseId,
        snsS3ObjectCreatedTopic: undefined,
        snsS3ObjectDeletedTopic: undefined,
        accountId,
        region,
        kmsKeyArn,
        isDefault: !!isDefault,
        isAccelerated: !!isAccelerated,
        // Missing means true.
        tagSyncedObjects: tagSyncedObjects !== false,
        assetLayout: layout.layout,
        layoutExplicit: layout.explicit,
        // Missing means true and false.
        autoCreateAssets: layoutSettings?.autoCreateAssets !== false,
        autoCreateDatabases: layoutSettings?.autoCreateDatabases === true,
    };
    s3AssetBucketRecords.push(record);
    return record;
}

// Function to get all bucket records
export function getS3AssetBucketRecords(): S3AssetBucketRecord[] {
    return s3AssetBucketRecords;
}

/**
 * Normalizes a baseAssetsPrefix for keying: "", "/" and undefined are the bucket root, any
 * other value carries a single trailing slash. Same form as validateExternalAssetBuckets.
 */
export function normalizeAssetBucketPrefix(prefix: string | undefined): string {
    if (!prefix || prefix == "" || prefix == "/") {
        return "/";
    }
    return prefix.endsWith("/") ? prefix : prefix + "/";
}

/**
 * Key under which a cross-Region notification stack publishes the topic ARNs for one bucket
 * record, and under which the storage builder looks them up: one entry per registered
 * (bucket ARN, prefix) pair.
 */
export function crossRegionTopicKey(bucketArn: string, prefix: string | undefined): string {
    return `${bucketArn}|${normalizeAssetBucketPrefix(prefix)}`;
}

/** Topic ARNs created in a bucket's own Region for one registered (bucket, prefix) pair. */
export interface CrossRegionBucketTopicArns {
    createdTopicArn: string;
    removedTopicArn: string;
}

/** Map of crossRegionTopicKey() -> topic ARNs, across every cross-Region bucket Region. */
export type CrossRegionBucketTopics = Record<string, CrossRegionBucketTopicArns>;
