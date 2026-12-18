/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/** The largest launch rate the API accepts (backend `MAX_LAUNCH_RATE`). The API decides; the form checks it first. */
export const MAX_LAUNCH_RATE = 6000;

/** What a typed limit means: unlimited (empty or 0), a valid whole number, or invalid (anything else). */
export type ParsedLaunchRate =
    | { kind: "unlimited" }
    | { kind: "value"; value: number }
    | { kind: "invalid" };

export function parseLaunchRate(value: string): ParsedLaunchRate {
    const trimmed = value.trim();
    if (trimmed === "" || trimmed === "0") return { kind: "unlimited" };
    if (!/^\d+$/.test(trimmed)) return { kind: "invalid" };
    const n = Number(trimmed);
    return n >= 1 && n <= MAX_LAUNCH_RATE ? { kind: "value", value: n } : { kind: "invalid" };
}

/** What is wrong with a typed limit, or "" when it is empty or valid. */
export function launchRateProblem(value: string): string {
    return parseLaunchRate(value).kind === "invalid"
        ? `Enter a whole number from 1 to ${MAX_LAUNCH_RATE}, or leave it empty for no limit.`
        : "";
}

type RateField = number | string;

/**
 * The `launchRate` entry of a workflow's systemConfig for the typed limits: `{}` when neither is set (so
 * an unlimited workflow is saved without the key and a stored limit is cleared), else the block with the
 * fields that are set. A typed value that is not a valid limit is passed through as typed, never read as
 * unlimited, so `validateWorkflow` refuses the save and names it.
 */
export function launchRateBody(
    perAsset: string,
    perWorkflow: string
): { launchRate?: { perAssetPerMinute?: RateField; perWorkflowPerMinute?: RateField } } {
    const field = (typed: string): RateField | undefined => {
        const parsed = parseLaunchRate(typed);
        if (parsed.kind === "unlimited") return undefined;
        return parsed.kind === "value" ? parsed.value : typed.trim();
    };
    const perAssetPerMinute = field(perAsset);
    const perWorkflowPerMinute = field(perWorkflow);
    if (perAssetPerMinute === undefined && perWorkflowPerMinute === undefined) return {};
    return {
        launchRate: {
            ...(perAssetPerMinute !== undefined && { perAssetPerMinute }),
            ...(perWorkflowPerMinute !== undefined && { perWorkflowPerMinute }),
        },
    };
}
