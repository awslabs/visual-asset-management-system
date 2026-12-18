/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Deploy-time asset capability exclusions for the triggers of shipped (system) workflows.
 *
 * A trigger's `triggerConfig.excludeAssetCapabilities` keeps it from firing for an asset that holds one
 * of the listed capabilities. The triggers of a system workflow are deployment-owned and read-only
 * through the API, so the exclusion reaches them here: each entry names a feature switch, the system
 * workflow ids it applies to and the capability ids to exclude, and the registration of each named
 * workflow sends the merged list to the system-record import (`triggerExclusionOverrides`) on every
 * deploy. While the switch is on the list is asserted; when it is off the list is empty, so the
 * exclusion is removed on the next deploy.
 *
 * Three lanes feed one list, merged in this order: the core lane below (it ships empty: core names no
 * capability), the add-on lane (addonTriggerExclusions.ts, owned by upstream add-ons) and the custom
 * lane (customTriggerExclusions.ts, a fork's extension point). Entries of any lane may name the same
 * workflow; its ids are the union of the entries whose switch is on.
 */

export interface TriggerExclusionEntry {
    /**
     * Dotted path of a boolean in the deployment configuration, for example
     * `app.addons.useExampleAddon.enabled`. The entry applies while it is `true`; a path that does not
     * resolve to `true` counts as off.
     */
    featureSwitch: string;
    /** Ids of the system workflows whose triggers get the exclusion. */
    workflowIds: string[];
    /** Capability ids a trigger of those workflows excludes. */
    capabilityIds: string[];
}

export interface TriggerExclusionLane {
    lane: string;
    entries: TriggerExclusionEntry[];
}

/** Core lane. Ships empty: core code names no capability. */
export const CORE_TRIGGER_EXCLUSIONS: TriggerExclusionEntry[] = [];

/** Same limit as `MAX_TRIGGER_EXCLUDE_CAPABILITIES` in backend `models/workflows.py`. */
export const MAX_TRIGGER_EXCLUDE_CAPABILITIES = 16;
/** Same pattern as `TRIGGER_EXCLUDE_CAPABILITY_ID_REGEX` in backend `models/workflows.py`. */
export const TRIGGER_EXCLUDE_CAPABILITY_ID_REGEX = /^[a-z][a-zA-Z0-9]{2,63}$/;
const FEATURE_SWITCH_REGEX = /^[A-Za-z][A-Za-z0-9]*(\.[A-Za-z][A-Za-z0-9]*)+$/;
const WORKFLOW_ID_REGEX = /^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$/;

/** Throws when an entry cannot be applied; the message names the lane. */
export function validateTriggerExclusionEntry(lane: string, entry: TriggerExclusionEntry): void {
    const fail = (why: string): never => {
        throw new Error(`Trigger exclusion entry in the ${lane} lane: ${why}`);
    };
    if (!FEATURE_SWITCH_REGEX.test(entry.featureSwitch ?? "")) {
        fail(`featureSwitch "${entry.featureSwitch}" is not a dotted configuration path`);
    }
    if (!Array.isArray(entry.workflowIds) || entry.workflowIds.length === 0) {
        fail("workflowIds must name at least one system workflow");
    }
    for (const id of entry.workflowIds) {
        if (!WORKFLOW_ID_REGEX.test(id)) fail(`workflow id "${id}" is not a valid id`);
    }
    if (new Set(entry.workflowIds).size !== entry.workflowIds.length) {
        fail("workflowIds must not repeat an id");
    }
    if (!Array.isArray(entry.capabilityIds) || entry.capabilityIds.length === 0) {
        fail("capabilityIds must name at least one capability");
    }
    for (const id of entry.capabilityIds) {
        if (!TRIGGER_EXCLUDE_CAPABILITY_ID_REGEX.test(id))
            fail(`capability id "${id}" is not valid`);
    }
    if (new Set(entry.capabilityIds).size !== entry.capabilityIds.length) {
        fail("capabilityIds must not repeat an id");
    }
}

/** The merged entry list: core, add-on, custom, each validated. */
export function mergeTriggerExclusionLanes(lanes: TriggerExclusionLane[]): TriggerExclusionEntry[] {
    const merged: TriggerExclusionEntry[] = [];
    for (const { lane, entries } of lanes) {
        for (const entry of entries) {
            validateTriggerExclusionEntry(lane, entry);
            merged.push(entry);
        }
    }
    return merged;
}

/** Whether the boolean at a dotted configuration path is `true`. */
export function featureSwitchIsOn(config: unknown, featureSwitch: string): boolean {
    let node: unknown = config;
    for (const part of featureSwitch.split(".")) {
        if (node === null || typeof node !== "object") return false;
        node = (node as Record<string, unknown>)[part];
    }
    return node === true;
}

/**
 * The exclusions to send the import, keyed by system workflow id. A workflow named by any entry is
 * present: with the union of the capability ids of the entries whose switch is on, or an empty list when
 * none is, which removes an exclusion a previous deploy asserted. A workflow no entry names is absent,
 * so its registration is unchanged. An empty entry list gives `{}`.
 *
 * Deleting an entry (rather than switching its feature off) needs no record here: the workflow is no longer
 * named, the registration sends no list, and the import, which owns the field of a system trigger, clears
 * a list a previous deploy stored when its request carries none (workflowTriggerService.set_trigger).
 */
export function resolveTriggerExclusionOverrides(
    config: unknown,
    entries: TriggerExclusionEntry[]
): { [workflowId: string]: string[] } {
    const overrides: { [workflowId: string]: string[] } = {};
    for (const entry of entries) {
        const on = featureSwitchIsOn(config, entry.featureSwitch);
        for (const workflowId of entry.workflowIds) {
            const ids = overrides[workflowId] ?? (overrides[workflowId] = []);
            if (!on) continue;
            for (const id of entry.capabilityIds) {
                if (!ids.includes(id)) ids.push(id);
            }
        }
    }
    for (const [workflowId, ids] of Object.entries(overrides)) {
        if (ids.length > MAX_TRIGGER_EXCLUDE_CAPABILITIES) {
            throw new Error(
                `Trigger exclusions for workflow "${workflowId}" name ${ids.length} capabilities; ` +
                    `the limit is ${MAX_TRIGGER_EXCLUDE_CAPABILITIES}`
            );
        }
    }
    return overrides;
}
