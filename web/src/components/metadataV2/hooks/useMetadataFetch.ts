/*
 * Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { useState, useCallback, useEffect, useRef } from "react";
import { fetchMetadata } from "../../../services/MetadataService";
import { useAssetArchived } from "../../../context/ArchivedAssetContext";
import {
    EntityType,
    FileMetadataType,
    MetadataRecord,
    MetadataAPIResponse,
} from "../types/metadata.types";

interface UseMetadataFetchResult {
    data: MetadataRecord[];
    loading: boolean;
    error: string | null;
    refetch: () => Promise<void>;
    restrictMetadataOutsideSchemas?: boolean;
    attributeCount?: number;
    metadataCount?: number;
}

/**
 * Custom hook for fetching metadata with loading and error states
 */
export const useMetadataFetch = (
    entityType: EntityType,
    entityId: string,
    databaseId?: string,
    filePath?: string,
    fileType?: FileMetadataType,
    mode: "online" | "offline" = "online",
    assetVersionId?: string
): UseMetadataFetchResult => {
    const [data, setData] = useState<MetadataRecord[]>([]);
    const [loading, setLoading] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [restrictMetadataOutsideSchemas, setRestrictMetadataOutsideSchemas] = useState<
        boolean | undefined
    >(undefined);
    // Counts the reads started. A read that finishes after a newer one began (a tab switch while the
    // first answer is still on its way) is dropped, so the rows on screen are the latest read's.
    const latestRead = useRef(0);
    const [attributeCount, setAttributeCount] = useState<number | undefined>(undefined);
    const [metadataCount, setMetadataCount] = useState<number | undefined>(undefined);
    const assetArchived = useAssetArchived();

    // Fetch counts for the OTHER file type (not the current one being displayed)
    const fetchOtherFileTypeCount = useCallback(
        async (currentFileType: FileMetadataType) => {
            if (
                mode === "offline" ||
                entityType !== "file" ||
                !entityId ||
                !databaseId ||
                !filePath
            ) {
                return;
            }

            try {
                //console.log("[useMetadataFetch] Fetching count for other file type");

                // Fetch count for the OTHER type (not the one we just fetched)
                const otherType: FileMetadataType =
                    currentFileType === "attribute" ? "metadata" : "attribute";
                const otherResponse = await fetchMetadata(
                    entityType,
                    entityId,
                    databaseId,
                    filePath,
                    otherType,
                    assetVersionId,
                    assetArchived
                );

                if (otherType === "attribute") {
                    setAttributeCount(otherResponse.metadata?.length || 0);
                } else {
                    setMetadataCount(otherResponse.metadata?.length || 0);
                }

                // console.log(
                //     "[useMetadataFetch] Other type count updated:",
                //     otherType,
                //     otherResponse.metadata?.length || 0
                // );
            } catch (err) {
                console.error("[useMetadataFetch] Error fetching other file type count:", err);
                // Don't set error state for count fetching failures
            }
        },
        [entityType, entityId, databaseId, filePath, mode, assetVersionId, assetArchived]
    );

    const refetch = useCallback(async () => {
        // Skip fetch in offline mode
        if (mode === "offline") {
            return;
        }

        // Validate required parameters
        if (!entityId) {
            setError("Entity ID is required");
            return;
        }

        if (entityType === "asset" && !databaseId) {
            setError("Database ID is required for asset metadata");
            return;
        }

        if (entityType === "file" && (!databaseId || !filePath || !fileType)) {
            setError("Database ID, file path, and file type are required for file metadata");
            return;
        }

        const readId = ++latestRead.current;
        const isStale = () => readId !== latestRead.current;

        setLoading(true);
        setError(null);

        try {
            // console.log("[useMetadataFetch] Fetching metadata:", {
            //     entityType,
            //     entityId,
            //     databaseId,
            //     filePath,
            //     fileType,
            // });

            const response: MetadataAPIResponse = await fetchMetadata(
                entityType,
                entityId,
                databaseId,
                filePath,
                fileType,
                assetVersionId,
                assetArchived
            );

            //console.log("[useMetadataFetch] Response:", response);

            if (isStale()) return;

            if (response.metadata) {
                setData(response.metadata);
            } else {
                setData([]);
            }

            // Extract restrictMetadataOutsideSchemas from response
            if (response.restrictMetadataOutsideSchemas !== undefined) {
                setRestrictMetadataOutsideSchemas(response.restrictMetadataOutsideSchemas);
            }

            // Check for error messages in response
            if (response.message && response.message.toLowerCase().includes("error")) {
                setError(response.message);
            }

            // For file entities, update the count for the current type and fetch the other type's count
            if (entityType === "file" && fileType) {
                // Update count for the type we just fetched
                if (fileType === "attribute") {
                    setAttributeCount(response.metadata?.length || 0);
                } else {
                    setMetadataCount(response.metadata?.length || 0);
                }

                // Fetch count for the OTHER type (only 1 additional call)
                await fetchOtherFileTypeCount(fileType);
            }
        } catch (err) {
            if (isStale()) return;
            console.error("[useMetadataFetch] Error fetching metadata:", err);
            setError(err instanceof Error ? err.message : "Failed to fetch metadata");
            setData([]);
        } finally {
            if (!isStale()) setLoading(false);
        }
    }, [
        entityType,
        entityId,
        databaseId,
        filePath,
        fileType,
        mode,
        assetVersionId,
        assetArchived,
        fetchOtherFileTypeCount,
    ]);

    // Auto-fetch on mount and when dependencies change
    useEffect(() => {
        // The rows of the previous target (the other tab, another file) are not this target's.
        setData([]);
        refetch();
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [entityType, entityId, databaseId, filePath, fileType, mode, assetVersionId, assetArchived]);

    return {
        data,
        loading,
        error,
        refetch,
        restrictMetadataOutsideSchemas,
        attributeCount,
        metadataCount,
    };
};

export default useMetadataFetch;
