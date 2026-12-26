/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Test data: what `GET /auth/routes/api/allowed` lists, for the routes the database, asset, search,
 * subscription and API key controls gate their actions on, to a role built from each shipped permission template
 * (`documentation/permissionsTemplates/`). The backend test
 * `backend/tests/handlers/auth/test_permission_templates_web_action_routes.py` checks the same
 * outcomes against the real templates and Casbin evaluation, so this file and the templates move
 * together.
 */

interface ListedRoute {
    path: string;
    methods: string[];
    category: string;
}

const route = (path: string, methods: string[], category = "test"): ListedRoute => ({
    path,
    methods,
    category,
});

/** A role from the `database-readonly` template: reads only, on these routes. */
export const DATABASE_READONLY_ROUTES: ListedRoute[] = [
    route("/database", ["GET"]),
    route("/database/{databaseId}", ["GET"]),
    route("/assets", ["GET"]),
    route("/database/{databaseId}/assets/{assetId}", ["GET"]),
    route("/database/{databaseId}/assets/{assetId}/download", ["POST"]),
    route("/database/{databaseId}/assets/{assetId}/getVersion/{assetVersionId}", ["GET"]),
    route("/database/{databaseId}/assets/{assetId}/metadata", ["GET"]),
    route("/database/{databaseId}/assets/{assetId}/metadata/file", ["GET"]),
    route("/asset-links/{assetLinkId}/metadata", ["GET"]),
    route("/database/{databaseId}/metadata", ["GET"]),
    route("/auth/user/api-keys", ["GET"]),
    route("/auth/user/api-keys/{apiKeyId}", ["GET"]),
    // Unsubscribing yourself only: the template holds no POST /subscriptions.
    route("/subscriptions", ["GET"]),
    route("/unsubscribe", ["DELETE"]),
    // Usage metrics and favorites: reads, and the caller's own favorite mark.
    route("/favorites", ["GET"]),
    route("/database/{databaseId}/assets/{assetId}/favorite", ["PUT", "DELETE"]),
    route("/database/{databaseId}/assets/{assetId}/metrics", ["GET"]),
    route("/database/{databaseId}/assets/{assetId}/metrics/files", ["GET"]),
];

/** A role from the `database-user` template: creates, uploads, archives and edits metadata. */
export const DATABASE_USER_ROUTES: ListedRoute[] = [
    route("/database", ["GET"]),
    route("/database/{databaseId}", ["GET"]),
    route("/assets", ["GET", "POST"]),
    route("/uploads", ["POST"]),
    route("/database/{databaseId}/assets/{assetId}", ["GET"]),
    route("/database/{databaseId}/assets/{assetId}/createFolder", ["POST"]),
    route("/database/{databaseId}/assets/{assetId}/unarchiveFile", ["POST"]),
    route("/database/{databaseId}/assets/{assetId}/createVersion", ["POST"]),
    route("/database/{databaseId}/assets/{assetId}/revertAssetVersion/{assetVersionId}", ["POST"]),
    route("/database/{databaseId}/assets/{assetId}/download", ["POST"]),
    route("/database/{databaseId}/assets/{assetId}/getVersion/{assetVersionId}", ["GET"]),
    // PUT (a version's Edit) is granted for the role's own database only, which this listing
    // cannot report; the asset page's listing, scoped to the asset's database, does.
    route("/database/{databaseId}/assets/{assetId}/assetversions/{assetVersionId}/archive", [
        "POST",
    ]),
    route("/database/{databaseId}/assets/{assetId}/assetversions/{assetVersionId}/unarchive", [
        "POST",
    ]),
    route("/database/{databaseId}/assets/{assetId}/archiveAsset", ["DELETE"]),
    // Archives files (a file's preview delete); the asset preview's deleteAssetPreview is not granted.
    route("/database/{databaseId}/assets/{assetId}/archiveFile", ["DELETE"]),
    route("/database/{databaseId}/assets/{assetId}/moveFile", ["POST"]),
    route("/database/{databaseId}/assets/{assetId}/copyFile", ["POST"]),
    route("/database/{databaseId}/assets/{assetId}/metadata", ["GET", "POST"]),
    route("/database/{databaseId}/assets/{assetId}/metadata/file", ["GET", "POST"]),
    route("/asset-links/{assetLinkId}/metadata", ["GET", "POST", "PUT", "DELETE"]),
    // PUT and DELETE are granted for the role's own database only, which the listing cannot report.
    route("/database/{databaseId}/metadata", ["GET", "POST"]),
    route("/auth/user/api-keys", ["GET", "POST"]),
    route("/auth/user/api-keys/{apiKeyId}", ["GET", "PUT", "DELETE"]),
    // The API refuses PUT and DELETE /subscriptions for every caller; the listing reports the grant.
    route("/subscriptions", ["GET", "POST", "PUT", "DELETE"]),
    route("/unsubscribe", ["DELETE"]),
    // Usage metrics and favorites. The favorite mark is granted for the role's own database only
    // (concrete-value grants), which the listing does not report.
    route("/favorites", ["GET"]),
    route("/database/{databaseId}/assets/{assetId}/metrics", ["GET"]),
    route("/database/{databaseId}/assets/{assetId}/metrics/files", ["GET"]),
];

/**
 * The administrator role: every method on the routes listed here. It leaves out `deleteAsset`, so a
 * test that needs permanent delete adds that route to this listing itself.
 */
export const ADMIN_ROUTES: ListedRoute[] = [
    route("/database", ["GET", "POST"]),
    route("/database/{databaseId}", ["GET", "PUT", "DELETE"]),
    route("/assets", ["GET", "POST"]),
    route("/uploads", ["POST"]),
    route("/database/{databaseId}/assets/{assetId}", ["GET", "PUT"]),
    route("/database/{databaseId}/assets/{assetId}/createFolder", ["POST"]),
    route("/database/{databaseId}/assets/{assetId}/unarchiveFile", ["POST"]),
    route("/database/{databaseId}/assets/{assetId}/createVersion", ["POST"]),
    route("/database/{databaseId}/assets/{assetId}/revertAssetVersion/{assetVersionId}", ["POST"]),
    route("/database/{databaseId}/assets/{assetId}/download", ["POST"]),
    route("/database/{databaseId}/assets/{assetId}/getVersion/{assetVersionId}", ["GET"]),
    route("/database/{databaseId}/assets/{assetId}/assetversions/{assetVersionId}", ["PUT"]),
    route("/database/{databaseId}/assets/{assetId}/assetversions/{assetVersionId}/archive", [
        "POST",
    ]),
    route("/database/{databaseId}/assets/{assetId}/assetversions/{assetVersionId}/unarchive", [
        "POST",
    ]),
    route("/database/{databaseId}/assets/{assetId}/archiveAsset", ["DELETE"]),
    route("/database/{databaseId}/assets/{assetId}/archiveFile", ["DELETE"]),
    route("/database/{databaseId}/assets/{assetId}/deleteAssetPreview", ["DELETE"]),
    route("/database/{databaseId}/assets/{assetId}/moveFile", ["POST"]),
    route("/database/{databaseId}/assets/{assetId}/copyFile", ["POST"]),
    route("/database/{databaseId}/assets/{assetId}/metadata", ["GET", "POST", "PUT", "DELETE"]),
    route("/database/{databaseId}/assets/{assetId}/metadata/file", [
        "GET",
        "POST",
        "PUT",
        "DELETE",
    ]),
    route("/asset-links/{assetLinkId}/metadata", ["GET", "POST", "PUT", "DELETE"]),
    route("/database/{databaseId}/metadata", ["GET", "POST", "PUT", "DELETE"]),
    route("/auth/api-keys", ["GET", "POST"]),
    route("/auth/api-keys/{apiKeyId}", ["GET", "PUT", "DELETE"]),
    route("/auth/user/api-keys", ["GET", "POST"]),
    route("/auth/user/api-keys/{apiKeyId}", ["GET", "PUT", "DELETE"]),
    route("/favorites", ["GET"]),
    route("/database/{databaseId}/assets/{assetId}/favorite", ["PUT", "DELETE"]),
    route("/database/{databaseId}/assets/{assetId}/metrics", ["GET"]),
    route("/database/{databaseId}/assets/{assetId}/metrics/files", ["GET"]),
];

/** The `fetchAllowedApiRoutes` result for a role's listing. */
export const allowedRoutesResponse = (routes: ListedRoute[]) => [
    true,
    { routes, userId: "template-user" },
];
