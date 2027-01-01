# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""
The job kinds of the optional add-ons, registered with the core Jobs framework (``common/jobs``).

Each entry is a ``JobKind`` (``common/jobs/kinds.py``) whose id starts with ``addon.`` and whose
``feature`` names the add-on switch it is offered under (``common/addonFeatures.py``). The registry
leaves a kind out while its switch is off, so its jobs are hidden and no job of the kind can be
created.

* Asset Data Catalog: the three ROS 2 job kinds (``addon.assetDataCatalog.ros2.camera``, ``.pointCloud``,
  ``.conversion``), one per compute sub-switch (``handlers/addon/assetDataCatalog/dataCatalogJobKinds.py``), and the
  catalog query (``addon.assetDataCatalog.query``, asset or database scope, under the add-on's own switch;
  ``handlers/addon/assetDataCatalog/dataCatalogQueryJobKind.py``), which starts on its own create routes
  (``ADDON_JOB_CREATE_ROUTES``).
"""

from typing import Tuple

from common.jobs.createRoutes import JobCreateRoute
from handlers.addon.assetDataCatalog.dataCatalogJobKinds import ASSET_DATA_CATALOG_JOB_KINDS
from handlers.addon.assetDataCatalog.dataCatalogQueryJobKind import (
    ASSET_DATA_CATALOG_QUERY_JOB_KIND, asset_query_params, database_query_params,
)

ADDON_JOB_KINDS: Tuple = (*ASSET_DATA_CATALOG_JOB_KINDS, ASSET_DATA_CATALOG_QUERY_JOB_KIND)


def _query_create_routes() -> Tuple[JobCreateRoute, ...]:
    # Imported here: the route module imports only route constants, and this keeps the lane's import order plain.
    from common.addonApiRoutes import API_ADDON_DATA_CATALOG_ASSET_QUERIES, API_ADDON_DATA_CATALOG_DATABASE_QUERIES

    return (
        JobCreateRoute(API_ADDON_DATA_CATALOG_ASSET_QUERIES, ASSET_DATA_CATALOG_QUERY_JOB_KIND.id, asset_query_params),
        JobCreateRoute(API_ADDON_DATA_CATALOG_DATABASE_QUERIES, ASSET_DATA_CATALOG_QUERY_JOB_KIND.id,
                       database_query_params),
    )


# The kinds' own create routes, served by the core jobs service like POST /jobs (common/jobs/createRoutes.py).
ADDON_JOB_CREATE_ROUTES: Tuple[JobCreateRoute, ...] = _query_create_routes()
