# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""
Resource-name keys for the resources the optional add-ons create (``infra/lib/nestedStacks/addon/``).

Each attribute of ``AddonResourceKeys`` is a ``ResourceParamKey`` whose key suffix matches an entry in
``infra/common/addonResourceParamKeys.ts``; the add-on CDK stack publishes the value under the
deployment's resource-name prefix with ``publishAddonResourceName``, and an add-on handler resolves it
with ``get_resource_name`` like any core key. ``infra/test/storage/resourceNamesMirror.test.ts`` keeps
the two files in step. Upstream-owned.

Key suffixes under ``addon/`` are recommended so a later core key does not collide with one declared
here; an exact duplicate of a core or custom key fails at synth.
"""

from common.resourceNames import ResourceParamKey


class AddonResourceKeys:
    # EDH Workstations: the workstation session records and the AMI recipe records
    EDH_SESSION_STORAGE_TABLE = ResourceParamKey("addon/dynamoTables/edhSessionStorage", ("EDH_SESSION_STORAGE_TABLE_NAME",))
    EDH_AMI_RECIPE_STORAGE_TABLE = ResourceParamKey("addon/dynamoTables/edhAmiRecipeStorage", ("EDH_AMI_RECIPE_STORAGE_TABLE_NAME",))
    # Miris Spatial Streaming: per-view viewer key records
    MIRIS_VIEWER_KEY_STORAGE_TABLE = ResourceParamKey("addon/dynamoTables/mirisViewerKeyStorage", ("MIRIS_VIEWER_KEY_STORAGE_TABLE_NAME",))
    # Asset Data Catalog: the query results bucket
    ASSET_DATA_CATALOG_QUERY_RESULTS_BUCKET = ResourceParamKey("addon/s3Buckets/assetDataCatalogQueryResults", ("ASSET_DATA_CATALOG_QUERY_RESULTS_BUCKET_NAME",))
    # Asset Data Catalog: the per-asset catalog state table and the query records table
    ASSET_DATA_CATALOG_STATE_STORAGE_TABLE = ResourceParamKey("addon/dynamoTables/assetDataCatalogStateStorage", ("ASSET_DATA_CATALOG_STATE_STORAGE_TABLE_NAME",))
    ASSET_DATA_CATALOG_QUERY_STORAGE_TABLE = ResourceParamKey("addon/dynamoTables/assetDataCatalogQueryStorage", ("ASSET_DATA_CATALOG_QUERY_STORAGE_TABLE_NAME",))
