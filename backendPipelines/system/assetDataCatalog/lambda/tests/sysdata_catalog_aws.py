#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""moto-backed DynamoDB tables and S3 buckets in the key shapes the catalog pipeline reads and writes."""

import boto3

CATALOGED_ASSETS_BY_DATABASE_INDEX = "CatalogedAssetsByDatabaseGSI"
ASSET_LOCATION_INDEX = "AssetLocationGSI"


def aws_environment(monkeypatch):
    for name, value in (("AWS_DEFAULT_REGION", "us-east-1"), ("AWS_REGION", "us-east-1"),
                        ("AWS_ACCESS_KEY_ID", "testing"), ("AWS_SECRET_ACCESS_KEY", "testing"),
                        ("AWS_SESSION_TOKEN", "testing")):
        monkeypatch.setenv(name, value)


def create_state_table(name="state-table"):
    client = boto3.client("dynamodb", region_name="us-east-1")
    client.create_table(
        TableName=name, BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "databaseId:assetId", "AttributeType": "S"},
                              {"AttributeName": "recordKey", "AttributeType": "S"},
                              {"AttributeName": "catalogedDatabaseId", "AttributeType": "S"},
                              {"AttributeName": "assetId", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "databaseId:assetId", "KeyType": "HASH"},
                   {"AttributeName": "recordKey", "KeyType": "RANGE"}],
        GlobalSecondaryIndexes=[{
            "IndexName": CATALOGED_ASSETS_BY_DATABASE_INDEX,
            "KeySchema": [{"AttributeName": "catalogedDatabaseId", "KeyType": "HASH"},
                          {"AttributeName": "assetId", "KeyType": "RANGE"}],
            "Projection": {"ProjectionType": "ALL"}}])
    return boto3.resource("dynamodb", region_name="us-east-1").Table(name)


def create_asset_table(name="asset-table"):
    client = boto3.client("dynamodb", region_name="us-east-1")
    client.create_table(
        TableName=name, BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "databaseId", "AttributeType": "S"},
                              {"AttributeName": "assetId", "AttributeType": "S"},
                              {"AttributeName": "locationBucket", "AttributeType": "S"},
                              {"AttributeName": "locationKey", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "databaseId", "KeyType": "HASH"},
                   {"AttributeName": "assetId", "KeyType": "RANGE"}],
        GlobalSecondaryIndexes=[{
            "IndexName": ASSET_LOCATION_INDEX,
            "KeySchema": [{"AttributeName": "locationBucket", "KeyType": "HASH"},
                          {"AttributeName": "locationKey", "KeyType": "RANGE"}],
            "Projection": {"ProjectionType": "KEYS_ONLY"}}])
    return boto3.resource("dynamodb", region_name="us-east-1").Table(name)


def create_buckets_table(name="buckets-table"):
    client = boto3.client("dynamodb", region_name="us-east-1")
    client.create_table(
        TableName=name, BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "bucketId", "AttributeType": "S"},
                              {"AttributeName": "bucketName:baseAssetsPrefix", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "bucketId", "KeyType": "HASH"},
                   {"AttributeName": "bucketName:baseAssetsPrefix", "KeyType": "RANGE"}])
    return boto3.resource("dynamodb", region_name="us-east-1").Table(name)


def create_versioned_bucket(name):
    client = boto3.client("s3", region_name="us-east-1")
    client.create_bucket(Bucket=name)
    client.put_bucket_versioning(Bucket=name, VersioningConfiguration={"Status": "Enabled"})
    return client
