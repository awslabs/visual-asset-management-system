/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Databases table's Asset Location (#3309) is where a new asset of the database is written, as the
 * backend derives it (`assetLocations.derive_location`): `normalize_base_prefix(baseAssetsPrefix)` (every
 * leading and trailing `/` dropped, one trailing `/` added, "" for the bucket root), then `{assetId}/` or
 * `{databaseId}/{assetId}/` with the database's id. The web keeps `{assetId}` as the placeholder, and
 * shows nothing for a layout it does not know rather than guess one.
 */

import { normalizeBasePrefix, resolveAssetLocation } from "./bucketRegistrations";
import { LAYOUT_ASSET, LAYOUT_DATABASE_ASSET } from "./constants";

describe("normalizeBasePrefix mirrors the backend's canonical prefix", () => {
    it.each([
        ["aba", "aba/"],
        ["aba/", "aba/"],
        ["/aba", "aba/"],
        ["/aba/", "aba/"],
        ["//aba//", "aba/"],
        ["a/b", "a/b/"],
        ["/a/b/", "a/b/"],
        ["/", ""],
        ["//", ""],
        ["", ""],
        [null, ""],
        [undefined, ""],
    ])("reads %p as %p", (prefix, canonical) => {
        expect(normalizeBasePrefix(prefix)).toBe(canonical);
    });
});

describe("resolveAssetLocation", () => {
    it.each(["/aba", "aba", "aba/", "/aba/"])(
        "resolves the prefix %p with the {databaseId}/{assetId} layout on the database test",
        (prefix) => {
            expect(resolveAssetLocation(prefix, LAYOUT_DATABASE_ASSET, "test")).toBe(
                "aba/test/{assetId}/"
            );
        }
    );

    it.each(["/", "//", "", null, undefined])(
        "resolves the bucket root %p with the {databaseId}/{assetId} layout",
        (prefix) => {
            expect(resolveAssetLocation(prefix, LAYOUT_DATABASE_ASSET, "test")).toBe(
                "test/{assetId}/"
            );
        }
    );

    it("resolves a prefix with the {assetId} layout, whatever the database", () => {
        expect(resolveAssetLocation("cfg/", LAYOUT_ASSET, "test")).toBe("cfg/{assetId}/");
        expect(resolveAssetLocation("cfg/", LAYOUT_ASSET, "other")).toBe("cfg/{assetId}/");
        expect(resolveAssetLocation("/", LAYOUT_ASSET, "test")).toBe("{assetId}/");
        expect(resolveAssetLocation(undefined, LAYOUT_ASSET, "test")).toBe("{assetId}/");
    });

    it("keeps a nested prefix whole", () => {
        expect(resolveAssetLocation("/a/b/", LAYOUT_DATABASE_ASSET, "test")).toBe(
            "a/b/test/{assetId}/"
        );
    });

    it.each(["my-db_01", "db-with-dashes", "db_with_underscores"])(
        "puts the database id %p into the layout as it is",
        (databaseId) => {
            expect(resolveAssetLocation("aba/", LAYOUT_DATABASE_ASSET, databaseId)).toBe(
                `aba/${databaseId}/{assetId}/`
            );
        }
    );

    it.each([null, undefined])(
        "shows nothing when the API answers no layout (%p: no bucket, or a server before 2.8.0)",
        (layout) => {
            expect(resolveAssetLocation("aba/", layout, "test")).toBeNull();
            expect(resolveAssetLocation(undefined, layout, "test")).toBeNull();
        }
    );

    it.each(["", "{databaseId}", "{assetId}/{databaseId}", "{assetId}/", "custom"])(
        "shows nothing for the layout %p it does not know",
        (layout) => {
            expect(resolveAssetLocation("aba/", layout, "test")).toBeNull();
        }
    );

    it("shows nothing for a {databaseId}/{assetId} layout without a database id", () => {
        expect(resolveAssetLocation("aba/", LAYOUT_DATABASE_ASSET, "")).toBeNull();
        expect(resolveAssetLocation("aba/", LAYOUT_DATABASE_ASSET, null)).toBeNull();
    });

    it("never starts with a / and always ends with one", () => {
        for (const prefix of ["/aba", "/", "aba"]) {
            for (const layout of [LAYOUT_ASSET, LAYOUT_DATABASE_ASSET]) {
                const location = resolveAssetLocation(prefix, layout, "test") as string;
                expect(location.startsWith("/")).toBe(false);
                expect(location.endsWith("/")).toBe(true);
            }
        }
    });
});
