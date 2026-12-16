/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { apiClient } from "./apiClient";
import { requestFailureMessage, writeFailureMessage } from "./networkFailure";

// --- Schema body (vams-rules-v1) ---

export const VAMS_RULES_V1_FORMAT = "vams-rules-v1";

export type ComplianceEnforcementLevel = "quarantine" | "warn" | "inform";

export type ComplianceRuleType =
    | "pipeline"
    | "metadata"
    | "relationship"
    | "fileStructure"
    | "versionCoverage"
    | "assetAttributes";

/** Every rule type of the vams-rules-v1 format, in the order the editor offers them. */
export const COMPLIANCE_RULE_TYPES: ComplianceRuleType[] = [
    "pipeline",
    "metadata",
    "relationship",
    "fileStructure",
    "versionCoverage",
    "assetAttributes",
];

/**
 * Where a pipeline rule's workflow lives and which pipeline inside it produces the checked
 * output. The workflow and pipeline database ids may each be a database id or GLOBAL.
 */
export interface CompliancePipelineRef {
    databaseId: string;
    workflowId: string;
    pipelineDatabaseId: string;
    pipelineId: string;
    templateId?: string;
}

export interface ComplianceTolerance {
    operator: "lte" | "gte" | "eq" | "between";
    value?: number;
    min?: number;
    max?: number;
    epsilon?: number;
}

export interface CompliancePipelineCheck {
    name: string;
    description?: string;
    outputField: string;
    tolerance: ComplianceTolerance;
}

/**
 * How a pipeline rule selects the asset files handed to the workflow at launch.
 * `matching` (the default) lists the asset's files and keeps those passing the workflow's and
 * pipeline's own input filters plus the rule's `filter` globs; `wholeAsset` sends the asset root
 * (only where the workflow permits it); `explicit` sends exactly the listed asset-relative keys.
 */
export type CompliancePipelineInputFilesMode = "matching" | "wholeAsset" | "explicit";

export interface CompliancePipelineInputFiles {
    mode: CompliancePipelineInputFilesMode;
    /** Glob allow list applied after the workflow's and pipeline's filters (`matching` only). */
    filter?: string[];
    /** Asset-relative `/path` keys (`explicit` only, at least one). */
    keys?: string[];
}

export const PIPELINE_INPUT_FILES_MODES: CompliancePipelineInputFilesMode[] = [
    "matching",
    "wholeAsset",
    "explicit",
];

export const DEFAULT_PIPELINE_INPUT_FILES: CompliancePipelineInputFiles = { mode: "matching" };

export interface CompliancePipelineRule {
    ruleType: "pipeline";
    enforcement: ComplianceEnforcementLevel;
    pipelineRef: CompliancePipelineRef;
    /** Absent means `{ mode: "matching" }`. */
    inputFiles?: CompliancePipelineInputFiles;
    inputParameters?: Record<string, any>;
    checks: CompliancePipelineCheck[];
}

/**
 * Which metadata a metadata rule validates: the asset's own (`asset`, the default), each current
 * file's metadata (`files`) or attributes (`fileAttributes`), or each asset link's metadata
 * (`links`). The referenced metadata schema must be of the matching entity type.
 */
export type ComplianceMetadataScope = "asset" | "files" | "fileAttributes" | "links";

export const COMPLIANCE_METADATA_SCOPES: ComplianceMetadataScope[] = [
    "asset",
    "files",
    "fileAttributes",
    "links",
];

export interface ComplianceMetadataRule {
    ruleType: "metadata";
    enforcement: ComplianceEnforcementLevel;
    /** Without `databaseId` the schema is looked up in the evaluated asset's database, then GLOBAL. */
    metadataSchemaRef: { databaseId?: string; schemaName: string };
    /** Absent means `asset`. */
    scope?: ComplianceMetadataScope;
    /** `files` / `fileAttributes` only: regular expressions a file path must match (any one). */
    includePaths?: string[];
    /** `files` / `fileAttributes` only: regular expressions of file paths left out. */
    excludePaths?: string[];
    /** `links` only; absent means both directions. */
    linkDirection?: "parents" | "children" | "related";
    /** `links` only; absent means either relationship type. */
    relationshipType?: "parentChild" | "related";
    checks: {
        name: string;
        description?: string;
        validateRequired?: boolean;
        validateTypes?: boolean;
        additionalRequiredFields?: string[];
    }[];
}

export interface ComplianceRelationshipRule {
    ruleType: "relationship";
    enforcement: ComplianceEnforcementLevel;
    checks: {
        name: string;
        description?: string;
        direction: "parents" | "children" | "related";
        relationshipType: "parentChild" | "related";
        minCount?: number;
        maxCount?: number;
    }[];
}

/**
 * Checks over the asset's current, non-archived files. Patterns are regular expressions searched in
 * each file's asset-relative path without its leading `/`.
 */
export interface ComplianceFileStructureCheck {
    name: string;
    description?: string;
    /** Every pattern must match at least one file. */
    requiredPaths?: string[];
    /** No file may match any pattern. */
    forbiddenPaths?: string[];
    minFiles?: number;
    maxFiles?: number;
}

export interface ComplianceFileStructureRule {
    ruleType: "fileStructure";
    enforcement: ComplianceEnforcementLevel;
    checks: ComplianceFileStructureCheck[];
}

/** Every current file not matched by `excludePaths` has its current version in an asset version. */
export interface ComplianceVersionCoverageCheck {
    name: string;
    description?: string;
    excludePaths?: string[];
}

export interface ComplianceVersionCoverageRule {
    ruleType: "versionCoverage";
    enforcement: ComplianceEnforcementLevel;
    checks: ComplianceVersionCoverageCheck[];
}

export type ComplianceAssetAttributeField = "assetName" | "description" | "tags";

/**
 * One check on the asset row. `assetName` and `description` take exactly one of `matches` /
 * `notMatches`; `tags` takes at least one of `requiredTags`, `forbiddenTags`, `minTags`.
 */
export interface ComplianceAssetAttributeCheck {
    name: string;
    description?: string;
    field: ComplianceAssetAttributeField;
    matches?: string;
    notMatches?: string;
    requiredTags?: string[];
    forbiddenTags?: string[];
    minTags?: number;
}

export interface ComplianceAssetAttributesRule {
    ruleType: "assetAttributes";
    enforcement: ComplianceEnforcementLevel;
    checks: ComplianceAssetAttributeCheck[];
}

export type ComplianceRule =
    | CompliancePipelineRule
    | ComplianceMetadataRule
    | ComplianceRelationshipRule
    | ComplianceFileStructureRule
    | ComplianceVersionCoverageRule
    | ComplianceAssetAttributesRule;

export interface VamsRulesV1SchemaBody {
    schemaFormat: typeof VAMS_RULES_V1_FORMAT;
    extends?: string;
    rules: Record<string, ComplianceRule>;
}

/** A schema body is either a vams-rules-v1 rule set or a JSON Schema (draft-07 subset). */
export type ComplianceSchemaBody = VamsRulesV1SchemaBody | Record<string, any>;

/**
 * The format of a schema record as the listing reports it: `legacy` marks a row whose body is not a
 * vams-rules-v1 document. A legacy schema cannot be bound, updated or evaluated; it is kept only
 * so it can be found and deleted.
 */
export type ComplianceSchemaFormat = typeof VAMS_RULES_V1_FORMAT | "legacy";

/**
 * The caller's allowed actions on one listed item, computed by the service. A response that
 * predates the field carries none; `itemAllows` then defers to the route-level check alone.
 */
export interface ItemPermissions {
    [action: string]: boolean | undefined;
}

/**
 * Whether the item's `permissions` allow `action`. An item without `permissions` (a response that
 * predates them) allows it, so the page falls back to its route-level gating.
 */
export const itemAllows = (
    item: { permissions?: ItemPermissions } | null | undefined,
    action: string
): boolean => {
    if (!item?.permissions) return true;
    return item.permissions[action] === true;
};

export interface ComplianceSchema {
    schemaName: string;
    description?: string;
    /** The database the schema is available to: "GLOBAL" (every database) or one database id. */
    databaseId?: string;
    schemaBody: ComplianceSchemaBody;
    /** Derived by the backend from the body; absent on a response that predates the field. */
    schemaFormat?: ComplianceSchemaFormat;
    version?: number;
    createdAt?: string;
    updatedAt?: string;
    isSystem?: boolean;
    /** Listing only: `edit`, `delete` and `bind` (see `itemAllows`). */
    permissions?: ItemPermissions;
}

/**
 * The listed schemas a binding picker offers: those the service marks bindable for the caller
 * (readable, a vams-rules-v1 body, and the binding permission in the listing's database).
 */
export const bindableSchemas = (schemas: ComplianceSchema[]): ComplianceSchema[] =>
    schemas.filter((schema) => itemAllows(schema, "bind"));

/** The schema listing with the scopes the caller may create a schema in (unfiltered listing). */
export interface ComplianceSchemaListing {
    schemas: ComplianceSchema[];
    /** `GLOBAL` and database ids; absent on a response that predates the field. */
    createScopes?: string[];
}

/** The format of a schema record, derived from its body when the record does not carry it. */
export const complianceSchemaFormat = (schema: ComplianceSchema): ComplianceSchemaFormat => {
    if (schema.schemaFormat === VAMS_RULES_V1_FORMAT || schema.schemaFormat === "legacy") {
        return schema.schemaFormat;
    }
    return (schema.schemaBody as any)?.schemaFormat === VAMS_RULES_V1_FORMAT
        ? VAMS_RULES_V1_FORMAT
        : "legacy";
};

/**
 * States of an asset's compliance record. `exception` is a quarantine verdict the asset is
 * released from by a granted exception; it holds until the exception is revoked or superseded.
 * `archived` is never stored: the asset-state read reports it for an archived asset, which is not
 * evaluated while it is archived, with the stored state as `recordedComplianceState`.
 */
export type ComplianceStateValue =
    | "unknown"
    | "pending_evaluation"
    | "compliant"
    | "non_compliant"
    | "quarantined"
    | "exception"
    | "archived";

/**
 * Status of an asset's last evaluation. `error` means it produced no verdict — every rule errored
 * or the schema could not be loaded — so `complianceState` is the state the asset held before it.
 */
export type ComplianceLastEvaluationStatus = "error" | "completed" | "pending_pipeline";

export interface ComplianceState {
    databaseId: string;
    assetId: string;
    complianceState: ComplianceStateValue;
    /** Set when `complianceState` is `archived`: the state the record holds, which applies again once the asset is unarchived. */
    recordedComplianceState?: ComplianceStateValue;
    schemaName?: string;
    lastEvaluationAt?: string;
    lastEvaluatedAt?: string;
    lastEvaluationId?: string;
    lastEvaluationStatus?: ComplianceLastEvaluationStatus;
    schemaSource?: string;
    /** The record's last change of any kind (an evaluation, a binding change, a release). */
    updatedAt?: string;
    /**
     * When the asset's current quarantine started: kept while it stays quarantined (a binding
     * change that keeps the quarantine does not move it), null once it is released, granted an
     * exception or evaluated to another state.
     */
    quarantinedAt?: string | null;
    quarantineReason?: string | null;
    /**
     * While quarantined: the failure reason of each failed pipeline rule's workflow execution,
     * beside `quarantineReason` (which holds the rules' messages). `executionFailureReason` is
     * present only when the caller may read that execution.
     */
    quarantineExecutionFailures?: ComplianceExecutionFailure[] | null;
    /** Exception fields are set while an exception is active on the record. */
    exceptionGranted?: boolean;
    exceptionReason?: string;
    exceptionGrantedBy?: string;
    exceptionGrantedAt?: string;
    /** The schema and its version the exception was granted against. */
    exceptionSchemaName?: string;
    exceptionSchemaVersion?: number;
    /**
     * Set on a quarantined record by a binding change, or by an evaluation whose pipeline rules
     * are running or waiting (`evaluationPending`): the asset stays quarantined until an
     * evaluation's verdict decides it. `awaitingReevaluationSchema` names the schema that
     * evaluation uses (absent when the binding was removed and none applies).
     */
    awaitingReevaluationSince?: string;
    awaitingReevaluationSchema?: string;
    awaitingReevaluationReason?:
        | "schemaBound"
        | "schemaUnbound"
        | "overrideSet"
        | "overrideCleared"
        | "evaluationPending";
}

/**
 * The line that says a quarantined record awaits re-evaluation (after a binding change, or while
 * an evaluation's pipeline rules run or wait), or null. Shown on the Quarantine list and the
 * asset's Compliance tab.
 */
export const awaitingReevaluationText = (state?: ComplianceState | null): string | null => {
    if (!state?.awaitingReevaluationSince) return null;
    if (state.awaitingReevaluationReason === "evaluationPending") {
        const schema = state.awaitingReevaluationSchema
            ? ` under ${state.awaitingReevaluationSchema}`
            : "";
        return `Awaiting re-evaluation: an evaluation${schema} is waiting for its pipeline rules, and the quarantine holds until its verdict.`;
    }
    if (state.awaitingReevaluationSchema) {
        return `Awaiting re-evaluation under ${state.awaitingReevaluationSchema}: the schema binding changed, and the quarantine holds until an evaluation decides it.`;
    }
    return "Awaiting re-evaluation: the schema binding was removed, and the quarantine holds until it is released or a schema is bound and evaluates it.";
};

/**
 * A database binding change applied to the database's asset records in the background (D161): a
 * bind, a schema change, a removal, or automatic evaluation turned on with assets still pending.
 * `status` is the API's: `applying` while it runs, `stalled` when it made no progress for a while
 * (the same change resumes it), `applied` or `failed` once it ended (`reason` says why it failed or
 * stalled). The counts grow while it runs.
 */
export interface ComplianceBindingApply {
    applyId: string;
    operation: "bind" | "change" | "unbind" | "evaluatePending";
    status: "applying" | "stalled" | "applied" | "failed";
    schemaName?: string | null;
    previousSchema?: string | null;
    assetCount: number;
    assetsProcessed: number;
    assetsPendingEvaluation: number;
    assetsKeptQuarantined: number;
    removedComplianceRecords: number;
    evaluationsQueued: number;
    startedAt?: string;
    lastProgressAt?: string;
    finishedAt?: string;
    reason?: string;
    /**
     * With automatic evaluation on, the evaluations the change queues once every record carries
     * the binding: `queueing` (a share at a time, so they never flood the queue), `stalled` (the
     * same change resumes it), `queued`, or `cancelled` (`evaluationReason`: a later change, or
     * automatic evaluation turned off). Absent when the change queues none. It does not hold the
     * database: another change or Evaluate All may run meanwhile.
     */
    evaluationStatus?: "queueing" | "stalled" | "queued" | "cancelled";
    evaluationsToQueue?: number;
    evaluationReason?: string;
}

export const BINDING_EVALUATIONS_QUEUEING = "queueing";
export const BINDING_EVALUATIONS_STALLED = "stalled";

export const BINDING_APPLY_APPLYING = "applying";
export const BINDING_APPLY_STALLED = "stalled";
export const BINDING_APPLY_APPLIED = "applied";
export const BINDING_APPLY_FAILED = "failed";

/**
 * The answer of a schema bind or unbind. `changed` is false for a bind of the binding in force. A
 * change applied in the background (HTTP 202) carries `applyStatus`, `applyId`, `assetCount` and
 * `apply`; its counts come with the binding read once it ends. A request that repeated a stalled
 * change carries `resumed: true`.
 */
export interface ComplianceBindingResult {
    message?: string;
    changed?: boolean;
    assetsPendingEvaluation?: number;
    assetsKeptQuarantined?: number;
    evaluationsQueued?: number;
    removedComplianceRecords?: number;
    applyStatus?: ComplianceBindingApply["status"];
    applyId?: string;
    assetCount?: number;
    apply?: ComplianceBindingApply;
    resumed?: boolean;
}

/** Delays (ms) between the binding reads that follow a change being applied: backing off to 15 s. */
export const BINDING_APPLY_POLL_DELAYS_MS = [2000, 3000, 5000, 8000, 10000, 15000];

export const bindingApplyPollDelay = (attempt: number): number =>
    BINDING_APPLY_POLL_DELAYS_MS[Math.min(attempt, BINDING_APPLY_POLL_DELAYS_MS.length - 1)];

/**
 * A count as the compliance pages and their messages show it: grouped by thousands ("2,500"),
 * the same on every tile, header, progress line and alert (D165).
 */
export const formatCount = (count: number | null | undefined): string =>
    (typeof count === "number" && Number.isFinite(count) ? count : 0).toLocaleString("en-US");

const assetsText = (count: number): string =>
    `${formatCount(count)} ${count === 1 ? "asset" : "assets"}`;

/** What a change being applied says while it runs: "Applying the binding to 2,500 assets". */
export const bindingApplyProgressText = (apply: ComplianceBindingApply): string => {
    const total = assetsText(apply.assetCount);
    if (apply.operation === "unbind") return `Removing the binding from ${total}`;
    if (apply.operation === "evaluatePending") return `Queueing the evaluations of ${total}`;
    return `Applying the binding to ${total}`;
};

/** What an ended (or stalled) change did, in one sentence for the page's messages. */
export const bindingApplyOutcomeText = (apply: ComplianceBindingApply): string => {
    if (apply.status === BINDING_APPLY_FAILED) {
        return `The binding change did not finish: ${apply.reason || "it failed"}.`;
    }
    if (apply.status === BINDING_APPLY_STALLED) {
        return `The binding change stopped while it was being applied: ${
            apply.reason || "repeat the same change to resume it"
        }.`;
    }
    const parts: string[] = [];
    if (apply.operation === "evaluatePending") {
        parts.push(`The evaluations of ${assetsText(apply.evaluationsQueued)} were queued.`);
        return parts.join(" ");
    }
    if (apply.operation === "unbind") {
        parts.push(
            `The binding was removed from ${assetsText(apply.assetsProcessed)}: ${formatCount(
                apply.removedComplianceRecords
            )} compliance ${apply.removedComplianceRecords === 1 ? "record" : "records"} removed.`
        );
    } else {
        parts.push(
            `The binding was applied to ${assetsText(apply.assetsProcessed)}: ${formatCount(
                apply.assetsPendingEvaluation
            )} pending evaluation.`
        );
    }
    const kept = apply.assetsKeptQuarantined;
    if (kept > 0) {
        parts.push(
            `${formatCount(kept)} quarantined ${
                kept === 1 ? "asset stays" : "assets stay"
            } quarantined until re-evaluated.`
        );
    }
    if (apply.evaluationStatus === BINDING_EVALUATIONS_QUEUEING) {
        parts.push(
            `The evaluations of ${assetsText(apply.evaluationsToQueue || 0)} are being queued.`
        );
    } else if (apply.evaluationsQueued > 0) {
        parts.push(
            `${formatCount(apply.evaluationsQueued)} ${
                apply.evaluationsQueued === 1 ? "evaluation was" : "evaluations were"
            } queued.`
        );
    }
    return parts.join(" ");
};

/** The evaluations phase while it runs: "120 of 2,500 evaluations queued". */
export const bindingEvaluationsProgressText = (apply: ComplianceBindingApply): string =>
    `${formatCount(apply.evaluationsQueued)} of ${formatCount(
        apply.evaluationsToQueue
    )} evaluations queued`;

export type ComplianceEvaluationVerdict =
    | "compliant"
    | "non_compliant"
    | "quarantined"
    | "pending_pipeline"
    | "error";

/**
 * Outcome of one rule. `status` `error` is a non-verdict result: the rule's tooling failed (an
 * input selection that could not be satisfied, a launch that did not start), so `passed` is false
 * but the rule's enforcement did not apply to the verdict.
 */
export interface ComplianceRuleResult {
    ruleName: string;
    ruleType: ComplianceRuleType;
    enforcement: ComplianceEnforcementLevel;
    passed: boolean;
    status?: "evaluated" | "error";
    message?: string | null;
    measured?: Record<string, any> | null;
    expected?: Record<string, any> | null;
    /** The workflow execution a pipeline rule ran in. */
    executionId?: string | null;
    /**
     * Why that execution failed, as the execution recorded it. Present only when the execution did
     * not succeed and the caller may read the execution; `message` stays the generic outcome.
     */
    executionFailureReason?: string | null;
}

/** A failed pipeline rule's execution, as a quarantined asset's state lists it. */
export interface ComplianceExecutionFailure {
    ruleName: string;
    executionId: string;
    /** Present only when the caller may read the execution. */
    executionFailureReason?: string | null;
}

/** The rules' execution failure reasons the caller may read, as `{ruleName, reason}`. */
export const executionFailureReasons = (
    entries: Array<ComplianceRuleResult | ComplianceExecutionFailure> | null | undefined
): Array<{ ruleName: string; reason: string }> =>
    (entries || [])
        .filter((entry) => !!entry?.executionFailureReason)
        .map((entry) => ({ ruleName: entry.ruleName, reason: entry.executionFailureReason! }));

export interface EvaluationRecord {
    evaluationId: string;
    databaseId: string;
    assetId: string;
    schemaName: string;
    /** Version of the schema the evaluation read. */
    schemaVersion?: number | null;
    result: ComplianceEvaluationVerdict;
    verdict?: ComplianceEvaluationVerdict;
    status?: "pending_pipeline" | "completed" | "error";
    violations?: string[];
    /** The rule results, JSON-encoded on the history listing. */
    ruleResults?: string | ComplianceRuleResult[];
    /** At least one rule errored; its name is in `errorRules` and it did not count toward the verdict. */
    hasRuleErrors?: boolean;
    errorRules?: string[];
    evaluatedAt: string;
    /** Workflow execution a pipeline rule launched; set once the execution has started. */
    executionId?: string;
    pipelineRuleName?: string;
    /** The verdict was computed while an exception held the asset released from quarantine. */
    exceptionApplied?: boolean;
    /** One entry per pipeline rule of the evaluation and how far its workflow execution got. */
    pipelineExecutions?: CompliancePipelineExecutionEntry[];
    /**
     * Set when the evaluation was closed without a verdict: `superseded` (a newer evaluation of the
     * asset began while a rule waited), `assetArchived`, `assetDeleted` or `databaseDeleted`.
     * `errorMessage` then says why ("Not completed: ...").
     */
    closedReason?: string;
    errorMessage?: string;
    /**
     * Set when the verdict is recorded but did not change the asset's state: a release
     * (`released`) or an exception grant (`exceptionGranted`) made after the evaluation began
     * outranked it, the asset's schema binding changed after it began (`bindingChanged`), or its
     * outcome could not be written to the asset (`notRecorded`). `notAppliedMessage` says so in
     * words ("Not applied: ...").
     */
    notApplied?: "released" | "exceptionGranted" | "bindingChanged" | "notRecorded" | string;
    notAppliedMessage?: string;
}

/** Shown for an evaluation closed without a verdict. */
export const EVALUATION_NOT_COMPLETED_LABEL = "Not completed";

/** Shown beside the verdict of an evaluation whose outcome did not change the asset's state. */
export const EVALUATION_NOT_APPLIED_LABEL = "Not applied";

/**
 * Why an evaluation's verdict did not change the asset's state, as the API recorded it
 * (`notAppliedMessage`), or null for an evaluation whose outcome was applied.
 */
export const evaluationNotAppliedMessage = (evaluation: EvaluationRecord): string | null =>
    evaluation.notApplied
        ? evaluation.notAppliedMessage ||
          "Not applied: this evaluation's outcome did not change the asset"
        : null;

type ComplianceStateListener = (
    databaseId: string,
    assetId: string,
    state: ComplianceState
) => void;
const complianceStateListeners = new Set<ComplianceStateListener>();

/**
 * Share an asset's compliance state just read from `GET /compliance/state` with the other views of
 * the asset page (the header badge), so a Compliance-tab action (Evaluate Now, release, an
 * exception) shows there without a reload. The state is the API's answer, passed on as read.
 */
export const announceComplianceState = (
    databaseId: string,
    assetId: string,
    state: ComplianceState
): void => {
    complianceStateListeners.forEach((listener) => listener(databaseId, assetId, state));
};

/** Follow `announceComplianceState`; returns the function that stops following. */
export const onComplianceStateAnnounced = (listener: ComplianceStateListener): (() => void) => {
    complianceStateListeners.add(listener);
    return () => {
        complianceStateListeners.delete(listener);
    };
};

/**
 * Why an evaluation was closed without a verdict, as the API recorded it, or null for an evaluation
 * that ran to its verdict (or is still running). Such an evaluation shows this text instead of a
 * verdict, its rule errors or waiting rules.
 */
export const evaluationClosedMessage = (evaluation: EvaluationRecord): string | null =>
    evaluation.closedReason ? evaluation.errorMessage || EVALUATION_NOT_COMPLETED_LABEL : null;

/**
 * How far a pipeline rule's workflow execution got: `starting` (launch not yet attempted),
 * `pending` (launched, awaiting its end), `waiting` (another execution of the workflow holds its
 * concurrency lock on the asset; the rule starts when that execution ends), `launching` (a waiting
 * rule's launch is under way), `completed`, or `not_started` (the launch failed).
 */
export interface CompliancePipelineExecutionEntry {
    ruleName: string;
    executionId?: string;
    status: "starting" | "pending" | "waiting" | "launching" | "completed" | "not_started";
}

/** What a waiting pipeline rule shows. It names no execution: the one running may be anyone's. */
export const PIPELINE_RULE_WAITING_MESSAGE = "Waiting for a running execution of its workflow";

/**
 * Names of the pipeline rules of a still-pending evaluation that wait for a running execution of
 * their workflow (their entry is `waiting` or `launching`). Empty once the evaluation completed.
 */
export const waitingRuleNames = (evaluation: EvaluationRecord): string[] => {
    const pending = (evaluation.status || evaluation.verdict) === "pending_pipeline";
    if (!pending || !Array.isArray(evaluation.pipelineExecutions)) {
        return [];
    }
    return evaluation.pipelineExecutions
        .filter((entry) => entry?.status === "waiting" || entry?.status === "launching")
        .map((entry) => entry.ruleName);
};

/**
 * A notice a schema save returns beside its success: pipeline rules sharing a workflow
 * (`pipelineRulesShareWorkflow`), or a parent `extends` names that was not found as a vams-rules-v1
 * schema the caller may read (`extendsSchemaNotFound`; the server decides it and its message is
 * shown as is).
 */
export interface ComplianceSchemaSaveWarning {
    code: string;
    message: string;
    workflowDatabaseId?: string;
    workflowId?: string;
    ruleNames?: string[];
    /** `extendsSchemaNotFound`: the parent name the saved schema extends. */
    extends?: string;
}

/** The answer to creating or updating a schema. */
export interface ComplianceSchemaSaveResponse {
    message: string;
    schemaName: string;
    databaseId?: string;
    internalVersion?: number;
    /** Present (possibly empty) on every save; the save succeeded whatever it holds. */
    warnings?: ComplianceSchemaSaveWarning[];
}

/** The warnings of a schema save's answer, or none for an answer that carries none. */
export const schemaSaveWarnings = (
    result: ComplianceSchemaSaveResponse | string | null | undefined
): ComplianceSchemaSaveWarning[] =>
    result && typeof result !== "string" && Array.isArray(result.warnings)
        ? result.warnings.filter((warning) => !!warning?.message)
        : [];

/** Names of the rules of an evaluation that errored, read from `errorRules` or the rule results. */
export const erroredRuleNames = (evaluation: EvaluationRecord): string[] => {
    if (Array.isArray(evaluation.errorRules)) {
        return evaluation.errorRules;
    }
    let results = evaluation.ruleResults;
    if (typeof results === "string") {
        try {
            results = JSON.parse(results);
        } catch {
            return [];
        }
    }
    return Array.isArray(results)
        ? results.filter((rule) => rule?.status === "error").map((rule) => rule.ruleName)
        : [];
};

/** Response of the evaluate route: the verdict of the rules that completed in the request. */
export interface EvaluateAssetResponse {
    message: string;
    evaluationId: string;
    schemaName: string;
    /** Version of the schema the evaluation read. */
    schemaVersion?: number;
    verdict: ComplianceEvaluationVerdict;
    complianceState: ComplianceStateValue;
    ruleResults: ComplianceRuleResult[];
    pipelineRulesPending: number;
    /** Of the pending rules, those waiting for a running execution of their workflow. */
    pipelineRulesWaiting?: number;
    exceptionApplied?: boolean;
    hasRuleErrors?: boolean;
    /**
     * `true` for an evaluation against a named schema other than the asset's bound one (the web
     * never names one): nothing is recorded and the response has no `evaluationId`. `false` for
     * the normal evaluation; absent from a response that predates the field.
     */
    dryRun?: boolean;
}

export type CascadeState = "pending_approval" | "executing" | "completed" | "aborted" | "rejected";

/**
 * State of one node of a cascade. `pending` and `evaluating` are in flight; every other value is
 * final: the verdict the node's evaluation produced, `skipped` (no bound schema, or the asset no
 * longer exists), `skipped_not_authorized` (in a database the caller who started the cascade may
 * not evaluate), `skipped_archived` (archived when the cascade reached it; not evaluated; returned
 * only to a caller who may see that archived asset),
 * `superseded` (a newer evaluation of the asset had already started, so this one did not run; not
 * a failure) or `error`.
 */
export type CascadeNodeState =
    | "pending"
    | "evaluating"
    | "skipped"
    | "skipped_not_authorized"
    | "skipped_archived"
    | "superseded"
    | ComplianceEvaluationVerdict;

export interface CascadeRecord {
    cascadeId: string;
    state: CascadeState;
    triggeredByDatabaseId: string;
    triggeredByAssetId: string;
    /** The trigger asset as the listing carries it; the same ids as `triggeredBy*`. */
    databaseId?: string;
    assetId?: string;
    /** The trigger asset's name when the cascade was created. */
    assetName?: string;
    triggerReason?: string;
    actor?: string;
    requireApproval: boolean;
    createdAt: string;
    /** When a cascade awaiting approval times out (24 hours after creation); past it, it is aborted. */
    approvalTimeoutAt?: string;
    /** JSON-encoded map of node key ("databaseId:assetId") to that node's `CascadeNodeState`. */
    nodes?: string;
    /** JSON-encoded list of the same node keys in evaluation order. */
    executionOrder?: string;
    /** JSON-encoded map of node key to the node asset's name (a `skipped_not_authorized` node has none). */
    nodeNames?: string;
    totalNodes?: number;
    /**
     * How many nodes the caller may not read: in a database whose compliance the caller may not
     * read, or, for a caller with asset permissions, an asset it may not `GET`. They are left out
     * of `nodes`, `executionOrder`, `nodeNames`, `results` and `totalNodes`, and counted here only.
     */
    unauthorizedNodes?: number;
    completedAt?: string;
    abortReason?: string;
    /** `approve`: whether the caller may approve or reject the cascade (see `itemAllows`). */
    permissions?: ItemPermissions;
}

/** Response of the cascade create/approve/reject routes; `state` is set when the cascade moves. */
export interface CascadeActionResponse {
    message: string;
    cascadeId: string;
    state?: CascadeState;
}

export interface AuditEntry {
    entryId: string;
    eventType: string;
    databaseId?: string;
    assetId?: string;
    /** The asset's name when the entry was written (absent on older entries). */
    assetName?: string;
    schemaName?: string;
    actor: string;
    timestamp: string;
    details?: string | Record<string, any>;
}

// --- Pagination ---

/** Rows requested per page from the paged compliance listings. */
export const COMPLIANCE_LISTING_PAGE_SIZE = 50;

/** Token paging as the backend exposes it: `startingToken` is the previous page's `NextToken`. */
export interface PagingParams {
    maxItems?: number;
    startingToken?: string;
}

export interface PagedAuditEntries {
    entries: AuditEntry[];
    nextToken?: string;
}

export interface PagedEvaluations {
    evaluations: EvaluationRecord[];
    nextToken?: string;
}

const pagingQuery = (paging?: PagingParams): Record<string, string> => {
    const query: Record<string, string> = {};
    if (paging?.maxItems) {
        query.maxItems = `${paging.maxItems}`;
    }
    if (paging?.startingToken) {
        query.startingToken = paging.startingToken;
    }
    return query;
};

/** Adds the non-empty filter values to a listing query. */
const withFilters = (
    query: Record<string, string>,
    filters?: Record<string, string | undefined>
): Record<string, string> => {
    Object.entries(filters || {}).forEach(([key, value]) => {
        if (value) {
            query[key] = value;
        }
    });
    return query;
};

/**
 * Whether an answer the API gave reports a failure. A non-2xx answer never gets here: `apiClient`
 * throws it as an `ApiError` carrying the API's message (a refusal, a `409` while a binding change
 * is applied, a validation error), and each function's `catch` returns that message. A 2xx answer
 * fails only when it says so (`success: false`) or is not the JSON object every compliance route
 * answers with. The message is never searched for "error": a success message repeats names the
 * caller chose, such as a schema named `error-budget` (web/CLAUDE.md 4.1).
 */
const answerFailed = (response: any): boolean =>
    response === null ||
    typeof response !== "object" ||
    Array.isArray(response) ||
    response.success === false;

/** The text of a failed answer: the API's message, else the function's own failure text. */
const failureMessage = (response: any, fallback: string): string =>
    typeof response?.message === "string" && response.message ? response.message : fallback;

/** The suffix of an archived asset's database id, as the asset routes return its record. */
export const ARCHIVED_DATABASE_ID_SUFFIX = "#deleted";

/**
 * The database id the compliance routes take for an asset: its live database id. An archived
 * asset's record carries `<databaseId>#deleted`, which no compliance route accepts; its compliance
 * records keep the live id.
 */
export const liveDatabaseId = (databaseId?: string | null): string | undefined =>
    databaseId && databaseId.endsWith(ARCHIVED_DATABASE_ID_SUFFIX)
        ? databaseId.slice(0, -ARCHIVED_DATABASE_ID_SUFFIX.length)
        : databaseId || undefined;

// --- Schema Management ---

/** Schemas requested per page of the schema listing: the route's maximum. */
export const SCHEMA_LISTING_PAGE_SIZE = 200;

/** Upper bound on the pages one schema listing reads, far above any real number of schemas. */
export const SCHEMA_LISTING_MAX_PAGES = 100;

/**
 * Reads every page of `GET /compliance/schemas`, each request continuing from the previous page's
 * `NextToken`; a page can be short, or empty, while a token follows. Returns the schemas of every
 * page and the first page's `createScopes`, or the failure of the first page that failed. A token
 * that repeats or the page bound ends the read with the schemas read so far.
 */
const readSchemaListing = async (
    databaseId?: string
): Promise<[true, ComplianceSchemaListing] | [false, string]> => {
    let schemas: ComplianceSchema[] = [];
    let createScopes: string[] | undefined;
    const requested = new Set<string>();
    let startingToken: string | undefined;
    for (let page = 0; page < SCHEMA_LISTING_MAX_PAGES; page += 1) {
        const response = await apiClient.get("compliance/schemas", {
            queryStringParameters: withFilters(
                pagingQuery({ maxItems: SCHEMA_LISTING_PAGE_SIZE, startingToken }),
                { databaseId }
            ),
        });
        if (answerFailed(response)) {
            return [false, failureMessage(response, "Failed to fetch compliance schemas")];
        }
        schemas = schemas.concat(response.schemas || response.Items || []);
        if (page === 0 && Array.isArray(response.createScopes)) {
            createScopes = response.createScopes;
        }
        startingToken =
            typeof response.NextToken === "string" && response.NextToken
                ? response.NextToken
                : undefined;
        if (!startingToken) {
            return [true, { schemas, createScopes }];
        }
        if (requested.has(startingToken)) {
            console.log("Compliance schema listing returned a page token it had already returned");
            return [true, { schemas, createScopes }];
        }
        requested.add(startingToken);
    }
    console.log(`Compliance schema listing stopped after ${SCHEMA_LISTING_MAX_PAGES} pages`);
    return [true, { schemas, createScopes }];
};

/**
 * The compliance schemas the caller may read, every page of the listing. With `databaseId`, only
 * the schemas that database may bind: the GLOBAL ones and those available to that database alone.
 */
export const fetchComplianceSchemas = async (
    databaseId?: string
): Promise<[boolean, ComplianceSchema[] | string]> => {
    try {
        const [success, result] = await readSchemaListing(databaseId);
        return success ? [true, result.schemas] : [false, result];
    } catch (error: any) {
        console.log("fetchComplianceSchemas error:", error);
        return [false, requestFailureMessage(error, "Failed to fetch compliance schemas")];
    }
};

/**
 * The unfiltered schema listing: every schema the caller may read, every page of it, and
 * `createScopes`, the scopes the caller may create a schema in.
 */
export const fetchComplianceSchemaListing = async (): Promise<
    [boolean, ComplianceSchemaListing | string]
> => {
    try {
        return await readSchemaListing();
    } catch (error: any) {
        console.log("fetchComplianceSchemaListing error:", error);
        return [false, requestFailureMessage(error, "Failed to fetch compliance schemas")];
    }
};

export const fetchComplianceSchema = async (
    schemaName: string
): Promise<[boolean, ComplianceSchema | string]> => {
    try {
        const response = await apiClient.get(`compliance/schemas/${schemaName}`, {});
        if (answerFailed(response)) {
            return [false, failureMessage(response, "Failed to fetch compliance schema")];
        }
        return [true, response];
    } catch (error: any) {
        console.log("fetchComplianceSchema error:", error);
        return [false, requestFailureMessage(error, "Failed to fetch compliance schema")];
    }
};

export const createComplianceSchema = async (
    schema: Omit<ComplianceSchema, "version" | "createdAt" | "updatedAt">
): Promise<[boolean, ComplianceSchemaSaveResponse | string]> => {
    try {
        const response = await apiClient.post("compliance/schemas", {
            body: schema,
        });
        if (answerFailed(response)) {
            return [false, failureMessage(response, "Failed to create compliance schema")];
        }
        return [true, response];
    } catch (error: any) {
        console.log("createComplianceSchema error:", error);
        return [false, writeFailureMessage(error, "Failed to create compliance schema")];
    }
};

export const updateComplianceSchema = async (
    schemaName: string,
    schema: Partial<ComplianceSchema>
): Promise<[boolean, ComplianceSchemaSaveResponse | string]> => {
    try {
        const response = await apiClient.put(`compliance/schemas/${schemaName}`, {
            body: schema,
        });
        if (answerFailed(response)) {
            return [false, failureMessage(response, "Failed to update compliance schema")];
        }
        return [true, response];
    } catch (error: any) {
        console.log("updateComplianceSchema error:", error);
        return [false, writeFailureMessage(error, "Failed to update compliance schema")];
    }
};

// --- Evaluation ---

export const evaluateAssetCompliance = async (
    databaseId: string,
    assetId: string
): Promise<[boolean, EvaluateAssetResponse | string]> => {
    try {
        const response = await apiClient.post(`compliance/evaluate/${databaseId}/${assetId}`, {
            body: {},
        });
        if (answerFailed(response)) {
            return [false, failureMessage(response, "Failed to evaluate asset compliance")];
        }
        return [true, response];
    } catch (error: any) {
        console.log("evaluateAssetCompliance error:", error);
        return [false, writeFailureMessage(error, "Failed to evaluate asset compliance")];
    }
};

/** The response of POST /compliance/evaluate/{databaseId}. */
export interface EvaluateDatabaseResponse {
    message: string;
    databaseId: string;
    assetsTriggered: {
        databaseId: string;
        assetId: string;
        schemaName: string;
        evaluationId?: string;
        verdict?: string;
        superseded?: boolean;
    }[];
    /**
     * The assets this call read and did not reach. It can be 0 while `NextToken` is present: the
     * call may end before it has read every asset.
     */
    assetsRemaining: number;
    superseded?: number;
    registered?: number;
    withoutSchema?: number;
    /** Tracked assets not evaluated: `skippedArchived` plus `skippedNotAuthorized`. */
    skipped?: number;
    /**
     * Archived assets the caller may see: not evaluated, their records left as they are. 0 for a
     * caller who may not see the database's archive.
     */
    skippedArchived?: number;
    /**
     * Assets the caller may not read (the asset `GET`, for a caller with asset permissions): not
     * evaluated and never listed. Counted in `skipped` with `skippedArchived`.
     */
    skippedNotAuthorized?: number;
    /** Present while assets remain: pass it back as `startingToken` to continue the evaluation. */
    NextToken?: string;
}

/** The body of a sweep or database-evaluation call: the token continues an earlier one. */
const sweepBody = (startingToken?: string) => (startingToken ? { startingToken } : {});

/**
 * Whether a failed sweep or database-evaluation call was refused for its `startingToken` (one that
 * expired, or was issued before an upgrade). Only then does the next call start over; after any
 * other failure (a 409 while a binding change applies, a 5xx, no reply) it goes on with the token.
 */
export const isRefusedSweepToken = (result: unknown): boolean =>
    typeof result === "string" && result.includes("Invalid pagination token");

/**
 * Evaluates every tracked asset of one database, each against its own bound schema (the database
 * binding or the asset's override); no other database is evaluated. Bounded like a sweep: while
 * any asset remains the response carries `NextToken`, also when `assetsRemaining` is 0, and a call
 * with it as `startingToken` continues with the assets not evaluated yet.
 */
export const evaluateDatabaseCompliance = async (
    databaseId: string,
    startingToken?: string
): Promise<[boolean, EvaluateDatabaseResponse | string]> => {
    try {
        const response = await apiClient.post(`compliance/evaluate/${databaseId}`, {
            body: sweepBody(startingToken),
        });
        if (answerFailed(response)) {
            return [false, failureMessage(response, "Failed to evaluate the assets")];
        }
        return [true, response];
    } catch (error: any) {
        console.log("evaluateDatabaseCompliance error:", error);
        return [false, writeFailureMessage(error, "Failed to evaluate the assets")];
    }
};

/**
 * One call of a schema sweep; `startingToken` (the previous call's `NextToken`) continues it. The
 * response carries `NextToken` while any asset remains, also when `assetsRemaining` is 0.
 */
export const sweepSchema = async (
    schemaName: string,
    startingToken?: string
): Promise<[boolean, any]> => {
    try {
        const response = await apiClient.post(`compliance/sweep/${schemaName}`, {
            body: sweepBody(startingToken),
        });
        if (answerFailed(response)) {
            return [false, failureMessage(response, "Failed to sweep schema")];
        }
        return [true, response];
    } catch (error: any) {
        console.log("sweepSchema error:", error);
        return [false, writeFailureMessage(error, "Failed to sweep schema")];
    }
};

export const fetchEvaluationHistory = async (
    databaseId: string,
    assetId: string,
    paging?: PagingParams
): Promise<[boolean, PagedEvaluations | string]> => {
    try {
        const response = await apiClient.get(`compliance/evaluations/${databaseId}/${assetId}`, {
            queryStringParameters: pagingQuery(paging),
        });
        if (answerFailed(response)) {
            return [false, failureMessage(response, "Failed to fetch evaluation history")];
        }
        return [
            true,
            {
                evaluations: response.evaluations || response.Items || [],
                nextToken: response.NextToken || undefined,
            },
        ];
    } catch (error: any) {
        console.log("fetchEvaluationHistory error:", error);
        return [false, requestFailureMessage(error, "Failed to fetch evaluation history")];
    }
};

export const fetchComplianceState = async (
    databaseId: string,
    assetId: string
): Promise<[boolean, ComplianceState | string]> => {
    try {
        const response = await apiClient.get(`compliance/state/${databaseId}/${assetId}`, {});
        if (answerFailed(response)) {
            return [false, failureMessage(response, "Failed to fetch compliance state")];
        }
        return [true, response];
    } catch (error: any) {
        console.log("fetchComplianceState error:", error);
        return [false, requestFailureMessage(error, "Failed to fetch compliance state")];
    }
};

// --- Database Compliance Overview ---

/** An asset row of the database overview: its state row plus the enriched display name. */
export interface DatabaseComplianceAsset extends ComplianceState {
    assetName?: string;
}

/**
 * `summary` and `totalAssets` cover the whole database; `assets` is one page of it. `summary.error`
 * counts the assets whose last evaluation ended in an error — an overlay on the state buckets,
 * not a state, so it is not part of their sum.
 */
export interface DatabaseComplianceOverview {
    databaseId: string;
    totalAssets: number;
    summary: {
        compliant: number;
        non_compliant: number;
        pending_evaluation: number;
        quarantined: number;
        exception: number;
        unknown: number;
        error?: number;
    };
    assets: DatabaseComplianceAsset[];
    nextToken?: string;
    /**
     * Set when `sort=name` was asked while the name index is still being built (after an
     * upgrade); the page is then in asset ID order.
     */
    nameSortUnavailable?: boolean;
}

/** Server-side filters of the database overview; the summary ignores them. */
export interface OverviewFilters {
    state?: string;
    schemaName?: string;
    schemaSource?: string;
    /** "true": the last evaluation errored; "false": it did not. */
    evaluationError?: string;
    text?: string;
    sort?: string;
}

export const fetchDatabaseComplianceOverview = async (
    databaseId: string,
    paging?: PagingParams,
    filters?: OverviewFilters
): Promise<[boolean, DatabaseComplianceOverview | string]> => {
    try {
        const response = await apiClient.get(`compliance/state/${databaseId}`, {
            queryStringParameters: withFilters(pagingQuery(paging), { ...filters }),
        });
        if (answerFailed(response)) {
            return [
                false,
                failureMessage(response, "Failed to fetch database compliance overview"),
            ];
        }
        const { NextToken, ...overview } = response;
        return [
            true,
            { ...overview, assets: overview.assets || [], nextToken: NextToken || undefined },
        ];
    } catch (error: any) {
        console.log("fetchDatabaseComplianceOverview error:", error);
        return [
            false,
            requestFailureMessage(error, "Failed to fetch database compliance overview"),
        ];
    }
};

// --- Quarantine ---

export interface QuarantinedAsset extends ComplianceState {
    assetName?: string;
    /** `release` and `exception` (see `itemAllows`). */
    permissions?: ItemPermissions;
}

export interface PagedQuarantinedAssets {
    quarantinedAssets: QuarantinedAsset[];
    nextToken?: string;
}

/**
 * One page of quarantined assets. Authorization filters the page after it is read, so a page may
 * be empty while `nextToken` is still set; callers keep paging until it is absent.
 */
export const fetchQuarantinedAssets = async (
    paging?: PagingParams,
    filters?: { databaseId?: string; text?: string }
): Promise<[boolean, PagedQuarantinedAssets | string]> => {
    try {
        const response = await apiClient.get("compliance/quarantine", {
            queryStringParameters: withFilters(pagingQuery(paging), { ...filters }),
        });
        if (answerFailed(response)) {
            return [false, failureMessage(response, "Failed to fetch quarantined assets")];
        }
        return [
            true,
            {
                quarantinedAssets:
                    response.quarantinedAssets || response.assets || response.Items || [],
                nextToken: response.NextToken || undefined,
            },
        ];
    } catch (error: any) {
        console.log("fetchQuarantinedAssets error:", error);
        return [false, requestFailureMessage(error, "Failed to fetch quarantined assets")];
    }
};

/**
 * Releases a quarantined asset. The reason, when given, is recorded on the audit entry; without
 * one the backend records its default.
 */
export const releaseFromQuarantine = async (
    databaseId: string,
    assetId: string,
    reason?: string
): Promise<[boolean, string]> => {
    try {
        const response = await apiClient.post(
            `compliance/quarantine/${databaseId}/${assetId}/release`,
            { body: reason ? { reason } : {} }
        );
        if (answerFailed(response)) {
            return [false, failureMessage(response, "Failed to release from quarantine")];
        }
        return [true, response.message || "Released from quarantine"];
    } catch (error: any) {
        console.log("releaseFromQuarantine error:", error);
        return [false, writeFailureMessage(error, "Failed to release from quarantine")];
    }
};

export const grantException = async (
    databaseId: string,
    assetId: string,
    reason: string
): Promise<[boolean, string]> => {
    try {
        const response = await apiClient.post(
            `compliance/quarantine/${databaseId}/${assetId}/exception`,
            { body: { reason } }
        );
        if (answerFailed(response)) {
            return [false, failureMessage(response, "Failed to grant exception")];
        }
        return [true, response.message || "Exception granted"];
    } catch (error: any) {
        console.log("grantException error:", error);
        return [false, writeFailureMessage(error, "Failed to grant exception")];
    }
};

/** Response of the exception revoke route; `complianceState` is the state the asset returned to. */
export interface ExceptionRevokedResponse {
    message: string;
    databaseId: string;
    assetId: string;
    complianceState: ComplianceStateValue;
}

/**
 * Revokes the active exception of an asset. The asset returns to the state of its last
 * evaluation (re-quarantined when that verdict was quarantined). The backend answers 400 when
 * no exception is active, which surfaces as the failed tuple's message.
 */
export const revokeException = async (
    databaseId: string,
    assetId: string
): Promise<[boolean, ExceptionRevokedResponse | string]> => {
    try {
        const response = await apiClient.del(
            `compliance/quarantine/${databaseId}/${assetId}/exception`,
            {}
        );
        if (answerFailed(response)) {
            return [false, failureMessage(response, "Failed to revoke exception")];
        }
        return [
            true,
            {
                message: response.message || "Exception revoked",
                databaseId: response.databaseId || databaseId,
                assetId: response.assetId || assetId,
                complianceState: response.complianceState,
            },
        ];
    } catch (error: any) {
        console.log("revokeException error:", error);
        return [false, writeFailureMessage(error, "Failed to revoke exception")];
    }
};

// --- Cascades ---

export interface CascadeListParams extends PagingParams {
    /** pending_approval (the default), executing, completed or aborted. */
    state?: string;
    databaseId?: string;
    text?: string;
}

export interface PagedCascades {
    cascades: CascadeRecord[];
    nextToken?: string;
}

/** One page of cascades, newest first, filtered on the server. */
export const fetchCascades = async (
    params?: CascadeListParams
): Promise<[boolean, PagedCascades | string]> => {
    try {
        const response = await apiClient.get("compliance/cascades", {
            queryStringParameters: withFilters(pagingQuery(params), {
                state: params?.state,
                databaseId: params?.databaseId,
                text: params?.text,
            }),
        });
        if (answerFailed(response)) {
            return [false, failureMessage(response, "Failed to fetch cascades")];
        }
        return [
            true,
            {
                cascades: response.cascades || response.Items || [],
                nextToken: response.NextToken || undefined,
            },
        ];
    } catch (error: any) {
        console.log("fetchCascades error:", error);
        return [false, requestFailureMessage(error, "Failed to fetch cascades")];
    }
};

export const fetchCascade = async (
    cascadeId: string
): Promise<[boolean, CascadeRecord | string]> => {
    try {
        const response = await apiClient.get(`compliance/cascades/${cascadeId}`, {});
        if (answerFailed(response)) {
            return [false, failureMessage(response, "Failed to fetch cascade")];
        }
        return [true, response];
    } catch (error: any) {
        console.log("fetchCascade error:", error);
        return [false, requestFailureMessage(error, "Failed to fetch cascade")];
    }
};

/**
 * Approval starts the cascade asynchronously: the response carries `state: "executing"` and the
 * caller observes completion through `fetchCascade`.
 */
export const approveCascade = async (
    cascadeId: string,
    reason?: string
): Promise<[boolean, CascadeActionResponse | string]> => {
    try {
        const response = await apiClient.post(`compliance/cascades/${cascadeId}/approve`, {
            body: reason === undefined ? {} : { reason },
        });
        if (answerFailed(response)) {
            return [false, failureMessage(response, "Failed to approve cascade")];
        }
        return [
            true,
            {
                message: response.message || "Cascade approved",
                cascadeId: response.cascadeId || cascadeId,
                state: response.state,
            },
        ];
    } catch (error: any) {
        console.log("approveCascade error:", error);
        return [false, writeFailureMessage(error, "Failed to approve cascade")];
    }
};

export const rejectCascade = async (
    cascadeId: string,
    reason?: string
): Promise<[boolean, string]> => {
    try {
        const response = await apiClient.post(`compliance/cascades/${cascadeId}/reject`, {
            body: reason === undefined ? {} : { reason },
        });
        if (answerFailed(response)) {
            return [false, failureMessage(response, "Failed to reject cascade")];
        }
        return [true, response.message || "Cascade rejected"];
    } catch (error: any) {
        console.log("rejectCascade error:", error);
        return [false, writeFailureMessage(error, "Failed to reject cascade")];
    }
};

// --- Schema Binding ---

export const bindSchemaToDatabase = async (
    databaseId: string,
    schemaName: string
): Promise<[boolean, string, ComplianceBindingResult?]> => {
    try {
        const response = await apiClient.put(`compliance/bind/${databaseId}`, {
            body: { schemaName },
        });
        if (answerFailed(response)) {
            return [false, failureMessage(response, "Failed to bind schema to database")];
        }
        return [true, response.message || "Schema bound to database", response || undefined];
    } catch (error: any) {
        console.log("bindSchemaToDatabase error:", error);
        return [false, writeFailureMessage(error, "Failed to bind schema to database")];
    }
};

/**
 * What a bind or unbind changed, in one sentence for the page's success message; null when the
 * answer carries nothing beyond the page's own sentence. A bind of the binding in force answers
 * `changed: false` with the server's "nothing changed" message.
 */
export const bindingResultText = (result?: ComplianceBindingResult): string | null => {
    if (!result) return null;
    if (result.changed === false) return result.message || "Nothing changed.";
    const kept = result.assetsKeptQuarantined || 0;
    const queued = result.evaluationsQueued || 0;
    const parts: string[] = [];
    if (kept > 0) {
        parts.push(
            `${formatCount(kept)} quarantined ${
                kept === 1 ? "asset stays" : "assets stay"
            } quarantined until re-evaluated.`
        );
    }
    if (queued > 0) {
        parts.push(
            `${formatCount(queued)} ${queued === 1 ? "evaluation was" : "evaluations were"} queued.`
        );
    }
    return parts.length ? parts.join(" ") : null;
};

export const unbindSchemaFromDatabase = async (
    databaseId: string
): Promise<[boolean, string, ComplianceBindingResult?]> => {
    try {
        const response = await apiClient.del(`compliance/bind/${databaseId}`, {});
        if (answerFailed(response)) {
            return [false, failureMessage(response, "Failed to unbind schema from database")];
        }
        return [true, response.message || "Schema unbound from database", response || undefined];
    } catch (error: any) {
        console.log("unbindSchemaFromDatabase error:", error);
        return [false, writeFailureMessage(error, "Failed to unbind schema from database")];
    }
};

export const bindSchemaToAsset = async (
    databaseId: string,
    assetId: string,
    schemaName: string
): Promise<[boolean, string]> => {
    try {
        const response = await apiClient.put(`compliance/bind/${databaseId}/${assetId}`, {
            body: { schemaName },
        });
        if (answerFailed(response)) {
            return [false, failureMessage(response, "Failed to bind schema to asset")];
        }
        return [true, response.message || "Schema bound to asset"];
    } catch (error: any) {
        console.log("bindSchemaToAsset error:", error);
        return [false, writeFailureMessage(error, "Failed to bind schema to asset")];
    }
};

export const unbindSchemaFromAsset = async (
    databaseId: string,
    assetId: string
): Promise<[boolean, string]> => {
    try {
        const response = await apiClient.del(`compliance/bind/${databaseId}/${assetId}`, {});
        if (answerFailed(response)) {
            return [false, failureMessage(response, "Failed to unbind schema from asset")];
        }
        return [true, response.message || "Schema unbound from asset"];
    } catch (error: any) {
        console.log("unbindSchemaFromAsset error:", error);
        return [false, writeFailureMessage(error, "Failed to unbind schema from asset")];
    }
};

export interface AssetSchemaOverride {
    databaseId: string;
    assetId: string;
    schemaName: string;
    [key: string]: any;
}

/**
 * `assetOverrideCount` counts every override; `assetOverrides` is one page of them. `apply` is the
 * database's last binding change applied in the background (null when it had none), and
 * `applyStatus` its status.
 */
export interface DatabaseBindings {
    databaseId: string;
    databaseSchema?: string | null;
    complianceAutoEval?: boolean;
    assetOverrides: AssetSchemaOverride[];
    assetOverrideCount: number;
    nextToken?: string;
    applyStatus?: ComplianceBindingApply["status"] | null;
    apply?: ComplianceBindingApply | null;
}

/**
 * The database's binding and its asset overrides. A failed read carries the HTTP status as its
 * third element when the API answered, so a caller can tell a final refusal (403, 404) from a
 * failure that may pass.
 */
export const getDatabaseBindings = async (
    databaseId: string,
    paging?: PagingParams
): Promise<[boolean, DatabaseBindings | string, number?]> => {
    try {
        const response = await apiClient.get(`compliance/bind/${databaseId}`, {
            queryStringParameters: pagingQuery(paging),
        });
        if (answerFailed(response)) {
            return [false, failureMessage(response, "Failed to get database bindings")];
        }
        const { NextToken, ...bindings } = response;
        return [
            true,
            {
                ...bindings,
                assetOverrides: bindings.assetOverrides || [],
                assetOverrideCount:
                    bindings.assetOverrideCount ?? (bindings.assetOverrides || []).length,
                nextToken: NextToken || undefined,
            },
        ];
    } catch (error: any) {
        console.log("getDatabaseBindings error:", error);
        return [
            false,
            requestFailureMessage(error, "Failed to get database bindings"),
            typeof error?.status === "number" ? error.status : undefined,
        ];
    }
};

// --- Audit ---

/** Filters of the global audit query; `eventType` selects one partition, dates bound `timestamp`. */
export interface AuditQueryParams extends PagingParams {
    eventType?: string;
    startDate?: string;
    endDate?: string;
    /** Global listing only: one database, one asset of it, and a contains search. */
    databaseId?: string;
    assetId?: string;
    text?: string;
}

const auditQuery = (params?: AuditQueryParams): Record<string, string> => {
    const query = pagingQuery(params);
    if (params?.eventType) {
        query.eventType = params.eventType;
    }
    if (params?.startDate) {
        query.startDate = params.startDate;
    }
    if (params?.endDate) {
        query.endDate = params.endDate;
    }
    return query;
};

const globalAuditQuery = (params?: AuditQueryParams): Record<string, string> =>
    withFilters(auditQuery(params), {
        databaseId: params?.databaseId,
        assetId: params?.assetId,
        text: params?.text,
    });

const pagedEntries = (response: any): PagedAuditEntries => ({
    entries: response.entries || response.Items || [],
    nextToken: response.NextToken || undefined,
});

export const fetchAssetAuditHistory = async (
    databaseId: string,
    assetId: string,
    params?: AuditQueryParams
): Promise<[boolean, PagedAuditEntries | string]> => {
    try {
        const response = await apiClient.get(`compliance/audit/${databaseId}/${assetId}`, {
            queryStringParameters: auditQuery(params),
        });
        if (answerFailed(response)) {
            return [false, failureMessage(response, "Failed to fetch audit history")];
        }
        return [true, pagedEntries(response)];
    } catch (error: any) {
        console.log("fetchAssetAuditHistory error:", error);
        return [false, requestFailureMessage(error, "Failed to fetch audit history")];
    }
};

export const fetchAuditLog = async (
    params?: AuditQueryParams
): Promise<[boolean, PagedAuditEntries | string]> => {
    try {
        const response = await apiClient.get("compliance/audit", {
            queryStringParameters: globalAuditQuery(params),
        });
        if (answerFailed(response)) {
            return [false, failureMessage(response, "Failed to fetch audit log")];
        }
        return [true, pagedEntries(response)];
    } catch (error: any) {
        console.log("fetchAuditLog error:", error);
        return [false, requestFailureMessage(error, "Failed to fetch audit log")];
    }
};
