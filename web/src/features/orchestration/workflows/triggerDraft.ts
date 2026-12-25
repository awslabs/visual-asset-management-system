/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import type { SpecifiedPipelineRef, WorkflowTrigger } from "../types";
import { TRIGGER_TYPES, triggerBaseTypeOf } from "../types";
import {
    FILE_UPLOAD_TRIGGER_TYPE,
    UPLOAD_SESSION_ASSET_NAME_PATTERN,
    UPLOAD_SESSION_TRIGGER_MAX_LIMIT,
    UPLOAD_SESSION_TRIGGER_TYPE,
} from "../../../common/constants/uploadSessionTrigger";
import { UPLOAD_SESSION_SIZE_UNITS } from "../../../common/constants/uploadSessionTrigger";
import type {
    UploadSessionFileMatchMode,
    UploadSessionOutcome,
    UploadSessionSizeUnit,
} from "../../../common/constants/uploadSessionTrigger";

/**
 * The route template the allowed-routes API lists for the trigger endpoint (`API_WORKFLOW_TRIGGER`):
 * PUT adds or changes a trigger, DELETE removes one.
 */
export const TRIGGER_ROUTE = "/database/{databaseId}/workflows/{workflowId}/triggers/{triggerType}";

/** The label for a trigger type, falling back to the raw type for one the UI does not know yet. */
export function typeLabel(baseType: string): string {
    return TRIGGER_TYPES.find((t) => t.type === baseType)?.label || baseType;
}

/** What the form holds while a trigger is being created or edited. */
export interface TriggerDraft {
    /** The trigger key being written. Empty triggerId means the first trigger of its type. */
    baseType: string;
    triggerId: string;
    /** The key this draft replaces, or "" when creating. Distinguishes an edit from an add. */
    editingKey: string;
    enabled: boolean;
    allow: string[];
    exclude: string[];
    defaultTemplateIds: Record<string, string>;
    /** Capability ids; an upload to an asset holding any of them does not fire the trigger. */
    excludeAssetCapabilities: string[];
    /** uploadSession only. The limits are the text of the number inputs; "" is no limit. */
    fileMatchMode: UploadSessionFileMatchMode;
    outcome: UploadSessionOutcome;
    assetNamePattern: string;
    minFiles: string;
    maxFiles: string;
    /** The number as typed, with its unit; the API payload is the product in bytes. */
    minTotalBytes: string;
    maxTotalBytes: string;
    minTotalUnit: UploadSessionSizeUnit;
    maxTotalUnit: UploadSessionSizeUnit;
}

/** A trigger the workflow create flow could not write, with the server's reason. */
export interface PendingTrigger {
    draft: WorkflowTrigger;
    error: string;
}

export function emptyDraft(baseType: string): TriggerDraft {
    return {
        baseType,
        triggerId: "",
        editingKey: "",
        // Matches the backend trigger default, so a trigger created without touching the box fires.
        enabled: true,
        allow: [],
        exclude: [],
        defaultTemplateIds: {},
        excludeAssetCapabilities: [],
        ...emptySessionFields(),
    };
}

function emptySessionFields() {
    return {
        fileMatchMode: "any" as UploadSessionFileMatchMode,
        outcome: "any" as UploadSessionOutcome,
        assetNamePattern: "",
        minFiles: "",
        maxFiles: "",
        minTotalBytes: "",
        maxTotalBytes: "",
        minTotalUnit: "GB" as UploadSessionSizeUnit,
        maxTotalUnit: "GB" as UploadSessionSizeUnit,
    };
}

const limitText = (value: number | undefined): string =>
    value === undefined || value === null ? "" : String(value);

export function draftFrom(trigger: WorkflowTrigger): TriggerDraft {
    const key = trigger.triggerType || "";
    return {
        baseType: triggerBaseTypeOf(trigger),
        triggerId: trigger.triggerId || key.split("#")[1] || "",
        editingKey: key,
        enabled: trigger.enabled ?? true,
        allow: trigger.inputFileFilters?.allow || [],
        exclude: trigger.inputFileFilters?.exclude || [],
        defaultTemplateIds: trigger.defaultTemplateIds || {},
        excludeAssetCapabilities: trigger.excludeAssetCapabilities || [],
        fileMatchMode: trigger.fileMatchMode || "any",
        outcome: trigger.outcome || "any",
        assetNamePattern: trigger.assetNamePattern || "",
        minFiles: limitText(trigger.minFiles),
        maxFiles: limitText(trigger.maxFiles),
        ...sizeFields("min", trigger.minTotalBytes),
        ...sizeFields("max", trigger.maxTotalBytes),
    };
}

export const isUploadSessionDraft = (draft: TriggerDraft): boolean =>
    draft.baseType === UPLOAD_SESSION_TRIGGER_TYPE;

/** A stored byte limit as the number and the largest unit that divides it exactly. */
function sizeFields(prefix: "min" | "max", bytes: number | undefined) {
    const text = `${prefix}TotalBytes` as const;
    const unitKey = `${prefix}TotalUnit` as const;
    type Fields = Pick<TriggerDraft, typeof text | typeof unitKey>;
    if (bytes === undefined || bytes === null) {
        return { [text]: "", [unitKey]: "GB" } as Fields;
    }
    const unit =
        [...UPLOAD_SESSION_SIZE_UNITS].reverse().find((u) => bytes > 0 && bytes % u.bytes === 0) ??
        UPLOAD_SESSION_SIZE_UNITS[0];
    return { [text]: String(bytes / unit.bytes), [unitKey]: unit.unit } as Fields;
}

const SIZE_FIELDS = ["minTotalBytes", "maxTotalBytes"] as const;
const isSizeField = (field: string) => (SIZE_FIELDS as readonly string[]).includes(field);

/** A size as typed (a decimal point allowed) times its unit, in whole bytes; null when not valid. */
export function parseSize(text: string, unit: UploadSessionSizeUnit): number | null {
    const trimmed = text.trim();
    if (!/^\d+(\.\d+)?$/.test(trimmed)) return null;
    const factor = UPLOAD_SESSION_SIZE_UNITS.find((u) => u.unit === unit)?.bytes ?? 1;
    const bytes = Number(trimmed) * factor;
    return Number.isSafeInteger(bytes) && bytes <= UPLOAD_SESSION_TRIGGER_MAX_LIMIT ? bytes : null;
}

/** A limit field of a draft as a number (bytes for the size fields), or null when empty or invalid. */
export function limitValue(
    draft: TriggerDraft,
    field: "minFiles" | "maxFiles" | "minTotalBytes" | "maxTotalBytes"
): number | null {
    if (field === "minTotalBytes") return parseSize(draft.minTotalBytes, draft.minTotalUnit);
    if (field === "maxTotalBytes") return parseSize(draft.maxTotalBytes, draft.maxTotalUnit);
    return parseLimit(draft[field]);
}

const LIMIT_FIELDS = [
    ["minFiles", "Minimum files"],
    ["maxFiles", "Maximum files"],
    ["minTotalBytes", "Minimum total size"],
    ["maxTotalBytes", "Maximum total size"],
] as const;

/** A limit's text as a number, or null when it is empty or not a whole number in range. */
export function parseLimit(text: string): number | null {
    const trimmed = text.trim();
    if (!/^\d+$/.test(trimmed)) return null;
    const value = Number(trimmed);
    return Number.isSafeInteger(value) && value <= UPLOAD_SESSION_TRIGGER_MAX_LIMIT ? value : null;
}

/**
 * What is wrong with an uploadSession draft's own fields, by field, or an empty object. A convenience
 * check so the form says why before the request does; the API validates the same rules and decides.
 */
export function sessionFieldProblems(draft: TriggerDraft): Record<string, string> {
    const problems: Record<string, string> = {};
    if (!isUploadSessionDraft(draft)) return problems;
    const pattern = draft.assetNamePattern;
    if (pattern && !UPLOAD_SESSION_ASSET_NAME_PATTERN.test(pattern)) {
        problems.assetNamePattern =
            "Letters, numbers, spaces, _ . - and the wildcards * and ? only (up to 256).";
    }
    for (const [field, label] of LIMIT_FIELDS) {
        const text = draft[field].trim();
        if (text && limitValue(draft, field) === null) {
            problems[field] = isSizeField(field)
                ? `${label} must be a number that makes a whole number of bytes, up to ${UPLOAD_SESSION_TRIGGER_MAX_LIMIT} bytes.`
                : `${label} must be a whole number from 0 to ${UPLOAD_SESSION_TRIGGER_MAX_LIMIT}.`;
        }
    }
    for (const [low, high, label] of [
        ["minFiles", "maxFiles", "files"],
        ["minTotalBytes", "maxTotalBytes", "total size"],
    ] as const) {
        const a = limitValue(draft, low);
        const b = limitValue(draft, high);
        if (a !== null && b !== null && a > b && !problems[high] && !problems[low]) {
            // Both fields are part of the conflict, so both are marked and each names the other.
            problems[low] = `The minimum ${label} must not be above the maximum.`;
            problems[high] = `The maximum ${label} must not be below the minimum.`;
        }
    }
    return problems;
}

/** The sibling-trigger overlap the API warns about on save, shown before it. Advisory only. */
export function overlapWarning(draft: TriggerDraft, siblings: WorkflowTrigger[]): string {
    if (!draft.enabled) return "";
    const other =
        draft.baseType === UPLOAD_SESSION_TRIGGER_TYPE
            ? FILE_UPLOAD_TRIGGER_TYPE
            : draft.baseType === FILE_UPLOAD_TRIGGER_TYPE
            ? UPLOAD_SESSION_TRIGGER_TYPE
            : "";
    if (!other) return "";
    const clash = siblings.some(
        (t) =>
            triggerBaseTypeOf(t) === other &&
            t.enabled !== false &&
            t.triggerType !== draft.editingKey
    );
    if (!clash) return "";
    return draft.baseType === UPLOAD_SESSION_TRIGGER_TYPE
        ? "This workflow also has an enabled file upload trigger. Files uploaded in a session fire the file upload trigger as each file lands and this trigger once when the session ends, so the workflow can run on the same files twice."
        : "This workflow also has an enabled upload session trigger. Files uploaded in a session fire this trigger as each file lands and the upload session trigger once when the session ends, so the workflow can run on the same files twice.";
}

/** The key a draft writes to: the bare type, or "type#triggerId" for an additional trigger. */
export function draftKey(draft: TriggerDraft): string {
    const id = draft.triggerId.trim();
    return id ? `${draft.baseType}#${id}` : draft.baseType;
}

// TODO(after the asset capability registry reaches development): offer the ids from the /secure-config
// capabilities list as a picker instead of typed ids; the API then also refuses unknown or retired ids.
/** The id shape and per-trigger limit the API enforces for `excludeAssetCapabilities`. */
export const CAPABILITY_ID_PATTERN = /^[a-z][a-zA-Z0-9]{2,63}$/;
export const MAX_EXCLUDE_ASSET_CAPABILITIES = 16;

/**
 * What is wrong with a draft's excluded capability ids, or "" when nothing is. A convenience check so
 * the form says why before the request does; the API validates the same rules and decides.
 */
export function excludeCapabilitiesProblem(draft: TriggerDraft): string {
    const ids = draft.excludeAssetCapabilities;
    if (ids.length > MAX_EXCLUDE_ASSET_CAPABILITIES) {
        return `At most ${MAX_EXCLUDE_ASSET_CAPABILITIES} capability ids.`;
    }
    if (ids.some((id) => !CAPABILITY_ID_PATTERN.test(id))) {
        return "A capability id starts with a lower-case letter and has 3 to 64 letters and digits.";
    }
    if (new Set(ids).size !== ids.length) {
        return "A capability id is listed twice.";
    }
    return "";
}

export const TRIGGER_ID_PATTERN = /^[-_a-zA-Z0-9]{3,63}$/;

/** The client-side checks a draft must pass before it is written or kept. */
export function validateDraft(
    draft: TriggerDraft,
    existingKeys: string[]
): { triggerIdInvalid: boolean; keyCollides: boolean } {
    const id = draft.triggerId.trim();
    const triggerIdInvalid = !!id && !TRIGGER_ID_PATTERN.test(id);
    // A key already in use would REPLACE that trigger rather than add one, so adding under a taken
    // key is refused here instead of silently overwriting a sibling.
    const keyCollides = !draft.editingKey && existingKeys.includes(draftKey(draft));
    return { triggerIdInvalid, keyCollides };
}

/** The flat request shape a draft writes, keyed by the draft's own key. */
export function draftToTrigger(draft: TriggerDraft): WorkflowTrigger {
    return {
        triggerType: draftKey(draft),
        enabled: draft.enabled,
        inputFileFilters: { allow: draft.allow, exclude: draft.exclude },
        defaultTemplateIds: { ...draft.defaultTemplateIds },
        // Always sent: the form holds the stored list, so sending it keeps it and an emptied list clears it.
        excludeAssetCapabilities: [...draft.excludeAssetCapabilities],
        ...(isUploadSessionDraft(draft) ? sessionBody(draft) : {}),
    };
}

/** The uploadSession fields a draft writes. An empty field is left out: a save replaces them as a whole. */
function sessionBody(draft: TriggerDraft): Partial<WorkflowTrigger> {
    const body: Partial<WorkflowTrigger> = {
        fileMatchMode: draft.fileMatchMode,
        outcome: draft.outcome,
    };
    if (draft.assetNamePattern.trim()) body.assetNamePattern = draft.assetNamePattern.trim();
    for (const [field] of LIMIT_FIELDS) {
        const value = limitValue(draft, field);
        if (value !== null) body[field] = value;
    }
    return body;
}

/** The stored uploadSession fields of a trigger, to send back unchanged on a system workflow save. */
export function storedSessionFields(stored: WorkflowTrigger): Partial<WorkflowTrigger> {
    const body: Partial<WorkflowTrigger> = {};
    for (const key of [
        "fileMatchMode",
        "outcome",
        "assetNamePattern",
        "minFiles",
        "maxFiles",
        "minTotalBytes",
        "maxTotalBytes",
    ] as const) {
        if (stored[key] !== undefined) (body as any)[key] = stored[key];
    }
    return body;
}

/**
 * Keeps only the default-template entries for pipelines still in the workflow — a stored entry for a
 * since-removed pipeline is invisible in the form but the backend validates every entry it receives.
 */
export function withCurrentPipelineTemplates(
    trigger: WorkflowTrigger,
    pipelineRefs: SpecifiedPipelineRef[]
): WorkflowTrigger {
    const currentKeys = new Set(
        pipelineRefs.map((item) => `${item.pipelineDatabaseId}:${item.pipelineId}`)
    );
    return {
        ...trigger,
        defaultTemplateIds: Object.fromEntries(
            Object.entries(trigger.defaultTemplateIds || {}).filter(([key]) => currentKeys.has(key))
        ),
    };
}
