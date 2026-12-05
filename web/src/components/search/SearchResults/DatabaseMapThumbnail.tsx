/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useEffect, useRef, useState } from "react";
import Spinner from "@cloudscape-design/components/spinner";
import { fetchDatabaseMetadataOnce } from "./databaseMetadataRequests";
import { extractLocationData } from "../utils/locationUtils";
import MapThumbnail from "./MapThumbnail";

interface DatabaseMapThumbnailProps {
    databaseId: string;
    mapStyleUrl: string;
    width?: number;
    height?: number;
}

/**
 * Fetches metadata for a database record and renders a MapThumbnail
 * if location data (location, latitude/longitude, GeoJSON) is found.
 *
 * The read starts once the row scrolls into view, and the page limits how many reads run at once, so
 * a long list of databases does not send one request per row on first paint.
 */
const DatabaseMapThumbnail: React.FC<DatabaseMapThumbnailProps> = ({
    databaseId,
    mapStyleUrl,
    width = 200,
    height = 150,
}) => {
    const [loading, setLoading] = useState(true);
    const [assetData, setAssetData] = useState<any>(null);
    const holderRef = useRef<HTMLDivElement>(null);
    // A browser without IntersectionObserver reads at once, as every row did before.
    const [visible, setVisible] = useState(typeof IntersectionObserver === "undefined");

    useEffect(() => {
        if (visible) return;
        const holder = holderRef.current;
        if (!holder) return;
        const observer = new IntersectionObserver((entries) => {
            if (entries.some((entry) => entry.isIntersecting)) {
                setVisible(true);
                observer.disconnect();
            }
        });
        observer.observe(holder);
        return () => observer.disconnect();
    }, [visible]);

    useEffect(() => {
        if (!visible) return;
        let cancelled = false;

        const loadMetadata = async () => {
            setLoading(true);
            try {
                const response = await fetchDatabaseMetadataOnce(databaseId);
                if (cancelled) return;

                if (response.metadata && response.metadata.length > 0) {
                    // Convert MetadataRecord[] to the MD_ object format
                    // that extractLocationData expects
                    const md: Record<string, string> = {};
                    response.metadata.forEach((record) => {
                        // A record stored with no value contributes an empty string rather than
                        // being dropped, so a key present in the data stays present here.
                        md[record.metadataKey] = record.metadataValue ?? "";
                    });
                    setAssetData({ MD_: md });
                } else {
                    setAssetData(null);
                }
            } catch (err) {
                console.log("[DatabaseMapThumbnail] Error fetching metadata for", databaseId, err);
                if (!cancelled) {
                    setAssetData(null);
                }
            } finally {
                if (!cancelled) {
                    setLoading(false);
                }
            }
        };

        loadMetadata();

        return () => {
            cancelled = true;
        };
    }, [databaseId, visible]);

    if (!visible) {
        // Holds the row's place until it is on screen.
        return (
            <div ref={holderRef} data-testid="database-map-placeholder" style={{ minHeight: 1 }} />
        );
    }

    if (loading) {
        return <Spinner size="normal" />;
    }

    if (!assetData) {
        return null;
    }

    // Check if location data can be extracted
    const locationData = extractLocationData(assetData);
    if (!locationData) {
        return null;
    }

    return (
        <MapThumbnail
            assetData={assetData}
            mapStyleUrl={mapStyleUrl}
            width={width}
            height={height}
            expandHeader={`Database: ${databaseId}`}
            colorKey={databaseId}
        />
    );
};

export default DatabaseMapThumbnail;
