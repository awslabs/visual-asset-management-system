/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useState, useEffect, useCallback, useRef } from "react";
import {
    Box,
    Button,
    Container,
    Header,
    Link,
    SpaceBetween,
    StatusIndicator,
    ProgressBar,
    Alert,
    Popover,
} from "@cloudscape-design/components";
import { FileUploadTableItem, FileUploadTable } from "./FileUploadTable";
import { CompleteUploadResponse } from "../../services/AssetUploadService";
import AsyncUploadOutcome from "./AsyncUploadOutcome";
import { Metadata } from "../../components/single/Metadata";
import { AssetDetail } from "./AssetUpload";
import {
    FileInfo,
    createUploadSequences,
    needsMultiSequenceUpload,
    getUploadSummary,
} from "./uploadSequencer";
import {
    getRefusedFileResults,
    IncompleteFileParts,
    useMultiSequenceUpload,
} from "./hooks/useMultiSequenceUpload";
import { useFilePartsUpload } from "./hooks/useFilePartsUpload";
import { useAssetOperations } from "./hooks/useAssetOperations";
import {
    MANUAL_PART_RETRY_LIMIT,
    formatRetryMessage,
    partsEligibleForManualRetry,
    partsExhaustedManualRetries,
} from "./uploadRetry";
import { storedNoFile, UploadOutcome } from "./uploadOutcome";
import { PREVIEW_FILE_PATTERN } from "../../common/constants/fileFormats";
import Synonyms from "../../synonyms";
import { handOverToQueue } from "../../transfers/handover";
import QueuedTransferStep from "./QueuedTransferStep";
import { uploadSessionsEnabled } from "../../transfers";
import { ASSET_PREVIEW_INDEX } from "./uploadSelection";

/**
 * The sequences with no part to upload: every file in them is zero bytes. The part upload reports a
 * sequence finished only when its last part lands, so these must be completed directly (#787).
 */
function sequenceIdsWithoutParts(
    sequences: { sequenceId: number }[],
    parts: { sequenceId: number }[]
): number[] {
    const withParts = new Set(parts.map((p) => p.sequenceId));
    return sequences.map((s) => s.sequenceId).filter((id) => !withParts.has(id));
}

interface UploadManagerProps {
    assetDetail: AssetDetail;
    metadata: Metadata;
    fileItems: FileUploadTableItem[];
    onUploadComplete: (response: UploadOutcome) => void;
    onError: (error: Error) => void;
    isExistingAsset?: boolean;
    onCancel?: () => void;
    keyPrefix?: string;
}

interface UploadState {
    assetCreationStatus: "pending" | "in-progress" | "completed" | "failed";
    assetLinksStatus: "pending" | "in-progress" | "completed" | "failed" | "skipped";
    metadataStatus: "pending" | "in-progress" | "completed" | "failed" | "skipped";
    uploadInitStatus: "pending" | "in-progress" | "completed" | "failed" | "skipped";
    uploadStatus: "pending" | "in-progress" | "completed" | "failed" | "skipped";
    // "nothing-stored": every sequence finished but no file was stored. Not "failed", which offers
    // the completion retry for failed sequences; there are none to retry here.
    completionStatus:
        | "pending"
        | "in-progress"
        | "completed"
        | "failed"
        | "partial"
        | "nothing-stored"
        | "skipped";
    createdAssetId?: string;
    errors: { step: string; message: string }[];
    overallProgress: number;
    finalCompletionTriggered: boolean;
    largeFileAsynchronousHandling: boolean;
    hasUnverifiedCompletions: boolean;
    // Sequence IDs that failed initialization and are awaiting user retry/skip
    failedInitSequenceIds: number[];
    // The server refused the initialization (a 400), so a retry would fail the same way
    initRefused: boolean;
    // The files the refusal names by position, as this page sent them (shown as plain text)
    initRefusedFiles: string[];
    // Sequence IDs that failed completion and are awaiting user retry/skip
    failedCompletionSequenceIds: number[];
}

export default function UploadManager({
    assetDetail,
    metadata,
    fileItems,
    onUploadComplete,
    onError,
    isExistingAsset = false,
    onCancel,
}: UploadManagerProps) {
    // State
    const [uploadState, setUploadState] = useState<UploadState>({
        assetCreationStatus: isExistingAsset ? "completed" : "pending",
        assetLinksStatus:
            !isExistingAsset &&
            assetDetail.assetLinksFe &&
            (assetDetail.assetLinksFe.parents?.length ||
                assetDetail.assetLinksFe.child?.length ||
                assetDetail.assetLinksFe.related?.length)
                ? "pending"
                : "skipped",
        metadataStatus:
            isExistingAsset || Object.keys(metadata).length === 0 ? "skipped" : "pending",
        uploadInitStatus: fileItems.length > 0 ? "pending" : "skipped",
        uploadStatus: fileItems.length > 0 ? "pending" : "skipped",
        completionStatus: fileItems.length > 0 ? "pending" : "skipped",
        errors: [],
        overallProgress: 0,
        finalCompletionTriggered: false,
        largeFileAsynchronousHandling: false,
        hasUnverifiedCompletions: false,
        failedInitSequenceIds: [],
        initRefused: false,
        initRefusedFiles: [],
        failedCompletionSequenceIds: [],
    });

    const [fileUploadItems, setFileUploadItems] = useState<FileUploadTableItem[]>(fileItems);
    // Uploads whose completion accepted files over 1 GiB for asynchronous processing.
    const [asyncUploadIds, setAsyncUploadIds] = useState<string[]>([]);
    // Set once every large file processed after the upload is in the asset.
    const [asyncFilesLanded, setAsyncFilesLanded] = useState(false);
    const [isMultiSequence, setIsMultiSequence] = useState(false);
    const [totalSequences, setTotalSequences] = useState(0);
    const [completedInitSequences, setCompletedInitSequences] = useState(0);
    const [completedCompleteSequences, setCompletedCompleteSequences] = useState(0);
    const [skippedCompleteSequences, setSkippedCompleteSequences] = useState(0);
    const [retryMessage, setRetryMessage] = useState<string | null>(null);
    const [isRateLimitRetry, setIsRateLimitRetry] = useState(false);
    const [uploadSequences, setUploadSequences] = useState<any[]>([]);
    const [sequenceInitResults, setSequenceInitResults] = useState<any[]>([]);
    const [cancelledFiles, setCancelledFiles] = useState<Set<number>>(new Set());
    const [completingSequences, setCompletingSequences] = useState<Set<number>>(new Set());

    // Set when the transfer queue took the files; the legacy path then handles only what is left.
    const queuedTransferRef = useRef<{ id: string; fileCount: number } | null>(null);
    // The same, as state, when the queue holds the whole upload: the page then shows the queue's step.
    const [queuedOnly, setQueuedOnly] = useState<{ id: string; fileCount: number } | null>(null);
    // Set when the page runs its own upload after all (the queue answered legacy or failed, or the asset
    // preview image goes the direct way): only then are the direct upload's rows shown.
    const [directRows, setDirectRows] = useState(false);
    // The queue is expected to take the whole upload: the queue's step shows from the first frame, so the
    // direct upload's "0/0 parts completed" never flashes before the hand-over (D9).
    const queueExpected =
        !directRows &&
        uploadSessionsEnabled() &&
        fileItems.length > 0 &&
        fileItems.every((item) => item.index !== ASSET_PREVIEW_INDEX);

    /**
     * The transfer step. Hands the files to the transfer queue (resumable upload sessions) and returns
     * the files the legacy path still has to upload: all of them when sessions are off or the API
     * refused the routes, only the asset preview image when the queue took the rest (a session has no
     * preview upload type). Any failure to hand over leaves the legacy path in charge.
     */
    const handOverFiles = async (assetId: string): Promise<FileUploadTableItem[]> => {
        const candidates = fileItems.filter((item) => item.index !== ASSET_PREVIEW_INDEX);
        if (candidates.length === 0) return fileItems;
        try {
            const result = await handOverToQueue(
                {
                    databaseId: assetDetail.databaseId || "",
                    assetId,
                    assetLabel: assetDetail.assetName,
                },
                candidates
            );
            if (result.kind !== "queued") {
                setDirectRows(true);
                return fileItems;
            }
            queuedTransferRef.current = { id: result.id, fileCount: candidates.length };
            const rest = fileItems.filter((item) => item.index === ASSET_PREVIEW_INDEX);
            setFileUploadItems((prev) => prev.filter((item) => item.index === ASSET_PREVIEW_INDEX));
            if (rest.length > 0) setDirectRows(true);
            if (rest.length === 0) {
                setQueuedOnly({ id: result.id, fileCount: candidates.length });
                setUploadState((prev) => ({
                    ...prev,
                    uploadInitStatus: "completed",
                    uploadStatus: "completed",
                    completionStatus: "completed",
                    finalCompletionTriggered: true,
                }));
                onUploadComplete({
                    assetId,
                    message: "The files were handed to the transfer queue",
                    uploadId: result.id,
                    fileResults: [],
                    overallSuccess: true,
                    queuedTransfer: { id: result.id, fileCount: candidates.length },
                });
            }
            return rest;
        } catch (error) {
            console.warn(
                "The transfer queue did not take the files; using the direct upload",
                error
            );
            setDirectRows(true);
            return fileItems;
        }
    };

    // Ref to store the completion handler so it's accessible in callbacks
    const handleSequenceCompletionRef = useRef<((sequenceId: number) => Promise<void>) | null>(
        null
    );

    // Custom hooks
    const { createAsset, addMetadata, createAssetLinks } = useAssetOperations();
    const {
        sequenceUploadIds,
        sequenceInitStatuses,
        sequenceCompleteStatuses,
        serverRejectedFiles,
        initializeSequence,
        completeSequence,
        createFilePartsFromSequences,
    } = useMultiSequenceUpload();
    const {
        fileParts,
        completedParts,
        totalParts,
        setFileParts,
        getFileParts,
        setTotalParts,
        uploadFileParts,
        retryFailedParts,
        cancelFileParts,
    } = useFilePartsUpload();

    // Handle completion of individual sequences in parallel
    const handleSequenceCompletion = useCallback(
        async (sequenceId: number) => {
            console.log(`handleSequenceCompletion called for sequence ${sequenceId}`);

            // Prevent duplicate completion attempts
            if (completingSequences.has(sequenceId)) {
                console.log(`Sequence ${sequenceId} already being completed, skipping`);
                return;
            }

            const sequence = uploadSequences.find((s) => s.sequenceId === sequenceId);
            if (!sequence) {
                console.error(`Sequence ${sequenceId} not found`);
                return;
            }

            // Check if this is a preview file sequence
            const isPreviewSequence = sequence.files.some((f: any) => f.isPreviewFile);

            if (isPreviewSequence) {
                // For preview sequences, wait for all regular file sequences to complete first
                const regularSequences = uploadSequences.filter(
                    (s) => !s.files.some((f: any) => f.isPreviewFile)
                );

                if (regularSequences.length > 0) {
                    // Proceed once every regular sequence has finished (success or failure).
                    // Treating "failed" as done prevents preview-sequence retry loops when
                    // the user has skipped a failed regular sequence.
                    const allRegularSequencesSettled = regularSequences.every((s) => {
                        const status = sequenceCompleteStatuses.get(s.sequenceId);
                        return status === "completed" || status === "failed";
                    });

                    if (!allRegularSequencesSettled) {
                        console.log(
                            `Preview sequence ${sequenceId} waiting for regular sequences to complete first`
                        );
                        // Re-check in 1 second
                        setTimeout(() => {
                            if (handleSequenceCompletionRef.current) {
                                handleSequenceCompletionRef.current(sequenceId);
                            }
                        }, 1000);
                        return;
                    }
                }
            }

            setCompletingSequences((prev) => new Set(prev).add(sequenceId));

            try {
                const uploadId = sequenceUploadIds.get(sequenceId);
                if (!uploadId) {
                    console.error(`No uploadId found for sequence ${sequenceId}`);
                    return;
                }

                const initResult = sequenceInitResults.find(
                    (r: any) => r.sequenceId === sequenceId
                );
                if (!initResult) {
                    console.error(`No init result found for sequence ${sequenceId}`);
                    return;
                }

                const assetId = uploadState.createdAssetId || assetDetail.assetId || "";
                console.log(`Completing sequence ${sequenceId} with uploadId ${uploadId}`);

                // The parts are read at the moment of completion, not from this render's
                // `fileParts`: this handler runs as soon as the last part records its ETag, before
                // React has rendered that update.
                const result = await completeSequence(
                    sequence,
                    uploadId,
                    assetId,
                    assetDetail.databaseId || "",
                    getFileParts(),
                    fileUploadItems,
                    initResult.response,
                    (retryCount, error, backoffMs) => {
                        const { message, isRateLimit } = formatRetryMessage(
                            `Sequence ${sequenceId} completion`,
                            retryCount,
                            error,
                            backoffMs
                        );
                        setRetryMessage(message);
                        setIsRateLimitRetry(isRateLimit);
                    },
                    cancelledFiles
                );

                if (result && typeof result === "object") {
                    if ("outcomeUnverified" in result) {
                        setUploadState((prev) => ({ ...prev, hasUnverifiedCompletions: true }));
                    } else if ("largeFileAsynchronousHandling" in result) {
                        if (result.largeFileAsynchronousHandling === true) {
                            setUploadState((prev) => ({
                                ...prev,
                                largeFileAsynchronousHandling: true,
                            }));
                            const asyncUploadId = (result as any).uploadId || uploadId;
                            setAsyncUploadIds((prev) =>
                                prev.includes(asyncUploadId) ? prev : [...prev, asyncUploadId]
                            );
                            // A new large-file upload has files still to land.
                            setAsyncFilesLanded(false);
                        }
                    }
                }

                // Show the server's verdict on each file of this sequence in the file table. A file
                // whose parts uploaded already reads "Completed" from its upload progress, but the
                // server validates at completion and deletes what it refuses, so a refused file is
                // Failed with the server's reason. Every other file of a completed sequence is
                // stored, so one failed on an earlier attempt for missing parts reads Completed.
                const refusedReasons = new Map<number, string>();
                const refused = getRefusedFileResults(result);
                if (refused.length > 0) {
                    const fileIndexByKey = new Map<string, number>();
                    initResult.response.files.forEach(
                        (fileResponse: any, responseIndex: number) => {
                            const fileInfo = sequence.files[responseIndex];
                            if (fileInfo) {
                                fileIndexByKey.set(fileResponse.relativeKey, fileInfo.index);
                            }
                        }
                    );
                    refused.forEach((fileResult) => {
                        const fileIndex = fileIndexByKey.get(fileResult.relativeKey);
                        if (fileIndex !== undefined) {
                            refusedReasons.set(
                                fileIndex,
                                fileResult.error || "Rejected by the server at completion"
                            );
                        }
                    });
                }
                const sequenceFileIndices = new Set<number>(
                    sequence.files.map((f: any) => f.index)
                );
                setFileUploadItems((prev) =>
                    prev.map((item) => {
                        if (
                            !sequenceFileIndices.has(item.index) ||
                            cancelledFiles.has(item.index)
                        ) {
                            return item;
                        }
                        const reason = refusedReasons.get(item.index);
                        if (reason !== undefined) {
                            return { ...item, status: "Failed", error: reason };
                        }
                        if (item.status === "Failed") {
                            return {
                                ...item,
                                status: "Completed",
                                progress: 100,
                                loaded: item.total,
                                error: undefined,
                            };
                        }
                        return item;
                    })
                );

                setCompletedCompleteSequences((prev) => prev + 1);
                setRetryMessage(null);
                console.log(`Sequence ${sequenceId} completed successfully`);
            } catch (error: any) {
                // Console logging only: a % specifier in the interpolated value can at most garble
                // this one log line; nothing is executed, stored or returned from it.
                // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
                console.error(`Failed to complete sequence ${sequenceId}:`, error);
                setRetryMessage(null);
                // A completion stopped because a file's uploaded parts are not all recorded names
                // those files: show them as Failed, with the reason, instead of Completed.
                const incompleteFiles: IncompleteFileParts[] | undefined = error?.incompleteFiles;
                if (incompleteFiles && incompleteFiles.length > 0) {
                    const incompleteReasons = new Map<number, string>();
                    incompleteFiles.forEach((f) =>
                        incompleteReasons.set(
                            f.fileIndex,
                            `Not completed: ${f.recordedParts} of ${f.expectedParts} uploaded parts recorded`
                        )
                    );
                    setFileUploadItems((prev) =>
                        prev.map((item) =>
                            incompleteReasons.has(item.index)
                                ? {
                                      ...item,
                                      status: "Failed",
                                      error: incompleteReasons.get(item.index),
                                  }
                                : item
                        )
                    );
                }
                // Remove from in-flight set so the user can retry this sequence
                setCompletingSequences((prev) => {
                    const next = new Set(prev);
                    next.delete(sequenceId);
                    return next;
                });
                setUploadState((prev) => ({
                    ...prev,
                    completionStatus: "failed",
                    failedCompletionSequenceIds: prev.failedCompletionSequenceIds.includes(
                        sequenceId
                    )
                        ? prev.failedCompletionSequenceIds
                        : [...prev.failedCompletionSequenceIds, sequenceId],
                    errors: [
                        ...prev.errors,
                        {
                            step: `Sequence ${sequenceId} Completion`,
                            message: error.message,
                        },
                    ],
                }));
            }
        },
        [
            completingSequences,
            uploadSequences,
            sequenceUploadIds,
            sequenceInitResults,
            uploadState.createdAssetId,
            assetDetail.assetId,
            assetDetail.databaseId,
            getFileParts,
            fileUploadItems,
            completeSequence,
            cancelledFiles,
            sequenceCompleteStatuses,
        ]
    );

    // Store the handler in ref so it's accessible in callbacks
    handleSequenceCompletionRef.current = handleSequenceCompletion;

    // Main upload process
    useEffect(() => {
        const performUpload = async () => {
            try {
                // Step 1: Create Asset (if not existing)
                let assetId = assetDetail.assetId || "";
                if (!isExistingAsset && assetDetail.databaseId) {
                    setUploadState((prev) => ({ ...prev, assetCreationStatus: "in-progress" }));
                    try {
                        const assetResponse = await createAsset(assetDetail);
                        // A response without an id is a failed create too: the sequence below skips
                        // every remaining step when assetId is empty, so it would otherwise sit on
                        // the in-progress spinner exactly as a rejection did.
                        if (!assetResponse?.assetId) {
                            throw new Error(
                                assetResponse?.message ||
                                    `Failed to create ${Synonyms.asset}: no ${Synonyms.asset} ID was returned`
                            );
                        }
                        assetId = assetResponse.assetId;
                    } catch (error: any) {
                        setUploadState((prev) => ({
                            ...prev,
                            assetCreationStatus: "failed",
                            errors: [
                                ...prev.errors,
                                {
                                    step: `${Synonyms.Asset} Creation`,
                                    message: error.message || `Failed to create ${Synonyms.asset}`,
                                },
                            ],
                        }));
                        // Stop here - don't continue to next steps
                        return;
                    }
                    setUploadState((prev) => ({
                        ...prev,
                        assetCreationStatus: "completed",
                        createdAssetId: assetId,
                    }));

                    // Step 2: Add Metadata
                    if (Object.keys(metadata).length > 0) {
                        setUploadState((prev) => ({ ...prev, metadataStatus: "in-progress" }));
                        try {
                            await addMetadata(assetDetail.databaseId, assetId, metadata);
                            setUploadState((prev) => ({ ...prev, metadataStatus: "completed" }));
                        } catch (error: any) {
                            setUploadState((prev) => ({
                                ...prev,
                                metadataStatus: "failed",
                                errors: [
                                    ...prev.errors,
                                    {
                                        step: "Metadata",
                                        message: error.message || "Failed to add metadata",
                                    },
                                ],
                            }));
                            // Stop here - don't continue to next steps
                            return;
                        }
                    }

                    // Step 2.5: Create Asset Links
                    if (
                        assetDetail.assetLinksFe &&
                        (assetDetail.assetLinksFe.parents?.length ||
                            assetDetail.assetLinksFe.child?.length ||
                            assetDetail.assetLinksFe.related?.length)
                    ) {
                        setUploadState((prev) => ({ ...prev, assetLinksStatus: "in-progress" }));
                        const linkResult = await createAssetLinks(assetId, assetDetail);
                        if (linkResult.success) {
                            setUploadState((prev) => ({ ...prev, assetLinksStatus: "completed" }));
                        } else {
                            setUploadState((prev) => ({
                                ...prev,
                                assetLinksStatus: "failed",
                                errors: [
                                    ...prev.errors,
                                    ...linkResult.errors.map((err) => ({
                                        step: "Asset Links",
                                        message: err,
                                    })),
                                ],
                            }));
                            // Stop here - don't continue to next steps
                            return;
                        }
                    }
                } else if (assetId) {
                    setUploadState((prev) => ({ ...prev, createdAssetId: assetId }));
                }

                // Step 3: Initialize Upload Sequences
                let legacyItems = fileItems;
                if (fileItems.length > 0 && assetId) {
                    legacyItems = await handOverFiles(assetId);
                    if (legacyItems.length === 0) return;
                }
                if (legacyItems.length > 0 && assetId) {
                    // Convert fileItems to FileInfo
                    const fileInfos: FileInfo[] = legacyItems.map((item, index) => ({
                        index: item.index, // Use original index to preserve special indices like 99999
                        name: item.name,
                        size: item.size,
                        relativePath: item.relativePath,
                        handle: item.handle,
                        isPreviewFile: item.relativePath.includes(PREVIEW_FILE_PATTERN),
                        isAssetPreview: item.index === 99999, // Mark asset preview files
                    }));

                    // Create sequences and store in state
                    const sequences = createUploadSequences(fileInfos);
                    setUploadSequences(sequences);

                    const isMulti = needsMultiSequenceUpload(fileInfos);
                    setIsMultiSequence(isMulti);
                    setTotalSequences(sequences.length);

                    console.log(
                        `Created ${sequences.length} upload sequences (multi-sequence: ${isMulti})`
                    );

                    // Initialize all sequences
                    setUploadState((prev) => ({ ...prev, uploadInitStatus: "in-progress" }));
                    const initResults = [];

                    let initFailed = false;
                    for (const sequence of sequences) {
                        try {
                            const result = await initializeSequence(
                                sequence,
                                assetId,
                                assetDetail.databaseId || "",
                                fileUploadItems,
                                (retryCount, error, backoffMs) => {
                                    // Show retry message
                                    const { message, isRateLimit } = formatRetryMessage(
                                        `Sequence ${sequence.sequenceId} initialization`,
                                        retryCount,
                                        error,
                                        backoffMs
                                    );
                                    setRetryMessage(message);
                                    setIsRateLimitRetry(isRateLimit);
                                }
                            );
                            initResults.push(result);
                            setCompletedInitSequences((prev) => prev + 1);
                            setRetryMessage(null); // Clear retry message on success
                        } catch (error: any) {
                            console.error(
                                // Console logging only: a % specifier in the interpolated value can
                                // at most garble this one log line; nothing is executed, stored or
                                // returned from it.
                                // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
                                `Failed to initialize sequence ${sequence.sequenceId}:`,
                                error
                            );
                            setRetryMessage(null); // Clear retry message on final failure
                            setUploadState((prev) => ({
                                ...prev,
                                uploadInitStatus: "failed",
                                initRefused: !!error.refused,
                                initRefusedFiles: error.refusedFiles || [],
                                failedInitSequenceIds: prev.failedInitSequenceIds.includes(
                                    sequence.sequenceId
                                )
                                    ? prev.failedInitSequenceIds
                                    : [...prev.failedInitSequenceIds, sequence.sequenceId],
                                errors: [
                                    ...prev.errors,
                                    {
                                        step: "Upload Initialization",
                                        message: error.message,
                                    },
                                ],
                            }));
                            initFailed = true;
                            break;
                        }
                    }

                    if (initFailed) {
                        // Stop here; user will choose Retry or Skip from the UI
                        return;
                    }

                    // Store init results in state
                    setSequenceInitResults(initResults);
                    setUploadState((prev) => ({ ...prev, uploadInitStatus: "completed" }));

                    // Create file parts from all init results
                    const allParts = createFilePartsFromSequences(
                        sequences,
                        initResults,
                        fileUploadItems
                    );

                    console.log(
                        `Created ${allParts.length} file parts from ${sequences.length} sequences`
                    );
                    console.log(`Sample parts:`, allParts.slice(0, 3));

                    // Set file parts and total parts synchronously
                    setFileParts(allParts);
                    setTotalParts(allParts.length);

                    // Mark zero-byte files as completed
                    setFileUploadItems((prev) =>
                        prev.map((item) =>
                            item.size === 0
                                ? {
                                      ...item,
                                      status: "Completed",
                                      progress: 100,
                                      loaded: item.total,
                                  }
                                : item
                        )
                    );

                    // Wait a tick to ensure state is updated
                    await new Promise((resolve) => setTimeout(resolve, 100));

                    // Complete the sequences of zero-byte files, which the part upload below never
                    // reports. Read from this run's `sequences`: the `uploadSequences` state this
                    // effect closed over on mount is still the empty initial list (#787).
                    if (handleSequenceCompletionRef.current) {
                        sequenceIdsWithoutParts(sequences, allParts).forEach((sequenceId) =>
                            handleSequenceCompletionRef.current!(sequenceId)
                        );
                    }

                    // Step 4: Upload File Parts with sequence completion callback
                    if (allParts.length > 0) {
                        console.log(`Starting upload of ${allParts.length} parts`);
                        setUploadState((prev) => ({
                            ...prev,
                            uploadStatus: "in-progress",
                            completionStatus: "in-progress",
                        }));

                        const uploadResult = await uploadFileParts(
                            fileUploadItems,
                            allParts,
                            (completed, total) => {
                                const progress = Math.round((completed / total) * 100);
                                console.log(
                                    `Upload progress: ${completed}/${total} parts (${progress}%)`
                                );
                                setUploadState((prev) => ({ ...prev, overallProgress: progress }));
                            },
                            (fileIndex, progress, failedReason) =>
                                setFileUploadItems((prev) =>
                                    withFileProgress(prev, fileIndex, progress, failedReason)
                                ),
                            // Sequence completion callback - triggers parallel completion
                            (sequenceId) => {
                                console.log(
                                    `Sequence ${sequenceId} parts completed, triggering completion`
                                );
                                // Trigger completion for this sequence asynchronously using ref
                                if (handleSequenceCompletionRef.current) {
                                    handleSequenceCompletionRef.current(sequenceId);
                                }
                            }
                        );

                        console.log(`Upload result:`, uploadResult);

                        if (uploadResult.success) {
                            console.log(`All parts uploaded successfully`);
                            setUploadState((prev) => ({ ...prev, uploadStatus: "completed" }));
                        } else {
                            console.error(
                                `Upload failed with ${uploadResult.failedCount} failed parts`
                            );
                            setUploadState((prev) => ({
                                ...prev,
                                uploadStatus: "failed",
                                errors: [
                                    ...prev.errors,
                                    {
                                        step: "File Upload",
                                        message: `${uploadResult.failedCount} file parts failed to upload`,
                                    },
                                ],
                            }));
                        }
                    } else {
                        // No parts to upload (all zero-byte files)
                        console.log(`No parts to upload (all zero-byte files)`);
                        // Every sequence was completed above.
                        setUploadState((prev) => ({
                            ...prev,
                            uploadStatus: "completed",
                            completionStatus: "in-progress",
                        }));
                    }
                } else if (fileItems.length === 0) {
                    // No files to upload
                    const mockResponse: CompleteUploadResponse = {
                        assetId,
                        message: `${Synonyms.Asset} created successfully without files`,
                        uploadId: "no-upload-required",
                        fileResults: [],
                        overallSuccess: true,
                    };
                    setUploadState((prev) => ({ ...prev, finalCompletionTriggered: true }));
                    onUploadComplete(mockResponse);
                }
            } catch (error: any) {
                console.error("Upload process error:", error);
                onError(error);
            }
        };

        performUpload();
    }, []); // Run once on mount - handleSequenceCompletion is stable via useCallback

    // Sync completionStatus and failedCompletionSequenceIds from sequenceCompleteStatuses.
    // This is a safety net: `sequenceCompleteStatuses` (managed by useMultiSequenceUpload)
    // is the source of truth for per-sequence completion outcomes. If any sequence is in
    // "failed" state but the UI still shows "in-progress", force it to "failed" and surface
    // the Retry/Skip UI. Covers cases where the direct catch-block state update raced with
    // another setUploadState or was otherwise missed.
    useEffect(() => {
        if (uploadState.finalCompletionTriggered) return;

        const failedIds: number[] = [];
        sequenceCompleteStatuses.forEach((status, sequenceId) => {
            if (status === "failed") {
                failedIds.push(sequenceId);
            }
        });

        if (failedIds.length === 0) return;

        setUploadState((prev) => {
            // Skip if already reflecting these failures
            const sameCount = prev.failedCompletionSequenceIds.length === failedIds.length;
            const sameIds =
                sameCount && failedIds.every((id) => prev.failedCompletionSequenceIds.includes(id));
            if (prev.completionStatus === "failed" && sameIds) {
                return prev;
            }
            return {
                ...prev,
                completionStatus: "failed",
                failedCompletionSequenceIds: failedIds,
            };
        });
    }, [sequenceCompleteStatuses, uploadState.finalCompletionTriggered]);

    // Monitor for all sequences completed (or skipped after failure)
    useEffect(() => {
        const accountedSequences = completedCompleteSequences + skippedCompleteSequences;
        if (
            uploadSequences.length > 0 &&
            accountedSequences === uploadSequences.length &&
            !uploadState.finalCompletionTriggered
        ) {
            console.log(
                `All sequences accounted for (${completedCompleteSequences} completed, ${skippedCompleteSequences} skipped), triggering final completion`
            );

            const hasSkipped = skippedCompleteSequences > 0;
            // Build fileResults for any files that were skipped/failed so the summary UI can list them
            const clientFailedFileResults = fileUploadItems
                .filter((item) => item.status === "Failed" || (item.status as any) === "Cancelled")
                .map((item) => ({
                    relativeKey: item.relativePath,
                    uploadIdS3: "",
                    success: false,
                    error:
                        (item.status as any) === "Cancelled"
                            ? "Upload cancelled"
                            : item.error || "Upload failed",
                }));
            // A file the SERVER refused at completion has a client status of "Completed" — its parts
            // uploaded fine — so it is absent from the list above, and the summary reported success for
            // an upload that stored nothing for it. Fold those in, skipping any file already listed as
            // a client-side failure so one file cannot appear twice.
            const clientFailedKeys = new Set(clientFailedFileResults.map((r) => r.relativeKey));
            const serverOnlyRejections = Array.from(serverRejectedFiles.values()).filter(
                (r) => !clientFailedKeys.has(r.relativeKey)
            );
            const failedFileResults = [...clientFailedFileResults, ...serverOnlyRejections];
            // A file that failed — refused by the server, or stopped before completion — was not
            // stored, so the upload is not "Completed". Cancelled files are the user's choice and
            // keep the plain completed state with its cancellation notice.
            const hasFailedFiles =
                serverOnlyRejections.length > 0 ||
                fileUploadItems.some((item) => item.status === "Failed");
            // An upload that stored none of its files failed as a whole and says so; one that
            // stored some of them is completed with errors.
            const noFilesStored = storedNoFile(
                fileUploadItems,
                cancelledFiles,
                new Set(serverRejectedFiles.keys())
            );

            setUploadState((prev) => ({
                ...prev,
                completionStatus: noFilesStored
                    ? "nothing-stored"
                    : hasSkipped || hasFailedFiles
                    ? "partial"
                    : "completed",
                finalCompletionTriggered: true,
            }));

            const firstUploadId = sequenceUploadIds.values().next().value;
            const finalResponse: UploadOutcome = {
                assetId: uploadState.createdAssetId || assetDetail.assetId || "",
                message: noFilesStored
                    ? `Upload failed: none of the ${fileUploadItems.length} file(s) were stored`
                    : hasSkipped || hasFailedFiles || cancelledFiles.size > 0
                    ? `Upload completed with ${failedFileResults.length} file(s) failed/cancelled`
                    : "Upload completed successfully",
                uploadId: firstUploadId || "no-upload-required",
                fileResults: failedFileResults,
                overallSuccess: !hasSkipped && failedFileResults.length === 0,
                noFilesStored,
                largeFileAsynchronousHandling: uploadState.largeFileAsynchronousHandling,
                ...(queuedTransferRef.current ? { queuedTransfer: queuedTransferRef.current } : {}),
            };
            onUploadComplete(finalResponse);
        }
    }, [
        completedCompleteSequences,
        skippedCompleteSequences,
        uploadSequences.length,
        uploadState.finalCompletionTriggered,
        uploadState.createdAssetId,
        uploadState.largeFileAsynchronousHandling,
        assetDetail.assetId,
        sequenceUploadIds,
        cancelledFiles,
        fileUploadItems,
        serverRejectedFiles,
        onUploadComplete,
    ]);

    // State for cancel confirmation
    const [cancelConfirmFileIndex, setCancelConfirmFileIndex] = useState<number | null>(null);

    // Handle file cancellation with confirmation
    const handleCancelFile = useCallback((fileIndex: number) => {
        setCancelConfirmFileIndex(fileIndex);
    }, []);

    // Confirm file cancellation
    const confirmCancelFile = useCallback(
        (fileIndex: number) => {
            console.log(`Cancelling file at index ${fileIndex}`);

            // Add to cancelled files set
            setCancelledFiles((prev) => new Set(prev).add(fileIndex));

            // Cancel all parts for this file
            cancelFileParts(fileIndex);

            // Update file item status
            setFileUploadItems((prev) =>
                prev.map((item) =>
                    item.index === fileIndex
                        ? { ...item, status: "Cancelled" as any, progress: 0 }
                        : item
                )
            );

            // Clear confirmation state
            setCancelConfirmFileIndex(null);
        },
        [cancelFileParts]
    );

    // Retry handler
    const handleRetry = useCallback(async () => {
        // Get the updated parts synchronously by using functional state update
        let updatedParts: any[] = [];
        let eligibleCount = 0;
        let exhaustedCount = 0;
        setFileParts((prev) => {
            eligibleCount = partsEligibleForManualRetry(prev).length;
            exhaustedCount = partsExhaustedManualRetries(prev).length;
            updatedParts = prev.map((part) => {
                if (part.status === "failed" && part.retryCount < MANUAL_PART_RETRY_LIMIT) {
                    return {
                        ...part,
                        status: "pending",
                        lastError: undefined,
                    };
                }
                return part;
            });
            return updatedParts;
        });

        // No parts left to re-queue: empty uploadFileParts queues report success and leave the
        // page stuck on In Progress with no Retry/Skip path (see #812).
        if (eligibleCount === 0) {
            const message =
                exhaustedCount > 0
                    ? `${exhaustedCount} file part(s) failed after ${MANUAL_PART_RETRY_LIMIT} retries. Skip the failed parts or go back to review.`
                    : "No failed file parts are available to retry.";
            setUploadState((prev) => ({
                ...prev,
                uploadStatus: "failed",
                errors: [
                    ...prev.errors.filter((e) => e.step !== "File Upload"),
                    { step: "File Upload", message },
                ],
            }));
            return;
        }

        // Calculate current progress based on completed parts only
        const completedPartsCount = updatedParts.filter((p) => p.status === "completed").length;
        const totalPartsCount = updatedParts.length;
        const currentProgress = Math.round((completedPartsCount / totalPartsCount) * 100);

        // Reset upload status to in-progress and update progress
        setUploadState((prev) => ({
            ...prev,
            uploadStatus: "in-progress",
            overallProgress: currentProgress,
            errors: prev.errors.filter((e) => e.step !== "File Upload"),
        }));

        // Reset file statuses for files with failed parts
        const fileIndicesWithFailedParts = new Set(
            updatedParts
                .filter((part) => part.status === "pending" && part.retryCount > 0)
                .map((part) => part.fileIndex)
        );

        setFileUploadItems((prev) =>
            prev.map((item) =>
                fileIndicesWithFailedParts.has(item.index)
                    ? { ...item, status: "In Progress", error: undefined }
                    : item
            )
        );

        // Re-trigger upload with the updated parts
        const uploadResult = await uploadFileParts(
            fileUploadItems,
            updatedParts,
            (completed, total) => {
                const progress = Math.round((completed / total) * 100);
                setUploadState((prev) => ({ ...prev, overallProgress: progress }));
            },
            (fileIndex, progress, failedReason) =>
                setFileUploadItems((prev) =>
                    withFileProgress(prev, fileIndex, progress, failedReason)
                ),
            (sequenceId) => {
                if (handleSequenceCompletionRef.current) {
                    handleSequenceCompletionRef.current(sequenceId);
                }
            }
        );

        if (uploadResult.success) {
            setUploadState((prev) => ({ ...prev, uploadStatus: "completed" }));
        } else {
            // If retry failed, set status back to failed
            setUploadState((prev) => ({
                ...prev,
                uploadStatus: "failed",
                errors: [
                    ...prev.errors,
                    {
                        step: "File Upload",
                        message: `${uploadResult.failedCount} file parts failed to upload after retry`,
                    },
                ],
            }));
        }
    }, [uploadFileParts, fileUploadItems, setFileParts, setFileUploadItems]);

    // Retry handler for individual file
    const handleRetryFile = useCallback(
        async (fileIndex: number) => {
            console.log(`Retrying file at index ${fileIndex}`);

            // A file can be Failed with every part uploaded: refused by the server at completion,
            // or stopped before completion. Re-uploading has nothing to send for it and would
            // leave its row Queued; the completion step's own Retry is the action for that case.
            if (!hasFailedParts(getFileParts(), fileIndex)) {
                console.log(`File at index ${fileIndex} has no failed parts to re-upload`);
                return;
            }

            // Get the updated parts synchronously for this specific file
            let updatedParts: any[] = [];
            let eligibleCount = 0;
            let exhaustedCount = 0;
            setFileParts((prev) => {
                eligibleCount = partsEligibleForManualRetry(prev, fileIndex).length;
                exhaustedCount = partsExhaustedManualRetries(prev, fileIndex).length;
                updatedParts = prev.map((part) => {
                    if (
                        part.status === "failed" &&
                        part.fileIndex === fileIndex &&
                        part.retryCount < MANUAL_PART_RETRY_LIMIT
                    ) {
                        return {
                            ...part,
                            status: "pending",
                            lastError: undefined,
                        };
                    }
                    return part;
                });
                return updatedParts;
            });

            if (eligibleCount === 0) {
                const message =
                    exhaustedCount > 0
                        ? `File part(s) for this file failed after ${MANUAL_PART_RETRY_LIMIT} retries. Skip the failed parts or go back to review.`
                        : "No failed file parts are available to retry for this file.";
                setUploadState((prev) => ({
                    ...prev,
                    uploadStatus: "failed",
                    errors: [
                        ...prev.errors.filter((e) => e.step !== "File Upload"),
                        { step: "File Upload", message },
                    ],
                }));
                return;
            }

            // Calculate current progress based on completed parts only
            const completedPartsCount = updatedParts.filter((p) => p.status === "completed").length;
            const totalPartsCount = updatedParts.length;
            const currentProgress = Math.round((completedPartsCount / totalPartsCount) * 100);

            // Reset upload status to in-progress if it was failed and update progress
            setUploadState((prev) => ({
                ...prev,
                uploadStatus: prev.uploadStatus === "failed" ? "in-progress" : prev.uploadStatus,
                overallProgress: currentProgress,
                errors: prev.errors.filter((e) => e.step !== "File Upload"),
            }));

            // Update file status
            setFileUploadItems((prev) =>
                prev.map((item) =>
                    item.index === fileIndex
                        ? { ...item, status: "In Progress", error: undefined }
                        : item
                )
            );

            // Re-trigger upload with the updated parts
            const uploadResult = await uploadFileParts(
                fileUploadItems,
                updatedParts,
                (completed, total) => {
                    const progress = Math.round((completed / total) * 100);
                    setUploadState((prev) => ({ ...prev, overallProgress: progress }));
                },
                (fileIdx, progress, failedReason) =>
                    setFileUploadItems((prev) =>
                        withFileProgress(prev, fileIdx, progress, failedReason)
                    ),
                (sequenceId) => {
                    if (handleSequenceCompletionRef.current) {
                        handleSequenceCompletionRef.current(sequenceId);
                    }
                }
            );

            if (uploadResult.success) {
                setUploadState((prev) => ({ ...prev, uploadStatus: "completed" }));
            } else {
                // If retry failed, set status back to failed
                setUploadState((prev) => ({
                    ...prev,
                    uploadStatus: "failed",
                    errors: [
                        ...prev.errors,
                        {
                            step: "File Upload",
                            message: `${uploadResult.failedCount} file parts failed to upload after retry`,
                        },
                    ],
                }));
            }
        },
        [uploadFileParts, fileUploadItems, getFileParts, setFileParts, setFileUploadItems]
    );

    // Function to continue workflow after metadata step
    const continueAfterMetadata = useCallback(async () => {
        const assetId = uploadState.createdAssetId || assetDetail.assetId || "";

        // Step 2.5: Create Asset Links
        if (
            assetDetail.assetLinksFe &&
            (assetDetail.assetLinksFe.parents?.length ||
                assetDetail.assetLinksFe.child?.length ||
                assetDetail.assetLinksFe.related?.length)
        ) {
            setUploadState((prev) => ({ ...prev, assetLinksStatus: "in-progress" }));
            const linkResult = await createAssetLinks(assetId, assetDetail);
            if (linkResult.success) {
                setUploadState((prev) => ({ ...prev, assetLinksStatus: "completed" }));
            } else {
                setUploadState((prev) => ({
                    ...prev,
                    assetLinksStatus: "failed",
                    errors: [
                        ...prev.errors,
                        ...linkResult.errors.map((err) => ({
                            step: "Asset Links",
                            message: err,
                        })),
                    ],
                }));
                // Stop here - don't continue to file upload
                return;
            }
        }

        // Continue to file upload
        await continueToFileUpload();
    }, [uploadState.createdAssetId, assetDetail, createAssetLinks]);

    // Function to continue to file upload after asset links
    const continueToFileUpload = useCallback(async () => {
        const assetId = uploadState.createdAssetId || assetDetail.assetId || "";

        // Step 3: Initialize Upload Sequences
        let legacyItems = fileItems;
        if (fileItems.length > 0 && assetId) {
            legacyItems = await handOverFiles(assetId);
            if (legacyItems.length === 0) return;
        }
        if (legacyItems.length > 0 && assetId) {
            // Convert fileItems to FileInfo
            const fileInfos: FileInfo[] = legacyItems.map((item, index) => ({
                index: item.index,
                name: item.name,
                size: item.size,
                relativePath: item.relativePath,
                handle: item.handle,
                isPreviewFile: item.relativePath.includes(PREVIEW_FILE_PATTERN),
                isAssetPreview: item.index === 99999,
            }));

            // Create sequences and store in state
            const sequences = createUploadSequences(fileInfos);
            setUploadSequences(sequences);

            const isMulti = needsMultiSequenceUpload(fileInfos);
            setIsMultiSequence(isMulti);
            setTotalSequences(sequences.length);

            console.log(
                `Created ${sequences.length} upload sequences (multi-sequence: ${isMulti})`
            );

            // Initialize all sequences
            setUploadState((prev) => ({ ...prev, uploadInitStatus: "in-progress" }));
            const initResults = [];

            let initFailed = false;
            for (const sequence of sequences) {
                try {
                    const result = await initializeSequence(
                        sequence,
                        assetId,
                        assetDetail.databaseId || "",
                        fileUploadItems,
                        (retryCount, error, backoffMs) => {
                            const { message, isRateLimit } = formatRetryMessage(
                                `Sequence ${sequence.sequenceId} initialization`,
                                retryCount,
                                error,
                                backoffMs
                            );
                            setRetryMessage(message);
                            setIsRateLimitRetry(isRateLimit);
                        }
                    );
                    initResults.push(result);
                    setCompletedInitSequences((prev) => prev + 1);
                    setRetryMessage(null);
                } catch (error: any) {
                    // Console logging only: a % specifier in the interpolated value can at most
                    // garble this one log line; nothing is executed, stored or returned from it.
                    // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
                    console.error(`Failed to initialize sequence ${sequence.sequenceId}:`, error);
                    setRetryMessage(null);
                    setUploadState((prev) => ({
                        ...prev,
                        uploadInitStatus: "failed",
                        initRefused: !!error.refused,
                        initRefusedFiles: error.refusedFiles || [],
                        failedInitSequenceIds: prev.failedInitSequenceIds.includes(
                            sequence.sequenceId
                        )
                            ? prev.failedInitSequenceIds
                            : [...prev.failedInitSequenceIds, sequence.sequenceId],
                        errors: [
                            ...prev.errors,
                            {
                                step: "Upload Initialization",
                                message: error.message,
                            },
                        ],
                    }));
                    initFailed = true;
                    break;
                }
            }

            if (initFailed) {
                return;
            }

            setSequenceInitResults(initResults);
            setUploadState((prev) => ({ ...prev, uploadInitStatus: "completed" }));

            const allParts = createFilePartsFromSequences(sequences, initResults, fileUploadItems);
            setFileParts(allParts);
            setTotalParts(allParts.length);

            setFileUploadItems((prev) =>
                prev.map((item) =>
                    item.size === 0
                        ? { ...item, status: "Completed", progress: 100, loaded: item.total }
                        : item
                )
            );

            await new Promise((resolve) => setTimeout(resolve, 100));

            // As in the main upload: complete the sequences of zero-byte files from this run's
            // `sequences`; the `uploadSequences` this callback closed over is not this run's (#787).
            if (handleSequenceCompletionRef.current) {
                sequenceIdsWithoutParts(sequences, allParts).forEach((sequenceId) =>
                    handleSequenceCompletionRef.current!(sequenceId)
                );
            }

            if (allParts.length > 0) {
                console.log(`Starting upload of ${allParts.length} parts`);
                setUploadState((prev) => ({
                    ...prev,
                    uploadStatus: "in-progress",
                    completionStatus: "in-progress",
                }));

                const uploadResult = await uploadFileParts(
                    fileUploadItems,
                    allParts,
                    (completed, total) => {
                        const progress = Math.round((completed / total) * 100);
                        setUploadState((prev) => ({ ...prev, overallProgress: progress }));
                    },
                    (fileIndex, progress, failedReason) =>
                        setFileUploadItems((prev) =>
                            withFileProgress(prev, fileIndex, progress, failedReason)
                        ),
                    (sequenceId) => {
                        if (handleSequenceCompletionRef.current) {
                            handleSequenceCompletionRef.current(sequenceId);
                        }
                    }
                );

                if (uploadResult.success) {
                    setUploadState((prev) => ({ ...prev, uploadStatus: "completed" }));
                } else {
                    setUploadState((prev) => ({
                        ...prev,
                        uploadStatus: "failed",
                        errors: [
                            ...prev.errors,
                            {
                                step: "File Upload",
                                message: `${uploadResult.failedCount} file parts failed to upload`,
                            },
                        ],
                    }));
                }
            } else {
                // Every sequence was completed above.
                setUploadState((prev) => ({
                    ...prev,
                    uploadStatus: "completed",
                    completionStatus: "in-progress",
                }));
            }
        } else if (fileItems.length === 0) {
            const mockResponse: CompleteUploadResponse = {
                assetId,
                message: `${Synonyms.Asset} created successfully without files`,
                uploadId: "no-upload-required",
                fileResults: [],
                overallSuccess: true,
            };
            setUploadState((prev) => ({ ...prev, finalCompletionTriggered: true }));
            onUploadComplete(mockResponse);
        }
    }, [
        uploadState.createdAssetId,
        assetDetail,
        fileItems,
        fileUploadItems,
        initializeSequence,
        createFilePartsFromSequences,
        setFileParts,
        setTotalParts,
        uploadFileParts,
        onUploadComplete,
    ]);

    // Retry handler for metadata
    const handleRetryMetadata = useCallback(async () => {
        if (!uploadState.createdAssetId || !assetDetail.databaseId) return;

        setUploadState((prev) => ({
            ...prev,
            metadataStatus: "in-progress",
            errors: prev.errors.filter((e) => e.step !== "Metadata"),
        }));

        try {
            await addMetadata(assetDetail.databaseId, uploadState.createdAssetId, metadata);
            setUploadState((prev) => ({ ...prev, metadataStatus: "completed" }));
            // Continue to next step
            await continueAfterMetadata();
        } catch (error: any) {
            setUploadState((prev) => ({
                ...prev,
                metadataStatus: "failed",
                errors: [
                    ...prev.errors,
                    {
                        step: "Metadata",
                        message: error.message || "Failed to add metadata",
                    },
                ],
            }));
        }
    }, [
        uploadState.createdAssetId,
        assetDetail.databaseId,
        metadata,
        addMetadata,
        continueAfterMetadata,
    ]);

    // Skip handler for metadata
    const handleSkipMetadata = useCallback(async () => {
        setUploadState((prev) => ({
            ...prev,
            metadataStatus: "skipped",
            errors: prev.errors.filter((e) => e.step !== "Metadata"),
        }));
        // Continue to next step
        await continueAfterMetadata();
    }, [continueAfterMetadata]);

    // Retry handler for asset links
    const handleRetryAssetLinks = useCallback(async () => {
        if (!uploadState.createdAssetId) return;

        setUploadState((prev) => ({
            ...prev,
            assetLinksStatus: "in-progress",
            errors: prev.errors.filter((e) => e.step !== "Asset Links"),
        }));

        try {
            const linkResult = await createAssetLinks(uploadState.createdAssetId, assetDetail);
            if (linkResult.success) {
                setUploadState((prev) => ({ ...prev, assetLinksStatus: "completed" }));
                // Continue to file upload
                await continueToFileUpload();
            } else {
                setUploadState((prev) => ({
                    ...prev,
                    assetLinksStatus: "failed",
                    errors: [
                        ...prev.errors,
                        ...linkResult.errors.map((err) => ({
                            step: "Asset Links",
                            message: err,
                        })),
                    ],
                }));
            }
        } catch (error: any) {
            setUploadState((prev) => ({
                ...prev,
                assetLinksStatus: "failed",
                errors: [
                    ...prev.errors,
                    {
                        step: `${Synonyms.Asset} Links`,
                        message: error.message || `Failed to create ${Synonyms.asset} links`,
                    },
                ],
            }));
        }
    }, [uploadState.createdAssetId, assetDetail, createAssetLinks, continueToFileUpload]);

    // Skip handler for asset links
    const handleSkipAssetLinks = useCallback(async () => {
        setUploadState((prev) => ({
            ...prev,
            assetLinksStatus: "skipped",
            errors: prev.errors.filter((e) => e.step !== "Asset Links"),
        }));
        // Continue to file upload
        await continueToFileUpload();
    }, [continueToFileUpload]);

    // Skip failed parts handler
    const handleSkipFailed = useCallback(async () => {
        console.log("Skipping failed parts and completing upload");

        // First, identify all files that have any failed parts
        const filesWithFailedParts = new Set<number>();
        getFileParts().forEach((part) => {
            if (part.status === "failed") {
                filesWithFailedParts.add(part.fileIndex);
            }
        });

        console.log(`Files with failed parts: ${Array.from(filesWithFailedParts).join(", ")}`);

        // Mark ALL parts of files with failed parts as cancelled (not just the failed parts)
        setFileParts((prev) =>
            prev.map((part) =>
                filesWithFailedParts.has(part.fileIndex) ? { ...part, status: "cancelled" } : part
            )
        );

        // Add these files to cancelled files set
        filesWithFailedParts.forEach((index) => {
            setCancelledFiles((prev) => new Set(prev).add(index));
        });

        // Mark these files as cancelled in the UI
        setFileUploadItems((prev) =>
            prev.map((item) =>
                filesWithFailedParts.has(item.index)
                    ? { ...item, status: "Cancelled" as any }
                    : item
            )
        );

        // Clear file upload errors
        setUploadState((prev) => ({
            ...prev,
            uploadStatus: "completed",
            errors: prev.errors.filter((e) => e.step !== "File Upload"),
        }));

        // Wait a tick to ensure state is updated
        await new Promise((resolve) => setTimeout(resolve, 100));

        // Check which sequences can be completed
        // A sequence can be completed if all its parts are either completed or cancelled
        const sequencesToComplete = new Set<number>();

        const currentParts = getFileParts();
        uploadSequences.forEach((sequence) => {
            const sequenceParts = currentParts.filter((p) => p.sequenceId === sequence.sequenceId);

            if (sequenceParts.length === 0) {
                console.log(`Sequence ${sequence.sequenceId} has no parts, skipping`);
                return;
            }

            const allPartsHandled = sequenceParts.every(
                (p) => p.status === "completed" || p.status === "cancelled"
            );

            // Check if this sequence has already been completed
            const alreadyCompleted =
                sequenceCompleteStatuses.get(sequence.sequenceId) === "completed";

            console.log(
                `Sequence ${sequence.sequenceId}: allPartsHandled=${allPartsHandled}, alreadyCompleted=${alreadyCompleted}`
            );

            if (allPartsHandled && !alreadyCompleted) {
                sequencesToComplete.add(sequence.sequenceId);
            }
        });

        // Trigger completion for sequences that are ready
        console.log(
            `Triggering completion for ${sequencesToComplete.size} sequences: ${Array.from(
                sequencesToComplete
            ).join(", ")}`
        );
        sequencesToComplete.forEach((sequenceId) => {
            if (handleSequenceCompletionRef.current) {
                handleSequenceCompletionRef.current(sequenceId);
            }
        });
    }, [
        getFileParts,
        setFileParts,
        setFileUploadItems,
        setCancelledFiles,
        fileUploadItems,
        uploadSequences,
        sequenceCompleteStatuses,
    ]);

    // Retry handler for failed upload initialization
    const handleRetryInit = useCallback(() => {
        // Reset init-related state and re-run the initialize + upload pipeline
        setUploadState((prev) => ({
            ...prev,
            uploadInitStatus: "in-progress",
            failedInitSequenceIds: [],
            initRefused: false,
            initRefusedFiles: [],
            errors: prev.errors.filter((e) => e.step !== "Upload Initialization"),
        }));
        setCompletedInitSequences(0);
        setUploadSequences([]);
        setSequenceInitResults([]);
        // continueToFileUpload rebuilds sequences from fileItems, re-initializes,
        // and re-drives the upload. It's safe to call because init had failed, so
        // nothing downstream has meaningful state yet.
        continueToFileUpload();
    }, [continueToFileUpload]);

    // Skip handler for failed upload initialization - marks all files as Failed and finalizes
    const handleSkipInit = useCallback(() => {
        console.log("Skipping failed upload initialization");

        // Mark every file that hasn't already completed as Failed
        setFileUploadItems((prev) =>
            prev.map((item) =>
                item.status === "Completed"
                    ? item
                    : {
                          ...item,
                          status: "Failed",
                          error: item.error || "Upload initialization failed",
                      }
            )
        );

        // Clear init failure state and mark the whole upload chain as skipped/failed
        setUploadState((prev) => ({
            ...prev,
            uploadInitStatus: "skipped",
            uploadStatus: "skipped",
            completionStatus: "skipped",
            failedInitSequenceIds: [],
            finalCompletionTriggered: true,
        }));

        // Finalize with overallSuccess=false so AssetUploadWorkflow shows the failure summary
        const failedFileResults = fileItems.map((item) => ({
            relativeKey: item.relativePath,
            uploadIdS3: "",
            success: false,
            error: "Upload initialization failed",
        }));

        onUploadComplete({
            assetId: uploadState.createdAssetId || assetDetail.assetId || "",
            message: "Upload initialization failed; file uploads were skipped.",
            uploadId: "no-upload-required",
            fileResults: failedFileResults,
            overallSuccess: false,
            // No file is uploaded until every sequence has initialized, so none was stored.
            noFilesStored: fileItems.length > 0,
        });
    }, [fileItems, uploadState.createdAssetId, assetDetail.assetId, onUploadComplete]);

    // Retry handler for failed sequence completions
    const handleRetryCompletion = useCallback(() => {
        const idsToRetry = uploadState.failedCompletionSequenceIds;
        if (idsToRetry.length === 0) return;

        // Reset failure state and re-trigger completion for each failed sequence
        setUploadState((prev) => ({
            ...prev,
            completionStatus: "in-progress",
            failedCompletionSequenceIds: [],
            errors: prev.errors.filter(
                (e) => !idsToRetry.some((id) => e.step === `Sequence ${id} Completion`)
            ),
        }));

        idsToRetry.forEach((sequenceId) => {
            if (handleSequenceCompletionRef.current) {
                handleSequenceCompletionRef.current(sequenceId);
            }
        });
    }, [uploadState.failedCompletionSequenceIds]);

    // Skip handler for failed sequence completions - marks files as Failed and finalizes
    const handleSkipCompletion = useCallback(() => {
        const idsToSkip = uploadState.failedCompletionSequenceIds;
        if (idsToSkip.length === 0) return;

        console.log(`Skipping failed completions for sequences: ${idsToSkip.join(", ")}`);

        // Mark every file in the skipped sequences as Failed in the UI
        const fileIndicesToFail = new Set<number>();
        uploadSequences
            .filter((s) => idsToSkip.includes(s.sequenceId))
            .forEach((s) => {
                s.files.forEach((f: any) => fileIndicesToFail.add(f.index));
            });

        setFileUploadItems((prev) =>
            prev.map((item) =>
                fileIndicesToFail.has(item.index)
                    ? {
                          ...item,
                          status: "Failed",
                          error: item.error || "Upload completion failed",
                      }
                    : item
            )
        );

        // Advance the finalization gate by counting each skipped sequence
        setSkippedCompleteSequences((prev) => prev + idsToSkip.length);

        // Clear failed state so UI no longer shows Retry/Skip buttons
        setUploadState((prev) => ({
            ...prev,
            completionStatus: "in-progress",
            failedCompletionSequenceIds: [],
        }));
    }, [uploadState.failedCompletionSequenceIds, uploadSequences]);

    // Count failed files
    const failedFilesCount = fileUploadItems.filter((item) => item.status === "Failed").length;
    // A part re-upload is offered once the part upload has finished. A file is Failed as soon as
    // one of its parts fails every automatic retry, while other parts may still be uploading; a
    // re-upload started then would run a second queue over the parts not yet sent.
    const partUploadSettled = uploadState.uploadStatus !== "in-progress";

    return (
        <Container header={<Header variant="h2">Upload Progress</Header>}>
            <SpaceBetween direction="vertical" size="l">
                {uploadState.errors.length > 0 && (
                    <Alert type="error" header="Upload Errors">
                        <ul>
                            {uploadState.errors.map((error, index) => (
                                <li key={index}>
                                    <strong>{error.step}:</strong> {error.message}
                                </li>
                            ))}
                        </ul>
                    </Alert>
                )}

                {cancelledFiles.size > 0 && uploadState.completionStatus === "completed" && (
                    <Alert type="warning" header="Files Cancelled">
                        {cancelledFiles.size} file(s) were cancelled during upload. The remaining{" "}
                        {fileItems.length - cancelledFiles.size} file(s) uploaded successfully.
                    </Alert>
                )}

                {((uploadState.largeFileAsynchronousHandling && !asyncFilesLanded) ||
                    uploadState.hasUnverifiedCompletions) && (
                    <Alert type="warning" header="Extended Processing Time">
                        The service returned some responses indicating longer processing times. Your
                        files may not be immediately available yet and may take a few minutes to
                        process. Please check the asset's file manager shortly to verify your files.
                    </Alert>
                )}

                {asyncUploadIds.length > 0 &&
                    (uploadState.createdAssetId || assetDetail.assetId) && (
                        <AsyncUploadOutcome
                            uploadIds={asyncUploadIds}
                            assetId={(uploadState.createdAssetId || assetDetail.assetId) as string}
                            databaseId={assetDetail.databaseId || ""}
                            onAllLanded={() => setAsyncFilesLanded(true)}
                        />
                    )}

                {isMultiSequence && totalSequences > 1 && (
                    <Alert type="info" header="Multi-Sequence Upload">
                        Your files are being uploaded in {totalSequences} separate batches. This is
                        handled automatically.
                    </Alert>
                )}

                {retryMessage && (
                    <Alert
                        type={isRateLimitRetry ? "info" : "warning"}
                        header={isRateLimitRetry ? "Upload Pacing" : "Retrying Operation"}
                    >
                        {retryMessage}
                    </Alert>
                )}

                <SpaceBetween direction="vertical" size="m">
                    {!isExistingAsset && (
                        <Box>
                            <SpaceBetween direction="vertical" size="xs">
                                <Box variant="awsui-key-label">{Synonyms.Asset} Creation</Box>
                                <SpaceBetween direction="horizontal" size="xs">
                                    <StatusIndicator
                                        type={getStatusIndicatorType(
                                            uploadState.assetCreationStatus
                                        )}
                                    >
                                        {getStatusText(uploadState.assetCreationStatus)}
                                    </StatusIndicator>
                                    {uploadState.assetCreationStatus === "completed" &&
                                        uploadState.createdAssetId && (
                                            <Link
                                                href={`#/databases/${
                                                    assetDetail.databaseId
                                                }/assets/${encodeURIComponent(
                                                    uploadState.createdAssetId
                                                )}`}
                                            >
                                                {uploadState.createdAssetId}
                                            </Link>
                                        )}
                                </SpaceBetween>
                            </SpaceBetween>
                        </Box>
                    )}

                    {uploadState.metadataStatus !== "skipped" && (
                        <Box>
                            <SpaceBetween direction="vertical" size="xs">
                                <Box variant="awsui-key-label">Metadata</Box>
                                <SpaceBetween direction="horizontal" size="xs">
                                    <StatusIndicator
                                        type={getStatusIndicatorType(uploadState.metadataStatus)}
                                    >
                                        {getStatusText(uploadState.metadataStatus)}
                                    </StatusIndicator>
                                    {uploadState.metadataStatus === "failed" && (
                                        <>
                                            <Button onClick={handleRetryMetadata}>Retry</Button>
                                            <Button onClick={handleSkipMetadata}>
                                                Skip and Continue
                                            </Button>
                                        </>
                                    )}
                                </SpaceBetween>
                            </SpaceBetween>
                        </Box>
                    )}

                    {uploadState.assetLinksStatus !== "skipped" && (
                        <Box>
                            <SpaceBetween direction="vertical" size="xs">
                                <Box variant="awsui-key-label">{`${Synonyms.Asset} Links Creation`}</Box>
                                <SpaceBetween direction="horizontal" size="xs">
                                    <StatusIndicator
                                        type={getStatusIndicatorType(uploadState.assetLinksStatus)}
                                    >
                                        {getStatusText(uploadState.assetLinksStatus)}
                                    </StatusIndicator>
                                    {uploadState.assetLinksStatus === "failed" && (
                                        <>
                                            <Button onClick={handleRetryAssetLinks}>Retry</Button>
                                            <Button onClick={handleSkipAssetLinks}>
                                                Skip and Continue
                                            </Button>
                                        </>
                                    )}
                                </SpaceBetween>
                            </SpaceBetween>
                        </Box>
                    )}

                    {queuedOnly || queueExpected ? (
                        <QueuedTransferStep
                            transferId={queuedOnly?.id ?? ""}
                            fileCount={queuedOnly?.fileCount ?? fileItems.length}
                            handingOver={!queuedOnly}
                        />
                    ) : (
                        <>
                            <Box>
                                <SpaceBetween direction="vertical" size="xs">
                                    <Box variant="awsui-key-label">Upload Initialization</Box>
                                    <SpaceBetween direction="horizontal" size="xs">
                                        <StatusIndicator
                                            type={getStatusIndicatorType(
                                                uploadState.uploadInitStatus
                                            )}
                                        >
                                            {getStatusText(uploadState.uploadInitStatus)}
                                            {isMultiSequence &&
                                                uploadState.uploadInitStatus === "in-progress" &&
                                                ` (${completedInitSequences}/${totalSequences} sequences)`}
                                        </StatusIndicator>
                                        {uploadState.uploadInitStatus === "failed" && (
                                            <>
                                                {!uploadState.initRefused && (
                                                    <Button
                                                        onClick={handleRetryInit}
                                                        variant="primary"
                                                    >
                                                        Retry Initialization
                                                    </Button>
                                                )}
                                                <Button onClick={handleSkipInit}>
                                                    Skip and Continue
                                                </Button>
                                            </>
                                        )}
                                    </SpaceBetween>
                                    {uploadState.uploadInitStatus === "failed" &&
                                        uploadState.initRefused && (
                                            <Box data-testid="upload-init-refused">
                                                <Box variant="p">
                                                    The upload was refused, so retrying it would
                                                    fail the same way. Remove or rename the files
                                                    the error names, then start the upload again, or
                                                    skip and continue.
                                                </Box>
                                                {uploadState.initRefusedFiles.length > 0 && (
                                                    <ul
                                                        aria-label="Refused files"
                                                        style={{ overflowWrap: "anywhere" }}
                                                    >
                                                        {uploadState.initRefusedFiles.map(
                                                            (name, index) => (
                                                                <li key={index}>{name}</li>
                                                            )
                                                        )}
                                                    </ul>
                                                )}
                                            </Box>
                                        )}
                                </SpaceBetween>
                            </Box>

                            <Box>
                                <SpaceBetween direction="vertical" size="xs">
                                    <Box variant="awsui-key-label">File Upload</Box>
                                    <ProgressBar
                                        value={uploadState.overallProgress}
                                        status={getProgressBarStatus(uploadState.uploadStatus)}
                                        label="Overall Upload Progress"
                                        additionalInfo={`${completedParts}/${totalParts} parts completed`}
                                    />
                                </SpaceBetween>
                            </Box>

                            <Box>
                                <SpaceBetween direction="vertical" size="xs">
                                    <Box variant="awsui-key-label">Upload Completion</Box>
                                    <SpaceBetween direction="horizontal" size="xs">
                                        <StatusIndicator
                                            type={getStatusIndicatorType(
                                                uploadState.completionStatus
                                            )}
                                        >
                                            {getStatusText(uploadState.completionStatus)}
                                            {isMultiSequence &&
                                                uploadState.completionStatus === "in-progress" &&
                                                ` (${completedCompleteSequences}/${totalSequences} sequences)`}
                                        </StatusIndicator>
                                        {uploadState.completionStatus === "failed" && (
                                            <>
                                                <Button
                                                    onClick={handleRetryCompletion}
                                                    variant="primary"
                                                >
                                                    Retry Failed Completion
                                                </Button>
                                                <Button onClick={handleSkipCompletion}>
                                                    Skip and Continue
                                                </Button>
                                            </>
                                        )}
                                    </SpaceBetween>
                                </SpaceBetween>
                            </Box>
                        </>
                    )}
                </SpaceBetween>

                {uploadState.assetCreationStatus === "failed" && onCancel && (
                    <SpaceBetween direction="horizontal" size="xs">
                        <Button onClick={onCancel} variant="primary">
                            Back to Review
                        </Button>
                    </SpaceBetween>
                )}

                {uploadState.uploadStatus === "failed" && (
                    <SpaceBetween direction="horizontal" size="xs">
                        <Button onClick={handleRetry} variant="primary">
                            Retry Failed Uploads
                        </Button>
                        <Button onClick={handleSkipFailed} variant="normal">
                            Skip Failed Parts
                        </Button>
                        {onCancel && <Button onClick={onCancel}>Back to Review</Button>}
                    </SpaceBetween>
                )}

                {!queuedOnly && !queueExpected && (
                    <FileUploadTable
                        allItems={fileUploadItems}
                        resume={false}
                        showCount={true}
                        // Offer a re-upload only when there is a failed part to send: a file the
                        // server refused at completion is Failed with every part uploaded.
                        onRetry={
                            failedFilesCount > 0 && partUploadSettled && hasFailedParts(fileParts)
                                ? handleRetry
                                : undefined
                        }
                        onRetryItem={handleRetryFile}
                        canRetryItem={(fileIndex) =>
                            partUploadSettled && hasFailedParts(fileParts, fileIndex)
                        }
                        onCancelItem={handleCancelFile}
                        cancelConfirmFileIndex={cancelConfirmFileIndex}
                        onConfirmCancel={confirmCancelFile}
                        onDismissCancel={() => setCancelConfirmFileIndex(null)}
                    />
                )}
            </SpaceBetween>
        </Container>
    );
}

// Helper functions

/**
 * The file rows after a part of one file finished: the file's progress is the share of its parts
 * uploaded, and while one of its parts has failed every automatic retry (`failedReason` is that
 * part's error) the file is Failed, so its row says why and offers the retry. This is the one place
 * a row's status is taken from its parts.
 */
function withFileProgress(
    items: FileUploadTableItem[],
    fileIndex: number,
    progress: number,
    failedReason?: string
): FileUploadTableItem[] {
    return items.map((item) =>
        item.index === fileIndex
            ? {
                  ...item,
                  progress,
                  loaded: Math.round((progress * item.total) / 100),
                  status:
                      failedReason !== undefined
                          ? "Failed"
                          : progress === 100
                          ? "Completed"
                          : progress > 0
                          ? "In Progress"
                          : "Queued",
                  error: failedReason,
              }
            : item
    );
}

/**
 * Whether a part re-upload has anything to send: some part, of the given file or of any file, is
 * "failed". The re-upload handlers re-queue only failed parts, so without one they do nothing.
 */
function hasFailedParts(
    parts: { fileIndex: number; status: string }[],
    fileIndex?: number
): boolean {
    return parts.some(
        (part) =>
            part.status === "failed" && (fileIndex === undefined || part.fileIndex === fileIndex)
    );
}

function getStatusIndicatorType(
    status: string
): "pending" | "loading" | "success" | "error" | "info" | "warning" | "stopped" {
    switch (status) {
        case "pending":
            return "pending";
        case "in-progress":
            return "loading";
        case "completed":
            return "success";
        case "partial":
            return "warning";
        case "failed":
        case "nothing-stored":
            return "error";
        default:
            return "info";
    }
}

function getStatusText(status: string): string {
    switch (status) {
        case "pending":
            return "Pending";
        case "in-progress":
            return "In Progress";
        case "completed":
            return "Completed";
        case "partial":
            return "Completed with Errors";
        case "nothing-stored":
            return "Upload failed";
        case "failed":
            return "Failed";
        case "skipped":
            return "Skipped";
        default:
            return "Unknown";
    }
}

function getProgressBarStatus(status: string): "in-progress" | "success" | "error" {
    switch (status) {
        case "in-progress":
            return "in-progress";
        case "completed":
            return "success";
        case "failed":
            return "error";
        default:
            return "in-progress";
    }
}
