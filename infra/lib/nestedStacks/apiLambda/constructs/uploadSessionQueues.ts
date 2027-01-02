/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The queues of resumable upload sessions (#1528): the finaliser queue, its dead-letter queue and the
 * dead-letter queue of the files table stream's cleanup function, with their three alarms.
 *
 * They are built in ApiBuilder3, the stack that holds their consumers (the finaliser and the stream cleanup
 * function), not in the storage stack: a queue in the storage stack read by another stack costs a storage
 * Output, and the storage stack is the one near the 200 Outputs per template limit
 * (test/api/apiStackCeilings.test.ts). Only the files table stays in the storage stack.
 *
 * The finaliser queue has a fixed name, `uploadSessionFinaliserQueueName(config)`, because stacks that deploy
 * before ApiBuilder3 also send to it (the asset service in ApiBuilder, the large object copy engine). They build
 * a handle from that name (`uploadSessionFinaliserQueueHandle`) instead of reading a cross-stack value, so the
 * queue adds no Output anywhere. The dead-letter queues are read only in ApiBuilder3 and keep generated names.
 */

import { createHash } from "crypto";
import { Duration, Stack } from "aws-cdk-lib";
import * as cloudwatch from "aws-cdk-lib/aws-cloudwatch";
import * as kms from "aws-cdk-lib/aws-kms";
import * as sqs from "aws-cdk-lib/aws-sqs";
import { NagSuppressions } from "cdk-nag";
import { Construct } from "constructs";
import * as Config from "../../../../config/config";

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

/** SQS limit on a queue name. */
export const SQS_QUEUE_NAME_MAX_LENGTH = 80;
const FINALISER_QUEUE_SUFFIX = "-uploadSessionFinaliser";
const FINALISER_QUEUE_HASH_LENGTH = 8;
/** Characters of `<name>-<baseStackName>` kept readable: prefix + "-" + hash + suffix fits the 80 limit. */
const FINALISER_QUEUE_PREFIX_LENGTH =
    SQS_QUEUE_NAME_MAX_LENGTH - FINALISER_QUEUE_SUFFIX.length - FINALISER_QUEUE_HASH_LENGTH - 1;

/**
 * The finaliser queue's name: fixed, so a stack that deploys before ApiBuilder3 can address it, and bounded
 * to the 80 characters SQS allows however long the base stack name is. It is a readable prefix of
 * `<name>-<baseStackName>` plus a hash of the full stack-qualified name (the hash keeps two long names that
 * share a prefix apart). The same config always gives the same name, so the name is stable across deploys.
 */
export function uploadSessionFinaliserQueueName(config: Config.Config): string {
    const qualified = `${config.name}-${config.app.baseStackName}`;
    const hash = createHash("sha256")
        .update(`${qualified}|${config.env.region}`)
        .digest("hex")
        .slice(0, FINALISER_QUEUE_HASH_LENGTH);
    return `${qualified.slice(0, FINALISER_QUEUE_PREFIX_LENGTH)}-${hash}${FINALISER_QUEUE_SUFFIX}`;
}

/** The alarm names of the queues (prefix `<name>-<baseStackName>-uploadSession`). */
export function uploadSessionQueueAlarmNames(config: Config.Config): {
    finaliserDeadLetters: string;
    finaliserBacklogAge: string;
    streamCleanupDeadLetters: string;
} {
    const base = `${config.name}-${config.app.baseStackName}-uploadSession`;
    return {
        finaliserDeadLetters: `${base}FinaliserDeadLetters`,
        finaliserBacklogAge: `${base}FinaliserBacklogAge`,
        streamCleanupDeadLetters: `${base}StreamCleanupDeadLetters`,
    };
}

/**
 * A handle on the finaliser queue built from its fixed name in the stack of `scope`: the ARN uses that stack's
 * partition, Region and account, and the URL is derived from the ARN. No cross-stack reference, so no Output.
 * `kmsKey` is the shared customer managed key when app.useKmsCmkEncryption is on (grants add its key use).
 */
export function uploadSessionFinaliserQueueHandle(
    scope: Construct,
    id: string,
    config: Config.Config,
    kmsKey: kms.IKey | undefined
): sqs.IQueue {
    // formatArn writes the stack's partition, Region and account as pseudo parameters inside one string, which
    // the precreated IAM role tool (tools/VamsIamRoles) resolves; a Fn.join would reach it as one opaque token.
    const queueArn = Stack.of(scope).formatArn({
        service: "sqs",
        resource: uploadSessionFinaliserQueueName(config),
    });
    return sqs.Queue.fromQueueAttributes(scope, id, {
        queueArn,
        queueName: uploadSessionFinaliserQueueName(config),
        keyArn: config.app.useKmsCmkEncryption.enabled ? kmsKey?.keyArn : undefined,
    });
}

export interface UploadSessionQueues {
    /** Work ranges for the move of staged files into their assets. */
    finaliserQueue: sqs.Queue;
    finaliserDlq: sqs.Queue;
    /** Dead-letter target of the files table stream's cleanup function (an on-failure destination). */
    streamCleanupDlq: sqs.Queue;
}

/**
 * Build the upload session queues and their alarms in `scope` (ApiBuilder3). Call only when
 * app.uploadSessions.enabled is true. The construct ids are the ones the storage stack used, so the logical
 * ids keep their readable prefixes (UploadSessionFinaliserQueue..., UploadSessionFinaliserDLQ...,
 * UploadSessionStreamCleanupDLQ...).
 */
export function buildUploadSessionQueues(
    scope: Construct,
    config: Config.Config,
    kmsKey: kms.IKey | undefined
): UploadSessionQueues {
    // Dead-letter queues. A message left in one needs an operator: the alarms below signal it and the
    // runbook (docs, troubleshooting) says how to redrive it. Moves are repeat-safe.
    // The shared key the storage stack passes (defined only with app.useKmsCmkEncryption), as before the move.
    const encryptionKey = kmsKey;
    const queueEncryption = {
        encryption: encryptionKey ? sqs.QueueEncryption.KMS : sqs.QueueEncryption.SQS_MANAGED,
        encryptionMasterKey: encryptionKey,
        enforceSSL: true,
    };
    const finaliserDlq = new sqs.Queue(scope, "UploadSessionFinaliserDLQ", {
        ...queueEncryption,
        retentionPeriod: Duration.days(14),
    });
    const streamCleanupDlq = new sqs.Queue(scope, "UploadSessionStreamCleanupDLQ", {
        ...queueEncryption,
        retentionPeriod: Duration.days(14),
    });
    NagSuppressions.addResourceSuppressions(
        [finaliserDlq, streamCleanupDlq],
        [
            {
                id: "AwsSolutions-SQS3",
                reason: "A dead-letter queue is the end of the path: a message here has failed its retries and needs an operator, signalled by the alarm on this queue. A queue behind it would only move the same message.",
            },
        ]
    );
    // Finaliser queue: one message is a work range {uploadId, afterFileId, limit} of staged files to move into
    // their assets (not one message per file, so a 100,000-file session is not 100,000 messages). The
    // visibility timeout is six times the 5-minute consumer timeout. Senders hold an identity policy; no
    // EventBridge rule feeds it, so its queue policy holds only the TLS-only deny.
    const finaliserQueue = new sqs.Queue(scope, "UploadSessionFinaliserQueue", {
        ...queueEncryption,
        queueName: uploadSessionFinaliserQueueName(config),
        visibilityTimeout: UPLOAD_SESSION_FINALISER_VISIBILITY_TIMEOUT,
        // 4 days (the SQS default). SQS ages a message from its first enqueue, not from the move to the
        // dead-letter queue, so the dead-letter queue (14 days, the SQS maximum) must outlive the source queue:
        // a range dead-lettered at the end of its 4 days still has 10 days for an operator.
        retentionPeriod: UPLOAD_SESSION_FINALISER_QUEUE_RETENTION,
        deadLetterQueue: {
            queue: finaliserDlq,
            maxReceiveCount: UPLOAD_SESSION_FINALISER_MAX_RECEIVE_COUNT,
        },
    });

    const alarmNames = uploadSessionQueueAlarmNames(config);
    new cloudwatch.Alarm(scope, "UploadSessionFinaliserDlqAlarm", {
        alarmName: alarmNames.finaliserDeadLetters,
        alarmDescription:
            "An upload session move range failed its retries and is in the finaliser dead-letter queue. " +
            "Fix the cause, then redrive the messages to the finaliser queue (a move is safe to repeat).",
        metric: finaliserDlq.metricApproximateNumberOfMessagesVisible({
            period: Duration.minutes(5),
            statistic: cloudwatch.Stats.MAXIMUM,
        }),
        threshold: 0,
        comparisonOperator: cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
        evaluationPeriods: 1,
        treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
    });
    new cloudwatch.Alarm(scope, "UploadSessionFinaliserQueueAgeAlarm", {
        alarmName: alarmNames.finaliserBacklogAge,
        alarmDescription:
            `The oldest upload session move range has waited more than ${UPLOAD_SESSION_FINALISER_MAX_AGE_ALARM_MINUTES} ` +
            "minutes in the finaliser queue: the consumer is slow, throttled or stopped. Check its errors and " +
            "concurrency (app.uploadSessions.moveMaxConcurrency).",
        metric: finaliserQueue.metricApproximateAgeOfOldestMessage({
            period: Duration.minutes(5),
            statistic: cloudwatch.Stats.MAXIMUM,
        }),
        threshold: UPLOAD_SESSION_FINALISER_MAX_AGE_ALARM_MINUTES * 60,
        comparisonOperator: cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
        evaluationPeriods: 1,
        treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
    });
    new cloudwatch.Alarm(scope, "UploadSessionStreamCleanupDlqAlarm", {
        alarmName: alarmNames.streamCleanupDeadLetters,
        alarmDescription:
            "An upload session record was removed by DynamoDB time to live but its multipart upload or " +
            "staged object could not be cleaned up. The message holds the stream record; abort the " +
            "upload and delete the staged object by hand (runbook: orphan multipart uploads), then delete it.",
        metric: streamCleanupDlq.metricApproximateNumberOfMessagesVisible({
            period: Duration.minutes(5),
            statistic: cloudwatch.Stats.MAXIMUM,
        }),
        threshold: 0,
        comparisonOperator: cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
        evaluationPeriods: 1,
        treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
    });

    return { finaliserQueue, finaliserDlq, streamCleanupDlq };
}
