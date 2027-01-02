# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A moto-backed favorites table, usage metrics table and asset table for the favorites suites.

moto evaluates the real condition expressions of `TransactWriteItems`, so the add and remove
transactions of `common/favorites.py` run against a faithful table: a failed condition cancels the whole
transaction and names the item that failed.
"""

import os

import boto3
from moto import mock_aws

from backend.tests import usageMetricsHarness

REGION = "us-east-1"

for _name, _value in (
    ("USER_FAVORITES_STORAGE_TABLE_NAME", "favorites-table"),
    ("USAGE_METRICS_STORAGE_TABLE_NAME", "usageMetricsStorageTable"),
    ("ASSET_STORAGE_TABLE_NAME", "test-asset-table"),
    ("AWS_DEFAULT_REGION", REGION),
    ("AWS_ACCESS_KEY_ID", "testing"),
    ("AWS_SECRET_ACCESS_KEY", "testing"),
):
    os.environ.setdefault(_name, _value)

# The names other suites may have set first are the ones the modules resolve.
FAVORITES_TABLE = os.environ["USER_FAVORITES_STORAGE_TABLE_NAME"]
METRICS_TABLE = os.environ["USAGE_METRICS_STORAGE_TABLE_NAME"]
ASSET_TABLE = os.environ["ASSET_STORAGE_TABLE_NAME"]


def create_tables():
    """Create the three tables in the active moto context and return the dynamodb resource."""
    resource = boto3.resource("dynamodb", region_name=REGION)
    resource.create_table(
        TableName=FAVORITES_TABLE,
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "fav", "KeyType": "RANGE"}],
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"}, {"AttributeName": "fav", "AttributeType": "S"},
            {"AttributeName": "scopeKey", "AttributeType": "S"}, {"AttributeName": "entityUser", "AttributeType": "S"}],
        GlobalSecondaryIndexes=[{
            "IndexName": "FavoritesByEntityIndex",
            "KeySchema": [{"AttributeName": "scopeKey", "KeyType": "HASH"},
                          {"AttributeName": "entityUser", "KeyType": "RANGE"}],
            "Projection": {"ProjectionType": "KEYS_ONLY"}}],
        BillingMode="PAY_PER_REQUEST")
    resource.create_table(
        TableName=METRICS_TABLE,
        KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
        AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}, {"AttributeName": "sk", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST")
    resource.create_table(
        TableName=ASSET_TABLE,
        KeySchema=[{"AttributeName": "databaseId", "KeyType": "HASH"}, {"AttributeName": "assetId", "KeyType": "RANGE"}],
        AttributeDefinitions=[{"AttributeName": "databaseId", "AttributeType": "S"},
                              {"AttributeName": "assetId", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST")
    return resource


def reset_module_clients(*modules):
    """Drop the clients and names a module cached, so it builds them inside the active moto context."""
    for module in modules:
        for attribute in ("_client", "_resource", "_dynamodb"):
            if hasattr(module, attribute):
                setattr(module, attribute, None)
        if hasattr(module, "_names"):
            module._names.clear()
        if hasattr(module, "_table_name"):
            module._table_name = None


def load():
    modules = usageMetricsHarness.load()
    return modules["common.favorites"], modules["common.favoritesCleanup"], modules["common.usageMetrics"]


__all__ = ["mock_aws", "create_tables", "reset_module_clients", "load", "FAVORITES_TABLE", "METRICS_TABLE",
           "ASSET_TABLE"]
