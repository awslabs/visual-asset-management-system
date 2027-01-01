#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Names, reason codes and limits the Asset Data Catalog catalog pipeline shares.

Every module of this pipeline imports its codes and ids from here; no other module spells a code. A pipeline
Lambda imports no backend module, so values that mirror the backend are restated here, and
``tests/test_sysdata_catalog_constants.py`` ties each one to its source.
"""

CATALOG_PIPELINE_ID = "system-asset-data-catalog"
CATALOG_WORKFLOW_ID = "system-asset-data-catalog"
CATALOG_TEMPLATE_ID = "system-asset-data-catalog-default"
WORKFLOW_DATABASE_ID = "GLOBAL"

# The reasons the template's tag schema accepts, in its order: the launcher's reasons plus "direct" (a run a
# person or a workflow started without the launcher).
TEMPLATE_LAUNCH_REASONS = ("upload", "coalesced", "schemaChange", "catalogEdit", "capabilityEnabled",
                           "reprocess", "reconcile", "direct")
DEFAULT_REASON = "direct"
DIRECT_RUN_ID = "direct"
RUN_ID_PATTERN = r"^[-_a-zA-Z0-9]{1,64}$"

# Terminal statuses of a workflow execution record (backend common/workflows/executionRecords.py).
TERMINAL_EXECUTION_STATUSES = ("SUCCEEDED", "FAILED", "ABORTED", "TIMED_OUT", "SKIPPED")

# The `error` vamsExecute sends for a failure no catalog code names.
TASK_FAILURE_ERROR = "AssetDataCatalogPipelineError"

# The fourteen catalog pipeline codes (and the generic run failure code).
ERROR_ASSET_NOT_SET_FOR_DATA_CATALOG = "AssetNotSetForDataCatalog"
ERROR_CATALOG_FOLDER_CONFLICT = "DataCatalogFolderConflict"
CAUSE_NESTED_IN_CATALOG = "Another asset is stored inside this asset's .vams-catalog/ folder."
ERROR_SCHEMA_INCOMPATIBLE = "DataCatalogSchemaIncompatible"
ERROR_BUCKET_KEY_NOT_CONFIGURED = "DataCatalogBucketKeyNotConfigured"
ERROR_ASSET_LOCATION_NOT_SUPPORTED = "DataCatalogAssetLocationNotSupported"
ERROR_CATALOG_COMMIT_CONFLICT = "DataCatalogCommitConflict"
ERROR_CATALOG_COMMIT_FAILED = "DataCatalogCommitFailed"
ERROR_ASSET_BUCKET_CROSS_REGION = "DataCatalogAssetBucketCrossRegion"
ERROR_ASSET_BUCKET_NOT_VERSIONED = "DataCatalogAssetBucketNotVersioned"
ERROR_TEMPLATE_VALUE_INVALID = "DataCatalogTemplateValueInvalid"
ERROR_TABLE_REGISTRATION_FAILED = "DataCatalogTableRegistrationFailed"
ERROR_GLUE_CATALOG_ACCESS_DENIED = "DataCatalogGlueCatalogAccessDenied"
# Another live asset is stored at this asset's location, so no key there can be attributed to one asset.
ERROR_ASSET_LOCATION_SHARED = "DataCatalogAssetLocationShared"
# A run that ended on an error no step recorded (the machine's catch-all): the run's end step records this generic code
# so the asset shows ``failed``, not ``building``, and the next successful run clears it.
ERROR_CATALOG_RUN_FAILED = "DataCatalogRunFailed"

CATALOG_ERROR_CODES = (
    ERROR_ASSET_NOT_SET_FOR_DATA_CATALOG,
    ERROR_CATALOG_FOLDER_CONFLICT,
    ERROR_SCHEMA_INCOMPATIBLE,
    ERROR_BUCKET_KEY_NOT_CONFIGURED,
    ERROR_ASSET_LOCATION_NOT_SUPPORTED,
    ERROR_CATALOG_COMMIT_CONFLICT,
    ERROR_CATALOG_COMMIT_FAILED,
    ERROR_ASSET_BUCKET_CROSS_REGION,
    ERROR_ASSET_BUCKET_NOT_VERSIONED,
    ERROR_TEMPLATE_VALUE_INVALID,
    ERROR_TABLE_REGISTRATION_FAILED,
    ERROR_GLUE_CATALOG_ACCESS_DENIED,
    ERROR_ASSET_LOCATION_SHARED,
    ERROR_CATALOG_RUN_FAILED,
)

# Recorded skips, never a failureReason.
SKIP_BUCKET_NOT_CONNECTED = "bucketNotConnected"
SKIP_EMPTY_SEGMENT = "emptySegment"
SKIP_ALREADY_CATALOGUED = "alreadyCatalogued"

# The location index the gate queries (backend common/assetLocations.py).
ASSET_LOCATION_INDEX = "AssetLocationGSI"
LOCATION_BUCKET_ATTRIBUTE = "locationBucket"
LOCATION_KEY_ATTRIBUTE = "locationKey"
ARCHIVED_DATABASE_SUFFIX = "#deleted"

CROSS_REGION_CAUSE = "This asset's bucket is in another AWS Region, which Data Catalog does not support."
NOT_SET_CAUSE = "Asset is not set for Data Catalog"

# The ASSET record of an asset's catalog-state partition and its states (backend dataCatalogState.py; the state
# test ties each value to its source).
ASSET_RECORD_KEY = "ASSET"
STATE_ENABLING = "enabling"
STATE_ENABLED = "enabled"
STATE_DEREGISTERING = "deregistering"
STATE_DEREGISTERED = "deregistered"
CATALOG_LIST_PARTITION = "assetCatalog"
OPEN_RUNS_MAX = 20
# The most entries the openRuns list may physically hold. OPEN_RUNS_MAX bounds the ACTIVE runs only (no endedAt and
# younger than CLAIM_TTL_SECONDS); ended entries stay for the reconcile sweep (amended 2026-12-14), so the
# list may hold more, up to this bound (an item stays far below DynamoDB's 400 KB at about 200 bytes an entry).
OPEN_RUNS_PHYSICAL_MAX = 100
# A file's extraction claim outlives the longest run that can hold it: the state machine's 20,700 s timeout plus 900 s
# (equal to the bundle's 21,600 s task timeout). A run that ends TIMED_OUT skips every Catch, so nothing releases its
# claims; the expiry is what lets a retry take the files again, after at most 6 h instead of 11.5 h.
CATALOG_STATE_MACHINE_TIMEOUT_SECONDS = 20700
CLAIM_TTL_SECONDS = CATALOG_STATE_MACHINE_TIMEOUT_SECONDS + 900
# The most Lambda-routed Map items one run plans when the deployment passes no DATA_CATALOG_RUN_ITEMS_MAX (the CDK
# always passes one, derived from catalog.distributedMapMaxConcurrency; this default is its value at the default
# concurrency of 10 without the Fargate extractor: 10 slots x 13 waves of 1,048 s inside the Map's 13,745 s).
RUN_ITEMS_MAX_DEFAULT = 130
# The report's reason for a file planned for a later run because this run reached its item cap (never a failure).
SKIP_LEFT_FOR_LATER_RUN = "leftForLaterRun"
COMMIT_LEASE_SECONDS = 960

# The Athena Location probe (2026-12-11): a root with a "_"- or "."-leading segment reads, so the hidden-root-segment refusal is
# lifted; only names below a table Location are hidden. Equal to the backend's value in addonAssetCapabilities.py,
# which the gate test compares.
HIDDEN_ROOT_SEGMENTS_SUPPORTED = True

# A per-table report reason, never a failureReason.
REASON_IN_PLACE_NOT_EXCLUSIVE = "inPlaceLocationNotExclusive"

# The empty-segment paths a run records (the report's skipped cap).
LISTING_SKIPS_MAX = 1000

# Item results of the Map child. The record passes of the state machine spell the codes
# its Catch and route branches produce (extractTimeout, extractError, fileTooLargeForLambda, skippedClaimed,
# extractRouteUnknown, fargateJobFailed); the handlers spell the rest.
ITEM_STATUS_OK = "ok"
ITEM_STATUS_SKIPPED = "skipped"
ITEM_STATUS_FAILED = "failed"
ITEM_STATUSES = (ITEM_STATUS_OK, ITEM_STATUS_SKIPPED, ITEM_STATUS_FAILED)
ROUTE_LAMBDA = "lambda"
ROUTE_FARGATE = "fargate"
ROUTE_TOO_LARGE = "tooLarge"
ROUTE_SKIPPED_CLAIMED = "skippedClaimed"
REASON_EXTRACT_TIMEOUT = "extractTimeout"
REASON_EXTRACT_ERROR = "extractError"
REASON_FILE_TOO_LARGE_FOR_LAMBDA = "fileTooLargeForLambda"
REASON_SKIPPED_CLAIMED = "skippedClaimed"
REASON_EXTRACT_ROUTE_UNKNOWN = "extractRouteUnknown"
REASON_FARGATE_JOB_FAILED = "fargateJobFailed"
REASON_FARGATE_RESULT_MISSING = "fargateResultMissing"
REASON_MAP_RESULT_UNREADABLE = "mapResultUnreadable"
REASON_SCHEMA_INCOMPATIBLE = "schemaIncompatible"
# The commit refused to merge file_index: the previous part (or the merge) passes FILE_INDEX_READ_BYTES_LIMIT or
# FILE_INDEX_ROWS_LIMIT. The run fails with this reason (DataCatalogCommitFailed); nothing is merged.
REASON_FILE_INDEX_TOO_LARGE = "fileIndexTooLarge"
# An inPlace CSV file whose header, named by the inference rules, no longer gives the table's columns in order:
# never final (the failed-file marker plans it again), since a schema edit or a corrected file fixes it.
REASON_IN_PLACE_HEADER_MISMATCH = "inPlaceHeaderMismatch"
# A file whose source version vanished between the plan and the extraction (deleted or replaced by a later write):
# skipped, the coverage diff catalogs the new version.
REASON_SOURCE_VERSION_MISSING = "sourceVersionMissing"
# A bound of a reader (a line, a header, a Parquet page or row group), the item's decoded-bytes budget or its memory
# ceiling: the file is skipped, never retried by a later run until it changes (the commit's failed-file marker).
REASON_EXTRACT_LIMIT_EXCEEDED = "extractLimitExceeded"
# A file above the Fargate extractor's own download bound (fileTooLargeForLambda is the Lambda size limit).
REASON_FILE_TOO_LARGE_FOR_EXTRACTOR = "fileTooLargeForExtractor"
# A ranged read (bags above the whole-file bound) found the pinned version gone, or an answer from another version,
# another ETag or another length: skipped like ``sourceVersionMissing`` (the coverage diff catalogs what is there now).
REASON_OBJECT_CHANGED = "objectChanged"
# Two files of one asset whose source keys (12 hex of the path hash) are equal: the second is left out.
REASON_PART_NAME_COLLISION = "partNameCollision"
# A ROS 2 bag whose folder's sidecar definitions file is no longer the file schema inference read (its SHA-256 is
# the table's ``definitionsSha256``): skipped, and a Reprocess infers the schema again with the file as it is now.
REASON_SIDECAR_CHANGED = "sidecarChanged"
# A file whose last extraction at this version (or this content) failed for a reason a retry cannot change.
REASON_PREVIOUSLY_FAILED = "previouslyFailed"
# The workflow execution table's sort key value of every catalog execution (backend executionRecords.py).
CATALOG_EXECUTION_SORT_VALUE = WORKFLOW_DATABASE_ID + ":" + CATALOG_WORKFLOW_ID
