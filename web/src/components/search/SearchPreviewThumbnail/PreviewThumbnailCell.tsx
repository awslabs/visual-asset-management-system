/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useEffect, useState } from "react";
import Box from "@cloudscape-design/components/box";
import Spinner from "@cloudscape-design/components/spinner";
import { downloadAsset, fetchAsset } from "../../../services/APIService";
import { downloadRefusalReason } from "../../../visualizerPlugin/core/streamFailure";
import cacheManager from "./SearchCacheManager";
import "./PreviewThumbnailCell.css";

interface PreviewThumbnailCellProps {
    assetId: string;
    databaseId: string;
    onOpenFullPreview: (previewUrl: string, assetName: string, previewKey: string) => void;
    assetName: string;
    /** If present in the search index record, skip the fetchAsset API call */
    previewFileKey?: string;
}

/**
 * Component that displays a thumbnail preview of an asset in the search results
 */
const PreviewThumbnailCellInner: React.FC<PreviewThumbnailCellProps> = ({
    assetId,
    databaseId,
    onOpenFullPreview,
    assetName,
    previewFileKey,
}) => {
    const [url, setUrl] = useState<string | null>(null);
    const [loading, setLoading] = useState<boolean>(true);
    const [error, setError] = useState<boolean>(false);
    // The API's own reason when it refused the file (D166), shown in place of the fixed text.
    const [refusal, setRefusal] = useState<string | null>(null);
    const [assetPreviewKey, setAssetPreviewKey] = useState<string | null>(null);

    useEffect(() => {
        const loadPreviewImage = async () => {
            try {
                // Create cache key for asset details
                const assetCacheKey = `asset:${databaseId}:${assetId}`;

                // Check asset cache first BEFORE resetting state
                let cachedAsset = cacheManager.getAsset(assetCacheKey);

                // Invalidate a stale cache entry when the fresh search record reports a
                // different preview key than the one that produced the cached entry. This
                // covers a preview being added, changed, or removed on another page: the
                // cached "no preview"/old-key entry is dropped (along with its stale preview
                // image) so the new value re-resolves without a hard page refresh.
                if (
                    cachedAsset &&
                    previewFileKey !== undefined &&
                    cachedAsset.sourcePreviewFileKey !== undefined &&
                    cachedAsset.sourcePreviewFileKey !== previewFileKey
                ) {
                    console.log(`[Cache STALE] Asset ${assetId} preview key changed; invalidating`);
                    if (cachedAsset.previewKey) {
                        cacheManager.deletePreview(
                            `preview:asset:${databaseId}:${assetId}:${cachedAsset.previewKey}`
                        );
                    }
                    cacheManager.deleteAsset(assetCacheKey);
                    cachedAsset = null;
                }

                let assetPreviewKey: string;
                let downloadType: "assetPreview" | "assetFile";

                if (cachedAsset) {
                    // Use cached asset details
                    console.log(`[Cache HIT] Asset details for ${assetId}`);
                    assetPreviewKey = cachedAsset.previewKey;
                    downloadType = cachedAsset.downloadType;

                    // Check if cached asset has no preview
                    if (!assetPreviewKey || assetPreviewKey === "") {
                        console.log(`[Cache HIT] Asset ${assetId} has no preview (cached)`);
                        setUrl(null);
                        setError(true);
                        setLoading(false);
                        return;
                    }

                    // Check preview cache. Namespace by record type ("asset") so an asset
                    // preview never collides with a file preview that shares the same
                    // databaseId:assetId (files live under their parent asset's id).
                    const previewCacheKey = `preview:asset:${databaseId}:${assetId}:${assetPreviewKey}`;
                    const cachedPreview = cacheManager.getPreview(previewCacheKey);

                    if (cachedPreview) {
                        // Use cached preview image - set state directly without loading
                        console.log(`[Cache HIT] Preview image for ${assetId}`);
                        setUrl(cachedPreview.dataUrl);
                        setAssetPreviewKey(assetPreviewKey);
                        setLoading(false);
                        setError(false);
                        setRefusal(null);
                        return;
                    }

                    // Preview not cached, but we have asset details
                    setAssetPreviewKey(assetPreviewKey);
                } else if (previewFileKey !== undefined) {
                    // previewFileKey from search index record — skip the fetchAsset API call
                    if (!previewFileKey) {
                        // Empty string means no preview
                        cacheManager.setAsset(assetCacheKey, {
                            previewKey: "",
                            downloadType: "assetPreview",
                            sourcePreviewFileKey: previewFileKey,
                        });
                        setError(true);
                        setLoading(false);
                        return;
                    }
                    assetPreviewKey = previewFileKey;
                    downloadType = "assetPreview";

                    cacheManager.setAsset(assetCacheKey, {
                        previewKey: assetPreviewKey,
                        downloadType: downloadType,
                        sourcePreviewFileKey: previewFileKey,
                    });
                    setAssetPreviewKey(assetPreviewKey);
                } else {
                    // No previewFileKey on the index record (older document) — fall back to API call
                    // Reset states when we need to fetch
                    setUrl(null);
                    setLoading(true);
                    setError(false);
                    setRefusal(null);
                    // Cache miss - fetch asset details from API
                    //console.log(`[Cache MISS] Asset details for ${assetId}`);
                    const assetDetails = await fetchAsset({
                        databaseId,
                        assetId,
                        showArchived: false,
                    });

                    if (!assetDetails || typeof assetDetails === "string") {
                        console.error("Error fetching asset details:", assetDetails);
                        setError(true);
                        setLoading(false);
                        return;
                    }

                    // Get the preview key from the asset details
                    assetPreviewKey =
                        assetDetails.previewLocation?.Key ||
                        assetDetails.previewLocation?.key ||
                        assetDetails.previewFile;

                    if (!assetPreviewKey) {
                        // Cache that this asset has no preview to avoid repeated API calls
                        cacheManager.setAsset(assetCacheKey, {
                            previewKey: "",
                            downloadType: "assetPreview",
                        });

                        setError(true);
                        setLoading(false);
                        return;
                    }

                    // Determine download type
                    downloadType =
                        assetDetails.previewFile === assetPreviewKey ? "assetFile" : "assetPreview";

                    // Cache the asset details
                    cacheManager.setAsset(assetCacheKey, {
                        previewKey: assetPreviewKey,
                        downloadType: downloadType,
                    });

                    setAssetPreviewKey(assetPreviewKey);
                }

                //console.log(`Loading preview for asset ${assetId} with key: ${assetPreviewKey}`);

                // Check preview cache before downloading. Namespace by record type
                // ("asset") so an asset preview never collides with a file preview that
                // shares the same databaseId:assetId.
                const previewCacheKey = `preview:asset:${databaseId}:${assetId}:${assetPreviewKey}`;
                const cachedPreview = cacheManager.getPreview(previewCacheKey);

                if (cachedPreview) {
                    // Use cached preview image
                    console.log(`[Cache HIT] Preview image for ${assetId} (after asset fetch)`);
                    setUrl(cachedPreview.dataUrl);
                    setLoading(false);
                    return;
                }

                // Cache miss - download the preview image
                //console.log(`[Cache MISS] Preview image for ${assetId}`);
                // Only a file is named; an asset preview is the one the asset stores
                const response = await downloadAsset({
                    downloadContext: "preview",
                    databaseId,
                    assetId,
                    ...(downloadType === "assetFile" ? { key: assetPreviewKey } : {}),
                    versionId: "",
                    downloadType: downloadType,
                });

                if (response !== false && Array.isArray(response)) {
                    if (response[0] === false) {
                        console.error("Error downloading preview:", response[1]);
                        setError(true);
                        setRefusal(downloadRefusalReason(response));
                    } else {
                        const imageDataUrl = response[1];
                        setUrl(imageDataUrl);

                        // Cache the preview image
                        const imageSize = cacheManager.estimateDataUrlSize(imageDataUrl);
                        cacheManager.setPreview(
                            previewCacheKey,
                            { dataUrl: imageDataUrl },
                            imageSize
                        );
                        // console.log(
                        //     `[Cache SET] Preview image for ${assetId} (${(imageSize / 1024).toFixed(
                        //         2
                        //     )} KB)`
                        // );
                    }
                } else {
                    setError(true);
                }
            } catch (err) {
                // Console logging only: a % specifier in the interpolated value can at most garble
                // this one log line; nothing is executed, stored or returned from it.
                // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
                console.error(`Error loading preview for asset ${assetId}:`, err);
                setError(true);
            } finally {
                setLoading(false);
            }
        };

        // Only attempt to load if we have both assetId and databaseId
        if (assetId && databaseId) {
            loadPreviewImage();
        } else {
            console.log(`Missing required parameters for asset ${assetId}`);
            setError(true);
            setLoading(false);
        }
    }, [assetId, databaseId, previewFileKey]);

    // Handle image load error
    const handleImageError = () => {
        setError(true);
    };

    // A preview the API refused shows the API's reason (D166); any other failure shows nothing.
    if (!loading && refusal) {
        return (
            <div className="preview-thumbnail-error" title={refusal} style={{ fontSize: "12px" }}>
                {refusal}
            </div>
        );
    }

    // If we're not loading and there's an error or no URL, show blank
    if (!loading && (error || !url)) {
        return <div />;
    }

    return (
        <div style={{ padding: "2px 0", height: "auto" }} className="preview-thumbnail-container">
            {loading && (
                <div className="preview-thumbnail-loading">
                    <Spinner size="normal" />
                </div>
            )}

            {!loading && error && (
                <div className="preview-thumbnail-error">
                    <div></div>
                </div>
            )}

            {!loading && !error && url && (
                <div className="preview-thumbnail">
                    <img
                        src={url}
                        alt={`Preview of ${assetName}`}
                        onError={handleImageError}
                        onClick={() => onOpenFullPreview(url, assetName, assetPreviewKey || "")}
                        className="preview-thumbnail-image"
                    />
                </div>
            )}
        </div>
    );
};

export const PreviewThumbnailCell = React.memo(
    PreviewThumbnailCellInner,
    (prevProps, nextProps) => {
        // Compare only data props, not callback references
        return (
            prevProps.assetId === nextProps.assetId &&
            prevProps.databaseId === nextProps.databaseId &&
            prevProps.assetName === nextProps.assetName &&
            prevProps.previewFileKey === nextProps.previewFileKey
        );
    }
);

export default PreviewThumbnailCell;
