/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    failureStatus,
    ServiceCallError,
    unwrapMessage,
} from "../../../features/orchestration/api/client";
import { writeFailureMessage } from "../../../services/networkFailure";

/** The parsed body of a failed EDH request. */
export interface EdhErrorBody {
    message?: string;
    /** Set on a 502 for a mutation EDH may have carried out without confirming it. */
    outcomeUnknown?: boolean;
    /** Set on the 409 a start answers while an earlier start of the workstation may be under way. */
    startInProgress?: boolean;
    /** `RESERVATION_FULL` on the 409 a launch answers when its capacity reservation is full. */
    code?: string;
}

/**
 * A failed EDH request with its HTTP status and parsed body beside the message, so a caller can tell
 * a mutation EDH did not confirm from one it refused.
 */
export class EdhRequestError extends Error {
    status?: number;
    body?: EdhErrorBody;

    constructor(message: string, status?: number, body?: EdhErrorBody) {
        super(message);
        this.name = "EdhRequestError";
        this.status = status;
        this.body = body;
    }
}

/**
 * Throws a failed service tuple for a query's error state, as the orchestration hooks do
 * (web/CLAUDE.md 4.1 item 7). An `EdhRequestError` is thrown as it is: its status and body say
 * whether EDH confirmed it. A message is thrown as a `ServiceCallError` carrying the call's HTTP
 * status, so the query client's retry rule (utils/queryRetry.ts) gives up at once on a final answer
 * such as a 403 or 404.
 */
export async function callService<T>(
    serviceFn: () => Promise<[boolean, T | string | EdhRequestError]>
): Promise<T> {
    const result = await serviceFn();
    const [ok, data] = result;
    if (!ok) {
        if (data instanceof Error) throw data;
        throw new ServiceCallError(
            typeof data === "string" ? data : "Service call failed",
            failureStatus(result)
        );
    }
    return data as T;
}

/**
 * An `apiClient` rejection as an `EdhRequestError`, keeping whatever status and body it carried.
 * Every caller is a mutation, so a request that got no response carries
 * `WRITE_OUTCOME_UNKNOWN_MESSAGE` and no status: EDH may have carried it out.
 */
export function edhRequestError(e: any): EdhRequestError {
    return new EdhRequestError(
        writeFailureMessage(e, "Request failed"),
        e?.status,
        e?.body ?? undefined
    );
}

/**
 * Like `toTuple`, but a failure is an `EdhRequestError` rather than the bare message. The EDH
 * mutations use it, so a page can tell an outcome EDH did not confirm from a refusal.
 */
export async function toOutcomeTuple<T = any>(
    fn: () => Promise<any>
): Promise<[boolean, T | EdhRequestError]> {
    try {
        return [true, unwrapMessage(await fn()) as T];
    } catch (e: any) {
        console.log(e);
        return [false, edhRequestError(e)];
    }
}

/**
 * The statuses a lost reply arrives as. A launch reads either as an unknown outcome; the other
 * mutations only a 504 or a 502 the handler flagged (`isOutcomeUnknown`).
 */
export function isUnknownOutcomeStatus(status: unknown): boolean {
    return status === 502 || status === 504;
}

/**
 * Shown for a gateway 504, whose own body names only the gateway's timeout: the words the add-on's
 * handlers answer a flagged 502 with.
 */
export const OUTCOME_UNKNOWN_MESSAGE =
    "EDH did not confirm the request in time; it may still be in progress. Refresh before trying again.";

/** A mutation EDH may have carried out without confirming it: a 502 flagged `outcomeUnknown`, or a 504. */
export function isOutcomeUnknown(err: unknown): boolean {
    const e = err as Partial<EdhRequestError> | null | undefined;
    if (!isUnknownOutcomeStatus(e?.status)) return false;
    return e?.status === 504 || e?.body?.outcomeUnknown === true;
}

/** The 409 a start answers, flagged `startInProgress`, while an earlier start may be under way. */
export function isAlreadyInProgress(err: unknown): boolean {
    const e = err as Partial<EdhRequestError> | null | undefined;
    return e?.status === 409 && e?.body?.startInProgress === true;
}

/** Whether a settled mutation may have changed EDH's state: it succeeded, or EDH did not confirm it. */
export function mayHaveTakenEffect(err: unknown): boolean {
    return !err || isOutcomeUnknown(err);
}

/** The code a launch is refused with when its capacity reservation has no free slot. */
export const RESERVATION_FULL_CODE = "RESERVATION_FULL";

/**
 * The 409 a launch answers, coded `RESERVATION_FULL`, when its reservation is full. A start answers
 * 202 and runs in the background, so a start refused for a full reservation is recorded on the row
 * (`lastError` `RESERVATION_FULL`) instead.
 */
export function isReservationFull(err: unknown): boolean {
    const e = err as Partial<EdhRequestError> | null | undefined;
    return e?.status === 409 && e?.body?.code === RESERVATION_FULL_CODE;
}

/** What a launch refused with `RESERVATION_FULL` tells the user. */
export const RESERVATION_FULL_LAUNCH_MESSAGE =
    "The capacity reservation has no free capacity and does not allow an on-demand launch. Choose On-demand or another reservation, or try again once a slot is free.";

/**
 * What a STOPPED row whose start EDH refused because its capacity reservation was full
 * (`lastError` `RESERVATION_FULL`) tells the user, beneath its badge.
 */
export const RESERVATION_FULL_START_MESSAGE =
    "The capacity reservation has no free capacity; the workstation stays stopped. Start it again once a slot is free, or ask an administrator.";

export interface UnconfirmedNotice {
    title: string;
    message: string;
}

/**
 * The warning a mutation raises in place of "<action> failed" when it did not fail: EDH did not
 * confirm it ("<action> not confirmed"), or a start of it is already under way ("<action> already in
 * progress"). Null for every other error.
 */
export function unconfirmedNotice(action: string, err: unknown): UnconfirmedNotice | null {
    if (isOutcomeUnknown(err)) {
        const e = err as Partial<EdhRequestError>;
        return {
            title: `${action} not confirmed`,
            message: e.status === 504 || !e.message ? OUTCOME_UNKNOWN_MESSAGE : e.message,
        };
    }
    if (isAlreadyInProgress(err)) {
        return { title: `${action} already in progress`, message: (err as Error).message };
    }
    return null;
}
