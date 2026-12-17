/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { useEffect, useMemo, useState } from "react";
import {
    BULK_DOWNLOAD_TOO_LARGE_MESSAGE,
    MAX_DOWNLOAD_KEYS_PER_REQUEST,
    requestBulkDownloadUrls,
} from "../../services/FileOperationsService";
import { isRequestBlocked } from "../../services/APIService";
import { NETWORK_FAILURE_MESSAGE, isNetworkFailure } from "../../services/networkFailure";
import { fileIdentity } from "./fileIdentity";
import { onPresignedUrlCacheCleared } from "./presignedUrlCache";
import { downloadStatusMessage } from "./streamFailure";
import { FileInfo } from "./types";

/**
 * Presigned URLs for a dataset: the files of a dataset viewer, minted in bulk (at most 1,500 keys per
 * request, one asset per request) and kept in memory only. A URL is a bearer credential: it is never
 * logged, stored or passed anywhere but to the viewer that plays the file, and it is dropped on
 * sign-out. The API decides whether a file may be downloaded; this module shows what it answered.
 */

/** The shortest time between two timer re-mints of a chunk, and the 403 denial window. */
export const DATASET_REMINT_FLOOR_SECONDS = 30;
/** The longest a link is kept before it is re-minted: the core 45-minute refresh cap
 *  (cogRaster/presignedUrl.ts MAX_REFRESH_MS), since a link stops working when the credentials that
 *  signed it expire. */
export const DATASET_REMINT_CAP_SECONDS = 2700;
/** The longest wait between two retries of a failed re-mint. */
export const DATASET_RETRY_CAP_SECONDS = 300;
export const DATASET_URL_DENIED_MESSAGE =
    "The link to this file was refused. You may no longer have access to it.";
export const DATASET_URL_UNAVAILABLE_MESSAGE = "The file could not be prepared for viewing.";

/** Seconds after a mint at which the chunk's links are re-minted. */
export function remintDelaySeconds(expiresIn: number): number {
    return Math.max(
        DATASET_REMINT_FLOOR_SECONDS,
        Math.min(0.8 * expiresIn, expiresIn - 60, DATASET_REMINT_CAP_SECONDS)
    );
}

/** The identity of a dataset entry: the file and the version asked for. */
export function datasetEntryKey(file: FileInfo): string {
    return `${fileIdentity(file)}\u0000${file.versionId ?? ""}`;
}

export type DatasetFileStatus =
    | { state: "pending" }
    | { state: "ready" }
    | { state: "unavailable"; reason: string };

type MintCause = "initial" | "timer" | "fetch" | "expired";

interface Chunk {
    databaseId: string;
    assetId: string;
    files: FileInfo[];
    urls: Map<string, string>;
    failures: Map<string, string>;
    denied: Set<string>;
    mintedAt?: number;
    mintCause?: MintCause;
    expiresIn: number;
    /** When the links held now stop working (the end of the latest mint's `expiresIn`). */
    validUntil: number;
    /** Failed timer or fetch re-mints in a row; sets the retry backoff. */
    retries: number;
    /** Until this instant a fetch does not retry a failed re-mint on its own. */
    nextRetryAt: number;
    timer?: ReturnType<typeof setTimeout>;
    inFlight?: Promise<void>;
}

interface RequestError {
    status?: number;
    body?: { message?: unknown };
    message?: string;
}

export class DatasetUrlCache {
    private chunks: Chunk[] = [];
    private chunkOf = new Map<string, Chunk>();
    private listeners = new Set<() => void>();
    private generation = 0;
    private disposed = false;
    private unsubscribeClear: () => void;

    constructor(files: FileInfo[]) {
        const groups = new Map<string, FileInfo[]>();
        const seen = new Set<string>();
        for (const file of files) {
            const entry = datasetEntryKey(file);
            if (seen.has(entry)) continue;
            seen.add(entry);
            const group = `${file.databaseId ?? ""}\u0000${file.assetId ?? ""}`;
            const list = groups.get(group) ?? [];
            list.push(file);
            groups.set(group, list);
        }
        groups.forEach((list) => {
            for (let i = 0; i < list.length; i += MAX_DOWNLOAD_KEYS_PER_REQUEST) {
                this.addChunk(list.slice(i, i + MAX_DOWNLOAD_KEYS_PER_REQUEST));
            }
        });
        this.unsubscribeClear = onPresignedUrlCacheCleared(() => this.reset());
    }

    private addChunk(files: FileInfo[]): Chunk {
        const chunk: Chunk = {
            databaseId: files[0].databaseId ?? "",
            assetId: files[0].assetId ?? "",
            files,
            urls: new Map(),
            failures: new Map(),
            denied: new Set(),
            expiresIn: 0,
            validUntil: 0,
            retries: 0,
            nextRetryAt: 0,
        };
        this.chunks.push(chunk);
        files.forEach((f) => this.chunkOf.set(datasetEntryKey(f), chunk));
        return chunk;
    }

    private notify(): void {
        Array.from(this.listeners).forEach((listener) => listener());
    }

    /** Sign-out: every link, failure and timer goes, and every entry is pending again. */
    private reset(): void {
        this.generation += 1;
        this.chunks.forEach((chunk) => {
            if (chunk.timer !== undefined) clearTimeout(chunk.timer);
            chunk.timer = undefined;
            chunk.urls.clear();
            chunk.failures.clear();
            chunk.denied.clear();
            chunk.mintedAt = undefined;
            chunk.mintCause = undefined;
            chunk.inFlight = undefined;
        });
        this.notify();
    }

    private failChunk(chunk: Chunk, error: unknown): void {
        const err = (error ?? {}) as RequestError;
        let reason: string;
        if (isRequestBlocked(error)) {
            reason = err.message || DATASET_URL_UNAVAILABLE_MESSAGE;
        } else if (isNetworkFailure(error)) {
            reason = NETWORK_FAILURE_MESSAGE;
        } else {
            reason = downloadStatusMessage(
                err.status,
                DATASET_URL_UNAVAILABLE_MESSAGE,
                err.body?.message
            );
        }
        chunk.urls.clear();
        chunk.denied.clear();
        chunk.failures.clear();
        chunk.files.forEach((f) => chunk.failures.set(datasetEntryKey(f), reason));
        chunk.mintedAt = Date.now();
    }

    private mint(chunk: Chunk, cause: MintCause): Promise<void> {
        if (chunk.inFlight) return chunk.inFlight;
        const generation = this.generation;
        const run = async (): Promise<void> => {
            try {
                const response = await requestBulkDownloadUrls(
                    chunk.databaseId,
                    chunk.assetId,
                    chunk.files.map((f) => ({ key: f.key, versionId: f.versionId }))
                );
                if (generation !== this.generation || this.disposed) return;
                const urls = new Map<string, string>();
                const failures = new Map<string, string>();
                chunk.files.forEach((file, index) => {
                    const entry = datasetEntryKey(file);
                    const answered = response?.files?.[index];
                    if (!answered || answered.key !== file.key) {
                        failures.set(entry, DATASET_URL_UNAVAILABLE_MESSAGE);
                    } else if (answered.success && answered.downloadUrl) {
                        urls.set(entry, answered.downloadUrl);
                    } else {
                        failures.set(entry, answered.error || DATASET_URL_UNAVAILABLE_MESSAGE);
                    }
                });
                chunk.urls = urls;
                chunk.failures = failures;
                chunk.denied.clear();
                chunk.expiresIn = Number(response?.expiresIn) || 0;
                chunk.mintedAt = Date.now();
                chunk.validUntil = chunk.mintedAt + chunk.expiresIn * 1000;
                chunk.retries = 0;
                chunk.nextRetryAt = 0;
                chunk.mintCause = cause;
                this.schedule(chunk);
            } catch (error) {
                if (generation !== this.generation || this.disposed) return;
                const err = (error ?? {}) as RequestError;
                if (
                    err.status === 400 &&
                    err.body?.message === BULK_DOWNLOAD_TOO_LARGE_MESSAGE &&
                    chunk.files.length > 1
                ) {
                    await this.halve(chunk, cause);
                    return;
                }
                const reMint = cause === "timer" || cause === "fetch";
                const stillValid = reMint && chunk.urls.size > 0 && Date.now() < chunk.validUntil;
                if (stillValid) {
                    // A failed re-mint does not take away links that still work: they are kept
                    // until they expire, and the re-mint is retried.
                    this.retryLater(chunk, true);
                    return;
                }
                this.failChunk(chunk, error);
                chunk.mintCause = cause;
                if (reMint) this.retryLater(chunk, false);
            }
        };
        const promise: Promise<void> = run().finally(() => {
            if (chunk.inFlight === promise) chunk.inFlight = undefined;
            if (generation === this.generation) this.notify();
        });
        chunk.inFlight = promise;
        return promise;
    }

    /** Replaces a chunk the route refused as too large with its two halves, and mints both. */
    private async halve(chunk: Chunk, cause: MintCause): Promise<void> {
        const half = Math.ceil(chunk.files.length / 2);
        const index = this.chunks.indexOf(chunk);
        if (chunk.timer !== undefined) clearTimeout(chunk.timer);
        const make = (files: FileInfo[]): Chunk => ({
            databaseId: chunk.databaseId,
            assetId: chunk.assetId,
            files,
            urls: new Map(),
            failures: new Map(),
            denied: new Set(),
            expiresIn: 0,
            validUntil: 0,
            retries: 0,
            nextRetryAt: 0,
        });
        const first = make(chunk.files.slice(0, half));
        const second = make(chunk.files.slice(half));
        this.chunks.splice(index, 1, first, second);
        first.files.forEach((f) => this.chunkOf.set(datasetEntryKey(f), first));
        second.files.forEach((f) => this.chunkOf.set(datasetEntryKey(f), second));
        await Promise.all([this.mint(first, cause), this.mint(second, cause)]);
    }

    /** Retries a failed re-mint after 30 s, doubling to 5 minutes; while the held links are still
     *  valid the retry never waits past their expiry. */
    private retryLater(chunk: Chunk, keptLinks: boolean): void {
        if (chunk.timer !== undefined) clearTimeout(chunk.timer);
        if (this.disposed) return;
        chunk.retries += 1;
        let delay =
            Math.min(
                DATASET_REMINT_FLOOR_SECONDS * 2 ** (chunk.retries - 1),
                DATASET_RETRY_CAP_SECONDS
            ) * 1000;
        if (keptLinks) delay = Math.max(1000, Math.min(delay, chunk.validUntil - Date.now()));
        chunk.nextRetryAt = Date.now() + delay;
        chunk.timer = setTimeout(() => {
            chunk.timer = undefined;
            void this.mint(chunk, "timer");
        }, delay);
    }

    private schedule(chunk: Chunk): void {
        if (chunk.timer !== undefined) clearTimeout(chunk.timer);
        if (this.disposed) return;
        chunk.timer = setTimeout(() => {
            chunk.timer = undefined;
            void this.mint(chunk, "timer");
        }, remintDelaySeconds(chunk.expiresIn) * 1000);
    }

    private isStale(chunk: Chunk): boolean {
        if (chunk.mintedAt === undefined) return false;
        const seconds = Math.min(remintDelaySeconds(chunk.expiresIn), chunk.expiresIn);
        return Date.now() >= chunk.mintedAt + seconds * 1000;
    }

    /** The entry's chunk, after any halving that happened while the caller waited. */
    private chunkFor(file: FileInfo): Chunk | undefined {
        return this.chunkOf.get(datasetEntryKey(file));
    }

    async getUrl(file: FileInfo): Promise<string | undefined> {
        const entry = datasetEntryKey(file);
        let chunk = this.chunkOf.get(entry);
        if (!chunk) return undefined;
        if (chunk.inFlight) {
            await chunk.inFlight;
        } else if (chunk.mintedAt === undefined) {
            await this.mint(chunk, "initial");
        } else if (
            chunk.failures.size === 0 &&
            this.isStale(chunk) &&
            (Date.now() >= chunk.nextRetryAt || Date.now() >= chunk.validUntil)
        ) {
            await this.mint(chunk, "fetch");
        }
        chunk = this.chunkFor(file);
        if (!chunk) return undefined;
        if (chunk.denied.has(entry) || chunk.failures.has(entry)) return undefined;
        return chunk.urls.get(entry);
    }

    async reportExpired(file: FileInfo, failedUrl?: string): Promise<void> {
        const entry = datasetEntryKey(file);
        const chunk = this.chunkOf.get(entry);
        if (!chunk) return;
        if (chunk.inFlight) {
            await chunk.inFlight;
            return;
        }
        if (failedUrl !== undefined && chunk.urls.get(entry) !== failedUrl) return;
        if (
            chunk.mintCause === "expired" &&
            chunk.mintedAt !== undefined &&
            Date.now() - chunk.mintedAt < DATASET_REMINT_FLOOR_SECONDS * 1000
        ) {
            chunk.denied.add(entry);
            this.notify();
            return;
        }
        await this.mint(chunk, "expired");
    }

    /** True when the file's link is due for a re-mint or past its expiry: the only time a failed
     *  playback is plausibly an expired link rather than a file problem. */
    isDue(file: FileInfo): boolean {
        const chunk = this.chunkOf.get(datasetEntryKey(file));
        if (!chunk || chunk.mintedAt === undefined) return false;
        return this.isStale(chunk) || Date.now() >= chunk.validUntil;
    }

    status(file: FileInfo): DatasetFileStatus {
        const entry = datasetEntryKey(file);
        const chunk = this.chunkOf.get(entry);
        if (!chunk) return { state: "unavailable", reason: DATASET_URL_UNAVAILABLE_MESSAGE };
        if (chunk.denied.has(entry)) {
            return { state: "unavailable", reason: DATASET_URL_DENIED_MESSAGE };
        }
        const failure = chunk.failures.get(entry);
        if (failure !== undefined) return { state: "unavailable", reason: failure };
        if (chunk.urls.has(entry)) return { state: "ready" };
        return { state: "pending" };
    }

    subscribe(listener: () => void): () => void {
        this.listeners.add(listener);
        return () => {
            this.listeners.delete(listener);
        };
    }

    dispose(): void {
        this.disposed = true;
        this.unsubscribeClear();
        this.chunks.forEach((chunk) => {
            if (chunk.timer !== undefined) clearTimeout(chunk.timer);
            chunk.timer = undefined;
        });
        this.listeners.clear();
    }
}

/**
 * One DatasetUrlCache per ordered list of dataset entries, disposed when the list changes and on
 * unmount. `version` changes each time a link or a status changes, so a viewer re-renders.
 */
export function useDatasetUrls(
    files: FileInfo[]
): Pick<DatasetUrlCache, "getUrl" | "reportExpired" | "status" | "isDue"> & { version: number } {
    const signature = files.map(datasetEntryKey).join("\u0001");
    // eslint-disable-next-line react-hooks/exhaustive-deps
    const cache = useMemo(() => new DatasetUrlCache(files), [signature]);
    const [version, setVersion] = useState(0);

    useEffect(() => {
        const unsubscribe = cache.subscribe(() => setVersion((v) => v + 1));
        return () => {
            unsubscribe();
            cache.dispose();
        };
    }, [cache]);

    return useMemo(
        () => ({
            getUrl: (file: FileInfo) => cache.getUrl(file),
            reportExpired: (file: FileInfo, failedUrl?: string) =>
                cache.reportExpired(file, failedUrl),
            status: (file: FileInfo) => cache.status(file),
            isDue: (file: FileInfo) => cache.isDue(file),
            version,
        }),
        [cache, version]
    );
}
