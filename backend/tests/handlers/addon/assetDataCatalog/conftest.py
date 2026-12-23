# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

import importlib.util
import os
import sys
import types

# The modules the add-on tests import bind common.constants at import, during collection, and the
# permission-template guardrail imports handlers.authz, which needs the real object-type mapping. The
# repo-wide tests/conftest.py installs a bare mock, so the real module (pure data) is pinned here first,
# as the auth conftest does.
_BACKEND_PKG_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "..", "backend"))


def _install_real_constants():
    common_pkg = sys.modules.get("common")
    if not isinstance(common_pkg, types.ModuleType) or not hasattr(common_pkg, "__path__"):
        common_pkg = types.ModuleType("common")
        common_pkg.__path__ = [os.path.join(_BACKEND_PKG_DIR, "common")]
        sys.modules["common"] = common_pkg
    spec = importlib.util.spec_from_file_location(
        "common.constants", os.path.join(_BACKEND_PKG_DIR, "common", "constants.py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules["common.constants"] = module
    spec.loader.exec_module(module)


_install_real_constants()

# Environment the auth handlers read at import time.
os.environ.setdefault("USER_STORAGE_TABLE_NAME", "test-user-table")
os.environ.setdefault("COGNITO_AUTH_ENABLED", "true")
os.environ.setdefault("AUTH_MODE", "cognito")
os.environ.setdefault("API_FRONTED", "none")
os.environ.setdefault("USER_POOL_ID", "test-pool-id")
os.environ.setdefault("APP_CLIENT_ID", "test-client-id")
os.environ.setdefault("COGNITO_BASE_URL", "https://cognito-idp.us-east-1.amazonaws.com")
os.environ.setdefault("JWT_ISSUER_URL", "https://test.issuer.com")
os.environ.setdefault("JWT_AUDIENCE", "test-audience")
os.environ.setdefault("ALLOWED_IP_RANGES", "[]")
os.environ.setdefault("IGNORED_PATHS", "[]")
os.environ.setdefault("API_KEY_STORAGE_TABLE_NAME", "test-apikey-table")
os.environ.setdefault("USER_ROLES_STORAGE_TABLE_NAME", "test-userroles-table")

# boto3 region, needed before any module that builds a module-level dynamodb/s3 resource is imported.
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_REGION", "us-east-1")

# Table names the dataset catalog handlers read through ResourceKeys.
os.environ.setdefault("ASSET_DATA_CATALOG_STATE_STORAGE_TABLE_NAME", "test-dataset-catalog-state-table")
os.environ.setdefault("ASSET_DATA_CATALOG_QUERY_STORAGE_TABLE_NAME", "test-dataset-query-table")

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
