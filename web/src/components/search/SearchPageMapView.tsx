/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useState, useEffect, useRef } from "react";
import { useNavigate } from "react-router-dom";
import Map, {
    Marker,
    Popup,
    NavigationControl,
    MapRef,
    Source,
    Layer,
} from "react-map-gl/maplibre";
import "maplibre-gl/dist/maplibre-gl.css";
import "../../common/utils/maplibreWorker";
import { SearchPageViewProps } from "./SearchPageTypes";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import Link from "@cloudscape-design/components/link";
import Toggle from "@cloudscape-design/components/toggle";
import Pagination from "@cloudscape-design/components/pagination";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Popover from "@cloudscape-design/components/popover";
import Icon from "@cloudscape-design/components/icon";
import { appCache } from "../../services/appCache";
import PreviewThumbnailCell from "./SearchPreviewThumbnail/PreviewThumbnailCell";
import {
    SearchExplanation,
    formatTotalResultCount,
    getPageCount,
    getPagedResultCount,
    getTotalResultCount,
    isTotalLowerBound,
} from "./types";
import { extractLocationData } from "./utils/locationUtils";
import { hasLocationOnlyMetadata, isFileHitSource } from "./utils/recordType";
import { colorForKey } from "./utils/polygonColor";
import { FIT_BOUNDS_OPTIONS, locationDataBounds } from "./utils/mapBounds";
import {
    FOOTPRINT_FILL_FILTER,
    FOOTPRINT_LINE_FILTER,
    geoJsonPointCoordinates,
} from "./utils/geoJsonPoints";
import { footprintFallbackAnchor, pickFootprint } from "./utils/mapPick";
import {
    MAP_MARKER_SIZE_PX,
    MAP_PIN_PATH,
    MAP_PIN_VIEW_BOX,
    POPUP_PADDING,
    popupOffsetsFor,
} from "./utils/mapPopupPlacement";
import { formatFileSizeForDisplay } from "../../common/utils/fileSize";
import { shownRasterKey } from "./SearchRasterLayers.keys";
import type { SearchRasterRequest } from "./SearchRasterLayers";

// Loaded on the first "Show raster", so the COG reader is not part of the Search page bundle.
const SearchRasterLayers = React.lazy(() => import("./SearchRasterLayers"));

/** A file hit can be shown as a raster when it is a TIFF (a converted .cog.tif included) with a footprint. */
export function canShowRaster(item: {
    rectype: string;
    type: string;
    fileKey?: string;
    geoJson?: any;
}): boolean {
    return (
        item.rectype === "file" &&
        item.type === "geojson" &&
        !!item.geoJson &&
        !!item.fileKey &&
        /\.tiff?$/i.test(item.fileKey)
    );
}

interface LocationDataWithDetails {
    id: string;
    type: "point" | "geojson";
    rectype: "asset" | "file";
    databaseId: string;
    assetId: string;
    assetName: string;
    fileKey?: string;
    fileExt?: string;
    /** File size in bytes — file results only. */
    fileSize?: number;
    /** ISO date string the record was created — usually upload time for files. */
    dateCreated?: string;
    /** Display name of the parent asset, used in the file popup. */
    parentAssetName?: string;
    description?: string;
    tags?: string[];
    explanation?: SearchExplanation;
    metadata?: Array<{ name: string; type: string; value: any }>;
    attributes?: Array<{ name: string; type: string; value: any }>;
    // For points
    latitude?: number;
    longitude?: number;
    // For GeoJSON
    geoJson?: any;
}

// Helper component to render explanation popover
const ExplanationPopover: React.FC<{ explanation: SearchExplanation }> = ({ explanation }) => (
    <Popover
        size="large"
        position="right"
        triggerType="custom"
        dismissButton={false}
        content={
            <SpaceBetween size="s">
                <Box variant="h4">Why this result matched</Box>
                <Box>
                    <strong>Query Type:</strong> {explanation.query_type}
                </Box>
                <Box>
                    <strong>Index:</strong> {explanation.index_type}
                </Box>
                <Box>
                    <strong>Score:</strong> {explanation.score_breakdown.total_score.toFixed(2)}
                </Box>
                {explanation.matched_fields.length > 0 && (
                    <>
                        <Box variant="h5">
                            Matched Fields ({explanation.matched_fields.length}):
                        </Box>
                        <Box>
                            <ul style={{ margin: 0, paddingLeft: "20px" }}>
                                {explanation.matched_fields.slice(0, 5).map((field, idx) => (
                                    <li key={idx}>
                                        <strong>{field}:</strong>{" "}
                                        {explanation.match_reasons[field] || "Matched"}
                                    </li>
                                ))}
                                {explanation.matched_fields.length > 5 && (
                                    <li>
                                        ...and {explanation.matched_fields.length - 5} more fields
                                    </li>
                                )}
                            </ul>
                        </Box>
                    </>
                )}
            </SpaceBetween>
        }
    >
        <Icon name="status-info" variant="link" />
    </Popover>
);

// Helper component to render metadata and attributes popover
const MetadataPopover: React.FC<{
    metadata: Array<{ name: string; type: string; value: any }>;
    attributes: Array<{ name: string; type: string; value: any }>;
}> = ({ metadata, attributes }) => {
    // Don't show popover if both arrays are empty
    if (metadata.length === 0 && attributes.length === 0) {
        return null;
    }

    return (
        <Popover
            size="large"
            position="right"
            triggerType="custom"
            dismissButton={false}
            content={
                <SpaceBetween size="s">
                    {/* Metadata Fields Section - only show if there are metadata fields */}
                    {metadata.length > 0 && (
                        <>
                            <Box variant="h4">Metadata Fields ({metadata.length})</Box>
                            <Box>
                                <ul style={{ margin: 0, paddingLeft: "20px" }}>
                                    {metadata.map((field, idx) => (
                                        <li key={idx}>
                                            <strong>
                                                {field.name} ({field.type}):
                                            </strong>{" "}
                                            {String(field.value)}
                                        </li>
                                    ))}
                                </ul>
                            </Box>
                        </>
                    )}

                    {/* Attribute Fields Section - only show if there are attribute fields */}
                    {attributes.length > 0 && (
                        <>
                            <Box variant="h4">Attribute Fields ({attributes.length})</Box>
                            <Box>
                                <ul style={{ margin: 0, paddingLeft: "20px" }}>
                                    {attributes.map((field, idx) => (
                                        <li key={idx}>
                                            <strong>
                                                {field.name} ({field.type}):
                                            </strong>{" "}
                                            {String(field.value)}
                                        </li>
                                    ))}
                                </ul>
                            </Box>
                        </>
                    )}
                </SpaceBetween>
            }
        >
            <Icon name="status-info" variant="link" />
        </Popover>
    );
};

// Helper function to infer type from value
const inferType = (value: any): string => {
    if (value === null || value === undefined) {
        return "Unknown";
    }
    if (typeof value === "number") {
        return "Number";
    }
    if (typeof value === "boolean") {
        return "Boolean";
    }
    if (Array.isArray(value)) {
        return "List";
    }
    if (typeof value === "string") {
        // Check if it's a date string
        if (!isNaN(Date.parse(value)) && value.match(/^\d{4}-\d{2}-\d{2}/)) {
            return "Date";
        }
        return "String";
    }
    if (typeof value === "object") {
        return "Object";
    }
    return "Unknown";
};

// Helper function to extract and format metadata and attribute fields with type information
const extractMetadata = (
    item: any
): {
    metadata: Array<{ name: string; type: string; value: any }>;
    attributes: Array<{ name: string; type: string; value: any }>;
} => {
    const metadata: Array<{ name: string; type: string; value: any }> = [];
    const attributes: Array<{ name: string; type: string; value: any }> = [];

    // Check if MD_ exists as an object (new format)
    if (item.MD_ && typeof item.MD_ === "object" && !Array.isArray(item.MD_)) {
        Object.entries(item.MD_).forEach(([key, value]) => {
            metadata.push({
                name: key,
                type: inferType(value),
                value: value,
            });
        });
    }

    // Check if AB_ exists as an object (new format)
    if (item.AB_ && typeof item.AB_ === "object" && !Array.isArray(item.AB_)) {
        Object.entries(item.AB_).forEach(([key, value]) => {
            attributes.push({
                name: key,
                type: inferType(value),
                value: value,
            });
        });
    }

    return { metadata, attributes };
};

function SearchPageMapView({ state, dispatch }: SearchPageViewProps) {
    const [selectedItem, setSelectedItem] = useState<LocationDataWithDetails | null>(null);
    // Where the user clicked on a footprint, which is where its popup opens.
    const [clickAnchor, setClickAnchor] = useState<[number, number] | null>(null);
    const mapRef = useRef<MapRef>(null);
    const config = appCache.getItem("config");
    const navigate = useNavigate();

    // Get pagination info from state. The pages cover the records the result can page through: a
    // natural-language answer counts every match but holds at most 100, so it pages over those.
    const pageSize = state.tablePreferences?.pageSize || 50;
    const currentPage = 1 + Math.floor((state.pagination?.from || 0) / pageSize);
    const pageCount = getPageCount(getPagedResultCount(state?.result), pageSize);

    // The "Files" / "Assets" toggle on the search page is driven by the
    // `_rectype` filter on search state, not by a per-document field. Read
    // it once per render so every result picked up by this map view is
    // classified consistently with the rest of the search UI (table view,
    // list-mode buttons, etc.).
    const isFileSearchMode = state.filters?._rectype?.value === "file";

    // Extract location data from search results
    const allLocationData: LocationDataWithDetails[] = React.useMemo(() => {
        if (!state.result?.hits?.hits) return [];

        const validData: LocationDataWithDetails[] = [];

        state.result.hits.hits.forEach((hit: any) => {
            const source = hit._source;
            if (!source) return;

            const location = extractLocationData(source);
            if (location && location.type) {
                // A natural-language asset hit's MD_ is its asset's location only, not its metadata.
                const { metadata, attributes } = hasLocationOnlyMetadata(
                    source,
                    hit._vector,
                    isFileSearchMode
                )
                    ? { metadata: [], attributes: [] }
                    : extractMetadata(source);
                // Authoritative source: the search-state `_rectype` filter.
                // Fall back to the document's own record type only if the
                // filter is unset (e.g., a future "all" mode).
                const isFile = isFileHitSource(source, isFileSearchMode);
                validData.push({
                    ...location,
                    id: hit._id,
                    rectype: isFile ? "file" : "asset",
                    databaseId: source.str_databaseid,
                    assetId: source.str_assetid,
                    // For files we want the popup heading to be the file
                    // (so the user immediately sees the path) and a
                    // separate row to show the parent asset name. For
                    // asset rows we keep the previous behavior.
                    assetName: isFile
                        ? source.str_key || "Unnamed File"
                        : source.str_assetname || "Unnamed Asset",
                    parentAssetName: isFile ? source.str_assetname : undefined,
                    fileKey: source.str_key,
                    fileExt: source.str_fileext,
                    fileSize: isFile ? source.num_filesize ?? source.num_size : undefined,
                    dateCreated: source.date_created,
                    description: source.str_description,
                    tags: source.list_tags,
                    explanation: hit.explanation,
                    metadata,
                    attributes,
                } as LocationDataWithDetails);
            }
        });

        console.log(
            `[MapView] Extracted ${validData.length} items with location data from ${state.result.hits.hits.length} results`
        );
        return validData;
    }, [state.result, isFileSearchMode]);

    // The "Show raster files" view filter: ON each visit, never stored. Off takes the hits that can be
    // shown as a raster (their footprints, pins and popups) and every drawn raster off the map; the
    // API still decides each download.
    const [showRasterFiles, setShowRasterFiles] = useState(true);
    const rasterHitCount = React.useMemo(
        () => allLocationData.filter((item) => canShowRaster(item)).length,
        [allLocationData]
    );
    const locationData: LocationDataWithDetails[] = React.useMemo(
        () =>
            showRasterFiles
                ? allLocationData
                : allLocationData.filter((item) => !canShowRaster(item)),
        [allLocationData, showRasterFiles]
    );

    // Reset selected items when location data changes (page change or new search)
    useEffect(() => {
        setSelectedItem(null);
        setClickAnchor(null);
    }, [locationData]);

    // The popup anchor (lon, lat) for a GeoJSON-shaped result: where the user clicked on its footprint, or,
    // when it was opened some other way, the centre of the box of its largest part (utils/mapPick.ts).
    const computeGeoJsonPopupAnchor = (item: LocationDataWithDetails): [number, number] | null => {
        if (item.type !== "geojson" || !item.geoJson) return null;
        return clickAnchor ?? footprintFallbackAnchor(item.geoJson);
    };

    // Build the list of fill-layer IDs we want to be click-interactive so
    // MapLibre routes pointer events through to the map's onClick. The set
    // changes as locationData changes (page navigation, new search), so it
    // is memoized off locationData.
    const interactiveLayerIds = React.useMemo(
        () =>
            locationData
                .filter((item) => item.type === "geojson" && item.geoJson)
                .map((item) => `geojson-fill-${item.id}`),
        [locationData]
    );

    // Map-level click handler. When a click lands on one of the GeoJSON fill
    // layers, look up the matching item and surface the same popup that
    // point markers use. Using a single map-level handler (rather than per-
    // layer handlers, which react-map-gl/maplibre doesn't expose for Layer)
    // keeps polygon hit-testing consistent with native MapLibre events.
    const handleMapClick = (event: any) => {
        // Of the footprints under the click, the smallest is opened (the topmost when equal), and its
        // popup opens at the click.
        const item = pickFootprint(event?.features, locationData);
        if (!item) return;
        setSelectedItem(item);
        const at = event?.lngLat;
        setClickAnchor(
            at && Number.isFinite(at.lng) && Number.isFinite(at.lat) ? [at.lng, at.lat] : null
        );
    };

    // Pointer-cursor affordance over polygon fills so users discover the
    // click target without ambiguity. We toggle the canvas cursor directly
    // because react-map-gl's `cursor` prop only supports a static value.
    const handleMapMouseEnter = () => {
        const map = mapRef.current?.getMap();
        if (map) map.getCanvas().style.cursor = "pointer";
    };
    const handleMapMouseLeave = () => {
        const map = mapRef.current?.getMap();
        if (map) map.getCanvas().style.cursor = "";
    };

    // Frame every plotted result whenever the results change and once the map has loaded. The map's
    // instance, which mapRef exposes, exists only after the map library has loaded, so an effect that ran
    // before then had nothing to move: a view that opens with its results already in hand (a
    // natural-language answer, reused rather than fetched again) stayed on the first point. Waiting for
    // onLoad, and running again on it, frames those results too. Points and GeoJSON shapes both count,
    // so a page of shapes alone is framed as well (locationDataBounds).
    const [mapLoaded, setMapLoaded] = useState(false);
    const [rasterRequests, setRasterRequests] = useState<SearchRasterRequest[]>([]);
    // The hits whose raster is on the map, reported by the raster layers (a layer removed from the
    // list turns its popup button back to "Show raster").
    const [shownRasters, setShownRasters] = useState<Set<string>>(new Set());
    const rasterKeyOf = (item: LocationDataWithDetails) =>
        item.fileKey
            ? shownRasterKey({
                  databaseId: item.databaseId,
                  assetId: item.assetId,
                  key: item.fileKey,
              })
            : "";
    const requestRaster = (item: LocationDataWithDetails, action: "show" | "hide") => {
        const key = item.fileKey;
        if (!key) return;
        setRasterRequests((current) => [
            ...current,
            {
                seq: (current[current.length - 1]?.seq ?? 0) + 1,
                action,
                file: { databaseId: item.databaseId, assetId: item.assetId, key },
                sizeBytes: item.fileSize,
            },
        ]);
    };
    useEffect(() => {
        if (!mapLoaded || !mapRef.current) return;
        const bounds = locationDataBounds(locationData);
        if (!bounds) return;
        mapRef.current.fitBounds(bounds, FIT_BOUNDS_OPTIONS);
    }, [locationData, mapLoaded]);

    // Handle pagination
    const handlePageChange = (pageIndex: number) => {
        dispatch({
            type: "query-paginate",
            pagination: {
                from: (pageIndex - 1) * pageSize,
                size: pageSize,
            },
        });
    };

    const mapStyleUrl = config?.locationServiceApiUrl;

    if (!mapStyleUrl) {
        return (
            <Box padding="l" textAlign="center">
                <Box variant="h2" color="text-status-inactive">
                    Map view is not available
                </Box>
                <Box variant="p" color="text-status-inactive">
                    Location services are not configured for this environment.
                </Box>
            </Box>
        );
    }

    // Calculate initial view state from the first piece of location data we can
    // anchor to -- a point if available, otherwise the first vertex of the first
    // GeoJSON shape. fitBounds (above) reframes once the map has loaded,
    // but this seeds the initial render so we're already in roughly the right
    // region. Falls back to a neutral world view if nothing has coordinates.
    const initialViewState = (() => {
        for (const item of locationData) {
            if (
                item.type === "point" &&
                item.latitude !== undefined &&
                item.longitude !== undefined
            ) {
                return { latitude: item.latitude, longitude: item.longitude, zoom: 11 };
            }
            if (item.type === "geojson" && item.geoJson) {
                const geom =
                    item.geoJson?.type === "Feature" ? item.geoJson.geometry : item.geoJson;
                let firstCoord: [number, number] | null = null;
                const findFirst = (coords: any): boolean => {
                    if (!Array.isArray(coords)) return false;
                    if (typeof coords[0] === "number" && typeof coords[1] === "number") {
                        firstCoord = [coords[0], coords[1]];
                        return true;
                    }
                    for (const c of coords) {
                        if (findFirst(c)) return true;
                    }
                    return false;
                };
                if (geom?.coordinates) findFirst(geom.coordinates);
                if (firstCoord) {
                    return {
                        latitude: (firstCoord as [number, number])[1],
                        longitude: (firstCoord as [number, number])[0],
                        zoom: 6,
                    };
                }
            }
        }
        return { latitude: 0, longitude: 0, zoom: 2 };
    })();

    return (
        <SpaceBetween direction="vertical" size="m">
            {/* Header with result count */}
            <div
                data-testid="map-results-title-row"
                style={{
                    display: "flex",
                    flexWrap: "wrap",
                    alignItems: "center",
                    justifyContent: "space-between",
                    gap: "8px 16px",
                }}
            >
                {getTotalResultCount(state?.result) ? (
                    <Box variant="h2">
                        {locationData.length} of {formatTotalResultCount(state.result)} result
                        {getTotalResultCount(state.result) !== 1 || isTotalLowerBound(state.result)
                            ? "s"
                            : ""}{" "}
                        with location data
                        {!showRasterFiles && rasterHitCount > 0 && (
                            <>
                                {" "}
                                <Box
                                    variant="span"
                                    color="text-body-secondary"
                                    fontWeight="normal"
                                    data-testid="map-raster-hidden-count"
                                >
                                    ({rasterHitCount} raster file{rasterHitCount !== 1 ? "s" : ""}{" "}
                                    hidden)
                                </Box>
                            </>
                        )}
                    </Box>
                ) : (
                    <Box variant="h2">No search results with location data</Box>
                )}
                {allLocationData.length > 0 && (
                    <div
                        data-testid="map-raster-filter"
                        style={{ display: "flex", alignItems: "center", gap: "8px" }}
                    >
                        <Popover
                            triggerType="custom"
                            size="large"
                            position="bottom"
                            header="Raster files and location data"
                            dismissButton
                            content={
                                <Box data-testid="map-raster-info">
                                    Footprint boxes and pins come from the <code>location</code> or
                                    latitude / longitude metadata. GeoTIFF and COG rasters are
                                    loaded separately: <strong>Show raster</strong> draws the raster
                                    itself from the file&apos;s own georeferencing tags, not from
                                    any metadata field.
                                </Box>
                            }
                        >
                            <Button
                                variant="inline-icon"
                                iconName="status-info"
                                ariaLabel="About raster files on the map"
                                data-testid="map-raster-info-button"
                            />
                        </Popover>
                        <Toggle
                            checked={showRasterFiles}
                            onChange={({ detail }) => setShowRasterFiles(detail.checked)}
                            data-testid="map-raster-toggle"
                        >
                            Show raster files
                        </Toggle>
                    </div>
                )}
            </div>

            {/* Warning when no location data */}
            {allLocationData.length === 0 && state?.result?.hits?.total?.value > 0 && (
                <Box variant="p" color="text-status-warning">
                    No results have valid location data. The map view recognizes the following
                    metadata field types:
                    <ul>
                        <li>
                            A <strong>location</strong> metadata field containing an LLA object
                            (e.g. <code>{`{"lat":..,"long":..,"alt":..}`}</code>), a GeoPoint (e.g.{" "}
                            <code>{`{"type":"Point","coordinates":[lon,lat]}`}</code>), or any
                            GeoJSON Geometry / Feature / FeatureCollection (Point, MultiPoint,
                            LineString, Polygon, MultiPolygon).
                        </li>
                        <li>
                            Or individual <strong>latitude</strong>, <strong>longitude</strong>, and
                            optional <strong>altitude</strong> metadata fields (numeric or string
                            values).
                        </li>
                        <li data-testid="map-note-raster">
                            A <strong>GeoTIFF or COG</strong> file whose header carries
                            georeferencing. With the extraction location option (
                            <code>EXTRACT_GEO_LOCATION</code>) on, the metadata pipeline writes its
                            footprint box, reprojected to WGS 84, as its <code>location</code>{" "}
                            metadata, unless the file already has a location, which is kept. There
                            is no box for a file with no georeferencing, a user-defined or
                            unrecognised coordinate system, or an extent that covers a pole, for a
                            converted <code>&lt;file&gt;.cog.tif</code> whose source sits beside it
                            (the source&apos;s box stands for both), or with the option off.{" "}
                            <strong>Show raster</strong> on a result draws the raster from the
                            file&apos;s own georeferencing tags, not from metadata.
                        </li>
                    </ul>
                </Box>
            )}

            {/* Pagination controls */}
            {pageCount > 1 && (
                <Box textAlign="center">
                    <Pagination
                        currentPageIndex={currentPage}
                        pagesCount={pageCount}
                        onChange={({ detail }) => handlePageChange(detail.currentPageIndex)}
                        ariaLabels={{
                            nextPageLabel: "Next page",
                            previousPageLabel: "Previous page",
                            pageLabel: (pageNumber) => `Page ${pageNumber} of ${pageCount}`,
                        }}
                    />
                </Box>
            )}

            {/* Map */}
            <Map
                ref={mapRef}
                // Flat map: the basemap style selects the globe, whose fit-to-bounds frames the wrong
                // place for results spread over the world or either side of longitude 180.
                projection="mercator"
                initialViewState={initialViewState}
                style={{ height: "70vh", width: "100%" }}
                mapStyle={mapStyleUrl}
                validateStyle={false}
                interactiveLayerIds={interactiveLayerIds}
                onClick={handleMapClick}
                onMouseEnter={handleMapMouseEnter}
                onMouseLeave={handleMapMouseLeave}
                onLoad={() => setMapLoaded(true)}
            >
                <NavigationControl position="bottom-right" showZoom showCompass={false} />

                {/* Render GeoJSON features (polygons, etc.). Each result gets a
                    deterministic color from a palette so multiple polygons are
                    visually distinct. Selected item still uses the highlight color
                    and a thicker outline so it stays foregrounded. */}
                {locationData
                    .filter((item) => item.type === "geojson" && item.geoJson)
                    .map((item) => {
                        const isSelected = selectedItem?.id === item.id;
                        const baseColor = colorForKey(item.id);
                        const fillColor = isSelected ? "#0972d3" : baseColor;
                        const lineColor = isSelected ? "#0972d3" : baseColor;
                        return (
                            <Source
                                key={item.id}
                                id={`geojson-source-${item.id}`}
                                type="geojson"
                                data={item.geoJson}
                            >
                                <Layer
                                    id={`geojson-fill-${item.id}`}
                                    type="fill"
                                    filter={FOOTPRINT_FILL_FILTER}
                                    paint={{
                                        "fill-color": fillColor,
                                        "fill-opacity": isSelected ? 0.45 : 0.3,
                                    }}
                                />
                                <Layer
                                    id={`geojson-outline-${item.id}`}
                                    type="line"
                                    filter={FOOTPRINT_LINE_FILTER}
                                    paint={{
                                        "line-color": lineColor,
                                        "line-width": isSelected ? 3 : 2,
                                    }}
                                />
                            </Source>
                        );
                    })}

                {/* The points of a GeoJSON result (a MultiPoint, or the points of a
                    GeometryCollection) get the marker a Point location gets; the fill and
                    outline layers above leave them out. A click opens the result's popup
                    at that point. */}
                {locationData
                    .filter((item) => item.type === "geojson" && item.geoJson)
                    .flatMap((item) =>
                        geoJsonPointCoordinates(item.geoJson).map(([lon, lat], index) => (
                            <Marker
                                key={`${item.id}-point-${index}`}
                                latitude={lat}
                                longitude={lon}
                                anchor="bottom"
                                onClick={(e) => {
                                    e.originalEvent.stopPropagation();
                                    setClickAnchor([lon, lat]);
                                    setSelectedItem(item);
                                }}
                            >
                                <div
                                    style={{
                                        width: `${MAP_MARKER_SIZE_PX}px`,
                                        height: `${MAP_MARKER_SIZE_PX}px`,
                                        cursor: "pointer",
                                    }}
                                >
                                    <svg
                                        viewBox={MAP_PIN_VIEW_BOX}
                                        width={MAP_MARKER_SIZE_PX}
                                        height={MAP_MARKER_SIZE_PX}
                                        style={{ display: "block" }}
                                        fill={selectedItem?.id === item.id ? "#0972d3" : "#d91515"}
                                        xmlns="http://www.w3.org/2000/svg"
                                    >
                                        <path d={MAP_PIN_PATH} />
                                    </svg>
                                </div>
                            </Marker>
                        ))
                    )}

                {/* Render point markers */}
                {locationData
                    .filter((item) => item.type === "point")
                    .map((item) => (
                        <Marker
                            key={item.id}
                            latitude={item.latitude!}
                            longitude={item.longitude!}
                            anchor="bottom"
                            onClick={(e) => {
                                e.originalEvent.stopPropagation();
                                setClickAnchor(null);
                                setSelectedItem(item);
                            }}
                        >
                            {/* No transform: anchor="bottom" already puts the bottom centre
                                of this element, the icon's tip, on the point (#1306) */}
                            <div
                                style={{
                                    width: `${MAP_MARKER_SIZE_PX}px`,
                                    height: `${MAP_MARKER_SIZE_PX}px`,
                                    cursor: "pointer",
                                }}
                            >
                                <svg
                                    viewBox={MAP_PIN_VIEW_BOX}
                                    width={MAP_MARKER_SIZE_PX}
                                    height={MAP_MARKER_SIZE_PX}
                                    style={{ display: "block" }}
                                    fill={selectedItem?.id === item.id ? "#0972d3" : "#d91515"}
                                    xmlns="http://www.w3.org/2000/svg"
                                >
                                    <path d={MAP_PIN_PATH} />
                                </svg>
                            </div>
                        </Marker>
                    ))}

                {/* Popup for the selected item — shown for both point markers and
                    polygon (GeoJSON) results. A polygon click anchors the popup at
                    the click. */}
                {selectedItem &&
                    (() => {
                        let popupLat: number | undefined;
                        let popupLon: number | undefined;
                        if (selectedItem.type === "point") {
                            popupLat = selectedItem.latitude;
                            popupLon = selectedItem.longitude;
                        } else if (selectedItem.type === "geojson") {
                            const anchor = computeGeoJsonPopupAnchor(selectedItem);
                            if (anchor) {
                                popupLon = anchor[0];
                                popupLat = anchor[1];
                            }
                        }
                        if (popupLat === undefined || popupLon === undefined) return null;

                        return (
                            // No fixed anchor: maplibre opens the popup on the side of the point
                            // where it fits inside the map, and moves it on every pan and zoom
                            // (utils/mapPopupPlacement.ts, #1303)
                            <Popup
                                latitude={popupLat}
                                longitude={popupLon}
                                padding={POPUP_PADDING}
                                offset={popupOffsetsFor(selectedItem.type)}
                                onClose={() => {
                                    setSelectedItem(null);
                                    setClickAnchor(null);
                                }}
                                closeButton={true}
                                closeOnClick={false}
                                maxWidth="400px"
                            >
                                <div
                                    style={{
                                        padding: "12px",
                                        minWidth: "300px",
                                        maxWidth: "400px",
                                        backgroundColor: "var(--vams-bg-primary, #ffffff)",
                                        color: "var(--vams-text-primary, #000716)",
                                        borderRadius: "8px",
                                    }}
                                >
                                    <SpaceBetween direction="vertical" size="s">
                                        {/* Preview thumbnail if enabled */}
                                        {state.showPreviewThumbnails && (
                                            <Box textAlign="center">
                                                <PreviewThumbnailCell
                                                    assetId={selectedItem.assetId}
                                                    databaseId={selectedItem.databaseId}
                                                    onOpenFullPreview={() => {}}
                                                    assetName={selectedItem.assetName}
                                                />
                                            </Box>
                                        )}

                                        {/* Heading row — for assets the asset name; for files the file path
                                            (so users immediately see what file they clicked). The metadata
                                            and explanation icons sit alongside. */}
                                        <Box>
                                            <Box variant="awsui-key-label">
                                                {selectedItem.rectype === "file"
                                                    ? "File"
                                                    : "Asset Name"}
                                            </Box>
                                            <SpaceBetween direction="horizontal" size="xs">
                                                <Box variant="h3">
                                                    <span
                                                        style={{
                                                            wordBreak: "break-all",
                                                            whiteSpace: "normal",
                                                        }}
                                                    >
                                                        {selectedItem.assetName}
                                                    </span>
                                                </Box>
                                                {selectedItem.explanation && (
                                                    <ExplanationPopover
                                                        explanation={selectedItem.explanation}
                                                    />
                                                )}
                                                {((selectedItem.metadata &&
                                                    selectedItem.metadata.length > 0) ||
                                                    (selectedItem.attributes &&
                                                        selectedItem.attributes.length > 0)) && (
                                                    <MetadataPopover
                                                        metadata={selectedItem.metadata || []}
                                                        attributes={selectedItem.attributes || []}
                                                    />
                                                )}
                                            </SpaceBetween>
                                        </Box>

                                        {/* Shape type indicator for GeoJSON results */}
                                        {selectedItem.type === "geojson" &&
                                            selectedItem.geoJson && (
                                                <Box>
                                                    <Box variant="awsui-key-label">Shape</Box>
                                                    <Box>
                                                        {(selectedItem.geoJson?.type === "Feature"
                                                            ? selectedItem.geoJson.geometry?.type
                                                            : selectedItem.geoJson?.type) ||
                                                            "Geometry"}
                                                    </Box>
                                                </Box>
                                            )}

                                        {/* Parent asset name (file results only). Links to the parent
                                            asset detail page so users can navigate up from the file. */}
                                        {selectedItem.rectype === "file" &&
                                            selectedItem.parentAssetName && (
                                                <Box>
                                                    <Box variant="awsui-key-label">Asset Name</Box>
                                                    <Link
                                                        href={`#/databases/${
                                                            selectedItem.databaseId
                                                        }/assets/${encodeURIComponent(
                                                            selectedItem.assetId
                                                        )}`}
                                                    >
                                                        {selectedItem.parentAssetName}
                                                    </Link>
                                                </Box>
                                            )}

                                        {/* File extension */}
                                        {selectedItem.rectype === "file" &&
                                            selectedItem.fileExt && (
                                                <Box>
                                                    <Box variant="awsui-key-label">Type</Box>
                                                    <Box>{selectedItem.fileExt}</Box>
                                                </Box>
                                            )}

                                        {/* File size */}
                                        {selectedItem.rectype === "file" &&
                                            selectedItem.fileSize !== undefined && (
                                                <Box>
                                                    <Box variant="awsui-key-label">Size</Box>
                                                    <Box>
                                                        {formatFileSizeForDisplay(
                                                            selectedItem.fileSize
                                                        )}
                                                    </Box>
                                                </Box>
                                            )}

                                        {/* Created / uploaded date */}
                                        {selectedItem.dateCreated && (
                                            <Box>
                                                <Box variant="awsui-key-label">Created</Box>
                                                <Box>
                                                    {(() => {
                                                        try {
                                                            return new Date(
                                                                selectedItem.dateCreated
                                                            ).toLocaleString();
                                                        } catch {
                                                            return selectedItem.dateCreated;
                                                        }
                                                    })()}
                                                </Box>
                                            </Box>
                                        )}

                                        {/* Database */}
                                        <Box>
                                            <Box variant="awsui-key-label">Database</Box>
                                            <Link
                                                href={`#/databases/${selectedItem.databaseId}/assets/`}
                                            >
                                                {selectedItem.databaseId}
                                            </Link>
                                        </Box>

                                        {/* Description */}
                                        {selectedItem.description && (
                                            <Box>
                                                <Box variant="awsui-key-label">Description</Box>
                                                <Box>{selectedItem.description}</Box>
                                            </Box>
                                        )}

                                        {/* Tags */}
                                        {selectedItem.tags && selectedItem.tags.length > 0 && (
                                            <Box>
                                                <Box variant="awsui-key-label">Tags</Box>
                                                <Box>{selectedItem.tags.join(", ")}</Box>
                                            </Box>
                                        )}

                                        {/* View Details Button. For file results we mirror the
                                            list-view file-path link: encode the file path in both
                                            the href (`?filePath=`) and the router state. The href
                                            is what right-click → "Open in new tab" copies, so it
                                            must carry the path so a fresh page load lands on the
                                            correct file inside the file manager. */}
                                        {/* Overlay the file's raster on this map (GeoTIFF / COG). Access is
                                            decided by the download route when the raster is requested. */}
                                        {canShowRaster(selectedItem) && (
                                            <Button
                                                iconName="location-pin"
                                                fullWidth
                                                onClick={() =>
                                                    requestRaster(
                                                        selectedItem,
                                                        shownRasters.has(rasterKeyOf(selectedItem))
                                                            ? "hide"
                                                            : "show"
                                                    )
                                                }
                                                data-testid="search-map-show-raster"
                                            >
                                                {shownRasters.has(rasterKeyOf(selectedItem))
                                                    ? "Hide raster"
                                                    : "Show raster"}
                                            </Button>
                                        )}

                                        {selectedItem.rectype === "file" ? (
                                            (() => {
                                                const filePathQuery = selectedItem.fileKey
                                                    ? `?filePath=${encodeURIComponent(
                                                          selectedItem.fileKey
                                                      )}`
                                                    : "";
                                                return (
                                                    <Link
                                                        href={`#/databases/${
                                                            selectedItem.databaseId
                                                        }/assets/${encodeURIComponent(
                                                            selectedItem.assetId
                                                        )}${filePathQuery}`}
                                                        onFollow={(event) => {
                                                            event.preventDefault();
                                                            navigate(
                                                                `/databases/${
                                                                    selectedItem.databaseId
                                                                }/assets/${encodeURIComponent(
                                                                    selectedItem.assetId
                                                                )}${filePathQuery}`,
                                                                {
                                                                    state: {
                                                                        filePathToNavigate:
                                                                            selectedItem.fileKey,
                                                                    },
                                                                }
                                                            );
                                                        }}
                                                    >
                                                        <Button variant="primary" fullWidth>
                                                            View Asset File Details
                                                        </Button>
                                                    </Link>
                                                );
                                            })()
                                        ) : (
                                            <Link
                                                href={`#/databases/${
                                                    selectedItem.databaseId
                                                }/assets/${encodeURIComponent(
                                                    selectedItem.assetId
                                                )}`}
                                            >
                                                <Button variant="primary" fullWidth>
                                                    View Asset Details
                                                </Button>
                                            </Link>
                                        )}
                                    </SpaceBetween>
                                </div>
                            </Popup>
                        );
                    })()}
            </Map>

            {rasterRequests.length > 0 && (
                <React.Suspense fallback={null}>
                    <SearchRasterLayers
                        map={mapLoaded ? (mapRef.current?.getMap() as any) ?? null : null}
                        requests={rasterRequests}
                        onShownChange={setShownRasters}
                        hidden={!showRasterFiles}
                    />
                </React.Suspense>
            )}

            {/* Informational note about location requirements */}
            <Box variant="p" color="text-body-secondary">
                <Icon name="status-info" /> <strong>Note:</strong> Results appear on the map if they
                have a {`"location"`} metadata field (LLA, GeoPoint, or GeoJSON — Point, MultiPoint,
                LineString, Polygon, MultiPolygon) or separate {`"latitude"`}, {`"longitude"`}, and
                optional {`"altitude"`} metadata fields (numeric or string values).
            </Box>
        </SpaceBetween>
    );
}

export default SearchPageMapView;
