/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as lambda from "aws-cdk-lib/aws-lambda";
import * as logs from "aws-cdk-lib/aws-logs";
import { Construct } from "constructs";
import { PopulatorRuntime } from "../../../lib/nestedStacks/storage/customResources/populateS3AssetBucketsTable";

/**
 * The layer and audit actions log group the table populator's backend handler is built with, for a test
 * stack that builds the populator on its own. The storage stack passes its common layer and its own
 * actions log group.
 */
export function testPopulatorRuntime(scope: Construct): PopulatorRuntime {
    return {
        lambdaCommonBaseLayer: lambda.LayerVersion.fromLayerVersionArn(
            scope,
            "TestCommonLayer",
            "arn:aws:lambda:us-east-1:111111111111:layer:vams-common:1"
        ),
        auditActionsLogGroup: logs.LogGroup.fromLogGroupName(
            scope,
            "TestActionsAuditLogGroup",
            "/aws/vendedlogs/VAMSAuditActions-test"
        ),
        runtimeRegistrationEnabled: false,
    };
}
