/*
 * Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { apiClient } from "./apiClient";
import { isNetworkFailure, WRITE_OUTCOME_UNKNOWN_MESSAGE } from "./networkFailure";

export interface MoveFileRequest {
    sourcePath: string;
    destinationPath: string;
}

export interface CopyFileRequest {
    sourcePath: string;
    destinationPath: string;
    destinationAssetId?: string;
    destinationDatabaseId?: string;
}

export interface UnarchiveFileRequest {
    filePath: string;
}

export interface ArchiveFileRequest {
    filePath: string;
    isPrefix?: boolean;
}

export interface DeleteAssetPreviewResponse {
    success: boolean;
    message: string;
    assetId: string;
}

export interface FileOperationResponse {
    success: boolean;
    message: string;
    affectedFiles: string[];
}

export interface FileOperationResult {
    filePath: string;
    success: boolean;
    error?: string;
}

export interface GeneratePresignedUrlsRequest {
    databaseId: string;
    assetId: string;
    assetVersionId?: string;
    files: {
        key: string;
        name: string;
        versionId?: string;
    }[];
}

export interface PresignedUrlResult {
    fileName: string;
    url: string;
    error?: string;
}

/**
 * The error a file operation throws. Each operation is a write, so a request that got no reply
 * stays a `TypeError`, which `isNetworkFailure` checks, and carries `WRITE_OUTCOME_UNKNOWN_MESSAGE`:
 * the API may have carried it out. Any other failure keeps its message, or `fallback` when it has
 * none.
 */
const operationError = (error: any, fallback: string): Error =>
    isNetworkFailure(error)
        ? new TypeError(WRITE_OUTCOME_UNKNOWN_MESSAGE)
        : new Error(error?.message || fallback);

/**
 * Move a file within an asset
 */
export const moveFile = async (
    databaseId: string,
    assetId: string,
    request: MoveFileRequest
): Promise<FileOperationResponse> => {
    try {
        const response = await apiClient.post(`database/${databaseId}/assets/${assetId}/moveFile`, {
            body: request,
        });

        // The API returns the entire response object with success, message, and affectedFiles
        if (response) {
            return response;
        } else {
            throw new Error("Invalid response format");
        }
    } catch (error: any) {
        console.error("Error moving file:", error);
        throw operationError(error, "Failed to move file");
    }
};

/**
 * Copy a file within an asset or between assets
 */
export const copyFile = async (
    databaseId: string,
    assetId: string,
    request: CopyFileRequest
): Promise<FileOperationResponse> => {
    try {
        const response = await apiClient.post(`database/${databaseId}/assets/${assetId}/copyFile`, {
            body: request,
        });

        // The API returns the entire response object with success, message, and affectedFiles
        if (response) {
            return response;
        } else {
            throw new Error("Invalid response format");
        }
    } catch (error: any) {
        console.error("Error copying file:", error);
        throw operationError(error, "Failed to copy file");
    }
};

/**
 * Unarchive a file that was previously archived
 */
export const unarchiveFile = async (
    databaseId: string,
    assetId: string,
    request: UnarchiveFileRequest
): Promise<FileOperationResponse> => {
    try {
        const response = await apiClient.post(
            `database/${databaseId}/assets/${assetId}/unarchiveFile`,
            {
                body: request,
            }
        );

        // The API returns the entire response object with success, message, and affectedFiles
        if (response) {
            return response;
        } else {
            throw new Error("Invalid response format");
        }
    } catch (error: any) {
        console.error("Error unarchiving file:", error);
        throw operationError(error, "Failed to unarchive file");
    }
};

/**
 * Archive a file (soft delete)
 */
export const archiveFile = async (
    databaseId: string,
    assetId: string,
    request: ArchiveFileRequest
): Promise<FileOperationResponse> => {
    try {
        const response = await apiClient.del(
            `database/${databaseId}/assets/${assetId}/archiveFile`,
            {
                body: request,
            }
        );

        // The API returns the entire response object with success, message, and affectedFiles
        if (response) {
            return response;
        } else {
            throw new Error("Invalid response format");
        }
    } catch (error: any) {
        console.error("Error archiving file:", error);
        throw operationError(error, "Failed to archive file");
    }
};

/**
 * Delete an asset preview file
 */
export const deleteAssetPreview = async (
    databaseId: string,
    assetId: string
): Promise<DeleteAssetPreviewResponse> => {
    try {
        const response = await apiClient.del(
            `database/${databaseId}/assets/${assetId}/deleteAssetPreview`,
            {}
        );

        // The API returns the entire response object with success, message, and assetId
        if (response) {
            return response;
        } else {
            throw new Error("Invalid response format");
        }
    } catch (error: any) {
        console.error("Error deleting asset preview:", error);
        throw operationError(error, "Failed to delete asset preview");
    }
};

// Backend cap on file keys per bulk download request; larger sets page locally
export const MAX_DOWNLOAD_KEYS_PER_REQUEST = 1500;

// The sentence the bulk download route answers with (400) when the response it built is over its
// size budget (downloadAsset.py, MAX_DOWNLOAD_RESPONSE_BYTES); a caller splits the keys and retries.
export const BULK_DOWNLOAD_TOO_LARGE_MESSAGE =
    "Download request too large; split the keys across several requests";

// Pause before re-checking a bulk chunk whose request failed, so a throttled chunk is not
// immediately conceded to the per-file fallback.
export const BULK_URL_CHUNK_RETRY_DELAY_MILLIS = 1000;

/** Reported for a chunk whose keys could not be signed, after the retry also failed. */
export interface BulkDownloadUrlChunkFailure {
    keys: string[];
    error: any;
}

export interface BulkDownloadEntry {
    key: string;
    versionId?: string;
}

export interface BulkDownloadUrlResult {
    files: {
        key: string;
        versionId?: string | null;
        downloadUrl?: string | null;
        success: boolean;
        error?: string | null;
    }[];
    expiresIn: number;
}

/**
 * One bulk download request for up to MAX_DOWNLOAD_KEYS_PER_REQUEST files of one asset, each
 * optionally at a version. The caught error is thrown unchanged (an ApiError, or the TypeError of a
 * request that got no reply, which isNetworkFailure recognizes), so the caller words the refusal.
 */
export const requestBulkDownloadUrls = async (
    databaseId: string,
    assetId: string,
    entries: BulkDownloadEntry[]
): Promise<BulkDownloadUrlResult> => {
    if (entries.length > MAX_DOWNLOAD_KEYS_PER_REQUEST) {
        throw new Error(
            `A bulk download request holds at most ${MAX_DOWNLOAD_KEYS_PER_REQUEST} files`
        );
    }
    return apiClient.post(`database/${databaseId}/assets/${assetId}/download`, {
        body: {
            downloadType: "assetFile",
            keys: entries.map((e) =>
                e.versionId ? { key: e.key, versionId: e.versionId } : { key: e.key }
            ),
        },
    });
};

/**
 * Generate presigned download URLs for a set of file keys, returning a map
 * keyed by file key.
 *
 * Uses the bulk download API, paging locally in chunks of the backend's
 * per-request key limit. Keys that cannot be signed are omitted from the map.
 * A chunk whose request fails is re-checked once after a pause; if it fails again its
 * keys are reported through onChunkError, which lets a caller distinguish "these keys
 * could not be signed" from "these keys were not requested" and tell the user, rather
 * than silently falling back to one request per file.
 */
export const generateBulkDownloadUrlMap = async (
    databaseId: string,
    assetId: string,
    keys: string[],
    assetVersionId?: string,
    onChunkError?: (failure: BulkDownloadUrlChunkFailure) => void
): Promise<Map<string, string>> => {
    const urlByKey = new Map<string, string>();

    const requestChunk = (chunk: string[]) => {
        const downloadBody: any = {
            downloadType: "assetFile",
            keys: chunk,
        };
        if (assetVersionId) {
            downloadBody.assetVersionId = assetVersionId;
        }
        return apiClient.post(`database/${databaseId}/assets/${assetId}/download`, {
            body: downloadBody,
        });
    };

    for (let start = 0; start < keys.length; start += MAX_DOWNLOAD_KEYS_PER_REQUEST) {
        const chunk = keys.slice(start, start + MAX_DOWNLOAD_KEYS_PER_REQUEST);
        let response: any;
        try {
            response = await requestChunk(chunk);
        } catch (error) {
            // One bulk request stands in for up to MAX_DOWNLOAD_KEYS_PER_REQUEST per-file
            // requests, so conceding it inverts precisely when it costs most: the caller
            // then signs every key individually against the endpoint that just failed.
            console.error("Bulk URL generation failed for chunk, re-checking once:", error);
            await new Promise((resolve) => setTimeout(resolve, BULK_URL_CHUNK_RETRY_DELAY_MILLIS));
            try {
                response = await requestChunk(chunk);
            } catch (retryError) {
                console.error("Bulk URL generation failed for chunk after retry:", retryError);
                onChunkError?.({ keys: chunk, error: retryError });
                continue;
            }
        }

        for (const entry of response?.files || []) {
            if (entry.success && entry.downloadUrl) {
                urlByKey.set(entry.key, entry.downloadUrl);
            }
        }
    }

    return urlByKey;
};

/**
 * Generate presigned URLs for sharing files
 *
 * Uses the bulk download API (keys array, paged at the backend's per-request
 * limit). When assetVersionId is set, all files resolve to that asset version
 * snapshot. Otherwise each file resolves to its own S3 versionId when one is
 * provided (e.g. sharing a specific file version), or to the latest version.
 */
export const generatePresignedUrls = async (
    request: GeneratePresignedUrlsRequest
): Promise<[boolean, PresignedUrlResult[] | string]> => {
    try {
        const { databaseId, assetId, assetVersionId, files } = request;

        if (!files || files.length === 0) {
            return [false, "No files specified"];
        }

        const results: PresignedUrlResult[] = [];
        const nameByKey = new Map(files.map((f) => [f.key, f.name]));

        for (let start = 0; start < files.length; start += MAX_DOWNLOAD_KEYS_PER_REQUEST) {
            const chunk = files.slice(start, start + MAX_DOWNLOAD_KEYS_PER_REQUEST);
            try {
                const downloadBody: any = {
                    downloadType: "assetFile",
                    // An asset-version pin covers all files; otherwise send each
                    // file's own versionId when present (bulk accepts {key, versionId})
                    keys: chunk.map((f) =>
                        !assetVersionId && f.versionId
                            ? { key: f.key, versionId: f.versionId }
                            : f.key
                    ),
                };
                if (assetVersionId) {
                    downloadBody.assetVersionId = assetVersionId;
                }

                const response = await apiClient.post(
                    `database/${databaseId}/assets/${assetId}/download`,
                    {
                        body: downloadBody,
                    }
                );

                for (const entry of response?.files || []) {
                    const fileName = nameByKey.get(entry.key) || entry.key;
                    if (entry.success && entry.downloadUrl) {
                        results.push({ fileName, url: entry.downloadUrl });
                    } else {
                        results.push({
                            fileName,
                            url: "",
                            error: entry.error || "Failed to generate URL",
                        });
                    }
                }
            } catch (bulkError: any) {
                // Request-level failure marks every file in the chunk failed
                for (const file of chunk) {
                    results.push({
                        fileName: file.name,
                        url: "",
                        error: bulkError?.message || "Failed to generate URL",
                    });
                }
            }
        }

        return [true, results];
    } catch (error: any) {
        console.error("Error generating presigned URLs:", error);
        return [false, error?.message || "Failed to generate presigned URLs"];
    }
};

/**
 * Process multiple file operations (move or copy)
 */
export const processMultipleFileOperations = async (
    databaseId: string,
    assetId: string,
    files: string[],
    destinationFolder: string,
    operation: "move" | "copy",
    destinationAssetId?: string,
    destFileNames?: Record<string, string>,
    destinationDatabaseId?: string
): Promise<FileOperationResult[]> => {
    const results: FileOperationResult[] = [];

    for (const filePath of files) {
        try {
            // Use custom filename if provided, otherwise extract from source path
            const fileName = destFileNames?.[filePath] || filePath.split("/").pop() || filePath;
            const destinationPath = destinationFolder.endsWith("/")
                ? `${destinationFolder}${fileName}`
                : `${destinationFolder}/${fileName}`;

            if (operation === "move") {
                const response = await moveFile(databaseId, assetId, {
                    sourcePath: filePath,
                    destinationPath: destinationPath,
                });

                results.push({
                    filePath,
                    success: response.success,
                    error: response.success ? undefined : response.message,
                });
            } else {
                const response = await copyFile(databaseId, assetId, {
                    sourcePath: filePath,
                    destinationPath: destinationPath,
                    destinationAssetId: destinationAssetId,
                    ...(destinationDatabaseId && { destinationDatabaseId }),
                });

                results.push({
                    filePath,
                    success: response.success,
                    error: response.success ? undefined : response.message,
                });
            }
        } catch (error: any) {
            results.push({
                filePath,
                success: false,
                error: error.message || `Failed to ${operation} file`,
            });
        }
    }

    return results;
};
