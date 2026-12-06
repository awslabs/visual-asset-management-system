/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * How the Search map draws the parts of a GeoJSON location by geometry type (#2324).
 *
 * MapLibre does not skip point features in a `fill` or a `line` layer: it reads a MultiPoint's
 * coordinates as one ring, so a layer without a geometry filter fills and outlines the points as a
 * shape. The two layer filters below keep each layer to the geometry it is for, and
 * `geoJsonPointCoordinates` lists the points, which the map draws as markers.
 */

/** The fill layer draws areas only: Polygon and MultiPolygon. */
export const FOOTPRINT_FILL_FILTER: any = ["==", "$type", "Polygon"];

/** The outline layer draws lines and the edges of areas, never a list of points. */
export const FOOTPRINT_LINE_FILTER: any = ["in", "$type", "LineString", "Polygon"];

/**
 * The most point markers the Search map draws for one page of results.
 * shortcut: each point is one DOM marker, and tens of thousands of them make every pan slow, so the
 * points after the first 1,000 on a page are not drawn. If large point lists become common, draw
 * the points in a `circle` layer filtered to `$type` Point in the result's source instead.
 */
export const MAX_POINT_MARKERS_PER_PAGE = 1000;

/**
 * How deep a GeoJSON value is read for points, the depth the backend accepts for a location
 * (`MAX_GEOJSON_NESTING_DEPTH` in `backend/backend/models/metadata.py`). Deeper parts are not read,
 * so a deeply nested value cannot exhaust the stack. As in the backend, only GeometryCollection
 * levels count: a Feature, or a Feature inside a FeatureCollection, does not.
 */
export const MAX_GEOJSON_NESTING_DEPTH = 32;

/**
 * The most Feature and FeatureCollection wrappers read around a geometry. A valid value has at most
 * two (a FeatureCollection, then a Feature), so deeper wrapping is not read and cannot exhaust the
 * stack either.
 */
const MAX_FEATURE_WRAPPERS = 2;

/**
 * Two finite numbers in the WGS84 range, the rule the indexer applies (`_is_valid_lon_lat` in
 * `backend/backend/common/indexing/geoLocation.py`). MapLibre refuses a latitude outside -90 to 90
 * when a marker is placed, so a position out of range never becomes a marker.
 */
const isPosition = (value: any): value is [number, number] =>
    Array.isArray(value) &&
    typeof value[0] === "number" &&
    typeof value[1] === "number" &&
    Number.isFinite(value[0]) &&
    Number.isFinite(value[1]) &&
    value[0] >= -180 &&
    value[0] <= 180 &&
    value[1] >= -90 &&
    value[1] <= 90;

/**
 * Every point of a GeoJSON value as [longitude, latitude], in document order: a Point, each position
 * of a MultiPoint, and the points inside a GeometryCollection, a Feature or a FeatureCollection. The
 * vertices of lines and polygons are not points. A position that is not two finite numbers, or is
 * outside the longitude and latitude range, is left out, and so is anything nested deeper than
 * `MAX_GEOJSON_NESTING_DEPTH`. At most `limit` points are returned.
 */
export function geoJsonPointCoordinates(
    geoJson: any,
    limit: number = Number.POSITIVE_INFINITY
): Array<[number, number]> {
    const points: Array<[number, number]> = [];
    const walk = (value: any, depth: number, wrappers: number): void => {
        if (!value || typeof value !== "object") return;
        if (depth > MAX_GEOJSON_NESTING_DEPTH || wrappers > MAX_FEATURE_WRAPPERS) return;
        if (points.length >= limit) return;
        switch (value.type) {
            case "Point":
                if (isPosition(value.coordinates)) {
                    points.push([value.coordinates[0], value.coordinates[1]]);
                }
                break;
            case "MultiPoint":
                if (Array.isArray(value.coordinates)) {
                    for (const position of value.coordinates) {
                        if (points.length >= limit) break;
                        if (isPosition(position)) points.push([position[0], position[1]]);
                    }
                }
                break;
            case "GeometryCollection":
                if (Array.isArray(value.geometries)) {
                    for (const geometry of value.geometries) walk(geometry, depth + 1, wrappers);
                }
                break;
            case "Feature":
                walk(value.geometry, depth, wrappers + 1);
                break;
            case "FeatureCollection":
                if (Array.isArray(value.features)) {
                    for (const feature of value.features) walk(feature, depth, wrappers + 1);
                }
                break;
            default:
                break;
        }
    };
    walk(geoJson, 1, 0);
    return points;
}

/** One point marker of the Search map: the result it belongs to and where it goes. */
export interface PointMarker<T> {
    item: T;
    longitude: number;
    latitude: number;
    /** The point's place among its own result's points. */
    index: number;
}

/**
 * The point markers of one page of results, in result order, capped at `limit` across the whole
 * page (`MAX_POINT_MARKERS_PER_PAGE` by default).
 */
export function pagePointMarkers<T extends { geoJson?: any }>(
    items: T[],
    limit: number = MAX_POINT_MARKERS_PER_PAGE
): Array<PointMarker<T>> {
    const markers: Array<PointMarker<T>> = [];
    for (const item of items) {
        if (markers.length >= limit) break;
        geoJsonPointCoordinates(item.geoJson, limit - markers.length).forEach(
            ([longitude, latitude], index) => markers.push({ item, longitude, latitude, index })
        );
    }
    return markers;
}
