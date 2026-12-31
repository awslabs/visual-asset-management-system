/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as dynamodb from "aws-cdk-lib/aws-dynamodb";
import * as kms from "aws-cdk-lib/aws-kms";
import { RemovalPolicy } from "aws-cdk-lib";
import * as Config from "../../../config/config";

/**
 * The properties every VAMS DynamoDB table in the storage stacks shares (StorageResourcesBuilder and
 * StorageResourcesBuilder2), so a table built in either stack is configured the same way.
 *
 * Regarding DynamoDB contributorInsightsEnabled: there is a low quota on the number of tables that can
 * use it (https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/Limits.html), so it is
 * disabled to avoid LimitExceededException during regular deployments.
 *
 * RETAIN so tables survive a stack teardown and protect their data. All VAMS tables are auto-named (no
 * explicit tableName), so retained orphans never collide with the freshly-named tables a redeploy creates.
 *
 * The values are identical to the object that used to be inline in storageBuilder-nestedStack.ts; a
 * test (storageStackSplit.test.ts) pins the Storage template so that moving them here changed no logical
 * id or property.
 */
export function dynamodbTableDefaultProps(
    config: Config.Config,
    kmsEncryptionKey: kms.IKey | undefined
): Partial<dynamodb.TableProps> {
    return {
        contributorInsightsSpecification: {
            enabled: false,
        },
        pointInTimeRecoverySpecification: {
            pointInTimeRecoveryEnabled: true,
        },
        removalPolicy: RemovalPolicy.RETAIN,
        billingMode: dynamodb.BillingMode.PAY_PER_REQUEST,
        encryption: config.app.useKmsCmkEncryption.enabled
            ? dynamodb.TableEncryption.CUSTOMER_MANAGED
            : dynamodb.TableEncryption.AWS_MANAGED,
        encryptionKey: config.app.useKmsCmkEncryption.enabled ? kmsEncryptionKey : undefined,
    };
}
