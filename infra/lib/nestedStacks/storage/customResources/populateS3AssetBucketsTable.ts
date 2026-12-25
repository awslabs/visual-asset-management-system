/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as cdk from "aws-cdk-lib";
import * as lambda from "aws-cdk-lib/aws-lambda";
import * as cr from "aws-cdk-lib/custom-resources";
import * as dynamodb from "aws-cdk-lib/aws-dynamodb";
import * as s3 from "aws-cdk-lib/aws-s3";
import * as iam from "aws-cdk-lib/aws-iam";
import { Duration } from "aws-cdk-lib";
import { Construct, IConstruct } from "constructs";
import * as logs from "aws-cdk-lib/aws-logs";
import * as path from "path";
import { LAMBDA_MEMORY_SIZE, LAMBDA_PYTHON_RUNTIME } from "../../../../config/config";
import * as s3AssetBuckets from "../../../helper/s3AssetBuckets";
import {
    grantAuditActionsLogWritePermissions,
    suppressCdkNagLambda,
} from "../../../helper/security";

/**
 * The s3:ListBucketVersions statements of the populator's role (#1979): one per registered bucket ARN,
 * each limited by `s3:prefix` to the key prefixes registered on that bucket (no leading `/`, one trailing
 * `/`, as object keys spell them), and one statement without a condition for the buckets that have a
 * registration at their root.
 */
export function listBucketVersionsStatements(
    bucketRecords: s3AssetBuckets.S3AssetBucketRecord[]
): iam.PolicyStatement[] {
    const prefixesByArn = new Map<string, Set<string>>();
    const rootArns = new Set<string>();
    for (const record of bucketRecords) {
        const arn = record.bucket.bucketArn;
        const trimmed = (record.prefix || "").replace(/^\/+|\/+$/g, "");
        if (!trimmed) {
            rootArns.add(arn);
            continue;
        }
        let prefixes = prefixesByArn.get(arn);
        if (!prefixes) {
            prefixes = new Set();
            prefixesByArn.set(arn, prefixes);
        }
        prefixes.add(`${trimmed}/`);
    }
    const statements: iam.PolicyStatement[] = [];
    if (rootArns.size > 0) {
        statements.push(
            new iam.PolicyStatement({
                actions: ["s3:ListBucketVersions"],
                resources: Array.from(rootArns),
                effect: iam.Effect.ALLOW,
            })
        );
    }
    for (const [arn, prefixes] of prefixesByArn) {
        if (rootArns.has(arn)) {
            continue;
        }
        statements.push(
            new iam.PolicyStatement({
                actions: ["s3:ListBucketVersions"],
                resources: [arn],
                conditions: { StringEquals: { "s3:prefix": Array.from(prefixes).sort() } },
                effect: iam.Effect.ALLOW,
            })
        );
    }
    return statements;
}

/** What the populator's backend handler needs besides the tables. */
export interface PopulatorRuntime {
    lambdaCommonBaseLayer: lambda.ILayerVersion;
    auditActionsLogGroup: logs.ILogGroup;
    /**
     * app.assetBuckets.runtimeRegistration.enabled. With it false the populator refuses a deployment
     * while a run-time registration the configuration does not name is active.
     */
    runtimeRegistrationEnabled: boolean;
}

/**
 * Creates a custom resource that populates the S3AssetBucketsStorageTable with bucket information
 * @param scope The construct scope
 * @param id The construct ID
 * @param table The DynamoDB table to populate
 * @param newBucket Optional reference to a newly created bucket to add as a dependency
 * @param assetTable Optional asset table and its bucketId index. When two rows exist for one
 *   registration, the Lambda queries the index (one item per row) to keep the row assets reference
 *   as the one that answers lookups. Without it the Lambda keeps every row and logs the choice.
 * @param runtime The common Lambda layer the backend handler imports from, the audit actions log group
 *   it writes its system records to, and whether run-time bucket registration is on
 * @returns The custom resource
 */
export function createPopulateS3AssetBucketsTableCustomResource(
    scope: Construct,
    id: string,
    table: dynamodb.Table,
    newBucket: s3.Bucket | undefined,
    assetTable: { table: dynamodb.Table; bucketIdIndexName: string } | undefined,
    runtime: PopulatorRuntime
): cdk.CustomResource {
    // The custom resource Lambda. Its handler is backend code
    // (backend/backend/handlers/buckets/crPopulateS3AssetBucketsTable.py, with the common layer), so it
    // records the adoption of a run-time registration through the audit writer. It stays outside the
    // VPC: it calls Amazon S3 in the buckets' Regions and AWS CloudFormation.
    const populateS3AssetBucketsTableLambda = new lambda.Function(scope, `${id}Lambda`, {
        runtime: LAMBDA_PYTHON_RUNTIME,
        code: lambda.Code.fromAsset(path.join(__dirname, "../../../../../backend/backend")),
        handler: "handlers.buckets.crPopulateS3AssetBucketsTable.lambda_handler",
        layers: [runtime.lambdaCommonBaseLayer],
        memorySize: LAMBDA_MEMORY_SIZE,
        timeout: Duration.minutes(5),
        environment: {
            // The audit writer resolves the actions log group from this variable, so the record does
            // not wait for the resource-name parameters, which a later stack publishes.
            AUDIT_LOG_ACTIONS: runtime.auditActionsLogGroup.logGroupName,
            // The switch-off guard: set on the function rather than the resource properties, so the
            // custom resource's properties do not change with it.
            RUNTIME_BUCKET_REGISTRATION_ENABLED: runtime.runtimeRegistrationEnabled
                ? "true"
                : "false",
        },
    });

    // Grant the Lambda function permissions to read/write to the DynamoDB table
    table.grantReadWriteData(populateS3AssetBucketsTableLambda);

    // Whether an Update is a rollback is read from the status of the stack that holds the resource and,
    // when it is nested, of its parent (is_rollback): DescribeStacks on exactly those two stacks.
    const holdingStack = cdk.Stack.of(scope);
    const statusStackIds = [cdk.Aws.STACK_ID];
    if (holdingStack.nestedStackParent) {
        statusStackIds.push(holdingStack.nestedStackParent.stackId);
    }
    populateS3AssetBucketsTableLambda.addToRolePolicy(
        new iam.PolicyStatement({
            actions: ["cloudformation:DescribeStacks"],
            resources: statusStackIds,
            effect: iam.Effect.ALLOW,
        })
    );

    // Which of two rows for one registration assets reference: Query on the asset table's bucketId
    // index only (no table read, no scan), plus decrypt when the table uses the customer managed key.
    if (assetTable) {
        populateS3AssetBucketsTableLambda.addToRolePolicy(
            new iam.PolicyStatement({
                actions: ["dynamodb:Query"],
                resources: [`${assetTable.table.tableArn}/index/${assetTable.bucketIdIndexName}`],
                effect: iam.Effect.ALLOW,
            })
        );
        assetTable.table.encryptionKey?.grantDecrypt(populateS3AssetBucketsTableLambda);
    }

    const bucketRecords = s3AssetBuckets.getS3AssetBucketRecords();

    // Grant the Lambda function permissions to check S3 bucket versioning status. Scoped to the
    // registered asset buckets; a bucket registered under several prefixes yields one ARN.
    const registeredBucketArns = Array.from(
        new Set(bucketRecords.map((record) => record.bucket.bucketArn))
    );
    if (registeredBucketArns.length > 0) {
        populateS3AssetBucketsTableLambda.addToRolePolicy(
            new iam.PolicyStatement({
                actions: ["s3:GetBucketVersioning"],
                resources: registeredBucketArns,
                effect: iam.Effect.ALLOW,
            })
        );
    }

    // The non-empty prefix check of a new registration with the default layout (#1979) lists one object
    // version under the registration's prefix. s3:ListBucketVersions on the registered bucket ARNs only,
    // limited by s3:prefix to the prefixes registered on each bucket; a bucket with a registration at its
    // root gets the statement without the condition, because that registration lists the whole bucket.
    for (const statement of listBucketVersionsStatements(bucketRecords)) {
        populateS3AssetBucketsTableLambda.addToRolePolicy(statement);
    }

    // The system audit record of an adopted registration: the actions log group only.
    grantAuditActionsLogWritePermissions(
        populateS3AssetBucketsTableLambda,
        runtime.auditActionsLogGroup
    );

    suppressCdkNagLambda(populateS3AssetBucketsTableLambda);

    // S3 Transfer Acceleration (#1610): the Lambda verifies acceleration is enabled on every flagged
    // bucket, so the read grant is scoped to the flagged buckets only. With no flagged bucket the
    // statement is not emitted and the role's policy is unchanged.
    const acceleratedBucketArns = Array.from(
        new Set(
            bucketRecords
                .filter((record) => record.isAccelerated)
                .map((record) => record.bucket.bucketArn)
        )
    );
    if (acceleratedBucketArns.length > 0) {
        populateS3AssetBucketsTableLambda.addToRolePolicy(
            new iam.PolicyStatement({
                actions: ["s3:GetAccelerateConfiguration"],
                resources: acceleratedBucketArns,
                effect: iam.Effect.ALLOW,
            })
        );
    }

    // Prepare bucket data for the custom resource. isDefault is resolved per bucket record at synth
    // time (exactly one record is the VAMS default), so the Lambda writes the flag directly with no
    // name/ARN matching. bucketRegion is the record's Region, or the deployment Region for a bucket
    // registered without one, so every row carries a Region the handlers can sign for.
    const deploymentRegion = cdk.Stack.of(scope).region;
    // Built when the template is synthesized, after the storage stack has created each record's
    // bucket-sync queues (their URLs are set on the records then).
    const bucketData = () =>
        bucketRecords.map((record) => ({
            bucketName: record.bucket.bucketName,
            prefix: record.prefix || "/",
            isDefault: !!record.isDefault,
            bucketRegion: record.region || deploymentRegion,
            bucketAccountId: record.accountId,
            // Present only when true, so the custom resource properties of a deployment without
            // acceleration are unchanged.
            ...(record.isAccelerated ? { isAccelerated: true } : {}),
            tagSyncedObjects: record.tagSyncedObjects,
            ...(record.syncCreatedQueueUrl
                ? { syncCreatedQueueUrl: record.syncCreatedQueueUrl }
                : {}),
            defaultSyncDatabaseId: record.defaultSyncDatabaseId,
            ...(record.kmsKeyArn || record.registrationKmsKeyArn
                ? { bucketKmsKeyArn: record.kmsKeyArn || record.registrationKmsKeyArn }
                : {}),
            // The layout a new row gets and whether the entry set it (#1979); a stored row keeps its own.
            assetLayout: record.assetLayout,
            layoutExplicit: record.layoutExplicit,
            autoCreateAssets: record.autoCreateAssets,
            autoCreateDatabases: record.autoCreateDatabases,
            // The created bucket's settings are app.assetBuckets'; an external entry's are its
            // app.assetBuckets.externalAssetBuckets entry's. Present only on the created bucket.
            ...(record.createdBucket ? { createdBucket: true } : {}),
        }));

    // Create the custom resource provider
    const populateS3AssetBucketsTableProvider = new cr.Provider(scope, `${id}Provider`, {
        onEventHandler: populateS3AssetBucketsTableLambda,
    });

    // Create the custom resource
    const customResource = new cdk.CustomResource(scope, id, {
        serviceToken: populateS3AssetBucketsTableProvider.serviceToken,
        properties: {
            buckets: cdk.Lazy.string({ produce: () => JSON.stringify(bucketData()) }),
            tableName: table.tableName,
            // The ExpectedBucketOwner of a bucket registered without bucketAccountId.
            deploymentAccountId: cdk.Stack.of(scope).account,
            ...(assetTable
                ? {
                      assetTableName: assetTable.table.tableName,
                      assetTableBucketIdIndex: assetTable.bucketIdIndexName,
                  }
                : {}),
            // Add a timestamp to force the custom resource to run on every deployment
            timestamp: new Date().toISOString(),
        },
    });

    // Add dependency to ensure the table exists before the custom resource runs
    customResource.node.addDependency(table);

    // Add dependency to ensure the new bucket exists before the custom resource runs (if provided)
    if (newBucket) {
        customResource.node.addDependency(newBucket);
    }

    return customResource;
}

/**
 * With run-time bucket registration on (#1735): the populator asks the rules reconcile to rebuild the
 * run-time ingest's event patterns at the end of every deploy (backend
 * crPopulateS3AssetBucketsTable.request_rules_reconcile_after_deploy). A deploy that changes a rule's
 * definition makes AWS CloudFormation write the rule with its template pattern, the sentinel, so the
 * bucket names the reconcile wrote are gone until it runs again; the request restores them in the same
 * deploy, and it also takes an adopted bucket out of the patterns. The custom resource depends on the
 * deployment Region's rules, so it runs after CloudFormation has written them (the other Regions' rules are
 * in the cross-Region stacks, which deploy before this one). The function name comes from the
 * populator's environment (same stack); the invoke grant names that one function.
 */
export function connectPopulatorToRulesReconcile(
    scope: Construct,
    id: string,
    rulesFunction: lambda.IFunction,
    rules: IConstruct[]
): void {
    const populator = scope.node.findChild(`${id}Lambda`) as lambda.Function;
    const customResource = scope.node.findChild(id);
    populator.addEnvironment("RUNTIME_BUCKET_RULES_FUNCTION_NAME", rulesFunction.functionName);
    populator.addToRolePolicy(
        new iam.PolicyStatement({
            actions: ["lambda:InvokeFunction"],
            resources: [rulesFunction.functionArn],
            effect: iam.Effect.ALLOW,
        })
    );
    for (const rule of rules) {
        customResource.node.addDependency(rule);
    }
}
