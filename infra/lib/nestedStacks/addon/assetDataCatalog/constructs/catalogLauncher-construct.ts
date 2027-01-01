/*
 * Asset Data Catalog add-on: catalog launcher construct (queue, DLQ, function, event source mapping, grants).
 *
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as cdk from "aws-cdk-lib";
import { Construct } from "constructs";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as iam from "aws-cdk-lib/aws-iam";
import * as lambda from "aws-cdk-lib/aws-lambda";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import * as sqs from "aws-cdk-lib/aws-sqs";
import { NagSuppressions } from "cdk-nag";
import * as Config from "../../../../../config/config";
import { IAMArn } from "../../../../helper/service-helper";
import { storageResources } from "../../../storage/storageBuilder-nestedStack";
import {
    addCatalogSqsEventSource,
    capConcurrencyWithReservation,
    grantCatalogQueueConsume,
    grantCatalogQueueSend,
} from "../lambdaBuilder/assetDataCatalogFunctions";
import { buildCatalogLauncherFunction } from "../lambdaBuilder/catalogLauncherFunctions";
import { attachExecutionLockPolicy } from "../../../../lambdaBuilder/workflowFunctions";

/** What a launch that meets a held lock does: end, or wait in the queue and try again (a bounded number of times). */
export type CatalogConflictPolicy = "drop" | "defer";

export interface CatalogLauncherConstructProps {
    config: Config.Config;
    storageResources: storageResources;
    lambdaCommonBaseLayer: LayerVersion;
    vpc?: ec2.IVpc;
    subnets?: ec2.ISubnet[];
    /** Name of the execute-workflow Lambda built in ApiBuilder2; only the name crosses the stack boundary. */
    executeWorkflowV2FunctionName: string;
    workflowDatabaseId: string;
    workflowId: string;
    pipelineId: string;
    templateId: string;
    /**
     * Concurrent catalog runs (the launcher's slot count) and concurrent launcher invocations (the event
     * source mapping's maximum concurrency). An integer from 2 to 1000.
     */
    maxConcurrency: number;
    conflictPolicy: { fileVersion: CatalogConflictPolicy; wholeAsset: CatalogConflictPolicy };
    /** Asset capability ids a launch's asset must carry; the launcher drops a message for an asset without them. */
    requiredAssetCapabilities: string[];
}

// Deliveries a message gets before the launch queue moves it to the dead-letter queue. Five, not three: where
// reserved concurrency is the only cap (GovCloud and EU Sovereign) SQS can deliver to a throttled function, and each
// throttled delivery counts as a receive (AWS guidance: at least 5 with reserved concurrency). One value in every
// partition keeps the backend's reprocess marker window (dataCatalogState.py) a single number.
const QUEUE_MAX_RECEIVE_COUNT = 5;
// The launcher times out at 900 s.
const CONSUMER_VISIBILITY_TIMEOUT = cdk.Duration.seconds(960);
const DLQ_RETENTION = cdk.Duration.days(14);
const MIN_MAX_CONCURRENCY = 2;
const MAX_MAX_CONCURRENCY = 1000;

export class CatalogLauncherConstruct extends Construct {
    public readonly queue: sqs.Queue;
    public readonly dlq: sqs.Queue;
    public readonly function: lambda.Function;

    constructor(scope: Construct, id: string, props: CatalogLauncherConstructProps) {
        super(scope, id);
        const { config, storageResources, maxConcurrency } = props;
        if (
            !Number.isInteger(maxConcurrency) ||
            maxConcurrency < MIN_MAX_CONCURRENCY ||
            maxConcurrency > MAX_MAX_CONCURRENCY
        ) {
            throw new Error(
                "CatalogLauncherConstruct: maxConcurrency must be an integer from 2 to 1000"
            );
        }
        const encryption = {
            encryption: storageResources.encryption.kmsKey
                ? sqs.QueueEncryption.KMS
                : sqs.QueueEncryption.SQS_MANAGED,
            encryptionMasterKey: storageResources.encryption.kmsKey,
            enforceSSL: true,
        };

        // Queues are auto-named: a retained orphan from a failed teardown never collides with a redeploy.
        this.dlq = new sqs.Queue(this, "CatalogLaunchDLQ", {
            retentionPeriod: DLQ_RETENTION,
            ...encryption,
        });
        this.queue = new sqs.Queue(this, "CatalogLaunchQueue", {
            visibilityTimeout: CONSUMER_VISIBILITY_TIMEOUT,
            ...encryption,
            deadLetterQueue: { queue: this.dlq, maxReceiveCount: QUEUE_MAX_RECEIVE_COUNT },
        });

        this.function = buildCatalogLauncherFunction(
            this,
            props.lambdaCommonBaseLayer,
            storageResources,
            config,
            props.vpc,
            props.subnets,
            {
                EXECUTE_WORKFLOW_V2_LAMBDA_FUNCTION_NAME: props.executeWorkflowV2FunctionName,
                LAUNCHER_WORKFLOW_ID: props.workflowId,
                LAUNCHER_WORKFLOW_DATABASE_ID: props.workflowDatabaseId,
                LAUNCHER_PIPELINE_ID: props.pipelineId,
                LAUNCHER_TEMPLATE_ID: props.templateId,
                LAUNCHER_CONFLICT_POLICY_FILE_VERSION: props.conflictPolicy.fileVersion,
                LAUNCHER_CONFLICT_POLICY_WHOLE_ASSET: props.conflictPolicy.wholeAsset,
                LAUNCHER_REQUIRED_ASSET_CAPABILITIES: props.requiredAssetCapabilities.join(","),
                LAUNCHER_SLOT_COUNT: String(maxConcurrency),
                LAUNCHER_LAUNCH_RATE_PER_ASSET: String(
                    config.app.addons.useAssetDataCatalog.launcher.launchRate.perAssetPerMinute
                ),
                LAUNCHER_LAUNCH_RATE_PER_WORKFLOW: String(
                    config.app.addons.useAssetDataCatalog.launcher.launchRate.perWorkflowPerMinute
                ),
                LAUNCHER_QUEUE_URL: this.queue.queueUrl,
                LAUNCHER_DLQ_URL: this.dlq.queueUrl,
            }
        );

        // Consume, and send again (a wait or a defer) to the queue; the DLQ send parks an invalid message or
        // a launch that ran out of defers. The launcher reads no queue attribute.
        // The key-less forms: the key comes only through `grantCatalogKms` (`kms:ViaService` sqs and dynamodb).
        grantCatalogQueueConsume(this.function, this.queue);
        grantCatalogQueueSend(this.function, this.queue);
        grantCatalogQueueSend(this.function, this.dlq);

        // The execute-workflow Lambda lives in ApiBuilder2; its ARN is composed from the name so no function
        // object crosses the nested-stack boundary. This is the one execute grant the add-on adds: a grant to
        // launch system runs.
        this.function.addToRolePolicy(
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: ["lambda:InvokeFunction"],
                resources: [IAMArn(props.executeWorkflowV2FunctionName).lambda],
            })
        );
        // The capability predicate reads one asset row per message (GetItem, strongly consistent): that one
        // action on the table ARN, with no Scan, Query or index wildcard.
        if (props.requiredAssetCapabilities.length > 0) {
            iam.Grant.addToPrincipal({
                grantee: this.function,
                actions: ["dynamodb:GetItem"],
                resourceArns: [storageResources.dynamo.assetStorageTable.tableArn],
            });
        }

        // The launcher's own checks before it calls executeWorkflow: one consistent
        // GetItem of the asset's catalog-state ASSET record (the asset gate), UpdateItem on it (promoting the
        // next run, releasing a dead-lettered launch's marker), and one consistent BatchGetItem of the workflow's
        // slot rows on the execution locks table (no slot free: the launch waits without an executeWorkflow call).
        // Exact actions on the two table ARNs; no Scan, Query or index.
        iam.Grant.addToPrincipal({
            grantee: this.function,
            actions: ["dynamodb:GetItem", "dynamodb:UpdateItem"],
            resourceArns: [storageResources.dynamo.assetDataCatalogStateStorageTable.tableArn],
        });
        // The lock-table statement sits in the function's own ExecutionLockPolicy, as every lock handler's does
        // (test/security/workflowExecutionLockGrants.test.ts).
        attachExecutionLockPolicy(this.function, [
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                // UpdateItem: the per-minute launch-rate counter rows (launchThrottle), conditional writes.
                actions: ["dynamodb:BatchGetItem", "dynamodb:UpdateItem"],
                resources: [storageResources.dynamo.workflowExecutionLocksStorageTable.tableArn],
            }),
        ]);

        // One event source mapping. GovCloud and EU Sovereign Lambda reject `Tags` on a mapping, so the
        // restricted branch builds the L1 and deletes the property CDK's tag propagation would set.
        // The concurrency cap is the mapping's `ScalingConfig` everywhere except the restricted partitions, where
        // it is the function's reserved concurrency instead (the asset-sync mapping follows the same rule).
        const settings = {
            batchSize: 1,
            reportBatchItemFailures: true,
        };
        if (config.app.govCloud.enabled) {
            const esm = new lambda.EventSourceMapping(this, "CatalogLaunchSqsEventSource", {
                eventSourceArn: this.queue.queueArn,
                target: this.function,
                ...settings,
            });
            capConcurrencyWithReservation(this.function, maxConcurrency);
            (esm.node.defaultChild as lambda.CfnEventSourceMapping).addPropertyDeletionOverride(
                "Tags"
            );
        } else {
            addCatalogSqsEventSource(this.function, this.queue, { ...settings, maxConcurrency });
        }

        NagSuppressions.addResourceSuppressions(
            this.dlq,
            [
                {
                    id: "AwsSolutions-SQS3",
                    reason: "This queue is the dead-letter queue of the catalog launch queue: the terminal destination for launch messages the launcher could not process, so a redrive policy of its own would only defer the same failure to a further queue.",
                },
            ],
            true
        );
    }
}
