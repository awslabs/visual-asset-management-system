/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { useState, useCallback } from "react";
import AssetUploadService, {
    FileCompletionResult,
    InitializeUploadResponse,
    UploadPartResult,
} from "../../../services/AssetUploadService";
import { FileUploadTableItem } from "../FileUploadTable";
import { UploadSequence, calculateFileParts } from "../uploadSequencer";
import { safeGetFile } from "../../../utils/fileHandleCompat";
import {
    retryWithBackoff,
    extractErrorMessage,
    extractStatusCode,
    formatRetryMessage,
    stripGeneralErrorPrefixes,
} from "../uploadRetry";

interface FilePart {
    fileIndex: number;
    partNumber: number;
    start: number;
    end: number;
    uploadUrl: string;
    status: "pending" | "in-progress" | "completed" | "failed" | "cancelled";
    etag?: string;
    retryCount: number;
    sequenceId: number;
    lastError?: string;
    lastAttemptTime?: number;
}

interface SequenceInitResult {
    sequenceId: number;
    uploadId: string;
    response: InitializeUploadResponse;
}

/** A non-empty file whose uploaded parts are not all recorded when its sequence is completed. */
export interface IncompleteFileParts {
    fileIndex: number;
    relativeKey: string;
    expectedParts: number;
    recordedParts: number;
}

/**
 * The names of the files a refused initialization names by position.
 *
 * The server answers a request it refuses for blocked file extensions with `refusedFileIndexes`,
 * the positions of those files in the request's `files` list, and never with their names; the
 * names come from the keys this client sent. A value that is not a whole number inside the list
 * is skipped, and a response without the field (an older deployment) names no file.
 */
export function refusedFileNames(indexes: unknown, requestKeys: string[]): string[] {
    if (!Array.isArray(indexes)) return [];
    return indexes
        .filter((i): i is number => Number.isInteger(i) && i >= 0 && i < requestKeys.length)
        .map((i) => requestKeys[i]);
}

/**
 * The files a completion response says the server refused.
 *
 * Only an EXPLICIT `success === false` counts: a result omitting `success` is not evidence of
 * failure, and treating a missing field as one would fail every upload against a deployment
 * predating that field.
 */
export function getRefusedFileResults(response: any): FileCompletionResult[] {
    return (response?.fileResults || []).filter(
        (fileResult: FileCompletionResult) => fileResult?.success === false
    );
}

export function useMultiSequenceUpload() {
    const [sequenceUploadIds, setSequenceUploadIds] = useState<Map<number, string>>(new Map());
    const [sequenceInitStatuses, setSequenceInitStatuses] = useState<
        Map<number, "pending" | "in-progress" | "completed" | "failed">
    >(new Map());
    const [sequenceCompleteStatuses, setSequenceCompleteStatuses] = useState<
        Map<number, "pending" | "in-progress" | "completed" | "failed">
    >(new Map());

    // Files the SERVER rejected at completion, keyed by relativePath.
    //
    // A file whose parts uploaded cleanly has a client status of "Completed" even when completion
    // then refuses it — the server validates at that point and DELETES what it rejects. Building the
    // failure summary from client statuses alone therefore reported "Upload completed successfully"
    // for an upload that stored nothing for those files. Measured live on a `.previewFile.` companion
    // whose completion returned `success: false, error: "Error verifying base file for preview file"`.
    const [serverRejectedFiles, setServerRejectedFiles] = useState<
        Map<string, FileCompletionResult>
    >(new Map());

    /**
     * Initialize upload for a single sequence with retry logic
     */
    const initializeSequence = useCallback(
        async (
            sequence: UploadSequence,
            assetId: string,
            databaseId: string,
            fileUploadItems: FileUploadTableItem[],
            onRetry?: (retryCount: number, error: any, backoffMs: number) => void
        ): Promise<SequenceInitResult> => {
            console.log(
                `Initializing sequence ${sequence.sequenceId} with ${sequence.files.length} files`
            );

            // Mark sequence as in-progress
            setSequenceInitStatuses((prev) => {
                const newMap = new Map(prev);
                newMap.set(sequence.sequenceId, "in-progress");
                return newMap;
            });

            // The relative keys sent, in request order, so a refusal's file positions name them
            let requestKeys: string[] = [];
            try {
                // Check if this is an asset preview sequence
                const isAssetPreviewSequence = sequence.files.some(
                    (f) => f.index === 99999 || f.isAssetPreview
                );

                // Prepare file information for this sequence
                const files = await Promise.all(
                    sequence.files.map(async (fileInfo) => {
                        // Find the item by matching index property (not array index)
                        const item = fileUploadItems.find((i) => i.index === fileInfo.index);
                        if (!item) {
                            throw new Error(`File item not found for index ${fileInfo.index}`);
                        }

                        const file = await safeGetFile(item.handle);

                        // For asset preview files, use just the filename (no path)
                        const relativeKey =
                            fileInfo.index === 99999 || fileInfo.isAssetPreview
                                ? item.name // Just filename for asset preview
                                : item.relativePath; // Full path for regular files

                        // Handle zero-byte files
                        if (file.size === 0) {
                            return {
                                relativeKey,
                                file_size: 0,
                                num_parts: 0,
                            };
                        }

                        // Get parts for this file from the sequence
                        const parts = sequence.fileParts.get(fileInfo.index) || [];

                        return {
                            relativeKey,
                            file_size: file.size,
                            num_parts: parts.length,
                        };
                    })
                );

                requestKeys = files.map((f) => f.relativeKey);

                const uploadRequest = {
                    assetId,
                    databaseId,
                    uploadType: isAssetPreviewSequence
                        ? ("assetPreview" as const)
                        : ("assetFile" as const),
                    files,
                };

                // Use retry logic for init call. Init is not idempotent: a 504 can follow a request
                // that created the upload record and its multipart uploads, so a 504 is not retried.
                const response = await retryWithBackoff(
                    () => AssetUploadService.initializeUpload(uploadRequest),
                    `Initialize sequence ${sequence.sequenceId}`,
                    onRetry,
                    [429, 500, 502, 503]
                );

                // Store the uploadId for this sequence
                setSequenceUploadIds((prev) => {
                    const newMap = new Map(prev);
                    newMap.set(sequence.sequenceId, response.uploadId);
                    return newMap;
                });

                // Mark sequence as completed
                setSequenceInitStatuses((prev) => {
                    const newMap = new Map(prev);
                    newMap.set(sequence.sequenceId, "completed");
                    return newMap;
                });

                return {
                    sequenceId: sequence.sequenceId,
                    uploadId: response.uploadId,
                    response,
                };
            } catch (error: any) {
                const errorMessage = extractErrorMessage(error);
                const statusCode = extractStatusCode(error);
                console.error(
                    // Console logging only: a % specifier in the interpolated value can at most
                    // garble this one log line; nothing is executed, stored or returned from it.
                    // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
                    `Error initializing sequence ${sequence.sequenceId}:`,
                    `Status: ${statusCode}, Message: ${errorMessage}`
                );

                // Mark sequence as failed
                setSequenceInitStatuses((prev) => {
                    const newMap = new Map(prev);
                    newMap.set(sequence.sequenceId, "failed");
                    return newMap;
                });

                // A 400 is the server refusing this request (a file it does not accept, or a limit
                // the request is over), so sending it again fails the same way: the error carries
                // the server's reason in its own words and is marked refused, so the page offers no
                // retry. Any other failure keeps the sequence wording and stays retryable.
                const refused = statusCode === 400;
                const enhancedError = new Error(
                    refused
                        ? stripGeneralErrorPrefixes(errorMessage)
                        : `Sequence ${sequence.sequenceId} initialization failed (${statusCode}): ${errorMessage}`
                );
                (enhancedError as any).originalError = error;
                (enhancedError as any).statusCode = statusCode;
                (enhancedError as any).refused = refused;
                (enhancedError as any).refusedFiles = refused
                    ? refusedFileNames(error?.body?.refusedFileIndexes, requestKeys)
                    : [];
                throw enhancedError;
            }
        },
        []
    );

    /**
     * Complete upload for a single sequence with retry logic
     */
    const completeSequence = useCallback(
        async (
            sequence: UploadSequence,
            uploadId: string,
            assetId: string,
            databaseId: string,
            fileParts: FilePart[],
            fileUploadItems: FileUploadTableItem[],
            initResponse: InitializeUploadResponse,
            onRetry?: (retryCount: number, error: any, backoffMs: number) => void,
            cancelledFiles?: Set<number>
        ) => {
            console.log(`Completing sequence ${sequence.sequenceId}`);

            // Mark sequence as in-progress
            setSequenceCompleteStatuses((prev) => {
                const newMap = new Map(prev);
                newMap.set(sequence.sequenceId, "in-progress");
                return newMap;
            });

            try {
                // Group parts by file for this sequence
                const filePartsMap = new Map<number, UploadPartResult[]>();

                fileParts.forEach((part) => {
                    if (
                        part.sequenceId === sequence.sequenceId &&
                        part.status === "completed" &&
                        part.etag
                    ) {
                        if (!filePartsMap.has(part.fileIndex)) {
                            filePartsMap.set(part.fileIndex, []);
                        }

                        filePartsMap.get(part.fileIndex)?.push({
                            PartNumber: part.partNumber,
                            ETag: part.etag,
                        });
                    }
                });

                // Prepare completion files for this sequence using init response
                const incompleteFiles: IncompleteFileParts[] = [];
                const completionFiles = initResponse.files.map((fileResponse, responseIndex) => {
                    const fileInfo = sequence.files[responseIndex];

                    // Check if file was cancelled - send empty parts array
                    if (cancelledFiles && cancelledFiles.has(fileInfo.index)) {
                        return {
                            relativeKey: fileResponse.relativeKey,
                            uploadIdS3: fileResponse.uploadIdS3,
                            parts: [], // Empty parts = backend aborts the upload and stores nothing
                        };
                    }

                    const parts = filePartsMap.get(fileInfo.index) || [];

                    // Empty parts tell the backend to abandon the file, so a file the user did not
                    // cancel must carry every part it was given an upload URL for. A non-empty file
                    // short of that would be dropped (or stored empty) while the page reports it
                    // uploaded; stop the completion and fail the file instead.
                    const expectedParts = fileResponse.partUploadUrls?.length || 0;
                    const fileSize = fileUploadItems?.find((i) => i.index === fileInfo.index)?.size;
                    if (
                        parts.length < expectedParts ||
                        (parts.length === 0 && (fileSize || 0) > 0)
                    ) {
                        incompleteFiles.push({
                            fileIndex: fileInfo.index,
                            relativeKey: fileResponse.relativeKey,
                            expectedParts,
                            recordedParts: parts.length,
                        });
                    }

                    return {
                        relativeKey: fileResponse.relativeKey,
                        uploadIdS3: fileResponse.uploadIdS3,
                        parts,
                    };
                });

                if (incompleteFiles.length > 0) {
                    const incompleteError = new Error(
                        `Sequence ${sequence.sequenceId} was not completed: ` +
                            incompleteFiles
                                .map(
                                    (f) =>
                                        `${f.relativeKey} has ${f.recordedParts} of ${f.expectedParts} uploaded parts recorded`
                                )
                                .join(", ")
                    );
                    (incompleteError as any).incompleteFiles = incompleteFiles;
                    throw incompleteError;
                }

                // Check if this is an asset preview sequence
                const isAssetPreviewSequence = sequence.files.some(
                    (f) => f.index === 99999 || f.isAssetPreview
                );

                const completionRequest = {
                    assetId,
                    databaseId,
                    uploadType: isAssetPreviewSequence
                        ? ("assetPreview" as const)
                        : ("assetFile" as const),
                    files: completionFiles,
                };

                // Use retry logic for complete call. Completion retries transient server errors only;
                // a 504 is not retried because the completion may still be running.
                const response = await retryWithBackoff(
                    () => AssetUploadService.completeUpload(uploadId, completionRequest),
                    `Complete sequence ${sequence.sequenceId}`,
                    onRetry,
                    [429, 500, 502, 503]
                );

                // Record anything the server refused.
                const refused = getRefusedFileResults(response);
                if (refused.length > 0) {
                    console.warn(
                        `Sequence ${sequence.sequenceId}: ${refused.length} file(s) were rejected at ` +
                            `completion and are NOT stored: ` +
                            refused
                                .map((r) => `${r.relativeKey} (${r.error || "no reason given"})`)
                                .join(", ")
                    );
                    setServerRejectedFiles((prev) => {
                        const next = new Map(prev);
                        refused.forEach((fileResult) =>
                            next.set(fileResult.relativeKey, fileResult)
                        );
                        return next;
                    });
                }

                // Mark sequence as completed
                setSequenceCompleteStatuses((prev) => {
                    const newMap = new Map(prev);
                    newMap.set(sequence.sequenceId, "completed");
                    return newMap;
                });

                return response;
            } catch (error: any) {
                if (error?.incompleteFiles) {
                    // Stopped before any request was sent: fail the sequence with the message as
                    // written, so the file names reach the page unchanged.
                    console.error("Sequence completion stopped before sending:", error.message);
                    setSequenceCompleteStatuses((prev) => {
                        const newMap = new Map(prev);
                        newMap.set(sequence.sequenceId, "failed");
                        return newMap;
                    });
                    throw error;
                }

                const errorMessage = extractErrorMessage(error);
                const statusCode = extractStatusCode(error);
                console.error(
                    // Console logging only: a % specifier in the interpolated value can at most
                    // garble this one log line; nothing is executed, stored or returned from it.
                    // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
                    `Error completing sequence ${sequence.sequenceId}:`,
                    `Status: ${statusCode}, Message: ${errorMessage}`
                );

                // A 504 means the gateway stopped waiting while completion may still be running, so
                // the outcome is unverified: mark the sequence completed and return a warning.
                if (statusCode === 504) {
                    console.log(
                        `Sequence ${sequence.sequenceId} got 504 - completion outcome unverified`
                    );
                    setSequenceCompleteStatuses((prev) => {
                        const newMap = new Map(prev);
                        newMap.set(sequence.sequenceId, "completed");
                        return newMap;
                    });
                    return {
                        outcomeUnverified: true,
                        sequenceId: sequence.sequenceId,
                        message: errorMessage,
                    };
                }

                // Mark sequence as failed
                setSequenceCompleteStatuses((prev) => {
                    const newMap = new Map(prev);
                    newMap.set(sequence.sequenceId, "failed");
                    return newMap;
                });

                // Re-throw with enhanced error message
                const enhancedError = new Error(
                    `Sequence ${sequence.sequenceId} completion failed (${statusCode}): ${errorMessage}`
                );
                (enhancedError as any).originalError = error;
                (enhancedError as any).statusCode = statusCode;
                throw enhancedError;
            }
        },
        []
    );

    /**
     * Create file parts from sequence init responses
     */
    const createFilePartsFromSequences = useCallback(
        (
            sequences: UploadSequence[],
            initResults: SequenceInitResult[],
            fileUploadItems: FileUploadTableItem[]
        ): FilePart[] => {
            const allParts: FilePart[] = [];

            initResults.forEach((initResult) => {
                const sequence = sequences.find((s) => s.sequenceId === initResult.sequenceId);
                if (!sequence) return;

                initResult.response.files.forEach((fileResponse, responseIndex) => {
                    // Find the corresponding file in the sequence
                    const fileInfo = sequence.files[responseIndex];
                    if (!fileInfo) return;

                    // Find the item by matching index property (not array index)
                    const item = fileUploadItems.find((i) => i.index === fileInfo.index);
                    if (!item) {
                        console.error(`File item not found for index ${fileInfo.index}`);
                        return;
                    }

                    const fileSize = item.size;

                    // Handle zero-byte files
                    if (fileSize === 0 || fileResponse.partUploadUrls.length === 0) {
                        return;
                    }

                    // Get the parts info from the sequence
                    const partsInfo = sequence.fileParts.get(fileInfo.index) || [];

                    fileResponse.partUploadUrls.forEach((part, partIndex) => {
                        const partInfo = partsInfo[partIndex];
                        if (!partInfo) return;

                        allParts.push({
                            fileIndex: fileInfo.index,
                            partNumber: part.PartNumber,
                            start: partInfo.startByte,
                            end: partInfo.endByte,
                            uploadUrl: part.UploadUrl,
                            status: "pending",
                            etag: undefined,
                            retryCount: 0,
                            sequenceId: sequence.sequenceId,
                        });
                    });
                });
            });

            return allParts;
        },
        []
    );

    return {
        sequenceUploadIds,
        sequenceInitStatuses,
        sequenceCompleteStatuses,
        serverRejectedFiles,
        initializeSequence,
        completeSequence,
        createFilePartsFromSequences,
        setSequenceUploadIds,
        setSequenceInitStatuses,
        setSequenceCompleteStatuses,
    };
}
