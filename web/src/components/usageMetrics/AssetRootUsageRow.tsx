/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { useAssetArchived } from "../../context/ArchivedAssetContext";
import AssetUsagePanel from "./AssetUsagePanel";
import { useAssetUsage } from "./useAssetUsage";

/**
 * The Usage row of the asset's root node in the File Manager details pane. Reads the asset's
 * counters (nothing is requested for an archived asset) and shows them as one icon with a popover.
 */
export const AssetRootUsageRow: React.FC<{ databaseId: string; assetId: string }> = ({
    databaseId,
    assetId,
}) => {
    const archived = useAssetArchived();
    const usage = useAssetUsage(databaseId, assetId, !archived);
    if (archived) return null;
    return (
        <div className="file-info-item">
            <div className="file-info-label">Usage:</div>
            <div className="file-info-value">
                <AssetUsagePanel usage={usage} />
            </div>
        </div>
    );
};

export default AssetRootUsageRow;
