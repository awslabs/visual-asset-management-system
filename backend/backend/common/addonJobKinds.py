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
  ``handlers/addon/assetDataCatalog/dataCatalogQueryJobKind.py``).
"""

from typing import Tuple

from handlers.addon.assetDataCatalog.dataCatalogJobKinds import ASSET_DATA_CATALOG_JOB_KINDS
from handlers.addon.assetDataCatalog.dataCatalogQueryJobKind import ASSET_DATA_CATALOG_QUERY_JOB_KIND

ADDON_JOB_KINDS: Tuple = (*ASSET_DATA_CATALOG_JOB_KINDS, ASSET_DATA_CATALOG_QUERY_JOB_KIND)
