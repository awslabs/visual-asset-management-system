/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { fetchAssetWithStatus } from "../../services/APIService";

/** How many asset reads run at once. */
export const ASSET_NAME_CONCURRENCY = 4;

/** `name` is set when the asset record could be read; otherwise the id is shown as it is. */
export interface AssetNameEntry {
    name?: string;
}

/**
 * Asset names for ids the database page shows (the Assets included list and the result rows). A
 * name comes from the asset read route the web app already uses; an asset that route refuses
 * (403), does not find (404) or fails on keeps its id as the label. The page asks only for the
 * ids it is about to show, each id once, four reads at a time. Whether a user may read an asset is
 * the API's answer to that read: nothing is decided here.
 */
export function useAssetNames(databaseId: string): {
    names: Record<string, AssetNameEntry>;
    request: (assetIds: string[]) => void;
} {
    const [names, setNames] = useState<Record<string, AssetNameEntry>>({});
    const asked = useRef<Set<string>>(new Set());
    const queue = useRef<string[]>([]);
    const active = useRef(0);
    const mounted = useRef(true);
    const database = useRef(databaseId);

    useEffect(() => {
        mounted.current = true;
        return () => {
            mounted.current = false;
        };
    }, []);

    // A new database starts from nothing.
    useEffect(() => {
        database.current = databaseId;
        asked.current = new Set();
        queue.current = [];
        setNames({});
    }, [databaseId]);

    const pump = useCallback(() => {
        while (active.current < ASSET_NAME_CONCURRENCY && queue.current.length > 0) {
            const assetId = queue.current.shift() as string;
            const forDatabase = database.current;
            active.current += 1;
            void fetchAssetWithStatus({ databaseId: forDatabase, assetId })
                .then(([ok, asset]) =>
                    ok && typeof asset?.assetName === "string" ? asset.assetName : undefined
                )
                .catch(() => undefined)
                .then((name) => {
                    active.current -= 1;
                    if (mounted.current && forDatabase === database.current) {
                        setNames((current) => ({ ...current, [assetId]: { name } }));
                    }
                    pump();
                });
        }
    }, []);

    const request = useCallback(
        (assetIds: string[]) => {
            for (const assetId of assetIds) {
                if (!assetId || asked.current.has(assetId)) continue;
                asked.current.add(assetId);
                queue.current.push(assetId);
            }
            pump();
        },
        [pump]
    );

    return { names, request };
}
