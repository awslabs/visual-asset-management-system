# Asset Versions API

The Asset Versions API provides version management for assets, including creating version snapshots, updating version metadata, archiving versions, and reverting to previous versions. Each version captures the state of an asset's files at a point in time.

:::info[Authorization]
All endpoints require a valid JWT token in the `Authorization` header. Asset version operations are subject to two-tier Casbin authorization on the parent asset.
:::

:::note[Free-text whitespace]
Surrounding whitespace is removed from a submitted `comment` before the length constraint is applied and before the value is stored, so a subsequent read returns the trimmed value. A padded value whose trimmed length falls below the documented minimum is rejected with `400`. Interior whitespace is preserved.
:::

---

## List asset versions

Retrieves all versions for an asset.

```
GET /database/{databaseId}/assets/{assetId}/getVersions
```

### Path parameters

| Parameter    | Type   | Required | Description         |
| ------------ | ------ | -------- | ------------------- |
| `databaseId` | string | Yes      | Database identifier |
| `assetId`    | string | Yes      | Asset identifier    |

### Query parameters

| Parameter       | Type    | Required | Default | Description                                                                |
| --------------- | ------- | -------- | ------- | -------------------------------------------------------------------------- |
| `maxItems`      | number  | No       | `1000`  | Maximum number of items to return. Maximum `1000`                          |
| `pageSize`      | number  | No       | `1000`  | Number of items per page. Maximum `1000`                                   |
| `startingToken` | string  | No       | `null`  | Pagination token from a previous response                                  |
| `showArchived`  | boolean | No       | `false` | Include archived versions, and also list the versions of an archived asset |

A `maxItems` or `pageSize` above `1000` is rejected with `400`. For the token pattern, see
[Pagination](overview.md#pagination).

### Response

```json
{
    "versions": [
        {
            "Version": "1",
            "DateModified": "2026-03-15T10:30:00Z",
            "Comment": "Initial version",
            "description": "",
            "createdBy": "user@example.com",
            "isCurrent": true,
            "fileCount": 12,
            "versionAlias": "v1.0",
            "isArchived": false,
            "assetId": "my-asset",
            "databaseId": "my-database"
        }
    ],
    "NextToken": null
}
```

### Error responses

| Status | Description                                    |
| ------ | ---------------------------------------------- |
| `400`  | Invalid parameters                             |
| `403`  | Not authorized to view versions for this asset |
| `404`  | Asset not found                                |
| `500`  | Internal server error                          |

---

## Get a specific asset version

Retrieves details for a specific asset version.

```
GET /database/{databaseId}/assets/{assetId}/getVersion/{assetVersionId}
```

### Path parameters

| Parameter        | Type   | Required | Description         |
| ---------------- | ------ | -------- | ------------------- |
| `databaseId`     | string | Yes      | Database identifier |
| `assetId`        | string | Yes      | Asset identifier    |
| `assetVersionId` | string | Yes      | Version identifier  |

### Query parameters

| Parameter      | Type    | Required | Default | Description                              |
| -------------- | ------- | -------- | ------- | ---------------------------------------- |
| `showArchived` | boolean | No       | `false` | Also find a version of an archived asset |

### Response

Returns a single version object with full details including file listings. Each file's `relativeKey` is its path in the stored form, whichever form the version was created with: the path without its leading `/` for a plain path (`models/a.glb` for `/models/a.glb`), and the path as it is for a path that starts with `//` (`//x.glb`).

### Error responses

| Status | Description                              |
| ------ | ---------------------------------------- |
| `400`  | Invalid parameters, or version not found |
| `403`  | Not authorized to view this version      |
| `404`  | Asset not found                          |
| `500`  | Internal server error                    |

---

## Create an asset version

Creates a new version snapshot of the asset's current state.

```
POST /database/{databaseId}/assets/{assetId}/createVersion
```

### Path parameters

| Parameter    | Type   | Required | Description         |
| ------------ | ------ | -------- | ------------------- |
| `databaseId` | string | Yes      | Database identifier |
| `assetId`    | string | Yes      | Asset identifier    |

### Request body

| Field            | Type    | Required | Description                                                                                          |
| ---------------- | ------- | -------- | ---------------------------------------------------------------------------------------------------- |
| `comment`        | string  | Yes      | Comment for the version (1-256 characters).                                                          |
| `useLatestFiles` | boolean | No       | When `true`, snapshot the latest files in the asset's S3 bucket. Defaults to `false`.                |
| `files`          | array   | No       | Explicit list of files and their S3 versions to include. Required unless `useLatestFiles` is `true`. |
| `versionAlias`   | string  | No       | Human-readable version alias (up to 64 characters).                                                  |

Provide either `useLatestFiles` set to `true` or a non-empty `files` list; the two are mutually exclusive. Each entry in `files` is an object with `relativeKey`, `versionId` (S3 version ID), and an optional `isArchived` flag. A `relativeKey` is the file's path in the asset, with or without its leading `/` (`/models/a.glb` and `models/a.glb` name the same file). The version stores the path without that `/`, so its file list shows `models/a.glb`. A path that starts with `//` names the file whose key has an empty segment after the asset's folder (`//x` is `{location}/x`, another file than `/x`), and the version stores it as `//x`. A request whose `files` name the same file twice (with and without the slash) or name a path made only of `/` answers `400`.

### Request body example

```json
{
    "comment": "Updated building model with revised floor 3",
    "useLatestFiles": true,
    "versionAlias": "v1.1"
}
```

### Response

```json
{
    "success": true,
    "message": "Asset version created successfully",
    "assetId": "my-asset",
    "assetVersionId": "v-abc123def",
    "operation": "create",
    "timestamp": "2026-03-15T10:30:00Z"
}
```

### Error responses

| Status | Description           |
| ------ | --------------------- |
| `400`  | Invalid parameters    |
| `403`  | Not authorized        |
| `500`  | Internal server error |

---

## Update an asset version

Updates the alias or comment on an existing asset version.

```
PUT /database/{databaseId}/assets/{assetId}/assetversions/{assetVersionId}
```

### Path parameters

| Parameter        | Type   | Required | Description         |
| ---------------- | ------ | -------- | ------------------- |
| `databaseId`     | string | Yes      | Database identifier |
| `assetId`        | string | Yes      | Asset identifier    |
| `assetVersionId` | string | Yes      | Version identifier  |

### Request body

| Field          | Type   | Required | Description                     |
| -------------- | ------ | -------- | ------------------------------- |
| `versionAlias` | string | No       | Human-readable version alias    |
| `comment`      | string | No       | Updated comment for the version |

### Request body example

```json
{
    "versionAlias": "v2.0-release",
    "comment": "Production-ready version"
}
```

### Response

```json
{
    "success": true,
    "message": "Asset version updated successfully",
    "assetId": "my-asset",
    "assetVersionId": "v-abc123",
    "operation": "update",
    "timestamp": "2026-03-15T10:30:00Z"
}
```

### Error responses

| Status | Description           |
| ------ | --------------------- |
| `400`  | Invalid parameters    |
| `403`  | Not authorized        |
| `500`  | Internal server error |

---

## Archive an asset version

Archives an asset version, making it read-only.

```
POST /database/{databaseId}/assets/{assetId}/assetversions/{assetVersionId}/archive
```

### Path parameters

| Parameter        | Type   | Required | Description         |
| ---------------- | ------ | -------- | ------------------- |
| `databaseId`     | string | Yes      | Database identifier |
| `assetId`        | string | Yes      | Asset identifier    |
| `assetVersionId` | string | Yes      | Version identifier  |

### Response

```json
{
    "success": true,
    "message": "Asset version archived successfully",
    "assetId": "my-asset",
    "assetVersionId": "v-abc123",
    "operation": "archive",
    "timestamp": "2026-03-15T10:30:00Z"
}
```

### Error responses

| Status | Description                                                                                                 |
| ------ | ----------------------------------------------------------------------------------------------------------- |
| `400`  | Invalid parameters, or an attempt to archive the current version. Set a different version as current first. |
| `403`  | Not authorized                                                                                              |
| `500`  | Internal server error                                                                                       |

---

## Unarchive an asset version

Restores a previously archived asset version.

```
POST /database/{databaseId}/assets/{assetId}/assetversions/{assetVersionId}/unarchive
```

### Path parameters

Same as [Archive an asset version](#archive-an-asset-version).

### Response

```json
{
    "success": true,
    "message": "Asset version unarchived successfully",
    "assetId": "my-asset",
    "assetVersionId": "v-abc123",
    "operation": "unarchive",
    "timestamp": "2026-03-15T10:30:00Z"
}
```

### Error responses

| Status | Description           |
| ------ | --------------------- |
| `400`  | Invalid parameters    |
| `403`  | Not authorized        |
| `500`  | Internal server error |

---

## Revert to an asset version

Reverts the asset to the state captured in a specific version, as a new version. Each file the revert copies forward is recorded as a file revert (`fileRevert`) and starts each matching `fileUpload` workflow, also when a workflow wrote the version being restored. A file the revert cannot copy is listed in `skippedFiles` and the request still succeeds when another file is restored; this includes a file whose user metadata, with the keys the revert records, would pass the 2 KB Amazon S3 user-metadata limit. When the version names files and none of them is restored, the revert answers `400` and creates no version.

```
POST /database/{databaseId}/assets/{assetId}/revertAssetVersion/{assetVersionId}
```

### Path parameters

| Parameter        | Type   | Required | Description                     |
| ---------------- | ------ | -------- | ------------------------------- |
| `databaseId`     | string | Yes      | Database identifier             |
| `assetId`        | string | Yes      | Asset identifier                |
| `assetVersionId` | string | Yes      | Version identifier to revert to |

### Request body

| Field            | Type    | Required | Description                                                                                                                                                                                                                                                                                                                                             |
| ---------------- | ------- | -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `comment`        | string  | Yes      | Comment for the new version created by the revert (1-256 characters).                                                                                                                                                                                                                                                                                   |
| `revertMetadata` | boolean | No       | When `true`, also revert the asset's metadata and the metadata and attributes of the files the revert restores; other files keep theirs. Requires the metadata delete permission (the `DELETE` method on the asset's metadata route, and on its file metadata route when the version holds files, and delete access to the asset). Defaults to `false`. |

### Request body example

```json
{
    "comment": "Reverting to floor plan revision 2",
    "revertMetadata": false
}
```

### Response

```json
{
    "success": true,
    "message": "Asset version reverted successfully",
    "assetId": "my-asset",
    "assetVersionId": "v-abc123",
    "operation": "revert",
    "timestamp": "2026-03-15T10:30:00Z",
    "skippedFiles": null
}
```

### Error responses

| Status | Description                              |
| ------ | ---------------------------------------- |
| `400`  | Invalid parameters or version not found  |
| `400`  | No file of the version could be restored |
| `403`  | Not authorized                           |
| `500`  | Internal server error                    |

A file the revert cannot restore (its version was permanently deleted, it belongs to another asset stored inside this asset's location, or the copy failed) is listed in `skippedFiles`, and the new version holds the files that were restored. When the version names files and none of them is restored, the revert answers `400` with a message naming the files, creates no version, and leaves the asset's current version unchanged. A revert to a version that names no file creates an empty version.

---

## Related resources

-   [Assets API](assets.md) -- Manage the assets that versions belong to
-   [Files API](files.md) -- Manage files within asset versions
-   [Subscriptions API](subscriptions.md) -- Subscribe to asset version change notifications
-   [Workflows API](workflows.md) -- Execute workflows that process assets and create outputs
