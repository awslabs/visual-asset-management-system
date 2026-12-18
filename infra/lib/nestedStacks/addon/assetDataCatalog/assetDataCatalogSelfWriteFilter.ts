/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Asset Data Catalog add-on: the catalog's own writers, for the file subscriber's early self-write skip
 * (throughput item 7, round 2).
 *
 * The catalog's own writes into an asset folder (the staged parts of the extract step, the file index and parts the
 * commit step writes, the copies of the prune function) reach the file topic like any write. A key cannot tell them
 * apart from a user's write under `catalog/`, so the writer decides: an S3 event record names it in
 * `userIdentity.principalId`, `AWS:<role id>:<session>`, and a Lambda function's session is its own name.
 *
 * Round 1 set an SNS subscription filter policy on these principals. SNS evaluates a key under an array of objects
 * per element (any element matches), and it has no "every element" rule, so a policy cannot deliver a message that
 * mixes a self-write with a record it cannot classify (no principal, for example) without also delivering every
 * self-write batch, and a wrong guess would drop a user's write silently. The filter is therefore gone (fail open:
 * every message reaches the queue), and the file subscriber skips, record by record and before any read, an object
 * creation whose principal is one of these and whose key is not `catalog/schema.json`
 * (`assetDataCatalogFileSync.py`, `selfWriteEarlySkip`). The function's environment carries the principals as
 * `ASSET_DATA_CATALOG_SELF_WRITER_PRINCIPALS` (comma-separated). The Fargate extractor's sessions are task ids, not a
 * fixed name, so its writes are routed and ignored as before. With `app.iamRoleConfig.useCustomVamsStackRoles` the
 * roles are pre-created and their ids are not in the template: the variable is empty and nothing is skipped early.
 */

import * as cdk from "aws-cdk-lib";
import * as iam from "aws-cdk-lib/aws-iam";
import * as lambda from "aws-cdk-lib/aws-lambda";
import * as Config from "../../../../config/config";

/** The environment variable of the file subscriber that lists the catalog's writer principals. */
export const SELF_WRITER_PRINCIPALS_ENV = "ASSET_DATA_CATALOG_SELF_WRITER_PRINCIPALS";

/** `AWS:<role id>:<function name>`: the S3 event principal of a write a Lambda function made with its role. */
export function lambdaWriterPrincipal(fn: lambda.Function): string | undefined {
    const role = fn.role;
    if (!(role instanceof iam.Role)) {
        return undefined;
    }
    return cdk.Fn.join(":", ["AWS", role.roleId, fn.functionName]);
}

/**
 * The comma-separated writer principals for the file subscriber's early skip: empty with pre-created roles, or when
 * no writer has a role of the stack's own.
 */
export function selfWriterPrincipals(writers: lambda.Function[], config: Config.Config): string {
    if (config.app.iamRoleConfig?.useCustomVamsStackRoles) {
        return "";
    }
    const principals = writers
        .map(lambdaWriterPrincipal)
        .filter((p): p is string => p !== undefined);
    return principals.length === 0 ? "" : cdk.Fn.join(",", principals);
}
