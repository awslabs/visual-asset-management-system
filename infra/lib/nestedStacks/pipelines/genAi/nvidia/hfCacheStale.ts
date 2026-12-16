/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { Duration } from "aws-cdk-lib";

/**
 * The Batch attempt duration of every NVIDIA GPU job definition (Cosmos Predict, Reason, Transfer,
 * Cosmos 3 and GR00T). A job definition's `attemptDurationSeconds` uses this value, and the cache
 * sweep below is derived from it, so the two cannot drift apart.
 */
export const NVIDIA_BATCH_ATTEMPT_DURATION = Duration.hours(8);

/**
 * A partial download or lock in the shared EFS model cache older than this has no live owner: every
 * job's attempt ends within NVIDIA_BATCH_ATTEMPT_DURATION. The hour of margin covers clock skew
 * between instances and a slow write that touches a file late. Passed to each entrypoint.sh as
 * HF_CACHE_STALE_MINUTES (#1689): the entrypoint of a job that starts while another job downloads
 * into the same cache must not delete that job's partial files.
 */
export const NVIDIA_HF_CACHE_STALE_MINUTES = NVIDIA_BATCH_ATTEMPT_DURATION.plus(
    Duration.hours(1)
).toMinutes();

/** The job definition environment entry that carries the sweep age to entrypoint.sh. */
export const NVIDIA_HF_CACHE_STALE_ENV = {
    name: "HF_CACHE_STALE_MINUTES",
    value: String(NVIDIA_HF_CACHE_STALE_MINUTES),
};
