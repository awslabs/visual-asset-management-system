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
    RUN_STATE_RUNNING,
    VALIDATION_POLL_INTERVAL_MS,
    VALIDATION_POLL_LIMIT_MS,
    VALIDATION_START_CONFLICT_STATUS,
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
    /**
     * A run this page did not start (another tab, the CLI, a dialog opened again) is being read again
     * until it finishes; a new run cannot start meanwhile.
     */
    following: boolean;
    starting: boolean;
    /** The API's message for a refused or failed call. */
    error: string | null;
    /** A note about the run (still going after the bound, or replaced). */
    note: string | null;
    /** Starts a validation run and reads the report until the run finishes (bounded). */
    start: (onOutcome?: (outcome: ValidationRunOutcome) => void) => Promise<void>;
    /** Reads the registration and its latest validation again (and follows a run that is going). */
    refresh: () => Promise<void>;
}

/**
 * The latest validation of one registration, and a run started from the page: `start()` asks for a
 * run, then reads `GET /buckets/{bucketId}` every `VALIDATION_POLL_INTERVAL_MS` until that run is
 * `passed` or `failed`, a newer run replaced it, or `VALIDATION_POLL_LIMIT_MS` passed. A read that
 * finds a run going that this page did not start (on mount, on refresh, after a start the API refused
 * with 409, or the newer run that replaced one) follows it the same way and within the same bound, so
 * the report shows its result when it ends. Polling stops when the component unmounts.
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
    const [following, setFollowing] = useState(false);
    const [starting, setStarting] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [note, setNote] = useState<string | null>(null);
    const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
    // Bumped on unmount and on every run the page reads again, so a stale poll stops.
    const generation = useRef(0);
    // The run being read again, if any.
    const tracked = useRef<string | null>(null);
    // A start the API refused because a run is going keeps its message until that run ends.
    const holdError = useRef(false);
    const mounted = useRef(true);

    const stopTimer = () => {
        if (timer.current) {
            clearTimeout(timer.current);
            timer.current = null;
        }
    };

    useEffect(() => {
        mounted.current = true;
        return () => {
            mounted.current = false;
            generation.current += 1;
            tracked.current = null;
            stopTimer();
        };
    }, []);

    const read = useCallback(async (): Promise<BucketRegistration | null> => {
        if (!bucketId) return null;
        const result = await fetchBucketRegistration({ bucketId });
        if (!mounted.current) return null;
        if (result[0] !== true) {
            setError(result[1]);
            return null;
        }
        if (!holdError.current) setError(null);
        setBucket(result[1]);
        return result[1];
    }, [bucketId]);

    // Reads `runId` again until it ends, is replaced, or the bound passes. `own`: this page started it
    // (the caller's outcomes and `polling`); else it is followed (`following`, no outcome), from the
    // next interval on, since the read that found it has just answered.
    const track = useCallback(
        (
            runId: string,
            own: boolean,
            onOutcome?: (outcome: ValidationRunOutcome) => void
        ): Promise<void> => {
            generation.current += 1;
            const mine = generation.current;
            stopTimer();
            tracked.current = runId;
            setPolling(own);
            setFollowing(!own);
            const deadline = Date.now() + limitMs;
            const stop = () => {
                tracked.current = null;
                setPolling(false);
                setFollowing(false);
            };
            const ended = () => {
                stop();
                if (holdError.current) {
                    holdError.current = false;
                    setError(null);
                }
            };
            const poll = async (): Promise<void> => {
                if (generation.current !== mine) return;
                const answered = await read();
                if (generation.current !== mine) return;
                if (!answered) {
                    stop();
                    return;
                }
                const validation = answered.validation ?? null;
                if (validation && runFinished(validation, runId)) {
                    ended();
                    onOutcome?.({ kind: "finished", validation });
                    return;
                }
                if (validation && runReplaced(validation, runId)) {
                    if (own) setNote(VALIDATION_TEXT.replaced);
                    ended();
                    onOutcome?.({ kind: "replaced" });
                    // The newer run is followed in turn while it runs.
                    if (validation.state === RUN_STATE_RUNNING && validation.runId) {
                        return track(validation.runId, false);
                    }
                    return;
                }
                if (Date.now() >= deadline) {
                    setNote(VALIDATION_TEXT.stillRunning);
                    stop();
                    onOutcome?.({ kind: "stillRunning" });
                    return;
                }
                timer.current = setTimeout(() => void poll(), intervalMs);
            };
            if (own) return poll();
            timer.current = setTimeout(() => void poll(), intervalMs);
            return Promise.resolve();
        },
        [intervalMs, limitMs, read]
    );

    // Reads the registration and follows its latest run when it is going and not read again already.
    const readAndFollow = useCallback(async () => {
        const answered = await read();
        const validation = answered?.validation;
        if (
            answered &&
            validation?.state === RUN_STATE_RUNNING &&
            validation.runId &&
            tracked.current !== validation.runId
        ) {
            await track(validation.runId, false);
        }
    }, [read, track]);

    const refresh = useCallback(async () => {
        setNote(null);
        await readAndFollow();
    }, [readAndFollow]);

    useEffect(() => {
        if (loadOnMount && bucketId) {
            void readAndFollow();
        }
    }, [bucketId, loadOnMount, readAndFollow]);

    const start = useCallback(
        async (onOutcome?: (outcome: ValidationRunOutcome) => void) => {
            if (!bucketId) return;
            generation.current += 1;
            const mine = generation.current;
            stopTimer();
            tracked.current = null;
            holdError.current = false;
            setFollowing(false);
            setStarting(true);
            setError(null);
            setNote(null);
            const result = await validateBucketRegistration({ bucketId });
            if (generation.current !== mine) return;
            setStarting(false);
            if (result[0] !== true) {
                setError(result[1]);
                onOutcome?.({ kind: "refused", message: result[1] });
                if (result[2] === VALIDATION_START_CONFLICT_STATUS) {
                    // The state changed since the page read it (a run started elsewhere): read it
                    // again and follow that run, keeping the API's message until it ends.
                    holdError.current = true;
                    await readAndFollow();
                    if (generation.current === mine && tracked.current === null) {
                        holdError.current = false;
                    }
                }
                return;
            }
            const runId: string = result[1]?.runId;
            onOutcome?.({ kind: "started", runId });
            await track(runId, true, onOutcome);
        },
        [bucketId, readAndFollow, track]
    );

    return {
        bucket,
        validation: bucket?.validation ?? null,
        polling,
        following,
        starting,
        error,
        note,
        start,
        refresh,
    };
}
