# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""
API routes served by the optional add-ons (``infra/lib/nestedStacks/addon/``).

Spliced into ``ALL_API_ROUTES`` by ``common/apiRoutes.py``, which also re-exports every name here.
An add-on route is declared whether or not its add-on is deployed; the CDK stack that registers it
with API Gateway is the one gated on ``app.addons.*``. Each route names, in ``addon_feature``, the
switch it is deployed under (``common/addonFeatures.py``): its add-on's, or that of the optional
add-on feature that registers it. ``get_public_api_routes()`` leaves a route out when the
deployment did not enable that switch, so ``GET /auth/routes/api`` does not list it and
``GET /auth/routes/api/allowed`` does not evaluate it. Each add-on keeps its routes in its own
section below, and ``ADDON_ROUTES`` lists every one of them.
"""

from typing import Tuple

from common.addonFeatures import ADDON_FEATURE_ASSET_DATA_CATALOG as _ASSET_DATA_CATALOG
from common.addonFeatures import ADDON_FEATURE_ASSET_DATA_CATALOG_ROS2_JOBS as _ASSET_DATA_CATALOG_ROS2_JOBS
from common.addonFeatures import ADDON_FEATURE_EDH_AMI_RECIPES as _EDH_AMI_RECIPES
from common.addonFeatures import ADDON_FEATURE_EDH_CONTAINERS as _EDH_CONTAINERS
from common.addonFeatures import ADDON_FEATURE_EDH_WORKSTATIONS as _EDH
from common.addonFeatures import ADDON_FEATURE_MIRIS as _MIRIS
from common.addonFeatures import ADDON_FEATURE_PHYSNA as _PHYSNA
from common.apiRouteTypes import DELETE, GET, POST, PUT, ApiRoute

# ---------------------------------------------------------------------------
# Physna
# ---------------------------------------------------------------------------
API_ADDON_PHYSNA_VIEWER = ApiRoute("/addon/physna/viewer", (GET,), "addons", addon_feature=_PHYSNA)

# ---------------------------------------------------------------------------
# EDH Workstations
# ---------------------------------------------------------------------------
API_EDH_WORKSTATIONS = ApiRoute("/addon/edh/workstations", (GET, POST), "addons", addon_feature=_EDH)
API_EDH_WORKSTATION = ApiRoute(
    "/addon/edh/workstations/{sessionId}", (GET, DELETE), "addons", addon_feature=_EDH)
API_EDH_WORKSTATION_STOP = ApiRoute(
    "/addon/edh/workstations/{sessionId}/stop", (POST,), "addons", addon_feature=_EDH)
API_EDH_WORKSTATION_START = ApiRoute(
    "/addon/edh/workstations/{sessionId}/start", (POST,), "addons", addon_feature=_EDH)
API_EDH_WORKSTATION_RENEW = ApiRoute(
    "/addon/edh/workstations/{sessionId}/renew", (POST,), "addons", addon_feature=_EDH)
API_EDH_WORKSTATION_CONNECT = ApiRoute(
    "/addon/edh/workstations/{sessionId}/connect", (GET,), "addons", addon_feature=_EDH)
API_EDH_WORKSTATION_OS_SIGN_IN = ApiRoute(
    "/addon/edh/workstations/{sessionId}/os-sign-in", (GET,), "addons", addon_feature=_EDH)
API_EDH_CATALOG_IMAGES = ApiRoute("/addon/edh/catalog/images", (GET,), "addons", addon_feature=_EDH)
API_EDH_CATALOG_INSTANCE_TYPES = ApiRoute(
    "/addon/edh/catalog/instance-types", (GET,), "addons", addon_feature=_EDH)
API_EDH_CATALOG_LEASE = ApiRoute("/addon/edh/catalog/lease", (GET,), "addons", addon_feature=_EDH)
# The registered capacity reservations the caller may launch into, with their live EC2 view.
API_EDH_CATALOG_CAPACITY_RESERVATIONS = ApiRoute(
    "/addon/edh/catalog/capacity-reservations", (GET,), "addons", addon_feature=_EDH)

# Admin routes: image catalog administration, cluster-wide instance views and lifecycle, capacity
# and health. The DELETE templates carry the kind segment before the id so they sit one segment
# deeper than the register literals and cannot capture them.
API_EDH_ADMIN_IMAGES = ApiRoute("/addon/edh/admin/images", (GET,), "addons", addon_feature=_EDH)
API_EDH_ADMIN_IMAGES_VDI = ApiRoute("/addon/edh/admin/images/vdi", (POST,), "addons", addon_feature=_EDH)
API_EDH_ADMIN_IMAGES_SIMULATION = ApiRoute(
    "/addon/edh/admin/images/simulation", (POST,), "addons", addon_feature=_EDH)
API_EDH_ADMIN_IMAGE_VDI = ApiRoute(
    "/addon/edh/admin/images/vdi/{imageId}", (DELETE,), "addons", addon_feature=_EDH)
API_EDH_ADMIN_IMAGE_SIMULATION = ApiRoute(
    "/addon/edh/admin/images/simulation/{imageId}", (DELETE,), "addons", addon_feature=_EDH)
API_EDH_ADMIN_INSTANCES = ApiRoute("/addon/edh/admin/instances", (GET,), "addons", addon_feature=_EDH)
API_EDH_ADMIN_INSTANCES_STALE = ApiRoute(
    "/addon/edh/admin/instances/stale", (GET,), "addons", addon_feature=_EDH)
API_EDH_ADMIN_INSTANCE_STOP = ApiRoute(
    "/addon/edh/admin/instances/{sessionId}/stop", (POST,), "addons", addon_feature=_EDH)
API_EDH_ADMIN_INSTANCE_DEACTIVATE = ApiRoute(
    "/addon/edh/admin/instances/{sessionId}/deactivate", (POST,), "addons", addon_feature=_EDH)
API_EDH_ADMIN_CAPACITY = ApiRoute("/addon/edh/admin/capacity", (GET,), "addons", addon_feature=_EDH)
API_EDH_ADMIN_HEALTH = ApiRoute("/addon/edh/admin/health", (GET,), "addons", addon_feature=_EDH)
API_EDH_ADMIN_SETTINGS = ApiRoute("/addon/edh/admin/settings", (GET, PUT), "addons", addon_feature=_EDH)
# The capacity-reservation registry: list and register, then update or unregister one.
API_EDH_ADMIN_CAPACITY_RESERVATIONS = ApiRoute(
    "/addon/edh/admin/capacity-reservations", (GET, POST), "addons", addon_feature=_EDH)
API_EDH_ADMIN_CAPACITY_RESERVATION = ApiRoute(
    "/addon/edh/admin/capacity-reservations/{capacityReservationId}", (PUT, DELETE), "addons",
    addon_feature=_EDH)
# AMI recipe routes: recipes, their builds, and one build's registration retry or retirement.
API_EDH_ADMIN_AMI_RECIPES = ApiRoute(
    "/addon/edh/admin/ami-recipes", (GET, POST), "addons", addon_feature=_EDH_AMI_RECIPES)
API_EDH_ADMIN_AMI_RECIPE = ApiRoute(
    "/addon/edh/admin/ami-recipes/{recipeId}", (GET, PUT, DELETE), "addons", addon_feature=_EDH_AMI_RECIPES)
API_EDH_ADMIN_AMI_RECIPE_BUILDS = ApiRoute(
    "/addon/edh/admin/ami-recipes/{recipeId}/builds", (GET, POST), "addons", addon_feature=_EDH_AMI_RECIPES)
API_EDH_ADMIN_AMI_RECIPE_BUILD = ApiRoute(
    "/addon/edh/admin/ami-recipes/{recipeId}/builds/{version}", (DELETE,), "addons",
    addon_feature=_EDH_AMI_RECIPES)
API_EDH_ADMIN_AMI_RECIPE_BUILD_REGISTER = ApiRoute(
    "/addon/edh/admin/ami-recipes/{recipeId}/builds/{version}/register", (POST,), "addons",
    addon_feature=_EDH_AMI_RECIPES)
# Container routes: the Batch/EKS catalog, the caller's jobs, and one job by id.
API_EDH_CONTAINERS_CATALOG = ApiRoute(
    "/addon/edh/containers/catalog", (GET,), "addons", addon_feature=_EDH_CONTAINERS)
API_EDH_CONTAINERS_JOBS = ApiRoute(
    "/addon/edh/containers/jobs", (GET, POST), "addons", addon_feature=_EDH_CONTAINERS)
API_EDH_CONTAINERS_JOB = ApiRoute(
    "/addon/edh/containers/jobs/{jobId}", (DELETE,), "addons", addon_feature=_EDH_CONTAINERS)

EDH_ROUTES: Tuple[ApiRoute, ...] = (
    API_EDH_WORKSTATIONS,
    API_EDH_WORKSTATION,
    API_EDH_WORKSTATION_STOP,
    API_EDH_WORKSTATION_START,
    API_EDH_WORKSTATION_RENEW,
    API_EDH_WORKSTATION_CONNECT,
    API_EDH_WORKSTATION_OS_SIGN_IN,
    API_EDH_CATALOG_IMAGES,
    API_EDH_CATALOG_INSTANCE_TYPES,
    API_EDH_CATALOG_LEASE,
    API_EDH_CATALOG_CAPACITY_RESERVATIONS,
    API_EDH_ADMIN_IMAGES,
    API_EDH_ADMIN_IMAGES_VDI,
    API_EDH_ADMIN_IMAGES_SIMULATION,
    API_EDH_ADMIN_IMAGE_VDI,
    API_EDH_ADMIN_IMAGE_SIMULATION,
    API_EDH_ADMIN_INSTANCES,
    API_EDH_ADMIN_INSTANCES_STALE,
    API_EDH_ADMIN_INSTANCE_STOP,
    API_EDH_ADMIN_INSTANCE_DEACTIVATE,
    API_EDH_ADMIN_CAPACITY,
    API_EDH_ADMIN_HEALTH,
    API_EDH_ADMIN_SETTINGS,
    API_EDH_ADMIN_CAPACITY_RESERVATIONS,
    API_EDH_ADMIN_CAPACITY_RESERVATION,
    API_EDH_ADMIN_AMI_RECIPES,
    API_EDH_ADMIN_AMI_RECIPE,
    API_EDH_ADMIN_AMI_RECIPE_BUILDS,
    API_EDH_ADMIN_AMI_RECIPE_BUILD,
    API_EDH_ADMIN_AMI_RECIPE_BUILD_REGISTER,
    API_EDH_CONTAINERS_CATALOG,
    API_EDH_CONTAINERS_JOBS,
    API_EDH_CONTAINERS_JOB,
)

# ---------------------------------------------------------------------------
# Miris Spatial Streaming
# ---------------------------------------------------------------------------
API_ADDON_MIRIS_ASSET_STATUS = ApiRoute("/addon/miris/asset-status", (GET,), "addons", addon_feature=_MIRIS)
API_ADDON_MIRIS_VIEWER_KEY = ApiRoute("/addon/miris/viewer-key", (POST,), "addons", addon_feature=_MIRIS)

MIRIS_ROUTES: Tuple[ApiRoute, ...] = (
    API_ADDON_MIRIS_ASSET_STATUS,
    API_ADDON_MIRIS_VIEWER_KEY,
)

# ---------------------------------------------------------------------------
# Asset Data Catalog
# ---------------------------------------------------------------------------
API_ADDON_DATA_CATALOG_ASSET_STATUS = ApiRoute(
    "/addon/data-catalog/database/{databaseId}/assets/{assetId}/status", (GET,), "addons",
    addon_feature=_ASSET_DATA_CATALOG)
API_ADDON_DATA_CATALOG_ASSET_SCHEMA = ApiRoute(
    "/addon/data-catalog/database/{databaseId}/assets/{assetId}/schema", (GET,), "addons",
    addon_feature=_ASSET_DATA_CATALOG)
API_ADDON_DATA_CATALOG_ASSET_REPROCESS = ApiRoute(
    "/addon/data-catalog/database/{databaseId}/assets/{assetId}/reprocess", (POST,), "addons",
    addon_feature=_ASSET_DATA_CATALOG)
API_ADDON_DATA_CATALOG_DATABASE_SCHEMA = ApiRoute(
    "/addon/data-catalog/database/{databaseId}/schema", (GET,), "addons", addon_feature=_ASSET_DATA_CATALOG)
# A catalog query is a core job (kind addon.assetDataCatalog.query, common/addonJobKinds.py): the query id is the job id,
# it is read and cancelled with GET /jobs/{jobId} and POST /jobs/{jobId}/cancel, and its results and file resolution stay
# here. It starts on the two routes below, which the core jobs service serves as the kind's create routes
# (common/jobs/createRoutes.py): the body is the query, the path the scope. They exist so that the query literals
# arrive under /addon/data-catalog/database, the only path the add-on exempts from the web ACL's SQL injection body
# rules (infra assetDataCatalogWafExclusions.ts), instead of every job create on POST /jobs.
API_ADDON_DATA_CATALOG_ASSET_QUERIES = ApiRoute(
    "/addon/data-catalog/database/{databaseId}/assets/{assetId}/queries", (POST,), "addons",
    addon_feature=_ASSET_DATA_CATALOG)
API_ADDON_DATA_CATALOG_DATABASE_QUERIES = ApiRoute(
    "/addon/data-catalog/database/{databaseId}/queries", (POST,), "addons", addon_feature=_ASSET_DATA_CATALOG)
API_ADDON_DATA_CATALOG_QUERY_RESULTS = ApiRoute(
    "/addon/data-catalog/queries/{queryId}/results", (GET,), "addons", addon_feature=_ASSET_DATA_CATALOG)
API_ADDON_DATA_CATALOG_QUERY_RESOLVE = ApiRoute(
    "/addon/data-catalog/queries/{queryId}/resolve", (POST,), "addons", addon_feature=_ASSET_DATA_CATALOG)

# The ROS 2 job actions that exist only for this add-on: a job's outputs page and its promotion into the asset.
# Start, list, read and cancel are the core Jobs routes (/jobs, kinds addon.assetDataCatalog.ros2.*, registered in
# common/addonJobKinds.py). Deployed (and listed) only while a ROS 2 compute sub-switch is on.
API_ADDON_DATA_CATALOG_JOB_OUTPUTS = ApiRoute(
    "/addon/data-catalog/database/{databaseId}/assets/{assetId}/jobs/{jobId}/outputs", (GET,), "addons",
    addon_feature=_ASSET_DATA_CATALOG_ROS2_JOBS)
API_ADDON_DATA_CATALOG_JOB_PROMOTE = ApiRoute(
    "/addon/data-catalog/database/{databaseId}/assets/{assetId}/jobs/{jobId}/promote", (POST,), "addons",
    addon_feature=_ASSET_DATA_CATALOG_ROS2_JOBS)

ADDON_ASSET_DATA_CATALOG_ROS2_ROUTES: Tuple[ApiRoute, ...] = (
    API_ADDON_DATA_CATALOG_JOB_OUTPUTS,
    API_ADDON_DATA_CATALOG_JOB_PROMOTE,
)

ADDON_ASSET_DATA_CATALOG_ROUTES: Tuple[ApiRoute, ...] = (
    API_ADDON_DATA_CATALOG_ASSET_STATUS,
    API_ADDON_DATA_CATALOG_ASSET_SCHEMA,
    API_ADDON_DATA_CATALOG_ASSET_REPROCESS,
    API_ADDON_DATA_CATALOG_ASSET_QUERIES,
    API_ADDON_DATA_CATALOG_DATABASE_SCHEMA,
    API_ADDON_DATA_CATALOG_DATABASE_QUERIES,
    API_ADDON_DATA_CATALOG_QUERY_RESULTS,
    API_ADDON_DATA_CATALOG_QUERY_RESOLVE,
)

# ---------------------------------------------------------------------------
# Every add-on route
# ---------------------------------------------------------------------------
ADDON_ROUTES: Tuple[ApiRoute, ...] = (
    API_ADDON_PHYSNA_VIEWER, *EDH_ROUTES, *MIRIS_ROUTES, *ADDON_ASSET_DATA_CATALOG_ROUTES,
    *ADDON_ASSET_DATA_CATALOG_ROS2_ROUTES)
