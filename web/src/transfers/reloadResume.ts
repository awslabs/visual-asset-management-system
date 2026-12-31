/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { useSyncExternalStore } from "react";
import { reopenFiles, reopenIfGranted, type HandleRecord } from "./handleStore";
import type { FileSource, TransferItem } from "./types";

/**
 * Continue the user's uploads after a page reload (#1528, owner UAT). Right after the stored uploads load:
 * an upload whose saved file handles the browser still lets this site read (no prompt) continues on its
 * own; one whose handles need the user's permission waits for one "Allow access and continue" click that
 * covers every such upload; one with no saved handles (Firefox, Safari, or a file dropped without a handle)
 * waits for its files to be chosen again, matched by path and size. Whether an upload may continue at all
 * is the API's answer (`canResume`), which the engine waits for before it sends anything.
 */

export interface ReloadResumeDeps {
    items: () => TransferItem[];
    getRecord: (id: string) => Promise<HandleRecord | undefined>;
    removeRecord: (id: string) => Promise<void>;
    reselect: (id: string, sources: FileSource[]) => void;
}

export interface ReloadPrompt {
    /** Uploads that wait for one click to allow access to their saved files. */
    needsAccess: string[];
    /** Uploads whose files must be chosen again. */
    needsFiles: string[];
    /** Uploads that continued without asking. */
    continued: string[];
    /** The last click's answer: some access was not allowed, or saved files could not be opened. */
    note?: "denied" | "stale";
    /** The prompt was closed for this page load. */
    dismissed: boolean;
}

const EMPTY: ReloadPrompt = { needsAccess: [], needsFiles: [], continued: [], dismissed: false };

let state: ReloadPrompt = EMPTY;
const records = new Map<string, HandleRecord>();
const listeners = new Set<() => void>();
let deps: ReloadResumeDeps | null = null;

function set(next: Partial<ReloadPrompt>): void {
    state = { ...state, ...next };
    listeners.forEach((listener) => listener());
}

/** The current prompt. Ids of uploads that left the needs-files state are dropped by the caller's filter. */
export function getReloadPrompt(): ReloadPrompt {
    return state;
}

export function useReloadPrompt(): ReloadPrompt {
    return useSyncExternalStore(
        (listener) => {
            listeners.add(listener);
            return () => listeners.delete(listener);
        },
        () => state,
        () => state
    );
}

/**
 * Run once after the stored uploads load. Continues what it can without a prompt and records the rest.
 * Answers the prompt so the caller can open the Transfers panel when the user is needed.
 */
export async function continueAfterReload(theDeps: ReloadResumeDeps): Promise<ReloadPrompt> {
    deps = theDeps;
    records.clear();
    const needsAccess: string[] = [];
    const needsFiles: string[] = [];
    const continued: string[] = [];
    let stale = false;
    const waiting = theDeps.items().filter((item) => item.state === "needsFiles" && !item.remote);
    await Promise.all(
        waiting.map(async (item) => {
            let record: HandleRecord | undefined;
            try {
                record = await theDeps.getRecord(item.id);
            } catch {
                record = undefined;
            }
            if (!record) {
                needsFiles.push(item.id);
                return;
            }
            const result = await reopenIfGranted(record);
            if (result.kind === "ready") {
                theDeps.reselect(item.id, result.sources);
                (result.unresolved ? needsFiles : continued).push(item.id);
            } else if (result.kind === "stale") {
                await theDeps.removeRecord(item.id).catch(() => undefined);
                needsFiles.push(item.id);
                stale = true;
            } else {
                records.set(item.id, record);
                needsAccess.push(item.id);
            }
        })
    );
    const order = new Map(waiting.map((item, index) => [item.id, index]));
    const sorted = (ids: string[]) => ids.sort((a, b) => order.get(a)! - order.get(b)!);
    set({
        needsAccess: sorted(needsAccess),
        needsFiles: sorted(needsFiles),
        continued: sorted(continued),
        note: stale ? "stale" : undefined,
        dismissed: false,
    });
    return state;
}

/**
 * Allow access to every waiting upload's saved files and continue them. Must run from the click: every
 * permission request starts before the first await, so each keeps the click's activation.
 */
export async function allowAccessAndContinue(): Promise<void> {
    if (!deps) return;
    const theDeps = deps;
    const ids = state.needsAccess.filter((id) => records.has(id));
    const results = await Promise.all(ids.map((id) => reopenFiles(records.get(id)!)));
    const stillAccess: string[] = [];
    const nowFiles = [...state.needsFiles];
    let note: ReloadPrompt["note"];
    results.forEach((result, index) => {
        const id = ids[index];
        if (result.kind === "ready") {
            records.delete(id);
            theDeps.reselect(id, result.sources);
            if (result.unresolved) nowFiles.push(id);
        } else if (result.kind === "denied") {
            stillAccess.push(id);
            note = "denied";
        } else {
            records.delete(id);
            void theDeps.removeRecord(id).catch(() => undefined);
            nowFiles.push(id);
            note = note ?? "stale";
        }
    });
    set({ needsAccess: stillAccess, needsFiles: nowFiles, note });
}

/** Close the prompt for this page load. The rows keep their own actions. */
export function dismissReloadPrompt(): void {
    set({ dismissed: true });
}

/** @internal Test-only. */
export function __resetReloadResumeForTests(): void {
    state = EMPTY;
    records.clear();
    deps = null;
    listeners.clear();
}
