/*
 * Asset Data Catalog add-on: catalog launcher Lambda builder.
 *
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as path from "path";
import { Construct } from "constructs";
import { Duration } from "aws-cdk-lib";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as lambda from "aws-cdk-lib/aws-lambda";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import * as Config from "../../../../../config/config";
import { LAMBDA_PYTHON_RUNTIME } from "../../../../../config/config";
import {
    globalLambdaEnvironmentsAndPermissions,
    suppressCdkNagLambda,
} from "../../../../helper/security";
import { storageResources } from "../../../storage/storageBuilder-nestedStack";
import { grantCatalogAuthorizationTables, grantCatalogKms } from "./assetDataCatalogFunctions";

/** The environment of the catalog launcher: the eleven names `catalogLauncher.py` reads. */
export interface CatalogLauncherEnvironment {
    /** Name of the execute-workflow Lambda built in ApiBuilder2; only the name crosses the stack boundary. */
    EXECUTE_WORKFLOW_V2_LAMBDA_FUNCTION_NAME: string;
    LAUNCHER_WORKFLOW_ID: string;
    LAUNCHER_WORKFLOW_DATABASE_ID: string;
    LAUNCHER_PIPELINE_ID: string;
    LAUNCHER_TEMPLATE_ID: string;
    /** `drop` or `defer`: what a conflict on a single-file launch does. */
    LAUNCHER_CONFLICT_POLICY_FILE_VERSION: string;
    /** `drop` or `defer`: what a conflict on a whole-asset launch does. */
    LAUNCHER_CONFLICT_POLICY_WHOLE_ASSET: string;
    /** Comma-separated asset capability ids the asset must carry; empty for none. */
    LAUNCHER_REQUIRED_ASSET_CAPABILITIES: string;
    LAUNCHER_SLOT_COUNT: string;
    LAUNCHER_LAUNCH_RATE_PER_ASSET: string;
    LAUNCHER_LAUNCH_RATE_PER_WORKFLOW: string;
    LAUNCHER_QUEUE_URL: string;
    LAUNCHER_DLQ_URL: string;
}

/**
 * Recursive-loop setting for a function that re-sends to its own queue.
 *
 * The catalog launcher sends a launch that waits for a concurrency slot, or defers on a held whole-asset lock,
 * back to the queue it consumes. Lambda's recursive-loop detection counts a Lambda to SQS to the same Lambda
 * chain and stops it after about 16 hops, so a long wait would end part-way. ALLOW turns the detection off
 * for this function; the handler bounds its chain itself (`MAX_SLOT_WAITS` and `MAX_DEFERS` in
 * `catalogLaunch.py`) and sends what it cannot place to its DLQ. The reconcile sweep, which will re-send to
 * its own queue too, is to import this helper.
 *
 * Set in the partitions that have the detection, where it is on by default: commercial (`aws`) and the AWS
 * European Sovereign Cloud (`aws-eusc`). The AWS GovCloud (US) user guide lists it as not available, so
 * `aws-us-gov` and any other partition omit the property and the function template stays unchanged there.
 * Only a function that re-sends to its own queue takes it; the functions that do not keep the default.
 */
export function dataCatalogRecursiveLoop(config: Config.Config): lambda.RecursiveLoop | undefined {
    const partition = config.env.partition;
    return partition === "aws" || partition === "aws-eusc" ? lambda.RecursiveLoop.ALLOW : undefined;
}

/**
 * Consumes the catalog launch queue and runs the system catalog workflow once per message as SYSTEM_USER.
 * The queue, the DLQ, the event source mapping and the InvokeFunction grant on the execute-workflow Lambda
 * are added by the construct, which knows the queues and the target function's name.
 */
export function buildCatalogLauncherFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    config: Config.Config,
    vpc: ec2.IVpc | undefined,
    subnets: ec2.ISubnet[] | undefined,
    environment: CatalogLauncherEnvironment
): lambda.Function {
    const name = "catalogLauncher";
    const inVpc =
        config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas && !!vpc;
    const fun = new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../../../../backend/backend`)),
        handler: `handlers.addon.assetDataCatalog.${name}.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(15),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc: inVpc ? vpc : undefined,
        vpcSubnets: inVpc && subnets ? { subnets } : undefined,
        // A launch that waits or defers is sent back to the queue this function consumes; the handler
        // bounds that chain itself.
        recursiveLoop: dataCatalogRecursiveLoop(config),
        environment: { ...environment },
    });
    // Its queue (consume and the wait and defer re-sends) and its table reads; no handler calls AWS KMS itself.
    grantCatalogKms(fun, storageResources.encryption.kmsKey, ["dynamodb", "sqs"]);
    grantCatalogAuthorizationTables(fun, storageResources);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    // The function has no S3 access and its one table grant names exact actions on the table ARN, so it
    // needs no grant-wildcard suppression beyond the Lambda helper's.
    suppressCdkNagLambda(fun);
    return fun;
}
