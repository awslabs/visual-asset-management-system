# Assets

This page documents the asset management endpoints in the VAMS API. Assets are the core entities in VAMS, representing 3D models, point clouds, CAD files, and other visual content stored within databases.

For general API information, see the [API Overview](overview.md). For file-level operations within assets, see [Files](files.md). For asset metadata, see [Metadata](metadata.md).

:::note[Free-text whitespace]
Surrounding whitespace is removed from a submitted `description` before the length constraint is applied and before the value is stored, so a subsequent read returns the trimmed value. A padded value whose trimmed length falls below the documented minimum is rejected with `400`. Interior whitespace is preserved.
:::

---

## Concepts

-   **Asset**: A logical container for one or more files within a database. Assets have metadata, tags, version history, and storage locations.
-   **Database**: A logical grouping of assets. Each database has an associated S3 bucket for storage.
-   **Asset Version**: A point-in-time snapshot of an asset's files. A version is recorded when the asset is created (version 0), by Create Version (web interface, API or CLI), and by a revert to an earlier version; uploading or changing files never creates one. See [Files and Versions](../concepts/files-and-versions.md).
-   **Disconnected bucket**: When a bucket registration is removed from the deployment's configuration, the assets on it keep their records (asset get, list, metadata, tags, links, comments, subscriptions) but every action that needs the bucket (files, upload, download, workflows, archive, unarchive, delete) answers `409`, after authorization. Adding the bucket back reconnects it. See [Disconnected bucket registrations](../deployment/external-s3-setup.md#disconnected-bucket-registrations).
-   **Archive**: Soft-deletion of an asset. Archived assets can be unarchived. Permanent deletion removes all data.

---

## Endpoints

### List Assets in Database

`GET /database/{databaseId}/assets`

Returns a paginated list of all assets in the specified database. By default, archived assets are excluded.

**Request Parameters:**

| Parameter        | Location | Type    | Required | Description                                                                                                                                                                 |
| ---------------- | -------- | ------- | -------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `databaseId`     | path     | string  | Yes      | Database identifier. Pattern: `^[-_a-zA-Z0-9]{3,63}$`                                                                                                                       |
| `showArchived`   | query    | boolean | No       | When `true`, returns archived (soft-deleted) assets as well as active assets. Default: `false`.                                                                             |
| `maxItems`       | query    | integer | No       | Maximum number of assets to return. Default: `30000`.                                                                                                                       |
| `pageSize`       | query    | integer | No       | Page size for pagination. Default: `3000`.                                                                                                                                  |
| `startingToken`  | query    | string  | No       | Continuation token from a previous response.                                                                                                                                |
| `favoritesOnly`  | query    | boolean | No       | When `true`, lists only your own favorite assets in this database. See [Favorites and usage on the asset lists](#favorites-and-usage-on-the-asset-lists). Default: `false`. |
| `includeMetrics` | query    | boolean | No       | When `true`, adds `metrics`, `isFavorite` and `favCount` to each asset. Default: `false`.                                                                                   |

**Response:**

```json
{
    "Items": [
        {
            "databaseId": "my-database",
            "assetId": "asset-001",
            "assetName": "Building Model",
            "assetType": ".ifc",
            "description": "Main building 3D model",
            "isDistributable": true,
            "tags": ["architecture", "building"],
            "status": "active",
            "bucketId": "bucket-001",
            "bucketName": "vams-asset-bucket",
            "assetLocation": {
                "Key": "my-database/asset-001"
            },
            "previewLocation": {
                "Key": "my-database/asset-001/preview.jpg"
            },
            "currentVersion": {
                "Version": "v1",
                "DateModified": "2024-06-15T10:30:00Z",
                "Comment": "Initial upload",
                "description": "",
                "createdBy": "user@example.com"
            }
        }
    ],
    "NextToken": "v1.8KqzN0pW...",
    "truncated": true
}
```

`NextToken` and `truncated: true` are returned together when more assets remain; `maxItems` caps the assets one response returns.

**Error Responses:**

| Status | Description                                                                                            |
| ------ | ------------------------------------------------------------------------------------------------------ |
| `400`  | Invalid `databaseId`, query parameters or pagination token.                                            |
| `403`  | Not authorized, or the caller may not read the database (the same answer for an unknown `databaseId`). |
| `404`  | `favoritesOnly=true` while usage metrics are turned off.                                               |
| `500`  | Internal server error.                                                                                 |

---

### List All Assets

`GET /assets`

Returns a paginated list of all assets across all databases that the user has permission to access.

**Request Parameters:**

| Parameter        | Location | Type    | Required | Description                                                                                                                                                |
| ---------------- | -------- | ------- | -------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `maxItems`       | query    | integer | No       | Maximum number of assets to return. Default: `30000`.                                                                                                      |
| `pageSize`       | query    | integer | No       | Page size for pagination. Default: `3000`.                                                                                                                 |
| `startingToken`  | query    | string  | No       | Continuation token from a previous response.                                                                                                               |
| `showArchived`   | query    | boolean | No       | When `true`, returns archived (soft-deleted) assets as well as active assets. Default: `false`.                                                            |
| `favoritesOnly`  | query    | boolean | No       | When `true`, lists only your own favorite assets. See [Favorites and usage on the asset lists](#favorites-and-usage-on-the-asset-lists). Default: `false`. |
| `includeMetrics` | query    | boolean | No       | When `true`, adds `metrics`, `isFavorite` and `favCount` to each asset. Default: `false`.                                                                  |

**Response:**

```json
{
    "Items": [
        {
            "databaseId": "my-database",
            "assetId": "asset-001",
            "assetName": "Building Model",
            "assetType": ".ifc",
            "description": "Main building 3D model",
            "isDistributable": true,
            "tags": ["architecture"]
        }
    ],
    "NextToken": "v1.8KqzN0pW...",
    "truncated": true
}
```

`NextToken` and `truncated: true` are returned together when more assets remain; `maxItems` caps the assets one response returns.

**Error Responses:**

| Status | Description                                              |
| ------ | -------------------------------------------------------- |
| `400`  | Invalid query parameters or pagination token.            |
| `404`  | `favoritesOnly=true` while usage metrics are turned off. |
| `500`  | Internal server error.                                   |

### Favorites and usage on the asset lists

Both asset list routes accept two optional parameters. Without them, the response is unchanged.

`includeMetrics=true` adds three fields to each asset:

-   `metrics`: the asset's usage counters keyed by metric id (`dl`, `dlViewer`, `ul`, `wf`, `fav`), the same shape as `GET .../metrics`. The last actor (`lastBy`) appears only on assets you may also edit.
-   `isFavorite`: whether you starred the asset.
-   `favCount`: how many users starred the asset.

A field is `null` when its data could not be read; it is never reported as zero in that case. The extra reads are one batch per 100 assets on the page.

```json
{
    "databaseId": "my-database",
    "assetId": "asset-001",
    "assetName": "Building Model",
    "metrics": {
        "dl": { "count": 12, "fileCount": 40, "lastAt": "2026-12-30T10:00:00.000Z" },
        "fav": { "count": 3 }
    },
    "isFavorite": true,
    "favCount": 3
}
```

`favoritesOnly=true` lists only your own favorites that you can read; on the database route, only that database's. It reads your favorites rather than the whole asset table, so its cost follows the number of favorites you have (at most 5,000 by default):

-   A favorite whose asset is archived appears only with `showArchived=true`. Favorites of deleted assets, and of assets you can no longer read, are left out without notice. A page can therefore be shorter than `maxItems`, even empty, while `NextToken` is present: keep following `NextToken` until it is absent.
-   Order is database id, then asset id, ascending. Do not rely on it; sort on the client.
-   A `NextToken` from a list without `favoritesOnly` is refused (`400 Invalid pagination token`), and the reverse.

Both parameters accept `true`, `false`, `1` and `0`; any other value is a `400`. When usage metrics are turned off in the deployment (`app.usageMetrics.enabled` is `false`), `includeMetrics` is ignored and `favoritesOnly=true` answers `404`.

---

### Create Asset

`POST /assets`

Creates a new asset in the specified database. This endpoint creates the asset record in DynamoDB. File uploads are handled separately through the [upload endpoints](files.md#upload-file).

**Request Body:**

```json
{
    "databaseId": "my-database",
    "assetName": "New Building Model",
    "description": "A detailed 3D model of the new building",
    "isDistributable": true,
    "tags": ["architecture", "new-building"]
}
```

| Field               | Type          | Required | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| ------------------- | ------------- | -------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `databaseId`        | string        | Yes      | Target database identifier.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| `assetName`         | string        | Yes      | Display name for the asset (1-256 characters).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| `description`       | string        | Yes      | Asset description (4-256 characters).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| `isDistributable`   | boolean       | Yes      | Whether the asset can be downloaded.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| `assetId`           | string        | No       | Explicit asset identifier (2-255 characters), ASCII characters only. Cannot contain forward slashes or two dots in a row (`..`). Cannot be `pipeline`, `pipelines`, `preview`, `previews`, `temp-upload`, `temp-uploads`, `workspace`, `workspaces`, `vams.preparedDownloads`. Auto-generated if omitted.                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| `tags`              | array[string] | No       | Tags for categorization. Each name must resolve in the asset's database or `GLOBAL`, and every required tag type that has tags must be represented. See [Tags](../concepts/tags.md). At most 50 tags; more returns `400`.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| `bucketExistingKey` | string        | No       | Existing folder in the database default Amazon S3 bucket that holds the new asset's files. A key ending in `/` names that folder; a key without it names the folder `{key}/` when nothing is stored at the key itself. A key that names a file is refused with 400. A key with a VAMS system folder (`pipeline`, `pipelines`, `preview`, `previews`, `temp-upload`, `temp-uploads`, `workspace`, `workspaces` or `vams.preparedDownloads`) as any path segment under the bucket's base prefix is refused with 400. On a bucket registration with the `{databaseId}/{assetId}` layout, the key names a folder inside the database's own folder, `{baseAssetsPrefix}{databaseId}/`; any other key, and that folder itself, is refused with 400. |

**Response:**

```json
{
    "message": "Asset created successfully",
    "assetId": "xd130a6d6-abcd-1234-efgh-567890abcdef"
}
```

**Error Responses:**

| Status | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| ------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `400`  | Invalid parameters or validation error, including a `message` that contains `The specified bucketExistingKey is inside a folder VAMS reserves for system use. Choose another location.`, `The specified bucketExistingKey is already in use by another asset of this database in a different bucket.` (another asset of the same database, live or archived, holds a location in another bucket that equals, contains or lies inside the requested one; a single file also conflicts with a folder of its own name), `This storage location is already in use by another asset of this database in a different bucket.` (the same rule for the folder a bucket registration derives for a new asset, when no `bucketExistingKey` is sent), `This storage location cannot be checked against the other storage buckets. Choose a narrower or shallower location.` (another storage bucket of this deployment holds more assets inside the location than the check reads, or the location is nested more than 32 folder levels deep, counting the bucket's base prefix), `The specified bucketExistingKey names a file. It must name a folder (a key ending in /) that holds the asset's files.`, `The specified bucketExistingKey must name a folder inside this database's own folder (the folder named after the database ID) in the database default S3 bucket location.` or `The specified assetId is the name of a folder VAMS reserves for system use. Choose another asset ID.`, and an `assetId` with two dots in a row (`message` `Asset identifier cannot contain two dots in a row ('..')`). |
| `403`  | Not authorized to create assets in this database.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| `404`  | Database not found.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| `500`  | Internal server error.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |

---

### Ingest Asset

`POST /ingest-asset`

Creates an asset and uploads its files in one call, combining [Create Asset](#create-asset) with the [upload endpoints](files.md#upload-file). Use it to bring an asset and its complete file set into VAMS without orchestrating the two APIs separately. If the asset already exists, its files are added to it; otherwise the asset is created first.

The endpoint runs in two stages against the same path, distinguished by the presence of `uploadId` in the request body:

1. **Initialize** — describe the asset and the files to upload. The response returns an `uploadId` and presigned part-upload URLs.
2. **Complete** — after uploading every part to its presigned URL, send the same asset fields plus the `uploadId` and each file's part ETags.

Both stages require `PUT` permission on the asset (`objectType: "asset"`) in addition to route access.

When the complete stage finds no asset, it checks the upload before it creates the asset: an `uploadId` that is unknown, already completed, initialized for another asset or database, or expired is refused with `400` and nothing is created.

Likewise, when the initialize stage finds no asset, it checks the file names first: a file with a blocked extension, an extension the database does not allow, or a `.previewFile.` file with a disallowed extension is refused with `400` and the asset is not created.

#### Initialize request body

| Field             | Type          | Required | Description                                                                                                                                                                            |
| ----------------- | ------------- | -------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `databaseId`      | string        | Yes      | Target database identifier (4-63 characters of letters, numbers, `-` and `_`).                                                                                                         |
| `assetId`         | string        | Yes      | Asset identifier (2-255 characters), ASCII characters only. Every file's `relativeKey` must begin with `{assetId}/`. A new asset's identifier cannot contain two dots in a row (`..`). |
| `assetName`       | string        | Yes      | Display name for the asset (1-256 characters).                                                                                                                                         |
| `description`     | string        | Yes      | Asset description (4-256 characters).                                                                                                                                                  |
| `files`           | array         | Yes      | Files to upload; at least one entry, each with a unique `relativeKey`.                                                                                                                 |
| `isDistributable` | boolean       | No       | Whether the asset can be downloaded. Defaults to `true`.                                                                                                                               |
| `tags`            | array[string] | No       | Tags for categorization, applied when the asset is created. See [Tags](../concepts/tags.md). At most 50 tags; more returns `400`.                                                      |

Each entry in `files` is an object:

| Field         | Type    | Required | Description                                                                                                                                                                                   |
| ------------- | ------- | -------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `relativeKey` | string  | Yes      | Relative file path for the upload. Must begin with `{assetId}/`; the rest is the file's path in the asset, stored in the asset's folder whatever the bucket registration's prefix and layout. |
| `file_size`   | integer | No       | File size in bytes. Either `file_size` or `num_parts` must be provided.                                                                                                                       |
| `num_parts`   | integer | No       | Number of multipart upload parts. Either `file_size` or `num_parts` must be provided.                                                                                                         |

A file's key, including its asset location, is held to the same bound as an upload: 998 bytes of UTF-8 in a bucket registered at its root, less the bucket's base prefix otherwise. A longer key is refused with `400` at the initialize stage. That check needs the asset's bucket, so a missing asset has already been created when it runs. See [Upload File](files.md#upload-file).

```json
{
    "databaseId": "my-database",
    "assetId": "building-model-001",
    "assetName": "New Building Model",
    "description": "A detailed 3D model of the new building",
    "isDistributable": true,
    "tags": ["architecture"],
    "files": [
        {
            "relativeKey": "building-model-001/models/building.ifc",
            "file_size": 15728640
        }
    ]
}
```

#### Initialize response

```json
{
    "message": "Upload initialized successfully",
    "uploadId": "upload-12345",
    "files": [
        {
            "relativeKey": "building-model-001/models/building.ifc",
            "uploadIdS3": "multipart-upload-id",
            "numParts": 1,
            "partUploadUrls": [
                {
                    "PartNumber": 1,
                    "UploadUrl": "https://bucket.s3.amazonaws.com/...?X-Amz-..."
                }
            ]
        }
    ]
}
```

#### Complete request body

Repeat the asset fields from the initialize request, and add:

| Field      | Type   | Required | Description                                                                                                                                    |
| ---------- | ------ | -------- | ---------------------------------------------------------------------------------------------------------------------------------------------- |
| `uploadId` | string | Yes      | Identifier returned by the initialize stage. Its presence selects this stage.                                                                  |
| `files`    | array  | Yes      | Completed files, each with `relativeKey`, `uploadIdS3`, and a `parts` array of `{ "PartNumber", "ETag" }` objects. At least one part per file. |

```json
{
    "databaseId": "my-database",
    "assetId": "building-model-001",
    "assetName": "New Building Model",
    "description": "A detailed 3D model of the new building",
    "uploadId": "upload-12345",
    "files": [
        {
            "relativeKey": "building-model-001/models/building.ifc",
            "uploadIdS3": "multipart-upload-id",
            "parts": [
                {
                    "PartNumber": 1,
                    "ETag": "\"d41d8cd98f00b204e9800998ecf8427e\""
                }
            ]
        }
    ]
}
```

#### Complete response

```json
{
    "message": "Multipart upload and asset ingestion completed successfully.",
    "uploadId": "upload-12345",
    "assetId": "building-model-001",
    "fileResults": [
        {
            "relativeKey": "building-model-001/models/building.ifc",
            "uploadIdS3": "multipart-upload-id",
            "success": true
        }
    ],
    "overallSuccess": true,
    "largeFileAsynchronousHandling": false
}
```

**Error Responses:**

| Status | Description                                                                                                                                                                                                                                                                                                            |
| ------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `400`  | Invalid parameters, a `relativeKey` that does not begin with `{assetId}/`, duplicate keys, a database that does not exist, a file the upload step refuses for its name (initialize), an upload that cannot be completed (complete; no asset is created in either case), or a failure creating the asset or the upload. |
| `403`  | Not authorized to write this asset, or the upload step refused the request.                                                                                                                                                                                                                                            |
| `404`  | The upload step reported its target as not found.                                                                                                                                                                                                                                                                      |
| `429`  | Rate limit exceeded: more than 20 upload initializations by the user in one minute. The response carries a `Retry-After` header (seconds).                                                                                                                                                                             |
| `500`  | Internal server error.                                                                                                                                                                                                                                                                                                 |

---

### Get Asset

`GET /database/{databaseId}/assets/{assetId}`

Retrieves detailed information about a specific asset, including version information, storage locations, and preview data.

**Request Parameters:**

| Parameter      | Location | Type    | Required | Description                                                   |
| -------------- | -------- | ------- | -------- | ------------------------------------------------------------- |
| `databaseId`   | path     | string  | Yes      | Database identifier.                                          |
| `assetId`      | path     | string  | Yes      | Asset identifier.                                             |
| `showArchived` | query    | boolean | No       | When `true`, also searches archived assets. Default: `false`. |

**Response:**

```json
{
    "databaseId": "my-database",
    "assetId": "asset-001",
    "assetName": "Building Model",
    "assetType": ".ifc",
    "description": "Main building 3D model",
    "isDistributable": true,
    "tags": ["architecture", "building"],
    "status": "active",
    "bucketId": "bucket-001",
    "bucketName": "vams-asset-bucket",
    "bucketStatus": "active",
    "assetLocation": {
        "Key": "my-database/asset-001"
    },
    "previewLocation": {
        "Key": "my-database/asset-001/preview.jpg"
    },
    "currentVersion": {
        "Version": "v1",
        "DateModified": "2024-06-15T10:30:00Z",
        "Comment": "Initial upload",
        "description": "",
        "createdBy": "user@example.com"
    }
}
```

`bucketStatus` is `active`, or `disconnected` when the bucket registration that stores the asset's files was removed from the deployment's configuration. The asset record still answers; every action that needs the bucket answers `409` (see [Disconnected bucket registrations](../deployment/external-s3-setup.md#disconnected-bucket-registrations)). The asset list items carry the same field.

**Error Responses:**

| Status | Description                        |
| ------ | ---------------------------------- |
| `403`  | Not authorized to view this asset. |
| `404`  | Database or asset not found.       |
| `500`  | Internal server error.             |

---

### Update Asset

`PUT /database/{databaseId}/assets/{assetId}`

Updates the editable fields of an existing asset. Only the provided fields are updated; omitted fields and fields sent as `null` remain unchanged, so at least one field must carry a non-null value. An empty `tags` array clears the tag list, subject to the required tag types described for `tags` below. A change to `assetName` or `tags` is also authorized against the asset as it will be stored: the caller needs `GET` on the stored asset and `GET` and `PUT` on the changed one, or the request answers `403` and changes nothing.

**Request Parameters:**

| Parameter    | Location | Type   | Required | Description          |
| ------------ | -------- | ------ | -------- | -------------------- |
| `databaseId` | path     | string | Yes      | Database identifier. |
| `assetId`    | path     | string | Yes      | Asset identifier.    |

**Request Body:**

```json
{
    "assetName": "Updated Building Model",
    "description": "Updated description for the building model",
    "isDistributable": false,
    "tags": ["architecture", "building", "updated"]
}
```

| Field             | Type          | Required | Description                                                                                                                                                                                                                          |
| ----------------- | ------------- | -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `assetName`       | string        | No       | Updated asset name.                                                                                                                                                                                                                  |
| `description`     | string        | No       | Updated description.                                                                                                                                                                                                                 |
| `isDistributable` | boolean       | No       | Updated distributable flag.                                                                                                                                                                                                          |
| `tags`            | array[string] | No       | Updated tags (replaces existing tags). Only newly added names are checked for existence, so an asset keeps a tag that was deleted; required tag types that have tags must still be represented. At most 50 tags; more returns `400`. |

**Response:**

```json
{
    "success": true,
    "message": "Asset updated successfully",
    "assetId": "asset-001",
    "operation": "update",
    "timestamp": "2024-06-15T10:30:00.123456"
}
```

**Error Responses:**

| Status | Description                                                              |
| ------ | ------------------------------------------------------------------------ |
| `400`  | Invalid parameters or validation error.                                  |
| `403`  | Not authorized to update this asset, or to give it the new name or tags. |
| `404`  | Asset not found.                                                         |
| `500`  | Internal server error.                                                   |

---

### Archive Asset

`DELETE /database/{databaseId}/assets/{assetId}/archiveAsset`

Soft-deletes an asset by archiving it. Archived assets can be restored using the [Unarchive Asset](#unarchive-asset) endpoint. The asset's files in S3 are archived using delete markers on the versioned bucket, and each archived file is recorded with `assetArchive` provenance in the file version history so a later unarchive can selectively restore them.

:::info[Reversible Operation]
Archiving is a soft-delete. The asset data is preserved and can be restored. Unarchiving restores the asset record only by default; restoring the archived files is a separate opt-in (`unarchiveFiles`). For permanent deletion, use the [Delete Asset](#delete-asset) endpoint.
:::

**Request Parameters:**

| Parameter    | Location | Type   | Required | Description          |
| ------------ | -------- | ------ | -------- | -------------------- |
| `databaseId` | path     | string | Yes      | Database identifier. |
| `assetId`    | path     | string | Yes      | Asset identifier.    |

**Request Body:**

An empty JSON object (`{}`) is sufficient. Both fields are optional.

```json
{
    "confirmArchive": true,
    "reason": "Superseded by a newer model"
}
```

| Field            | Type    | Required | Description                                |
| ---------------- | ------- | -------- | ------------------------------------------ |
| `confirmArchive` | boolean | No       | Confirmation flag.                         |
| `reason`         | string  | No       | Reason for archiving (max 256 characters). |

**Response:**

```json
{
    "success": true,
    "message": "Asset asset-001 archived successfully",
    "assetId": "asset-001",
    "operation": "archive",
    "timestamp": "2024-06-15T10:30:00.123456"
}
```

**Error Responses:**

| Status | Description                                                                                                                                                                                                    |
| ------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `400`  | Invalid parameters or missing body, or the asset's stored location is not valid (a `message` that contains `The asset's storage location is not valid, so its files cannot be changed. Nothing was changed.`). |
| `403`  | Not authorized to archive this asset.                                                                                                                                                                          |
| `404`  | Asset not found.                                                                                                                                                                                               |
| `500`  | Internal server error.                                                                                                                                                                                         |

---

### Unarchive Asset

`PUT /database/{databaseId}/assets/{assetId}/unarchiveAsset`

Restores a previously archived asset record, making it active again. The asset's files remain archived by default. Setting `unarchiveFiles` to `true` also restores the files that the asset archive operation archived (matched by `assetArchive` provenance in the file version history); files archived individually before the asset archive always remain archived and can be restored with the [Unarchive File](files.md#unarchive-file) endpoint. Assets archived before provenance tracking have no restorable file set, so no files are restored for them. When `unarchiveFiles` is `true`, the `message` reads `Asset {assetId} unarchived successfully; {count} file(s) archived by the asset archive were restored` instead.

**Request Parameters:**

| Parameter          | Location | Type    | Required | Description                                                           |
| ------------------ | -------- | ------- | -------- | --------------------------------------------------------------------- |
| `databaseId`       | path     | string  | Yes      | Database identifier.                                                  |
| `assetId`          | path     | string  | Yes      | Asset identifier.                                                     |
| `confirmUnarchive` | body     | boolean | Yes      | Must be `true`.                                                       |
| `reason`           | body     | string  | No       | Reason for unarchiving.                                               |
| `unarchiveFiles`   | body     | boolean | No       | Also restore files archived by the asset archive. Default is `false`. |

**Response:**

```json
{
    "success": true,
    "message": "Asset asset-001 unarchived successfully. Files previously archived remain archived; unarchive files individually or use the restore-files option.",
    "assetId": "asset-001",
    "operation": "unarchive",
    "timestamp": "2024-06-15T10:30:00.123456"
}
```

**Error Responses:**

| Status | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| ------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `400`  | Invalid parameters or missing body, asset not found or not archived, the asset's database has been deleted, `unarchiveFiles` is `true` and the asset's stored location is not valid (a `message` that contains `The asset's storage location is not valid, so its files cannot be changed. Nothing was changed.`), or another live asset of the same database in another bucket holds an overlapping location (a `message` that contains `This storage location is already in use by another asset of this database in a different bucket.`; nothing is restored). |
| `403`  | Not authorized to unarchive this asset.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| `500`  | Internal server error.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             |

Authorization is decided before the asset's existence and archive state. An archived asset is evaluated on its stored `{databaseId}#deleted` record and a live one on its own record; an asset ID with no asset record is evaluated as an archived asset of the database would be. A caller who may not unarchive the database's archived assets therefore gets `403` for an unknown asset ID as for an archived one, and only a caller who may gets `400` "Asset not found".

---

### Reading an archived asset

An archived asset stays readable until it is unarchived or permanently deleted. Its versions, file versions, metadata, relationships, and comments are kept under the asset's original database ID, and each read route below finds the archived asset when the request carries `showArchived=true`:

| Route                                                                                           | Reads                                                                                                                             |
| ----------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------- |
| `GET /database/{databaseId}/assets/{assetId}`                                                   | The asset record, with `status: archived`, `archivedAt`, `archivedBy`, and `archivedReason`.                                      |
| `GET /database/{databaseId}/assets/{assetId}/listFiles`                                         | The file list. Archiving the asset archives every file, so the list always includes archived files, each with `isArchived: true`. |
| `GET /database/{databaseId}/assets/{assetId}/fileInfo`                                          | One file's details.                                                                                                               |
| `GET /database/{databaseId}/assets/{assetId}/getVersions` and `.../getVersion/{assetVersionId}` | The asset's versions.                                                                                                             |
| `GET /database/{databaseId}/assets/{assetId}/metadata` and `.../metadata/file`                  | Asset and file metadata.                                                                                                          |
| `GET /database/{databaseId}/assets/{assetId}/asset-links`                                       | The asset's relationships.                                                                                                        |
| `GET /asset-links/{assetLinkId}/metadata`                                                       | The metadata of a link whose linked asset is archived.                                                                            |
| `GET /comments/database/{databaseId}/assets/{assetId}` (with `assetVersionId` for one version)  | The asset's comments.                                                                                                             |

`showArchived` accepts `true`, `false`, `1`, `0`, `yes`, and `no`; any other value is rejected with `400`. Without it, each route answers for an archived asset as it does for an asset that does not exist.

An archived asset is read-only. Write routes ignore `showArchived` and refuse every change to an archived asset, its files, versions, metadata, relationships, and comments, until it is restored with [Unarchive Asset](#unarchive-asset). Authorization evaluates the stored archived record, whose `databaseId` reads `{databaseId}#deleted`. A permission constraint on `databaseId` with the `equals` operator therefore does not match an archived asset, while a wildcard, `starts_with`, or `contains` constraint can. With `showArchived=true`, authorization is decided before the asset's existence, so a caller who may not read the database's archived assets is refused for an id that does not exist exactly as for an archived one.

---

### Delete Asset

`DELETE /database/{databaseId}/assets/{assetId}/deleteAsset`

Permanently deletes an asset, including all associated files, metadata, versions, every version of its auxiliary data, and every user's [zip downloads](zip-downloads.md) of it. The temporary working files a workflow execution writes to the auxiliary bucket under `pipelines/{pipelineName}/{executionId}/`, and staged export payloads under `vams.assetExports/`, are not deleted.

Asset subscribers are notified by email when the asset is archived. A permanent delete removes the asset's subscriptions and notification topic and sends no email.

The asset's Amazon S3 objects are deleted before any of its records. When Amazon S3 does not delete every object version (for example, access to the bucket is denied or the objects are locked), the request returns `400` and the asset keeps its records and its remaining files, so the delete can be retried once the cause is fixed. The files that were deleted lose their metadata, attributes, version records and auxiliary data. An asset whose bucket no longer exists is deleted.

An asset the upgrade step `assetLocationFileToFolder` converted with a `move` also loses the old versions the move left outside its location: at its former file key and that file's previews only, the versions the moved copies name, then the delete markers of a key left with no version. They are deleted first, so a refused delete keeps them for the retry. A version written at the former key after the move is not the asset's and stays. While such a move is still `pending`, the delete returns `400` naming the upgrade step, and nothing is deleted; run the step again to finish the move.

:::danger[Irreversible Operation]
This operation permanently removes the asset and all its data. It cannot be undone. Consider using [Archive Asset](#archive-asset) for soft-deletion instead.
:::

**Request Parameters:**

| Parameter    | Location | Type   | Required | Description          |
| ------------ | -------- | ------ | -------- | -------------------- |
| `databaseId` | path     | string | Yes      | Database identifier. |
| `assetId`    | path     | string | Yes      | Asset identifier.    |

**Request Body:**

A body is required; `confirmPermanentDelete` must be `true`. An empty body returns `400`.

```json
{
    "confirmPermanentDelete": true,
    "reason": "Data retention period elapsed"
}
```

| Field                    | Type    | Required | Description                                   |
| ------------------------ | ------- | -------- | --------------------------------------------- |
| `confirmPermanentDelete` | boolean | Yes      | Must be `true` to confirm permanent deletion. |
| `reason`                 | string  | No       | Reason for deletion (max 256 characters).     |

**Response:**

```json
{
    "success": true,
    "message": "Asset asset-001 permanently deleted from all systems",
    "assetId": "asset-001",
    "operation": "delete",
    "timestamp": "2024-06-15T10:30:00.123456"
}
```

**Error Responses:**

| Status | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| ------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `400`  | Missing body or `confirmPermanentDelete` not set to `true`, or Amazon S3 did not delete every object version of the asset, or the asset's zip downloads could not all be removed; the asset is kept and the delete can be retried. Also returned while the asset's upgrade `move` is still `pending`, and when the asset's stored location is not valid (a `message` that contains `The asset's storage location is not valid, so its files cannot be changed. Nothing was changed.`); nothing is deleted. |
| `403`  | Not authorized to delete this asset.                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| `404`  | Asset not found.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| `500`  | Internal server error.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |

---

### Download Asset

`POST /database/{databaseId}/assets/{assetId}/download`

Generates presigned S3 URLs for downloading files from an asset. The URLs are time-limited and provide direct access to the files in S3. A request can target a single file (`key`) or multiple files of the same asset in one call (`keys`, up to 1,500 per request). Because every URL carries its file's key, a `keys` request whose response is over 6 MiB less 64 KiB (6,225,920 bytes) is refused with `400` ("Download request too large; split the keys across several requests") even inside that limit; this can happen when long keys use non-ASCII or other percent-encoded characters. Send such a request as several smaller ones.

**Request Parameters:**

| Parameter    | Location | Type   | Required | Description          |
| ------------ | -------- | ------ | -------- | -------------------- |
| `databaseId` | path     | string | Yes      | Database identifier. |
| `assetId`    | path     | string | Yes      | Asset identifier.    |

A key that names a folder (ending in `/`, `/` for the asset's own folder, or no key on a folder asset) answers `400` with `A folder cannot be downloaded with downloadType assetFile; list the folder and download each file, or use Download as Zip.` before any Amazon S3 call. In a bulk request it is that key's failure.

**Request Body (single file):**

```json
{
    "downloadType": "assetFile",
    "key": "/models/building.ifc",
    "versionId": "abc123"
}
```

**Request Body (bulk, latest versions):**

```json
{
    "downloadType": "assetFile",
    "keys": ["/models/building.ifc", "/textures/wall.png"]
}
```

**Request Body (bulk, per-file versions):**

```json
{
    "downloadType": "assetFile",
    "keys": [{ "key": "/models/building.ifc", "versionId": "abc123" }, "/textures/wall.png"]
}
```

| Field                 | Type               | Required | Description                                                                                                                                                                                                                                                                                          |
| --------------------- | ------------------ | -------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `downloadType`        | string             | Yes      | `assetFile` for the asset's files or `assetPreview` for its preview image.                                                                                                                                                                                                                           |
| `key`                 | string             | No       | The file's path in the asset with its leading `/` ([file path](files.md#concepts)). If omitted, the asset's primary file is used. Mutually exclusive with `keys`. Ignored for `assetPreview`, which signs the preview the asset stores.                                                              |
| `keys`                | (string\|object)[] | No       | Files to generate URLs for in bulk (max 1,500 per request; `assetFile` only). Each entry is a path string (latest) or `{key, versionId}`, read by the [file path](files.md#concepts) rule. Mutually exclusive with `key`.                                                                            |
| `versionId`           | string             | No       | S3 version ID for a single `key`. Cannot be combined with `keys` (put versions on individual keys instead).                                                                                                                                                                                          |
| `assetVersionId`      | string             | No       | VAMS asset version ID. Resolves the S3 version from the version snapshot for all requested file(s).                                                                                                                                                                                                  |
| `assetVersionIdAlias` | string             | No       | Named version alias. Resolves to an asset version ID, then to the S3 version.                                                                                                                                                                                                                        |
| `downloadContext`     | string             | No       | A statistics label for the [usage counters](#usage-metrics), never an authorization input: `standard` (default), `viewer` (a web viewer's read, counted separately and once per user and file in a window) or `preview` (a thumbnail or preview fetch, not counted). An unknown value answers `400`. |
| `isResume`            | boolean            | No       | `true` when the client asks for a new URL to continue an interrupted download; the request is not counted as another download.                                                                                                                                                                       |

:::warning[Version Resolution and Exclusivity]
Version resolution is applied per file: `assetVersionId`/`assetVersionIdAlias` pins **all** files to that asset version snapshot; otherwise a per-file `versionId` (or the single `versionId` for a single `key`) selects that S3 version; with no version specified the **latest** file version is returned. Only one of `versionId`, `assetVersionId`, or `assetVersionIdAlias` can be specified at the request level. Per-file `versionId`s in `keys` cannot be combined with `assetVersionId`/`assetVersionIdAlias`. Version parameters are not allowed for asset preview downloads, and `key`/`keys` are mutually exclusive.
:::

A `key` or `keys` entry with a `..` path segment (`a/../x`, `..`, or the same with `\` or percent-encoded separators) is refused with `400` (`key is invalid. Cannot contain a '..' path segment.`, or `key is invalid. Cannot contain a percent-encoded '..' path segment.` when the segment is percent-encoded). An entry percent-encoded more than three levels deep is refused with `400` too (`key is invalid. Cannot contain percent-encoding nested more than three levels deep.`). Two dots inside a name (`a..b.txt`, `..hidden`, `dir..x/file.txt`) are part of the name and accepted.

**Response (single file):**

```json
{
    "downloadUrl": "https://vams-asset-bucket.s3.amazonaws.com/...?X-Amz-...",
    "expiresIn": 86400,
    "downloadType": "assetFile",
    "versionId": "abc123",
    "files": null,
    "message": "Download URL generated successfully"
}
```

**Response (bulk):**

```json
{
    "downloadUrl": "https://vams-asset-bucket.s3.amazonaws.com/...?X-Amz-...",
    "expiresIn": 86400,
    "downloadType": "assetFile",
    "files": [
        {
            "key": "/models/building.ifc",
            "downloadUrl": "https://vams-asset-bucket.s3.amazonaws.com/...?X-Amz-...",
            "versionId": "abc123",
            "success": true,
            "error": null
        },
        {
            "key": "/textures/missing.png",
            "downloadUrl": null,
            "versionId": null,
            "success": false,
            "error": "File not found in S3"
        }
    ],
    "message": "Generated 1 of 2 download URLs. Warning: 1 file path(s) do not exist or are not downloadable and were skipped."
}
```

Bulk requests return one entry per requested key. File paths that do not exist or are not downloadable are skipped (reported with `success: false` and an `error` reason, plus a warning in `message`); the request fails with `400` only when no URL can be generated at all. The top-level `downloadUrl` carries the first successful URL for compatibility with single-URL consumers.

Every `assetFile` URL downloads its file as an attachment: Amazon S3 answers with `Content-Disposition: attachment`, so opening the URL in a browser saves the file whatever content type or download name the file was stored with. A file URL also names the file by the last segment of its path, as `filename` (printable ASCII, with each other character as `_`) and `filename*` (RFC 8187, the exact name); the two are always sent together. A folder URL carries `attachment` alone, as does a file whose named header would exceed 640 characters once percent-encoded in the URL: every name of up to 255 ASCII letters, digits and `-._~` is named, and a name in three-byte characters, such as Chinese or Japanese, up to about 35 characters. Without a name in the header, the browser names the file from the URL path, which ends in the same name. The `assetPreview` URL is served inline. To display a file's content, use the [stream endpoint](files.md#stream-endpoints).

**Error Responses:**

| Status | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| ------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `400`  | Invalid parameters, multiple version parameters specified, `key`/`keys` combined, over 1,500 keys, a `keys` response over 6 MiB less 64 KiB (a `message` ending "Download request too large; split the keys across several requests"), no URLs generatable, version parameters used with preview downloads, asset version or file not found, asset is not distributable, or the asset is quarantined without an exception and the deployment sets `app.compliance.quarantineBlocksDownload` (`message` "Asset is quarantined and cannot be downloaded"). Preview images are still served for a quarantined asset: `downloadType: assetPreview`, and a single `key` naming a file's `{file}.previewFile.{ext}` preview image with an allowed image extension and no version parameter. |
| `403`  | Not authorized to download this asset. A caller who may not download it receives `403` whether or not the asset exists.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| `404`  | Asset not found (`message` "Asset not found"); answered only to a caller allowed to download the asset.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| `410`  | The requested file version has been archived and cannot be downloaded.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| `500`  | Internal server error.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |

:::tip[One archive instead of many URLs]
To download files, folders, or a whole asset as a single zip, tar, or tar.gz file, create a zip download job with `POST /database/{databaseId}/assets/{assetId}/download/zip`. The archive is built in the background and can reach 5 TiB. See the [Zip Downloads API](zip-downloads.md).
:::

---

### Export Asset

`POST /database/{databaseId}/assets/{assetId}/export`

Exports comprehensive asset data including the asset hierarchy (child relationships), metadata, files, versions, and relationships. Supports pagination for large asset trees and optional response compression.

**Request Parameters:**

| Parameter    | Location | Type   | Required | Description            |
| ------------ | -------- | ------ | -------- | ---------------------- |
| `databaseId` | path     | string | Yes      | Database identifier.   |
| `assetId`    | path     | string | Yes      | Root asset identifier. |

**Request Body:**

```json
{
    "generatePresignedUrls": false,
    "includeFolderFiles": false,
    "includeOnlyPrimaryTypeFiles": false,
    "includeFileMetadata": true,
    "includeAssetLinkMetadata": true,
    "includeAssetMetadata": true,
    "fetchAssetRelationships": true,
    "fetchEntireChildrenSubtrees": false,
    "includeParentRelationships": false,
    "includeArchivedFiles": false,
    "fileExtensions": [".pdf", ".jpg"],
    "maxAssets": 100,
    "maxFiles": 2000,
    "startingToken": null
}
```

| Field                         | Type          | Default | Description                                                           |
| ----------------------------- | ------------- | ------- | --------------------------------------------------------------------- |
| `generatePresignedUrls`       | boolean       | `false` | Generate presigned S3 URLs for file downloads. See the note below.    |
| `includeFolderFiles`          | boolean       | `false` | Include folder markers in file listings.                              |
| `includeOnlyPrimaryTypeFiles` | boolean       | `false` | Include only files with `primaryType` metadata set.                   |
| `includeFileMetadata`         | boolean       | `true`  | Include file-specific metadata.                                       |
| `includeAssetLinkMetadata`    | boolean       | `true`  | Include asset link relationship metadata.                             |
| `includeAssetMetadata`        | boolean       | `true`  | Include asset-level metadata.                                         |
| `fetchAssetRelationships`     | boolean       | `true`  | Fetch asset relationships. When `false`, returns only the root asset. |
| `fetchEntireChildrenSubtrees` | boolean       | `false` | Fetch complete child tree hierarchy instead of one level.             |
| `includeParentRelationships`  | boolean       | `false` | Include parent relationships in the relationship data.                |
| `includeArchivedFiles`        | boolean       | `false` | Include archived files in export.                                     |
| `fileExtensions`              | array[string] | --      | Filter files to specified extensions only.                            |
| `maxAssets`                   | integer       | `100`   | Maximum assets per page (minimum `1`, maximum `1000`).                |
| `maxFiles`                    | integer       | `2000`  | Maximum files per page across all of the page's assets (`1`-`10000`). |
| `startingToken`               | string        | --      | Pagination token from a previous response.                            |

:::note[Presigned URLs Follow the Asset's Distributable Flag]
`generatePresignedUrls` applies the same controls as the [Download Asset](#download-asset) endpoint. A URL is issued only for a file of an asset whose `isDistributable` is `true`, and never for a folder or an archived file. An asset that is not distributable is still exported with its files, metadata, and relationships; each of its files carries `presignedFileDownloadUrl: null`, and its `isdistributable` field tells the client why. A file whose extension or content type is on the executable blocklist is listed but receives no download URL, as the download endpoint refuses it. Each URL downloads its file as an attachment, named as the [Download Asset](#download-asset) file URLs are. Every URL the export issues is recorded in the file download audit log, one entry per file, with a `downloadType` of `export`.
:::

**Response:**

```json
{
    "assets": [
        {
            "is_root_lookup_asset": true,
            "databaseid": "my-database",
            "assetid": "asset-001",
            "assetname": "Building Model",
            "assettype": ".ifc",
            "description": "Main building",
            "isdistributable": true,
            "tags": ["architecture"],
            "archived": false,
            "metadata": { ... },
            "files": [ ... ],
            "files_truncated": false
        }
    ],
    "relationships": [ ... ],
    "totalAssetsInTree": 5,
    "assetsInThisPage": 5,
    "NextToken": null
}
```

Each file's preview path in the export is chosen the way the file listing chooses it: the newest `.previewFile.` object that is not archived, or, with `includeArchivedFiles: true`, the newest archived one when the file has no other.

:::note[A Large Asset Is Returned Over Several Pages]
`maxFiles` bounds the files one page returns across all of its assets, so a page can end before `maxAssets` assets when the budget runs out. An asset holding more files than the budget is returned over successive pages: its entry sets `files_truncated` to `true`, and `NextToken` resumes that asset's file list where the page stopped rather than moving on to the next asset.

The same asset therefore appears on more than one page, each entry carrying a different part of its `files`. A client that accumulates pages merges an asset's `files` on its `databaseid` and `assetid` instead of appending a second entry for it; `vamscli assets export --auto-paginate` does this. The budget bounds one request and never limits what an export can retrieve.
:::

:::info[Large Export Payloads Are Delivered by Presigned URL]
A serialized payload of 100KB or less is returned inline with status `200`, as shown above. A larger payload is staged as a JSON object in the VAMS auxiliary Amazon S3 bucket, and the endpoint responds with status `303` redirecting to a presigned URL for it:

```json
{
    "message": "Export payload exceeds the inline response size and is available at the redirect target",
    "presignedExportPayloadUrl": "https://<auxiliary-bucket>.s3.<region>.amazonaws.com/vams.assetExports/...",
    "presignedExportPayloadExpiresIn": 3600
}
```

The presigned URL is also returned in the `Location` header. Fetching it yields exactly the response body documented above, so a client that follows redirects — which most HTTP clients, including the VAMS CLI, do by default — sees no difference between the two cases. Clients that disable redirect following must read `presignedExportPayloadUrl` from the body and request it separately.

Two constraints apply to the redirect target:

-   **Send no `Authorization` header to the presigned URL.** It carries its own authorization in the query string, and Amazon S3 rejects a request presenting two authorization mechanisms. Standard clients strip the header automatically on a cross-host redirect.
-   **Issue a `GET`, not a `POST`.** The status is `303` rather than `307` precisely so that redirect-following clients switch the method; the URL is signed for a `GET` and rejects any other verb.

`presignedExportPayloadExpiresIn` reports the longest the URL can remain valid, in seconds, taken from the deployment's presigned-URL timeout. The URL stops working earlier if the Lambda role credentials that signed it expire first, so request the payload promptly. The staged object is deleted automatically 8 days after it is written, by which time no presigned URL for it still works.
:::

**Error Responses:**

| Status | Description                                                                                                                                                                                                                                                   |
| ------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `400`  | Invalid parameters, or `generatePresignedUrls` was requested for an asset on the page that is quarantined without an exception and the deployment sets `app.compliance.quarantineBlocksDownload` (`message` "Asset is quarantined and cannot be downloaded"). |
| `403`  | Not authorized to export this asset.                                                                                                                                                                                                                          |
| `404`  | Asset not found.                                                                                                                                                                                                                                              |
| `500`  | Internal server error.                                                                                                                                                                                                                                        |

---

### Usage Metrics

`GET /database/{databaseId}/assets/{assetId}/metrics`

Returns the usage counters of one asset, keyed by metric id: `dl` (downloads), `dlViewer` (viewer downloads), `ul` (uploads), `wf` (workflow runs) and `fav` (favorites). Each entry has `count`, a second `fileCount` where the metric counts files delivered, `lastAt` once the metric has happened, and `lastBy` only for a caller who may also edit the asset. An asset with no counters reads zero for every metric. Access needs the route and `GET` on the asset; an asset the caller cannot read answers the same `404` as a missing asset.

```json
{
    "databaseId": "my-database",
    "assetId": "my-asset",
    "metrics": {
        "dl": {
            "count": 7,
            "fileCount": 31,
            "lastAt": "2026-12-26T10:15:00.000Z",
            "lastBy": "alice"
        },
        "dlViewer": { "count": 0, "fileCount": 0 },
        "ul": { "count": 2, "lastAt": "2026-12-20T08:00:00.000Z" },
        "wf": { "count": 1, "lastAt": "2026-12-20T08:05:00.000Z" },
        "fav": { "count": 0 }
    },
    "isFavorite": false
}
```

`isFavorite` tells whether the calling user has favorited the asset. It comes from the caller's own favorite row only and never reveals who else favorited the asset (only the `fav` count does). If that row cannot be read, `isFavorite` is `null` (unknown, never `false`), the counters are still returned and the failure is logged; only a failed read of the counters answers `500`.

`GET /database/{databaseId}/assets/{assetId}/metrics/files` lists the per-file rows (`dl` and `dlViewer`), one page at a time.

Both routes answer `403` for a caller without access to the route, `404` for a missing or unreadable asset, `400` for an invalid parameter or paging token, and `500` when the counters cannot be read (never zeros or an empty page in place of a failed read).

| Parameter       | Type    | Default | Description                                                            |
| --------------- | ------- | ------- | ---------------------------------------------------------------------- |
| `prefix`        | string  | none    | Only files whose path starts with the prefix.                          |
| `maxItems`      | integer | 100     | Rows per page, 1 to 1,000.                                             |
| `startingToken` | string  | none    | The `NextToken` of the previous page (sealed; valid for this request). |

Each item has `filePath` (`null` with `pathHash` set for a very long path) and `metrics`. `GET /database` and the asset file list accept `includeMetrics=true` to add a `metrics` object to each database or file with one batched read per page (absent counters read zero). Counting rules: see [Download counting](#download-counting).

#### Download counting

A download action is one request that delivers at least one file; a file delivery is one file that received a URL. The counter increases when the URL is issued, because the bytes travel directly from Amazon S3.

-   The file download route counts one action and one delivery per issued URL, the bulk route one action for all issued URLs, a zip archive when its URL is issued (not when the job is created), and an asset export only when it signs file URLs.
-   Failed and refused requests, `HEAD` requests, workflow and pipeline reads, and thumbnails and previews are not counted. A key that is a preview companion file (`.previewFile.`) is never counted, whatever the label.
-   `downloadContext=viewer` and the stream route count once per user and file in a 10-minute window (`app.usageMetrics.viewerDedupeWindowSeconds`), because a tiled or streamed view asks for one URL per tile; at most `app.usageMetrics.maxViewerFileRowsPerWindow` (50) per-file rows are written per user and asset in that window. The window is kept in memory in each Lambda container, so across containers it is best effort: one count per warm container, not exactly one.
-   A request with `isResume` set is not counted. The web app does not send it, so a retried browser download counts again.
-   Tools that read file by file (such as the Isaac Sim storage adapter) count each file read as one download of one file.
-   An action counts at most `app.usageMetrics.maxFileRowsPerAction` per-file rows; the asset and database file counts still add the full number.
-   **Per-file rows use one path.** A file is counted by its path in the asset with one leading `/` (the `relativePath` of the file list), whether the request named it as `/scans/pump.glb`, `scans/pump.glb` or its full key (`<asset prefix>/scans/pump.glb`), and a file named twice in one bulk request counts once.
-   **The viewer label depends on the client.** The server tells viewer reads from standard downloads only when the client sends `downloadContext`. A client that sends none (older web builds, scripts) is counted as standard downloads, and every tile a viewer fetches through the download route counts as a download. Deploy the server change and the web app that sends the label in the same release. A web app tab opened before the upgrade and a VAMS CLI older than this release send no label either, so their preview and thumbnail fetches count as downloads until the page is reloaded and the CLI is updated.
-   **Archived assets answer not found.** `GET .../metrics` and `.../metrics/files` of an archived asset answer `404` (`Asset not found`), the same answer as for a missing asset. Its counters stay and show again, unchanged, when the asset is restored. A permanent delete removes the asset's counter rows, and an asset created again with the same ID starts at zero; the database keeps the deleted asset's download, upload and workflow counts in its totals. A database created again with the ID of a deleted database starts at zero.
-   **Files follow their rows.** A moved or renamed file keeps its counters (the row moves in one transaction); a copy starts at zero. An archived file's row is kept and left out of `metrics/files`; unarchiving, or writing a file again at the same path (an upload, copy, move or direct bucket write), shows it again with its counters. A permanently deleted file loses its row. Asset and database totals are history: they never go down when a file or asset is moved, archived or deleted. One gap is accepted: a file deleted and written again at the same path within the few seconds before the queued delete of its row is applied can lose the first counts of the new file.
-   **Switched off means not found.** With `app.usageMetrics.enabled` set to `false`, `GET .../metrics` and `.../metrics/files` answer `404` (as the favorites routes do); the counters already stored are kept and show again when the switch is turned back on.
-   **A failed counter read is an error, not zero.** `GET .../metrics` and `.../metrics/files` answer `500` when the counters cannot be read. A list asked for with `includeMetrics=true` carries `metrics: null` on the items it could not read (a list not asked for them has no `metrics` key at all), and an item with no recorded activity shows counts of `0`.
-   **Rows follow the file.** A move or rename carries the per-file row to the new path with its counters unchanged. The old path keeps a short-lived redirect marker (24 hours) that never shows in `GET .../metrics/files` or `includeMetrics`: a download counted just before the move but applied just after it is added to the new path, so no count stays behind on the old one. A copy is a new file: its row starts at zero and the source keeps its counters. Archiving a file keeps its row but leaves it out of `GET .../metrics/files` (the file list already hides archived files); unarchiving brings it back unchanged. A permanent delete of a file or folder removes the rows, and a later file at the same path starts at zero. For a folder of any size the request updates the first rows and the usage metrics queue finishes the rest within moments, so a very large folder can show for a short time with some rows not yet updated. With `app.usageMetrics.enabled` set to `false` nothing is queued: the rows beyond the first few hundred stay as they were until the reconcile tool repairs them. The asset and database totals never change on any of these, because they record what was downloaded. A failed row update never fails the file operation. A row left over from before this behavior can still name a file that is no longer in the asset. Counters of an asset stay when the asset is archived and return when it is restored; a permanent asset delete removes them.

The label is a statistic, not a permission: a client can mislabel its own downloads and skew the viewer count for them, and nothing else.

### Get Asset History

`GET /database/{databaseId}/assets/{assetId}/assetHistory`

Returns the lifecycle history records for an asset, newest first. Each record captures one lifecycle operation (create, edit, archive, unarchive, or permanent delete) with the acting user, the origin of the change, and an open-schema snapshot of the asset fields as they stood after the operation.

History records persist across permanent deletion. If an asset is permanently deleted and later recreated with the same asset ID, the prior history (including the `permanentDelete` record) is returned again for that ID. When no asset record exists (live or archived) for the ID, the endpoint returns `403` to a caller without read access (the same answer as for an existing asset they may not read) and `404` only to a caller who may read the asset's archived record (for example an admin or a database-admin role).

**Request Parameters:**

| Parameter       | Location | Type    | Required | Description                                                |
| --------------- | -------- | ------- | -------- | ---------------------------------------------------------- |
| `databaseId`    | path     | string  | Yes      | Database identifier.                                       |
| `assetId`       | path     | string  | Yes      | Asset identifier.                                          |
| `pageSize`      | query    | integer | No       | Maximum records per page (1-1000, default 100).            |
| `startingToken` | query    | string  | No       | Continuation token from a previous response's `NextToken`. |

**Change Sources:**

| Value             | Operation                                        |
| ----------------- | ------------------------------------------------ |
| `create`          | Asset created through the VAMS API.              |
| `createDirect`    | Asset auto-created by S3 bucket-sync ingestion.  |
| `edit`            | Asset fields updated.                            |
| `archive`         | Asset archived.                                  |
| `unarchive`       | Asset unarchived through the VAMS API.           |
| `unarchiveDirect` | Asset auto-restored by S3 bucket-sync ingestion. |
| `permanentDelete` | Asset permanently deleted.                       |

**Response:**

```json
{
    "message": "Success",
    "Items": [
        {
            "historyRecordId": "2026-07-05T14:23:01.123456Z#a1b2c3d4",
            "databaseId": "my-database",
            "assetId": "my-asset",
            "recordDate": "2026-07-05T14:23:01.123456Z",
            "changeSource": "edit",
            "changeUserId": "user@example.com",
            "assetSnapshot": {
                "assetName": "My Asset",
                "description": "Updated description",
                "isDistributable": true,
                "tags": ["tag1"],
                "bucketId": "xbucket1",
                "assetLocationKey": "my-asset/"
            }
        },
        {
            "historyRecordId": "2026-07-01T09:00:00Z#migrated",
            "databaseId": "my-database",
            "assetId": "my-asset",
            "recordDate": "2026-07-01T09:00:00Z",
            "changeSource": "create",
            "changeUserId": "SYSTEM_USER",
            "assetSnapshot": { "assetName": "My Asset" },
            "migratedRecord": true
        }
    ],
    "NextToken": "eyJkYXRhYmFzZUlkOmFzc2V0SWQiOiAi..."
}
```

The `assetSnapshot` object is open-schema: snapshot fields may grow over time, and consumers should render whatever keys are present. Archive and unarchive records include `archivedReason`/`unarchivedReason` in the snapshot when a reason was provided. Records with `migratedRecord: true` were backfilled by the deployment data migration from inferred data.

**Error Responses:**

| Status | Description                                                                                                             |
| ------ | ----------------------------------------------------------------------------------------------------------------------- |
| `400`  | Invalid parameters or pagination token.                                                                                 |
| `403`  | Not authorized to view this asset's history. A caller without read access also gets this for a missing asset.           |
| `404`  | Asset not found, for a caller who may read the asset's archived record (for example an admin or a database-admin role). |
| `500`  | Internal server error.                                                                                                  |

---

## Related resources

-   [Databases API](databases.md) -- Manage the databases assets belong to
-   [Files API](files.md) -- Upload, move, and stream an asset's files
-   [Zip Downloads API](zip-downloads.md) -- Download files, folders, or a whole asset as one archive
-   [Asset Versions API](asset-versions.md) -- Create, inspect, and revert asset versions
-   [Comments API](comments.md) -- Attach review comments to an asset version
-   [Metadata API](metadata.md) -- Manage asset and file metadata
-   [Asset Links API](asset-links.md) -- Relate assets to one another
