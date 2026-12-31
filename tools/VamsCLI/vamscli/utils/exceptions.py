"""Custom exceptions for VamsCLI."""

from typing import Optional


class VamsCLIError(Exception):
    """Base exception for VamsCLI errors."""
    pass


def error_type_name(error: BaseException) -> str:
    """The `error_type` a `--json-output` document or an MCP result carries for `error`.

    It is the class name, except for an error that names a generic type of its own (`json_error_type`): a
    typed error an API client method raises for a status code it maps (not found, already exists, invalid
    input) reports `APIError`, as the generic error did before the methods mapped those statuses (owner
    decision 45: the JSON `error_type` stays generic, only the message gets specific). The class stays
    typed for the commands' `except` clauses.
    """
    return getattr(error, "json_error_type", None) or type(error).__name__


# =============================================================================
# GLOBAL INFRASTRUCTURE EXCEPTIONS
# These are handled by the global exception handler in main.py
# =============================================================================

class GlobalInfrastructureError(VamsCLIError):
    """Base exception for global infrastructure errors handled in main.py."""
    pass


class SetupRequiredError(GlobalInfrastructureError):
    """Raised when setup is required before running commands."""
    pass


class AuthenticationError(GlobalInfrastructureError):
    """Raised when authentication fails."""
    pass


class APIUnavailableError(GlobalInfrastructureError):
    """Raised when the VAMS API is unavailable or incompatible."""
    pass


class ProfileError(GlobalInfrastructureError):
    """Raised when profile operations fail."""
    pass


class InvalidProfileNameError(GlobalInfrastructureError):
    """Raised when profile name is invalid."""
    pass


class ConfigurationError(GlobalInfrastructureError):
    """Raised when there's a configuration issue."""
    pass


class OverrideTokenError(GlobalInfrastructureError):
    """Raised when there's an issue with override tokens."""
    pass


class TokenExpiredError(GlobalInfrastructureError):
    """Raised when authentication token has expired."""
    pass


class PermissionDeniedError(GlobalInfrastructureError):
    """Raised when user lacks permissions for the requested action (legitimate 403).

    ``code`` is the machine-readable ``code`` a handler's 403 body carried, None when it carried none.
    A subclass that sets ``forbidden_code`` is the error ``for_code`` picks for a 403 coded that way
    (an add-on may define its own); it stays a permission denial, so every
    guard that lets a global error through lets it through too.
    """

    # The handler 403 `code` a subclass stands for; None on this class, which stands for every other.
    forbidden_code: Optional[str] = None

    def __init__(self, message: str = "", code: Optional[str] = None):
        super().__init__(message)
        self.code = code

    @classmethod
    def for_code(cls, code: Optional[str]) -> type:
        """The class a handler's 403 coded ``code`` is raised as: the subclass whose ``forbidden_code``
        it is, else this class."""
        if code:
            pending = list(cls.__subclasses__())
            while pending:
                subclass = pending.pop(0)
                if subclass.__dict__.get("forbidden_code") == code:
                    return subclass
                pending.extend(subclass.__subclasses__())
        return cls


class RequestBlockedError(GlobalInfrastructureError):
    """Raised when the deployment's AWS WAF web ACL blocked a request before VAMS handled it (HTTP 403)."""

    def __init__(self, message: str, request_id: Optional[str] = None, confirmed: bool = True):
        super().__init__(message)
        self.request_id = request_id
        self.confirmed = confirmed
        # Carried into --json-output beside the error.
        self.json_fields = {"blockedBy": "waf" if confirmed else "waf-or-stage"}
        if request_id:
            self.json_fields["requestId"] = request_id


class VersionMismatchError(GlobalInfrastructureError):
    """Raised when CLI and API versions don't match."""
    pass


class RetryExhaustedError(GlobalInfrastructureError):
    """Raised when all retry attempts have been exhausted."""
    pass


class RateLimitExceededError(GlobalInfrastructureError):
    """Raised when API rate limit is exceeded (HTTP 429)."""
    pass


# =============================================================================
# COMMAND-SPECIFIC BUSINESS LOGIC EXCEPTIONS
# These are handled by individual commands
# =============================================================================

class BusinessLogicError(VamsCLIError):
    """Base exception for command-specific business logic errors."""
    pass


# General API and validation errors
class APIError(BusinessLogicError):
    """Raised when API calls fail."""
    pass


class UserRolesListingNotReadyError(APIError):
    """Raised when GET /user-roles still answers 503 (the listing is being prepared after an upgrade)
    after the bounded retries."""
    pass


class RouteNotDeployedError(APIError):
    """Raised when no deployed API route matches the request (HTTP 403 from API Gateway): the
    deployment is older than this CLI, or the add-on that serves the route is not deployed. Final:
    resending the request would not change it."""
    pass


class UploadStatusNotFoundError(APIError):
    """Raised when an upload has no status the caller can read (a final answer, not a transient
    failure: polling it again would not change it)."""
    pass


class InvalidRequestPathError(APIError):
    """Raised before any request when an endpoint path has an empty, '.' or '..' segment, a control
    character, '?' or '#', which would address another route."""
    pass


class UploadSessionError(APIError):
    """Base of the upload session errors. `status_code`, `code` and `body` carry what the API answered
    (the body of an error never holds a URL), `retry_after` the seconds a 409 RETRY, 429 or 503 asks for."""

    failure_class: Optional[str] = None

    def __init__(self, message: str, status_code: Optional[int] = None, code: Optional[str] = None,
                 body: Optional[dict] = None, retry_after: Optional[int] = None):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.body = body if isinstance(body, dict) else {}
        self.retry_after = retry_after


class UploadSessionsUnavailableError(UploadSessionError):
    """Raised when this deployment has no resumable upload sessions (no UPLOADSESSIONS switch)."""
    pass


class UploadSessionsRefusedError(UploadSessionError):
    """Raised when creating a session is refused (403: the role lacks the session routes) or finds no
    route (404: the deployment has none). A fresh upload then falls back to the one-shot flow."""
    pass


class UploadSessionNotFoundError(UploadSessionError):
    """Raised for a session that does not exist or is not the caller's (one answer for both)."""
    pass


class UploadSessionExpiredError(UploadSessionError):
    """Raised when the session has expired (410). Its staged parts are removed; upload again."""

    failure_class = "expired"


class UploadSessionNetworkError(UploadSessionError):
    """Raised when a session call could not reach the API (a connection error or a timeout)."""

    failure_class = "network"


class UploadSessionConflictError(UploadSessionError):
    """Raised for a 409: a retry-later answer (`code` RETRY), a session that is not open, or files that
    are not ready."""
    pass


class UploadSessionBusyError(UploadSessionConflictError):
    """Raised for a 409 SESSION_COMPLETING: the session is being finalised, so the call cannot be applied
    now. Try again in a minute."""
    pass


class ProfileNotFoundError(BusinessLogicError):
    """Raised when required profile is not found."""
    pass


# Asset-related business logic exceptions
class AssetError(BusinessLogicError):
    """Base class for asset-related errors."""
    pass


class AssetNotFoundError(AssetError):
    """Raised when an asset is not found."""
    pass


class AssetAlreadyExistsError(AssetError):
    """Raised when trying to create an asset that already exists"""
    pass


class AssetAlreadyArchivedError(AssetError):
    """Raised when trying to archive an asset that is already archived"""
    pass


class AssetNotArchivedError(AssetError):
    """Raised when trying to unarchive an asset that is not archived"""
    pass


class AssetDeletionError(AssetError):
    """Raised when asset deletion operations fail"""
    pass


class InvalidAssetDataError(AssetError):
    """Raised when asset data is invalid"""
    pass


# Database-related business logic exceptions
class DatabaseError(BusinessLogicError):
    """Base class for database-related errors."""
    pass


class DatabaseNotFoundError(DatabaseError):
    """Raised when a database is not found"""
    pass


class DatabaseAlreadyExistsError(DatabaseError):
    """Raised when trying to create a database that already exists"""
    pass


class DatabaseDeletionError(DatabaseError):
    """Raised when database deletion fails due to dependencies"""
    pass


class InvalidDatabaseDataError(DatabaseError):
    """Raised when database data is invalid"""
    pass


class BucketNotFoundError(DatabaseError):
    """Raised when a bucket is not found"""
    pass


# Asset bucket registration (the `bucket` commands: /buckets/register and /buckets/{bucketId})
class BucketRegistrationError(BusinessLogicError):
    """Base class for asset bucket registration errors."""
    pass


class BucketRegistrationNotFoundError(BucketRegistrationError):
    """Raised on the API's 404 `Bucket not found`: no such registration, or the caller's role may not
    read it (the API gives the same answer for both)."""
    pass


class InvalidBucketRegistrationError(BucketRegistrationError):
    """Raised on a 400: an invalid field, a location of the deployment configuration, an overlapping
    prefix, a Region, KMS key or fallback database that is not allowed, or the most registrations
    reached. The API's fixed reason is the message."""
    pass


class BucketRegistrationConflictError(BucketRegistrationError):
    """Raised on a 409: already registered, not validated for its current settings, a state change that
    is not allowed (deleting an active registration), a validation run already running, a disconnected
    registration, or a change made at the same time."""
    pass


class BucketRegistrationUnavailableError(BucketRegistrationError):
    """Raised when a bucket registration route is answered as one the deployment does not have (API
    Gateway's 'Missing Authentication Token' 403), although the profile's feature list names
    RUNTIMEBUCKETS: the switch was turned off after the sign-in. The message says to sign in again."""
    pass


class BucketValidationFailedError(BucketRegistrationError):
    """Raised when `bucket validate --wait` sees the run end `failed`.

    `json_fields` carries the bucketId, runId, state and the checks of the run."""

    def __init__(self, message: str, bucket_id: str = None, validation: dict = None):
        super().__init__(message)
        validation = validation or {}
        self.json_fields = {"bucketId": bucket_id, **{
            key: validation[key] for key in ("runId", "state", "checks") if validation.get(key) is not None}}


class BucketValidationTimeoutError(BucketRegistrationError):
    """Raised when `bucket validate --wait` gives up before the run ends. The run keeps going.

    `json_fields` carries the bucketId, runId and the last state read."""

    def __init__(self, message: str, bucket_id: str = None, run_id: str = None, state: str = None):
        super().__init__(message)
        self.json_fields = {key: value for key, value in (
            ("bucketId", bucket_id), ("runId", run_id), ("state", state)) if value is not None}


# File-related business logic exceptions
class FileError(BusinessLogicError):
    """Base class for file-related errors."""
    pass


class FileUploadError(FileError):
    """Raised when file upload operations fail"""
    pass


class UploadChangedFileError(FileUploadError):
    """Raised when a local file differs from the one the session registered (size or modified time)."""

    failure_class = "changed_file"


class UploadJournalError(FileUploadError):
    """Raised when the local upload state cannot be used (unreadable, or bound to another profile,
    user or API)."""
    pass


class InvalidFileError(FileError):
    """Raised when a file is invalid for upload"""
    pass


class FileTooLargeError(FileError):
    """Raised when a file exceeds size limits"""
    pass


class PreviewFileError(FileError):
    """Raised when preview file validation fails"""
    pass


class UploadSequenceError(FileError):
    """Raised when upload sequence processing fails"""
    pass


class PartUploadError(FileError):
    """Raised when individual part upload fails"""
    pass


class FileNotFoundError(FileError):
    """Raised when a file is not found"""
    pass


class FileOperationError(FileError):
    """Raised when file operations fail"""
    pass


class InvalidPathError(FileError):
    """Raised when file paths are invalid"""
    pass


class FilePermissionError(FileError):
    """Raised when user lacks permissions for file operations"""
    pass


class FileAlreadyExistsError(FileError):
    """Raised when trying to create a file that already exists"""
    pass


class FileArchivedError(FileError):
    """Raised when trying to operate on archived files"""
    pass


class InvalidVersionError(FileError):
    """Raised when file version is invalid"""
    pass


class FileDownloadError(FileError):
    """Raised when file download operations fail."""
    pass


class DownloadError(FileError):
    """Raised when individual download operations fail."""
    pass


class AssetDownloadError(FileError):
    """Raised when asset download operations fail."""
    pass


class PreviewNotFoundError(FileError):
    """Raised when asset preview is not found."""
    pass


class AssetNotDistributableError(FileError):
    """Raised when trying to download from non-distributable asset."""
    pass


class DownloadTreeError(FileError):
    """Raised when asset tree traversal fails."""
    pass


# Sync-related business logic exceptions
class SyncError(BusinessLogicError):
    """Base class for sync-related errors."""
    pass


class SyncPlanError(SyncError):
    """Raised when a sync plan cannot be computed."""
    pass


class SyncPushError(SyncError):
    """Raised when a sync push operation fails."""
    pass


class SyncPullError(SyncError):
    """Raised when a sync pull operation fails."""
    pass


class SyncConfirmationRequiredError(SyncError):
    """Raised when a destructive sync operation is not confirmed."""
    pass


class InvalidSyncIgnoreFileError(SyncError):
    """Raised when an ignore file cannot be read or parsed."""
    pass


# Tag-related business logic exceptions
class TagError(BusinessLogicError):
    """Base class for tag-related errors."""
    pass


class TagNotFoundError(TagError):
    """Raised when a tag is not found."""
    pass


class TagAlreadyExistsError(TagError):
    """Raised when trying to create a tag that already exists."""
    pass


class InvalidTagDataError(TagError):
    """Raised when tag data is invalid."""
    pass


class TagTypeNotFoundError(TagError):
    """Raised when a tag type is not found."""
    pass


class TagTypeAlreadyExistsError(TagError):
    """Raised when trying to create a tag type that already exists."""
    pass


class TagTypeInUseError(TagError):
    """Raised when trying to delete a tag type that is currently in use by tags."""
    pass


class InvalidTagTypeDataError(TagError):
    """Raised when tag type data is invalid."""
    pass


# Asset version-related business logic exceptions
class AssetVersionError(BusinessLogicError):
    """Base class for asset version errors."""
    pass


class AssetVersionNotFoundError(AssetVersionError):
    """Raised when an asset version is not found."""
    pass


class AssetVersionOperationError(AssetVersionError):
    """Raised when asset version operations fail."""
    pass


class InvalidAssetVersionDataError(AssetVersionError):
    """Raised when asset version data is invalid."""
    pass


class AssetVersionRevertError(AssetVersionError):
    """Raised when asset version revert operations fail."""
    pass


class AssetVersionArchiveError(AssetVersionError):
    """Raised when archive/unarchive operation fails."""
    pass


# Asset link-related business logic exceptions
class AssetLinkError(BusinessLogicError):
    """Base class for asset link errors."""
    pass


class AssetLinkNotFoundError(AssetLinkError):
    """Raised when an asset link is not found."""
    pass


class AssetLinkValidationError(AssetLinkError):
    """Raised when asset link validation fails."""
    pass


class AssetLinkPermissionError(AssetLinkError):
    """Raised when user lacks permissions for asset link operations."""
    pass


class CycleDetectionError(AssetLinkError):
    """Raised when creating an asset link would create a cycle."""
    pass


class AssetLinkAlreadyExistsError(AssetLinkError):
    """Raised when trying to create an asset link that already exists."""
    pass


class InvalidRelationshipTypeError(AssetLinkError):
    """Raised when an invalid relationship type is specified."""
    pass


class AssetLinkOperationError(AssetLinkError):
    """Raised when asset link operations fail."""
    pass


# Search-related business logic exceptions
class SearchError(BusinessLogicError):
    """Base class for search errors."""
    pass


class SearchDisabledError(SearchError):
    """Raised when search functionality is disabled (NOOPENSEARCH feature enabled)."""
    pass


class SearchUnavailableError(SearchError):
    """Raised when search service is unavailable."""
    pass


class InvalidSearchParametersError(SearchError):
    """Raised when search parameters are invalid."""
    pass


class SearchQueryError(SearchError):
    """Raised when search query execution fails."""
    pass


class SearchMappingError(SearchError):
    """Raised when search mapping retrieval fails."""
    pass


# Profile-related business logic exceptions (for command-specific profile operations)
class ProfileAlreadyExistsError(BusinessLogicError):
    """Raised when trying to create a profile that already exists"""
    pass


# Workflow-related business logic exceptions
class WorkflowError(BusinessLogicError):
    """Base class for workflow-related errors."""
    pass


class WorkflowNotFoundError(WorkflowError):
    """Raised when a workflow is not found."""
    pass


class WorkflowExecutionError(WorkflowError):
    """Raised when workflow execution fails."""
    pass


class WorkflowAlreadyRunningError(WorkflowError):
    """Raised when workflow is already running on the specified file."""
    pass


class WorkflowQueueFullError(WorkflowError):
    """Raised when the workflow execution queue is full (HTTP 429 with WORKFLOW_EXECUTION_QUEUE_FULL)."""
    pass


class InvalidWorkflowDataError(WorkflowError):
    """Raised when workflow data is invalid."""
    pass


# Pipeline-related business logic exceptions
class PipelineError(BusinessLogicError):
    """Base class for pipeline-related errors."""
    pass


class PipelineNotFoundError(PipelineError):
    """Raised when a pipeline is not found."""
    pass


class PipelineAlreadyExistsError(PipelineError):
    """Raised when a pipeline already exists."""
    pass


class InvalidPipelineDataError(PipelineError):
    """Raised when pipeline data is invalid."""
    pass


# Pipeline template-related business logic exceptions
class PipelineTemplateError(BusinessLogicError):
    """Base class for pipeline-template-related errors."""
    pass


class PipelineTemplateNotFoundError(PipelineTemplateError):
    """Raised when a pipeline template is not found."""
    pass


class PipelineTemplateAlreadyExistsError(PipelineTemplateError):
    """Raised when a pipeline template already exists."""
    pass


class InvalidPipelineTemplateDataError(PipelineTemplateError):
    """Raised when pipeline template data (config body, tag schema) is invalid."""
    pass


# Workflow trigger-related business logic exceptions
class WorkflowTriggerError(BusinessLogicError):
    """Base class for workflow-trigger-related errors."""
    pass


class WorkflowTriggerNotFoundError(WorkflowTriggerError):
    """Raised when a workflow trigger is not found."""
    pass


class InvalidWorkflowTriggerDataError(WorkflowTriggerError):
    """Raised when workflow trigger data is invalid (e.g. unsupported trigger type)."""
    pass


# Execution-operations business logic exceptions
class ExecutionError(BusinessLogicError):
    """Base class for workflow-execution-operation errors."""
    pass


class ExecutionNotFoundError(ExecutionError):
    """Raised when a workflow execution is not found."""
    pass


class ExecutionInProgressError(ExecutionError):
    """Raised when an operation is blocked because the execution is still in progress."""
    pass


class InvalidExecutionDataError(ExecutionError):
    """Raised when execution-operation request data is invalid."""
    pass


# Cognito user-related business logic exceptions
class CognitoUserError(BusinessLogicError):
    """Base class for Cognito user errors."""
    pass


class CognitoUserNotFoundError(CognitoUserError):
    """Raised when a Cognito user is not found."""
    pass


class CognitoUserAlreadyExistsError(CognitoUserError):
    """Raised when trying to create a user that already exists."""
    pass


class InvalidCognitoUserDataError(CognitoUserError):
    """Raised when Cognito user data is invalid."""
    pass


class CognitoUserOperationError(CognitoUserError):
    """Raised when Cognito user operations fail."""
    pass


# Role-related business logic exceptions
class RoleError(BusinessLogicError):
    """Base class for role-related errors."""
    pass


class RoleNotFoundError(RoleError):
    """Raised when a role is not found."""
    pass


class RoleAlreadyExistsError(RoleError):
    """Raised when trying to create a role that already exists."""
    pass


class RoleDeletionError(RoleError):
    """Raised when role deletion fails due to dependencies."""
    pass


class InvalidRoleDataError(RoleError):
    """Raised when role data is invalid."""
    pass


# Constraint-related business logic exceptions
class ConstraintError(BusinessLogicError):
    """Base class for constraint-related errors."""
    pass


class ConstraintNotFoundError(ConstraintError):
    """Raised when a constraint is not found."""
    pass


class ConstraintAlreadyExistsError(ConstraintError):
    """Raised when trying to create a constraint that already exists."""
    pass


class ConstraintDeletionError(ConstraintError):
    """Raised when constraint deletion fails due to dependencies."""
    pass


class InvalidConstraintDataError(ConstraintError):
    """Raised when constraint data is invalid."""
    pass


class TemplateImportError(ConstraintError):
    """Raised when constraint template import fails."""
    pass


# Auth routes-related business logic exceptions
class AuthRoutesError(BusinessLogicError):
    """Base class for auth routes listing errors."""
    pass


# API key-related business logic exceptions
class ApiKeyError(BusinessLogicError):
    """Base class for API key errors."""
    pass


class ApiKeyNotFoundError(ApiKeyError):
    """Raised when an API key is not found."""
    pass


class ApiKeyCreationError(ApiKeyError):
    """Raised when API key creation fails."""
    pass


class ApiKeyDeletionError(ApiKeyError):
    """Raised when API key deletion fails."""
    pass


class ApiKeyUpdateError(ApiKeyError):
    """Raised when API key update fails."""
    pass


# Comment-related business logic exceptions
class CommentError(BusinessLogicError):
    """Base class for comment errors."""
    pass


class CommentNotFoundError(CommentError):
    """Raised when a comment is not found."""
    pass


class InvalidCommentDataError(CommentError):
    """Raised when comment data is invalid."""
    pass


# Subscription-related business logic exceptions
class SubscriptionError(BusinessLogicError):
    """Base class for subscription errors."""
    pass


class SubscriptionNotFoundError(SubscriptionError):
    """Raised when a subscription is not found."""
    pass


class SubscriptionAlreadyExistsError(SubscriptionError):
    """Raised when a subscription already exists for the given subscribers."""
    pass


class InvalidSubscriptionDataError(SubscriptionError):
    """Raised when subscription data is invalid."""
    pass


# Download as Zip (prepared downloads) business logic exceptions
class ZipDownloadError(BusinessLogicError):
    """Base class for zip download errors."""
    pass


class ZipDownloadDisabledError(ZipDownloadError):
    """Raised when the deployment does not offer zip downloads.

    Decided from the profile's feature switches (ZIPDOWNLOADS absent) before any request, and from
    the API's 404 body when the switches were never read."""
    pass


class ZipDownloadNotFoundError(ZipDownloadError):
    """Raised when a zip download does not exist, has expired, or belongs to another user."""
    pass


class InvalidZipDownloadRequestError(ZipDownloadError):
    """Raised when a zip download request is refused (selection, pin, limits, or eligibility)."""
    pass


class ZipDownloadLimitError(ZipDownloadError):
    """Raised when the caller already has the maximum number of active zip downloads."""
    pass


class ZipDownloadNotReadyError(ZipDownloadError):
    """Raised when the archive of a zip download has not been produced (yet)."""
    pass


class ZipDownloadExpiredError(ZipDownloadError):
    """Raised when a finished archive is no longer stored."""
    pass


class ZipDownloadStateError(ZipDownloadError):
    """Raised when cancel is asked of a finished job, or delete of one still running."""
    pass


class ZipDownloadFailedError(ZipDownloadError):
    """Raised when a waited-on zip download ends FAILED or CANCELLED.

    `json_fields` carries the job's requestId, status and (scrubbed) errorMessage."""

    def __init__(self, message: str, job: dict = None):
        super().__init__(message)
        job = job or {}
        self.json_fields = {
            key: job[key] for key in ("requestId", "status", "errorMessage", "cancelledBy")
            if job.get(key) is not None
        }


class ZipDownloadTimeoutError(ZipDownloadError):
    """Raised when --wait gives up before the job finishes. The job keeps running."""

    def __init__(self, message: str, job: dict = None):
        super().__init__(message)
        job = job or {}
        self.json_fields = {
            key: job[key] for key in ("requestId", "status") if job.get(key) is not None
        }


class ZipDownloadTransferError(ZipDownloadError):
    """Raised when streaming a finished archive to a local file fails."""
    pass


# Metadata schema-related business logic exceptions
class MetadataSchemaError(BusinessLogicError):
    """Base class for metadata schema errors."""
    pass


class MetadataSchemaNotFoundError(MetadataSchemaError):
    """Raised when a metadata schema is not found."""
    pass


class MetadataSchemaDeletionError(MetadataSchemaError):
    """Raised when metadata schema deletion fails."""
    pass


class InvalidMetadataSchemaDataError(MetadataSchemaError):
    """Raised when metadata schema data is invalid."""
    pass


# Compliance-related business logic exceptions
class ComplianceError(BusinessLogicError):
    """Base class for compliance errors."""
    pass


class ComplianceSchemaNotFoundError(ComplianceError):
    """Raised when a compliance schema is not found."""
    pass


class ComplianceCascadeNotFoundError(ComplianceError):
    """Raised when a compliance cascade is not found, or is no longer awaiting approval."""
    pass


class InvalidComplianceDataError(ComplianceError):
    """Raised when a compliance request is rejected (invalid schema body, asset not quarantined,
    schema not visible to the database, and the other handler-side validation failures)."""
    pass


# User role-related business logic exceptions
class UserRoleError(BusinessLogicError):
    """Base class for user role-related errors."""
    pass


class UserRoleNotFoundError(UserRoleError):
    """Raised when a user role is not found."""
    pass


class UserRoleAlreadyExistsError(UserRoleError):
    """Raised when trying to create a user role that already exists."""
    pass


class UserRoleDeletionError(UserRoleError):
    """Raised when user role deletion fails."""
    pass


class InvalidUserRoleDataError(UserRoleError):
    """Raised when user role data is invalid."""
    pass


# Audit log search business logic exceptions
class AuditSearchError(BusinessLogicError):
    """Base class for audit log search errors."""
    pass


class AuditSearchNotSupportedError(AuditSearchError):
    """Raised when the deployment does not have the audit search routes."""
    pass


class InvalidAuditRequestError(AuditSearchError):
    """Raised when a search, page or export request is refused as invalid (400), or a value is
    refused before any request is sent."""
    pass


class AuditQueryNotFoundError(AuditSearchError):
    """Raised when a search handle is unknown, expired, not the caller's, or no longer allowed.

    The API answers all of these with one 404, so this error never says which."""
    pass


class AuditSearchFailedError(AuditSearchError):
    """Raised when a waited-on search ends Failed, Cancelled or Timeout.

    `json_fields` carries the handle and the final status."""

    def __init__(self, message: str, query_id: str = None, status: str = None):
        super().__init__(message)
        self.json_fields = {
            key: value for key, value in (("queryId", query_id), ("status", status)) if value
        }


class AuditSearchTimeoutError(AuditSearchError):
    """Raised when --wait gives up before the search finishes. The search keeps running on the
    server; `json_fields` carries the handle so a script can read it later."""

    def __init__(self, message: str, query_id: str = None):
        super().__init__(message)
        self.json_fields = {"queryId": query_id} if query_id else {}

