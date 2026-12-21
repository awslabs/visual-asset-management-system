/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as lambda from "aws-cdk-lib/aws-lambda";
import { storageResources } from "../nestedStacks/storage/storageBuilder-nestedStack";
import * as path from "path";
import * as iam from "aws-cdk-lib/aws-iam";
import * as cdk from "aws-cdk-lib";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import { Construct } from "constructs";
import { Duration } from "aws-cdk-lib";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import { LAMBDA_PYTHON_RUNTIME } from "../../config/config";
import {
    kmsKeyLambdaPermissionAddToResourcePolicy,
    globalLambdaEnvironmentsAndPermissions,
    suppressCdkNagLambda,
    setupSecurityAndLoggingEnvironmentAndPermissions,
} from "../helper/security";
import * as Service from "../../lib/helper/service-helper";
import * as Config from "../../config/config";

export function buildSendEmailFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    // Per-asset subscription topics are named AssetTopic<databaseId>-<assetId>-<hash> and created at
    // runtime, so the exact ARN is not known at synthesis. The account and Region ARE known, and
    // wildcarding them made this a publish grant against any account's topics of that name.
    const assetTopicWildcardArn = cdk.Fn.sub(
        `arn:${Service.Partition()}:sns:${config.env.region}:${config.env.account}:AssetTopic*`
    );
    const name = "sendEmail";
    const fun = new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        handler: `handlers.sendEmail.${name}.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(15),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? vpc
                : undefined, //Use VPC when flagged to use for all lambdas
        vpcSubnets:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? { subnets: subnets }
                : undefined,

        environment: {},
    });

    // Before each publish the handler checks every subscriber against the asset and removes the
    // topic subscriptions of one who may no longer view it.
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            actions: ["sns:Publish", "sns:ListSubscriptionsByTopic", "sns:Unsubscribe"],
            resources: [assetTopicWildcardArn],
        })
    );

    storageResources.dynamo.assetStorageTable.grantReadData(fun);
    // The subscription row (who is subscribed) and the user record (the address a subscriber was
    // subscribed under) for that check: one GetItem each.
    storageResources.dynamo.subscriptionsStorageTable.grant(fun, "dynamodb:GetItem");
    storageResources.dynamo.userStorageTable.grant(fun, "dynamodb:GetItem");
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagLambda(fun);
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);
    return fun;
}
