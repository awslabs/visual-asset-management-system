/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { StatusIndicatorProps } from "@cloudscape-design/components/status-indicator";

/**
 * Jobs (`/jobs`, the core job framework): shared types, route templates and pure helpers for the
 * Jobs page, the job detail page and the asset's Jobs tab. Kept free of React so each rule here is
 * checked on its own. The contract is `documentation/docusaurus-site/docs/api/jobs.md`.
 *
 * Authorization is decided by the API. The web app shows or hides a control from a decision the API
 * returned (the allowed-routes listing, `capabilities.canCancel` on a row) and derives nothing
 * itself; the API enforces every call again.
 */

export type JobState = "QUEUED" | "RUNNING" | "SUCCEEDED" | "FAILED" | "CANCELLED" | "EXPIRED";

export const JOB_STATES: readonly JobState[] = [
    "QUEUED",
    "RUNNING",
    "SUCCEEDED",
    "FAILED",
    "CANCELLED",
    "EXPIRED",
];

export interface Job {
    jobId: string;
    kind: string;
    kindVersion?: number;
    state: JobState | string;
    stateReason?: string | null;
    createdAt: string;
    updatedAt?: string;
    endedAt?: string | null;
    expiresAt?: string;
    databaseId?: string | null;
    assetId?: string | null;
    params?: Record<string, unknown>;
    progress?: Record<string, unknown>;
    outputs?: JobOutput[];
    cancelRequestedAt?: string | null;
    /** The API's advisory decision for the caller on this row. */
    capabilities?: { canCancel?: boolean };
    /** The shared view only: the job's owner. */
    ownerUserId?: string;
}

/** One output reference of a job. The kind decides the fields beyond `id`; the link comes from the API. */
export interface JobOutput {
    id: string;
    [field: string]: unknown;
}

export type JobScope = "asset" | "database" | "none";

/** The scope levels of the contract (change 22): asset, database and deployment-level. */
export const SCOPE_LABELS: Record<JobScope, string> = {
    asset: "Asset",
    database: "Database",
    none: "Deployment",
};

export const jobScopeOf = (job: Pick<Job, "databaseId" | "assetId">): JobScope =>
    job.databaseId && job.assetId ? "asset" : job.databaseId ? "database" : "none";

/** Keeps the jobs of one scope level; "all" keeps every row. */
export function filterJobsByScope<T extends Pick<Job, "databaseId" | "assetId">>(
    jobs: T[],
    scope: JobScope | "all"
): T[] {
    return scope === "all" ? jobs : jobs.filter((job) => jobScopeOf(job) === scope);
}

/** The route of a database's own jobs page (database-level jobs). */
export const databaseJobsPath = (databaseId: string): string =>
    `/databases/${encodeURIComponent(databaseId)}/jobs`;

/** Output references a job lists: entries that are objects with a string id; anything else is ignored. */
export function jobOutputsOf(job: Pick<Job, "outputs">): JobOutput[] {
    return (Array.isArray(job.outputs) ? job.outputs : []).filter(
        (o): o is JobOutput =>
            !!o && typeof o === "object" && typeof (o as JobOutput).id === "string"
    );
}

/** The name shown for an output: its own name-like field when it has one, else its id. */
export function outputLabel(output: JobOutput): string {
    for (const field of ["name", "label", "fileName", "archiveFileName"]) {
        const value = output[field];
        if (typeof value === "string" && value.trim()) return value;
    }
    return output.id;
}

export interface JobKind {
    kind: string;
    version?: number;
    displayNameKey?: string;
    cancellable?: boolean;
    maxOpenPerUser?: number;
    retentionDays?: number;
    paramsSchema?: {
        properties?: Record<string, { title?: string; description?: string }>;
    } & Record<string, unknown>;
}

/** API route templates the controls are gated on through `useAllowedRoutes().can()`. */
export const JOB_ROUTES = {
    list: "/jobs",
    kinds: "/jobs/kinds",
    allUsers: "/jobs/all-users",
    job: "/jobs/{jobId}",
    cancel: "/jobs/{jobId}/cancel",
    outputUrl: "/jobs/{jobId}/outputs/{outputId}/url",
} as const;

/** Web route of the Jobs page; the detail page is `/jobs/:jobId`. */
export const JOBS_PAGE_PATH = "/jobs";
export const JOBS_PAGE_TITLE = "Jobs";
export const JOBS_PAGE_HREF = "#/jobs/";

/** Tab id of the asset page's Jobs tab. */
export const JOBS_TAB_ID = "jobs";
export const JOBS_TAB_LABEL = "Jobs";

/** Polling cadence while an open job is on screen. */
export const JOB_POLL_INTERVAL_MS = 5000;

/** How many jobs one list call asks for (the API allows 1 to 100). */
export const JOB_PAGE_SIZE = 50;

export const STATE_LABELS: Record<string, string> = {
    QUEUED: "Queued",
    RUNNING: "Running",
    SUCCEEDED: "Succeeded",
    FAILED: "Failed",
    CANCELLED: "Cancelled",
    EXPIRED: "Expired",
};

export const STATE_INDICATOR: Record<string, StatusIndicatorProps.Type> = {
    QUEUED: "pending",
    RUNNING: "in-progress",
    SUCCEEDED: "success",
    FAILED: "error",
    CANCELLED: "stopped",
    EXPIRED: "stopped",
};

const TERMINAL: ReadonlySet<string> = new Set(["SUCCEEDED", "FAILED", "CANCELLED", "EXPIRED"]);

export const isTerminalState = (state?: string): boolean => !!state && TERMINAL.has(state);

export const stateLabel = (state: string): string => STATE_LABELS[state] ?? state;

/** "core.ZipArchive" -> "Zip Archive": the last segment of a kind id, split at capitals. */
export function humanizeKindId(kindId: string): string {
    const last = (kindId || "").split(".").filter(Boolean).pop() ?? kindId ?? "";
    const spaced = last
        .replace(/([a-z0-9])([A-Z])/g, "$1 $2")
        .replace(/[_-]+/g, " ")
        .trim();
    return spaced ? spaced.charAt(0).toUpperCase() + spaced.slice(1) : kindId;
}

/**
 * The name shown for a kind. `displayNameKey` is a key the API returns, not display text, and the
 * web app has no catalogue for it, so the name comes from the kind id. An unknown kind shows as the
 * API names it.
 */
export function jobKindLabel(kindId: string, kinds?: JobKind[]): string {
    if (!kindId) return "";
    if (kindId === "unknown") return "Unknown kind";
    const known = kinds?.find((k) => k.kind === kindId);
    return humanizeKindId(known?.kind ?? kindId);
}

const KEY_WORDS = [
    "archive",
    "asset",
    "database",
    "format",
    "bytes",
    "files",
    "file",
    "done",
    "total",
    "count",
    "type",
    "name",
    "path",
    "size",
    "mode",
    "depth",
    "id",
    "selection",
    "preview",
    "relative",
    "output",
    "input",
    "state",
    "scope",
].sort((a, b) => b.length - a.length);

/**
 * "archiveformat" -> "Archive format", "assetId" -> "Asset ID", "bytes_done" -> "Bytes done". The
 * API returns some keys without word breaks or with a leading capital; those are split on common
 * words, and a key that does not split is shown in lower case with a capital first letter.
 */
export function humanizeKey(key: string): string {
    if (!key) return "";
    let text = key
        .replace(/([a-z0-9])([A-Z])/g, "$1 $2")
        .replace(/[_.-]+/g, " ")
        .trim();
    if (!text.includes(" ")) {
        const parts: string[] = [];
        let rest = text.toLowerCase();
        while (rest) {
            const word = KEY_WORDS.find((w) => rest.startsWith(w));
            if (!word) {
                parts.length = 0;
                break;
            }
            parts.push(word);
            rest = rest.slice(word.length);
        }
        text = parts.length > 1 ? parts.join(" ") : text;
    }
    const out = text
        .split(/\s+/)
        .map((w) => (w.toLowerCase() === "id" ? "ID" : w.toLowerCase()))
        .join(" ");
    return out.charAt(0).toUpperCase() + out.slice(1);
}

/**
 * The title Pydantic v1 generates for a field with no explicit title: the name with underscores as
 * spaces and the first letter of each letter run capitalised, the rest lower case (Python's `str.title`).
 */
function generatedTitle(key: string): string {
    return key
        .replace(/_/g, " ")
        .replace(/[A-Za-z]+/g, (w) => w.charAt(0).toUpperCase() + w.slice(1).toLowerCase());
}

/** A schema title worth showing: not the one Pydantic generates from the field name itself. */
function usableTitle(key: string, title: unknown): string | undefined {
    if (!title || typeof title !== "string") return undefined;
    return title === generatedTitle(key) ? undefined : title;
}

/**
 * The label of a params field: the kind's own schema title when it has one (a title Pydantic only
 * generated from the field name, such as "Archiveformat", is ignored), else a readable name.
 */
export function paramLabel(kind: JobKind | undefined, field: string): string {
    const props = kind?.paramsSchema?.properties;
    const direct = usableTitle(field, props?.[field]?.title);
    if (direct) return direct;
    const match = props
        ? Object.keys(props).find((k) => k.toLowerCase() === field.toLowerCase())
        : undefined;
    const title = match ? usableTitle(match, props?.[match]?.title) : undefined;
    return title ?? humanizeKey(field);
}

/**
 * The polling delay for a list of jobs, or null to stop: poll only while a job is open, the surface
 * is the one the user is looking at, and the browser tab is visible.
 */
export function jobRefetchInterval(
    jobs: Job[],
    active: boolean,
    documentVisible: boolean
): number | null {
    if (!active || !documentVisible) return null;
    return jobs.some((job) => !isTerminalState(job.state)) ? JOB_POLL_INTERVAL_MS : null;
}

/**
 * Merge a freshly fetched page into the rows on screen. Job ids sort by creation time (newest
 * first). With `firstPage` the fresh rows are a new read of the list's first page (a poll): a row on
 * screen that sorts within that page's range but is missing from it has left the list (expired, or
 * no longer readable) and is dropped. A first page with no more pages is the whole list.
 */
export function mergeJobs(current: Job[], fresh: Job[], firstPage?: { hasMore: boolean }): Job[] {
    const freshIds = new Set(fresh.map((job) => job.jobId));
    const oldestFresh = fresh.reduce<string | null>(
        (oldest, job) => (oldest === null || job.jobId < oldest ? job.jobId : oldest),
        null
    );
    const rest = current.filter((job) => {
        if (freshIds.has(job.jobId)) return false;
        if (!firstPage) return true;
        if (!firstPage.hasMore) return false;
        return oldestFresh === null || job.jobId < oldestFresh;
    });
    return [...fresh, ...rest].sort((a, b) => (a.jobId < b.jobId ? 1 : a.jobId > b.jobId ? -1 : 0));
}

/** The search over the rows loaded: job id, asset id, kind name, state and owner, ignoring case. */
export function filterJobs(jobs: Job[], text: string, kinds?: JobKind[]): Job[] {
    const needle = text.trim().toLowerCase();
    if (!needle) return jobs;
    return jobs.filter((job) =>
        [
            job.jobId,
            job.assetId,
            job.kind,
            jobKindLabel(job.kind, kinds),
            stateLabel(job.state),
            job.ownerUserId,
        ].some((value) => !!value && `${value}`.toLowerCase().includes(needle))
    );
}

/**
 * A percentage for a job's progress object, or null. The kind decides the shape; the web app reads
 * the three common ones (`percent`, `done` with `total`, `filesDone` with `filesTotal`) and shows
 * nothing for any other.
 */
export function progressPercent(progress?: Record<string, unknown>): number | null {
    if (!progress) return null;
    const num = (value: unknown): number | null =>
        typeof value === "number" && Number.isFinite(value) ? value : null;
    const percent = num(progress.percent);
    if (percent !== null) return Math.max(0, Math.min(100, Math.round(percent)));
    for (const [done, total] of [
        ["done", "total"],
        ["filesDone", "filesTotal"],
    ]) {
        const d = num(progress[done]);
        const t = num(progress[total]);
        if (d !== null && t !== null && t > 0) {
            return Math.max(0, Math.min(100, Math.round((d / t) * 100)));
        }
    }
    return null;
}

export const formatJobTime = (value?: string | null): string => {
    if (!value) return "";
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
};

export const expiresLabel = (expiresAt?: string, now: number = Date.now()): string => {
    if (!expiresAt) return "";
    const time = new Date(expiresAt).getTime();
    if (Number.isNaN(time)) return "";
    const ms = time - now;
    if (ms <= 0) return "Expired";
    const days = Math.floor(ms / 86_400_000);
    if (days >= 1) return `In ${days} day${days === 1 ? "" : "s"}`;
    const hours = Math.max(1, Math.floor(ms / 3_600_000));
    return `In ${hours} hour${hours === 1 ? "" : "s"}`;
};

/**
 * The announcements for jobs whose state changed between two reads of the same list: "Zip Archive
 * job 01KD...: Running, now Succeeded". A job not in the earlier read is not announced (it is a new
 * row, not a change), so opening the page stays silent.
 */
export function describeStateChanges(previous: Job[], next: Job[], kinds?: JobKind[]): string[] {
    const before = new Map(previous.map((job) => [job.jobId, job.state]));
    const messages: string[] = [];
    for (const job of next) {
        const was = before.get(job.jobId);
        if (was !== undefined && was !== job.state) {
            messages.push(
                `${jobKindLabel(job.kind, kinds)} job ${job.jobId.slice(-6)} is now ${stateLabel(
                    job.state
                )}.`
            );
        }
    }
    return messages;
}

/** A params or progress value as text for the detail view: scalars as they are, the rest as JSON. */
export function displayValue(value: unknown): string {
    if (value === null || value === undefined) return "";
    if (typeof value === "string") return value;
    if (typeof value === "number" || typeof value === "boolean") return `${value}`;
    try {
        return JSON.stringify(value);
    } catch {
        return "";
    }
}

const isPlain = (v: unknown): v is Record<string, unknown> =>
    !!v && typeof v === "object" && !Array.isArray(v);

/** A structured value as short readable text, for example "relative path: /, type: asset". */
function summarize(value: unknown): string {
    if (Array.isArray(value)) return value.map(summarize).join("; ");
    if (isPlain(value)) {
        return Object.entries(value)
            .map(([k, v]) => `${humanizeKey(k).toLowerCase()}: ${summarize(v)}`)
            .join(", ");
    }
    return displayValue(value);
}

/**
 * How the detail view shows a params or progress value: scalars as they are, lists and objects as
 * readable text, with the pretty-printed raw JSON returned only for those structured values.
 */
export function formatJobValue(value: unknown): { text: string; raw?: string } {
    if (Array.isArray(value) || isPlain(value)) {
        let raw: string | undefined;
        try {
            raw = JSON.stringify(value, null, 2);
        } catch {
            raw = undefined;
        }
        return { text: summarize(value) || "None", raw };
    }
    if (typeof value === "boolean") return { text: value ? "Yes" : "No" };
    return { text: displayValue(value) };
}
