/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { MAX_MAP_LATITUDE, clampMapLatitude, isValidLatLon, validPoint } from "./coordinates";
import { extractLocationData } from "./locationUtils";
import { locationDataBounds } from "./mapBounds";

describe("coordinate validation", () => {
    it("accepts values on the range edges and numeric strings", () => {
        expect(validPoint(90, 180)).toEqual({ latitude: 90, longitude: 180 });
        expect(validPoint("-90", "-180")).toEqual({ latitude: -90, longitude: -180 });
    });

    it("rejects out-of-range, non-finite and non-numeric values", () => {
        for (const [lat, lon] of [
            [90.1, 0],
            [-91, 0],
            [0, 181],
            [NaN, 0],
            [0, Infinity],
            ["x", 0],
            [null, 0],
            ["", 0],
        ]) {
            expect(isValidLatLon(lat, lon)).toBe(false);
            expect(validPoint(lat, lon)).toBeNull();
        }
    });

    it("limits a latitude to what the flat map can draw", () => {
        expect(clampMapLatitude(90)).toBe(MAX_MAP_LATITUDE);
        expect(clampMapLatitude(-90)).toBe(-MAX_MAP_LATITUDE);
        expect(clampMapLatitude(10)).toBe(10);
    });
});

describe("extractLocationData range checks", () => {
    it("ignores a stored GeoJSON point with an out-of-range latitude", () => {
        expect(
            extractLocationData({
                MD_: { location: JSON.stringify({ type: "Point", coordinates: [10, 200] }) },
            })
        ).toBeNull();
        expect(
            extractLocationData({
                MD_: {
                    location: JSON.stringify({
                        type: "Feature",
                        geometry: { type: "Point", coordinates: [10, -95] },
                    }),
                },
            })
        ).toBeNull();
        expect(
            extractLocationData({ geo_MD_location: { type: "Point", coordinates: [10, 95] } })
        ).toBeNull();
    });

    it("keeps a valid point and a point exactly at a pole", () => {
        expect(
            extractLocationData({ geo_MD_location: { type: "Point", coordinates: [10, 90] } })
        ).toEqual({ type: "point", latitude: 90, longitude: 10 });
    });
});

describe("locationDataBounds at the poles", () => {
    const within = (bounds: any) => {
        for (const lat of [bounds[0][1], bounds[1][1]]) {
            expect(Math.abs(lat)).toBeLessThanOrEqual(MAX_MAP_LATITUDE);
        }
    };

    it("keeps a point at 90 and -90 inside the drawable latitudes", () => {
        within(locationDataBounds([{ type: "point", latitude: 90, longitude: 0 }]));
        within(locationDataBounds([{ type: "point", latitude: -90, longitude: 0 }]));
    });

    it("keeps shape vertices at a pole inside the drawable latitudes and skips non-finite ones", () => {
        const bounds = locationDataBounds([
            {
                type: "geojson",
                geoJson: {
                    type: "Polygon",
                    coordinates: [
                        [
                            [0, 89],
                            [10, 90],
                            [10, 120],
                            [0, NaN],
                        ],
                    ],
                },
            },
        ]);
        expect(bounds).not.toBeNull();
        within(bounds);
    });
});
