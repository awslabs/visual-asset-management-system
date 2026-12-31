# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""
Master definition of every VAMS API endpoint route.

This module is the single source of truth on the backend for the API surface:
each API Gateway route is defined once here as an :class:`ApiRoute` constant
and collected into category groups and the :data:`ALL_API_ROUTES` master list.

Consumers:
  * **Lambda handlers** dispatch requests by matching the incoming
    ``event['requestContext']['http']['path']`` against these constants via
    :meth:`ApiRoute.matches` instead of hard-coding path fragments
    (``path.endswith('/listFiles')`` etc.). Template matching is exact, so a
    route change here is picked up by every dispatcher automatically.
  * **handlers/auth/routes.py** serves this list through
    ``GET /auth/routes/api`` (full list) and ``GET /auth/routes/api/allowed``
    (Casbin-filtered per user).

The route templates MUST match the routes registered with API Gateway in the
CDK api builder stacks (``infra/lib/nestedStacks/apiLambda/``).

Add-on routes are declared in ``common/addonApiRoutes.py`` and spliced into
ALL_API_ROUTES as ``ADDON_ROUTES``; routes a fork adds are declared in
``custom/customApiRoutes.py`` and spliced in as ``CUSTOM_ROUTES``.

Adding or changing a route checklist:
  1. Update the ApiRoute constant here (or in ``common/addonApiRoutes.py`` for
     an add-on) AND add it to the appropriate category group array so it is
     included in ALL_API_ROUTES (and therefore served by the
     GET /auth/routes/api listing).
  2. Register/Update the route attachment in the CDK api builder stacks.
  3. Update ``documentation/VAMS_API.yaml`` and the CLI constants if exposed.
"""

from typing import Tuple

# The route type and method constants are defined in common/apiRouteTypes.py so the add-on and
# fork-owned route lists can import them without importing this module; re-exported here.
from common.apiRouteTypes import DELETE, GET, HEAD, POST, PUT, ApiRoute, _route_regex  # noqa: F401

# Add-on routes are declared in common/addonApiRoutes.py; every name there is re-exported here.
from common.addonApiRoutes import *  # noqa: F401,F403
from common.addonApiRoutes import ADDON_ROUTES
from common.addonFeatures import (
    CORE_FEATURE_AUDIT_LOG_SEARCH,
    CORE_FEATURE_RUNTIME_BUCKETS,
    CORE_FEATURE_UPLOAD_SESSIONS,
    CORE_FEATURE_VECTOR_SEARCH,
    addon_feature_deployed,
)

# Routes a fork adds are declared in custom/customApiRoutes.py (fork-owned, shipped empty).
from custom.customApiRoutes import CUSTOM_ROUTES


# ---------------------------------------------------------------------------
# Config / public (unauthenticated routes carry unauthenticated=True)
# ---------------------------------------------------------------------------
API_SECURE_CONFIG = ApiRoute("/secure-config", (GET,), "config")
API_AMPLIFY_CONFIG = ApiRoute("/api/amplify-config", (GET,), "config", unauthenticated=True)
API_VERSION = ApiRoute("/api/version", (GET,), "config", unauthenticated=True)

CONFIG_ROUTES: Tuple[ApiRoute, ...] = (API_SECURE_CONFIG, API_AMPLIFY_CONFIG, API_VERSION)

# ---------------------------------------------------------------------------
# Databases
# ---------------------------------------------------------------------------
API_DATABASE = ApiRoute("/database", (GET, POST), "databases")
API_DATABASE_BY_ID = ApiRoute("/database/{databaseId}", (GET, PUT, DELETE), "databases")
API_BUCKETS = ApiRoute("/buckets", (GET,), "databases")

DATABASE_ROUTES: Tuple[ApiRoute, ...] = (API_DATABASE, API_DATABASE_BY_ID, API_BUCKETS)

# ---------------------------------------------------------------------------
# Asset buckets registered at run time (handlers/buckets/bucketService.py). Deployed only when
# app.assetBuckets.runtimeRegistration.enabled is true, so each route carries the RUNTIMEBUCKETS switch
# and the listings leave it out when the switch is off. GET /buckets (above) stays untagged: it serves
# the database pickers and the read-only bucket list with the switch off. Registering is its own path
# because a second route constant on /buckets would split one path's methods across two entries.
# ---------------------------------------------------------------------------
API_BUCKETS_REGISTER = ApiRoute(
    "/buckets/register", (POST,), "buckets", addon_feature=CORE_FEATURE_RUNTIME_BUCKETS
)
API_BUCKET_BY_ID = ApiRoute(
    "/buckets/{bucketId}", (GET, PUT, DELETE), "buckets", addon_feature=CORE_FEATURE_RUNTIME_BUCKETS
)
API_BUCKET_VALIDATE = ApiRoute(
    "/buckets/{bucketId}/validate", (POST,), "buckets", addon_feature=CORE_FEATURE_RUNTIME_BUCKETS
)

# The bucket policy, key-policy statements, EventBridge step and CORS rule a registration needs.
API_BUCKET_ACCESS_POLICY = ApiRoute(
    "/buckets/{bucketId}/accessPolicy", (GET,), "buckets", addon_feature=CORE_FEATURE_RUNTIME_BUCKETS
)
BUCKET_ROUTES: Tuple[ApiRoute, ...] = (API_BUCKETS_REGISTER, API_BUCKET_BY_ID, API_BUCKET_VALIDATE,
                                       API_BUCKET_ACCESS_POLICY)

# ---------------------------------------------------------------------------
# Assets
# ---------------------------------------------------------------------------
API_ASSETS = ApiRoute("/assets", (GET, POST), "assets")
API_DATABASE_ASSETS = ApiRoute("/database/{databaseId}/assets", (GET,), "assets")
API_DATABASE_ASSET = ApiRoute("/database/{databaseId}/assets/{assetId}", (GET, PUT), "assets")
API_ARCHIVE_ASSET = ApiRoute(
    "/database/{databaseId}/assets/{assetId}/archiveAsset", (DELETE,), "assets"
)
API_UNARCHIVE_ASSET = ApiRoute(
    "/database/{databaseId}/assets/{assetId}/unarchiveAsset", (PUT,), "assets"
)
API_DELETE_ASSET = ApiRoute(
    "/database/{databaseId}/assets/{assetId}/deleteAsset", (DELETE,), "assets"
)
API_INGEST_ASSET = ApiRoute("/ingest-asset", (POST,), "assets")
API_DOWNLOAD_ASSET = ApiRoute(
    "/database/{databaseId}/assets/{assetId}/download", (POST,), "assets"
)
API_DOWNLOAD_ASSET_STREAM = ApiRoute(
    "/database/{databaseId}/assets/{assetId}/download/stream/{proxy+}", (GET, HEAD), "assets"
)
API_AUXILIARY_PREVIEW_ASSETS_STREAM = ApiRoute(
    "/database/{databaseId}/assets/{assetId}/auxiliaryPreviewAssets/stream/{proxy+}",
    (GET, HEAD),
    "assets",
)
API_ASSET_EXPORT = ApiRoute("/database/{databaseId}/assets/{assetId}/export", (POST,), "assets")
API_GET_ASSET_HISTORY = ApiRoute(
    "/database/{databaseId}/assets/{assetId}/assetHistory", (GET,), "assetHistory"
)

# Download as Zip (prepared downloads, handlers/assets/zipDownloadService.py). Always deployed;
# the handler answers 404 while app.pipelines.useZipDownloads is disabled. Every job is owned by its requester:
# only the requester cancels or deletes it; readers of the asset may list it, and those allowed to
# download from the asset may download its archive.
API_ZIP_DOWNLOADS_ASSET = ApiRoute(
    "/database/{databaseId}/assets/{assetId}/download/zip", (GET, POST), "zipDownloads"
)
API_ZIP_DOWNLOADS_ASSET_REQUEST = ApiRoute(
    "/database/{databaseId}/assets/{assetId}/download/zip/{requestId}", (GET, DELETE), "zipDownloads"
)
API_ZIP_DOWNLOADS_ASSET_REQUEST_URL = ApiRoute(
    "/database/{databaseId}/assets/{assetId}/download/zip/{requestId}/url", (POST,), "zipDownloads"
)
API_ZIP_DOWNLOADS_GLOBAL = ApiRoute("/download/zip", (GET,), "zipDownloads")
# Every user's jobs for one asset (the Download Queue's "Show all users"). A separate path so a role
# can be granted or denied it on its own; it also needs asset GET (Tier 2).
API_ZIP_DOWNLOADS_ASSET_ALL_USERS = ApiRoute(
    "/database/{databaseId}/assets/{assetId}/download/zip-all-users", (GET,), "zipDownloads"
)

ZIP_DOWNLOAD_ROUTES: Tuple[ApiRoute, ...] = (
    API_ZIP_DOWNLOADS_ASSET,
    API_ZIP_DOWNLOADS_ASSET_REQUEST,
    API_ZIP_DOWNLOADS_ASSET_REQUEST_URL,
    API_ZIP_DOWNLOADS_GLOBAL,
    API_ZIP_DOWNLOADS_ASSET_ALL_USERS,
)

ASSET_ROUTES: Tuple[ApiRoute, ...] = (
    API_ASSETS,
    API_DATABASE_ASSETS,
    API_DATABASE_ASSET,
    API_ARCHIVE_ASSET,
    API_UNARCHIVE_ASSET,
    API_DELETE_ASSET,
    API_INGEST_ASSET,
    API_DOWNLOAD_ASSET,
    API_DOWNLOAD_ASSET_STREAM,
    API_AUXILIARY_PREVIEW_ASSETS_STREAM,
    API_ASSET_EXPORT,
    API_GET_ASSET_HISTORY,
)

# ---------------------------------------------------------------------------
# Asset files
# ---------------------------------------------------------------------------
API_LIST_FILES = ApiRoute("/database/{databaseId}/assets/{assetId}/listFiles", (GET,), "assetFiles")
API_FILE_INFO = ApiRoute("/database/{databaseId}/assets/{assetId}/fileInfo", (GET,), "assetFiles")
API_MOVE_FILE = ApiRoute("/database/{databaseId}/assets/{assetId}/moveFile", (POST,), "assetFiles")
API_COPY_FILE = ApiRoute("/database/{databaseId}/assets/{assetId}/copyFile", (POST,), "assetFiles")
API_ARCHIVE_FILE = ApiRoute(
    "/database/{databaseId}/assets/{assetId}/archiveFile", (DELETE,), "assetFiles"
)
API_UNARCHIVE_FILE = ApiRoute(
    "/database/{databaseId}/assets/{assetId}/unarchiveFile", (POST,), "assetFiles"
)
API_DELETE_FILE = ApiRoute(
    "/database/{databaseId}/assets/{assetId}/deleteFile", (DELETE,), "assetFiles"
)
API_DELETE_ASSET_PREVIEW = ApiRoute(
    "/database/{databaseId}/assets/{assetId}/deleteAssetPreview", (DELETE,), "assetFiles"
)
API_DELETE_AUXILIARY_PREVIEW = ApiRoute(
    "/database/{databaseId}/assets/{assetId}/deleteAuxiliaryPreviewAssetFiles",
    (DELETE,),
    "assetFiles",
)
API_REVERT_FILE_VERSION = ApiRoute(
    "/database/{databaseId}/assets/{assetId}/revertFileVersion/{versionId}", (POST,), "assetFiles"
)
API_SET_PRIMARY_FILE = ApiRoute(
    "/database/{databaseId}/assets/{assetId}/setPrimaryFile", (PUT,), "assetFiles"
)
API_CREATE_FOLDER = ApiRoute(
    "/database/{databaseId}/assets/{assetId}/createFolder", (POST,), "assetFiles"
)

ASSET_FILE_ROUTES: Tuple[ApiRoute, ...] = (
    API_LIST_FILES,
    API_FILE_INFO,
    API_MOVE_FILE,
    API_COPY_FILE,
    API_ARCHIVE_FILE,
    API_UNARCHIVE_FILE,
    API_DELETE_FILE,
    API_DELETE_ASSET_PREVIEW,
    API_DELETE_AUXILIARY_PREVIEW,
    API_REVERT_FILE_VERSION,
    API_SET_PRIMARY_FILE,
    API_CREATE_FOLDER,
)

# ---------------------------------------------------------------------------
# Asset versions
# ---------------------------------------------------------------------------
API_CREATE_ASSET_VERSION = ApiRoute(
    "/database/{databaseId}/assets/{assetId}/createVersion", (POST,), "assetVersions"
)
API_REVERT_ASSET_VERSION = ApiRoute(
    "/database/{databaseId}/assets/{assetId}/revertAssetVersion/{assetVersionId}",
    (POST,),
    "assetVersions",
)
API_GET_ASSET_VERSIONS = ApiRoute(
    "/database/{databaseId}/assets/{assetId}/getVersions", (GET,), "assetVersions"
)
API_GET_ASSET_VERSION = ApiRoute(
    "/database/{databaseId}/assets/{assetId}/getVersion/{assetVersionId}", (GET,), "assetVersions"
)
API_ASSET_VERSION_BY_ID = ApiRoute(
    "/database/{databaseId}/assets/{assetId}/assetversions/{assetVersionId}",
    (PUT,),
    "assetVersions",
)
API_ASSET_VERSION_ARCHIVE = ApiRoute(
    "/database/{databaseId}/assets/{assetId}/assetversions/{assetVersionId}/archive",
    (POST,),
    "assetVersions",
)
API_ASSET_VERSION_UNARCHIVE = ApiRoute(
    "/database/{databaseId}/assets/{assetId}/assetversions/{assetVersionId}/unarchive",
    (POST,),
    "assetVersions",
)

ASSET_VERSION_ROUTES: Tuple[ApiRoute, ...] = (
    API_CREATE_ASSET_VERSION,
    API_REVERT_ASSET_VERSION,
    API_GET_ASSET_VERSIONS,
    API_GET_ASSET_VERSION,
    API_ASSET_VERSION_BY_ID,
    API_ASSET_VERSION_ARCHIVE,
    API_ASSET_VERSION_UNARCHIVE,
)

# ---------------------------------------------------------------------------
# Uploads
# ---------------------------------------------------------------------------
API_UPLOADS = ApiRoute("/uploads", (POST,), "uploads")
API_UPLOAD_COMPLETE = ApiRoute("/uploads/{uploadId}/complete", (POST,), "uploads")
# Status of an upload whose files over the asynchronous threshold are still (or were) ingested.
API_UPLOAD_STATUS = ApiRoute("/uploads/{uploadId}", (GET,), "uploads")
# Cross-Lambda invocation only (processWorkflowExecutionOutput -> uploadFile);
# not registered with API Gateway.
API_UPLOAD_COMPLETE_EXTERNAL = ApiRoute(
    "/uploads/{uploadId}/complete/external", (POST,), "uploads", internal=True
)

# Resumable upload sessions (handlers/assets/uploadSessionService.py, #1528). Deployed only when
# app.uploadSessions.enabled is true (the UPLOADSESSIONS switch), so the route listings leave them out
# otherwise. Every route sits under /uploads, so the seeded database-user and database-admin templates'
# `starts_with /uploads` grants cover them and read-only roles stay denied. A literal segment wins over
# a parameter in API Gateway and in resolve_route_template: /uploads/sessions is the session list and
# never /uploads/{uploadId}, and /uploads/sessions/{uploadId}/files/complete (batch file complete) is
# never /uploads/sessions/{uploadId}/files/{fileId} (a fileId is 26 base32 characters, never "complete").
API_UPLOAD_SESSIONS = ApiRoute(
    "/uploads/sessions", (GET, POST), "uploadSessions", addon_feature=CORE_FEATURE_UPLOAD_SESSIONS
)
API_UPLOAD_SESSION = ApiRoute(
    "/uploads/sessions/{uploadId}", (GET,), "uploadSessions", addon_feature=CORE_FEATURE_UPLOAD_SESSIONS
)
# Cancel and skip-file are POST actions on the session, not DELETE routes, so every role that may create a
# session (POST under /uploads) may also end its own and skip its files; the requester binding and the
# asset check of the routes are unchanged.
API_UPLOAD_SESSION_CANCEL = ApiRoute(
    "/uploads/sessions/{uploadId}/cancel", (POST,), "uploadSessions", addon_feature=CORE_FEATURE_UPLOAD_SESSIONS
)
API_UPLOAD_SESSION_COMPLETE = ApiRoute(
    "/uploads/sessions/{uploadId}/complete", (POST,), "uploadSessions", addon_feature=CORE_FEATURE_UPLOAD_SESSIONS
)
API_UPLOAD_SESSION_FILES = ApiRoute(
    "/uploads/sessions/{uploadId}/files", (GET, POST), "uploadSessions", addon_feature=CORE_FEATURE_UPLOAD_SESSIONS
)
API_UPLOAD_SESSION_FILES_COMPLETE = ApiRoute(
    "/uploads/sessions/{uploadId}/files/complete", (POST,), "uploadSessions",
    addon_feature=CORE_FEATURE_UPLOAD_SESSIONS,
)
API_UPLOAD_SESSION_FILE_SKIP = ApiRoute(
    "/uploads/sessions/{uploadId}/files/{fileId}/skip", (POST,), "uploadSessions",
    addon_feature=CORE_FEATURE_UPLOAD_SESSIONS,
)
API_UPLOAD_SESSION_FILE_COMPLETE = ApiRoute(
    "/uploads/sessions/{uploadId}/files/{fileId}/complete", (POST,), "uploadSessions",
    addon_feature=CORE_FEATURE_UPLOAD_SESSIONS,
)
API_UPLOAD_SESSION_FILE_PART_URLS = ApiRoute(
    "/uploads/sessions/{uploadId}/files/{fileId}/parts/urls", (POST,), "uploadSessions",
    addon_feature=CORE_FEATURE_UPLOAD_SESSIONS,
)
API_UPLOAD_SESSION_PART_URLS = ApiRoute(
    "/uploads/sessions/{uploadId}/parts/urls", (POST,), "uploadSessions",
    addon_feature=CORE_FEATURE_UPLOAD_SESSIONS,
)

UPLOAD_SESSION_ROUTES: Tuple[ApiRoute, ...] = (
    API_UPLOAD_SESSIONS,
    API_UPLOAD_SESSION,
    API_UPLOAD_SESSION_CANCEL,
    API_UPLOAD_SESSION_COMPLETE,
    API_UPLOAD_SESSION_FILES,
    API_UPLOAD_SESSION_FILES_COMPLETE,
    API_UPLOAD_SESSION_FILE_SKIP,
    API_UPLOAD_SESSION_FILE_COMPLETE,
    API_UPLOAD_SESSION_FILE_PART_URLS,
    API_UPLOAD_SESSION_PART_URLS,
)

UPLOAD_ROUTES: Tuple[ApiRoute, ...] = (
    API_UPLOADS,
    API_UPLOAD_COMPLETE,
    API_UPLOAD_STATUS,
    API_UPLOAD_COMPLETE_EXTERNAL,
) + UPLOAD_SESSION_ROUTES

# ---------------------------------------------------------------------------
# Comments
# ---------------------------------------------------------------------------
# The comments of one asset, addressed by its database and asset id. A comment's target (the asset
# version today) is a query filter on the list and a body field on create, never a path segment.
API_COMMENTS_ASSET = ApiRoute(
    "/comments/database/{databaseId}/assets/{assetId}", (GET, POST), "comments"
)
API_COMMENTS_ASSET_COMMENT = ApiRoute(
    "/comments/database/{databaseId}/assets/{assetId}/{commentId}",
    (GET, PUT, DELETE),
    "comments",
)

COMMENT_ROUTES: Tuple[ApiRoute, ...] = (
    API_COMMENTS_ASSET,
    API_COMMENTS_ASSET_COMMENT,
)

# ---------------------------------------------------------------------------
# Metadata (unified service)
# ---------------------------------------------------------------------------
API_ASSET_LINK_METADATA = ApiRoute(
    "/asset-links/{assetLinkId}/metadata", (GET, POST, PUT, DELETE), "metadata"
)
API_ASSET_METADATA = ApiRoute(
    "/database/{databaseId}/assets/{assetId}/metadata", (GET, POST, PUT, DELETE), "metadata"
)
API_FILE_METADATA = ApiRoute(
    "/database/{databaseId}/assets/{assetId}/metadata/file", (GET, POST, PUT, DELETE), "metadata"
)
API_DATABASE_METADATA = ApiRoute(
    "/database/{databaseId}/metadata", (GET, POST, PUT, DELETE), "metadata"
)

METADATA_ROUTES: Tuple[ApiRoute, ...] = (
    API_ASSET_LINK_METADATA,
    API_ASSET_METADATA,
    API_FILE_METADATA,
    API_DATABASE_METADATA,
)

# ---------------------------------------------------------------------------
# Metadata schema
# ---------------------------------------------------------------------------
API_METADATA_SCHEMA = ApiRoute("/metadataschema", (GET, POST, PUT), "metadataSchema")
API_METADATA_SCHEMA_BY_ID = ApiRoute(
    "/database/{databaseId}/metadataSchema/{metadataSchemaId}", (GET, DELETE), "metadataSchema"
)

METADATA_SCHEMA_ROUTES: Tuple[ApiRoute, ...] = (API_METADATA_SCHEMA, API_METADATA_SCHEMA_BY_ID)

# ---------------------------------------------------------------------------
# Pipelines
# ---------------------------------------------------------------------------
# Collection route: GET (list all pipelines, Casbin-filtered). Create is a POST to the
# database-scoped collection route below, not to the bare /pipelines path.
API_PIPELINES = ApiRoute("/pipelines", (GET,), "pipelines")
API_DATABASE_PIPELINES = ApiRoute(
    "/database/{databaseId}/pipelines", (GET, POST), "pipelines"
)
# Single pipeline: GET (details incl. templates) + PUT (update, enable/disable) + DELETE (archive).
API_DATABASE_PIPELINE = ApiRoute(
    "/database/{databaseId}/pipelines/{pipelineId}", (GET, PUT, DELETE), "pipelines"
)
# Per-pipeline templates (config body + web form). Tag schema is a sub-resource of a template.
API_PIPELINE_TEMPLATES = ApiRoute(
    "/database/{databaseId}/pipelines/{pipelineId}/templates", (GET, POST), "pipelines"
)
API_PIPELINE_TEMPLATE = ApiRoute(
    "/database/{databaseId}/pipelines/{pipelineId}/templates/{templateId}",
    (GET, PUT, DELETE),
    "pipelines",
)
API_PIPELINE_TEMPLATE_TAG_SCHEMA = ApiRoute(
    "/database/{databaseId}/pipelines/{pipelineId}/templates/{templateId}/tagSchema",
    (GET, PUT),
    "pipelines",
)

PIPELINE_ROUTES: Tuple[ApiRoute, ...] = (
    API_PIPELINES,
    API_DATABASE_PIPELINES,
    API_DATABASE_PIPELINE,
    API_PIPELINE_TEMPLATES,
    API_PIPELINE_TEMPLATE,
    API_PIPELINE_TEMPLATE_TAG_SCHEMA,
)

# ---------------------------------------------------------------------------
# Workflows
# ---------------------------------------------------------------------------
API_WORKFLOWS = ApiRoute("/workflows", (GET,), "workflows")
# Database-scoped collection: GET (list) + POST (create). Create is a POST to the database-scoped
# collection, not to the bare /workflows path.
API_DATABASE_WORKFLOWS = ApiRoute("/database/{databaseId}/workflows", (GET, POST), "workflows")
# Single workflow: GET (details incl. triggers) + PUT (update, enable/disable) + DELETE (archive).
API_DATABASE_WORKFLOW = ApiRoute(
    "/database/{databaseId}/workflows/{workflowId}", (GET, PUT, DELETE), "workflows"
)
# Per-workflow triggers (fileUpload today). Trigger type is the sub-resource id.
API_WORKFLOW_TRIGGERS = ApiRoute(
    "/database/{databaseId}/workflows/{workflowId}/triggers", (GET,), "workflows"
)
API_WORKFLOW_TRIGGER = ApiRoute(
    "/database/{databaseId}/workflows/{workflowId}/triggers/{triggerType}",
    (GET, PUT, DELETE),
    "workflows",
)
API_WORKFLOW_EXECUTIONS = ApiRoute(
    "/database/{databaseId}/assets/{assetId}/workflows/executions", (GET,), "workflows"
)
API_WORKFLOW_EXECUTIONS_BY_WORKFLOW = ApiRoute(
    "/database/{databaseId}/assets/{assetId}/workflows/executions/{workflowId}",
    (GET,),
    "workflows",
)
# Asset-less multi-file execute (Phase 2). The execution takes an input-file object array in the
# body (not a single path-scoped asset), so it is keyed on the workflow, not on an asset.
API_EXECUTE_WORKFLOW = ApiRoute(
    "/workflows/{workflowDatabaseId}/{workflowId}/execute", (POST,), "workflows"
)
# Global (asset-less) execution list. Permission-filtered by the caller's access to each
# execution's input and/or output assets; supports rich query filters + NextToken paging.
API_WORKFLOW_EXECUTIONS_GLOBAL = ApiRoute(
    "/workflows/executions", (GET,), "workflows"
)
# Workflow execution queue status (app.workflows.executionQueue): per lane, the runs in flight, the runs
# waiting and the age of the oldest one, and the caps. Aggregate figures only: no execution id, workflow or
# asset is named, so it reveals nothing about runs the caller cannot read. Advisory: the API still decides
# every launch. With the queue off it answers enabled false and no figures.
API_WORKFLOW_EXECUTIONS_QUEUE = ApiRoute(
    "/workflows/executions/queue", (GET,), "workflows"
)
# Execution-keyed abort. Executions may span files across multiple assets, so the abort
# is keyed on the execution id rather than scoped under a single asset path. DELETE is
# the abort action on the execution resource. An optional ?groupId= aborts every active
# execution in the group.
API_WORKFLOW_EXECUTION = ApiRoute(
    "/workflows/executions/{executionId}", (DELETE,), "workflows"
)
# Execution-keyed detail + log reads (same execution-centric keying as abort).
API_WORKFLOW_EXECUTION_DETAILS = ApiRoute(
    "/workflows/executions/{executionId}/details", (GET,), "workflows"
)
API_WORKFLOW_EXECUTION_LOGS = ApiRoute(
    "/workflows/executions/{executionId}/logs", (GET,), "workflows"
)
# Paged read of ONE of the detail view's metadata collections (input / inputDatabase / output). The
# details route returns each collection bounded; this route pages the same scrubbed rows so a client
# can walk a collection the detail view reported truncated. Same Tier-2 rule as details.
API_WORKFLOW_EXECUTION_DETAILS_METADATA = ApiRoute(
    "/workflows/executions/{executionId}/details/metadata", (GET,), "workflows"
)
# Paged read of ONE of the detail view's FILE collections (input / output). Mirrors the metadata
# route's token-paged contract so a client can walk a file collection the detail view reported
# truncated. Same Tier-2 rule as details.
API_WORKFLOW_EXECUTION_DETAILS_FILES = ApiRoute(
    "/workflows/executions/{executionId}/details/files", (GET,), "workflows"
)
# Full concatenated result text of a run (output-only; no collection param). Returns the whole
# result, cut server-side only at the 5 MiB payload-safety budget with a truncation flag. Same
# Tier-2 rule as details.
API_WORKFLOW_EXECUTION_DETAILS_RESULTS = ApiRoute(
    "/workflows/executions/{executionId}/details/results", (GET,), "workflows"
)
# Re-run: reconstruct the execute request from the stored execution records and launch a new
# execution (new executionId; optionally the same executionGroupId).
API_WORKFLOW_EXECUTION_RERUN = ApiRoute(
    "/workflows/executions/{executionId}/rerun", (POST,), "workflows"
)
# Permanent delete: remove only the DynamoDB rows across the execution sub-tables (admin;
# guarded — the execution must not be in progress). Does not touch Step Functions history.
API_WORKFLOW_EXECUTION_PERMANENT = ApiRoute(
    "/workflows/executions/{executionId}/permanent", (DELETE,), "workflows"
)

WORKFLOW_ROUTES: Tuple[ApiRoute, ...] = (
    API_WORKFLOWS,
    API_DATABASE_WORKFLOWS,
    API_DATABASE_WORKFLOW,
    API_WORKFLOW_TRIGGERS,
    API_WORKFLOW_TRIGGER,
    API_WORKFLOW_EXECUTIONS,
    API_WORKFLOW_EXECUTIONS_BY_WORKFLOW,
    API_WORKFLOW_EXECUTIONS_GLOBAL,
    API_WORKFLOW_EXECUTIONS_QUEUE,
    API_EXECUTE_WORKFLOW,
    API_WORKFLOW_EXECUTION,
    API_WORKFLOW_EXECUTION_DETAILS,
    API_WORKFLOW_EXECUTION_DETAILS_METADATA,
    API_WORKFLOW_EXECUTION_DETAILS_FILES,
    API_WORKFLOW_EXECUTION_DETAILS_RESULTS,
    API_WORKFLOW_EXECUTION_LOGS,
    API_WORKFLOW_EXECUTION_RERUN,
    API_WORKFLOW_EXECUTION_PERMANENT,
)

# ---------------------------------------------------------------------------
# Asset links
# ---------------------------------------------------------------------------
API_ASSET_LINKS = ApiRoute("/asset-links", (POST,), "assetLinks")
API_ASSET_LINKS_SINGLE = ApiRoute("/asset-links/single/{assetLinkId}", (GET,), "assetLinks")
API_ASSET_LINKS_BY_ID = ApiRoute("/asset-links/{assetLinkId}", (PUT, DELETE), "assetLinks")
API_ASSET_LINKS_FOR_ASSET = ApiRoute(
    "/database/{databaseId}/assets/{assetId}/asset-links", (GET,), "assetLinks"
)

ASSET_LINK_ROUTES: Tuple[ApiRoute, ...] = (
    API_ASSET_LINKS,
    API_ASSET_LINKS_SINGLE,
    API_ASSET_LINKS_BY_ID,
    API_ASSET_LINKS_FOR_ASSET,
)

# ---------------------------------------------------------------------------
# Subscriptions
# ---------------------------------------------------------------------------
API_SUBSCRIPTIONS = ApiRoute("/subscriptions", (GET, POST, PUT, DELETE), "subscriptions")
API_CHECK_SUBSCRIPTION = ApiRoute("/check-subscription", (POST,), "subscriptions")
API_UNSUBSCRIBE = ApiRoute("/unsubscribe", (DELETE,), "subscriptions")

SUBSCRIPTION_ROUTES: Tuple[ApiRoute, ...] = (
    API_SUBSCRIPTIONS,
    API_CHECK_SUBSCRIPTION,
    API_UNSUBSCRIBE,
)

# ---------------------------------------------------------------------------
# Tags / tag types
# ---------------------------------------------------------------------------
API_TAGS = ApiRoute("/tags", (GET, POST, PUT), "tags")
API_TAG_BY_ID = ApiRoute("/tags/{tagId}", (DELETE,), "tags")
API_TAG_TYPES = ApiRoute("/tag-types", (GET, POST, PUT), "tagTypes")
API_TAG_TYPE_BY_ID = ApiRoute("/tag-types/{tagTypeId}", (DELETE,), "tagTypes")

TAG_ROUTES: Tuple[ApiRoute, ...] = (API_TAGS, API_TAG_BY_ID)
TAG_TYPE_ROUTES: Tuple[ApiRoute, ...] = (API_TAG_TYPES, API_TAG_TYPE_BY_ID)

# ---------------------------------------------------------------------------
# Roles / user roles
# ---------------------------------------------------------------------------
API_ROLES = ApiRoute("/roles", (GET, POST, PUT), "roles")
API_ROLE_BY_ID = ApiRoute("/roles/{roleId}", (DELETE,), "roles")
API_USER_ROLES = ApiRoute("/user-roles", (GET, POST, PUT, DELETE), "userRoles")

ROLE_ROUTES: Tuple[ApiRoute, ...] = (API_ROLES, API_ROLE_BY_ID)
USER_ROLE_ROUTES: Tuple[ApiRoute, ...] = (API_USER_ROLES,)

# ---------------------------------------------------------------------------
# Auth (constraints, routes, login profile, API keys, Cognito users)
# ---------------------------------------------------------------------------
API_AUTH_CONSTRAINTS = ApiRoute("/auth/constraints", (GET,), "auth")
API_AUTH_CONSTRAINT_BY_ID = ApiRoute(
    "/auth/constraints/{constraintId}", (GET, POST, PUT, DELETE), "auth"
)
API_AUTH_CONSTRAINTS_TEMPLATE_IMPORT = ApiRoute("/auth/constraintsTemplateImport", (POST,), "auth")
API_AUTH_CONSTRAINT_PERMISSION_OBJECTS = ApiRoute(
    "/auth/constraints/permissionObjects", (GET,), "auth"
)
API_AUTH_ROUTES = ApiRoute("/auth/routes", (POST,), "auth")
API_AUTH_ROUTES_API = ApiRoute("/auth/routes/api", (GET,), "auth")
API_AUTH_ROUTES_API_ALLOWED = ApiRoute("/auth/routes/api/allowed", (GET,), "auth")
API_AUTH_LOGIN_PROFILE = ApiRoute("/auth/loginProfile/{userId}", (GET, POST), "auth")
API_AUTH_API_KEYS = ApiRoute("/auth/api-keys", (GET, POST), "apiKeys")
API_AUTH_API_KEY_BY_ID = ApiRoute("/auth/api-keys/{apiKeyId}", (GET, PUT, DELETE), "apiKeys")
API_AUTH_USER_API_KEYS = ApiRoute("/auth/user/api-keys", (GET, POST), "apiKeys")
API_AUTH_USER_API_KEY_BY_ID = ApiRoute(
    "/auth/user/api-keys/{apiKeyId}", (GET, PUT, DELETE), "apiKeys"
)
API_COGNITO_USERS = ApiRoute("/user/cognito", (GET, POST), "users")
API_COGNITO_USER_BY_ID = ApiRoute("/user/cognito/{userId}", (PUT, DELETE), "users")
API_COGNITO_USER_RESET_PASSWORD = ApiRoute(
    "/user/cognito/{userId}/resetPassword", (POST,), "users"
)

AUTH_ROUTES: Tuple[ApiRoute, ...] = (
    API_AUTH_CONSTRAINTS,
    API_AUTH_CONSTRAINT_BY_ID,
    API_AUTH_CONSTRAINTS_TEMPLATE_IMPORT,
    API_AUTH_CONSTRAINT_PERMISSION_OBJECTS,
    API_AUTH_ROUTES,
    API_AUTH_ROUTES_API,
    API_AUTH_ROUTES_API_ALLOWED,
    API_AUTH_LOGIN_PROFILE,
)
API_KEY_ROUTES: Tuple[ApiRoute, ...] = (
    API_AUTH_API_KEYS,
    API_AUTH_API_KEY_BY_ID,
    API_AUTH_USER_API_KEYS,
    API_AUTH_USER_API_KEY_BY_ID,
)
USER_ROUTES: Tuple[ApiRoute, ...] = (
    API_COGNITO_USERS,
    API_COGNITO_USER_BY_ID,
    API_COGNITO_USER_RESET_PASSWORD,
)

# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------
API_SEARCH = ApiRoute("/search", (GET, POST), "search")
API_SEARCH_SIMPLE = ApiRoute("/search/simple", (POST,), "search")
# Natural-language search is deployed only with app.vectorSearch.enabled (a capability of the system
# GenAI metadata pipeline), so the route carries the VECTORSEARCH switch and the listings leave it out
# when the feature is off.
API_SEARCH_NLP = ApiRoute("/search/nlp", (POST,), "search", addon_feature=CORE_FEATURE_VECTOR_SEARCH)

SEARCH_ROUTES: Tuple[ApiRoute, ...] = (API_SEARCH, API_SEARCH_SIMPLE, API_SEARCH_NLP)

# ---------------------------------------------------------------------------
# Compliance (schemas, bindings, evaluation, quarantine, cascades, audit)
# ---------------------------------------------------------------------------
# Schema registry: collection GET (list) + POST (register); single schema GET + PUT (new version)
# + DELETE (remove an unbound schema).
API_COMPLIANCE_SCHEMAS = ApiRoute("/compliance/schemas", (GET, POST), "compliance")
API_COMPLIANCE_SCHEMA_BY_NAME = ApiRoute(
    "/compliance/schemas/{schemaName}", (GET, PUT, DELETE), "compliance"
)
# Schema bindings: database-scoped GET (list bound assets) + PUT (bind) + DELETE (unbind);
# asset-scoped PUT (bind) + DELETE (unbind).
API_COMPLIANCE_BIND_DATABASE = ApiRoute(
    "/compliance/bind/{databaseId}", (GET, PUT, DELETE), "compliance"
)
API_COMPLIANCE_BIND_ASSET = ApiRoute(
    "/compliance/bind/{databaseId}/{assetId}", (PUT, DELETE), "compliance"
)
# Evaluation: on-demand evaluate for one asset, or for every tracked asset of a database (each
# against its own bound schema); sweep re-evaluates every asset bound to a schema.
API_COMPLIANCE_EVALUATE_ASSET = ApiRoute(
    "/compliance/evaluate/{databaseId}/{assetId}", (POST,), "compliance"
)
API_COMPLIANCE_EVALUATE_DATABASE = ApiRoute(
    "/compliance/evaluate/{databaseId}", (POST,), "compliance"
)
API_COMPLIANCE_SWEEP_SCHEMA = ApiRoute("/compliance/sweep/{schemaName}", (POST,), "compliance")
API_COMPLIANCE_EVALUATIONS_ASSET = ApiRoute(
    "/compliance/evaluations/{databaseId}/{assetId}", (GET,), "compliance"
)
# Compliance state: per asset, and the per-database summary listing.
API_COMPLIANCE_STATE_ASSET = ApiRoute(
    "/compliance/state/{databaseId}/{assetId}", (GET,), "compliance"
)
API_COMPLIANCE_STATE_DATABASE = ApiRoute("/compliance/state/{databaseId}", (GET,), "compliance")
# Quarantine: listing plus the release action on one quarantined asset, and the exception on one
# asset: POST grants it (the asset must be quarantined), DELETE revokes an active exception.
API_COMPLIANCE_QUARANTINE = ApiRoute("/compliance/quarantine", (GET,), "compliance")
API_COMPLIANCE_QUARANTINE_RELEASE = ApiRoute(
    "/compliance/quarantine/{databaseId}/{assetId}/release", (POST,), "compliance"
)
API_COMPLIANCE_QUARANTINE_EXCEPTION = ApiRoute(
    "/compliance/quarantine/{databaseId}/{assetId}/exception", (POST, DELETE), "compliance"
)
# Cascades: collection GET (list) + POST (create); single cascade GET; approve / reject actions.
API_COMPLIANCE_CASCADES = ApiRoute("/compliance/cascades", (GET, POST), "compliance")
API_COMPLIANCE_CASCADE_BY_ID = ApiRoute("/compliance/cascades/{cascadeId}", (GET,), "compliance")
API_COMPLIANCE_CASCADE_APPROVE = ApiRoute(
    "/compliance/cascades/{cascadeId}/approve", (POST,), "compliance"
)
API_COMPLIANCE_CASCADE_REJECT = ApiRoute(
    "/compliance/cascades/{cascadeId}/reject", (POST,), "compliance"
)
# Audit trail: global listing (filterable by event type) and the per-asset history.
API_COMPLIANCE_AUDIT = ApiRoute("/compliance/audit", (GET,), "compliance")
API_COMPLIANCE_AUDIT_ASSET = ApiRoute(
    "/compliance/audit/{databaseId}/{assetId}", (GET,), "compliance"
)

COMPLIANCE_ROUTES: Tuple[ApiRoute, ...] = (
    API_COMPLIANCE_SCHEMAS,
    API_COMPLIANCE_SCHEMA_BY_NAME,
    API_COMPLIANCE_BIND_DATABASE,
    API_COMPLIANCE_BIND_ASSET,
    API_COMPLIANCE_EVALUATE_ASSET,
    API_COMPLIANCE_EVALUATE_DATABASE,
    API_COMPLIANCE_SWEEP_SCHEMA,
    API_COMPLIANCE_EVALUATIONS_ASSET,
    API_COMPLIANCE_STATE_ASSET,
    API_COMPLIANCE_STATE_DATABASE,
    API_COMPLIANCE_QUARANTINE,
    API_COMPLIANCE_QUARANTINE_RELEASE,
    API_COMPLIANCE_QUARANTINE_EXCEPTION,
    API_COMPLIANCE_CASCADES,
    API_COMPLIANCE_CASCADE_BY_ID,
    API_COMPLIANCE_CASCADE_APPROVE,
    API_COMPLIANCE_CASCADE_REJECT,
    API_COMPLIANCE_AUDIT,
    API_COMPLIANCE_AUDIT_ASSET,
)

# ---------------------------------------------------------------------------
# Audit log search (core; deployed unless app.auditLogging.search.enabled is false, so each route
# carries the AUDITLOGSEARCH switch and the listings leave it out when the switch is off; access is
# decided by authorization)
# ---------------------------------------------------------------------------
API_AUDIT_LOG_GROUPS = ApiRoute(
    "/audit/log-groups", (GET,), "audit", addon_feature=CORE_FEATURE_AUDIT_LOG_SEARCH
)
API_AUDIT_QUERIES = ApiRoute(
    "/audit/queries", (POST,), "audit", addon_feature=CORE_FEATURE_AUDIT_LOG_SEARCH
)
API_AUDIT_QUERY_BY_ID = ApiRoute(
    "/audit/queries/{queryId}", (GET, DELETE), "audit", addon_feature=CORE_FEATURE_AUDIT_LOG_SEARCH
)
API_AUDIT_QUERY_EXPORT = ApiRoute(
    "/audit/queries/{queryId}/export", (GET,), "audit", addon_feature=CORE_FEATURE_AUDIT_LOG_SEARCH
)

AUDIT_ROUTES: Tuple[ApiRoute, ...] = (
    API_AUDIT_LOG_GROUPS,
    API_AUDIT_QUERIES,
    API_AUDIT_QUERY_BY_ID,
    API_AUDIT_QUERY_EXPORT,
)

# ---------------------------------------------------------------------------
# Master list and lookups
# ---------------------------------------------------------------------------
ALL_API_ROUTES: Tuple[ApiRoute, ...] = (
    CONFIG_ROUTES
    + DATABASE_ROUTES
    + BUCKET_ROUTES
    + ASSET_ROUTES
    + ZIP_DOWNLOAD_ROUTES
    + ASSET_FILE_ROUTES
    + ASSET_VERSION_ROUTES
    + UPLOAD_ROUTES
    + COMMENT_ROUTES
    + METADATA_ROUTES
    + METADATA_SCHEMA_ROUTES
    + PIPELINE_ROUTES
    + WORKFLOW_ROUTES
    + ASSET_LINK_ROUTES
    + SUBSCRIPTION_ROUTES
    + TAG_ROUTES
    + TAG_TYPE_ROUTES
    + ROLE_ROUTES
    + USER_ROLE_ROUTES
    + AUTH_ROUTES
    + API_KEY_ROUTES
    + USER_ROUTES
    + SEARCH_ROUTES
    + COMPLIANCE_ROUTES
    + AUDIT_ROUTES
    + ADDON_ROUTES
    + CUSTOM_ROUTES
)


def get_public_api_routes() -> Tuple[ApiRoute, ...]:
    """Return the API routes a client can reach on this deployment.

    Internal cross-call routes are left out, and so is an add-on route whose add-on (or optional
    add-on feature) the deployment did not enable, and the route of a core feature that is switched
    off (audit log search, natural-language search, run-time bucket registration)
    (``ApiRoute.addon_feature``,
    ``common/addonFeatures.py``): API Gateway serves no such route, so neither the route listing nor
    the allowed-route check offers or evaluates it.
    """
    return tuple(
        route for route in ALL_API_ROUTES
        if not route.internal and addon_feature_deployed(route.addon_feature)
    )
