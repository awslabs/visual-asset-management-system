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
import type { storageResources } from "./storageBuilder-nestedStack";
import { USER_FAVORITES_BY_ENTITY_INDEX } from "./storageBuilder-nestedStack";
import { buildUsageMetricsQueue } from "../../lambdaBuilder/usageMetricsFunctions";
import { dynamodbTableDefaultProps } from "./storageTableDefaults";

/**
 * The members of `storageResources.dynamo` that are built in StorageResourcesBuilder2.
 * Declare each new table once, in the `storageResources.dynamo` interface, and add its key to this
 * `Pick`, so a consumer reads it from the same object whichever stack built it.
 */
export type Storage2DynamoTables = Pick<
    storageResources["dynamo"],
    "usageMetricsStorageTable" | "userFavoritesStorageTable"
>;

/** The members of `storageResources.sqs` that are built in StorageResourcesBuilder2. */
export type Storage2SqsQueues = Pick<
    storageResources["sqs"],
    "usageMetricsQueue" | "usageMetricsDLQ"
>;

/** What StorageResourcesBuilder2 hands back; the core stack merges it into `storageResources`. */
export interface storage2Resources {
    dynamo: Storage2DynamoTables;
    sqs: Storage2SqsQueues;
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
 * ApiBuilder4 pattern: it is built in every deployment and every partition. No resource that a release
 * shipped in StorageResourcesBuilder moved here, so no logical id of a released resource changed and
 * nothing is replaced on upgrade from a release.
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

        // The usage metrics queue (#3103; built here since #3122, it shipped in no release) is a storage resource for the same reason: the producers (ApiBuilder and
        // ApiBuilder2 handlers) and the aggregator (ApiBuilder2) reference it from the stack they already
        // depend on. The aggregator's event source mapping is the only reader, and exists only with
        // app.usageMetrics.enabled.
        const UsageMetricsQueues = buildUsageMetricsQueue(this, props.config, kmsKey);

        // Usage Metrics (#3103; built here since #3122, it shipped in no release) — usage counters, one item per entity. Asset `A#<databaseId>#<assetId>` /
        // `#A`, file `A#<databaseId>#<assetId>` / `F#<filePath>` (a path whose key passes 1,000 bytes is
        // keyed by its SHA-256), database `D#<databaseId>` / `#D`. The attributes are named by the metric
        // registry (backend common/usageMetricsRegistry.py, infra/common/usageMetricsRegistry.json:
        // `<id>Count`, `last<Id>At`, `last<Id>By`); none is a key, so a new metric adds attributes only.
        // The usage metrics aggregator writes it with one UpdateItem ADD per key per batch. A NEW_IMAGE stream feeds
        // only the usage metrics index sync (searchBuilder, #3103 slice 4: counter changes reach the search
        // indexes as partial updates); it is never attached to the SNS indexing fan-out. The stream is on in every
        // configuration so the table definition does not change with a switch; with no consumer (no OpenSearch)
        // nothing reads it. Its ARN goes to the search stack by reference (one Output; the table ARN Output is gone
        // because every grant is by name). TTL on `expiresAt` (epoch seconds) removes the redirect markers a file
        // move leaves at the old path of a file (they live 24 hours; no other row carries the attribute). The table
        // is isolated from the asset, file and database streams, so a counter write never reaches an indexer or
        // the compliance trigger. Deployed whatever app.usageMetrics.enabled
        // says (an empty on-demand table costs nothing, and turning the switch off and on again reuses
        // it). RETAIN and auto-named like every VAMS table.
        const usageMetricsStorageTable = new dynamodb.Table(this, "UsageMetricsStorageTable", {
            ...dynamodbDefaultProps,
            partitionKey: { name: "pk", type: dynamodb.AttributeType.STRING },
            sortKey: { name: "sk", type: dynamodb.AttributeType.STRING },
            timeToLiveAttribute: "expiresAt",
            stream: dynamodb.StreamViewType.NEW_IMAGE,
        });

        // User Favorites (#3103) — one item per favorite. PK userId (the authenticated caller, never from a
        // request), SK fav, a typed entity key: `A#<databaseId>#<assetId>` for an asset favorite now; the
        // `F#` prefix is reserved for file favorites and nothing writes it yet. The sort key `#META` holds
        // the user's favorite counter for the per-user cap. FavoritesByEntityIndex (keys only) lists the
        // favorites of one asset and its files for any user (cleanup and recount only). No stream and no
        // TTL. RETAIN and auto-named.
        const userFavoritesStorageTable = new dynamodb.Table(this, "UserFavoritesStorageTable", {
            ...dynamodbDefaultProps,
            partitionKey: { name: "userId", type: dynamodb.AttributeType.STRING },
            sortKey: { name: "fav", type: dynamodb.AttributeType.STRING },
        });
        userFavoritesStorageTable.addGlobalSecondaryIndex({
            indexName: USER_FAVORITES_BY_ENTITY_INDEX,
            partitionKey: { name: "scopeKey", type: dynamodb.AttributeType.STRING },
            sortKey: { name: "entityUser", type: dynamodb.AttributeType.STRING },
            projectionType: dynamodb.ProjectionType.KEYS_ONLY,
        });

        // New tables go here (build each with `...dynamodbDefaultProps`), and their names register with
        // `props.resourceNameRegistry.register({ paramKey, value })` before the ResourceNames stack is
        // constructed (core-stack.ts builds this stack directly after StorageResourcesBuilder).
        this.storage2Resources = {
            dynamo: {
                usageMetricsStorageTable: usageMetricsStorageTable,
                userFavoritesStorageTable: userFavoritesStorageTable,
            },
            sqs: {
                usageMetricsQueue: UsageMetricsQueues.queue,
                usageMetricsDLQ: UsageMetricsQueues.deadLetterQueue,
            },
        };
        // Usage metrics and favorites (#3103).
        props.resourceNameRegistry.register({
            paramKey: RESOURCE_PARAM_KEYS.dynamoTables.usageMetricsStorage,
            value: usageMetricsStorageTable.tableName,
        });
        props.resourceNameRegistry.register({
            paramKey: RESOURCE_PARAM_KEYS.dynamoTables.userFavoritesStorage,
            value: userFavoritesStorageTable.tableName,
        });
        // The usage metrics queue URL, which the producers send to (resolved by
        // common/usageMetrics.py when USAGE_METRICS_QUEUE_URL is not set).
        props.resourceNameRegistry.register({
            paramKey: RESOURCE_PARAM_KEYS.sqsQueues.usageMetricsQueue,
            value: UsageMetricsQueues.queue.queueUrl,
        });

        // Same IAM wildcard-shape suppressions as StorageResourcesBuilder; a no-op while the stack has
        // no grant, and in place for the first table.
        suppressCdkNagErrorsByGrantReadWrite(this);
    }
}
