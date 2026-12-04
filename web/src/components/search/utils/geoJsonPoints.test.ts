/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Search map draws the points of a GeoJSON location as markers and keeps its fill and outline
 * layers to areas and lines (#2324). Without the layer filters MapLibre fills a MultiPoint's
 * coordinates as one ring.
 */
import {
    FOOTPRINT_FILL_FILTER,
    FOOTPRINT_LINE_FILTER,
    geoJsonPointCoordinates,
} from "./geoJsonPoints";

const MULTIPOINT = {
    type: "MultiPoint",
    coordinates: [
        [-122.4, 37.8],
        [-122.27, 37.8],
        [-122.33, 37.7],
    ],
};
const SQUARE = {
    type: "Polygon",
    coordinates: [
        [
            [0, 0],
            [1, 0],
            [1, 1],
            [0, 1],
            [0, 0],
        ],
    ],
};

describe("geoJsonPointCoordinates", () => {
    it("lists each position of a MultiPoint, in order", () => {
        expect(geoJsonPointCoordinates(MULTIPOINT)).toEqual(MULTIPOINT.coordinates);
    });

    it("reads a MultiPoint wrapped in a Feature, as the map view holds it", () => {
        expect(
            geoJsonPointCoordinates({ type: "Feature", geometry: MULTIPOINT, properties: {} })
        ).toEqual(MULTIPOINT.coordinates);
    });

    it("lists the points of a GeometryCollection and of a FeatureCollection, not the other shapes", () => {
        const collection = {
            type: "GeometryCollection",
            geometries: [SQUARE, { type: "Point", coordinates: [5, 6, 100] }, MULTIPOINT],
        };
        expect(geoJsonPointCoordinates(collection)).toEqual([[5, 6], ...MULTIPOINT.coordinates]);
        expect(
            geoJsonPointCoordinates({
                type: "FeatureCollection",
                features: [
                    { type: "Feature", geometry: SQUARE, properties: {} },
                    { type: "Feature", geometry: { type: "Point", coordinates: [7, 8] } },
                ],
            })
        ).toEqual([[7, 8]]);
    });

    it("returns no point for lines and polygons, whose vertices are not points", () => {
        expect(geoJsonPointCoordinates(SQUARE)).toEqual([]);
        expect(
            geoJsonPointCoordinates({
                type: "LineString",
                coordinates: [
                    [0, 0],
                    [1, 1],
                ],
            })
        ).toEqual([]);
        expect(
            geoJsonPointCoordinates({ type: "MultiPolygon", coordinates: [SQUARE.coordinates] })
        ).toEqual([]);
    });

    it("leaves out a position that is not two finite numbers", () => {
        expect(
            geoJsonPointCoordinates({
                type: "MultiPoint",
                coordinates: [[1, 2], ["3", 4], [NaN, 5], [6], null, [7, 8]],
            })
        ).toEqual([
            [1, 2],
            [7, 8],
        ]);
        expect(geoJsonPointCoordinates(null)).toEqual([]);
        expect(geoJsonPointCoordinates({ type: "MultiPoint" })).toEqual([]);
    });
});

describe("footprint layer filters", () => {
    it("fills areas only", () => {
        expect(FOOTPRINT_FILL_FILTER).toEqual(["==", "$type", "Polygon"]);
    });

    it("outlines lines and areas, never points", () => {
        expect(FOOTPRINT_LINE_FILTER).toEqual(["in", "$type", "LineString", "Polygon"]);
        expect(FOOTPRINT_LINE_FILTER).not.toContain("Point");
    });
});
