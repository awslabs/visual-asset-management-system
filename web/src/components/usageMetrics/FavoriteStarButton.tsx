/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import ToggleButton from "@cloudscape-design/components/toggle-button";
import Button from "@cloudscape-design/components/button";
import SpaceBetween from "@cloudscape-design/components/space-between";
import { SpokenValue } from "./ScreenReaderText";
import { useToast } from "../../features/orchestration/components/ToastProvider";
import Synonyms from "../../synonyms";
import {
    USAGE_TEXT,
    addToFavorites,
    favoriteButtonName,
    favoriteCountSpoken,
    favoriteStateUnknown,
    removeFromFavorites,
    retryFavoriteState,
} from "../../common/constants/usageMetricsLabels";
import { formatMetricCount, metricCount, METRIC_FAVORITES } from "./usageMetricsView";
import type { AssetUsageState } from "./useAssetUsage";

interface FavoriteStarButtonProps {
    usage: AssetUsageState;
    assetName: string;
}

/**
 * The favorite toggle in the asset header, a normal-size Cloudscape toggle button beside Delete, Edit
 * and Subscribe, so it has the same height, hit target and focus ring as they do. It shows a star
 * (filled when pressed), the words Favorite / Favorited and the asset's favorite count; it is named
 * for the asset (`ariaLabel`, which starts with the visible text) and exposes `aria-pressed`, so the state is never told by color alone.
 * While a change is in flight, or while the caller's own state is unknown, it is disabled; an
 * unknown state is said in its name and offers Retry beside it. A refusal restores the star and
 * shows a toast. The API decides everything: the button only shows what it returned.
 */
export const FavoriteStarButton: React.FC<FavoriteStarButtonProps> = ({ usage, assetName }) => {
    const toast = useToast();
    const name = assetName || Synonyms.asset;
    const count = metricCount(usage.metrics, METRIC_FAVORITES);

    const onChange = async () => {
        const refusal = await usage.toggleFavorite();
        if (refusal) toast.error(USAGE_TEXT.favoriteUpdateFailed, { description: refusal });
    };

    const unknown = usage.isFavorite === null;
    const pressed = usage.isFavorite === true;
    const visibleText = `${
        pressed ? USAGE_TEXT.favorited : USAGE_TEXT.favorite
    } (${formatMetricCount(count)})`;
    const action = unknown
        ? favoriteStateUnknown(name)
        : pressed
        ? removeFromFavorites(name)
        : addToFavorites(name);
    const label = favoriteButtonName(visibleText, action);
    const disabled = usage.loading || usage.favoriteBusy || unknown;

    return (
        <SpaceBetween direction="horizontal" size="xs" alignItems="center">
            <ToggleButton
                iconName="star"
                pressedIconName="star-filled"
                pressed={pressed}
                disabled={disabled}
                // A change in flight shows Cloudscape's own spinner in the button (it takes
                // precedence over disabled), so the busy state is not told by grey alone.
                loading={usage.favoriteBusy}
                loadingText={label}
                onChange={onChange}
                ariaLabel={label}
                data-testid="favorite-star"
            >
                {pressed ? USAGE_TEXT.favorited : USAGE_TEXT.favorite}{" "}
                <SpokenValue
                    testId="favorite-count"
                    visible={`(${formatMetricCount(count)})`}
                    spoken={
                        count === null
                            ? USAGE_TEXT.favoriteCountNotAvailable
                            : favoriteCountSpoken(count)
                    }
                />
            </ToggleButton>
            {unknown && !usage.loading && (
                // `link`, not `inline-link`: the button-sized target and padding of the header's
                // other actions, with the link look that says it is secondary.
                <Button
                    variant="link"
                    iconName="refresh"
                    onClick={usage.retry}
                    ariaLabel={retryFavoriteState(name)}
                    data-testid="favorite-retry"
                >
                    {USAGE_TEXT.retry}
                </Button>
            )}
        </SpaceBetween>
    );
};

export default FavoriteStarButton;
