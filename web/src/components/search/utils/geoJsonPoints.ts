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

const isPosition = (value: any): value is [number, number] =>
    Array.isArray(value) &&
    typeof value[0] === "number" &&
    typeof value[1] === "number" &&
    Number.isFinite(value[0]) &&
    Number.isFinite(value[1]);

/**
 * Every point of a GeoJSON value as [longitude, latitude], in document order: a Point, each position
 * of a MultiPoint, and the points inside a GeometryCollection, a Feature or a FeatureCollection. The
 * vertices of lines and polygons are not points. A position that is not two finite numbers is left out.
 */
export function geoJsonPointCoordinates(geoJson: any): Array<[number, number]> {
    const points: Array<[number, number]> = [];
    const walk = (value: any): void => {
        if (!value || typeof value !== "object") return;
        switch (value.type) {
            case "Point":
                if (isPosition(value.coordinates)) {
                    points.push([value.coordinates[0], value.coordinates[1]]);
                }
                break;
            case "MultiPoint":
                if (Array.isArray(value.coordinates)) {
                    for (const position of value.coordinates) {
                        if (isPosition(position)) points.push([position[0], position[1]]);
                    }
                }
                break;
            case "GeometryCollection":
                if (Array.isArray(value.geometries)) value.geometries.forEach(walk);
                break;
            case "Feature":
                walk(value.geometry);
                break;
            case "FeatureCollection":
                if (Array.isArray(value.features)) value.features.forEach(walk);
                break;
            default:
                break;
        }
    };
    walk(geoJson);
    return points;
}
