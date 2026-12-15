/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { Construct } from "constructs";
import * as s3 from "aws-cdk-lib/aws-s3";
import * as s3not from "aws-cdk-lib/aws-s3-notifications";
import * as sns from "aws-cdk-lib/aws-sns";

/**
 * Destination of an external bucket's notifications whose topic policy already carries a statement
 * naming the bucket owner's account (`aws:SourceAccount`). It adds no statement of its own: the one
 * `s3not.SnsDestination` adds names the bucket ARN only, and a bucket deleted and re-created under the
 * same name in another account would still match it. The topic policy must hold the account-bound
 * statement before S3 validates the destination, which the dependency on the topic ensures.
 */
class AccountBoundTopicDestination implements s3.IBucketNotificationDestination {
    constructor(private readonly topic: sns.ITopic) {}

    bind(_scope: Construct, _bucket: s3.IBucket): s3.BucketNotificationDestinationConfig {
        return {
            arn: this.topic.topicArn,
            type: s3.BucketNotificationDestinationType.TOPIC,
            dependencies: [this.topic],
        };
    }
}

/**
 * The notification destination for `topic`. With a `bucketAccountId` (an external bucket in a known
 * account) the caller adds the account-bound publish statement itself and the destination adds none;
 * without one, the CDK destination's bucket-ARN statement is the only grant available.
 */
export function topicDestinationFor(
    topic: sns.ITopic,
    bucketAccountId: string | undefined
): s3.IBucketNotificationDestination {
    return bucketAccountId
        ? new AccountBoundTopicDestination(topic)
        : new s3not.SnsDestination(topic);
}
