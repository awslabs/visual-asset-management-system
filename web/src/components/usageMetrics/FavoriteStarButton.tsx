/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import ToggleButton from "@cloudscape-design/components/toggle-button";
import Box from "@cloudscape-design/components/box";
import { useToast } from "../../features/orchestration/components/ToastProvider";
import Synonyms from "../../synonyms";
import { formatMetricCount, metricCount, METRIC_FAVORITES } from "./usageMetricsView";
import type { AssetUsageState } from "./useAssetUsage";

interface FavoriteStarButtonProps {
    usage: AssetUsageState;
    assetName: string;
}

/**
 * The star that adds or removes the caller's favorite, with the asset's favorite count beside it.
 * It is a toggle button (`aria-pressed`), named for the asset, and the state is also said in words,
 * never by color alone. It is disabled while a change is in flight; a refusal restores the star and
 * shows a toast with a dismiss label. The API decides everything: the star only shows what it returned.
 */
export const FavoriteStarButton: React.FC<FavoriteStarButtonProps> = ({ usage, assetName }) => {
    const toast = useToast();
    const name = assetName || Synonyms.asset;
    const count = metricCount(usage.metrics, METRIC_FAVORITES);

    const onChange = async () => {
        const refusal = await usage.toggleFavorite();
        if (refusal) toast.error("Favorite not changed", { description: refusal });
    };

    return (
        <span style={{ display: "inline-flex", alignItems: "center", gap: "4px" }}>
            <ToggleButton
                variant="icon"
                iconName="star"
                pressedIconName="star-filled"
                pressed={usage.isFavorite}
                disabled={usage.loading || usage.favoriteBusy}
                onChange={onChange}
                ariaLabel={
                    usage.isFavorite
                        ? `Remove ${name} from your favorites`
                        : `Add ${name} to your favorites`
                }
                data-testid="favorite-star"
            />
            <Box variant="small" color="text-body-secondary">
                <span
                    aria-label={
                        count === null
                            ? "Favorite count not available"
                            : `${count} ${count === 1 ? "favorite" : "favorites"}`
                    }
                    data-testid="favorite-count"
                >
                    {formatMetricCount(count)}
                </span>
            </Box>
        </span>
    );
};

export default FavoriteStarButton;
