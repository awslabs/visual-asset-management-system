/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    FILE_UPLOAD_TRIGGER_TYPE,
    UPLOAD_SESSION_TRIGGER_FEATURE,
    UPLOAD_SESSION_TRIGGER_TYPE,
} from "../../common/constants/uploadSessionTrigger";
import type {
    UploadSessionFileMatchMode,
    UploadSessionOutcome,
} from "../../common/constants/uploadSessionTrigger";

export type ExecutionType = "Lambda" | "SQS" | "EventBridge" | "DeadlineCloud";
export type WaitForCallback = "Enabled" | "Disabled";
export type InputFileArity = "none" | "one" | "multi";
export type ConcurrencyRestriction = "none" | "perAsset" | "perInputFile" | "perInputFileVersion";
export type OutputLocationType = "asset" | "none";
export type ConfigFormat = "json" | "yaml" | "openjd" | "xml" | "raw";
export type TagType = "string" | "integer" | "number" | "boolean" | "string-list" | "enum";
export type ExecutionStatus =
    | "NEW"
    // Waiting for a slot of the workflow execution queue (app.workflows.executionQueue). Not terminal:
    // it starts on its own when a slot frees, and Abort removes it from the queue.
    | "QUEUED"
    | "RUNNING"
    | "SUCCEEDED"
    | "FAILED"
    | "ABORTED"
    | "TIMED_OUT"
    // A fileUpload trigger launch the workflow's concurrency restriction refused. One record per
    // blocking run and lock counts every launch that run refused; it never ran, so it has no logs,
    // no pipeline steps and nothing to abort.
    | "SKIPPED"
    // Legacy terminal value. No row this module reads carries it — the v2.5 upgrade rewrites a stored
    // COMPLETE to SUCCEEDED before the row is written — so it is accepted and rendered as a success
    // only so an unmapped value from an older record cannot fall through as a blank status.
    | "COMPLETE";

export interface PipelineExecutionConfig {
    executionType: ExecutionType;
    waitForCallback?: WaitForCallback;
    taskTimeout?: string;
    taskHeartbeatTimeout?: string;
    lambda?: { resourceId?: string };
    sqs?: { queueUrl?: string };
    eventBridge?: { busArn?: string; source?: string; detailType?: string };
    deadlineCloud?: {
        farmId?: string;
        queueId?: string;
        storageProfileId?: string;
        priority?: number;
        maxRetriesPerTask?: number;
        maxFailedTasksCount?: number;
        templateType?: string;
        template?: string;
    };
}

export interface PipelineSystemConfig {
    inputFileArity?: InputFileArity;
    assetScope?: Record<string, boolean>;
    metadataInputs?: Record<string, boolean>;
    requireTemplate?: boolean;
    allowCustomTemplateOverride?: boolean;
    auxPreviewPipelineSuffix?: string;
    inputFileFilters?: { allow?: string[]; exclude?: string[] };
}

export interface Pipeline {
    databaseId: string;
    pipelineId: string;
    pipelineName: string;
    category?: string;
    description?: string;
    enabled?: boolean;
    archived?: boolean;
    /** Shipped by a vamsSchema bundle; read-only through the API and UI except `enabled`. */
    isSystem?: boolean;
    executionConfig: PipelineExecutionConfig;
    systemConfig?: PipelineSystemConfig;
    /** Count of saved templates for this pipeline (present on list + details responses). */
    templateCount?: number;
    /** Present on the single-pipeline details response. */
    templates?: Array<Record<string, any>>;
}

/** Create body: pipelineId is null when the backend generates it. */
export type PipelineCreateRequest = Omit<Pipeline, "pipelineId"> & { pipelineId?: string | null };

export interface TagSchemaField {
    tagKey: string;
    type: TagType;
    required?: boolean;
    default?: any;
    label?: string;
    description?: string;
    enumValues?: any[];
}

export interface Template {
    // Create bodies carry databaseId; template responses key the owning database as
    // pipelineDatabaseId.
    databaseId?: string;
    pipelineDatabaseId?: string;
    pipelineId: string;
    templateId: string;
    templateName: string;
    description?: string;
    configFormat: ConfigFormat;
    configBody?: string;
    webFormJson?: string;
    allowCustomEdit?: boolean;
    inputInstructions?: string;
    overrides?: Record<string, any>;
    // At most one template per pipeline is the default (auto-selected first in pickers, and by the
    // backend when a require-template pipeline is executed without a templateId).
    isDefault?: boolean;
    tagSchema?: TagSchemaField[];
}

export interface SpecifiedPipelineRef {
    pipelineId: string;
    pipelineDatabaseId?: string;
    jobName?: string;
    defaultTemplateId?: string;
}

export interface WorkflowSystemConfig {
    inputFileArity?: InputFileArity;
    assetScope?: Record<string, boolean>;
    metadataInputs?: Record<string, boolean>;
    inputFileFilters?: { allow?: string[]; exclude?: string[] };
    concurrencyRestriction?: ConcurrencyRestriction;
    /** Caps on trigger launches per minute; an absent or 0 field is unlimited. */
    launchRate?: { perAssetPerMinute?: number; perWorkflowPerMinute?: number };
    outputTarget?: { locationType?: OutputLocationType; allowOverride?: boolean };
    // Whether a file written by ANOTHER workflow may fire this workflow's triggers. A workflow never
    // fires on output it wrote itself, whatever this is set to, so an A->A loop cannot be enabled.
    allowWorkflowTriggerChaining?: boolean;
    // Output path prefix used when an execution supplies none. Stored UNRESOLVED, so its {{tag}}
    // placeholders are substituted per run (e.g. "/{{jobName}}/" gives each run its own folder).
    defaultOutputFileBaseExecutionPathExtension?: string;
}

export interface Workflow {
    databaseId: string;
    workflowId: string;
    workflowName: string;
    category?: string;
    description?: string;
    subDashboardUrl?: string;
    enabled?: boolean;
    archived?: boolean;
    /** Shipped by a vamsSchema bundle; read-only through the API and UI except `enabled`. */
    isSystem?: boolean;
    specifiedPipelines: SpecifiedPipelineRef[];
    systemConfig?: WorkflowSystemConfig;
    workflow_arn?: string;
    aslSchemaVersion?: string;
    warnings?: string[];
    // Total executions for this workflow; present on list responses (computed server-side per page).
    executionCount?: number;
    // How many triggers the workflow has and how many are ENABLED; present on list responses.
    // Both are reported because they differ when a trigger exists but is switched off — the state
    // that explains a workflow which looks configured yet never fires.
    triggerCount?: number;
    triggersEnabledCount?: number;
}

/** Create body: workflowId is null when the backend generates it. */
export type WorkflowCreateRequest = Omit<Workflow, "workflowId"> & { workflowId?: string | null };

/**
 * The trigger types VAMS can configure. `fileUpload` is the only one implemented today; the editor is
 * driven by this list rather than by a hard-coded type, so adding one here surfaces it in the UI.
 */
export const TRIGGER_TYPES: ReadonlyArray<{
    type: string;
    label: string;
    description: string;
    /** Offered only while the deployment's feature list holds this switch. */
    feature?: string;
}> = [
    {
        type: FILE_UPLOAD_TRIGGER_TYPE,
        label: "File upload",
        description: "Runs the workflow when an uploaded file matches this trigger's filters.",
    },
    {
        type: UPLOAD_SESSION_TRIGGER_TYPE,
        label: "Upload session",
        description:
            "Runs the workflow once when an upload session completes, with the files that landed.",
        feature: UPLOAD_SESSION_TRIGGER_FEATURE,
    },
];

export type TriggerBaseType = string;

export interface WorkflowTrigger {
    /**
     * The trigger's KEY, and what the trigger endpoints take: the bare type for a workflow's first
     * trigger of that type, or `type#triggerId` for an additional one. A workflow may carry several
     * triggers of one type, each with its own filters and default templates.
     */
    triggerType: string;
    /** The plain type, for grouping and display. Absent on a row written before it was reported. */
    triggerBaseType?: TriggerBaseType | string;
    /** Distinguishes several triggers of one type; empty for a workflow's first trigger of a type. */
    triggerId?: string;
    enabled?: boolean;
    inputFileFilters?: { allow?: string[]; exclude?: string[] };
    defaultTemplateIds?: Record<string, string>;
    /**
     * Capability ids that keep the trigger from firing for an asset that holds one of them. Absent or
     * empty: it fires as before. The API keeps the stored list when a save omits it and clears it when a
     * save sends an empty list.
     */
    excludeAssetCapabilities?: string[];
    /**
     * uploadSession triggers only; a save replaces them as a whole, so a field left out is unset.
     * `fileMatchMode`: "any" launches with the landed files that pass the filters, "all" fires only when
     * every landed file passes. `outcome`: which completed sessions fire. The limits bound the files
     * the session landed.
     */
    fileMatchMode?: UploadSessionFileMatchMode;
    outcome?: UploadSessionOutcome;
    assetNamePattern?: string;
    minFiles?: number;
    maxFiles?: number;
    minTotalBytes?: number;
    maxTotalBytes?: number;
}

/** A trigger's plain type, falling back to splitting the key for a row that does not report it. */
export function triggerBaseTypeOf(trigger: WorkflowTrigger): string {
    return trigger.triggerBaseType || (trigger.triggerType || "").split("#")[0];
}

export interface ExecuteInputFile {
    databaseId: string;
    assetId: string;
    relativeFileKey: string;
    versionId?: string;
}

/**
 * One asset named purely as a metadata source. It carries no file key — a metadata source is an
 * entity, never a file — and is not an input file, so it takes no part in arity, input-file filters,
 * or output-target resolution.
 */
export interface MetadataSourceAsset {
    databaseId: string;
    assetId: string;
}

export interface PipelineExecutionParameters {
    templateId?: string;
    templateTags?: { key: string; value: any }[];
    customTemplateOverride?: string;
}

export interface ExecuteRequest {
    inputFiles: ExecuteInputFile[];
    // Metadata sources: entities whose stored metadata is captured into the run's metadata payload.
    // ONE concrete database ("GLOBAL" is rejected server-side) and any number of source assets.
    metadataSourceDatabaseId?: string;
    metadataSourceAssets?: MetadataSourceAsset[];
    outputAssetId?: string;
    outputDatabaseId?: string;
    // Optional base path (under the output asset) output files are written beneath; supports
    // dynamic-tag placeholders resolved at launch. Omitted = asset root.
    outputFileBaseExecutionPathExtension?: string;
    pipelineExecutionParameters?: Record<string, PipelineExecutionParameters>;
    executionGroupId?: string;
    triggerType?: "manual" | "fileUpload";
}

export interface Execution {
    workflowExecutionId: string;
    workflowId: string;
    workflowDatabaseId: string;
    executionStatus: ExecutionStatus;
    triggeredByUserId?: string;
    triggerType?: string;
    executionStartDate?: string;
    executionStopDate?: string;
    executionGroupId?: string;
    executionError?: string;
    // Output target of the run: "none" (results-only) or "asset" with the destination ids. Present on
    // the global list rows too — the backend projects them from the execution's configuration row,
    // which it already reads to authorize output-asset visibility.
    outputLocationType?: string;
    outputAssetId?: string;
    outputDatabaseId?: string;
    // The output kinds the run produced, a subset of ["File","Metadata","Result"] (File->Metadata->
    // Result order). Projected from the same configuration row; [] for a run that produced none and
    // for a legacy run whose row predates the attribute. No output content is on the list.
    outputTypes?: string[];
    // True for a run of a system workflow (copied from the workflow at launch). The lists leave these
    // out unless includeSystem applies; a run recorded before the flag existed reads false.
    isSystem?: boolean;
    // Present only on a SKIPPED record: how many trigger launches the blocking run refused, the lock
    // scope ("asset" | "assetFile" | "assetFileVersion") and the fixed reason the API returned.
    skippedLaunchCount?: number;
    skipScope?: string;
    skipReason?: string;
}

/** One file a refused trigger launch named, in the details `skip` block. */
export interface ExecutionSkipFile {
    databaseId: string;
    assetId: string;
    inputAssetFileKey: string;
    versionId?: string;
}

/**
 * The details view's `skip` block, sent only for a SKIPPED execution. `blockingExecutionId` is set
 * only when the API decided the caller may read that run; the page shows it as given and never infers
 * it.
 */
export interface ExecutionSkip {
    reason: string;
    scope: string;
    count: number;
    firstSkippedDate: string;
    lastSkippedDate: string;
    files: ExecutionSkipFile[];
    filesTruncated: boolean;
    blockingExecutionId?: string;
}

/** Status of a registered sub-process or of one of its stages, as resolved by the details API. */
export type SubExecutionStatus =
    | "RUNNING"
    | "SUCCEEDED"
    | "FAILED"
    | "ABORTED"
    | "TIMED_OUT"
    | "NOT_STARTED"
    | "UNKNOWN";

/** Where a sub-process's stage frame came from: its state machine definition, the history alone, or neither. */
export type StageSource = "definition" | "history" | "none";

/** One state of a registered sub-state-machine, with the status derived from its execution history. */
export interface SubExecutionStage {
    stageName: string;
    stateType: string;
    status: SubExecutionStatus;
    /** The stage failed but the state machine caught the error and ran on to its end state. */
    caught?: boolean;
    startDate?: string;
    stopDate?: string;
    error?: string;
    cause?: string;
    /** Task/Lambda schedulings seen for the stage; above 1 means the state retried. */
    attempts?: number;
    /** Map-state iteration counts; absent when the map is distributed. */
    iterations?: { started: number; succeeded: number; failed: number; aborted: number };
    /** A Distributed Map, whose children are separate executions this view does not enumerate. */
    distributed?: boolean;
    /** The AWS Batch job a `.sync` task submitted, when the history carried it. */
    batch?: { jobId?: string; logStreamName?: string };
}

/** A sub-process a pipeline step registered for itself, with its resolved status and stages. */
export interface SubExecution {
    resourceType: string;
    label?: string;
    stageName?: string;
    /** Whether VAMS can stop this type on abort; `false` for a type it only tracks and displays. */
    abortable?: boolean;
    /** Name tail of the state machine or job, never its ARN. */
    resourceName?: string;
    status: SubExecutionStatus;
    startDate?: string;
    stopDate?: string;
    error?: string;
    cause?: string;
    stageSource: StageSource;
    stagesTruncated?: boolean;
    historyTruncated?: boolean;
    /** Empty, with `stagesTruncated` set, when the details response dropped stages to stay inside
     *  its size budget (`truncatedCollections` then names `pipelines.subExecutions`). */
    stages?: SubExecutionStage[];
    /** The registered AWS Batch job's id and container stream, when resourceType is `batchJob`. */
    batch?: { jobId?: string; logStreamName?: string };
    /** The registered AWS Deadline Cloud job's farm, queue, and job ids, when resourceType is
     *  `deadlineCloudJob`. */
    deadline?: { farmId?: string; queueId?: string; jobId?: string };
    /** The registered SageMaker training job's name, or pipeline execution's pipeline name and
     *  execution id, when resourceType is `sageMakerTrainingJob` or `sageMakerPipelineExecution`.
     *  Names and ids only, never an ARN. */
    sageMaker?: { trainingJobName?: string; pipelineName?: string; pipelineExecutionId?: string };
}

/** A registered sub-process of a type VAMS cannot stop, as the abort response lists it. `locator` is
 *  the registered id, or the final segment of a registered ARN — never the ARN itself. A group
 *  abort's entries also carry `executionId`, the member execution the sub-process belongs to. */
export interface NotAbortableSubExecution {
    resourceType: string;
    label?: string;
    stageName?: string;
    locator?: string;
    executionId?: string;
}

/** One log a pipeline step's logs can be read from; `logId` is what the logs API takes to select it. */
export interface AvailableLog {
    logId: string;
    kind: "invocation" | "registered" | "subStateMachine" | "deadlineCloudJob";
    label: string;
    sourceType: string;
    stageName: string;
    logGroupName: string;
    logStreamName: string;
    logStreamPrefix: string;
}

/**
 * How a full-mode logs read went for one source. `denied` is a refused permission and `notFound` a
 * missing log group; `error` is a read that failed for any other reason (throttling, an invalid
 * CloudWatch token, an unparseable location).
 */
export type LogSourceStatus =
    | "read"
    | "denied"
    | "notFound"
    | "empty"
    | "skipped"
    | "unscoped"
    | "error";

/** An `availableLogs` entry as reported back by a full-mode logs read, with the outcome of reading it. */
export interface LogSourceReport extends AvailableLog {
    status: LogSourceStatus;
    eventCount?: number;
}

/**
 * One pipeline step of the details response. The step carries many more recorded keys (template
 * snapshot, rendered configuration, settings) that the detail page reads dynamically; only the keys
 * the typed consumers depend on are declared.
 */
export interface ExecutionDetailPipeline {
    pipelineId?: string;
    pipelineExecutionId?: string;
    name?: string;
    executionStatus?: string;
    /** Every log this step's logs can be read from; present on every details response. */
    availableLogs?: AvailableLog[];
    /** Present only when details were requested with includeSubExecutions=true. */
    subExecutions?: SubExecution[];
    subExecutionsTruncated?: boolean;
    subExecutionWarnings?: string[];
    [key: string]: any;
}

/** Status of one output file's copy into the asset (large object copy engine job). */
export type OutputIngestionFileStatus = "QUEUED" | "RUNNING" | "SUCCEEDED" | "FAILED" | "CANCELLED";

export interface OutputIngestionFile {
    relativeKey: string;
    status: OutputIngestionFileStatus;
    bytesTotal: number;
    /** 0 while the copy is not planned yet (QUEUED). */
    partsTotal: number;
    partsDone: number;
    /** Generic reason, set only for FAILED or CANCELLED. */
    error?: string;
}

/** Progress of a RUNNING execution whose output files over 1 GiB are being copied into the asset. */
export interface OutputIngestion {
    filesTotal: number;
    filesDone: number;
    bytesTotal: number;
    bytesDone: number;
    /** At most 100 files; absent from older backends. */
    files?: OutputIngestionFile[];
    filesTruncated?: boolean;
}

export interface ExecutionDetail extends Execution {
    /**
     * "INGESTING_OUTPUTS" while the RUNNING execution's output files over 1 GiB are being copied
     * into the asset; absent for every other execution, including every terminal one.
     */
    executionPhase?: string;
    outputIngestion?: OutputIngestion;
    /**
     * The workflow's systemConfig, read LIVE from the workflow record — so it reflects the workflow as
     * it stands now, not necessarily as it was when this execution ran. Per-step settings below ARE the
     * recorded snapshot; a settings view must label the difference.
     */
    workflowSystemConfig?: Record<string, any>;
    workflowName?: string;
    workflowDescription?: string;
    /**
     * The published workflow state machine version this execution started on; null for a run started
     * before versions were recorded.
     */
    workflowVersion?: number | null;
    /**
     * Whether the workflow still runs that version. False once its state machine has been redeployed
     * since the run: every save from the workflow builder redeploys it, as does an API or CLI
     * update that supplies the step list, and so does a pipeline change to a setting the state
     * machine encodes. workflowSystemConfig and the pipeline names are read live and are not
     * tracked by it. Null when either version is unrecorded.
     */
    workflowVersionCurrent?: boolean | null;
    pipelines?: ExecutionDetailPipeline[];
    inputFiles?: any[];
    inputMetadata?: any[];
    /** A metadata-source database's own metadata — its own collection because it belongs to no asset. */
    inputDatabaseMetadata?: any[];
    outputs?: { files?: any[]; metadata?: any[]; results?: any[] };
    /**
     * Names of the collections the server returned partial, because the run exceeded the per-collection
     * bound: "inputFiles", "inputMetadata", "inputDatabaseMetadata", "outputs.files",
     * "outputs.metadata", "outputs.results". A named section holds fewer rows than the run produced,
     * and there is no token to fetch the rest — so it must be shown as partial, never as the full set.
     * "pipelines.subExecutions" names the case where every sub-process kept its summary but lost its
     * stage list to the response size budget.
     */
    truncatedCollections?: string[];
    // outputLocationType / outputAssetId / outputDatabaseId are inherited from Execution.
    outputFileBaseExecutionPathExtension?: string;
    /** When a run that waited in the workflow execution queue was queued and when it ran. */
    queuedAt?: string;
    runStartDate?: string;
    /** Why, how often and for which files a SKIPPED record's launches were refused. */
    skip?: ExecutionSkip;
}

export interface ExecuteResponse {
    executionId?: string;
    executionGroupId?: string;
    warnings?: string[];
}

/** One lane of the workflow execution queue status (GET /workflows/executions/queue). */
export interface ExecutionQueueLane {
    lane: "user" | "system";
    inFlight: number;
    queued: number;
    oldestQueuedAgeSeconds: number;
    /** 0 is unlimited. */
    maxInFlight: number;
    maxQueued: number;
}

export interface ExecutionQueueStatus {
    enabled: boolean;
    fairness?: string;
    maxQueueWaitHours?: number;
    lanes: ExecutionQueueLane[];
}
