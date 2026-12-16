/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import ErrorBoundary from "../../common/ErrorBoundary";
import ExecutionsBoard from "../../../features/orchestration/executions/ExecutionsBoard";
import { useAssetArchived } from "../../../context/ArchivedAssetContext";
import { useBucketDisconnected } from "../../../context/BucketDisconnectedContext";

interface AssetExecutionsTabProps {
    databaseId: string;
    assetId: string;
    isActive: boolean;
}

/**
 * Asset "Executions" tab — shows this asset's executions. The "Execute workflow" action lives in the
 * ExecutionsBoard toolbar (shared with the global Executions page), so there is no separate control
 * here; launching from the board presets this asset as the input.
 */
export const AssetExecutionsTab: React.FC<AssetExecutionsTabProps> = ({
    databaseId,
    assetId,
    isActive,
}) => {
    // An archived asset's executions are listed, but no workflow can be launched on it
    const assetArchived = useAssetArchived();
    // Nor can one be launched on an asset whose storage bucket is not connected (the API answers 409)
    const bucketDisconnected = useBucketDisconnected();
    return (
        <ErrorBoundary componentName="Asset Executions">
            {isActive && (
                <ExecutionsBoard
                    scope={{ kind: "asset", databaseId, assetId }}
                    allowExecute={!assetArchived && !bucketDisconnected}
                />
            )}
        </ErrorBoundary>
    );
};

export default AssetExecutionsTab;
