/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Asset Data Catalog add-on: the file-sync subscription's filter policy (throughput item 7).
 *
 * The catalog's own writes into an asset folder (the staged parts of the extract step, the file index and parts the
 * commit step writes, the copies of the prune function) reach the file topic like any write, and the file subscriber
 * only ignores them (`catalogSelfWrite`, `nonCurrentRunFolderEvent`): about 10 percent of its messages in the
 * 2026-12-17 load test. A key cannot tell them apart from a user's write under `catalog/` (a user-provided table, a
 * foreign write into a run folder that must be repaired), so the filter reads who wrote: an S3 event record names
 * the writer in `userIdentity.principalId`, `AWS:<role id>:<session>`, and a Lambda function's session is the
 * function's name. The policy (scope MessageBody) delivers a message unless every record in it is an object
 * creation by one of the catalog's writer functions that is not `catalog/schema.json` (the catalog's inferred
 * schema is read back). It delivers:
 *
 *  - a message with no record principal (the topic's relayed DynamoDB stream records, an import record);
 *  - a record by any other principal;
 *  - every removal (`ObjectRemoved*`), whoever made it;
 *  - a key ending in `catalog/schema.json`.
 *
 * A record the filter lets through is still routed and ignored as before, so a principal that does not match (an
 * unexpected session name) only costs a message. The Fargate extractor's sessions are task ids, not a fixed name,
 * so its writes are not filtered. With `app.iamRoleConfig.useCustomVamsStackRoles` the roles are pre-created and
 * their ids are not known to the template, so no filter is set.
 */

import * as cdk from "aws-cdk-lib";
import * as iam from "aws-cdk-lib/aws-iam";
import * as lambda from "aws-cdk-lib/aws-lambda";
import * as sns from "aws-cdk-lib/aws-sns";
import * as Config from "../../../../config/config";

/** The key the catalog's inferred schema is written under, read back by the file subscriber. */
export const SELF_WRITE_FILTER_SCHEMA_SUFFIX = "catalog/schema.json";

/** `AWS:<role id>:<function name>`: the S3 event principal of a write a Lambda function made with its role. */
export function lambdaWriterPrincipal(fn: lambda.Function): string | undefined {
    const role = fn.role;
    if (!(role instanceof iam.Role)) {
        return undefined;
    }
    return cdk.Fn.join(":", ["AWS", role.roleId, fn.functionName]);
}

/** The filter policy for the given writer principals (none: no filter). */
export function selfWriteFilterPolicy(principals: string[]): Record<string, unknown> | undefined {
    if (principals.length === 0) {
        return undefined;
    }
    return {
        $or: [
            { Records: { userIdentity: { principalId: [{ exists: false }] } } },
            { Records: { userIdentity: { principalId: [{ "anything-but": principals }] } } },
            { Records: { eventName: [{ prefix: "ObjectRemoved" }] } },
            { Records: { s3: { object: { key: [{ suffix: SELF_WRITE_FILTER_SCHEMA_SUFFIX }] } } } },
        ],
    };
}

/**
 * Sets the filter on the file-sync subscription for the catalog's writer functions. Returns the policy set, or
 * undefined when none is (pre-created roles, or no writer with a role of the stack's own).
 */
export function applySelfWriteFilter(
    subscription: sns.Subscription,
    writers: lambda.Function[],
    config: Config.Config
): Record<string, unknown> | undefined {
    if (config.app.iamRoleConfig?.useCustomVamsStackRoles) {
        return undefined;
    }
    const principals = writers
        .map(lambdaWriterPrincipal)
        .filter((p): p is string => p !== undefined);
    const policy = selfWriteFilterPolicy(principals);
    if (!policy) {
        return undefined;
    }
    const cfn = subscription.node.defaultChild as sns.CfnSubscription;
    cfn.addPropertyOverride("FilterPolicyScope", "MessageBody");
    cfn.addPropertyOverride("FilterPolicy", policy);
    return policy;
}
