/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import type { ConfigPublic } from "../../../../config/config";
import type { RuntimeBucketAddonContribution } from "../../../../common/addonRuntimeBucketAccess";
import { CATALOG_FOLDER_NAME } from "../../../../common/addonSystemFolders";

/**
 * The Asset Data Catalog's contribution to the access of buckets registered at run time (#3315).
 *
 * Every catalog role carries only the core read tag on a run-time bucket. The catalog also writes under the
 * `.vams-catalog/` folders of an asset (staged parts, the commit, the schema file, the ROS 2 job's files) and prunes
 * versions there, so a role that writes carries `vams:assetBucketsCatalog` with the tier it needs, and the
 * generated bucket policy and key policy hold one statement per tier (the add-on lane, see
 * `common/addonRuntimeBucketAccess.ts`). The grant never reaches a key outside a `.vams-catalog/` folder, never
 * includes `s3:DeleteObject` (no delete markers), and gives the version delete to the `write` tier only.
 *
 * | tier | roles | object statements (`<bucket>/<registration prefix>` + suffix) |
 * | --- | --- | --- |
 * | `stage` | extract function, Fargate extractor | `*` + `/.vams-catalog/tables/*`: PutObject (bucket-owner-full-control), AbortMultipartUpload |
 * | `write` | commit step, prune function | `*` + `/.vams-catalog/*`: PutObject (bucket-owner-full-control), AbortMultipartUpload, DeleteObjectVersion (the `.vams-catalog/tables/` folder is inside it) |
 * | `ros2` | ROS 2 job role | `*` + `/.vams-catalog/ros2/*`: PutObject (bucket-owner-full-control), AbortMultipartUpload |
 * | `schema` | resolve-schema step | `*` + `/.vams-catalog/schema.json`: PutObject (bucket-owner-full-control) |
 * | `gate` | gate step | none (bucket statement only) |
 *
 * `s3:GetBucketVersioning` and `s3:GetEncryptionConfiguration` on the bucket go to `stage`, `write` and `gate`
 * (the gate and the commit read them), and `kms:GenerateDataKey*` through S3 to every writing tier. The
 * `s3:x-amz-acl` condition is on the PutObject statements only: `s3:DeleteObjectVersion` and
 * `s3:AbortMultipartUpload` have no such key, so they are statements of their own. `s3:PutObjectAcl` is not
 * granted until a live check shows S3 refuses a PutObject that sends `x-amz-acl` without it.
 */

/** The principal tag key the catalog roles carry. */
export const CATALOG_RUNTIME_TAG_KEY = "vams:assetBucketsCatalog";

export type CatalogRuntimeTier = "stage" | "write" | "ros2" | "schema" | "gate";

/**
 * The tier of a catalog grant mode (`grantCatalogAccessToAllAssetBuckets`). A mode that only reads has no entry,
 * so a read-only role never gets the catalog tag.
 */
const CATALOG_TIER_BY_MODE: Readonly<Record<string, CatalogRuntimeTier>> = {
    catalogStage: "stage",
    catalogWrite: "write",
    catalogRos2Stage: "ros2",
};

/** The tier a catalog grant mode needs, or undefined for a mode that only reads. */
export function catalogTierOfMode(mode: string): CatalogRuntimeTier | undefined {
    return Object.prototype.hasOwnProperty.call(CATALOG_TIER_BY_MODE, mode)
        ? CATALOG_TIER_BY_MODE[mode]
        : undefined;
}

export const CATALOG_RUNTIME_BUCKET_CONTRIBUTION: RuntimeBucketAddonContribution = {
    id: "Catalog",
    tagKey: CATALOG_RUNTIME_TAG_KEY,
    grantModeTagValues: CATALOG_TIER_BY_MODE,
    enabled: (config: ConfigPublic) => config.app.addons?.useAssetDataCatalog?.enabled === true,
    objectStatements: [
        {
            name: "Stage",
            tagValues: ["stage"],
            actions: ["s3:PutObject"],
            resourceSuffixes: [`*/${CATALOG_FOLDER_NAME}/tables/*`],
            requireBucketOwnerFullControl: true,
        },
        {
            name: "StageAbort",
            tagValues: ["stage"],
            actions: ["s3:AbortMultipartUpload"],
            resourceSuffixes: [`*/${CATALOG_FOLDER_NAME}/tables/*`],
        },
        {
            name: "Write",
            tagValues: ["write"],
            actions: ["s3:PutObject"],
            resourceSuffixes: [`*/${CATALOG_FOLDER_NAME}/*`],
            requireBucketOwnerFullControl: true,
        },
        {
            name: "WriteAbort",
            tagValues: ["write"],
            actions: ["s3:AbortMultipartUpload"],
            resourceSuffixes: [`*/${CATALOG_FOLDER_NAME}/*`],
        },
        {
            name: "PurgeVersions",
            tagValues: ["write"],
            actions: ["s3:DeleteObjectVersion"],
            resourceSuffixes: [`*/${CATALOG_FOLDER_NAME}/*`],
        },
        {
            name: "Ros2",
            tagValues: ["ros2"],
            actions: ["s3:PutObject"],
            resourceSuffixes: [`*/${CATALOG_FOLDER_NAME}/ros2/*`],
            requireBucketOwnerFullControl: true,
        },
        {
            name: "Ros2Abort",
            tagValues: ["ros2"],
            actions: ["s3:AbortMultipartUpload"],
            resourceSuffixes: [`*/${CATALOG_FOLDER_NAME}/ros2/*`],
        },
        {
            name: "Schema",
            tagValues: ["schema"],
            actions: ["s3:PutObject"],
            resourceSuffixes: [`*/${CATALOG_FOLDER_NAME}/schema.json`],
            requireBucketOwnerFullControl: true,
        },
    ],
    bucketStatements: [
        {
            name: "Inspect",
            tagValues: ["stage", "write", "gate"],
            actions: ["s3:GetBucketVersioning", "s3:GetEncryptionConfiguration"],
        },
    ],
    keyStatements: [
        {
            name: "Write",
            tagValues: ["stage", "write", "ros2", "schema"],
            actions: ["kms:GenerateDataKey*"],
        },
    ],
};
