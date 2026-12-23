/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { fetchBucketRegistration, validateBucketRegistration } from "../../services/APIService";
import {
    BucketRegistration,
    BucketValidation,
    runFinished,
    runReplaced,
} from "./bucketRegistrations";
import {
    VALIDATION_POLL_INTERVAL_MS,
    VALIDATION_POLL_LIMIT_MS,
    VALIDATION_TEXT,
} from "./constants";

/** How a run this page started ended, for the caller's notice. */
export type ValidationRunOutcome =
    | { kind: "started"; runId: string }
    | { kind: "refused"; message: string }
    | { kind: "finished"; validation: BucketValidation }
    | { kind: "replaced" }
    | { kind: "stillRunning" };

export interface ValidationRunState {
    /** The registration as the API last answered it, with its latest validation. */
    bucket: BucketRegistration | null;
    validation: BucketValidation | null;
    /** A run this page started is being read again until it finishes. */
    polling: boolean;
    starting: boolean;
    /** The API's message for a refused or failed call. */
    error: string | null;
    /** A note about the run (still going after the bound, or replaced). */
    note: string | null;
    /** Starts a validation run and reads the report until the run finishes (bounded). */
    start: (onOutcome?: (outcome: ValidationRunOutcome) => void) => Promise<void>;
    /** Reads the registration and its latest validation again. */
    refresh: () => Promise<void>;
}

/**
 * The latest validation of one registration, and a run started from the page: `start()` asks for a
 * run, then reads `GET /buckets/{bucketId}` every `VALIDATION_POLL_INTERVAL_MS` until that run is
 * `passed` or `failed`, a newer run replaced it, or `VALIDATION_POLL_LIMIT_MS` passed. Polling stops
 * when the component unmounts.
 */
export function useValidationRun(
    bucketId: string | null | undefined,
    {
        intervalMs = VALIDATION_POLL_INTERVAL_MS,
        limitMs = VALIDATION_POLL_LIMIT_MS,
        loadOnMount = true,
    }: { intervalMs?: number; limitMs?: number; loadOnMount?: boolean } = {}
): ValidationRunState {
    const [bucket, setBucket] = useState<BucketRegistration | null>(null);
    const [polling, setPolling] = useState(false);
    const [starting, setStarting] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [note, setNote] = useState<string | null>(null);
    const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
    // Bumped on unmount and on every new run, so a stale poll stops.
    const generation = useRef(0);

    const stopTimer = () => {
        if (timer.current) {
            clearTimeout(timer.current);
            timer.current = null;
        }
    };

    useEffect(
        () => () => {
            generation.current += 1;
            stopTimer();
        },
        []
    );

    const read = useCallback(async (): Promise<BucketRegistration | null> => {
        if (!bucketId) return null;
        const result = await fetchBucketRegistration({ bucketId });
        if (result[0] !== true) {
            setError(result[1]);
            return null;
        }
        setError(null);
        setBucket(result[1]);
        return result[1];
    }, [bucketId]);

    const refresh = useCallback(async () => {
        setNote(null);
        await read();
    }, [read]);

    useEffect(() => {
        if (loadOnMount && bucketId) {
            void read();
        }
    }, [bucketId, loadOnMount, read]);

    const start = useCallback(
        async (onOutcome?: (outcome: ValidationRunOutcome) => void) => {
            if (!bucketId) return;
            generation.current += 1;
            const mine = generation.current;
            stopTimer();
            setStarting(true);
            setError(null);
            setNote(null);
            const result = await validateBucketRegistration({ bucketId });
            if (generation.current !== mine) return;
            setStarting(false);
            if (result[0] !== true) {
                setError(result[1]);
                onOutcome?.({ kind: "refused", message: result[1] });
                return;
            }
            const runId: string = result[1]?.runId;
            onOutcome?.({ kind: "started", runId });
            const deadline = Date.now() + limitMs;
            setPolling(true);
            const poll = async () => {
                if (generation.current !== mine) return;
                const answered = await read();
                if (generation.current !== mine) return;
                const validation = answered?.validation ?? null;
                if (!answered) {
                    setPolling(false);
                    return;
                }
                if (validation && runFinished(validation, runId)) {
                    setPolling(false);
                    onOutcome?.({ kind: "finished", validation });
                    return;
                }
                if (runReplaced(validation, runId)) {
                    setNote(VALIDATION_TEXT.replaced);
                    setPolling(false);
                    onOutcome?.({ kind: "replaced" });
                    return;
                }
                if (Date.now() >= deadline) {
                    setNote(VALIDATION_TEXT.stillRunning);
                    setPolling(false);
                    onOutcome?.({ kind: "stillRunning" });
                    return;
                }
                timer.current = setTimeout(poll, intervalMs);
            };
            await poll();
        },
        [bucketId, intervalMs, limitMs, read]
    );

    return {
        bucket,
        validation: bucket?.validation ?? null,
        polling,
        starting,
        error,
        note,
        start,
        refresh,
    };
}
