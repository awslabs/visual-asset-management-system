/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Bucket registration identity (#1889): what the S3 asset buckets table populator is given and may
 * read. Its behaviour (matching, paging, retiring, duplicate rows, overlaps, adoption) is tested on the
 * backend handler itself: backend/tests/handlers/buckets/test_crPopulateS3AssetBucketsTable_*.py.
 *
 * - each record carries its fallback database, and its key only when one is declared;
 * - the Lambda reads the asset table only through its bucketId index.
 */

import * as cdk from "aws-cdk-lib";
import * as dynamodb from "aws-cdk-lib/aws-dynamodb";
import * as s3 from "aws-cdk-lib/aws-s3";
import { Template } from "aws-cdk-lib/assertions";
import { createPopulateS3AssetBucketsTableCustomResource } from "../../lib/nestedStacks/storage/customResources/populateS3AssetBucketsTable";
import { s3AssetBucketRecords, addS3AssetBucket } from "../../lib/helper/s3AssetBuckets";
import { newTestApp } from "../support/testApp";
import { testPopulatorRuntime } from "./fixtures/populatorRuntime";

const buildStack = () => {
    s3AssetBucketRecords.length = 0;
    const app = newTestApp();
    const stack = new cdk.Stack(app, "TestStack", {
        env: { account: "111111111111", region: "us-east-1" },
    });
    const table = new dynamodb.Table(stack, "S3AssetBucketsStorageTable", {
        partitionKey: { name: "bucketId", type: dynamodb.AttributeType.STRING },
        sortKey: { name: "bucketName:baseAssetsPrefix", type: dynamodb.AttributeType.STRING },
    });
    const assetTable = new dynamodb.Table(stack, "AssetStorageTable", {
        partitionKey: { name: "databaseId", type: dynamodb.AttributeType.STRING },
        sortKey: { name: "assetId", type: dynamodb.AttributeType.STRING },
    });
    assetTable.addGlobalSecondaryIndex({
        indexName: "BucketIdGSI",
        partitionKey: { name: "bucketId", type: dynamodb.AttributeType.STRING },
        sortKey: { name: "assetId", type: dynamodb.AttributeType.STRING },
    });
    addS3AssetBucket(
        s3.Bucket.fromBucketArn(stack, "Bucket", "arn:aws:s3:::vams-x"),
        "/",
        "default"
    );
    createPopulateS3AssetBucketsTableCustomResource(
        stack,
        "PopulateS3AssetBucketsTable",
        table,
        undefined,
        { table: assetTable, bucketIdIndexName: "BucketIdGSI" },
        testPopulatorRuntime(stack)
    );
    return Template.fromStack(stack);
};

let template: Template;

beforeAll(() => {
    template = buildStack();
});

describe("custom resource properties", () => {
    test("each record carries its fallback database, and its key only when one is declared", () => {
        s3AssetBucketRecords.length = 0;
        const app = newTestApp();
        const stack = new cdk.Stack(app, "PropsStack", {
            env: { account: "111111111111", region: "us-east-1" },
        });
        const table = new dynamodb.Table(stack, "S3AssetBucketsStorageTable", {
            partitionKey: { name: "bucketId", type: dynamodb.AttributeType.STRING },
            sortKey: { name: "bucketName:baseAssetsPrefix", type: dynamodb.AttributeType.STRING },
        });
        addS3AssetBucket(s3.Bucket.fromBucketArn(stack, "A", "arn:aws:s3:::vams-a"), "/", "dba");
        addS3AssetBucket(
            s3.Bucket.fromBucketArn(stack, "B", "arn:aws:s3:::vams-b"),
            "data/",
            "dbb",
            "222222222222",
            "arn:aws:kms:us-east-1:222222222222:key/k1"
        );
        createPopulateS3AssetBucketsTableCustomResource(
            stack,
            "Populate",
            table,
            undefined,
            undefined,
            testPopulatorRuntime(stack)
        );
        const resources = Object.values(
            Template.fromStack(stack).findResources("AWS::CloudFormation::CustomResource")
        );
        expect(resources).toHaveLength(1);
        const buckets = JSON.parse((resources[0] as any).Properties.buckets);
        expect(
            buckets.map((b: any) => [b.bucketName, b.defaultSyncDatabaseId, b.bucketKmsKeyArn])
        ).toEqual([
            ["vams-a", "dba", undefined],
            ["vams-b", "dbb", "arn:aws:kms:us-east-1:222222222222:key/k1"],
        ]);
    });
});

describe("asset table grant", () => {
    test("is Query on the bucketId index only", () => {
        const policies = template.findResources("AWS::IAM::Policy");
        const statements = Object.values(policies).flatMap(
            (p: any) => p.Properties.PolicyDocument.Statement
        );
        const assetStatements = statements.filter((s: any) =>
            JSON.stringify(s.Resource).includes("AssetStorageTable")
        );
        expect(assetStatements).toHaveLength(1);
        expect(assetStatements[0].Action).toBe("dynamodb:Query");
        expect(JSON.stringify(assetStatements[0].Resource)).toContain("/index/BucketIdGSI");
    });
});
