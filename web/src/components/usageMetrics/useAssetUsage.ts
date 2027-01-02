/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { useCallback, useEffect, useRef, useState } from "react";
import {
    fetchAssetMetrics,
    setAssetFavorite,
    favoriteFailureMessage,
    MetricsById,
} from "../../services/UsageMetricsService";
import { METRIC_FAVORITES } from "./usageMetricsView";

export interface AssetUsageState {
    loading: boolean;
    /** Null until read, and after a failed read: a failed read is never shown as zeros. */
    metrics: MetricsById | null;
    failed: boolean;
    /**
     * The caller's own favorite flag. Null means unknown: the metrics read failed, or the API could
     * not read the caller's favorite row. The star is disabled while it is unknown.
     */
    isFavorite: boolean | null;
    /** A favorite change is in flight: the toggle is disabled meanwhile. */
    favoriteBusy: boolean;
    /** Changes the caller's favorite; resolves with a refusal message, or null on success. */
    toggleFavorite: () => Promise<string | null>;
    /** Reads the counters and the favorite flag again (the retry of an unknown state). */
    retry: () => void;
}

/**
 * The asset's usage counters and the caller's favorite flag, read once per asset and only when
 * `enabled` (the USAGEMETRICS switch is on and the asset is live). With `enabled` false nothing is
 * requested. The favorite toggle is optimistic: the star and the favorite count change at once and
 * go back when the API refuses. An answer that arrives after the asset changed is ignored.
 */
export function useAssetUsage(
    databaseId: string,
    assetId: string,
    enabled: boolean
): AssetUsageState {
    const [loading, setLoading] = useState(false);
    const [metrics, setMetrics] = useState<MetricsById | null>(null);
    const [failed, setFailed] = useState(false);
    const [isFavorite, setIsFavorite] = useState<boolean | null>(null);
    const [favoriteBusy, setFavoriteBusy] = useState(false);
    const [reloads, setReloads] = useState(0);
    // A second click before the first settles is dropped (state updates are asynchronous).
    const busyRef = useRef(false);
    // Counts asset changes and reloads: an answer for an older count is dropped.
    const epochRef = useRef(0);

    useEffect(() => {
        epochRef.current += 1;
        const epoch = epochRef.current;
        setMetrics(null);
        setFailed(false);
        setIsFavorite(null);
        busyRef.current = false;
        setFavoriteBusy(false);
        if (!enabled || !databaseId || !assetId) {
            setLoading(false);
            return;
        }
        const controller = new AbortController();
        setLoading(true);
        fetchAssetMetrics({ databaseId, assetId, signal: controller.signal }).then((result) => {
            if (controller.signal.aborted || epochRef.current !== epoch) return;
            setLoading(false);
            if (result[0] === true) {
                setMetrics(result[1].metrics);
                setIsFavorite(result[1].isFavorite);
            } else {
                setFailed(true);
            }
        });
        return () => controller.abort();
    }, [enabled, databaseId, assetId, reloads]);

    const retry = useCallback(() => setReloads((count) => count + 1), []);

    const adjustFavoriteCount = useCallback((delta: number) => {
        setMetrics((previous) => {
            if (!previous) return previous;
            const entry = previous[METRIC_FAVORITES] ?? { count: 0 };
            return {
                ...previous,
                [METRIC_FAVORITES]: { ...entry, count: Math.max(0, entry.count + delta) },
            };
        });
    }, []);

    const toggleFavorite = useCallback(async (): Promise<string | null> => {
        // An unknown state is never toggled: the star is disabled, and a stray call does nothing.
        if (!enabled || busyRef.current || isFavorite === null) return null;
        busyRef.current = true;
        setFavoriteBusy(true);
        const epoch = epochRef.current;
        const target = !isFavorite;
        // Optimistic: show the new state now, restore it if the API refuses.
        setIsFavorite(target);
        adjustFavoriteCount(target ? 1 : -1);
        const result = await setAssetFavorite({ databaseId, assetId, favorite: target });
        // The asset changed (or the state was reloaded) while the request ran: its answer is for an
        // asset no longer shown, and the busy flag now belongs to the new one.
        if (epochRef.current !== epoch) return null;
        busyRef.current = false;
        setFavoriteBusy(false);
        if (result[0] === true) {
            // The API's answer is the truth. A repeat that changed nothing (another tab already did
            // it) leaves the count as the optimistic step guessed it, so the guess is reversed.
            setIsFavorite(result[1].isFavorite);
            if (!result[1].changed) adjustFavoriteCount(target ? -1 : 1);
            return null;
        }
        setIsFavorite(!target);
        adjustFavoriteCount(target ? -1 : 1);
        return favoriteFailureMessage(result[1], result[2]);
    }, [enabled, isFavorite, databaseId, assetId, adjustFavoriteCount]);

    return { loading, metrics, failed, isFavorite, favoriteBusy, toggleFavorite, retry };
}
