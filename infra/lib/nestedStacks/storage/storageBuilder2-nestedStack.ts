/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { Construct } from "constructs";
import { NestedStack } from "aws-cdk-lib";
import * as cloudformation from "aws-cdk-lib/aws-cloudformation";
import * as dynamodb from "aws-cdk-lib/aws-dynamodb";
import * as kms from "aws-cdk-lib/aws-kms";
import * as Config from "../../../config/config";
import { suppressCdkNagErrorsByGrantReadWrite } from "../../helper/security";
import { ResourceNameRegistry } from "../resourceNames/resourceNameRegistry";
import { RESOURCE_PARAM_KEYS } from "../../../common/resourceParamKeys";
import {
    JOBS_OWNER_INDEX,
    JOBS_OWNER_OPEN_INDEX,
    JOBS_SCOPE_INDEX,
    type storageResources,
} from "./storageBuilder-nestedStack";
import { dynamodbTableDefaultProps } from "./storageTableDefaults";

/**
 * The members of `storageResources.dynamo` that are built in StorageResourcesBuilder2 (the jobs table).
 * Declare each new table once, in the `storageResources.dynamo` interface, and add its key to this
 * `Pick`, so a consumer reads it from the same object whichever stack built it.
 */
export type Storage2DynamoTables = Pick<storageResources["dynamo"], "jobsStorageTable">;

/** What StorageResourcesBuilder2 hands back; the core stack merges it into `storageResources`. */
export interface storage2Resources {
    dynamo: Storage2DynamoTables;
}

/**
 * Properties for the second storage nested stack.
 */
export interface StorageResourcesBuilder2NestedStackProps {
    config: Config.Config;
    /** The storage stack's key, when app.useKmsCmkEncryption is on. It is imported by ARN here. */
    kmsKey?: kms.IKey;
    resourceNameRegistry: ResourceNameRegistry;
}

/**
 * StorageResourcesBuilder2NestedStack
 *
 * Second storage nested stack, and the home of every NEW storage resource (#3122). It follows the
 * ApiBuilder4 pattern: it is built in every deployment and every partition and, today, holds no table.
 * No resource that exists in StorageResourcesBuilder moved here, so no logical id of an existing
 * resource changed and nothing is replaced on upgrade.
 *
 * Why it exists: CloudFormation caps a template at 200 Outputs, and every storage attribute another
 * nested stack reads (a table name, a table ARN, a queue URL) is one Output of the stack that holds the
 * resource. Storage's Outputs are the ones nearest that cap (`test/api/apiStackCeilings.test.ts`
 * keeps each template at 170 or fewer). A second stack gives new tables their own budget.
 *
 * Why nothing existing moves: storage is stateful. Moving a table or bucket between stacks is a delete
 * of the old resource (RETAIN leaves it orphaned, with its data) and a create of a new, empty one, so
 * `infra/test/storage/storageStackSplit.test.ts` fails the build if a stateful logical id of a released
 * version leaves StorageResourcesBuilder.
 *
 * Direction of dependency: this stack depends on StorageResourcesBuilder (key, topics), never the other
 * way, or CloudFormation sees a cycle. Nothing built inside `storageResourcesBuilder` may read a table
 * built here.
 *
 * Why a placeholder resource: CloudFormation rejects a nested template with no resources. A wait
 * condition handle is free, needs no IAM role, has no physical name, and exists in every partition, the
 * same device ApiBuilder4 and the CustomBuilder stack use.
 *
 * Key: the key is imported by ARN (`kms.Key.fromKeyArn`), so a grant from this stack does not edit the
 * key policy that StorageResourcesBuilder owns.
 *
 * See "Where new storage resources go" in `infra/CLAUDE.md`.
 */
export class StorageResourcesBuilder2NestedStack extends NestedStack {
    public readonly storage2Resources: storage2Resources;

    constructor(parent: Construct, name: string, props: StorageResourcesBuilder2NestedStackProps) {
        super(parent, name);

        // CloudFormation rejects a nested template with no resources; a wait-condition handle is a
        // free, permissionless placeholder that keeps the stack valid until the first table lands.
        new cloudformation.CfnWaitConditionHandle(this, "StorageBuilder2Placeholder");

        // The key of the storage stack, by ARN.
        const kmsKey = props.kmsKey
            ? kms.Key.fromKeyArn(this, "VAMSEncryptionKMSKeyImported", props.kmsKey.keyArn)
            : undefined;

        // Defaults every table of this stack takes: `...dynamodbDefaultProps` in the table props, the
        // same object StorageResourcesBuilder uses.
        const dynamodbDefaultProps: Partial<dynamodb.TableProps> = dynamodbTableDefaultProps(
            props.config,
            kmsKey
        );

        // The core Jobs framework's table (#3340): one row per job of any registered kind, owned by its
        // requester. Built in every deployment whatever any feature switch says (the framework is core and
        // inert until a kind registers), so its name never changes and a retained table is never orphaned.
        // PK jobId (a time-sortable id); TTL expiresAt (open jobs 30 days, a finished job its kind's
        // retention); ByOwnerIndex lists a user's jobs newest first, ByScopeIndex lists one asset's jobs
        // (written only on rows that carry a scopeKey), ByOwnerOpenIndex counts open jobs. Encrypted with the shared CMK when
        // app.useKmsCmkEncryption is on (dynamodbDefaultProps); RETAIN like every VAMS table, auto-named.
        const jobsStorageTable = new dynamodb.Table(this, "JobsStorageTable", {
            ...dynamodbDefaultProps,
            partitionKey: { name: "jobId", type: dynamodb.AttributeType.STRING },
            timeToLiveAttribute: "expiresAt",
        });
        jobsStorageTable.addGlobalSecondaryIndex({
            indexName: JOBS_OWNER_INDEX,
            partitionKey: { name: "ownerUserId", type: dynamodb.AttributeType.STRING },
            sortKey: { name: "jobId", type: dynamodb.AttributeType.STRING },
            projectionType: dynamodb.ProjectionType.ALL,
        });
        jobsStorageTable.addGlobalSecondaryIndex({
            indexName: JOBS_SCOPE_INDEX,
            partitionKey: { name: "scopeKey", type: dynamodb.AttributeType.STRING },
            sortKey: { name: "jobId", type: dynamodb.AttributeType.STRING },
            projectionType: dynamodb.ProjectionType.ALL,
        });
        // Sparse and keys only: `ownerOpenKey` (`ownerUserId#kind`) is on a row while the job is QUEUED or
        // RUNNING and removed in the write that ends it, so one read counts a user's open jobs of a kind
        // exactly (the open-job cap). A keys-only index is not rewritten when a job's content changes.
        jobsStorageTable.addGlobalSecondaryIndex({
            indexName: JOBS_OWNER_OPEN_INDEX,
            partitionKey: { name: "ownerOpenKey", type: dynamodb.AttributeType.STRING },
            sortKey: { name: "jobId", type: dynamodb.AttributeType.STRING },
            projectionType: dynamodb.ProjectionType.KEYS_ONLY,
        });
        props.resourceNameRegistry.register({
            paramKey: RESOURCE_PARAM_KEYS.dynamoTables.jobsStorage,
            value: jobsStorageTable.tableName,
        });

        // Further new tables go here the same way (`...dynamodbDefaultProps`, then register the name).
        this.storage2Resources = { dynamo: { jobsStorageTable } };

        // Same IAM wildcard-shape suppressions as StorageResourcesBuilder; a no-op while the stack has
        // no grant, and in place for the first table.
        suppressCdkNagErrorsByGrantReadWrite(this);
    }
}
