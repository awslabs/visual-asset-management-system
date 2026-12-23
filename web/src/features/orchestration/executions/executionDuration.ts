/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/** Seconds as the executions board shows a duration: `1h 5m`, `2m 3s` or `12s`. */
export function formatElapsed(durationMs: number): string {
    const seconds = Math.max(0, Math.floor(durationMs / 1000));
    const minutes = Math.floor(seconds / 60);
    const hours = Math.floor(minutes / 60);
    if (hours > 0) return `${hours}h ${minutes % 60}m`;
    if (minutes > 0) return `${minutes}m ${seconds % 60}s`;
    return `${seconds}s`;
}

interface DurationFields {
    executionStatus?: string;
    executionStartDate?: string;
    executionStopDate?: string;
    queuedAt?: string;
}

/**
 * The Duration cell of an execution. A run waiting in the workflow execution queue (QUEUED, no stop date) has
 * not started, so it shows how long it has waited (`Queued 2m 3s`) instead of "In progress"; a started run
 * with no stop date shows "In progress"; an ended run shows start to stop.
 */
export function executionDuration(execution: DurationFields, now: number = Date.now()): string {
    const { executionStatus, executionStartDate, executionStopDate, queuedAt } = execution;
    if (executionStatus === "QUEUED" && !executionStopDate) {
        const since = new Date(queuedAt || executionStartDate || "").getTime();
        return Number.isFinite(since) ? `Queued ${formatElapsed(now - since)}` : "Queued";
    }
    if (!executionStartDate) return "—";
    if (!executionStopDate) return "In progress";
    const start = new Date(executionStartDate).getTime();
    const stop = new Date(executionStopDate).getTime();
    if (!Number.isFinite(start) || !Number.isFinite(stop)) return "—";
    return formatElapsed(stop - start);
}
