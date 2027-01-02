/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Asset capabilities as the API describes them. The registry arrives from `/secure-config`
 * (`assetCapabilities[]`); nothing in the web app names a capability. Whether an entry is
 * `available` is the API's answer and is never derived here.
 */
export interface SecureConfigAssetCapability {
    id: string;
    kind: "optIn" | "optOut";
    label: string;
    description: string;
    filesConsidered: string[];
    produces: string[];
    removalEffect: string;
    available: boolean;
}

const stringList = (value: unknown): string[] =>
    Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];

/** Keep only well-formed entries; a non-array or a malformed entry yields nothing. */
export function normalizeAssetCapabilities(value: unknown): SecureConfigAssetCapability[] {
    if (!Array.isArray(value)) return [];
    const result: SecureConfigAssetCapability[] = [];
    for (const entry of value) {
        if (!entry || typeof entry !== "object") continue;
        const e = entry as Record<string, unknown>;
        if (typeof e.id !== "string" || e.id === "") continue;
        if (e.kind !== "optIn" && e.kind !== "optOut") continue;
        if (typeof e.label !== "string") continue;
        result.push({
            id: e.id,
            kind: e.kind,
            label: e.label,
            description: typeof e.description === "string" ? e.description : "",
            filesConsidered: stringList(e.filesConsidered),
            produces: stringList(e.produces),
            removalEffect: typeof e.removalEffect === "string" ? e.removalEffect : "",
            available: e.available === true,
        });
    }
    return result;
}

/** The registry carried by a runtime config (`useRuntimeConfig()`), or nothing. */
export function readAssetCapabilities(config: unknown): SecureConfigAssetCapability[] {
    return normalizeAssetCapabilities((config as any)?.assetCapabilities);
}

/** Order-insensitive copy of a capability id list; a non-array reads as empty. */
export function sortedCapabilityIds(value: unknown): string[] {
    return [...stringList(value)].sort();
}

/** True when two id lists hold the same ids, whatever the order. */
export function sameCapabilityIds(a: unknown, b: unknown): boolean {
    return JSON.stringify(sortedCapabilityIds(a)) === JSON.stringify(sortedCapabilityIds(b));
}

/**
 * The labels of capability ids for display, in the given order: the label the API reports for each id (retired and
 * switched-off entries included, so a stale holder still reads as a name), and the raw id for one it does not report.
 */
export function capabilityLabels(ids: unknown, registry: SecureConfigAssetCapability[]): string[] {
    const byId = new Map(registry.map((entry) => [entry.id, entry.label || entry.id]));
    return stringList(ids).map((id) => byId.get(id) ?? id);
}
