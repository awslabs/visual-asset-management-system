/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/** The largest launch rate the API accepts (backend `MAX_LAUNCH_RATE`). The API decides; this only caps the form. */
export const MAX_LAUNCH_RATE = 100000;

/** A typed limit as a whole number of at least 1, or undefined for an empty, zero or malformed entry (unlimited). */
export function parseLaunchRate(value: string): number | undefined {
    const trimmed = value.trim();
    if (!/^\d+$/.test(trimmed)) return undefined;
    const n = Number(trimmed);
    return n >= 1 ? n : undefined;
}

/**
 * The `launchRate` entry of a workflow's systemConfig for the typed limits: `{}` when neither is set (so
 * an unlimited workflow is saved without the key and a stored limit is cleared), else the block with the
 * fields that are set.
 */
export function launchRateBody(
    perAsset: string,
    perWorkflow: string
): { launchRate?: { perAssetPerMinute?: number; perWorkflowPerMinute?: number } } {
    const perAssetPerMinute = parseLaunchRate(perAsset);
    const perWorkflowPerMinute = parseLaunchRate(perWorkflow);
    if (perAssetPerMinute === undefined && perWorkflowPerMinute === undefined) return {};
    return {
        launchRate: {
            ...(perAssetPerMinute !== undefined && { perAssetPerMinute }),
            ...(perWorkflowPerMinute !== undefined && { perWorkflowPerMinute }),
        },
    };
}
