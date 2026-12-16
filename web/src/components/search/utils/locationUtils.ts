/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { validPoint } from "./coordinates";

export interface LocationData {
    type: "point" | "geojson";
    // For points
    latitude?: number;
    longitude?: number;
    // For GeoJSON
    geoJson?: any;
}

/**
 * Extract location data from a search result item.
 * Priority order:
 *   1. geo_MD_location (GeoJSON shape derived by the backend indexer)
 *   2. MD_.location field (legacy)
 *   3. MD_.latitude / MD_.longitude (legacy)
 */
export const extractLocationData = (item: any): LocationData | null => {
    try {
        // Priority 1: geo_MD_location is a server-side GeoJSON geometry produced by
        // the indexer. It always wins over legacy metadata-derived sources.
        const geoLoc = item?.geo_MD_location;
        if (geoLoc && typeof geoLoc === "object") {
            if (geoLoc.type === "Point" && Array.isArray(geoLoc.coordinates)) {
                const [lon, lat] = geoLoc.coordinates;
                const point = validPoint(lat, lon);
                if (point) return { type: "point", ...point };
            }
            if (geoLoc.type && geoLoc.type !== "Point") {
                return {
                    type: "geojson",
                    geoJson:
                        geoLoc.type === "Feature"
                            ? geoLoc
                            : { type: "Feature", geometry: geoLoc, properties: {} },
                };
            }
        }

        // Check if MD_ exists as an object (legacy format)
        if (item.MD_ && typeof item.MD_ === "object" && !Array.isArray(item.MD_)) {
            const md = item.MD_;

            // Priority 1: Check for 'location' field in MD_ object (case-insensitive)
            // This field should contain a JSON object with longitude, latitude, and optionally altitude
            let locationField: any;
            Object.keys(md).forEach((key) => {
                if (key.toLowerCase() === "location") {
                    locationField = md[key];
                }
            });

            if (locationField) {
                try {
                    const locationData =
                        typeof locationField === "string"
                            ? JSON.parse(locationField)
                            : locationField;

                    // Check if it has longitude and latitude properties (case-insensitive)
                    // Support both full names (longitude/latitude) and LLA format (long/lat)
                    let lon: any;
                    let lat: any;

                    Object.keys(locationData).forEach((key) => {
                        const keyLower = key.toLowerCase();
                        if (keyLower === "latitude" || keyLower === "lat") {
                            lat = locationData[key];
                        }
                        if (keyLower === "longitude" || keyLower === "lon" || keyLower === "long") {
                            lon = locationData[key];
                        }
                    });

                    if (lon !== undefined && lat !== undefined) {
                        const point = validPoint(
                            typeof lat === "number" ? lat : parseFloat(lat),
                            typeof lon === "number" ? lon : parseFloat(lon)
                        );
                        if (point) return { type: "point", ...point };
                    }

                    // Check if location is GeoJSON
                    if (locationData.type) {
                        // If it's a GeoJSON Point, extract coordinates
                        if (
                            locationData.type === "Point" &&
                            Array.isArray(locationData.coordinates)
                        ) {
                            const [lon, lat] = locationData.coordinates;
                            const point = validPoint(lat, lon);
                            if (point) return { type: "point", ...point };
                        }

                        // If it's a Feature with Point geometry
                        if (
                            locationData.type === "Feature" &&
                            locationData.geometry?.type === "Point"
                        ) {
                            const [lon, lat] = locationData.geometry.coordinates;
                            const point = validPoint(lat, lon);
                            if (point) return { type: "point", ...point };
                        }

                        // For any other GeoJSON (Polygon, MultiPolygon, etc.), pass it through
                        // (a Point or a Feature holding a Point was handled above and is dropped when invalid)
                        if (
                            (locationData.type === "Feature" &&
                                locationData.geometry?.type !== "Point") ||
                            locationData.type === "Polygon" ||
                            locationData.type === "MultiPolygon"
                        ) {
                            return { type: "geojson", geoJson: locationData };
                        }
                    }
                } catch (parseError) {
                    console.warn("Error parsing location field from MD_:", parseError);
                    // Continue to fallback methods
                }
            }

            // Priority 2: Check for latitude/longitude fields in MD_ object (case-insensitive)
            let latValue: any;
            let lonValue: any;

            Object.keys(md).forEach((key) => {
                const keyLower = key.toLowerCase();
                if (keyLower === "latitude" || keyLower === "lat") latValue = md[key];
                if (keyLower === "longitude" || keyLower === "lon" || keyLower === "long")
                    lonValue = md[key];
            });

            if (latValue !== undefined && lonValue !== undefined) {
                const point = validPoint(
                    typeof latValue === "number" ? latValue : parseFloat(latValue),
                    typeof lonValue === "number" ? lonValue : parseFloat(lonValue)
                );
                if (point) return { type: "point", ...point };
            }
        }

        return null;
    } catch (error) {
        console.warn("Error extracting location data:", error);
        return null;
    }
};
