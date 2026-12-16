/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The largest latitude handed to the map when framing results. At exactly 90 the flat projection has
 * no finite position and the padded box would pass 90, which the map refuses, so the box stops just short.
 */
export const MAX_MAP_LATITUDE = 89.99;

const toNumber = (value: unknown): number => {
    if (typeof value === "number") return value;
    if (typeof value === "string" && value.trim() !== "") return Number(value);
    return NaN;
};

/** True when both values are finite numbers inside the WGS84 ranges (latitude -90..90, longitude -180..180). */
export function isValidLatLon(latitude: unknown, longitude: unknown): boolean {
    const lat = toNumber(latitude);
    const lon = toNumber(longitude);
    return (
        Number.isFinite(lat) &&
        Number.isFinite(lon) &&
        lat >= -90 &&
        lat <= 90 &&
        lon >= -180 &&
        lon <= 180
    );
}

/**
 * The one check for a point read from a stored location. Accepts numbers and numeric strings, and
 * returns null for anything that is not finite or is outside the WGS84 ranges.
 */
export function validPoint(
    latitude: unknown,
    longitude: unknown
): { latitude: number; longitude: number } | null {
    if (!isValidLatLon(latitude, longitude)) return null;
    return { latitude: toNumber(latitude), longitude: toNumber(longitude) };
}

/** Limits a latitude to the range the flat map can draw. */
export function clampMapLatitude(latitude: number): number {
    return Math.max(-MAX_MAP_LATITUDE, Math.min(MAX_MAP_LATITUDE, latitude));
}
