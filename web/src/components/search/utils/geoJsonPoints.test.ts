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
    MAX_GEOJSON_NESTING_DEPTH,
    MAX_POINT_MARKERS_PER_PAGE,
    geoJsonPointCoordinates,
    pagePointMarkers,
} from "./geoJsonPoints";
import { extractLocationData } from "./locationUtils";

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

    it("leaves out a position outside the longitude and latitude range, as the indexer does", () => {
        expect(
            geoJsonPointCoordinates({
                type: "MultiPoint",
                coordinates: [
                    [0, 95],
                    [200, 0],
                    [0, -90.5],
                    [-180.5, 0],
                    [180, 90],
                    [-180, -90],
                ],
            })
        ).toEqual([
            [180, 90],
            [-180, -90],
        ]);
        expect(geoJsonPointCoordinates({ type: "Point", coordinates: [0, 95] })).toEqual([]);
        expect(geoJsonPointCoordinates({ type: "Point", coordinates: [200, 0] })).toEqual([]);
    });

    it("returns at most the limit it is given", () => {
        expect(geoJsonPointCoordinates(MULTIPOINT, 2)).toEqual(MULTIPOINT.coordinates.slice(0, 2));
        expect(
            geoJsonPointCoordinates(
                { type: "GeometryCollection", geometries: [MULTIPOINT, MULTIPOINT] },
                4
            )
        ).toHaveLength(4);
    });

    it("reads a point at the deepest level the backend accepts and none below it", () => {
        const nest = (levels: number) => {
            let value: any = { type: "Point", coordinates: [1, 2] };
            for (let i = 1; i < levels; i++) {
                value = { type: "GeometryCollection", geometries: [value] };
            }
            return value;
        };
        expect(MAX_GEOJSON_NESTING_DEPTH).toBe(32);
        expect(geoJsonPointCoordinates(nest(MAX_GEOJSON_NESTING_DEPTH))).toEqual([[1, 2]]);
        expect(geoJsonPointCoordinates(nest(MAX_GEOJSON_NESTING_DEPTH + 1))).toEqual([]);
        expect(() => geoJsonPointCoordinates(nest(200000))).not.toThrow();
    });

    it("does not count a Feature or a FeatureCollection as a nesting level", () => {
        const nest = (levels: number) => {
            let value: any = { type: "Point", coordinates: [1, 2] };
            for (let i = 1; i < levels; i++) {
                value = { type: "GeometryCollection", geometries: [value] };
            }
            return value;
        };
        const deepest = nest(MAX_GEOJSON_NESTING_DEPTH);
        const asFeature = extractLocationData({ geo_MD_location: deepest });
        expect(asFeature?.type).toBe("geojson");
        expect(geoJsonPointCoordinates(asFeature?.geoJson)).toEqual([[1, 2]]);
        const collection = {
            type: "FeatureCollection",
            features: [{ type: "Feature", geometry: deepest, properties: {} }],
        };
        expect(geoJsonPointCoordinates(collection)).toEqual([[1, 2]]);
        expect(
            geoJsonPointCoordinates({
                type: "Feature",
                geometry: nest(MAX_GEOJSON_NESTING_DEPTH + 1),
                properties: {},
            })
        ).toEqual([]);
    });

    it("stops reading Features wrapped inside Features", () => {
        let value: any = { type: "Point", coordinates: [1, 2] };
        for (let i = 0; i < 3; i++) value = { type: "Feature", geometry: value, properties: {} };
        expect(geoJsonPointCoordinates(value)).toEqual([]);
        for (let i = 0; i < 200000; i++) value = { type: "Feature", geometry: value };
        expect(() => geoJsonPointCoordinates(value)).not.toThrow();
    });
});

describe("pagePointMarkers", () => {
    const manyPoints = (count: number) => ({
        type: "MultiPoint",
        coordinates: Array.from({ length: count }, (_, i) => [i / 1000, 0]),
    });

    it("lists each result's points with the result and the point's place in it", () => {
        const a = { id: "a", geoJson: MULTIPOINT };
        const b = { id: "b", geoJson: { type: "Point", coordinates: [5, 6] } };
        const markers = pagePointMarkers([a, { id: "area", geoJson: SQUARE }, b]);
        expect(markers.map((m) => [m.item.id, m.index, m.longitude, m.latitude])).toEqual([
            ["a", 0, -122.4, 37.8],
            ["a", 1, -122.27, 37.8],
            ["a", 2, -122.33, 37.7],
            ["b", 0, 5, 6],
        ]);
    });

    it("draws exactly the cap for one location with more points than the cap", () => {
        expect(MAX_POINT_MARKERS_PER_PAGE).toBe(1000);
        const markers = pagePointMarkers([{ id: "big", geoJson: manyPoints(1500) }]);
        expect(markers).toHaveLength(MAX_POINT_MARKERS_PER_PAGE);
        expect(markers[999].index).toBe(999);
    });

    it("applies the cap across the results of the page, not to each result", () => {
        const markers = pagePointMarkers([
            { id: "a", geoJson: manyPoints(600) },
            { id: "b", geoJson: manyPoints(600) },
            { id: "c", geoJson: manyPoints(600) },
        ]);
        expect(markers).toHaveLength(MAX_POINT_MARKERS_PER_PAGE);
        expect(markers.filter((m) => m.item.id === "b")).toHaveLength(400);
        expect(markers.filter((m) => m.item.id === "c")).toHaveLength(0);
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
