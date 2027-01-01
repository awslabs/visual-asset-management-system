/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The state of the time-series view that a link or a saved view carries: which table, columns,
 * range and bucket. It holds no data and no permission. Everything read back (from a URL a person
 * pasted, or from browser storage that anything could have written) goes through `sanitizeState`
 * first, and the view checks the names against the table's own columns before it uses them.
 */

import { BUCKET_LADDER_MS } from "./bucketAdapter";
import { IDENT_PATTERN, LOGICAL_TABLE_PATTERN } from "./dslTypes";
import { onPresignedUrlCacheCleared } from "../../visualizerPlugin/core/presignedUrlCache";

export const RANGE_IDS = ["1h", "24h", "7d", "30d", "data"] as const;
export const MAX_STATE_VALUES = 4;
export const LINK_PARAM = "ts";
/** The longest encoded state a link may carry. */
export const MAX_LINK_CHARS = 2000;
/** The widest window a link may name: about 400 days. */
const MAX_WINDOW_MS = 400 * 86_400_000;
const MIN_WINDOW_MS = 1000;
const YEAR_1971_MS = 31_536_000_000;
const YEAR_2100_MS = 4_102_444_800_000;

export interface TimeSeriesViewState {
    v: 1;
    table: string;
    time: string;
    values: string[];
    /** The group column, or "" for one line per value column. */
    group: string;
    band: boolean;
    range: (typeof RANGE_IDS)[number];
    /** "auto" or a ladder width in milliseconds as text. */
    bucket: string;
    /** How an integer time column counts time; absent for a timestamp column. */
    timeUnit?: "ns" | "us" | "ms" | "s";
    /** The absolute time window in milliseconds; a link carries it, a saved view does not. */
    window?: { from: number; to: number };
}

const LADDER = new Set(BUCKET_LADDER_MS.map(String));

const isIdent = (value: unknown): value is string =>
    typeof value === "string" && IDENT_PATTERN.test(value);

/** A state read from untrusted text, or undefined when it is not a state this version knows. */
export function sanitizeState(input: unknown): TimeSeriesViewState | undefined {
    if (!input || typeof input !== "object") return undefined;
    const raw = input as Record<string, unknown>;
    if (raw.v !== 1) return undefined;
    if (typeof raw.table !== "string" || !LOGICAL_TABLE_PATTERN.test(raw.table)) return undefined;
    if (!isIdent(raw.time)) return undefined;
    if (!Array.isArray(raw.values)) return undefined;
    const values = Array.from(new Set(raw.values.filter(isIdent))).slice(0, MAX_STATE_VALUES);
    if (values.length === 0) return undefined;
    const group = raw.group === "" || raw.group === undefined ? "" : raw.group;
    if (group !== "" && !isIdent(group)) return undefined;
    const range = RANGE_IDS.find((id) => id === raw.range) ?? "24h";
    const bucket =
        raw.bucket === "auto" || (typeof raw.bucket === "string" && LADDER.has(raw.bucket))
            ? (raw.bucket as string)
            : "auto";
    const state: TimeSeriesViewState = {
        v: 1,
        table: raw.table,
        time: raw.time,
        values,
        group: group as string,
        band: raw.band !== false,
        range,
        bucket,
    };
    if (
        raw.timeUnit === "ns" ||
        raw.timeUnit === "us" ||
        raw.timeUnit === "ms" ||
        raw.timeUnit === "s"
    ) {
        state.timeUnit = raw.timeUnit;
    }
    const w = raw.window as { from?: unknown; to?: unknown } | undefined;
    if (w && typeof w === "object") {
        const { from, to } = w;
        if (
            typeof from === "number" &&
            typeof to === "number" &&
            Number.isFinite(from) &&
            Number.isFinite(to) &&
            from >= YEAR_1971_MS &&
            to <= YEAR_2100_MS &&
            to - from >= MIN_WINDOW_MS &&
            to - from <= MAX_WINDOW_MS
        ) {
            state.window = { from: Math.round(from), to: Math.round(to) };
        }
    }
    return state;
}

// ---------------------------------------------------------------------------------------------
// Deep link
// ---------------------------------------------------------------------------------------------

const toBase64Url = (text: string): string => {
    const bytes = new TextEncoder().encode(text);
    let binary = "";
    bytes.forEach((b) => (binary += String.fromCharCode(b)));
    return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
};
const fromBase64Url = (text: string): string => {
    const padded = text.replace(/-/g, "+").replace(/_/g, "/");
    const binary = atob(padded + "=".repeat((4 - (padded.length % 4)) % 4));
    return new TextDecoder().decode(Uint8Array.from(binary, (c) => c.charCodeAt(0)));
};

export const encodeState = (state: TimeSeriesViewState): string =>
    toBase64Url(JSON.stringify(state));

/** The state in an encoded link parameter; undefined for anything too long, malformed or unknown. */
export function decodeState(encoded: string | null | undefined): TimeSeriesViewState | undefined {
    if (!encoded || encoded.length > MAX_LINK_CHARS) return undefined;
    try {
        return sanitizeState(JSON.parse(fromBase64Url(encoded)));
    } catch {
        return undefined;
    }
}

/** `location.hash` holds the router path and its query: `#/path?tab=x&ts=...`. */
function splitHash(hash: string): { path: string; params: URLSearchParams } {
    const body = hash.startsWith("#") ? hash.slice(1) : hash;
    const at = body.indexOf("?");
    return at < 0
        ? { path: body, params: new URLSearchParams() }
        : { path: body.slice(0, at), params: new URLSearchParams(body.slice(at + 1)) };
}

/** The state a page address carries, if any. */
export function stateFromHash(hash: string): TimeSeriesViewState | undefined {
    return decodeState(splitHash(hash).params.get(LINK_PARAM));
}

/** The page address with the state in it; the other parameters (such as `tab`) stay. */
export function linkWithState(href: string, state: TimeSeriesViewState): string {
    const hashAt = href.indexOf("#");
    const base = hashAt < 0 ? href : href.slice(0, hashAt);
    const { path, params } = splitHash(hashAt < 0 ? "" : href.slice(hashAt));
    params.set(LINK_PARAM, encodeState(state));
    return `${base}#${path}?${params.toString()}`;
}

// ---------------------------------------------------------------------------------------------
// Saved views (this browser only)
// ---------------------------------------------------------------------------------------------

export const SAVED_VIEWS_STORAGE_KEY = "vams.assetDataCatalog.timeSeriesViews";
export const SAVED_VIEWS_LIMIT = 20;
export const SAVED_VIEW_NAME_MAX = 60;

export interface SavedView {
    id: string;
    name: string;
    databaseId: string;
    assetId?: string;
    savedAt: string;
    state: TimeSeriesViewState;
}

const storageKey = (userId: string) => `${SAVED_VIEWS_STORAGE_KEY}.${userId}`;

/** The signed-in user's saved views in this browser; nothing without a user id. */
export function readSavedViews(userId: string | undefined): SavedView[] {
    if (!userId) return [];
    try {
        const parsed = JSON.parse(window.localStorage.getItem(storageKey(userId)) ?? "[]");
        if (!Array.isArray(parsed)) return [];
        const views: SavedView[] = [];
        for (const item of parsed) {
            if (!item || typeof item !== "object") continue;
            const state = sanitizeState(item.state);
            if (
                !state ||
                typeof item.id !== "string" ||
                typeof item.name !== "string" ||
                typeof item.databaseId !== "string"
            ) {
                continue;
            }
            views.push({
                id: item.id,
                name: item.name.slice(0, SAVED_VIEW_NAME_MAX),
                databaseId: item.databaseId,
                assetId: typeof item.assetId === "string" ? item.assetId : undefined,
                savedAt: typeof item.savedAt === "string" ? item.savedAt : "",
                state: { ...state, window: undefined },
            });
        }
        return views.slice(0, SAVED_VIEWS_LIMIT);
    } catch {
        return [];
    }
}

function write(userId: string, views: SavedView[]): boolean {
    try {
        window.localStorage.setItem(storageKey(userId), JSON.stringify(views));
        return true;
    } catch {
        return false;
    }
}

/** Saves a view (the newest first). A saved view keeps no absolute window: it reopens on its range. */
export function saveView(
    userId: string | undefined,
    view: Omit<SavedView, "id" | "savedAt">
): { ok: boolean; views: SavedView[]; reason?: string } {
    if (!userId) return { ok: false, views: [], reason: "You must be signed in to save a view." };
    const name = view.name.trim().slice(0, SAVED_VIEW_NAME_MAX);
    if (!name) return { ok: false, views: readSavedViews(userId), reason: "Give the view a name." };
    const current = readSavedViews(userId);
    const sameName = (v: SavedView) =>
        v.name === name && v.databaseId === view.databaseId && v.assetId === view.assetId;
    const entry: SavedView = {
        ...view,
        name,
        id: `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}`,
        savedAt: new Date().toISOString(),
        state: { ...view.state, window: undefined },
    };
    const next = [entry, ...current.filter((v) => !sameName(v))].slice(0, SAVED_VIEWS_LIMIT);
    if (!write(userId, next)) {
        return {
            ok: false,
            views: current,
            reason: "This browser would not store the view (storage is full or turned off).",
        };
    }
    return { ok: true, views: next };
}

export function deleteView(userId: string | undefined, id: string): SavedView[] {
    if (!userId) return [];
    const next = readSavedViews(userId).filter((v) => v.id !== id);
    write(userId, next);
    return next;
}

/** Removes every user's saved views. Runs on sign-out, with the core's cache clear. */
export function clearSavedViews(): void {
    try {
        const doomed: string[] = [];
        for (let index = 0; index < window.localStorage.length; index++) {
            const key = window.localStorage.key(index);
            if (key && key.startsWith(SAVED_VIEWS_STORAGE_KEY)) doomed.push(key);
        }
        doomed.forEach((key) => window.localStorage.removeItem(key));
    } catch {
        // Nothing to clear when storage is unavailable.
    }
}

onPresignedUrlCacheCleared(clearSavedViews);
