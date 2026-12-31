"""
Constants for VamsCLI
"""

# Add-on constants are declared in vamscli/addon_constants.py; every name there is re-exported here.
from vamscli.addon_constants import *  # noqa: F401,F403

# CLI Configuration
CLI_NAME = "vamscli"

# API Endpoints
API_VERSION = "/api/version"
API_AMPLIFY_CONFIG = "/api/amplify-config"
API_AUTH_LOGIN_PROFILE = "/auth/loginProfile/{userId}"
API_ASSETS = "/assets"
API_DATABASE_ASSETS = "/database/{databaseId}/assets"
API_DATABASE_ASSET = "/database/{databaseId}/assets/{assetId}"
API_UPLOADS = "/uploads"
API_UPLOADS_COMPLETE = "/uploads/{uploadId}/complete"
API_UPLOAD_STATUS = "/uploads/{uploadId}"
# Resumable upload sessions (backend/backend/handlers/assets/uploadSessionService.py, #1528). Cancel
# and skip-file are POST actions: there is no DELETE under /uploads/sessions.
API_UPLOAD_SESSIONS = "/uploads/sessions"
API_UPLOAD_SESSION = "/uploads/sessions/{uploadId}"
API_UPLOAD_SESSION_FILES = "/uploads/sessions/{uploadId}/files"
API_UPLOAD_SESSION_FILES_COMPLETE = "/uploads/sessions/{uploadId}/files/complete"
API_UPLOAD_SESSION_FILE_PART_URLS = "/uploads/sessions/{uploadId}/files/{fileId}/parts/urls"
API_UPLOAD_SESSION_FILE_COMPLETE = "/uploads/sessions/{uploadId}/files/{fileId}/complete"
API_UPLOAD_SESSION_FILE_SKIP = "/uploads/sessions/{uploadId}/files/{fileId}/skip"
API_UPLOAD_SESSION_PART_URLS = "/uploads/sessions/{uploadId}/parts/urls"
API_UPLOAD_SESSION_COMPLETE = "/uploads/sessions/{uploadId}/complete"
API_UPLOAD_SESSION_CANCEL = "/uploads/sessions/{uploadId}/cancel"

# File Management API Endpoints
API_CREATE_FOLDER = "/database/{databaseId}/assets/{assetId}/createFolder"
API_LIST_FILES = "/database/{databaseId}/assets/{assetId}/listFiles"
API_FILE_INFO = "/database/{databaseId}/assets/{assetId}/fileInfo"
API_MOVE_FILE = "/database/{databaseId}/assets/{assetId}/moveFile"
API_COPY_FILE = "/database/{databaseId}/assets/{assetId}/copyFile"
API_ARCHIVE_FILE = "/database/{databaseId}/assets/{assetId}/archiveFile"
API_UNARCHIVE_FILE = "/database/{databaseId}/assets/{assetId}/unarchiveFile"
API_DELETE_ASSET_PREVIEW = "/database/{databaseId}/assets/{assetId}/deleteAssetPreview"
API_DELETE_AUXILIARY_PREVIEW = "/database/{databaseId}/assets/{assetId}/deleteAuxiliaryPreviewAssetFiles"
API_DELETE_FILE = "/database/{databaseId}/assets/{assetId}/deleteFile"
API_REVERT_FILE_VERSION = "/database/{databaseId}/assets/{assetId}/revertFileVersion/{versionId}"
API_SET_PRIMARY_FILE = "/database/{databaseId}/assets/{assetId}/setPrimaryFile"

# Asset Management API Endpoints
API_ARCHIVE_ASSET = "/database/{databaseId}/assets/{assetId}/archiveAsset"
API_UNARCHIVE_ASSET = "/database/{databaseId}/assets/{assetId}/unarchiveAsset"
API_DELETE_ASSET = "/database/{databaseId}/assets/{assetId}/deleteAsset"
API_DOWNLOAD_ASSET = "/database/{databaseId}/assets/{assetId}/download"
API_ASSET_EXPORT = "/database/{databaseId}/assets/{assetId}/export"
API_GET_ASSET_HISTORY = "/database/{databaseId}/assets/{assetId}/assetHistory"

# Download as Zip (prepared downloads) API Endpoints
# A job belongs to the user who created it. The asset route carries POST (create) and GET (the
# caller's jobs for that asset); the request route carries GET (one job) and DELETE, which CANCELS a
# job that is still queued or running and DELETES one that has finished. The /url route issues a
# short-lived presigned URL for a finished archive. Every route answers 404 with
# ZIP_DOWNLOADS_DISABLED_API_MESSAGE while the deployment's app.pipelines.useZipDownloads is disabled.
API_ZIP_DOWNLOADS_ASSET = "/database/{databaseId}/assets/{assetId}/download/zip"
API_ZIP_DOWNLOADS_ASSET_REQUEST = "/database/{databaseId}/assets/{assetId}/download/zip/{requestId}"
API_ZIP_DOWNLOADS_ASSET_REQUEST_URL = (
    "/database/{databaseId}/assets/{assetId}/download/zip/{requestId}/url"
)
API_ZIP_DOWNLOADS_GLOBAL = "/download/zip"
API_ZIP_DOWNLOADS_ASSET_ALL_USERS = "/database/{databaseId}/assets/{assetId}/download/zip-all-users"

# Asset Version API Endpoints
API_CREATE_ASSET_VERSION = "/database/{databaseId}/assets/{assetId}/createVersion"
API_REVERT_ASSET_VERSION = "/database/{databaseId}/assets/{assetId}/revertAssetVersion/{assetVersionId}"
API_GET_ASSET_VERSIONS = "/database/{databaseId}/assets/{assetId}/getVersions"
API_GET_ASSET_VERSION = "/database/{databaseId}/assets/{assetId}/getVersion/{assetVersionId}"
API_ASSET_VERSION_BY_ID = "/database/{databaseId}/assets/{assetId}/assetversions/{assetVersionId}"
API_ASSET_VERSION_ARCHIVE = "/database/{databaseId}/assets/{assetId}/assetversions/{assetVersionId}/archive"
API_ASSET_VERSION_UNARCHIVE = "/database/{databaseId}/assets/{assetId}/assetversions/{assetVersionId}/unarchive"

# Database Management API Endpoints
API_DATABASE = "/database"
API_DATABASE_BY_ID = "/database/{databaseId}"
API_BUCKETS = "/buckets"
# GET /buckets query parameter that also lists registrations that left the configuration
BUCKET_QUERY_SHOW_DISCONNECTED = "showDisconnected"
# GET /buckets query parameter that lists every readable registration whatever its status (a superset of
# showDisconnected: also the run-time registrations that are pending or disabled)
BUCKET_QUERY_SHOW_INACTIVE = "showInactive"
# bucketStatus / status value of a registration that is in the configuration
BUCKET_STATUS_ACTIVE = "active"

# Asset buckets registered at run time (backend handlers/buckets/bucketService.py). The routes exist only
# when app.assetBuckets.runtimeRegistration.enabled is true (FEATURE_RUNTIMEBUCKETS below).
API_BUCKETS_REGISTER = "/buckets/register"
API_BUCKET_BY_ID = "/buckets/{bucketId}"
API_BUCKET_VALIDATE = "/buckets/{bucketId}/validate"
# The bucket policy, key-policy statements, EventBridge step and CORS rule a run-time registration needs
# (`bucket access-policy`; the route needs bucket PUT on the registration).
API_BUCKET_ACCESS_POLICY = "/buckets/{bucketId}/accessPolicy"
# The status values PUT /buckets/{bucketId} accepts (`bucket enable` / `bucket disable`).
BUCKET_STATUS_DISABLED = "disabled"
# The status of a run-time registration that was never enabled (a new or revived one, or one whose settings
# changed); with "disabled", the statuses `bucket enable` turns on.
BUCKET_STATUS_PENDING = "pending"
# The `state` of a registration's latest validation run (GET /buckets/{bucketId} `validation`).
BUCKET_VALIDATION_RUNNING = "running"
BUCKET_VALIDATION_PASSED = "passed"
BUCKET_VALIDATION_FAILED = "failed"
# `bucket validate --wait` reads the registration every few seconds until its run ends. A run takes up to
# about two minutes (its slowest check waits up to 90 seconds for the test object's event).
BUCKET_VALIDATION_POLL_INTERVAL_SECONDS = 5
DEFAULT_BUCKET_VALIDATION_WAIT_TIMEOUT = 300
MAX_BUCKET_VALIDATION_WAIT_TIMEOUT = 1800
# The `action` of DELETE /buckets/{bucketId}: a registration that was never active is removed; one that
# was active is kept as disconnected, so its databases and assets still resolve.
BUCKET_DELETE_ACTION_REMOVED = "removed"
BUCKET_DELETE_ACTION_DISCONNECTED = "disconnected"
# The text the bucket registration commands and the MCP bucket tools answer when the deployment's feature
# list lacks RUNTIMEBUCKETS (the routes are not deployed).
RUNTIME_BUCKETS_DISABLED_MESSAGE = (
    "Run-time bucket registration is not enabled on this deployment "
    "(app.assetBuckets.runtimeRegistration.enabled is false)")
# The `/secure-config` field a deployment of VAMS 2.8.0 or later answers whether or not the switch is on (the
# Regions a run-time bucket may be in, [] with the switch off). The sign-in records whether the answer had it,
# so a `bucket` command tells a deployment of an earlier version from one with the switch off.
SECURE_CONFIG_RUNTIME_BUCKET_REGIONS = "runtimeBucketRegions"
# The `bucket` commands' text when the deployment's /secure-config answer had no run-time bucket field.
RUNTIME_BUCKETS_UNSUPPORTED_MESSAGE = (
    "Run-time bucket registration is not available on this deployment: its VAMS version does not support it "
    "(run-time registration needs VAMS 2.8.0 or later)")
# The `bucket` commands' text when the profile was signed in by a CLI that did not record that field.
RUNTIME_BUCKETS_DISABLED_OR_UNSUPPORTED_MESSAGE = (
    "Run-time bucket registration is not enabled on this deployment: "
    "app.assetBuckets.runtimeRegistration.enabled is false, or its VAMS version is earlier than 2.8.0. "
    "Sign in again so the CLI can tell which.")
# A bucket registration route answered as one the deployment does not have, although the profile's feature
# list named RUNTIMEBUCKETS: the switch was turned off (or the deployment changed) after the sign-in.
RUNTIME_BUCKETS_UNAVAILABLE_MESSAGE = (
    "Run-time bucket registration is not available on this deployment. Sign in again to refresh the "
    "feature list.")
# Fragments of the API's fixed 409 reasons (backend handlers/buckets/bucketService.py MSG_NOT_VALIDATED,
# MSG_ENABLE_VALIDATION_RUNNING and MSG_DELETE_ACTIVE) that add a next-step hint to `bucket enable` and
# `bucket delete`, matched in lower case.
# backend/tests/handlers/buckets/test_cli_refusal_fragments.py holds each to the backend's message.
BUCKET_NOT_VALIDATED_FRAGMENT = "validate this registration"
BUCKET_ENABLE_VALIDATION_RUNNING_FRAGMENT = "a validation of this registration is running"
BUCKET_DELETE_ACTIVE_FRAGMENT = "disable this registration before deleting it"
# The `result` of a validation check (GET /buckets/{bucketId} `validation.checks`). A check that did not run
# because an earlier check failed answers `notRun`; a server from before that value answers it as `fail` with
# the fixed reason below, which the CLI reads as not run too. Only `fail` fails a run.
BUCKET_CHECK_PASS = "pass"
BUCKET_CHECK_FAIL = "fail"
BUCKET_CHECK_WARN = "warn"
BUCKET_CHECK_NOT_RUN = "notRun"
BUCKET_CHECK_NOT_RUN_REASON = "Not run because an earlier check failed"
# What a bucket needs to pass each validation check, printed under a failed or warned check by `bucket validate
# --wait` and `bucket get` ("To pass: ..."). The same texts as the web report's information controls (web
# src/features/buckets/constants.ts CHECK_HELP toPass); the external bucket guide's check table says it at more
# length. backend/tests/handlers/buckets/test_cli_check_texts.py holds one entry to every check id the backend
# defines, and each text to the web's.
BUCKET_CHECK_TO_PASS = {
    "start": (
        "Run the validation again. The bucket was not checked."
    ),
    "ownerAndRegion": (
        "Register a bucket of the deployment's account with its real Region, and apply the registration's "
        "access policy: its VamsValidationInspect statement lets VAMS read the bucket's settings. A bucket of "
        "another account cannot be registered at run time; add it to the deployment configuration."
    ),
    "versioning": (
        "Turn on Bucket Versioning in the bucket's Properties in the Amazon S3 console."
    ),
    "encryption": (
        "Set Default encryption in the bucket's Properties. For a customer managed KMS key, enter its ARN as "
        "the registration's KMS key (Edit settings, or vamscli bucket update --bucket-kms-key-arn) and add "
        "the access policy's key-policy statements to the key's policy."
    ),
    "notPublic": (
        "Remove the bucket policy statements that allow every principal without a narrowing condition, and "
        "keep Block Public Access on in the bucket's Permissions."
    ),
    "layout": (
        "Register an empty prefix. For a prefix that already holds files, delete this registration and "
        "register it again with the files' layout given explicitly (vamscli bucket register --asset-layout). "
        "Listing the prefix needs the access policy's VamsList statement."
    ),
    "probeReadWrite": (
        "Apply the registration's access policy: VamsWriteObjects, VamsReadObjects and VamsList in the bucket "
        "policy, and VamsKeyWrite and VamsKeyRead in the key policy of a customer managed key. A bucket with "
        "an Object Lock default retention cannot be registered at run time."
    ),
    "prefixScope": (
        "Allow listing only under the registered prefix, as the access policy's VamsList statement does, and "
        "remove any broader list permission the deployment's roles get from the bucket policy."
    ),
    "canaryDenied": (
        "Remove bucket policy and key policy statements that allow every principal of the account. Grant "
        "access by the deployment's access tags, as the access policy does."
    ),
    "events": (
        "Turn on Amazon EventBridge in the bucket's Properties, Event notifications. For a bucket in another "
        "Region, that Region must be listed in the deployment's app.assetBuckets.runtimeRegistration.regions."
    ),
    "cors": (
        "Add the CORS rule of the external bucket setup guide in the bucket's Permissions, Cross-origin "
        "resource sharing (CORS), with the web app's address as an allowed origin."
    ),
    "location": (
        "Register a prefix that does not overlap another registration of the bucket, or another bucket. A "
        "location in the deployment configuration is managed there."
    ),
    "accessLogging": (
        "Turn on Server access logging in the bucket's Properties."
    ),
    "bucketPolicy": (
        "Apply the registration's access policy as generated (Access policy in Bucket Management, or vamscli "
        "bucket access-policy)."
    ),
    "run": (
        "Run the validation again."
    ),
}

# Tag Management API Endpoints
API_TAGS = "/tags"
API_TAG_DELETE = "/tags/{tagId}"
API_TAG_TYPES = "/tag-types"
API_TAG_TYPE_DELETE = "/tag-types/{tagTypeId}"

# Asset Links API Endpoints
API_ASSET_LINKS = "/asset-links"
API_ASSET_LINKS_SINGLE = "/asset-links/single/{assetLinkId}"
API_ASSET_LINKS_UPDATE = "/asset-links/{assetLinkId}"
API_ASSET_LINKS_DELETE = "/asset-links/{assetLinkId}"
API_ASSET_LINKS_FOR_ASSET = "/database/{databaseId}/assets/{assetId}/asset-links"

# Asset Links Metadata API Endpoints (New unified API)
# One collection route carrying all four verbs; an individual key is addressed in the request body
# (`metadata` entries to upsert, `metadataKeys` to delete), not in the path.
API_ASSET_LINK_METADATA = "/asset-links/{assetLinkId}/metadata"

# Metadata API Endpoints (New unified API)
API_ASSET_METADATA = "/database/{databaseId}/assets/{assetId}/metadata"
API_FILE_METADATA = "/database/{databaseId}/assets/{assetId}/metadata/file"
API_DATABASE_METADATA = "/database/{databaseId}/metadata"

# Comments API Endpoints
# An asset's comments are addressed by its database and asset id; a comment by its own id. The asset
# version a comment is about is a query filter on the listing and a body field on create.
API_COMMENTS_ASSET = "/comments/database/{databaseId}/assets/{assetId}"
API_COMMENTS_ASSET_COMMENT = "/comments/database/{databaseId}/assets/{assetId}/{commentId}"

# Subscription API Endpoints
# Every subscription route acts only for the caller: POST /subscriptions subscribes the caller,
# DELETE /unsubscribe removes the caller's own entry, and PUT and DELETE /subscriptions are refused
# (403) for every caller. Every write and the check name the asset's database (databaseId) in the body.
API_SUBSCRIPTIONS = "/subscriptions"
API_CHECK_SUBSCRIPTION = "/check-subscription"
API_UNSUBSCRIBE = "/unsubscribe"

# The only eventName and entityName the subscription endpoints accept; both are validated against
# a fixed list server-side, and /check-subscription hard-codes this pair.
SUBSCRIPTION_EVENT_ASSET_VERSION_CHANGE = "Asset Version Change"
SUBSCRIPTION_ENTITY_ASSET = "Asset"

# Cognito User Management API Endpoints
API_COGNITO_USERS = "/user/cognito"
API_COGNITO_USER_BY_ID = "/user/cognito/{userId}"
API_COGNITO_USER_RESET_PASSWORD = "/user/cognito/{userId}/resetPassword"

# Role Management API Endpoints
API_ROLES = "/roles"
API_ROLE_BY_ID = "/roles/{roleId}"

# Constraint Management API Endpoints
API_CONSTRAINTS = "/auth/constraints"
API_CONSTRAINT_BY_ID = "/auth/constraints/{constraintId}"
API_CONSTRAINTS_TEMPLATE_IMPORT = "/auth/constraintsTemplateImport"
API_AUTH_CONSTRAINT_PERMISSION_OBJECTS = "/auth/constraints/permissionObjects"

# Auth Routes API Endpoints
API_AUTH_ROUTES_API = "/auth/routes/api"
API_AUTH_ROUTES_API_ALLOWED = "/auth/routes/api/allowed"

# API Key Management API Endpoints
API_AUTH_API_KEYS = "/auth/api-keys"
API_AUTH_API_KEY = "/auth/api-keys/{apiKeyId}"
# User-level (self-service) API key endpoints: scoped to the requesting
# user's own keys; expiration required
API_AUTH_USER_API_KEYS = "/auth/user/api-keys"
API_AUTH_USER_API_KEY = "/auth/user/api-keys/{apiKeyId}"

# User Role Management API Endpoints
API_USER_ROLES = "/user-roles"

# Legacy Metadata API Endpoints (deprecated)
API_METADATA = "/database/{databaseId}/assets/{assetId}/metadata"

# Metadata Schema API Endpoints
# A database's schemas are read from the collection route with a databaseId filter; the API defines
# no path-scoped /metadataschema/{databaseId} variant. The collection route also carries POST
# (create) and PUT (update, keyed on a metadataSchemaId in the body), so those share this constant.
API_METADATA_SCHEMA_LIST = "/metadataschema"  # GET with filters, POST create, PUT update
API_METADATA_SCHEMA_BY_ID = "/database/{databaseId}/metadataSchema/{metadataSchemaId}"  # GET, DELETE

# Search API Endpoints
API_SEARCH = "/search"
API_SEARCH_SIMPLE = "/search/simple"
API_SEARCH_MAPPING = "/search"
API_SEARCH_NLP = "/search/nlp"

# Pipeline API Endpoints
API_PIPELINES = "/pipelines"
API_DATABASE_PIPELINES = "/database/{databaseId}/pipelines"
API_DATABASE_PIPELINE = "/database/{databaseId}/pipelines/{pipelineId}"
API_PIPELINE_TEMPLATES = "/database/{databaseId}/pipelines/{pipelineId}/templates"
API_PIPELINE_TEMPLATE = "/database/{databaseId}/pipelines/{pipelineId}/templates/{templateId}"
API_PIPELINE_TEMPLATE_TAG_SCHEMA = (
    "/database/{databaseId}/pipelines/{pipelineId}/templates/{templateId}/tagSchema"
)

# Workflow API Endpoints
API_WORKFLOWS = "/workflows"
API_DATABASE_WORKFLOWS = "/database/{databaseId}/workflows"
API_DATABASE_WORKFLOW = "/database/{databaseId}/workflows/{workflowId}"
API_WORKFLOW_TRIGGERS = "/database/{databaseId}/workflows/{workflowId}/triggers"
API_WORKFLOW_TRIGGER = "/database/{databaseId}/workflows/{workflowId}/triggers/{triggerType}"

# uploadSession workflow trigger (starts a workflow once when an upload session completes).
WORKFLOW_TRIGGER_TYPE_UPLOAD_SESSION = "uploadSession"
UPLOAD_SESSION_TRIGGER_FILE_MATCH_MODES = ("any", "all")
UPLOAD_SESSION_TRIGGER_OUTCOMES = ("any", "completed", "completedWithSkips")
# Largest count or byte limit the API accepts (2**53 - 1, the largest integer a JSON client holds exactly).
UPLOAD_SESSION_TRIGGER_MAX_LIMIT = 9007199254740991

# Workflow execution API Endpoints
# Asset-scoped execution list (kept for per-asset history views).
API_WORKFLOW_EXECUTIONS = "/database/{databaseId}/assets/{assetId}/workflows/executions"
# Asset-less multi-file execute (path uses workflowDatabaseId, not databaseId).
API_EXECUTE_WORKFLOW = "/workflows/{workflowDatabaseId}/{workflowId}/execute"
# Execution operations (keyed on executionId; executions may span multiple assets).
API_WORKFLOW_EXECUTIONS_GLOBAL = "/workflows/executions"
# Workflow execution queue status: aggregate figures per lane (app.workflows.executionQueue).
API_WORKFLOW_EXECUTIONS_QUEUE = "/workflows/executions/queue"
API_WORKFLOW_EXECUTION = "/workflows/executions/{executionId}"
API_WORKFLOW_EXECUTION_DETAILS = "/workflows/executions/{executionId}/details"
API_WORKFLOW_EXECUTION_DETAILS_METADATA = "/workflows/executions/{executionId}/details/metadata"
API_WORKFLOW_EXECUTION_DETAILS_FILES = "/workflows/executions/{executionId}/details/files"
API_WORKFLOW_EXECUTION_DETAILS_RESULTS = "/workflows/executions/{executionId}/details/results"
API_WORKFLOW_EXECUTION_LOGS = "/workflows/executions/{executionId}/logs"
API_WORKFLOW_EXECUTION_RERUN = "/workflows/executions/{executionId}/rerun"
API_WORKFLOW_EXECUTION_PERMANENT = "/workflows/executions/{executionId}/permanent"

# Compliance API Endpoints
# Schema registry: the collection route lists (GET) and registers (POST); the named route reads
# (GET), writes a new version (PUT) and removes an unbound schema (DELETE).
API_COMPLIANCE_SCHEMAS = "/compliance/schemas"
API_COMPLIANCE_SCHEMA_BY_NAME = "/compliance/schemas/{schemaName}"
# Schema bindings: the database route reads the binding and its asset overrides (GET), binds (PUT)
# and unbinds (DELETE); the asset route binds an override (PUT) and removes it (DELETE).
API_COMPLIANCE_BIND_DATABASE = "/compliance/bind/{databaseId}"
API_COMPLIANCE_BIND_ASSET = "/compliance/bind/{databaseId}/{assetId}"
# Evaluation: evaluate one asset (POST); sweep re-evaluates every asset bound to a schema (POST);
# the evaluations route is an asset's evaluation history (GET).
API_COMPLIANCE_EVALUATE_ASSET = "/compliance/evaluate/{databaseId}/{assetId}"
API_COMPLIANCE_EVALUATE_DATABASE = "/compliance/evaluate/{databaseId}"
API_COMPLIANCE_SWEEP_SCHEMA = "/compliance/sweep/{schemaName}"
API_COMPLIANCE_EVALUATIONS_ASSET = "/compliance/evaluations/{databaseId}/{assetId}"
# Compliance state: one asset's record, and the per-database summary with every tracked asset.
API_COMPLIANCE_STATE_ASSET = "/compliance/state/{databaseId}/{assetId}"
API_COMPLIANCE_STATE_DATABASE = "/compliance/state/{databaseId}"
# Quarantine: the listing, and the release / exception actions on one quarantined asset.
API_COMPLIANCE_QUARANTINE = "/compliance/quarantine"
API_COMPLIANCE_QUARANTINE_RELEASE = "/compliance/quarantine/{databaseId}/{assetId}/release"
API_COMPLIANCE_QUARANTINE_EXCEPTION = "/compliance/quarantine/{databaseId}/{assetId}/exception"
# Cascades: the collection lists pending cascades (GET) and creates one (POST); the id route reads
# one (GET); approve / reject act on a pending cascade (POST).
API_COMPLIANCE_CASCADES = "/compliance/cascades"
API_COMPLIANCE_CASCADE_BY_ID = "/compliance/cascades/{cascadeId}"
API_COMPLIANCE_CASCADE_APPROVE = "/compliance/cascades/{cascadeId}/approve"
API_COMPLIANCE_CASCADE_REJECT = "/compliance/cascades/{cascadeId}/reject"
# Audit trail: the global listing (filterable by eventType) and one asset's history.
API_COMPLIANCE_AUDIT = "/compliance/audit"
API_COMPLIANCE_AUDIT_ASSET = "/compliance/audit/{databaseId}/{assetId}"

# Audit log search (core feature behind the AUDITLOGSEARCH switch, off in the EU Sovereign
# template): the groups the caller may search, a search (POST starts it and answers a handle, GET
# reads or long-polls it, DELETE stops it) and its export.
API_AUDIT_LOG_GROUPS = "/audit/log-groups"
API_AUDIT_QUERIES = "/audit/queries"
API_AUDIT_QUERY = "/audit/queries/{queryId}"
API_AUDIT_QUERY_EXPORT = "/audit/queries/{queryId}/export"

# Defaults of the server's limits, used only to refuse an obviously bad value early. The operator can
# configure the contains limits (up to 5 terms of 128 characters), so the CLI and the MCP tools read
# them from `audit groups` (utils/audit_search.get_contains_limits) and fall back to these when that
# read fails. The server stays authoritative.
AUDIT_LONG_POLL_WAIT_SECONDS = 20
AUDIT_MIN_POLL_GAP_SECONDS = 0.25
AUDIT_MAX_POLL_GAP_SECONDS = 30
AUDIT_NETWORK_RETRIES = 3
# The server's search deadline is 5 minutes by default (queryDeadlineSeconds); the client gives up a
# little after the longest deadline it allows.
AUDIT_DEFAULT_WAIT_TIMEOUT_SECONDS = 360
AUDIT_DEFAULT_PAGE_SIZE = 100
AUDIT_MAX_PAGE_SIZE = 500
AUDIT_DEFAULT_MAX_ROWS = 1000
AUDIT_MAX_FILTER_VALUES = 20
AUDIT_MAX_CONTAINS_TERMS = 3
AUDIT_CONTAINS_MIN_LENGTH = 3
AUDIT_CONTAINS_MAX_LENGTH = 64
AUDIT_CONTAINS_ALLOWED_PATTERN = r"[A-Za-z0-9 ._:@+/-]+"
AUDIT_EXPORT_FORMATS = ("csv", "ndjson")
AUDIT_SORT_ORDERS = ("asc", "desc")
AUDIT_OUTCOMES = ("success", "failed", "denied")
AUDIT_DEFAULT_WINDOW = "24h"
AUDIT_FINAL_STATUSES = ("Complete", "Failed", "Cancelled", "Timeout")

# The audit routes page on `maxItems` (alias `limit`) + `startingToken`, returning a `NextToken`;
# the handler applies the default when the request names no page size and clamps larger values to
# the cap.
COMPLIANCE_AUDIT_DEFAULT_LIMIT = 100
MAX_COMPLIANCE_AUDIT_PAGE_SIZE = 200
# A database binding change (bind, change, removal) is applied to the asset records in the
# background; the request answers 202 with its `apply`, and the binding read reports its status:
# `applying`, `stalled` (no progress for a while; the same command resumes it), `applied` or
# `failed`. `compliance bind/unbind --wait` reads the binding with these delays (seconds, the last
# one repeating) until the change ends, for at most the wait timeout.
COMPLIANCE_BINDING_APPLY_APPLYING = "applying"
COMPLIANCE_BINDING_APPLY_STALLED = "stalled"
COMPLIANCE_BINDING_APPLY_APPLIED = "applied"
COMPLIANCE_BINDING_APPLY_FAILED = "failed"
COMPLIANCE_BINDING_APPLY_POLL_DELAYS = (2, 3, 5, 8, 10, 15)
# The reason the API records on a change whose database was deleted while it was applied
# (backend complianceBindingApply.FAILED_DATABASE_DELETED). When the database is gone during
# `--wait`, the binding read answers not found; the change has failed, and the wait reports it
# with this reason.
COMPLIANCE_BINDING_APPLY_DATABASE_DELETED_REASON = (
    "The database was deleted while the binding was being applied")
DEFAULT_COMPLIANCE_BINDING_WAIT_TIMEOUT = 900
MAX_COMPLIANCE_BINDING_WAIT_TIMEOUT = 86400
# The evaluation-history route pages on `maxItems` (its page size) + `startingToken`, returning a
# `NextToken`; the handler applies the default when none is given and clamps larger values to the cap.
DEFAULT_COMPLIANCE_EVALUATIONS_PAGE_SIZE = 50
MAX_COMPLIANCE_EVALUATIONS_PAGE_SIZE = 200
# The database overview, the quarantine listing and the bindings route page their list field
# (`assets`, `quarantinedAssets`, `assetOverrides`) on `maxItems` + `startingToken` the same way;
# the overview's `summary`/`totalAssets` and the bindings' `assetOverrideCount` still cover the
# full set.
DEFAULT_COMPLIANCE_LIST_PAGE_SIZE = 100
MAX_COMPLIANCE_LIST_PAGE_SIZE = 500
# The overview, quarantine, cascade and audit listings filter on the server and cap a page at 200.
MAX_COMPLIANCE_LISTING_PAGE_SIZE = 200

# Workflow execution list page-size cap (Step Functions throttling on the asset-scoped list).
MAX_WORKFLOW_EXECUTION_PAGE_SIZE = 50
# Global execution list page-size cap (the handler clamps larger values to this).
MAX_GLOBAL_EXECUTION_PAGE_SIZE = 100
# Page ceiling for --auto-paginate on the execution list (rows are filtered after the page limit).
MAX_EXECUTION_AUTO_PAGINATE_PAGES = 200
# Query parameter both execution lists accept to include runs of system workflows, which they hide by
# default (shown by default only when the list is scoped to one system workflow). Mirrors
# INCLUDE_SYSTEM_PARAM in backend/backend/handlers/workflows/executionService.py.
EXECUTION_LIST_INCLUDE_SYSTEM_PARAM = "includeSystem"
# Paged execution-detail metadata: the collections the endpoint serves, and its page-size cap
# (the handler clamps larger values rather than rejecting them).
EXECUTION_DETAIL_METADATA_COLLECTIONS = ('input', 'inputDatabase', 'output')
MAX_EXECUTION_DETAIL_METADATA_PAGE_SIZE = 500
# Paged execution-detail FILES: the collections the endpoint serves (no inputDatabase — that split is
# metadata-only). The page-size cap is shared with the metadata read.
EXECUTION_DETAIL_FILE_COLLECTIONS = ('input', 'output')

# Upload Configuration
DEFAULT_CHUNK_SIZE_SMALL = 150 * 1024 * 1024  # 150MB
DEFAULT_CHUNK_SIZE_LARGE = 1024 * 1024 * 1024  # 1GB
MAX_FILE_SIZE_SMALL_CHUNKS = 15 * 1024 * 1024 * 1024  # 15GB
MAX_SEQUENCE_SIZE = 3 * 1024 * 1024 * 1024  # 3GB
MAX_PREVIEW_FILE_SIZE = 5 * 1024 * 1024  # 5 MiB; a preview of exactly this size is accepted, as the API does
DEFAULT_PARALLEL_UPLOADS = 10
DEFAULT_RETRY_ATTEMPTS = 3
# Resumable upload sessions, client side. The server's limits (`uploadSessionLimits` in /secure-config,
# `limits` in the create-session response) replace these at run time; these are the answers when a
# deployment advertises none.
UPLOAD_SESSION_DEFAULT_LIMITS = {
    "maxFilesPerRegisterCall": 100,
    "maxUrlsPerCall": 500,
    "maxFilesPerBatchComplete": 100,
    "fileListMaxPageSize": 500,
    "clientRequestsPerSecond": 5,
    "minPartSizeBytes": 5 * 1024 * 1024,
    "maxPartsPerFile": 10000,
}
UPLOAD_SESSION_MAX_PART_SIZE_BYTES = 5 * 1024 * 1024 * 1024
UPLOAD_SESSION_SLOW_NETWORK_PART_SIZE_BYTES = 16 * 1024 * 1024
UPLOAD_SESSION_SLOW_NETWORK_PARALLEL = 3
UPLOAD_SESSION_SLOW_NETWORK_EXTRA_RETRIES = 3
UPLOAD_SESSION_PART_TIMEOUT_SECONDS = 900
UPLOAD_SESSION_SLOW_PART_TIMEOUT_SECONDS = 3600
UPLOAD_SESSION_CHECKSUM_VERIFY = "SHA-256"
UPLOAD_SESSION_API_RETRIES = 8
UPLOAD_SESSION_DEFAULT_RETRY_AFTER_SECONDS = 2
UPLOAD_SESSION_JOURNAL_DIR_NAME = "upload-sessions"
UPLOAD_SESSION_JOURNAL_VERSION = 1
# `failure_class` of an upload that stopped but can be resumed (`--json-output` field, additive).
FAILURE_CLASS_AUTH = "auth"
FAILURE_CLASS_NETWORK = "network"
FAILURE_CLASS_EXPIRED = "expired"
FAILURE_CLASS_CHANGED_FILE = "changed_file"
UPLOAD_FAILURE_CLASSES = (FAILURE_CLASS_AUTH, FAILURE_CLASS_NETWORK, FAILURE_CLASS_EXPIRED,
                          FAILURE_CLASS_CHANGED_FILE)
# Session states (mirror backend/backend/common/uploadSessions.py).
UPLOAD_SESSION_STATES = ("OPEN", "COMPLETING", "COMPLETED", "COMPLETED_WITH_ERRORS", "FAILED",
                         "CANCELLED", "EXPIRING", "EXPIRED")
UPLOAD_SESSION_FINAL_STATES = ("COMPLETED", "COMPLETED_WITH_ERRORS", "FAILED", "CANCELLED", "EXPIRED")
# Where a session id and a file id must match before they reach a path or a URL.
UPLOAD_SESSION_ID_PATTERN = r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"

# How long `file upload --wait-async` waits for files over 1 GiB to be ingested.
DEFAULT_ASYNC_INGESTION_TIMEOUT_SECONDS = 3600

# Upload limits. MAX_PART_SIZE and MAX_UPLOADS_PER_USER_PER_MINUTE are Amazon S3 and backend
# limits. The other three are this client's own batch sizes: each stays within the backend's
# per-request caps (MAX_FILES_PER_UPLOAD_REQUEST, MAX_PARTS_PER_FILE and
# MAX_TOTAL_PARTS_PER_UPLOAD_REQUEST in backend/backend/models/assetsV3.py). One file is
# initialized in one request, so MAX_PARTS_PER_FILE also bounds the largest file (1,000 parts
# of DEFAULT_CHUNK_SIZE_LARGE).
MAX_FILES_PER_REQUEST = 50  # Maximum files per upload request
MAX_TOTAL_PARTS_PER_REQUEST = 1000  # Maximum total parts across all files in one request
MAX_PARTS_PER_FILE = 1000  # Maximum parts per individual file
MAX_PART_SIZE = 5 * 1024 * 1024 * 1024  # 5GB maximum part size (S3 limit)
MAX_UPLOADS_PER_USER_PER_MINUTE = 20  # Rate limit for upload initialization

# Download Configuration
DEFAULT_PARALLEL_DOWNLOADS = 5
DEFAULT_DOWNLOAD_RETRY_ATTEMPTS = 3
DEFAULT_DOWNLOAD_TIMEOUT = 300  # 5 minutes per file
MAX_DOWNLOAD_KEYS_PER_REQUEST = 1500  # Backend cap per bulk presigned-URL request

# Asset Export Configuration. Both pairs mirror the backend request model
# (backend/backend/models/assetExport.py); the file budget bounds one page, not the export.
DEFAULT_EXPORT_MAX_ASSETS = 100
MAX_EXPORT_MAX_ASSETS = 1000
DEFAULT_EXPORT_MAX_FILES = 2000
MAX_EXPORT_MAX_FILES = 10000

# Sync Configuration
DEFAULT_IGNORE_FILE_NAME = ".vamsignore"
SYNC_MTIME_TOLERANCE_SECONDS = 2  # Filesystem timestamp granularity tolerance (FAT32 = 2s)

# File Extensions
# Mirrors ALLOWED_PREVIEW_FILE_EXTENSIONS in backend/backend/common/s3PathPatterns.py
# (tests/test_preview_extensions_contract.py checks it). .tga/.tif/.tiff are not previews of their own.
ALLOWED_PREVIEW_EXTENSIONS = ['.png', '.jpg', '.jpeg', '.svg', '.gif', '.webp', '.bmp']

# Profile Configuration
PROFILE_DIR_NAME = "vamscli"
PROFILES_SUBDIR = "profiles"
ACTIVE_PROFILE_FILE = "active_profile.json"
CONFIG_FILE_NAME = "config.json"
AUTH_FILE_NAME = "auth_profile.json"
CREDENTIALS_FILE_NAME = "credentials.json"
DEFAULT_PROFILE_NAME = "default"

# Logging Configuration
LOG_DIR_NAME = "logs"
LOG_FILE_NAME = "vamscli.log"
LOG_MAX_BYTES = 10 * 1024 * 1024  # 10MB
LOG_BACKUP_COUNT = 5
LOG_FORMAT = "[%(asctime)s] [%(levelname)s] [%(profile)s] [%(command)s] %(message)s"
LOG_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

# Profile validation
PROFILE_NAME_MIN_LENGTH = 3
PROFILE_NAME_MAX_LENGTH = 50
RESERVED_PROFILE_NAMES = ["help", "version", "list"]

# Authentication and API Configuration
# Seconds to wait for the TCP connection to the API Gateway endpoint.
DEFAULT_TIMEOUT = 30
# Seconds to wait between bytes of a response. Sized above API_GATEWAY_MAX_TIMEOUT_SECONDS (300, the
# ceiling getConfig() allows for app.api.apiGatewayRest.apiGatewayTimeoutTime), so a deployment that
# raised its integration timeout is never cut off by the client while a stalled or black-holed socket
# still ends rather than hanging the command forever.
DEFAULT_READ_TIMEOUT = 310
MAX_AUTH_RETRIES = 3
# The oldest VAMS API this CLI supports. 2.7 moved the comment and subscription routes to database-scoped
# paths with no alias, so a 2.6.x API cannot serve this CLI's comment, subscription and upload-status calls.
MINIMUM_API_VERSION = "2.7"
API_LOGIN_PROFILE = "/auth/loginProfile"
API_SECURE_CONFIG = "/secure-config"

# Retry Configuration for 429 Throttling
DEFAULT_MAX_RETRY_ATTEMPTS = 5
DEFAULT_INITIAL_RETRY_DELAY = 1.0
DEFAULT_MAX_RETRY_DELAY = 60.0
DEFAULT_RETRY_BACKOFF_MULTIPLIER = 2.0
DEFAULT_RETRY_JITTER = 0.1

# Feature Switch Constants
# One per member of VAMS_APP_FEATURES (infra/common/vamsAppFeatures.ts), which is what a deployment
# publishes through /secure-config. A missing member is a gate the CLI cannot name. The add-on
# switches (ADDON_APP_FEATURES) are declared in vamscli/addon_constants.py and re-exported above.
FEATURE_GOVCLOUD = "GOVCLOUD"
FEATURE_ALLOWUNSAFEEVAL = "ALLOWUNSAFEEVAL"
FEATURE_LOCATIONSERVICES = "LOCATIONSERVICES"
FEATURE_ALBDEPLOY = "ALBDEPLOY"
FEATURE_CLOUDFRONTDEPLOY = "CLOUDFRONTDEPLOY"
FEATURE_NOOPENSEARCH = "NOOPENSEARCH"
FEATURE_AUTHPROVIDER_COGNITO = "AUTHPROVIDER_COGNITO"
FEATURE_AUTHPROVIDER_COGNITO_SAML = "AUTHPROVIDER_COGNITO_SAML"
FEATURE_AUTHPROVIDER_COGNITO_OIDC = "AUTHPROVIDER_COGNITO_OIDC"
FEATURE_AUTHPROVIDER_EXTERNALOAUTHIDP = "AUTHPROVIDER_EXTERNALOAUTHIDP"
FEATURE_DEADLINECLOUD_PIPELINES = "DEADLINECLOUD_PIPELINES"
FEATURE_VECTORSEARCH = "VECTORSEARCH"
# Natural-language search (POST /search/nlp); present unless app.vectorSearch.enabled is false (off
# in the GovCloud and EU Sovereign templates). `search nlp` and the MCP search_nlp tool answer this.
VECTOR_SEARCH_DISABLED_MESSAGE = (
    "Natural-language search is not enabled for this environment (the VECTORSEARCH feature switch is off).")
FEATURE_ZIPDOWNLOADS = "ZIPDOWNLOADS"
# Workflow execution queue (app.workflows.executionQueue.enabled): runs over the cap are QUEUED.
FEATURE_WORKFLOWQUEUE = "WORKFLOWQUEUE"
# Audit Log Search (the /audit API); present in the deployment's feature list unless
# app.auditLogging.search.enabled is false (off in the EU Sovereign template).
FEATURE_AUDITLOGSEARCH = "AUDITLOGSEARCH"
# Asset buckets registered at run time (POST /buckets/register and /buckets/{bucketId}); present in the
# deployment's feature list only when app.assetBuckets.runtimeRegistration.enabled is true (off by default).
FEATURE_RUNTIMEBUCKETS = "RUNTIMEBUCKETS"
# Resumable, session-tracked uploads (the /uploads/sessions routes of a later release); present
# unless app.uploadSessions.enabled is false. A client that does not find it uses the one-shot upload flow.
FEATURE_UPLOADSESSIONS = "UPLOADSESSIONS"
UPLOAD_SESSIONS_UNAVAILABLE_MESSAGE = (
    "Resumable upload sessions are not available for this deployment (the UPLOADSESSIONS feature switch is off). "
    "Uploads use the one-shot flow, which cannot be resumed.")
AUDIT_SEARCH_DISABLED_MESSAGE = "Audit Log Search is not enabled on this deployment"
# The deployment answered an /audit path as an unrouted one: the search is not available there, for
# example because the switch was turned off after this profile read its feature list.
AUDIT_SEARCH_UNAVAILABLE_MESSAGE = (
    "Audit Log Search is not available on this deployment. Sign in again to refresh the feature list.")

# Download as Zip. The archive formats and compressions the create route accepts
# (CreateZipDownloadRequestModel in backend/backend/models/assetsV3.py), the job statuses, and
# the two "feature off" texts: the API's 404 body, and the business error the CLI and the MCP server
# raise for it (from the profile's feature switches first, the 404 body second).
ZIP_DOWNLOAD_FORMATS = ("zip", "tar", "tar.gz")
ZIP_DOWNLOAD_COMPRESSIONS = ("store", "deflate")
ZIP_DOWNLOAD_MAX_SELECTION_ENTRIES = 1000
ZIP_DOWNLOAD_ACTIVE_STATUSES = ("QUEUED", "RUNNING")
ZIP_DOWNLOAD_TERMINAL_STATUSES = ("SUCCEEDED", "FAILED", "CANCELLED")
# The DELETE request route's cancel intent (DeleteZipDownloadQueryModel in
# backend/backend/models/assetsV3.py): with it the API never deletes a job that finished before
# the cancel arrived; it keeps it and answers action "ended".
ZIP_DOWNLOAD_INTENT_PARAM = "intent"
ZIP_DOWNLOAD_CANCEL_INTENT = "cancel"
ZIP_DOWNLOADS_DISABLED_API_MESSAGE = "Zip downloads are not enabled for this deployment"
ZIP_DOWNLOADS_DISABLED_MESSAGE = "Zip downloads are not available for this deployment"
ZIP_DOWNLOAD_NOT_FOUND_API_MESSAGE = "Zip download not found"
# A 429 with this exact body is the per-user active-job cap, a business refusal that retrying in a
# few seconds does not clear; the client's throttling backoff skips it.
ZIP_DOWNLOAD_CAP_REACHED_API_MESSAGE = "You already have the maximum number of active zip downloads"
# A 429 that says the workflow execution queue is full (backend executionQueue.QUEUE_FULL_MESSAGE and
# QUEUE_FULL_ERROR_CODE) is a business refusal too: retrying at once only adds load to a full queue.
WORKFLOW_QUEUE_FULL_API_MESSAGE = "The workflow execution queue is full. Try again later."
WORKFLOW_QUEUE_FULL_ERROR_CODE = "WORKFLOW_EXECUTION_QUEUE_FULL"
# The error codes in a 429 body that mark a business refusal (matched beside the exact messages).
BUSINESS_REFUSAL_429_ERROR_CODES = (WORKFLOW_QUEUE_FULL_ERROR_CODE,)
# --wait: how often a job is polled, and how long the CLI waits by default before giving up (the job
# keeps running; 'zip-download get' or 'download --wait' picks it up again).
ZIP_DOWNLOAD_POLL_INTERVAL_SECONDS = 5
ZIP_DOWNLOAD_DEFAULT_WAIT_TIMEOUT_SECONDS = 3600
# Streaming an archive from its presigned URL: connect and per-read timeouts, chunk size, and how
# often (in bytes) a text-mode progress line is printed.
ZIP_DOWNLOAD_STREAM_TIMEOUT = (30, 300)
ZIP_DOWNLOAD_STREAM_CHUNK_BYTES = 1024 * 1024
ZIP_DOWNLOAD_PROGRESS_STEP_BYTES = 64 * 1024 * 1024

# What an administrator does with a request the deployment's AWS WAF web ACL blocked.
WAF_ADMIN_HINT = (
    "Ask the VAMS administrator to find the request in the web ACL's sampled requests, or in its "
    "aws-waf-logs-vams-* log group, which names the rule that matched."
)

# What to check for a bare 403 "Forbidden", which a web ACL block and a URL naming no deployed stage share.
WAF_OR_STAGE_ADMIN_HINT = (
    "If the deployment has an AWS WAF web ACL, ask the VAMS administrator to find the request in its "
    "sampled requests, or in its aws-waf-logs-vams-* log group. Otherwise run 'vamscli profile info' and "
    "check that the API Gateway URL ends in the REST API stage path."
)

# Legacy constants for backward compatibility
CONFIG_FILE = CONFIG_FILE_NAME
AUTH_PROFILE_FILE = AUTH_FILE_NAME
CREDENTIALS_FILE = CREDENTIALS_FILE_NAME


def get_config_dir():
    """Get the configuration directory path."""
    import os
    import platform
    from pathlib import Path
    
    system = platform.system()
    
    if system == "Windows":
        config_dir = Path(os.environ.get("APPDATA", "")) / PROFILE_DIR_NAME
    elif system == "Darwin":  # macOS
        config_dir = Path.home() / "Library" / "Application Support" / PROFILE_DIR_NAME
    else:  # Linux and other Unix-like systems
        config_dir = Path.home() / ".config" / PROFILE_DIR_NAME
    
    return config_dir


def get_profile_dir(profile_name: str = DEFAULT_PROFILE_NAME):
    """Get the profile-specific directory path."""
    return get_config_dir() / PROFILES_SUBDIR / profile_name


def validate_profile_name(profile_name: str) -> bool:
    """Validate profile name format."""
    import re
    
    if not profile_name:
        return False
    
    if len(profile_name) < PROFILE_NAME_MIN_LENGTH or len(profile_name) > PROFILE_NAME_MAX_LENGTH:
        return False
    
    if profile_name.lower() in RESERVED_PROFILE_NAMES:
        return False
    
    # Allow alphanumeric, hyphens, and underscores
    if not re.match(r'^[a-zA-Z0-9_-]+$', profile_name):
        return False
    
    return True