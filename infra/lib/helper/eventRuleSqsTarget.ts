/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as cdk from "aws-cdk-lib";
import * as events from "aws-cdk-lib/aws-events";
import * as iam from "aws-cdk-lib/aws-iam";
import * as sqs from "aws-cdk-lib/aws-sqs";
import { Service } from "./service-helper";

export interface RuleScopedSqsTargetProps {
    readonly deadLetterQueue?: sqs.IQueue;
    readonly retryAttempts?: number;
}

/**
 * An EventBridge rule target for an SQS queue. The queue policy statement lets the EventBridge service
 * principal send only on behalf of the one rule that targets the queue (aws:SourceArn) in this account
 * (aws:SourceAccount). The target writes no key policy grant: with a customer managed key, delivery
 * relies on the key's own policy statement, which admits the EventBridge service principal with no
 * condition (kmsKeyPolicyStatementPrincipalGenerator in security.ts).
 */
export class RuleScopedSqsTarget implements events.IRuleTarget {
    constructor(
        private readonly queue: sqs.IQueue,
        private readonly props: RuleScopedSqsTargetProps = {}
    ) {}

    bind(rule: events.IRule): events.RuleTargetConfig {
        const stack = cdk.Stack.of(this.queue);
        // A statement on the queue policy only: `grantSendMessages` would also write the rule's ARN into
        // the key policy of a customer managed key, which makes the storage stack (owner of the key)
        // consume this stack's outputs while this stack consumes storage (circular). The key policy
        // already admits the EventBridge service principal.
        this.queue.addToResourcePolicy(
            new iam.PolicyStatement({
                principals: [Service("EVENTS").Principal],
                actions: ["sqs:SendMessage", "sqs:GetQueueAttributes", "sqs:GetQueueUrl"],
                resources: [this.queue.queueArn],
                conditions: {
                    ArnEquals: { "aws:SourceArn": rule.ruleArn },
                    StringEquals: { "aws:SourceAccount": stack.account },
                },
            })
        );

        const dlq = this.props.deadLetterQueue;
        if (dlq) {
            dlq.addToResourcePolicy(
                new iam.PolicyStatement({
                    principals: [Service("EVENTS").Principal],
                    actions: ["sqs:SendMessage"],
                    resources: [dlq.queueArn],
                    conditions: {
                        ArnEquals: { "aws:SourceArn": rule.ruleArn },
                        StringEquals: { "aws:SourceAccount": stack.account },
                    },
                })
            );
        }

        return {
            arn: this.queue.queueArn,
            targetResource: this.queue,
            deadLetterConfig: dlq ? { arn: dlq.queueArn } : undefined,
            retryPolicy:
                this.props.retryAttempts !== undefined
                    ? { maximumRetryAttempts: this.props.retryAttempts }
                    : undefined,
        };
    }
}
