# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Pydantic v1 models for the workflow-execution storage data model (Stage 1).

These document the canonical record shapes for the 11 execution storage tables.
Handlers persist dicts via common.workflows.executionRecords builders; these models are
used for validation and parsing where helpful. All use the v1 idiom
(BaseModel from aws_lambda_powertools, extra='ignore').
"""

import json
from typing import Any, Dict, List, Optional
from pydantic import Field
from aws_lambda_powertools.utilities.parser import BaseModel, root_validator, validator
from common.validators import dot_dot_segment_refusal, execution_id_pattern, iso8601_utc_pattern
from customLogging.logger import safeLogger
from common.workflows.systemPipelines import is_system_trigger, SYSTEM_TRIGGER_PREFIX
from common.constants import SYSTEM_USER_ID

logger = safeLogger()

# Stored trigger values. A stored row may also hold a system trigger value
# (common.workflows.systemPipelines.is_system_trigger: a fixed prefix plus a safe identifier), set only
# by a marked system-pipeline cross-call; the public execute request accepts EXECUTE_TRIGGER_TYPES below,
# which does not include them.
TRIGGER_TYPES = ("Manual", "File-Upload", "Upload-Session")


class WorkflowExecutionRecord(BaseModel, extra='ignore', allow_population_by_field_name=True):
    """Main WorkflowExecutionsStorageTableV2 row (workflow-keyed).

    The composite sort key carries a ':' and so cannot be a field name; it is declared under an
    alias, and serializing with dict(by_alias=True) emits the stored attribute name."""
    workflowExecutionId: str
    workflowDatabaseIdWorkflowId: Optional[str] = Field("", alias="workflowDatabaseId:workflowId")
    workflowId: str
    workflowDatabaseId: str
    workflow_arn: Optional[str] = ""
    workflow_execution_arn: Optional[str] = ""
    # Constant partition of the by-date GSI backing the global newest-first execution list; always
    # set at launch. A row without it is absent from that listing.
    allListPartition: Optional[str] = ""
    executionStartDate: Optional[str] = ""
    executionStopDate: Optional[str] = ""
    executionStatus: Optional[str] = "NEW"
    # SYSTEM_USER is the reserved identity for system-initiated actions (never the variant 'system').
    triggeredByUserId: Optional[str] = SYSTEM_USER_ID
    triggerType: str = "Manual"
    executionLogGroupArn: Optional[str] = ""
    # ISO-8601 timestamp of the last Step Functions describe_execution poll (empty at
    # launch). executionService only re-polls when the stop date is unset and this is
    # older than the min sync interval, reducing direct SFN calls.
    lastSfnSyncCheckDate: Optional[str] = ""
    # executionError: the specific failure message (SFN error/cause) for a non-SUCCEEDED
    #   terminal status; broadly visible. executionLog: full CloudWatch log for the run,
    #   captured on every terminal completion (success or failure) for limited roles.
    executionError: Optional[str] = ""
    executionLog: Optional[str] = ""
    # Partition of the sparse by-group GSI, grouping executions launched together (bulk / re-run).
    # Written only when the execution belongs to a group, so ungrouped rows stay out of the index.
    executionGroupId: Optional[str] = ""
    # Server-only system execution context (serialized JSON object), written only on a system-trigger
    # run launched by a marked cross-call (also handed to the first step's manifest); never projected
    # by the list or details APIs.
    systemExecutionContext: Optional[str] = ""
    # Copied from the launched workflow's isSystem at launch. A row written before the flag existed
    # has no attribute and reads as a user run; the execution lists hide system runs by default.
    isSystem: Optional[bool] = False
    # Workflow execution queue: when the run was queued and when it started (the QUEUED -> RUNNING move), its
    # lane and queued-row key, and an abort recorded while the queue was starting it. Absent on a run that
    # never waited.
    queuedAt: Optional[str] = ""
    runStartDate: Optional[str] = ""
    queueLane: Optional[str] = ""
    queueKey: Optional[str] = ""
    abortRequested: Optional[bool] = False
    # Skip-record attributes, present only on the SKIPPED row of a fileUpload trigger launch a
    # concurrency restriction refused (one row per blocking run and lock key; see
    # common.workflows.executionRecords.build_skip_record_update). Rows written before skip records
    # existed lack them, which reads as "not skipped": a count of 0 and empty strings.
    skippedLaunchCount: Optional[int] = 0
    lastSkippedDate: Optional[str] = ""
    skipScope: Optional[str] = ""
    skipReason: Optional[str] = ""
    blockingExecutionId: Optional[str] = ""

    @validator("triggerType")
    def validate_trigger_type(cls, v):
        if v not in TRIGGER_TYPES and not is_system_trigger(v):
            raise ValueError(f"triggerType must be one of: {', '.join(TRIGGER_TYPES)}, "
                             f"or a {SYSTEM_TRIGGER_PREFIX}<identifier> system trigger value")
        return v


class ExecutionSkipFileModel(BaseModel, extra='ignore'):
    """One file a refused trigger launch named, in the details view's `skip` block (the same scrubbed
    shape as a details inputFiles row)."""
    databaseId: str = ""
    assetId: str = ""
    inputAssetFileKey: str = ""
    versionId: str = ""


class ExecutionSkipDetailsModel(BaseModel, extra='ignore'):
    """The details view's optional `skip` block, sent only for a SKIPPED execution.

    blockingExecutionId is the run that held the lock. It is set only when the caller passes the read
    check on that run; otherwise it is omitted, whether the run is unreadable or gone, so the block
    never reveals that a run the caller cannot read exists."""
    reason: str = ""
    scope: str = ""
    count: int = 0
    firstSkippedDate: str = ""
    lastSkippedDate: str = ""
    files: List[ExecutionSkipFileModel] = []
    filesTruncated: bool = False
    blockingExecutionId: Optional[str] = None


class PipelineExecutionRecord(BaseModel, extra='ignore', allow_population_by_field_name=True):
    """PipelineExecutionsStorageTable row (one per pipeline in the workflow).

    The by-pipeline GSI sort key carries a ':' and so cannot be a field name; it is declared
    under an alias, and serializing with dict(by_alias=True) emits the stored attribute name."""
    pipelineExecutionId: str
    workflowExecutionId: str
    pipelineId: str
    pipelineDatabaseId: str
    # Sort key of the by-pipeline GSI, resolving a pipeline's executions across databases.
    pipelineDatabaseIdPipelineId: Optional[str] = Field(
        "", alias="pipelineDatabaseId:pipelineId")
    endStatePipeline: str = "false"
    S3AssetPipelineBucket: Optional[str] = ""
    # The run bucket's registration (bucketId) and the area VAMS owns in it; absent on a row recorded
    # before they were captured.
    S3AssetPipelineBucketId: Optional[str] = ""
    S3AssetPipelineBucketBasePrefix: Optional[str] = ""
    S3AssetPipelineBucketInputMetadataFilePrefix: Optional[str] = ""
    S3AssetPipelineBucketInputConfigurationFilePrefix: Optional[str] = ""
    S3AssetPipelineBucketOutputFilesPrefix: Optional[str] = ""
    S3AssetPipelineBucketOutputMetadataPrefix: Optional[str] = ""
    S3AssetPipelineBucketOutputPreviewPrefix: Optional[str] = ""
    S3AssetPipelineBucketOutputResultsPrefix: Optional[str] = ""
    S3AssetAuxPipelineBucket: Optional[str] = ""
    S3AssetAuxPipelineBucketPrefixTemp: Optional[str] = ""
    S3AssetAuxPipelineBucketPrefixPreview: Optional[str] = ""
    executionStartDate: Optional[str] = ""
    executionStopDate: Optional[str] = ""
    executionStatus: Optional[str] = ""
    pipelineExecutionType: str = "Lambda"
    waitForCallback: Optional[str] = "Disabled"
    pipelineResourceArn: Optional[str] = ""
    vendedRoleArn: Optional[str] = ""
    s3ReadOnlyScopes: Optional[List[str]] = []
    s3ReadWriteScopes: Optional[List[str]] = []
    credentialVendingState: Optional[str] = "notVended"
    from_pipeline_execution_id: Optional[str] = ""
    # EventBridge source prefix the pipeline reports under, plus the typed lists of reported
    # sub-process resources and CloudWatch log locations. Each registeredSubExecutions entry is
    # typed by resourceType (stepFunctionsExecution, batchJob, deadlineCloudJob, ...) with optional
    # stageName/label; each registeredLogs entry is {logGroupArn, logGroupName, logStreamName,
    # logStreamPrefix, stageName, label, sourceType}, unique by location. Entries stay untyped
    # dicts: the registration lambda validates every field before it is stored.
    orchestrationBusEventPrefix: Optional[str] = ""
    registeredSubExecutions: Optional[List[Dict[str, Any]]] = []
    registeredLogs: Optional[List[Dict[str, Any]]] = []


class PipelineExecutionInputFileRecord(
        BaseModel, extra='ignore', allow_population_by_field_name=True):
    """PipelineExecutionInputFilesStorageTable row.

    The sort key and the by-asset GSI partition carry a ':' and so cannot be field names; they are
    declared under aliases, and dict(by_alias=True) emits the stored attribute names."""
    pipelineExecutionId: str
    workflowExecutionId: str
    # Sort key, and the by-asset GSI partition an asset's input-file rows are read by. A row
    # without the partition is absent from that listing.
    databaseIdAssetIdInputAssetFileKey: Optional[str] = Field(
        "", alias="databaseId:assetId:inputAssetFileKey")
    databaseIdAssetId: Optional[str] = Field("", alias="databaseId:assetId")
    assetId: str
    databaseId: str
    inputAssetFileKey: str


class PipelineExecutionInputMetadataRecord(
        BaseModel, extra='ignore', allow_population_by_field_name=True):
    """PipelineExecutionInputMetadataStorageTable row.

    scope discriminates what the row's metadata describes: 'asset' for an asset/file row, 'database'
    for a metadata-source database's own metadata (empty assetId, '/' filePath). A row stored without
    it is an asset row.

    attributes holds the file's ATTRIBUTES, separate from metadata because a pipeline's metadataInputs
    gates fileMetadata and fileAttributes independently — merging them would lose which gate delivered
    a value. Empty for asset-level and database-scope rows, and for a row whose file has none."""
    pipelineExecutionId: str
    # Sort key; carries a ':' and so is declared under an alias.
    databaseIdAssetIdFilePath: Optional[str] = Field("", alias="databaseId:assetId:filePath")
    assetId: str
    databaseId: str
    filePath: str
    scope: Optional[str] = "asset"
    # metadata and attributes share one byte budget, so each carries its own flag saying whether
    # that budget dropped entries from it.
    metadata: Optional[Dict[str, Any]] = {}
    metadataTruncated: Optional[bool] = False
    attributes: Optional[Dict[str, Any]] = {}
    attributesTruncated: Optional[bool] = False
    sourceInputMetadataFileS3Key: Optional[str] = ""
    # True on a file record an assetFileMetadata expansion added (context, not an input file); stored
    # only on such a row, so a row without it reads as not expanded.
    expanded: Optional[bool] = False


class PipelineExecutionInputConfigurationRecord(BaseModel, extra='ignore'):
    """PipelineExecutionInputConfigurationStorageTable row."""
    pipelineExecutionId: str
    recordType: str = "configuration"
    inputConfiguration: Optional[str] = ""
    inputConfigurationTruncated: Optional[bool] = False
    inputConfigurationFileS3Key: Optional[str] = ""
    # Config snapshot (Phase 2): the template/tag-schema versions, resolved tags, and whether a
    # caller-supplied override body was used — so a run is traceable after templates later change.
    templateId: Optional[str] = ""
    templateSchemaVersion: Optional[str] = ""
    tagSchemaVersion: Optional[str] = ""
    templateTags: Optional[List[Dict[str, Any]]] = []
    templateTagsTruncated: Optional[bool] = False
    customTemplateOverrideUsed: Optional[bool] = False
    # The RAW override body (pre-render) when one was supplied, so a re-run can reconstruct a
    # template-less override execution.
    customTemplateOverride: Optional[str] = ""
    customTemplateOverrideTruncated: Optional[bool] = False
    # Format of the rendered config body.
    configFormat: Optional[str] = ""
    # The systemConfig this step actually ran under (the pipeline's own merged with the chosen
    # template's overrides), and just the keys the template overrode.
    effectiveSystemConfig: Optional[Dict[str, Any]] = {}
    effectiveSystemConfigTruncated: Optional[bool] = False
    templateOverrides: Optional[Dict[str, Any]] = {}
    templateOverridesTruncated: Optional[bool] = False


class PipelineExecutionOutputFileRecord(
        BaseModel, extra='ignore', allow_population_by_field_name=True):
    """PipelineExecutionOutputFilesStorageTable row.

    The sort key carries a ':' and so cannot be a field name; it is declared under an alias, and
    dict(by_alias=True) emits the stored attribute name."""
    pipelineExecutionId: str
    fileTypeRelativeFilePath: Optional[str] = Field("", alias="fileType:relativeFilePath")
    fileType: str
    relativeFilePath: str
    s3Bucket: Optional[str] = ""
    s3Key: Optional[str] = ""
    fileSize: Optional[int] = 0
    contentType: Optional[str] = ""
    s3VersionId: Optional[str] = ""
    # Outcome of a large object copy job that ingested this file; absent on every other row.
    ingestionStatus: Optional[str] = None


class PipelineExecutionOutputMetadataRecord(
        BaseModel, extra='ignore', allow_population_by_field_name=True):
    """PipelineExecutionOutputMetadataStorageTable row.

    The sort key carries a ':' and so cannot be a field name; it is declared under an alias, and
    dict(by_alias=True) emits the stored attribute name."""
    pipelineExecutionId: str
    targetFilePathMetadataKey: Optional[str] = Field("", alias="targetFilePath:metadataKey")
    targetFilePath: str
    metadataKey: str
    metadataValue: Optional[str] = ""
    # 'metadata' or 'attribute'; empty on a row recorded before the type was stored.
    metadataType: Optional[str] = ""
    sourceMetadataFileRelativePath: Optional[str] = ""


class PipelineExecutionOutputResultRecord(BaseModel, extra='ignore'):
    """PipelineExecutionOutputResultsStorageTable row."""
    pipelineExecutionId: str
    relativeFilePath: str
    resultsContent: Optional[str] = ""
    resultsContentTruncated: Optional[bool] = False
    s3Key: Optional[str] = ""


class PipelineExecutionLogRecord(BaseModel, extra='ignore'):
    """PipelineExecutionLogsStorageTable row."""
    pipelineExecutionId: str
    logType: str = "summary"
    resultLog: Optional[str] = ""
    resultLogTruncated: Optional[bool] = False
    errorLog: Optional[str] = ""
    errorLogTruncated: Optional[bool] = False
    logGroupArn: Optional[str] = ""
    logStreamName: Optional[str] = ""


class WorkflowExecutionInputRecord(
        BaseModel, extra='ignore', allow_population_by_field_name=True):
    """WorkflowExecutionInputsStorageTable row (asset-scoped GET source).

    The sort key and the by-asset GSI partition carry a ':' and so cannot be field names; they are
    declared under aliases, and dict(by_alias=True) emits the stored attribute names."""
    workflowExecutionId: str
    # Sort key ('db:asset:/key', plus '#versionId' when a version was resolved), and the by-asset GSI
    # partition backing an asset's execution-input history. A row without the partition is absent
    # from that listing.
    databaseIdAssetIdInputAssetFileKey: Optional[str] = Field(
        "", alias="databaseId:assetId:inputAssetFileKey")
    databaseIdAssetId: Optional[str] = Field("", alias="databaseId:assetId")
    assetId: str
    databaseId: str
    inputAssetFileKey: str
    # This input file's own asset root: the bucket name plus the bucket-relative asset-root prefix.
    # Stored per file because each input file may belong to a different asset.
    s3Bucket: Optional[str] = ""
    assetRootS3Key: Optional[str] = ""
    # Concrete S3 VersionId read for this file (resolved at launch); empty for folder/whole-asset.
    versionId: Optional[str] = ""
    # Whether the caller named versionId at launch (a re-run reads it again) or it was resolved as
    # the current version (a re-run takes the current version). Absent on older rows: not pinned.
    versionPinned: Optional[bool] = False
    executionStartDate: Optional[str] = ""
    workflowId: Optional[str] = ""
    workflowDatabaseId: Optional[str] = ""


class WorkflowExecutionConfigurationRecord(
        BaseModel, extra='ignore', allow_population_by_field_name=True):
    """WorkflowExecutionConfigurationStorageTable row.

    Each variable-size collection carries its own truncation flag, set when the row's shared byte
    budget trimmed it. The by-output-asset GSI partition carries a ':' and so cannot be a field name;
    it is declared under an alias, and dict(by_alias=True) emits the stored attribute name."""
    workflowExecutionId: str
    recordType: str = "configuration"
    inputMetadata: Optional[str] = ""
    inputMetadataTruncated: Optional[bool] = False
    specifiedPipelinesSnapshot: Optional[List[Dict[str, Any]]] = []
    specifiedPipelinesSnapshotTruncated: Optional[bool] = False
    # Output target (where outputs are written).
    outputLocationType: Optional[str] = "asset"
    outputAssetId: Optional[str] = ""
    outputDatabaseId: Optional[str] = ""
    # Output base path extension (dynamic-tag-templated sub-path under the output asset); "/" = root.
    outputFileBaseExecutionPathExtension: Optional[str] = "/"
    # Partition + sort key of the by-output-asset GSI backing an asset's execution history. The
    # partition is written only for an asset-targeted run with a resolved destination, so a
    # results-only execution is absent from that index.
    outputDatabaseIdOutputAssetId: Optional[str] = Field(
        "", alias="outputDatabaseId:outputAssetId")
    executionStartDate: Optional[str] = ""
    # Input-metadata source (recording only). inputMetadataDatabaseId is the databaseMetadata source
    # database the caller NAMED; metadataSourceAssets are the [{databaseId, assetId}] entities named
    # purely as metadata sources (never input files), so a re-run reconstructs the same selection.
    # metadataSourceDatabases is every databaseId the run actually captured database metadata from,
    # which for a run with input files is derived from those files' assets rather than named.
    inputMetadataDatabaseId: Optional[str] = ""
    inputMetadataFileS3Key: Optional[str] = ""
    metadataSourceAssets: Optional[List[Dict[str, Any]]] = []
    metadataSourceAssetsTruncated: Optional[bool] = False
    metadataSourceDatabases: Optional[List[str]] = []
    metadataSourceDatabasesTruncated: Optional[bool] = False
    # The output kinds the run produced (subset of ["File","Metadata","Result"], File->Metadata->
    # Result order). Written [] at launch and UPDATEd at completion/failure. A row written before the
    # attribute existed resolves to [] on read (no migration), which is the default here.
    outputTypes: Optional[List[str]] = []
    # SKIPPED records only: the refused trigger launch's per-pipeline template parameters, which a
    # re-run replays (the record has no pipeline rows). Absent on every other row.
    pipelineExecutionParameters: Optional[Dict[str, Any]] = {}


#######################
# Execution API request / response models
#######################

# Trigger types on the execute request. The storage layer records the canonical stored values
# "Manual"/"File-Upload" (TRIGGER_TYPES above); the request accepts the lowercase forms and the
# handler maps them (TRIGGER_TYPE_TO_STORED). "fileUpload" and "uploadSession" are set by the trigger dispatcher,
# which invokes the execute handler directly as SYSTEM_USER; the handler refuses it on any other
# request (400). The system trigger values are deliberately absent: a request naming one is refused
# here, whoever sends it. The workflow trigger KIND set (models.workflows.TRIGGER_TYPES) is a separate
# vocabulary.
EXECUTE_TRIGGER_TYPES = ("manual", "fileUpload", "uploadSession")
TRIGGER_TYPE_TO_STORED = {"manual": "Manual", "fileUpload": "File-Upload", "uploadSession": "Upload-Session"}

# Upper bound on the input-file selection per execute request. Bounds the per-request S3 existence
# checks + metadata-service fan-out; matches the asset-upload request's MAX_FILES_PER_UPLOAD_REQUEST.
MAX_INPUT_FILES_PER_EXECUTION = 1000

# Upper bound on the metadata-source asset selection per execute request. The same bound as the
# input-file selection, since it bounds the same per-request metadata-service fan-out.
MAX_METADATA_SOURCE_ASSETS_PER_EXECUTION = MAX_INPUT_FILES_PER_EXECUTION

# Upper bound on the per-pipeline parameter map. One entry per pipeline step in the workflow, so it
# mirrors the workflow's own step cap (models.workflows.MAX_SPECIFIED_PIPELINES).
MAX_PIPELINE_EXECUTION_PARAMETERS = 100

# Upper bound on the caller-supplied template tag values for one pipeline. Each is validated against
# the template's declared schema, which is itself capped at MAX_TAG_SCHEMA_FIELDS definitions;
# extra tags are ignored at resolution, so this only bounds the request.
MAX_TEMPLATE_TAGS_PER_PIPELINE = 250
MAX_TEMPLATE_TAG_KEY_LENGTH = 128
# Serialized bound on one tag value. Generous: a tag may legitimately carry a long GenAI prompt.
MAX_TEMPLATE_TAG_VALUE_LENGTH = 65536
# Aggregate serialized bound on one pipeline's tag list, and on one entry once its non-contract keys
# are counted. The per-entry bounds multiply out to far more than one DynamoDB item can hold, and the
# list is persisted verbatim on the config-snapshot record alongside the rendered config, so an
# oversized list is only discovered by put_item — after the state machine has started, which
# force-stops the run and answers a valid-looking request with a 500. Bounding it here keeps that
# rejection a 400 before launch. 128 KB admits the full entry count at a realistic value length, or a
# long GenAI prompt on several tags, while leaving the config record's other fields room under the
# 400 KB item limit; the record builder additionally holds the stored copy to its own byte budget.
MAX_TEMPLATE_TAGS_TOTAL_LENGTH = 128 * 1024

# Upper bound on a caller-supplied customTemplateOverride body, matching the absolute cap the stored
# template bodies are held to (common/workflows/templateBodyStorage.ABSOLUTE_CAP_BYTES). The rendered
# result is written as the run's config S3 object and snapshotted (truncated) on the config record.
MAX_CUSTOM_TEMPLATE_OVERRIDE_LENGTH = 5 * 1024 * 1024


def _validate_id(value, allow_global=False):
    from common.validators import validate
    (valid, message) = validate({
        "id": {"value": value, "validator": "ID", "allowGlobalKeyword": allow_global}
    })
    if not valid:
        raise ValueError(message)


def _validate_asset_id(value):
    """Validate an assetId with the same rule the asset handlers use (ASSET_ID / filename pattern),
    NOT the strict database-style ID pattern — asset ids may contain dots/spaces and be up to 256
    chars, so validating them as IDs would reject legitimately-named assets."""
    from common.validators import validate
    (valid, message) = validate({
        "assetId": {"value": value, "validator": "ASSET_ID"}
    })
    if not valid:
        raise ValueError(message)


class ExecuteInputFileModel(BaseModel, extra='ignore'):
    """One selected input file for an execution. relativeFileKey is asset-relative; '/' selects the
    whole asset and '/folder/' a folder. versionId is optional (latest when empty)."""
    databaseId: str = Field(..., min_length=1, max_length=256)
    assetId: str = Field(..., min_length=1, max_length=256)
    relativeFileKey: str = Field(..., min_length=1, max_length=1024)
    # An S3 VersionId is URL-safe ([A-Za-z0-9._-], plus the literal "null" on an unversioned
    # object). The value is stored on the input/metadata rows and echoed in log lines, so the
    # charset is pinned here rather than relying on S3 to reject it at read time.
    versionId: Optional[str] = Field("", max_length=256, regex=r"^[A-Za-z0-9._\-]*$")

    @root_validator(skip_on_failure=True)
    def validate_input_ids(cls, values):
        # databaseId uses the ID rule (GLOBAL allowed); assetId uses ASSET_ID (filename pattern) —
        # matching how the asset/database handlers validate them, so a legitimately-named asset is
        # not rejected here and garbage ids are caught before reaching DynamoDB.
        if values.get("databaseId"):
            _validate_id(values.get("databaseId"), allow_global=True)
        if values.get("assetId"):
            _validate_asset_id(values.get("assetId"))
        # relativeFileKey is asset-relative and must begin with "/" ("/" = whole asset,
        # "/folder/" = a folder, "/folder/file" = a file). Enforce the leading slash and reject
        # ".." traversal segments so it can't be an absolute S3 key or escape the asset prefix.
        # (The RELATIVE_FILE_PATH validator's minimum-length rule is NOT used here because the "/"
        # whole-asset form is a legitimate selection.)
        key = values.get("relativeFileKey")
        if key is not None:
            if not key.startswith("/"):
                raise ValueError("relativeFileKey must be asset-relative and begin with '/'")
            segment_refusal = dot_dot_segment_refusal(key)
            if segment_refusal:
                raise ValueError("relativeFileKey is invalid. " + segment_refusal)
            # A backslash is a legal S3 key character, so it survives into the key rather than being
            # rejected downstream; it is also how a Windows-style traversal is written. Spaces and
            # unicode stay accepted — both are legitimate in a file path.
            if "\\" in key:
                raise ValueError("relativeFileKey must not contain backslashes")
        return values


class MetadataSourceAssetModel(BaseModel, extra='ignore'):
    """One asset named purely as a metadata source for an execution. It carries no file key — a
    metadata source is an entity, never a file — and is not an input file, so it does not participate
    in arity, filters, or output-target resolution."""
    databaseId: str = Field(..., min_length=1, max_length=256)
    assetId: str = Field(..., min_length=1, max_length=256)

    @root_validator(skip_on_failure=True)
    def validate_source_ids(cls, values):
        # Same rules as ExecuteInputFileModel: databaseId uses the ID rule (GLOBAL allowed, since an
        # asset may live in the GLOBAL database), assetId uses ASSET_ID (filename pattern).
        if values.get("databaseId"):
            _validate_id(values.get("databaseId"), allow_global=True)
        if values.get("assetId"):
            _validate_asset_id(values.get("assetId"))
        return values


class TemplateTagValue(BaseModel, extra='ignore'):
    """One caller-supplied template tag key/value pair. The value is typed Any (a string, number,
    boolean, or string list per the tag's declared type) and is bounded by its serialized length."""
    key: str = Field(..., min_length=1, max_length=MAX_TEMPLATE_TAG_KEY_LENGTH)
    value: Optional[Any] = None

    @validator("value")
    def validate_value_size(cls, v):
        if v is None:
            return v
        text = v if isinstance(v, str) else json.dumps(v, default=str)
        if len(text) > MAX_TEMPLATE_TAG_VALUE_LENGTH:
            raise ValueError(
                f"template tag value may be at most {MAX_TEMPLATE_TAG_VALUE_LENGTH} characters "
                "when serialized")
        return v


class PipelineExecutionParameters(BaseModel, extra='ignore'):
    """Per-pipeline execution parameters: which template + its tag values, or a custom override
    config body. See the template-resolution 5-case contract."""
    templateId: Optional[str] = None
    templateTags: Optional[List[TemplateTagValue]] = Field(
        default_factory=list, max_items=MAX_TEMPLATE_TAGS_PER_PIPELINE)
    customTemplateOverride: Optional[str] = Field(
        None, max_length=MAX_CUSTOM_TEMPLATE_OVERRIDE_LENGTH)

    @validator("templateTags", pre=True)
    def validate_tags_total_size(cls, v):
        # Measured pre-parse, on the entries as supplied: the caller's block is persisted verbatim on
        # the config-snapshot record, so an entry's non-contract keys count against the item the
        # record builder has to fit even though the model itself drops them.
        if not isinstance(v, list):
            return v
        total = 0
        for entry in v:
            total += len(json.dumps(entry, default=str))
            if total > MAX_TEMPLATE_TAGS_TOTAL_LENGTH:
                raise ValueError(
                    f"templateTags may be at most {MAX_TEMPLATE_TAGS_TOTAL_LENGTH} characters "
                    "in total when serialized")
        return v

    @root_validator(skip_on_failure=True)
    def validate_template_id(cls, values):
        # templateId is used directly as a DynamoDB sort key at resolution.
        if values.get("templateId"):
            _validate_id(values.get("templateId"))
        return values


def _validate_pipeline_execution_parameters(pipeline_exec_params):
    """Run each per-pipeline parameter block through PipelineExecutionParameters so its field
    validation applies, and validate the map's keys as pipeline ids.

    The blocks stay raw dicts on the request: the resolution path reads them with .get() and
    persists the caller's templateTags verbatim into the config snapshot, so parsing here is for
    validation only. Raises ValueError on failure; no-op when absent."""
    if not pipeline_exec_params:
        return
    if len(pipeline_exec_params) > MAX_PIPELINE_EXECUTION_PARAMETERS:
        raise ValueError(
            f"pipelineExecutionParameters may contain at most "
            f"{MAX_PIPELINE_EXECUTION_PARAMETERS} entries")
    for pipeline_id, params in pipeline_exec_params.items():
        # The map is keyed by pipelineId and each key is matched against a resolved pipeline record.
        _validate_id(pipeline_id)
        if params is None:
            continue
        if not isinstance(params, dict):
            raise ValueError("pipelineExecutionParameters values must be objects")
        try:
            PipelineExecutionParameters(**params)
        except ValueError:
            raise
        except Exception as e:
            raise ValueError(f"pipelineExecutionParameters entry is invalid: {e}")


class ExecuteWorkflowRequestV2Model(BaseModel, extra='ignore'):
    """The asset-less execute request. inputFiles is 0..N (arity is validated by the cross-entity
    validator against the workflow/pipeline system config). pipelineExecutionParameters is keyed by
    pipelineId. outputAsset* are honored only when the workflow's outputTarget allows override."""
    inputFiles: Optional[List[ExecuteInputFileModel]] = Field(
        default_factory=list, max_items=MAX_INPUT_FILES_PER_EXECUTION)
    # Metadata sources: entities whose stored metadata is captured into the execution's metadata
    # payload. They are not input files (they carry no file key, are exempt from arity/filters, and do
    # not resolve an output target) and travel in their own fields so an arity-none run can name them.
    # Selection is optional at every arity; a pipeline that requires the metadata checks for it itself.
    metadataSourceDatabaseId: Optional[str] = None
    metadataSourceAssets: Optional[List[MetadataSourceAssetModel]] = Field(
        default_factory=list, max_items=MAX_METADATA_SOURCE_ASSETS_PER_EXECUTION)
    outputAssetId: Optional[str] = None
    outputDatabaseId: Optional[str] = None
    # Optional base path prefix (under the output asset) that output files are written beneath. May
    # contain dynamic tag placeholders (e.g. {{firstAssetFileFileNameNoExt}}) resolved at launch.
    # Empty/omitted -> "/" (asset root). Normalized to a single leading + trailing "/".
    outputFileBaseExecutionPathExtension: Optional[str] = Field(None, max_length=1024)
    # The entry-count bound is enforced in the root validator: max_items is a list constraint, and
    # pydantic v1 raises at class-definition time when it is set on a Dict field.
    pipelineExecutionParameters: Optional[Dict[str, Dict[str, Any]]] = Field(default_factory=dict)
    executionGroupId: Optional[str] = Field(None, max_length=64)
    triggerType: Optional[str] = "manual"

    @validator("triggerType", pre=True)
    def _normalize_trigger(cls, v):
        if v is None or v == "":
            return "manual"
        return v

    @root_validator(skip_on_failure=True)
    def validate_fields(cls, values):
        trigger = values.get("triggerType")
        if trigger not in EXECUTE_TRIGGER_TYPES:
            raise ValueError(f"triggerType must be one of: {', '.join(EXECUTE_TRIGGER_TYPES)}")
        # Output-target ids, when supplied, must be valid. outputAssetId uses the ASSET_ID rule
        # (filename pattern, dots/spaces allowed, up to 256 chars) — the same rule the asset handlers
        # use — NOT the strict database ID pattern, which would reject a legitimately-named output
        # asset on both execute (override) and re-run. outputDatabaseId uses the ID rule (GLOBAL ok).
        if values.get("outputAssetId"):
            _validate_asset_id(values.get("outputAssetId"))
        if values.get("outputDatabaseId"):
            _validate_id(values.get("outputDatabaseId"), allow_global=True)
        # metadataSourceDatabaseId names ONE concrete database whose metadata is read. GLOBAL is
        # rejected (allow_global=False): it is the unscoped/all-databases keyword, not a database
        # whose metadata can be read, so there would be nothing to resolve it to.
        if values.get("metadataSourceDatabaseId"):
            _validate_id(values.get("metadataSourceDatabaseId"), allow_global=False)
        # executionGroupId becomes a GSI partition key; validate its format (ID rule) when supplied so
        # a malformed/oversized value cannot reach DynamoDB and 500 after the SFN start.
        if values.get("executionGroupId"):
            _validate_id(values.get("executionGroupId"))
        # outputFileBaseExecutionPathExtension is the (dynamic-tag-templated) sub-path outputs are
        # written under, relative to the output asset root. It becomes part of an S3 key, so reject
        # a '..' path segment, as written or percent-encoded (dot_dot_segment_refusal, the rule the
        # output write-back applies to each file key), and backslashes. It may contain "{{tag}}"
        # placeholders, so the remaining shape is normalized (not strictly validated) in the handler,
        # which re-checks the rendered value. None/"" is allowed.
        ext = values.get("outputFileBaseExecutionPathExtension")
        if ext:
            segment_refusal = dot_dot_segment_refusal(ext)
            if segment_refusal:
                raise ValueError("outputFileBaseExecutionPathExtension is invalid. " + segment_refusal)
            if "\\" in ext:
                raise ValueError("outputFileBaseExecutionPathExtension must not contain backslashes")
        # The per-pipeline parameter blocks are validated through PipelineExecutionParameters (the
        # templateId id rule, the tag key/value and aggregate-tag-list bounds, and the override body
        # cap) plus the pipelineId keys.
        _validate_pipeline_execution_parameters(values.get("pipelineExecutionParameters"))
        return values


class ExecuteWorkflowResponseModel(BaseModel, extra='ignore'):
    """Response to a successful execute: the new execution id (+ group id when set) and any non-fatal
    warnings surfaced by the cross-entity validator."""
    executionId: str
    executionGroupId: Optional[str] = None
    warnings: Optional[List[str]] = None


class ListExecutionsRequestModel(BaseModel, extra='ignore'):
    """Request body model for listing an asset's workflow executions.

    databaseId / assetId / (optional) workflowId arrive as path parameters and are validated in the
    handler. The body optionally carries the workflow's database to filter by a specific workflow.
    """
    workflowDatabaseId: Optional[str] = None

    @root_validator(skip_on_failure=True)
    def validate_fields(cls, values):
        from common.validators import validate
        (valid, message) = validate({
            'workflowDatabaseId': {
                'value': values.get('workflowDatabaseId', '') or '',
                'validator': 'ID',
                'allowGlobalKeyword': True,
                'optional': True
            }
        })
        if not valid:
            raise ValueError(message)
        return values


# Every main-row executionStatus a list can return, in display order. SKIPPED is the record of
# file-upload trigger launches a concurrency restriction refused. QUEUED is a run waiting for a slot of the
# workflow execution queue (app.workflows.executionQueue); it is not terminal.
EXECUTION_LIST_STATUSES = ("NEW", "QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "ABORTED", "TIMED_OUT", "SKIPPED")
EXCLUDE_STATUS_UNKNOWN_MESSAGE = (
    "excludeStatus must be one status, or a comma-separated list of statuses, from: "
    + ", ".join(EXECUTION_LIST_STATUSES) + ".")
EXCLUDE_STATUS_CONFLICT_MESSAGE = "excludeStatus cannot exclude the status that the status filter selects."


class ExecutionListStatusFilterModel(BaseModel, extra='ignore'):
    """The status query parameters of the asset and global execution lists.

    `status` is the existing exact-match filter and is passed through unvalidated, as before.
    `excludeStatus` (optional) names one status or a comma-separated list of them; every value must be
    one of EXECUTION_LIST_STATUSES, and it may not exclude the status `status` selects. Parsed into
    `excludedStatuses` (deduplicated, in the order given); empty when the parameter is absent."""
    status: Optional[str] = ""
    excludeStatus: Optional[str] = ""
    excludedStatuses: List[str] = []

    @root_validator(skip_on_failure=True)
    def validate_exclude_status(cls, values):
        raw = (values.get('excludeStatus') or '').strip()
        excluded = []
        if raw:
            for part in raw.split(','):
                value = part.strip()
                if value not in EXECUTION_LIST_STATUSES:
                    raise ValueError(EXCLUDE_STATUS_UNKNOWN_MESSAGE)
                if value not in excluded:
                    excluded.append(value)
        status = (values.get('status') or '').strip()
        if status and status in excluded:
            raise ValueError(EXCLUDE_STATUS_CONFLICT_MESSAGE)
        values['excludedStatuses'] = excluded
        return values


def parse_list_status_filter(query_params):
    """(excluded statuses, error message) for a list request's query parameters. The message is one of
    the two fixed texts above, never the caller's value."""
    params = query_params or {}
    try:
        model = ExecutionListStatusFilterModel(
            status=params.get('status') or '', excludeStatus=params.get('excludeStatus') or '')
    except ValueError as error:
        text = str(error)
        message = (EXCLUDE_STATUS_CONFLICT_MESSAGE if EXCLUDE_STATUS_CONFLICT_MESSAGE in text
                   else EXCLUDE_STATUS_UNKNOWN_MESSAGE)
        return [], message
    return list(model.excludedStatuses), ""


class RerunExecutionRequestModel(BaseModel, extra='ignore'):
    """Re-run reconstructs the execute request from stored records; the caller may optionally reuse
    the original executionGroupId or supply a new one."""
    executionGroupId: Optional[str] = Field(None, max_length=64)

    @root_validator(skip_on_failure=True)
    def validate_fields(cls, values):
        # Same GSI-partition-key format guard as the execute request.
        if values.get("executionGroupId"):
            _validate_id(values.get("executionGroupId"))
        return values


# Metadata collections of the execution-detail view that can be read a page at a time. 'input' is the
# asset/file input metadata, 'inputDatabase' the metadata-source databases' own metadata (the
# scope=='database' subset of the same table), and 'output' the per-pipeline output metadata.
DETAIL_METADATA_COLLECTION_INPUT = "input"
DETAIL_METADATA_COLLECTION_INPUT_DATABASE = "inputDatabase"
DETAIL_METADATA_COLLECTION_OUTPUT = "output"
DETAIL_METADATA_COLLECTIONS = (
    DETAIL_METADATA_COLLECTION_INPUT,
    DETAIL_METADATA_COLLECTION_INPUT_DATABASE,
    DETAIL_METADATA_COLLECTION_OUTPUT,
)


class DetailMetadataPageRequestModel(BaseModel, extra='ignore'):
    """Query parameters of the paged execution-detail metadata read. pageSize is clamped to the
    handler's MAX_DETAIL_METADATA_PAGE_SIZE; startingToken/NextToken are the opaque base64
    continuation (either name is accepted, matching the global execution list)."""
    collection: Optional[str] = DETAIL_METADATA_COLLECTION_INPUT
    pageSize: Optional[int] = Field(None, ge=1)
    startingToken: Optional[str] = Field(None, max_length=4096)
    NextToken: Optional[str] = Field(None, max_length=4096)
    pipelineId: Optional[str] = None

    @validator("collection", pre=True)
    def _default_collection(cls, v):
        if v is None or str(v).strip() == "":
            return DETAIL_METADATA_COLLECTION_INPUT
        return str(v).strip()

    @validator("pageSize", pre=True)
    def _blank_page_size(cls, v):
        # Query parameters arrive as strings, and an omitted one is often sent as "" rather than
        # dropped; that is "unspecified", not a parse failure, so it falls back to the default.
        if v is None or str(v).strip() == "":
            return None
        return v

    @root_validator(skip_on_failure=True)
    def validate_fields(cls, values):
        if values.get("collection") not in DETAIL_METADATA_COLLECTIONS:
            raise ValueError(f"collection must be one of: {', '.join(DETAIL_METADATA_COLLECTIONS)}")
        # pipelineId narrows the read to one step's rows and is compared against the stored
        # pipelineId, so it is validated with the same ID rule every other pipeline id uses.
        if values.get("pipelineId"):
            _validate_id(values.get("pipelineId"))
        return values

    def resolved_starting_token(self):
        """The supplied continuation token under either accepted name ("" when none)."""
        return (self.startingToken or self.NextToken or "").strip()


class DetailMetadataPageResponseModel(BaseModel, extra='ignore'):
    """One page of a detail metadata collection. Rows carry the same scrubbed shape the details view
    returns, so a client renders a page with the columns it already has. NextToken is absent on the
    last page."""
    Items: Optional[List[Dict[str, Any]]] = Field(default_factory=list)
    collection: str
    NextToken: Optional[str] = None


# File collections of the execution-detail view that can be read a page at a time. Distinct from the
# metadata collection set — files have NO inputDatabase analogue (that split is metadata-only). 'input'
# is the workflow-level input files; 'output' the per-pipeline output files.
DETAIL_FILE_COLLECTION_INPUT = "input"
DETAIL_FILE_COLLECTION_OUTPUT = "output"
DETAIL_FILE_COLLECTIONS = (
    DETAIL_FILE_COLLECTION_INPUT,
    DETAIL_FILE_COLLECTION_OUTPUT,
)


class DetailFilesPageRequestModel(BaseModel, extra='ignore'):
    """Query parameters of the paged execution-detail FILES read. Mirrors
    DetailMetadataPageRequestModel exactly except that collection is validated against
    DETAIL_FILE_COLLECTIONS (input|output, no inputDatabase). pageSize is clamped to the handler's
    page-size cap; startingToken/NextToken are the opaque base64 continuation (either name accepted,
    matching the metadata read and the global execution list). pipelineId narrows output files to one
    step."""
    collection: Optional[str] = DETAIL_FILE_COLLECTION_INPUT
    pageSize: Optional[int] = Field(None, ge=1)
    startingToken: Optional[str] = Field(None, max_length=4096)
    NextToken: Optional[str] = Field(None, max_length=4096)
    pipelineId: Optional[str] = None

    @validator("collection", pre=True)
    def _default_collection(cls, v):
        if v is None or str(v).strip() == "":
            return DETAIL_FILE_COLLECTION_INPUT
        return str(v).strip()

    @validator("pageSize", pre=True)
    def _blank_page_size(cls, v):
        # Query parameters arrive as strings, and an omitted one is often sent as "" rather than
        # dropped; that is "unspecified", not a parse failure, so it falls back to the default.
        if v is None or str(v).strip() == "":
            return None
        return v

    @root_validator(skip_on_failure=True)
    def validate_fields(cls, values):
        if values.get("collection") not in DETAIL_FILE_COLLECTIONS:
            raise ValueError(f"collection must be one of: {', '.join(DETAIL_FILE_COLLECTIONS)}")
        # pipelineId narrows the read to one step's output rows, compared against the stored
        # pipelineId, so it is validated with the same ID rule every other pipeline id uses.
        if values.get("pipelineId"):
            _validate_id(values.get("pipelineId"))
        return values

    def resolved_starting_token(self):
        """The supplied continuation token under either accepted name ("" when none)."""
        return (self.startingToken or self.NextToken or "").strip()


class DetailFilesPageResponseModel(BaseModel, extra='ignore'):
    """One page of a detail file collection, mirroring DetailMetadataPageResponseModel. Rows carry
    the same scrubbed file shape the details view returns. NextToken is absent on the last page."""
    Items: Optional[List[Dict[str, Any]]] = Field(default_factory=list)
    collection: str
    NextToken: Optional[str] = None


class ExecutionResultsPageRequestModel(BaseModel, extra='ignore'):
    """Query parameters of the paged /details/results read: the opaque base64 continuation under either
    accepted name (startingToken / NextToken), matching the files and metadata reads."""
    startingToken: Optional[str] = Field(None, max_length=4096)
    NextToken: Optional[str] = Field(None, max_length=4096)

    def resolved_starting_token(self):
        """The supplied continuation token under either accepted name ("" when none)."""
        return (self.startingToken or self.NextToken or "").strip()


class ExecutionResultsResponseModel(BaseModel, extra='ignore'):
    """One page of the /details/results response: the run's result rows that fit the response budget,
    concatenated in step then sort-key order, plus accounting for THIS page.

    NextToken is present while rows remain; concatenating resultContent across every page yields the
    whole result. resultContentTruncated is True when a row on this page was stored truncated or a
    single row larger than the budget was cut. A legacy/empty run returns the empty shape (resultContent
    "", flags/counts zero, no NextToken), never an error."""
    resultContent: Optional[str] = ""
    resultContentTruncated: Optional[bool] = False
    resultRowCount: Optional[int] = 0
    resultContentBytes: Optional[int] = 0
    NextToken: Optional[str] = None


class PermanentDeleteRequestModel(BaseModel, extra='ignore'):
    """Confirmation guard for permanently deleting an execution's DynamoDB records (admin-only)."""
    confirmDelete: bool = False

    # always=True so the guard fires even when confirmDelete is omitted (a plain @validator only runs
    # on supplied values, which would let an omitted field bypass the confirmation).
    @validator("confirmDelete", always=True)
    def validate_confirmation(cls, v):
        if not v:
            raise ValueError("confirmDelete must be true to permanently delete an execution")
        return v


class ResolvedPipelineConfig(BaseModel, extra='ignore'):
    """The result of the per-pipeline template-resolution phase (WB5.1). Not persisted directly; the
    handler uses it to write the config S3 file + the config-snapshot record and to render the
    pipeline's input configuration."""
    pipelineId: str
    pipelineDatabaseId: str
    templateId: Optional[str] = ""
    renderedConfig: Optional[str] = ""
    templateTags: Optional[List[Dict[str, Any]]] = Field(default_factory=list)
    customTemplateOverrideUsed: bool = False
    configFormat: Optional[str] = "json"


# Terminal statuses a `workflow.execution.completed` event announces: the status stored on the main
# execution row by the writer that finished the run (common.workflows.executionOutputs.TERMINAL_STATUSES).
WORKFLOW_EXECUTION_COMPLETED_STATUS_PATTERN = r'^(SUCCEEDED|FAILED|ABORTED|TIMED_OUT)$'


class WorkflowExecutionCompletedDetailModel(BaseModel, extra='ignore'):
    """The `detail` of a `workflow.execution.completed` orchestration-bus event, as a consumer parses
    it. The emitters build the detail through
    `common.workflows.executionRecords.workflow_execution_completed_event`: identifiers and ISO-8601
    UTC timestamps only. A main row with no recorded start date yields an empty `startedAt`, so the
    optional fields accept the empty string as absent."""
    executionId: str = Field(min_length=32, max_length=36, regex=execution_id_pattern)
    status: str = Field(regex=WORKFLOW_EXECUTION_COMPLETED_STATUS_PATTERN)
    workflowDatabaseId: Optional[str] = Field(None, max_length=256)
    workflowId: Optional[str] = Field(None, max_length=256)
    startedAt: Optional[str] = Field(None, regex=iso8601_utc_pattern)
    completedAt: Optional[str] = Field(None, regex=iso8601_utc_pattern)
    executionGroupId: Optional[str] = Field(None, max_length=64)

    @validator("workflowDatabaseId", "workflowId", "startedAt", "completedAt", "executionGroupId",
               pre=True)
    def _empty_is_absent(cls, v):
        return None if v == "" else v
