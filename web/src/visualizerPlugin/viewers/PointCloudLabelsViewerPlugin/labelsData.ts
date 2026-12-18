/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { getDualAuthorizationHeader } from "../../../utils/authTokenUtils";
import { fetchPresignedFile } from "../../core/presignedFetch";
import { describeStreamFailure, streamResponseFailure } from "../../core/streamFailure";
import { auxiliaryPreviewStreamUrl } from "../../core/viewerData";
import {
    POINT_FORMAT_STRIDE,
    LabelsFormatError,
    POINT_CLOUD_LABELS_FOLDER,
    Sidecar,
    SIDECAR_MAX_BYTES,
    TILE_INDEX_FILE,
    TILE_INDEX_MAX_BYTES,
    TileEntry,
    TileIndex,
    parseSidecar,
    parseTileIndex,
    sidecarKeyFor,
} from "./labelsContract";
import {
    TILE_TOO_LARGE_MESSAGE,
    TileFormatError,
    TilePoints,
    parseTile,
    plannedLoad,
    planTiles,
    tilePointLimit,
} from "./tileParsing";

export interface FileRequest {
    databaseId: string;
    assetId: string;
    assetKey: string;
    assetVersionId?: string;
    signal?: AbortSignal;
}

export type SidecarResult =
    /** the file has not been labeled: no sidecar beside it */
    | { kind: "missing" }
    | { kind: "ok"; sidecar: Sidecar }
    /** the API or the bucket refused the read; `message` is the sentence to show */
    | { kind: "refused"; message: string }
    /** a sidecar was read but is not one this viewer can show */
    | { kind: "invalid"; message: string };

export type TileIndexResult =
    | { kind: "missing" }
    | { kind: "ok"; index: TileIndex }
    | { kind: "unavailable"; message: string };

const SIDECAR_SUBJECT = "the detections file";
const TILES_SUBJECT = "the point tiles";

const isAbort = (error: unknown, signal?: AbortSignal): boolean =>
    !!signal?.aborted || (error instanceof Error && error.name === "AbortError");

/**
 * Reads the detections sidecar beside the point cloud through the authorized download route. The
 * version of the point cloud is not passed on: the sidecar is a file of its own with its own
 * versions. The asset version is, since it names the state of every file of the asset.
 * Throws only for an abort.
 */
export async function loadSidecar(request: FileRequest): Promise<SidecarResult> {
    try {
        const response = await fetchPresignedFile(
            {
                databaseId: request.databaseId,
                assetId: request.assetId,
                key: sidecarKeyFor(request.assetKey),
                assetVersionId: request.assetVersionId,
                signal: request.signal,
            },
            SIDECAR_SUBJECT
        );
        const declared = Number(response.headers?.get?.("content-length"));
        if (Number.isFinite(declared) && declared > SIDECAR_MAX_BYTES) {
            return {
                kind: "invalid",
                message: "The detections file is too large to show in the browser.",
            };
        }
        let raw: unknown;
        try {
            raw = JSON.parse(await response.text());
        } catch {
            return { kind: "invalid", message: "The detections file is not valid JSON." };
        }
        return { kind: "ok", sidecar: parseSidecar(raw) };
    } catch (error) {
        if (isAbort(error, request.signal)) throw error;
        if (error instanceof LabelsFormatError) {
            return { kind: "invalid", message: error.message };
        }
        const failure = error as Error & { status?: number; fileNotFound?: boolean };
        if (failure.fileNotFound === true || failure.status === 404) return { kind: "missing" };
        return {
            kind: "refused",
            message: failure.message || `Unable to load ${SIDECAR_SUBJECT}.`,
        };
    }
}

function tileUrl(request: FileRequest, apiBase: string, file: string): string {
    return auxiliaryPreviewStreamUrl(
        apiBase,
        request.databaseId,
        request.assetId,
        request.assetKey,
        `${POINT_CLOUD_LABELS_FOLDER}/${file}`
    );
}

type TileFetch =
    | { ok: true; response: Response }
    | { ok: false; status: number | undefined; message: string };

async function fetchTileFile(
    request: FileRequest,
    apiBase: string,
    file: string
): Promise<TileFetch> {
    const url = tileUrl(request, apiBase, file);
    let response: Response;
    try {
        const authorization = await getDualAuthorizationHeader();
        response = await fetch(url, {
            headers: { Authorization: authorization },
            signal: request.signal,
        });
    } catch (error) {
        if (isAbort(error, request.signal)) throw error;
        return { ok: false, status: undefined, message: describeStreamFailure(TILES_SUBJECT, {}) };
    }
    if (response.ok) return { ok: true, response };
    const failure = await streamResponseFailure(response, `Unable to load ${TILES_SUBJECT}.`);
    return { ok: false, status: response.status, message: failure.message };
}

/** Reads the tile set's index. A 404 is the normal state of a file the pipeline has not tiled. */
export async function loadTileIndex(
    request: FileRequest,
    apiBase: string
): Promise<TileIndexResult> {
    const fetched = await fetchTileFile(request, apiBase, TILE_INDEX_FILE);
    if (!fetched.ok) {
        return fetched.status === 404
            ? { kind: "missing" }
            : { kind: "unavailable", message: fetched.message };
    }
    const ok = fetched.response;
    const declared = Number(ok.headers?.get?.("content-length"));
    if (Number.isFinite(declared) && declared > TILE_INDEX_MAX_BYTES) {
        return { kind: "unavailable", message: "The point tile index is too large to read." };
    }
    try {
        return { kind: "ok", index: parseTileIndex(JSON.parse(await ok.text())) };
    } catch (error) {
        if (isAbort(error, request.signal)) throw error;
        return {
            kind: "unavailable",
            message:
                error instanceof LabelsFormatError
                    ? error.message
                    : "The point tile index is not valid JSON.",
        };
    }
}

/** Reads and parses one tile. Throws an Error whose message is the sentence to show. */
export async function loadTile(
    request: FileRequest,
    apiBase: string,
    index: TileIndex,
    tile: TileEntry
): Promise<TilePoints> {
    if (tile.pointCount > tilePointLimit(tile)) throw new TileFormatError(TILE_TOO_LARGE_MESSAGE);
    const fetched = await fetchTileFile(request, apiBase, tile.file);
    if (!fetched.ok) throw new Error(fetched.message);
    // Checked before the body is read, so a wrong object is never downloaded whole. An answer that
    // follows a redirect may carry no Content-Length; the length is then checked after the read, by
    // `parseTile`, against the same expected size.
    const declared = fetched.response.headers?.get?.("content-length");
    if (declared !== null && declared !== undefined && declared !== "") {
        const expectedBytes = tile.pointCount * POINT_FORMAT_STRIDE[index.pointFormat] * 4;
        if (Number(declared) !== expectedBytes) {
            throw new TileFormatError(
                "A point tile has a different size than the index lists, so it was not loaded."
            );
        }
    }
    const bytes = await fetched.response.arrayBuffer();
    try {
        return parseTile(bytes, index.pointFormat, tile.pointCount);
    } catch (error) {
        if (error instanceof TileFormatError) throw error;
        throw new TileFormatError("A point tile could not be read.");
    }
}

export interface TileSetProgress {
    loaded: number;
    failed: number;
    /** points in the tiles that loaded */
    points: number;
    /** detail tiles left out to stay within the point budget */
    skippedForBudget: number;
}

/**
 * Loads the planned tiles one after another, the overview first, handing each to `onTile` as it
 * arrives so points appear while the rest load. A tile that fails does not stop the others.
 */
export async function loadTileSet(
    request: FileRequest,
    apiBase: string,
    index: TileIndex,
    onTile: (tile: TileEntry, points: TilePoints) => void,
    budget?: number
): Promise<TileSetProgress & { firstFailure: string | null }> {
    const plan = planTiles(index, budget);
    const { tiles } = plannedLoad(plan);
    const refused = plan.filter((entry) => entry.overLimit).length;
    const progress = {
        loaded: 0,
        failed: refused,
        points: 0,
        skippedForBudget: plan.filter((entry) => !entry.withinBudget && !entry.overLimit).length,
        firstFailure: refused > 0 ? TILE_TOO_LARGE_MESSAGE : (null as string | null),
    };
    for (const tile of tiles) {
        if (request.signal?.aborted) break;
        try {
            const points = await loadTile(request, apiBase, index, tile);
            if (request.signal?.aborted) break;
            onTile(tile, points);
            progress.loaded += 1;
            progress.points += points.count;
        } catch (error) {
            if (isAbort(error, request.signal)) break;
            progress.failed += 1;
            progress.firstFailure =
                progress.firstFailure ?? (error instanceof Error ? error.message : null);
        }
    }
    return progress;
}
