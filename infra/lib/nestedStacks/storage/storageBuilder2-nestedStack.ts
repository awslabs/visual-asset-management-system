/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { Construct } from "constructs";
import { Names, NestedStack } from "aws-cdk-lib";
import * as cloudformation from "aws-cdk-lib/aws-cloudformation";
import * as dynamodb from "aws-cdk-lib/aws-dynamodb";
import * as kms from "aws-cdk-lib/aws-kms";
import * as Config from "../../../config/config";
import { suppressCdkNagErrorsByGrantReadWrite } from "../../helper/security";
import { ResourceNameRegistry } from "../resourceNames/resourceNameRegistry";
import { RESOURCE_PARAM_KEYS } from "../../../common/resourceParamKeys";
import type { storageResources } from "./storageBuilder-nestedStack";
import { dynamodbTableDefaultProps } from "./storageTableDefaults";

/**
 * The members of `storageResources.dynamo` that are built in StorageResourcesBuilder2 (none yet).
 * Declare each new table once, in the `storageResources.dynamo` interface, and add its key to this
 * `Pick`, so a consumer reads it from the same object whichever stack built it.
 */
export type Storage2DynamoTables = Pick<storageResources["dynamo"], never>;

/**
 * The members of `storageResources.uploadSessions` that are built in StorageResourcesBuilder2: the files
 * table's handle (a reading stack builds the table ARN from the name, so the ARN is no Output).
 */
export type Storage2UploadSessions = Pick<
    NonNullable<storageResources["uploadSessions"]>,
    "filesStorageTable" | "filesStorageTableNodeId"
>;

/** What StorageResourcesBuilder2 hands back; the core stack merges it into `storageResources`. */
export interface storage2Resources {
    dynamo: Storage2DynamoTables;
    /** Present only when app.uploadSessions.enabled is true, like `storageResources.uploadSessions`. */
    uploadSessions?: Storage2UploadSessions;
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

        // Resumable upload sessions (#1528; built here since #3122, it shipped in no release). The files table is built whether or not app.uploadSessions.enabled
        // is true, so its name stays the same when the switch is turned off and on again (or a deployment rolls
        // back and forward): a table that left the template with the switch would be orphaned (retained) and a new
        // one created later, and sessions still open would have no file rows. It is empty and idle while the
        // feature is off (on-demand billing, no consumer). The queues, functions, routes and alarms stay behind
        // the switch, and with it off the asset bucket lifecycle rules keep their values (they depend only on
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
        const uploadSessionFilesStorageTable = new dynamodb.Table(
            this,
            "UploadSessionFilesStorageTable",
            {
                ...dynamodbDefaultProps,
                partitionKey: { name: "uploadId", type: dynamodb.AttributeType.STRING },
                sortKey: { name: "fileId", type: dynamodb.AttributeType.STRING },
                timeToLiveAttribute: "expiresAt",
                stream: dynamodb.StreamViewType.OLD_IMAGE,
            }
        );

        let uploadSessions: Storage2UploadSessions | undefined = undefined;
        if (Config.isUploadSessionsEnabled(props.config)) {
            // The handle for the other nested stacks. It is built from the table name (its Ref, already
            // exported for its SSM name) and the stream ARN, so a reading stack formats the table ARN with its
            // own partition, Region and account. Grants and keys are unchanged.
            uploadSessions = {
                filesStorageTable: dynamodb.Table.fromTableAttributes(
                    this,
                    "UploadSessionFilesStorageTableHandle",
                    {
                        tableName: uploadSessionFilesStorageTable.tableName,
                        tableStreamArn: uploadSessionFilesStorageTable.tableStreamArn,
                        encryptionKey: props.config.app.useKmsCmkEncryption.enabled
                            ? kmsKey
                            : undefined,
                    }
                ),
                // The stream cleanup function's event source mapping is named from the table's node id.
                filesStorageTableNodeId: Names.nodeUniqueId(uploadSessionFilesStorageTable.node),
            };
            // Only when upload sessions are enabled: the SSM name of the table is published then.
            props.resourceNameRegistry.register({
                paramKey: RESOURCE_PARAM_KEYS.dynamoTables.uploadSessionFilesStorage,
                value: uploadSessionFilesStorageTable.tableName,
            });
        }

        // New tables go here (build each with `...dynamodbDefaultProps`), and their names register with
        // `props.resourceNameRegistry.register({ paramKey, value })` before the ResourceNames stack is
        // constructed (core-stack.ts builds this stack directly after StorageResourcesBuilder).
        this.storage2Resources = { dynamo: {}, uploadSessions: uploadSessions };

        // Same IAM wildcard-shape suppressions as StorageResourcesBuilder; a no-op while the stack has
        // no grant, and in place for the first table.
        suppressCdkNagErrorsByGrantReadWrite(this);
    }
}
