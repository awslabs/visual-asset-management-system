/*
 * Copyright 2022 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import "./AssetLinkMetadata.css";
import { AssetLinkMetadata as AssetLinkMetadataType, TreeNodeItem } from "../types/AssetLinksTypes";
import { MetadataContainer } from "../../../metadataV2";
import { useAllowedRoutes } from "../../../../features/orchestration/permissions/useAllowedRoutes";

// Each write control follows its own method on this route: Add Row saves with POST, changing or
// clearing a stored field and Bulk Edit save with PUT, and removing a stored field (by row delete
// or by a bulk-edit save that leaves it out) needs DELETE. The listing answers this route for the
// role, not per link; the API decides both linked assets when the change is saved.
const ASSET_LINK_METADATA_ROUTE = "/asset-links/{assetLinkId}/metadata";

interface AssetLinkMetadataProps {
    assetLinkId: string;
    selectedNode: TreeNodeItem | null;
    mode?: "upload" | "view";
    databaseId?: string;
    restrictMetadataOutsideSchemas?: boolean;
    onMetadataChange?: (metadata: AssetLinkMetadataType[]) => void;
    initialMetadata?: AssetLinkMetadataType[];
}

/**
 * AssetLinkMetadata component - Now uses MetadataV2 Container
 *
 * This component has been refactored to use the new MetadataContainer component
 * which provides enhanced functionality including:
 * - Schema integration with visual indicators
 * - Bulk edit mode
 * - Better validation
 * - Change tracking
 * - Performance optimizations
 */
export const AssetLinkMetadata: React.FC<AssetLinkMetadataProps> = ({
    assetLinkId,
    selectedNode,
    mode = "view",
    databaseId,
    restrictMetadataOutsideSchemas = false,
    onMetadataChange,
    initialMetadata = [],
}) => {
    const { can } = useAllowedRoutes();
    // A draft in the upload flow has nothing stored yet and is saved with the new link, so it keeps
    // every control. While the route check loads or after it failed can() is false, so a stored
    // link's metadata stays read-only.
    const isDraft = mode === "upload";
    const canAdd = isDraft || can("POST", ASSET_LINK_METADATA_ROUTE);
    const canEdit = isDraft || can("PUT", ASSET_LINK_METADATA_ROUTE);
    const canDelete = isDraft || can("DELETE", ASSET_LINK_METADATA_ROUTE);
    // Convert old format to new format if needed
    const convertedInitialData = initialMetadata.map((item) => ({
        metadataKey: item.metadataKey,
        metadataValue: item.metadataValue,
        metadataValueType: item.metadataValueType,
    }));

    // Handle metadata changes for offline mode
    const handleMetadataChange = (data: any[]) => {
        if (onMetadataChange) {
            const converted = data.map((item) => ({
                assetLinkId: assetLinkId,
                metadataKey: item.metadataKey,
                metadataValue: item.metadataValue,
                metadataValueType: item.metadataValueType,
            }));
            onMetadataChange(converted);
        }
    };

    return (
        <MetadataContainer
            entityType="assetLink"
            entityId={assetLinkId}
            databaseId={databaseId}
            mode={mode === "upload" ? "offline" : "online"}
            initialData={mode === "upload" ? convertedInitialData : undefined}
            onDataChange={mode === "upload" ? handleMetadataChange : undefined}
            restrictMetadataOutsideSchemas={restrictMetadataOutsideSchemas}
            readOnly={!canAdd && !canEdit && !canDelete}
            canAdd={canAdd}
            canEdit={canEdit}
            canDelete={canDelete}
        />
    );
};

export default AssetLinkMetadata;
