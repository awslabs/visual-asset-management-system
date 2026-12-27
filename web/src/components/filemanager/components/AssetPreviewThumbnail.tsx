/*
 * Copyright 2022 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useEffect, useState } from "react";
import { Box, Button, SpaceBetween, Spinner } from "@cloudscape-design/components";
import { downloadAsset } from "../../../services/APIService";
import { downloadRefusalReason } from "../../../visualizerPlugin/core/streamFailure";
import "./AssetPreviewThumbnail.css";
import Synonyms from "../../../synonyms";

interface AssetPreviewThumbnailProps {
    assetId: string;
    databaseId: string;
    previewKey?: string;
    onOpenFullPreview: (previewUrl: string) => void;
    onDeletePreview?: () => void;
}

/**
 * Component that displays a thumbnail preview of an asset
 * Used in the EnhancedFileManager when the top-level Asset Node is selected
 */
export const AssetPreviewThumbnail: React.FC<AssetPreviewThumbnailProps> = ({
    assetId,
    databaseId,
    previewKey,
    onOpenFullPreview,
    onDeletePreview,
}) => {
    const [url, setUrl] = useState<string | null>(null);
    const [loading, setLoading] = useState<boolean>(true);
    const [error, setError] = useState<boolean>(false);
    // The API's own reason when it refused the file (D166), shown in place of the fixed text.
    const [refusal, setRefusal] = useState<string | null>(null);

    useEffect(() => {
        // Reset states when props change
        setUrl(null);
        setLoading(true);
        setError(false);
        setRefusal(null);

        // Don't attempt to load if no preview key is provided
        if (!previewKey) {
            console.log("No preview key provided to AssetPreviewThumbnail");
            setLoading(false);
            setError(true);
            return;
        }

        console.log("Loading preview with key:", previewKey);
        const loadPreviewImage = async () => {
            try {
                const response = await downloadAsset({
                    downloadContext: "preview",
                    databaseId,
                    assetId,
                    versionId: "",
                    downloadType: "assetPreview",
                });

                if (response !== false && Array.isArray(response)) {
                    if (response[0] === false) {
                        console.error("Error downloading preview:", response[1]);
                        setError(true);
                        setRefusal(downloadRefusalReason(response));
                    } else {
                        setUrl(response[1]);
                    }
                } else {
                    setError(true);
                }
            } catch (err) {
                console.error("Error loading preview:", err);
                setError(true);
            } finally {
                setLoading(false);
            }
        };

        loadPreviewImage();
    }, [assetId, databaseId, previewKey]);

    // Handle image load error
    const handleImageError = () => {
        setError(true);
    };

    // If no preview key is provided
    if (!previewKey) {
        console.log("No preview key available for rendering");
        return (
            <Box padding="s" textAlign="center">
                <div>{`No preview available for this ${Synonyms.asset}`}</div>
            </Box>
        );
    }

    return (
        <Box padding="s">
            <div className="asset-preview-thumbnail-container">
                {loading && (
                    <div className="asset-preview-loading">
                        <Spinner size="normal" />
                        <div>Loading preview...</div>
                    </div>
                )}

                {!loading && error && (
                    <div className="asset-preview-error">
                        <div>{refusal ?? "Preview not available"}</div>
                    </div>
                )}

                {!loading && !error && url && (
                    <>
                        <div className="asset-preview-thumbnail">
                            <img
                                src={url}
                                alt={`${Synonyms.Asset} preview`}
                                onError={handleImageError}
                                onClick={() => onOpenFullPreview(url)}
                                style={{
                                    maxWidth: "100%",
                                    maxHeight: "150px",
                                    cursor: "pointer",
                                }}
                            />
                        </div>
                        <div
                            className="asset-preview-actions"
                            style={{
                                display: "flex",
                                flexDirection: "column",
                                alignItems: "center",
                                gap: "0px",
                                marginTop: "0px",
                            }}
                        >
                            <Button
                                iconName="external"
                                variant="link"
                                onClick={() => onOpenFullPreview(url)}
                            >
                                View full preview
                            </Button>
                            {onDeletePreview && (
                                <Button iconName="remove" variant="link" onClick={onDeletePreview}>
                                    Delete preview file
                                </Button>
                            )}
                        </div>
                    </>
                )}
            </div>
        </Box>
    );
};

export default AssetPreviewThumbnail;
