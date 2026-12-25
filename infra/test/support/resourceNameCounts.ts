/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The resource-name parameter counts the documentation states, derived once from
 * `RESOURCE_PARAM_KEYS` so every test that reads a documented count compares it with the same number.
 *
 * "Published by the registry" excludes the `lambdaFunctions` category, the one `integration` value
 * the secondary API stack publishes (the workflow execution role ARN) and the deploy-time values
 * (`openSearch/*`, `web/*`, `location/*`): the search, secondary API, static web and Location Service
 * stacks publish those themselves.
 *
 * "Shipped" leaves out the keys published only with a switch the shipped configuration leaves off.
 * `architecture/details.md` states the shipped total and names those keys separately.
 */

import { RESOURCE_PARAM_KEYS } from "../../common/resourceParamKeys";

const size = (category: object): number => Object.keys(category).length;

/**
 * Published only with run-time bucket registration on (`app.assetBuckets.runtimeRegistration.enabled`,
 * off in the shipped configuration): the rules reconcile and validation function names, and the web
 * app's bucket names the bucket routes refuse.
 */
export const SWITCH_GATED_KEYS = {
    lambdaFunctions: [
        RESOURCE_PARAM_KEYS.lambdaFunctions.runtimeBucketRules,
        RESOURCE_PARAM_KEYS.lambdaFunctions.bucketValidation,
    ],
    web: [RESOURCE_PARAM_KEYS.web.bucketName, RESOURCE_PARAM_KEYS.web.accessLogsBucketName],
} as const;

export const DYNAMO = size(RESOURCE_PARAM_KEYS.dynamoTables);
export const LEGACY = size(RESOURCE_PARAM_KEYS.dynamoTablesLegacy);
export const S3 = size(RESOURCE_PARAM_KEYS.s3Buckets);
export const LOGS = size(RESOURCE_PARAM_KEYS.cloudwatchLogGroups);
export const LAMBDAS = size(RESOURCE_PARAM_KEYS.lambdaFunctions);
export const LAMBDAS_SHIPPED = LAMBDAS - SWITCH_GATED_KEYS.lambdaFunctions.length;
export const INTEGRATION = size(RESOURCE_PARAM_KEYS.integration);
/** `integration/workflowExecutionRoleArn` is published by ApiBuilder2, not through the registry. */
export const INTEGRATION_LATE_BOUND = 1;
export const OPENSEARCH = size(RESOURCE_PARAM_KEYS.openSearch);
export const WEB = size(RESOURCE_PARAM_KEYS.web);
export const LOCATION = size(RESOURCE_PARAM_KEYS.location);
export const DEPLOY_TIME_SHIPPED = OPENSEARCH + WEB - SWITCH_GATED_KEYS.web.length + LOCATION;
export const SWITCH_GATED = SWITCH_GATED_KEYS.lambdaFunctions.length + SWITCH_GATED_KEYS.web.length;
export const PUBLISHED_BY_REGISTRY =
    DYNAMO + LEGACY + S3 + LOGS + INTEGRATION - INTEGRATION_LATE_BOUND;
export const SHIPPED_TOTAL =
    PUBLISHED_BY_REGISTRY + INTEGRATION_LATE_BOUND + LAMBDAS_SHIPPED + DEPLOY_TIME_SHIPPED;
