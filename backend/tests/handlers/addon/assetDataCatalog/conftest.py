# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

import os

# boto3 region, needed before any module that builds a module-level dynamodb/s3 resource is imported.
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_REGION", "us-east-1")

# Table names the dataset catalog handlers read through ResourceKeys.
os.environ.setdefault("ASSET_DATA_CATALOG_STATE_STORAGE_TABLE_NAME", "test-dataset-catalog-state-table")
os.environ.setdefault("ASSET_DATA_CATALOG_QUERY_STORAGE_TABLE_NAME", "test-dataset-query-table")
