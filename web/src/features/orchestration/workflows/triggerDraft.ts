/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import type { SpecifiedPipelineRef, WorkflowTrigger } from "../types";
import { TRIGGER_TYPES, triggerBaseTypeOf } from "../types";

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
    };
}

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
    };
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
    };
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
