/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useRef, useState } from "react";
import ToggleButton from "@cloudscape-design/components/toggle-button";
import { SpokenValue } from "./ScreenReaderText";
import { useToast } from "../../features/orchestration/components/ToastProvider";
import { favoriteFailureMessage, setAssetFavorite } from "../../services/UsageMetricsService";
import {
    USAGE_TEXT,
    addToFavorites,
    favoriteStateUnknown,
    removeFromFavorites,
} from "../../common/constants/usageMetricsLabels";
import { EM_DASH } from "./usageMetricsView";

interface FavoriteStarCellProps {
    databaseId: string;
    assetId: string;
    assetName: string;
    /** The caller's own flag as the API sent it: true or false, or null/undefined when unknown. */
    isFavorite: boolean | null | undefined;
    /** Told the new flag after the API accepted the change; the list updates its row locally. */
    onChanged: (isFavorite: boolean) => void;
    /** Told when the API answers 404 (the usage switch is off on the deployment). */
    onUnavailable?: () => void;
}

/**
 * The favorite star of one row in the asset list and the search table (#3103): an icon toggle button
 * (`star` / `star-filled`), named for the asset, `aria-pressed`, reachable and operable from the
 * keyboard. A flag the API could not read shows a disabled outline star named "not known", never an
 * unpressed star that claims "not a favorite". A refusal restores the star and shows a toast. The API
 * decides who may favorite what; this only shows what it returned.
 */
export const FavoriteStarCell: React.FC<FavoriteStarCellProps> = ({
    databaseId,
    assetId,
    assetName,
    isFavorite,
    onChanged,
    onUnavailable,
}) => {
    const toast = useToast();
    const [busy, setBusy] = useState(false);
    // A second click before the first settles is dropped (state updates are asynchronous).
    const busyRef = useRef(false);
    const unknown = typeof isFavorite !== "boolean";
    const pressed = isFavorite === true;
    const name = assetName || assetId;

    const onChange = async () => {
        if (busyRef.current || unknown) return;
        busyRef.current = true;
        setBusy(true);
        const result = await setAssetFavorite({ databaseId, assetId, favorite: !pressed });
        busyRef.current = false;
        setBusy(false);
        if (result[0] === true) {
            onChanged(result[1].isFavorite);
            return;
        }
        const status = result[2];
        if (status === 404 && result[1] === "Not found") onUnavailable?.();
        toast.error(USAGE_TEXT.favoriteUpdateFailed, {
            description: favoriteFailureMessage(result[1], status),
        });
    };

    if (unknown) {
        return (
            <span data-testid="favorite-star-unknown">
                <SpokenValue visible={EM_DASH} spoken={favoriteStateUnknown(name)} />
            </span>
        );
    }
    const label = pressed ? removeFromFavorites(name) : addToFavorites(name);
    return (
        <ToggleButton
            variant="icon"
            iconName="star"
            pressedIconName="star-filled"
            pressed={pressed}
            disabled={busy}
            loading={busy}
            loadingText={label}
            onChange={onChange}
            ariaLabel={label}
            data-testid="favorite-star-cell"
        />
    );
};

export default FavoriteStarCell;
