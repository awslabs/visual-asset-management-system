/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useState } from "react";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import Container from "@cloudscape-design/components/container";
import Header from "@cloudscape-design/components/header";
import SpaceBetween from "@cloudscape-design/components/space-between";
import { AssetDetail } from "./AssetUpload";
import { Metadata } from "../../components/single/Metadata";
import { FileUploadTableItem } from "./FileUploadTable";
import UploadManager from "./UploadManager";
import { CompleteUploadResponse } from "../../services/AssetUploadService";
import type { UploadOutcome } from "./uploadOutcome";
import { useNavigate } from "react-router";
import Synonyms from "../../synonyms";

interface AssetUploadWorkflowProps {
    assetDetail: AssetDetail;
    metadata: Metadata;
    fileItems: FileUploadTableItem[];
    onComplete: (response: CompleteUploadResponse) => void;
    onCancel: () => void;
    isExistingAsset?: boolean;
    keyPrefix?: string;
}

export default function AssetUploadWorkflow({
    assetDetail,
    metadata,
    fileItems,
    onComplete,
    onCancel,
    isExistingAsset = false,
    keyPrefix,
}: AssetUploadWorkflowProps) {
    const [uploadComplete, setUploadComplete] = useState(false);
    const [uploadError, setUploadError] = useState<Error | null>(null);
    const [uploadResponse, setUploadResponse] = useState<UploadOutcome | null>(null);
    const navigate = useNavigate();

    // Add Asset Preview file to fileItems if it exists
    // It will be marked with a special index (99999) to identify it as an asset preview
    const allFileItems = React.useMemo(() => {
        const items = [...fileItems];

        // Add the Asset Overall Preview file if it exists
        if (assetDetail.Preview) {
            const previewItem: FileUploadTableItem = {
                handle: { getFile: () => Promise.resolve(assetDetail.Preview as File) },
                index: 99999, // Special index to identify as asset preview
                name: assetDetail.Preview.name,
                size: assetDetail.Preview.size,
                relativePath: assetDetail.Preview.name, // Just filename, no path
                progress: 0,
                status: "Queued",
                loaded: 0,
                total: assetDetail.Preview.size,
            };
            items.push(previewItem);
        }

        return items;
    }, [fileItems, assetDetail.Preview]);

    // Handle upload completion
    const handleUploadComplete = (response: UploadOutcome) => {
        // Only mark as complete if there are no preview errors in the message
        if (!response.message?.includes("Preview file upload failed")) {
            setUploadComplete(true);
            setUploadResponse(response);
            onComplete(response);
        } else {
            // Still store the response but don't show the completion message yett
            setUploadResponse(response);
            onComplete(response);
        }
    };

    // Handle upload error
    const handleUploadError = (error: Error) => {
        setUploadError(error);
    };

    // Name the asset the way the rest of the app does. The upload response carries only the
    // internal assetId; both upload pages resolve a display name before this step runs, and
    // fall back to the id themselves when the asset's name is not known.
    const assetLabel = assetDetail.assetName || uploadResponse?.assetId;

    // Handle view asset button click
    const handleViewAsset = () => {
        if (uploadResponse) {
            navigate(
                `/databases/${assetDetail.databaseId}/assets/${encodeURIComponent(
                    uploadResponse.assetId
                )}`
            );
        }
    };

    return (
        <Container header={<Header variant="h2">Asset Upload</Header>}>
            <SpaceBetween direction="vertical" size="l">
                {uploadError && (
                    <Alert
                        type="error"
                        header="Upload Failed"
                        dismissible
                        onDismiss={() => setUploadError(null)}
                    >
                        {uploadError.message ||
                            `The ${Synonyms.asset} upload could not be completed.`}
                    </Alert>
                )}

                <UploadManager
                    assetDetail={assetDetail}
                    metadata={metadata}
                    fileItems={allFileItems}
                    onUploadComplete={handleUploadComplete}
                    onError={handleUploadError}
                    isExistingAsset={isExistingAsset}
                    onCancel={onCancel}
                    keyPrefix={keyPrefix}
                />

                {uploadComplete && (
                    <Box>
                        <SpaceBetween direction="vertical" size="m">
                            {uploadResponse?.queuedTransfer ? (
                                <Alert type="info" header="Upload continues in the transfer queue">
                                    {uploadResponse.queuedTransfer.fileCount === 1
                                        ? "1 file is"
                                        : `${uploadResponse.queuedTransfer.fileCount} files are`}{" "}
                                    being sent to {Synonyms.asset} {assetLabel}. You can leave this
                                    page. Follow progress, pause or cancel from Transfers in the top
                                    bar, and keep this browser tab open until it finishes.
                                </Alert>
                            ) : isExistingAsset ? (
                                // Message for existing assets
                                uploadResponse?.message?.includes("Preview file upload failed") ? (
                                    <Alert type="warning" header="Upload Completed with Warnings">
                                        Files have been added to {Synonyms.asset} {assetLabel}, but
                                        there were issues with the preview file upload.
                                    </Alert>
                                ) : uploadResponse?.noFilesStored ? (
                                    <Alert type="error" header="Upload failed">
                                        No files were added to {Synonyms.asset} {assetLabel}. See
                                        the error details below.
                                    </Alert>
                                ) : uploadResponse?.overallSuccess === false ? (
                                    <Alert
                                        type="warning"
                                        header="Upload Completed with Some Failures"
                                    >
                                        Some files have been added to {Synonyms.asset} {assetLabel},
                                        but there were issues with some file uploads. See the error
                                        details below.
                                    </Alert>
                                ) : (
                                    <Alert type="success" header="Upload Complete">
                                        Files have been successfully added to {Synonyms.asset}{" "}
                                        {assetLabel}.
                                    </Alert>
                                )
                            ) : // Message for new assets
                            uploadResponse?.message?.includes("Preview file upload failed") ? (
                                <Alert type="warning" header="Upload Completed with Warnings">
                                    {Synonyms.Asset} {assetLabel} has been created and its files
                                    have been uploaded, but there were issues with the preview file
                                    upload.
                                </Alert>
                            ) : uploadResponse?.noFilesStored ? (
                                <Alert type="error" header="Upload failed">
                                    {Synonyms.Asset} {assetLabel} was created, but none of its files
                                    were stored. See the error details below.
                                </Alert>
                            ) : uploadResponse?.overallSuccess === false ? (
                                <Alert type="warning" header="Upload Completed with Some Failures">
                                    {Synonyms.Asset} {assetLabel} has been created, but there were
                                    issues with some file uploads. See the error details below.
                                </Alert>
                            ) : (
                                <Alert type="success" header="Upload Complete">
                                    {Synonyms.Asset} {assetLabel} has been successfully created and
                                    all its files have been uploaded.
                                </Alert>
                            )}

                            {/* Display failed file details if there are any */}
                            {uploadResponse?.overallSuccess === false &&
                                uploadResponse?.fileResults && (
                                    <Alert type="error" header="Failed File Details">
                                        <ul>
                                            {uploadResponse.fileResults
                                                .filter((file) => !file.success)
                                                .map((file, index) => (
                                                    <li key={index}>
                                                        <strong>{file.relativeKey}:</strong>{" "}
                                                        {file.error || "Unknown error"}
                                                    </li>
                                                ))}
                                        </ul>
                                    </Alert>
                                )}

                            <SpaceBetween direction="horizontal" size="xs">
                                <Button onClick={handleViewAsset} variant="primary">
                                    View Asset
                                </Button>
                                <Button onClick={onCancel}>
                                    {isExistingAsset ? "Return to Asset Files" : "Return to Assets"}
                                </Button>
                            </SpaceBetween>
                        </SpaceBetween>
                    </Box>
                )}
            </SpaceBetween>
        </Container>
    );
}
