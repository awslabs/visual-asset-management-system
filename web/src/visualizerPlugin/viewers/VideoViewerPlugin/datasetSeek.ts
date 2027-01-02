/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { DatasetContext } from "../../core/types";

const NS_PER_SECOND = BigInt(1000000000);

/** A nanosecond difference as seconds. The subtraction is exact in BigInt; only the final value,
 *  which the media element takes as a Number, is converted. */
function secondsBetween(laterNs: bigint, earlierNs: bigint): number {
    const diff = laterNs - earlierNs;
    const whole = diff / NS_PER_SECOND;
    const rest = diff % NS_PER_SECOND;
    return Number(whole) + Number(rest) / 1e9;
}

function parseNs(value: string | undefined): bigint | null {
    if (typeof value !== "string" || !/^-?\d+$/.test(value)) return null;
    return BigInt(value);
}

/**
 * The part of a file the dataset's time window selects, in seconds from the file's own start. null
 * when the dataset has no window or the file has no start time, so the file plays from its beginning.
 * A window that starts before the file clamps to 0.
 */
export function datasetSeekWindow(
    context: DatasetContext | undefined,
    key: string
): { startSeconds: number; endSeconds: number } | null {
    const range = context?.timeRange;
    const fileStart = parseNs(context?.fileStartNs?.[key]);
    const start = parseNs(range?.startNs);
    const end = parseNs(range?.endNs);
    if (!range || fileStart === null || start === null || end === null) return null;
    return {
        startSeconds: Math.max(0, secondsBetween(start, fileStart)),
        endSeconds: Math.max(0, secondsBetween(end, fileStart)),
    };
}
