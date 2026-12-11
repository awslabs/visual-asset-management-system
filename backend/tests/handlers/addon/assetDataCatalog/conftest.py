# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

import os

# boto3 region, needed before any module that builds a module-level dynamodb/s3 resource is imported.
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_REGION", "us-east-1")

# Table names the dataset catalog handlers read through ResourceKeys.
os.environ.setdefault("DATASET_CATALOG_STATE_STORAGE_TABLE_NAME", "test-dataset-catalog-state-table")
os.environ.setdefault("DATASET_QUERY_STORAGE_TABLE_NAME", "test-dataset-query-table")

# Environment the five add-on functions carry (infra: assetDataCatalogFunctions.ts).
os.environ.setdefault("ASSET_DATA_CATALOG_GLUE_DATABASE", "test_asset_data_catalog")
os.environ.setdefault("ASSET_DATA_CATALOG_WORKGROUP", "test-asset-data-catalog")
os.environ.setdefault("ASSET_DATA_CATALOG_LAUNCHER_QUEUE_URL", "https://sqs.us-east-1.amazonaws.com/123456789012/test-launcher")
os.environ.setdefault("ASSET_DATA_CATALOG_ASSET_SYNC_QUEUE_URL", "https://sqs.us-east-1.amazonaws.com/123456789012/test-asset-sync")
# Two different values, so a handler that reads the wrong name invokes the wrong function in its test.
os.environ.setdefault("EXECUTION_ABORT_FUNCTION_NAME", "test-execution-abort")
os.environ.setdefault("EXECUTION_DETAILS_FUNCTION_NAME", "test-execution-details")
# The configuration values (infra: dataCatalogConfigEnvironment).
os.environ.setdefault("DATA_CATALOG_LAUNCHER_MAX_CONCURRENCY", "5")
os.environ.setdefault("DATA_CATALOG_CATALOG_DISTRIBUTED_MAP_MAX_CONCURRENCY", "10")
os.environ.setdefault("DATA_CATALOG_CATALOG_MAX_LAMBDA_EXTRACT_FILE_SIZE_MB", "2048")
os.environ.setdefault("DATA_CATALOG_CATALOG_USE_FARGATE_EXTRACTOR", "false")
os.environ.setdefault("DATA_CATALOG_CATALOG_RECONCILE_SWEEP_INTERVAL_HOURS", "24")
os.environ.setdefault("DATA_CATALOG_QUERY_BYTES_SCANNED_CUTOFF_PER_QUERY", "10737418240")
os.environ.setdefault("DATA_CATALOG_QUERY_MAX_CONCURRENT_QUERIES", "5")
os.environ.setdefault("DATA_CATALOG_QUERY_MAX_CONCURRENT_QUERIES_PER_USER", "2")
os.environ.setdefault("DATA_CATALOG_QUERY_MAX_QUERY_RUNTIME_SECONDS", "600")
os.environ.setdefault("DATA_CATALOG_QUERY_RESULT_REUSE_MAX_AGE_MINUTES", "0")
os.environ.setdefault("DATA_CATALOG_QUERY_RESULTS_RETENTION_DAYS", "7")
os.environ.setdefault("DATA_CATALOG_QUERY_MAX_ASSETS_PER_DATABASE_QUERY", "5000")
os.environ.setdefault("DATA_CATALOG_QUERY_MAX_BYTES_SCANNED_PER_USER_PER_HOUR", "107374182400")
