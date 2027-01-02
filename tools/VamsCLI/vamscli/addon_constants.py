"""Constants for the optional add-ons, kept beside ``constants.py`` the same way the core ones are.

Endpoint paths (``API_*``), feature-switch names (``FEATURE_*``) and the messages an add-on's
commands and MCP tools share. The feature switches mirror those ``infra/common/addonAppFeatures.ts``
(``ADDON_APP_FEATURES``) declares, which a deployment publishes through ``/secure-config`` when the
add-on is deployed. ``constants.py`` re-exports every name here, so ``from vamscli.constants import
FEATURE_PHYSNA_ADDON`` keeps working; ``tests/test_constants_contract.py`` checks the switches
against ``addonAppFeatures.ts`` in both directions and every endpoint path against the backend route
registry. Upstream-owned.

This module imports nothing from ``vamscli``, so ``constants.py`` can import it without an import
cycle.
"""

# Physna
FEATURE_PHYSNA_ADDON = "PHYSNA_ADDON"

# EDH Workstations
# Endpoint paths, one constant per ApiRoute in the backend's EDH_ROUTES group; tests/test_constants_contract.py
# compares each string, path-parameter names included, against that registry.
API_EDH_WORKSTATIONS = "/addon/edh/workstations"
API_EDH_WORKSTATION = "/addon/edh/workstations/{sessionId}"
API_EDH_WORKSTATION_STOP = "/addon/edh/workstations/{sessionId}/stop"
API_EDH_WORKSTATION_START = "/addon/edh/workstations/{sessionId}/start"
API_EDH_WORKSTATION_CONNECT = "/addon/edh/workstations/{sessionId}/connect"
API_EDH_WORKSTATION_OS_SIGN_IN = "/addon/edh/workstations/{sessionId}/os-sign-in"
API_EDH_WORKSTATION_RENEW = "/addon/edh/workstations/{sessionId}/renew"
API_EDH_CATALOG_IMAGES = "/addon/edh/catalog/images"
API_EDH_CATALOG_INSTANCE_TYPES = "/addon/edh/catalog/instance-types"
API_EDH_CATALOG_LEASE = "/addon/edh/catalog/lease"
API_EDH_CATALOG_CAPACITY_RESERVATIONS = "/addon/edh/catalog/capacity-reservations"
API_EDH_ADMIN_IMAGES = "/addon/edh/admin/images"
API_EDH_ADMIN_IMAGES_VDI = "/addon/edh/admin/images/vdi"
API_EDH_ADMIN_IMAGES_SIMULATION = "/addon/edh/admin/images/simulation"
API_EDH_ADMIN_IMAGE_VDI = "/addon/edh/admin/images/vdi/{imageId}"
API_EDH_ADMIN_IMAGE_SIMULATION = "/addon/edh/admin/images/simulation/{imageId}"
API_EDH_ADMIN_INSTANCES = "/addon/edh/admin/instances"
API_EDH_ADMIN_INSTANCES_STALE = "/addon/edh/admin/instances/stale"
API_EDH_ADMIN_INSTANCE_STOP = "/addon/edh/admin/instances/{sessionId}/stop"
API_EDH_ADMIN_INSTANCE_DEACTIVATE = "/addon/edh/admin/instances/{sessionId}/deactivate"
API_EDH_ADMIN_CAPACITY = "/addon/edh/admin/capacity"
API_EDH_ADMIN_HEALTH = "/addon/edh/admin/health"
API_EDH_ADMIN_SETTINGS = "/addon/edh/admin/settings"
API_EDH_ADMIN_CAPACITY_RESERVATIONS = "/addon/edh/admin/capacity-reservations"
API_EDH_ADMIN_CAPACITY_RESERVATION = "/addon/edh/admin/capacity-reservations/{capacityReservationId}"
API_EDH_ADMIN_AMI_RECIPES = "/addon/edh/admin/ami-recipes"
API_EDH_ADMIN_AMI_RECIPE = "/addon/edh/admin/ami-recipes/{recipeId}"
API_EDH_ADMIN_AMI_RECIPE_BUILDS = "/addon/edh/admin/ami-recipes/{recipeId}/builds"
API_EDH_ADMIN_AMI_RECIPE_BUILD = "/addon/edh/admin/ami-recipes/{recipeId}/builds/{version}"
API_EDH_ADMIN_AMI_RECIPE_BUILD_REGISTER = "/addon/edh/admin/ami-recipes/{recipeId}/builds/{version}/register"
API_EDH_CONTAINERS_CATALOG = "/addon/edh/containers/catalog"
API_EDH_CONTAINERS_JOBS = "/addon/edh/containers/jobs"
API_EDH_CONTAINERS_JOB = "/addon/edh/containers/jobs/{jobId}"

FEATURE_EDH_WORKSTATIONS = "EDH_WORKSTATIONS"
FEATURE_EDH_CONTAINERS = "EDH_CONTAINERS"
FEATURE_EDH_AMI_RECIPES = "EDH_AMI_RECIPES"

# The refusal a feature-gated EDH command or MCP tool answers when its switch is absent from the
# profile's login-time snapshot. Shared so both surfaces say the same thing.
EDH_WORKSTATIONS_DISABLED_MESSAGE = (
    "The EDH Workstations add-on is not enabled for this deployment. If it was enabled after you "
    "logged in, run 'vamscli auth login' again to refresh the feature switches."
)
EDH_CONTAINERS_DISABLED_MESSAGE = (
    "EDH container jobs are not enabled for this deployment. If they were enabled after you logged "
    "in, run 'vamscli auth login' again to refresh the feature switches."
)
EDH_AMI_RECIPES_DISABLED_MESSAGE = (
    "EDH AMI recipes are not enabled for this deployment. If they were enabled after you logged "
    "in, run 'vamscli auth login' again to refresh the feature switches."
)

# The add-on's 429 text when EDH refuses a request for a quota, session count or budget
# (backend/backend/handlers/addon/edh/common/edhClient.py _ERROR_RESPONSES). A business refusal, not
# throttling: resending cannot clear it until something that counts toward the quota ends.
EDH_QUOTA_REACHED_API_MESSAGE = "The EDH quota for this operation has been reached."

# Asset Data Catalog
FEATURE_ASSET_DATA_CATALOG_ADDON = "ASSET_DATA_CATALOG_ADDON"
FEATURE_ASSET_DATA_CATALOG_ROS2_HEALTH_STATS = "ASSET_DATA_CATALOG_ROS2_HEALTH_STATS"
FEATURE_ASSET_DATA_CATALOG_ROS2_CAMERA = "ASSET_DATA_CATALOG_ROS2_CAMERA"
FEATURE_ASSET_DATA_CATALOG_ROS2_POINT_CLOUD = "ASSET_DATA_CATALOG_ROS2_POINT_CLOUD"
FEATURE_ASSET_DATA_CATALOG_ROS2_CONVERSION = "ASSET_DATA_CATALOG_ROS2_CONVERSION"
FEATURE_ASSET_DATA_CATALOG_ROS2_RANGE_READS = "ASSET_DATA_CATALOG_ROS2_RANGE_READS"
FEATURE_ASSET_DATA_CATALOG_ROS2_JOBS = "ASSET_DATA_CATALOG_ROS2_JOBS"

# Endpoint paths, one constant per ApiRoute in the backend's ADDON_ASSET_DATA_CATALOG_ROUTES group;
# tests/test_constants_contract.py compares each string, path-parameter names included, against that registry.
API_ADDON_DATA_CATALOG_ASSET_STATUS = "/addon/data-catalog/database/{databaseId}/assets/{assetId}/status"
API_ADDON_DATA_CATALOG_ASSET_SCHEMA = "/addon/data-catalog/database/{databaseId}/assets/{assetId}/schema"
API_ADDON_DATA_CATALOG_ASSET_REPROCESS = "/addon/data-catalog/database/{databaseId}/assets/{assetId}/reprocess"
API_ADDON_DATA_CATALOG_DATABASE_SCHEMA = "/addon/data-catalog/database/{databaseId}/schema"
# A catalog query is a core job of this kind: it starts on the two query routes below (the core jobs service serves
# them as the kind's create routes; the body is the query), is read and cancelled with GET /jobs/{jobId} and
# POST /jobs/{jobId}/cancel, and its results and file resolution stay on the routes after them.
DATA_CATALOG_QUERY_JOB_KIND = "addon.assetDataCatalog.query"
API_ADDON_DATA_CATALOG_ASSET_QUERIES = "/addon/data-catalog/database/{databaseId}/assets/{assetId}/queries"
API_ADDON_DATA_CATALOG_DATABASE_QUERIES = "/addon/data-catalog/database/{databaseId}/queries"
API_ADDON_DATA_CATALOG_QUERY_RESULTS = "/addon/data-catalog/queries/{queryId}/results"
API_ADDON_DATA_CATALOG_QUERY_RESOLVE = "/addon/data-catalog/queries/{queryId}/resolve"
# The ROS 2 job actions only the add-on has (deployed while a ROS 2 compute sub-switch is on; switch
# FEATURE_ASSET_DATA_CATALOG_ROS2_JOBS). Start, list, read and cancel are the core job routes (`vamscli job`), with
# the kinds DATA_CATALOG_ROS2_JOB_KIND_IDS.
API_ADDON_DATA_CATALOG_JOB_OUTPUTS = (
    "/addon/data-catalog/database/{databaseId}/assets/{assetId}/jobs/{jobId}/outputs")
API_ADDON_DATA_CATALOG_JOB_PROMOTE = (
    "/addon/data-catalog/database/{databaseId}/assets/{assetId}/jobs/{jobId}/promote")

# The query limits the `data-catalog query start` shorthand checks before it sends anything. The API is the
# authority: backend/backend/models/addon/assetDataCatalog.py holds each value, and
# tests/addon/test_data_catalog.py compares them (TestLimitsMatchTheBackend), so a backend change fails the
# test instead of leaving the CLI refusing or accepting the wrong thing.
DATA_CATALOG_MAX_WHERE_ARGS = 20  # DataCatalogBoolPredicateModel.args max_items
DATA_CATALOG_MAX_SELECT_COLUMNS = 64  # DataCatalogQueryRequestModel.select max_items
DATA_CATALOG_MAX_QUERY_LIMIT = 10000  # MAX_QUERY_LIMIT
DATA_CATALOG_MAX_PAGE_SIZE = 1000  # MAX_RESULTS_PAGE_SIZE
DATA_CATALOG_IDENT_PATTERN = r"^[a-z_][a-z0-9_]{0,127}$"  # _DSL_IDENT, with `$` for `\Z`
DATA_CATALOG_TABLE_PATTERN = r"^[a-z][a-z0-9_]{0,62}$"  # _DSL_TABLE, with `$` for `\Z`
DATA_CATALOG_ALIAS_PATTERN = r"^[a-z][a-z0-9_]{0,62}$"  # the projection alias (`as`), with `$` for `\Z`
# The time-bucket projection (DataCatalogBucketProjectionModel): a width on an integer column, at most
# MAX_BUCKET_WIDTH, or one of BUCKET_UNITS on a timestamp column; at most MAX_BUCKET_PROJECTIONS per query.
DATA_CATALOG_MAX_BUCKET_WIDTH = 2 ** 53  # MAX_BUCKET_WIDTH
DATA_CATALOG_BUCKET_UNITS = ("second", "minute", "hour", "day")  # BUCKET_UNITS
DATA_CATALOG_AGGREGATE_FUNCTIONS = ("count", "countDistinct", "sum", "min", "max", "avg")
# The start answer's warning when a timeRange on the bucket column spans more buckets than the limit returns.
DATA_CATALOG_BUCKETS_OVER_LIMIT_WARNING = "buckets:overLimit"  # BUCKETS_OVER_LIMIT_WARNING

# The refusal a data-catalog command or MCP tool answers when its switch is absent from the profile's
# login-time snapshot. Shared so both surfaces say the same thing.
DATA_CATALOG_ADDON_DISABLED_MESSAGE = (
    "The Asset Data Catalog add-on is not enabled for this deployment. If it was enabled after you "
    "logged in, run 'vamscli auth login' again to refresh the feature switches."
)

# The refusal a `data-catalog job` command or ROS 2 MCP tool answers when the job routes are not deployed.
DATA_CATALOG_ROS2_JOBS_DISABLED_MESSAGE = (
    "ROS 2 jobs are not enabled for this deployment (no ROS 2 compute sub-switch is on). If they were enabled "
    "after you logged in, run 'vamscli auth login' again to refresh the feature switches."
)
# The kinds a ROS 2 job runs and the states it reports: backend/backend/models/addon/assetDataCatalogRos2.py
# (ROS2_JOB_KINDS, ACTIVE_STATES, TERMINAL_STATES); tests/addon/test_data_catalog_ros2.py compares them.
DATA_CATALOG_ROS2_JOB_KINDS = ("camera", "pointCloud", "conversion")
# The core job kind of each (backend handlers/addon/assetDataCatalog/dataCatalogJobKinds.py KIND_IDS).
DATA_CATALOG_ROS2_JOB_KIND_IDS = {kind: f"addon.assetDataCatalog.ros2.{kind}" for kind in DATA_CATALOG_ROS2_JOB_KINDS}
DATA_CATALOG_ROS2_ACTIVE_STATES = ("submitted", "running")
DATA_CATALOG_ROS2_TERMINAL_STATES = ("succeeded", "capped", "failed", "cancelled")
# The 429 of a ROS 2 job start on an asset that has its most active jobs (models MESSAGE_TOO_MANY_ACTIVE): a
# business refusal, not throttling.
DATA_CATALOG_ROS2_ACTIVE_JOB_LIMIT_API_MESSAGE = (
    "This asset has the most ROS 2 jobs that may run at once. Wait for one to end, then try again."
)

# The add-on's two 429 refusal texts: backend/backend/models/addon/assetDataCatalog.py
# DATA_CATALOG_ERROR_MESSAGES holds the source. Business refusals, not throttling: resending cannot
# clear them until a running query ends or the next clock hour starts.
DATA_CATALOG_CONCURRENCY_LIMIT_API_MESSAGE = "Too many concurrent queries. Retry later."
DATA_CATALOG_BYTES_BUDGET_EXCEEDED_API_MESSAGE = (
    "The hourly query scan budget is used up. Retry after the next hour."
)

# Every add-on's 429 bodies that are a business refusal rather than throttling. APIClient adds them to
# its core ones (utils/api_client.py _BUSINESS_REFUSAL_429_MESSAGES), so such a 429 is sent once and
# reaches the add-on's own status mapping instead of the throttling backoff.
ADDON_BUSINESS_REFUSAL_429_MESSAGES = (
    EDH_QUOTA_REACHED_API_MESSAGE,
    DATA_CATALOG_CONCURRENCY_LIMIT_API_MESSAGE,
    DATA_CATALOG_BYTES_BUDGET_EXCEEDED_API_MESSAGE,
    DATA_CATALOG_ROS2_ACTIVE_JOB_LIMIT_API_MESSAGE,
)

# Miris Spatial Streaming
FEATURE_MIRIS_ADDON = "MIRIS_ADDON"
FEATURE_MIRIS_UPLOAD = "MIRIS_UPLOAD"
