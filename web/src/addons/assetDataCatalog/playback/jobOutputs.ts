/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { fetchPresignedFile } from "../../../visualizerPlugin/core/presignedFetch";
import { getRos2Job, type Ros2JobOutput } from "../api/assetDataCatalogAPIService";
import { CATALOG_FOLDER_NAME } from "../constants";
import { MAX_OUTPUT_PAGES, OUTPUTS_PAGE_SIZE } from "./playbackIndex";

/** The largest JSON file (an index or a report) the playback reads. */
export const MAX_JSON_BYTES = 8 * 1024 * 1024;

/** The file key a job output has in its asset, as the download route takes it. */
export const jobFileKey = (jobId: string, relativePath: string): string =>
    `/${CATALOG_FOLDER_NAME}/ros2/${jobId}/${relativePath}`;

export class OutputsListingError extends Error {}

/**
 * Every output of a job, read page by page through the job route (so the API's own check decides
 * what the caller may list), up to `MAX_OUTPUT_PAGES` pages. `truncated` is true when the job has
 * more outputs than were read.
 */
export async function listJobOutputs(
    databaseId: string,
    assetId: string,
    jobId: string,
    signal?: AbortSignal
): Promise<{ outputs: Ros2JobOutput[]; truncated: boolean }> {
    const outputs: Ros2JobOutput[] = [];
    let start: number | undefined = 0;
    for (let page = 0; page < MAX_OUTPUT_PAGES && start !== undefined; page++) {
        const [ok, body] = await getRos2Job(
            databaseId,
            assetId,
            jobId,
            { outputsStart: start, outputsPageSize: OUTPUTS_PAGE_SIZE },
            { signal }
        );
        if (signal?.aborted) throw new DOMException("The operation was aborted", "AbortError");
        if (!ok) throw new OutputsListingError(body.message);
        if (Array.isArray(body.outputs)) outputs.push(...body.outputs);
        const next: number | undefined =
            typeof body.outputsNextStart === "number" && body.outputsNextStart > start
                ? body.outputsNextStart
                : undefined;
        start = next;
    }
    return { outputs, truncated: start !== undefined };
}

/** A job's file as bytes, refused above `limit` bytes. A failure carries the API's own words. */
export async function fetchJobFile(
    databaseId: string,
    assetId: string,
    jobId: string,
    relativePath: string,
    limit: number,
    signal?: AbortSignal
): Promise<ArrayBuffer> {
    const response = await fetchPresignedFile(
        { databaseId, assetId, key: jobFileKey(jobId, relativePath), signal },
        "The file could not be loaded."
    );
    const declared = Number(response.headers.get("content-length"));
    if (Number.isFinite(declared) && declared > limit)
        throw new Error("The file is too large to preview.");
    return readBounded(response, limit);
}

/**
 * The body as bytes, counted as it arrives: a body with no declared length (chunked, or behind a proxy) is
 * cancelled the moment it passes `limit`, so it is never held whole. A response without a stream is read in
 * one piece and checked after.
 */
export async function readBounded(response: Response, limit: number): Promise<ArrayBuffer> {
    const tooLarge = () => new Error("The file is too large to preview.");
    const reader = response.body?.getReader?.();
    if (!reader) {
        const whole = await response.arrayBuffer();
        if (whole.byteLength > limit) throw tooLarge();
        return whole;
    }
    const chunks: Uint8Array[] = [];
    let total = 0;
    for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        total += value.byteLength;
        if (total > limit) {
            await reader.cancel().catch(() => undefined);
            throw tooLarge();
        }
        chunks.push(value);
    }
    const out = new Uint8Array(total);
    let at = 0;
    for (const chunk of chunks) {
        out.set(chunk, at);
        at += chunk.byteLength;
    }
    return out.buffer;
}

/** A small JSON file of a job, or null when it cannot be read or parsed (an optional file). */
export async function fetchJobJson(
    databaseId: string,
    assetId: string,
    jobId: string,
    relativePath: string,
    signal?: AbortSignal
): Promise<unknown | null> {
    try {
        const buffer = await fetchJobFile(
            databaseId,
            assetId,
            jobId,
            relativePath,
            MAX_JSON_BYTES,
            signal
        );
        return JSON.parse(new TextDecoder().decode(buffer));
    } catch (error) {
        if ((error as { name?: string })?.name === "AbortError") throw error;
        return null;
    }
}
