/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { fetchPresignedFile } from "../../../visualizerPlugin/core/presignedFetch";
import { getRos2Job, type Ros2JobOutput } from "../api/assetDataCatalogAPIService";
import { MAX_OUTPUT_PAGES, OUTPUTS_PAGE_SIZE } from "./playbackIndex";

/** The largest JSON file (an index or a report) the playback reads. */
export const MAX_JSON_BYTES = 8 * 1024 * 1024;

/** The file key a job output has in its asset, as the download route takes it. */
export const jobFileKey = (jobId: string, relativePath: string): string =>
    `/catalog/ros2/${jobId}/${relativePath}`;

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
    const buffer = await response.arrayBuffer();
    if (buffer.byteLength > limit) throw new Error("The file is too large to preview.");
    return buffer;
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
