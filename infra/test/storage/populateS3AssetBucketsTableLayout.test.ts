/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Per-registration asset layouts (#1979): the one permission the S3 asset buckets table populator gains
 * for its non-empty prefix check. The layout behaviour itself is tested on the backend handler:
 * backend/tests/handlers/buckets/test_crPopulateS3AssetBucketsTable_layout.py.
 *
 * - the role gains `s3:ListBucketVersions` on the registered bucket ARNs only, with `s3:prefix`
 *   conditions except for a bucket registered at its root.
 */

import * as cdk from "aws-cdk-lib";
import * as dynamodb from "aws-cdk-lib/aws-dynamodb";
import * as s3 from "aws-cdk-lib/aws-s3";
import { Template } from "aws-cdk-lib/assertions";
import { createPopulateS3AssetBucketsTableCustomResource } from "../../lib/nestedStacks/storage/customResources/populateS3AssetBucketsTable";
import { s3AssetBucketRecords, addS3AssetBucket } from "../../lib/helper/s3AssetBuckets";
import { newTestApp } from "../support/testApp";
import { testPopulatorRuntime } from "./fixtures/populatorRuntime";

const buildStack = (registrations: Array<[string, string]>) => {
    s3AssetBucketRecords.length = 0;
    const app = newTestApp();
    const stack = new cdk.Stack(app, "TestStack", {
        env: { account: "111111111111", region: "us-east-1" },
    });
    const table = new dynamodb.Table(stack, "S3AssetBucketsStorageTable", {
        partitionKey: { name: "bucketId", type: dynamodb.AttributeType.STRING },
        sortKey: { name: "bucketName:baseAssetsPrefix", type: dynamodb.AttributeType.STRING },
    });
    const buckets = new Map<string, s3.IBucket>();
    registrations.forEach(([arn, prefix]) => {
        let bucket = buckets.get(arn);
        if (!bucket) {
            bucket = s3.Bucket.fromBucketArn(stack, `Bucket${buckets.size}`, arn);
            buckets.set(arn, bucket);
        }
        addS3AssetBucket(bucket, prefix, "default");
    });
    createPopulateS3AssetBucketsTableCustomResource(
        stack,
        "PopulateS3AssetBucketsTable",
        table,
        undefined,
        undefined,
        testPopulatorRuntime(stack)
    );
    return Template.fromStack(stack);
};

interface StatementJson {
    Action: string | string[];
    Effect: string;
    Resource: unknown;
    Condition?: Record<string, Record<string, unknown>>;
}

const listStatements = (template: Template): StatementJson[] =>
    Object.values(template.findResources("AWS::IAM::Policy"))
        .flatMap((policy) => policy.Properties.PolicyDocument.Statement as StatementJson[])
        .filter((statement) =>
            JSON.stringify(statement.Action ?? "").includes("s3:ListBucketVersions")
        );

describe("the s3:ListBucketVersions statement", () => {
    test("is limited to the registered bucket ARNs with an s3:prefix condition per bucket", () => {
        const statements = listStatements(
            buildStack([
                ["arn:aws:s3:::team-bucket", "team1/"],
                ["arn:aws:s3:::team-bucket", "/team2"],
                ["arn:aws:s3:::other-bucket", "data/"],
            ])
        );
        expect(statements).toEqual([
            {
                Action: "s3:ListBucketVersions",
                Effect: "Allow",
                Resource: "arn:aws:s3:::team-bucket",
                Condition: { StringEquals: { "s3:prefix": ["team1/", "team2/"] } },
            },
            {
                Action: "s3:ListBucketVersions",
                Effect: "Allow",
                Resource: "arn:aws:s3:::other-bucket",
                Condition: { StringEquals: { "s3:prefix": ["data/"] } },
            },
        ]);
    });

    test("has no condition for a bucket registered at its root, which lists the whole bucket", () => {
        const statements = listStatements(
            buildStack([
                ["arn:aws:s3:::vams-created", "/"],
                ["arn:aws:s3:::vams-created", "extra/"],
                ["arn:aws:s3:::other-bucket", "data/"],
            ])
        );
        expect(statements).toEqual([
            {
                Action: "s3:ListBucketVersions",
                Effect: "Allow",
                Resource: "arn:aws:s3:::vams-created",
            },
            {
                Action: "s3:ListBucketVersions",
                Effect: "Allow",
                Resource: "arn:aws:s3:::other-bucket",
                Condition: { StringEquals: { "s3:prefix": ["data/"] } },
            },
        ]);
    });
});
