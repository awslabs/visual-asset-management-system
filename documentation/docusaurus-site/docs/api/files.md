# Files

This page documents the file operation endpoints in the VAMS API. These endpoints manage individual files within assets, including listing, moving, copying, archiving, uploading, and streaming.

For asset-level operations, see [Assets](assets.md). For file metadata, see [Metadata](metadata.md).

---

## Concepts

-   **File**: An individual object stored in S3 within an asset's directory structure. Files can be organized in folders.
-   **File Version**: S3 object versions tracked through bucket versioning. VAMS also tracks file versions within asset version snapshots.
-   **Primary File Type**: A designation that marks a file as the primary representative of a particular type within an asset (e.g., the primary `.ifc` file).
-   **Preview File**: A generated or uploaded preview image (`.previewFile.gif`, `.previewFile.jpg`, `.previewFile.png`) associated with a specific file. `previewFile` names the file's newest preview that is not archived; a listing with `includeArchived=true` names the newest archived preview when the file has no other.
-   **Archive**: Soft-deletion of a file using S3 delete markers. Archived files can be unarchived.
-   **File path**: How a request names a file of the asset (`filePath`, `sourcePath`, `destinationPath`, an upload's `relativeKey`, a stream path, a download key, a workflow input's `relativeFileKey`). Send the file's path in the asset with its leading `/`, the file list's `relativePath`. A value with a leading `/` is always a path in the asset: `/a1/cloud.laz` in an asset stored at `a1/` is the file `a1/a1/cloud.laz` of a subfolder named like the asset, and `/` followed by the asset's location key is a path too. A value without a leading `/` is the file's full S3 key (the file list's `key`) when it is one of the asset's keys, and otherwise a path in the asset. Exactly one leading `/` is the marker, so `//x` names the key `a1//x` (an empty segment right after the location); the file list shows such a file at `//x`, and the web file manager shows it in a folder named `/`. Every value names a key inside the requesting asset; a value with a `..` segment is refused.

---

## Endpoints

### List Files

`GET /database/{databaseId}/assets/{assetId}/listFiles`

Returns a list of all files in the specified asset, including file metadata, sizes, and archive status.

**Request Parameters:**

| Parameter         | Location | Type    | Required | Description                                                                                                                                                                                                                                                                          |
| ----------------- | -------- | ------- | -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `databaseId`      | path     | string  | Yes      | Database identifier.                                                                                                                                                                                                                                                                 |
| `assetId`         | path     | string  | Yes      | Asset identifier.                                                                                                                                                                                                                                                                    |
| `maxItems`        | query    | integer | No       | Maximum number of files to return. Default: `10000`. Maximum: `30000`.                                                                                                                                                                                                               |
| `pageSize`        | query    | integer | No       | Page size for pagination. Default: `100`, or `1500` when `basic` is `true`. Maximum: `10000`. A page whose response would pass the 6 MB Lambda response limit (for example a full page of files with very long non-ASCII names) is refused with `400`; request a smaller `pageSize`. |
| `startingToken`   | query    | string  | No       | Continuation token from a previous response.                                                                                                                                                                                                                                         |
| `includeArchived` | query    | boolean | No       | Include archived files. Default: `false`. Archived files are returned on the first page only, beside that page's current files.                                                                                                                                                      |
| `showArchived`    | query    | boolean | No       | When `true`, also lists the files of an archived asset. An archived asset's listing always includes its archived files, each with `isArchived: true`. Default: `false`. See [Reading an archived asset](assets.md#reading-an-archived-asset).                                        |

**Response:**

```json
{
    "items": [
        {
            "fileName": "building.ifc",
            "key": "asset-001/models/building.ifc",
            "relativePath": "/models/building.ifc",
            "isFolder": false,
            "size": 15728640,
            "dateCreatedCurrentVersion": "2024-06-15T10:30:00Z",
            "versionId": "abc123",
            "etag": "d41d8cd98f00b204e9800998ecf8427e",
            "storageClass": "STANDARD",
            "isArchived": false,
            "primaryType": "primary",
            "previewFile": "/models/building.ifc.previewFile.png",
            "changeSource": "upload",
            "changeUserId": "user@example.com",
            "changeWorkflowId": null,
            "changeWorkflowExecutionId": null
        },
        {
            "fileName": "textures",
            "key": "asset-001/textures/",
            "relativePath": "/textures/",
            "isFolder": true,
            "size": 0,
            "dateCreatedCurrentVersion": "2024-06-15T10:30:00Z",
            "isArchived": false
        }
    ],
    "NextToken": "eyJ..."
}
```

`key` is the full Amazon S3 object key, which starts with the asset's base key. `relativePath` is the file's path under that base key, which is also what File Info returns. An asset whose base key names one object (created with a `bucketExistingKey` that named a file, and not yet converted to a folder by the upgrade step `assetLocationFileToFolder`) holds that object at `relativePath` `/{file name}`, every key under `{key}/` at the path after the key (`{key}/sub/x.obj` is `/sub/x.obj`), and its previews `{key}.previewFile.{ext}`. A file under `{key}/` named exactly like the object is listed one level down, at `/{file name}/{file name}` (its previews at `/{file name}/{file name}.previewFile.{ext}`), so every file has its own path. Other keys that start with the same characters are not part of it. A path of such an asset never names a key outside it, an upload at `/{file name}` writes a new version of the object (a workflow output at that path is refused), its file cannot be moved or renamed, and a file route given `/` alone answers `400`: delete and archive with a `message` that contains `Cannot delete the top-level asset folder` or `Cannot archive the top-level asset folder`, and the other file and stream routes with one that contains `Requested file is not part of this asset`. Download resolves `/` to the object.

`changeSource` and `changeUserId` describe how the current version of each file was created. When `changeSource` is `workflowExecution`, `changeWorkflowId` and `changeWorkflowExecutionId` name the workflow and execution that wrote it; they are `null` for every other change source, and in `basic` mode, which performs no per-object read. A file whose current version the upgrade step `assetLocationFileToFolder` relocated (a `move`) returns the provenance of the version it was copied from, plus `relocatedBy: fileRelocate`; `relocatedBy` is `null` for every other file. For such a file the listing reads these fields from the current version's file version history record; for every other file it reads them from the object's metadata, and `changeSource` is `direct` when the object carries none (a file written straight to Amazon S3, or by a VAMS version that stamped no change source). With `includeArchived`, an archived file shows its current delete marker's change source: the marker's file version history record (for example `fileArchive`), else `direct`. In full mode every file has a `changeSource` unless its version could not be read: a failed read of the object or of its file version history record leaves the change fields `null`, never `direct`. Folders, and every item in `basic` mode, return `null`. With `assetVersionId`, each file shows the change fields of the version the asset version holds, not of its current version.

**Error Responses:**

| Status | Description                                 |
| ------ | ------------------------------------------- |
| `400`  | Invalid parameters.                         |
| `403`  | Not authorized to list files in this asset. |
| `404`  | Database or asset not found.                |
| `500`  | Internal server error.                      |

---

### Get File Info

`GET /database/{databaseId}/assets/{assetId}/fileInfo`

Retrieves detailed information about a specific file, including S3 metadata, version history, and archive status.

**Request Parameters:**

| Parameter         | Location | Type    | Required | Description                                                             |
| ----------------- | -------- | ------- | -------- | ----------------------------------------------------------------------- |
| `databaseId`      | path     | string  | Yes      | Database identifier.                                                    |
| `assetId`         | path     | string  | Yes      | Asset identifier.                                                       |
| `filePath`        | query    | string  | Yes      | The relative file path (e.g., `/models/building.ifc`).                  |
| `includeVersions` | query    | boolean | No       | When `true`, include the file's version history in the `versions` list. |
| `showArchived`    | query    | boolean | No       | When `true`, also finds a file of an archived asset. Default: `false`.  |

**Response:**

```json
{
    "fileName": "building.ifc",
    "key": "asset-001/models/building.ifc",
    "relativePath": "/models/building.ifc",
    "isFolder": false,
    "size": 15728640,
    "contentType": "application/octet-stream",
    "lastModified": "2024-06-15T10:30:00Z",
    "etag": "d41d8cd98f00b204e9800998ecf8427e",
    "storageClass": "STANDARD",
    "isArchived": false,
    "primaryType": "primary",
    "previewFile": "/models/building.ifc.previewFile.png",
    "changeSource": "upload",
    "changeUserId": "user@example.com",
    "changeWorkflowId": null,
    "changeWorkflowExecutionId": null,
    "versions": [
        {
            "versionId": "abc123",
            "lastModified": "2024-06-15T10:30:00Z",
            "size": 15728640,
            "isLatest": true
        }
    ]
}
```

The `versions` list is present only when `includeVersions` is `true`. `changeWorkflowId` and `changeWorkflowExecutionId` name the workflow and execution that wrote the current version when `changeSource` is `workflowExecution`, and are `null` otherwise; each entry in `versions` carries the same pair for that version. `relocatedBy` is `fileRelocate` on the current version and on each entry in `versions` that the upgrade step `assetLocationFileToFolder` relocated (a `move`); `changeSource` then still names how the content was first written. It is `null` otherwise. For every file, File Info takes the current version's `changeSource`, `changeUserId`, `changeWorkflowId`, `changeWorkflowExecutionId` and `relocatedBy` from that version's file version history record when it has one, so they match its entry in `versions`; a version with no record keeps the values in the object's metadata, and one whose metadata names `fileRelocate` also returns `relocatedBy: fileRelocate`, as its record does once the upgrade step `fileVersionHistoryBackfill` has written it. Every version and delete marker has a `changeSource`, by one rule: its file version history record; else, for a version, the change source its own object metadata names (a VAMS write whose record is missing keeps what VAMS stamped on it); else `direct`, a version written or a delete marker made straight in Amazon S3, or a version written by a VAMS version that stamped no change source. For an archived file the current version is its delete marker. `changeSource` is `null` only for a folder and for a version or marker whose object or file version history record could not be read (it is never `direct` because a read failed).

**Error Responses:**

| Status | Description                                                          |
| ------ | -------------------------------------------------------------------- |
| `400`  | Invalid parameters, missing `filePath` parameter, or file not found. |
| `403`  | Not authorized to view this file.                                    |
| `404`  | Asset not found.                                                     |
| `500`  | Internal server error.                                               |

---

### Move/Rename File

`POST /database/{databaseId}/assets/{assetId}/moveFile`

Moves or renames a file within the asset. This copies the file to the new location and deletes the original. The copy runs within the request, so moving a large file can take longer than the Amazon API Gateway integration timeout; see [API Gateway Timeout for Large Operations](../troubleshooting/known-limitations.md#api-gateway-timeout-for-large-operations).

A `sourcePath` of `/`, or one that resolves to the entry the file list shows at `/`, names the top-level asset folder: for an asset stored at `a1/`, its full key `a1/`, and for an asset created from one Amazon S3 object, its companion folder `{key}/`. These requests return `400` with a `message` that contains `Cannot move or rename the top-level asset folder`, and nothing is moved. A `destinationPath` that resolves to that entry returns `400` with a `message` that contains `Cannot move or rename a file onto the top-level asset folder`, also when no object exists at that key. A file moved onto any other `destinationPath` whose key ends in `/` (a folder entry, such as `/sub/`, `//` or `{key}//`) returns `400` with a `message` that contains `Cannot move or rename a file onto a folder`; name a file in the folder instead. `/a1/` is the subfolder named like the asset (key `a1/a1/`).

**Request Parameters:**

| Parameter    | Location | Type   | Required | Description          |
| ------------ | -------- | ------ | -------- | -------------------- |
| `databaseId` | path     | string | Yes      | Database identifier. |
| `assetId`    | path     | string | Yes      | Asset identifier.    |

**Request Body:**

```json
{
    "sourcePath": "/models/old-name.ifc",
    "destinationPath": "/models/new-name.ifc"
}
```

| Field             | Type   | Required | Description                 |
| ----------------- | ------ | -------- | --------------------------- |
| `sourcePath`      | string | Yes      | Current relative file path. |
| `destinationPath` | string | Yes      | New relative file path.     |

**Response:**

```json
{
    "success": true,
    "message": "File moved successfully",
    "affectedFiles": ["/models/new-name.ifc"]
}
```

**Error Responses:**

| Status | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| ------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `400`  | Invalid parameters, source file not found, destination already exists, the source or the destination is the top-level asset folder, a file's destination is a folder, the source is the file of a single-file asset (`The file of a single-file asset cannot be moved or renamed.`), the destination file name has a blocked extension, the destination name carries the `.previewFile.` marker reserved for preview files (`The destination file name is reserved for preview files.`), or object metadata over the 2 KB Amazon S3 limit ("The file could not be stored: its asset ID, file path or user name is too long for the object metadata Amazon S3 allows"; see [Object Metadata Size](../troubleshooting/known-limitations.md#object-metadata-size)). |
| `403`  | Not authorized to modify files in this asset.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| `500`  | Internal server error.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |

---

### Copy File

`POST /database/{databaseId}/assets/{assetId}/copyFile`

Copies a file within the same asset or to a different asset. Supports cross-database copying when `destinationDatabaseId` is provided. The copy runs within the request, so copying a large file can take longer than the Amazon API Gateway integration timeout; see [API Gateway Timeout for Large Operations](../troubleshooting/known-limitations.md#api-gateway-timeout-for-large-operations).

A `destinationPath` that resolves to the entry the destination asset's file list shows at `/` (`/`, its full key such as `a1/` for an asset stored at `a1/`, or the companion folder `{key}/` of an asset created from one Amazon S3 object) returns `400` with a `message` that contains `Cannot copy a file onto the top-level asset folder`, also when no object exists at that key, and nothing is copied. A file copied onto any other `destinationPath` whose key ends in `/` (a folder entry, such as `/sub/`, `//` or `{key}//`) returns `400` with a `message` that contains `Cannot copy a file onto a folder`.

**Request Parameters:**

| Parameter    | Location | Type   | Required | Description                 |
| ------------ | -------- | ------ | -------- | --------------------------- |
| `databaseId` | path     | string | Yes      | Source database identifier. |
| `assetId`    | path     | string | Yes      | Source asset identifier.    |

**Request Body:**

```json
{
    "sourcePath": "/models/building.ifc",
    "destinationPath": "/models/building-copy.ifc",
    "destinationAssetId": "asset-002",
    "destinationDatabaseId": "other-database"
}
```

| Field                   | Type   | Required | Description                                 |
| ----------------------- | ------ | -------- | ------------------------------------------- |
| `sourcePath`            | string | Yes      | Source file relative path.                  |
| `destinationPath`       | string | Yes      | Destination file relative path.             |
| `destinationAssetId`    | string | No       | Target asset ID (defaults to same asset).   |
| `destinationDatabaseId` | string | No       | Target database ID for cross-database copy. |

**Response:**

```json
{
    "success": true,
    "message": "File copied successfully",
    "affectedFiles": ["/models/building-copy.ifc"]
}
```

**Error Responses:**

| Status | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| ------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `400`  | Invalid parameters, source file not found, the destination is the top-level asset folder or another folder, the destination file name has a blocked extension, the destination name carries the `.previewFile.` marker reserved for preview files (`The destination file name is reserved for preview files.`), or object metadata over the 2 KB Amazon S3 limit ("The file could not be stored: its asset ID, file path or user name is too long for the object metadata Amazon S3 allows"; see [Object Metadata Size](../troubleshooting/known-limitations.md#object-metadata-size)). A copy to another asset or database of a file whose asset is quarantined without an exception, when the deployment sets `app.compliance.quarantineBlocksDownload` (`message` "Asset is quarantined and its files cannot be copied to another asset"); a copy within the asset is not refused. |
| `403`  | Not authorized to copy files. A caller who may not read the source asset or write the destination asset receives `403` whatever the asset's compliance state.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| `500`  | Internal server error.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |

---

### Delete File

`DELETE /database/{databaseId}/assets/{assetId}/deleteFile`

Permanently deletes a file from the asset. This removes all versions of the file from S3, and every version of the auxiliary data derived from it, such as previews and viewer files. It also removes the file's metadata, attributes and version records, so the asset's versions no longer list the file.

When Amazon S3 does not delete every version of every file under a prefix, the request returns `400`. The files that were deleted lose their metadata, attributes, version records and auxiliary data, and the remaining files keep theirs, so the delete can be retried. When Amazon S3 does not delete every version of a single file, or its previews cannot be listed, the request returns `400` and the file keeps its previews, auxiliary data and records. When the file is deleted but one of its previews is not, the request returns `400`: the file loses its metadata, version records and auxiliary data, the preview that was kept keeps its version records, and deleting the file again removes it.

In an asset the upgrade step `assetLocationFileToFolder` converted with a `move`, deleting the moved file (`/{name}`, the asset's former single file) also deletes the old versions the move left at its former key and its previews' former keys, before the file itself, as the permanent delete of the asset does. When Amazon S3 does not delete them, the request returns `400` and the file keeps everything. While the move is still `pending`, a delete of the moved file returns `400` naming the upgrade step, also before the move has written the file's first copy.

A `filePath` of `/` names the top-level asset folder, and so does a path that resolves to the entry the file list shows at `/`, whether `isPrefix` is `true` or `false`: for an asset stored at `a1/`, its full key `a1/`, and for an asset created from one Amazon S3 object, its companion folder `{key}/`. These requests return `400` with a `message` that contains `Cannot delete the top-level asset folder`, and nothing is deleted. A path with a leading `/` is a path in the asset, so `/a1/` is the subfolder named like the asset (key `a1/a1/`) and deletes only that subfolder. An empty `filePath` is refused as an invalid parameter (`400`) before any file is looked up.

:::danger[Irreversible Operation]
This permanently deletes the file and all its versions. Consider using [Archive File](#archive-file) for soft-deletion instead.
:::

**Request Parameters:**

| Parameter    | Location | Type   | Required | Description          |
| ------------ | -------- | ------ | -------- | -------------------- |
| `databaseId` | path     | string | Yes      | Database identifier. |
| `assetId`    | path     | string | Yes      | Asset identifier.    |

**Request Body:**

```json
{
    "filePath": "/models/building.ifc",
    "isPrefix": false,
    "confirmPermanentDelete": true
}
```

| Field                    | Type    | Required | Description                                                                                                                                                            |
| ------------------------ | ------- | -------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `filePath`               | string  | Yes      | Relative file path to delete.                                                                                                                                          |
| `isPrefix`               | boolean | No       | When `true`, `filePath` names a folder and every file in it is deleted; a trailing `/` is added when missing, so `/sub` never selects `/sub.txt`. Defaults to `false`. |
| `confirmPermanentDelete` | boolean | Yes      | Safety confirmation. Must be `true`; the operation errors when it is not `true`.                                                                                       |

**Response:**

```json
{
    "success": true,
    "message": "File deleted successfully",
    "affectedFiles": ["/models/building.ifc"]
}
```

**Error Responses:**

| Status | Description                                                                                                                                                                                          |
| ------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `400`  | Invalid parameters, `confirmPermanentDelete` not set to `true`, the top-level asset folder, file not found, or Amazon S3 did not delete every version of the file or of every file under the prefix. |
| `403`  | Not authorized to delete files in this asset.                                                                                                                                                        |
| `500`  | Internal server error.                                                                                                                                                                               |

---

### Archive File

`DELETE /database/{databaseId}/assets/{assetId}/archiveFile`

Soft-deletes a file by creating an S3 delete marker. The file can be restored using [Unarchive File](#unarchive-file).

A `filePath` of `/`, or a path that resolves to the entry the file list shows at `/` (`isPrefix` `true` or `false`), such as `a1/` (its full key) for an asset stored at `a1/` or the companion folder `{key}/` of an asset created from one Amazon S3 object, returns `400` with a `message` that contains `Cannot archive the top-level asset folder`, and nothing is archived. `/a1/` is the subfolder named like the asset (key `a1/a1/`) and archives only that subfolder. An empty `filePath` is refused as an invalid parameter (`400`) before any file is looked up.

**Request Parameters:**

| Parameter    | Location | Type   | Required | Description          |
| ------------ | -------- | ------ | -------- | -------------------- |
| `databaseId` | path     | string | Yes      | Database identifier. |
| `assetId`    | path     | string | Yes      | Asset identifier.    |

**Request Body:**

```json
{
    "filePath": "/models/building.ifc",
    "isPrefix": false
}
```

| Field      | Type    | Required | Description                                                                                                                                                             |
| ---------- | ------- | -------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `filePath` | string  | Yes      | Relative file path to archive.                                                                                                                                          |
| `isPrefix` | boolean | No       | When `true`, `filePath` names a folder and every file in it is archived; a trailing `/` is added when missing, so `/sub` never selects `/sub.txt`. Defaults to `false`. |

**Response:**

```json
{
    "success": true,
    "message": "File archived successfully",
    "affectedFiles": ["/models/building.ifc"]
}
```

**Error Responses:**

| Status | Description                                                                            |
| ------ | -------------------------------------------------------------------------------------- |
| `400`  | Invalid parameters, the top-level asset folder, or file not found or already archived. |
| `403`  | Not authorized to archive files in this asset.                                         |
| `500`  | Internal server error.                                                                 |

---

### Unarchive File

`POST /database/{databaseId}/assets/{assetId}/unarchiveFile`

Restores a previously archived file by copying its most recent content version forward as the new current version. The new version is recorded with change source `fileUnarchive`. Archived preview files of the file are restored the same way.

**Request Parameters:**

| Parameter    | Location | Type   | Required | Description          |
| ------------ | -------- | ------ | -------- | -------------------- |
| `databaseId` | path     | string | Yes      | Database identifier. |
| `assetId`    | path     | string | Yes      | Asset identifier.    |

**Request Body:**

```json
{
    "filePath": "/models/building.ifc"
}
```

| Field      | Type   | Required | Description                      |
| ---------- | ------ | -------- | -------------------------------- |
| `filePath` | string | Yes      | Relative file path to unarchive. |

**Response:**

```json
{
    "success": true,
    "message": "File unarchived successfully",
    "affectedFiles": ["/models/building.ifc"]
}
```

**Error Responses:**

| Status | Description                                            |
| ------ | ------------------------------------------------------ |
| `400`  | Invalid parameters, or file not found or not archived. |
| `403`  | Not authorized to unarchive files in this asset.       |
| `500`  | Internal server error.                                 |

---

### Create Folder

`POST /database/{databaseId}/assets/{assetId}/createFolder`

Creates a new folder (zero-byte S3 object with trailing slash) within the asset's directory structure.

**Request Parameters:**

| Parameter    | Location | Type   | Required | Description          |
| ------------ | -------- | ------ | -------- | -------------------- |
| `databaseId` | path     | string | Yes      | Database identifier. |
| `assetId`    | path     | string | Yes      | Asset identifier.    |

**Request Body:**

```json
{
    "relativeKey": "/new-folder/"
}
```

| Field         | Type   | Required | Description                                    |
| ------------- | ------ | -------- | ---------------------------------------------- |
| `relativeKey` | string | Yes      | The folder path to create (must end with `/`). |

**Response:**

```json
{
    "message": "Folder created successfully",
    "relativeKey": "/new-folder/"
}
```

**Error Responses:**

| Status | Description                                     |
| ------ | ----------------------------------------------- |
| `400`  | Invalid parameters or folder already exists.    |
| `403`  | Not authorized to create folders in this asset. |
| `500`  | Internal server error.                          |

---

### Revert File Version

`POST /database/{databaseId}/assets/{assetId}/revertFileVersion/{versionId}`

Reverts a file to a specific previous S3 version by copying the old version as the new current version.

A `filePath` of `/`, or one that resolves to the entry the file list shows at `/` (for an asset stored at `a1/`, its full key `a1/`; for an asset created from one Amazon S3 object, its companion folder `{key}/`), names the top-level asset folder. These requests return `400` with a `message` that contains `Cannot revert the top-level asset folder`, and nothing changes.

**Request Parameters:**

| Parameter    | Location | Type   | Required | Description                     |
| ------------ | -------- | ------ | -------- | ------------------------------- |
| `databaseId` | path     | string | Yes      | Database identifier.            |
| `assetId`    | path     | string | Yes      | Asset identifier.               |
| `versionId`  | path     | string | Yes      | The S3 version ID to revert to. |

**Request Body:**

```json
{
    "filePath": "/models/building.ifc"
}
```

| Field      | Type   | Required | Description                   |
| ---------- | ------ | -------- | ----------------------------- |
| `filePath` | string | Yes      | Relative file path to revert. |

**Response:**

```json
{
    "success": true,
    "message": "File version reverted successfully",
    "filePath": "/models/building.ifc",
    "revertedFromVersionId": "abc123",
    "newVersionId": "def456"
}
```

**Error Responses:**

| Status | Description                                                                   |
| ------ | ----------------------------------------------------------------------------- |
| `400`  | Invalid parameters, the top-level asset folder, or file or version not found. |
| `403`  | Not authorized to revert file versions.                                       |
| `500`  | Internal server error.                                                        |

---

### Set Primary File Type

`PUT /database/{databaseId}/assets/{assetId}/setPrimaryFile`

Designates a file as the primary representative of its file type within the asset. Only one file per type can be primary.

The file is written as a new Amazon S3 version with the same content, recorded with change source `fileMetadataUpdate` and, in `changeAssetFileVersionFrom`, the version it was copied from. That version does not start `fileUpload` workflow triggers.

**Request Parameters:**

| Parameter    | Location | Type   | Required | Description          |
| ------------ | -------- | ------ | -------- | -------------------- |
| `databaseId` | path     | string | Yes      | Database identifier. |
| `assetId`    | path     | string | Yes      | Asset identifier.    |

**Request Body:**

```json
{
    "filePath": "/models/building.ifc",
    "primaryType": "primary"
}
```

| Field              | Type   | Required | Description                                                                                                                                                                                                            |
| ------------------ | ------ | -------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `filePath`         | string | Yes      | Relative file path.                                                                                                                                                                                                    |
| `primaryType`      | string | Yes      | The primary type designation. One of `''`, `primary`, `lod1`, `lod2`, `lod3`, `lod4`, `lod5`, `other`.                                                                                                                 |
| `primaryTypeOther` | string | No       | Custom type label. Required when `primaryType` is `other`, and only allowed in that case. A value holding a control character, or `=?` followed later by `?=` (the RFC 2047 encoded-word form), is refused with `400`. |

**Response:**

```json
{
    "success": true,
    "message": "Primary file type set successfully",
    "filePath": "/models/building.ifc",
    "primaryType": "primary"
}
```

**Error Responses:**

| Status | Description                                        |
| ------ | -------------------------------------------------- |
| `400`  | Invalid parameters, or file not found or archived. |
| `403`  | Not authorized to modify file attributes.          |
| `500`  | Internal server error.                             |

---

## Upload Endpoints

### Upload File

`POST /uploads`

Initiates a file upload by returning presigned S3 URLs. For small files, a single presigned PUT URL is returned. For large files (multipart upload), the request is queued for asynchronous processing via SQS.

**Request Body:**

```json
{
    "assetId": "asset-001",
    "databaseId": "my-database",
    "uploadType": "assetFile",
    "files": [
        {
            "relativeKey": "/models/building.ifc",
            "file_size": 15728640,
            "num_parts": 1
        }
    ]
}
```

| Field        | Type   | Required | Description                                                                                    |
| ------------ | ------ | -------- | ---------------------------------------------------------------------------------------------- |
| `assetId`    | string | Yes      | Target asset identifier.                                                                       |
| `databaseId` | string | Yes      | Target database identifier.                                                                    |
| `uploadType` | string | Yes      | Upload target. One of `assetFile` or `assetPreview` (`assetPreview` accepts exactly one file). |
| `files`      | array  | Yes      | Files to initialize the upload for.                                                            |

Each entry in `files` is an object:

| Field         | Type    | Required | Description                                                                           |
| ------------- | ------- | -------- | ------------------------------------------------------------------------------------- |
| `relativeKey` | string  | Yes      | The file's path in the asset, with its leading `/` ([file path](#concepts)).          |
| `file_size`   | integer | No       | File size in bytes. Either `file_size` or `num_parts` must be provided.               |
| `num_parts`   | integer | No       | Number of multipart upload parts. Either `file_size` or `num_parts` must be provided. |

A request accepts at most 1,000 files and 1,500 total parts across all files, and at most 10,000 parts per file; a request over any of these is refused with `400`. Because every part's presigned URL carries the file's key, a request whose estimated response is over 5 MiB is also refused with `400` ("Upload request too large; split the files across several requests") even inside those limits; this can happen when keys are long and use non-ASCII characters. Split such a request, or send fewer, larger parts. See [Upload request size limits](../troubleshooting/known-limitations.md#upload-request-size-limits).

A file's key, which is its asset's location followed by its `relativeKey`, may be at most 998 bytes of UTF-8 in a bucket registered at its root, and the length of the bucket's base prefix less than that otherwise. The upload is staged under a longer key that must fit the 1,024-byte Amazon S3 limit. A longer key is refused with `400` (`VAMS General Error: File key is too long to upload: a file key, including its asset location, may be at most N bytes`, where N is the bound for the asset's bucket), and no multipart upload is created for any file in the request. See [Amazon S3 quotas](../additional/quotas.md#amazon-s3).

A request with any file whose extension is blocked (see Blocked File Types below) is refused with `400`, and no multipart upload is created for any file in it. Every file in the request is checked, so one refusal lists every refused file in that request. An upload split into several requests is refused one request at a time: the VAMS web interface sends at most 50 files per request, fewer for large files, and sends preview files in a request of their own, so once the files of one refusal are removed or renamed, a later request can be refused for its own files. The `message` names the blocked extensions and how many files use them, never a file name, and the body adds `refusedFileIndexes`, the zero-based positions of the refused files in the request's `files` list:

```json
{
    "message": "VAMS General Error: Files contain an unsupported file extension: 2 files use .bat, .exe, which uploads do not accept. Remove these files from the upload, or rename a file whose extension is wrong, then start the upload again.",
    "refusedFileIndexes": [1, 3]
}
```

Every other `400` from this route carries `message` only.

**Response:**

```json
{
    "uploadId": "upload-12345",
    "files": [
        {
            "relativeKey": "/models/building.ifc",
            "uploadIdS3": "multipart-upload-id",
            "numParts": 1,
            "partUploadUrls": [
                {
                    "PartNumber": 1,
                    "UploadUrl": "https://bucket.s3.amazonaws.com/...?X-Amz-..."
                }
            ]
        }
    ],
    "message": "Upload initialized successfully"
}
```

**Error Responses:**

| Status | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| ------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `400`  | Invalid parameters, asset not found, a blocked file extension or one the database does not allow, a file key over the upload bound, a request over a per-request limit described above, or object metadata over the 2 KB Amazon S3 limit ("The file could not be stored: its asset ID, file path or user name is too long for the object metadata Amazon S3 allows"; see [Object Metadata Size](../troubleshooting/known-limitations.md#object-metadata-size)). |
| `403`  | Not authorized to upload files to this asset.                                                                                                                                                                                                                                                                                                                                                                                                                   |
| `429`  | Rate limit exceeded: at most 20 upload initializations per user per minute. The `Retry-After` header gives the seconds to wait (60).                                                                                                                                                                                                                                                                                                                            |
| `503`  | The per-user limit could not be evaluated, so the request is refused. The `Retry-After` header gives the seconds to wait (60).                                                                                                                                                                                                                                                                                                                                  |
| `500`  | Internal server error.                                                                                                                                                                                                                                                                                                                                                                                                                                          |

:::info[Blocked File Types]
For security, certain file extensions are blocked: `.jar`, `.java`, `.com`, `.php`, `.reg`, `.pif`, `.bak`, `.dll`, `.exe`, `.nat`, `.cmd`, `.lnk`, `.docm`, `.dotm`, `.xlsm`, `.xltm`, `.xlam`, `.pptm`, `.potm`, `.ppsm`, `.ppam`, `.sldm`, `.vbs`, `.bat`. The destination file name of a move, rename or copy gets the same extension check. The blocked MIME type list does not refuse an upload; see [Blocked File Types](../architecture/security.md#blocked-file-types).
:::

:::info[Single-file assets]
For an asset whose base key names one object (created on a file and not yet converted by the upgrade step `assetLocationFileToFolder`), a `relativeKey` of `/{file name}` uploads a new version of that object, `/{file name}.previewFile.{ext}` writes its own preview `{key}.previewFile.{ext}`, and any other `relativeKey` lands under `{key}/`. A pipeline output at `/{file name}` is refused with `A workflow output cannot replace the file of a single-file asset. Write the output under another file name or folder.` The run then ends `FAILED`, and its error names the file with that message: `The asset file write-back failed. Writing output file '{file name}' into the asset failed: A workflow output cannot replace the file of a single-file asset. Write the output under another file name or folder.`
:::

:::info[Preview File Extensions]
An `assetPreview` file, and any file-level preview companion (a `relativeKey` containing `.previewFile.`) inside an `assetFile` upload, must carry one of `.png`, `.jpg`, `.jpeg`, `.svg`, `.gif`, `.webp`, or `.bmp`. For a companion each extension is the text after a `.previewFile.` marker, up to the next marker, and every one must be allowed: `model.gltf.previewFile.p.png` is read as `.p.png` and refused, and `m.glb.previewFile.png.previewFile.webp` is read as `.png` and `.webp` and accepted. One offending file rejects the entire request with `400`; no multipart upload is created for any file in it.
:::

---

### Complete Upload

`POST /uploads/{uploadId}/complete`

Completes a multipart file upload by signaling that all parts have been uploaded.

**Request Parameters:**

| Parameter  | Location | Type   | Required | Description                                            |
| ---------- | -------- | ------ | -------- | ------------------------------------------------------ |
| `uploadId` | path     | string | Yes      | The upload identifier from the initial upload request. |

**Request Body:**

```json
{
    "assetId": "asset-001",
    "databaseId": "my-database",
    "uploadType": "assetFile",
    "files": [
        {
            "relativeKey": "/models/building.ifc",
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

| Field        | Type   | Required | Description                                          |
| ------------ | ------ | -------- | ---------------------------------------------------- |
| `assetId`    | string | Yes      | Target asset identifier.                             |
| `databaseId` | string | Yes      | Target database identifier.                          |
| `uploadType` | string | Yes      | Upload target. One of `assetFile` or `assetPreview`. |
| `files`      | array  | Yes      | Completed files, each with its uploaded parts.       |

Each entry in `files` is an object with `relativeKey`, `uploadIdS3`, and a `parts` array of `{ "PartNumber", "ETag" }` objects. An empty `parts` array completes a file initialized as `zero-byte`. For any other file it cancels the file: the multipart upload is aborted, nothing is stored, and the file's result has `success: false`.

**Response:**

```json
{
    "message": "Upload completed successfully",
    "uploadId": "upload-12345",
    "assetId": "asset-001",
    "assetType": "3d",
    "fileResults": [
        {
            "relativeKey": "/models/building.ifc",
            "uploadIdS3": "multipart-upload-id",
            "success": true
        }
    ],
    "overallSuccess": true,
    "largeFileAsynchronousHandling": false
}
```

A file over 1 GiB is processed asynchronously: its result has `success: true` and `largeFileAsynchronousHandling: true`, and it counts toward `overallSuccess`, also when every file in the upload is that large. The file appears in the asset when the copy finishes. Files over 5 GiB are copied by the large object copy engine, which has no time limit. Read each such file's outcome with [Get Upload Status](#get-upload-status).

**Error Responses:**

| Status | Description                                                                                                                                                                                       |
| ------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `400`  | Invalid upload ID, upload not found, missing parts, or `VAMS General Error: Upload has already been completed.` (a completed upload whose record is kept for its asynchronously processed files). |
| `403`  | Not authorized to upload files to this asset.                                                                                                                                                     |
| `500`  | Internal server error.                                                                                                                                                                            |

---

### Get Upload Status

`GET /uploads/{uploadId}`

Returns the outcome of each file an upload accepted for asynchronous processing. Completion keeps the record of an upload with such a file, with status `processing_async` and one `PENDING` entry per file. Each file then becomes `SUCCEEDED` or `FAILED`, and the upload `completed` or `completed_with_errors`. The record is kept for 7 days. A user upload whose files all landed at completion has no record; the upload a workflow execution makes to store its pipeline outputs keeps its record with status `completed` or `completed_with_errors`, so it answers `200`.

**Request Parameters:**

| Parameter    | Location | Type   | Required | Description                                            |
| ------------ | -------- | ------ | -------- | ------------------------------------------------------ |
| `uploadId`   | path     | string | Yes      | The upload identifier from the initial upload request. |
| `assetId`    | query    | string | Yes      | The asset the upload targets.                          |
| `databaseId` | query    | string | Yes      | The database of the asset.                             |

**Response:**

```json
{
    "uploadId": "upload-12345",
    "databaseId": "my-database",
    "assetId": "asset-001",
    "status": "completed_with_errors",
    "asyncFiles": [
        {
            "relativeKey": "/scans/site.e57",
            "status": "SUCCEEDED",
            "error": "",
            "updatedAt": "2026-11-06T10:15:00Z"
        },
        {
            "relativeKey": "/scans/site-2.e57",
            "status": "FAILED",
            "error": "The file could not be processed into the asset.",
            "updatedAt": "2026-11-06T10:20:00Z"
        }
    ]
}
```

`asyncFiles` is sorted by `relativeKey`. A failed file is not in the asset; upload it again.

**Error Responses:**

| Status | Description                                                                                                                                                                                  |
| ------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `400`  | Invalid parameters.                                                                                                                                                                          |
| `403`  | Not authorized to call this route.                                                                                                                                                           |
| `404`  | Upload not found. Also returned for a user upload whose files all landed at completion (it has no record), a record past its 7 days, another database, and an asset the caller may not read. |
| `500`  | Internal server error.                                                                                                                                                                       |

The route requires `GET` on the upload's asset. From the CLI, use `vamscli file upload-status` or `vamscli file upload --wait-async`.

---

## Stream Endpoints

Both stream endpoints support two file-delivery modes, selected by the `ALWAYS_REDIRECT_TO_PRESIGNED` toggle in the corresponding Lambda handler (`streamAsset` and `streamAuxiliaryPreviewAsset`):

-   **Presigned-redirect mode** (`ALWAYS_REDIRECT_TO_PRESIGNED = True`): every request returns a `307 Temporary Redirect` whose `Location` is a short-lived Amazon S3 presigned URL. The client follows the redirect and fetches the bytes directly from the asset (or auxiliary) S3 bucket, which is CORS-enabled and supports native HTTP `Range` requests. This removes the 6&nbsp;MB Lambda response limit and the base64 encoding overhead, and offloads byte transfer from the Lambda to S3.
-   **Inline mode** (`ALWAYS_REDIRECT_TO_PRESIGNED = False`): files at or under approximately 4.4&nbsp;MB are returned inline as the response body (base64-encoded for binary content), and only larger files fall back to the `307` presigned redirect.

:::warning[Send no `Authorization` header to the presigned URL]
The redirect target carries its own authorization in the query string, and Amazon S3 rejects a request presenting two authorization mechanisms. Standard clients strip the header automatically on a cross-host redirect; a client that re-adds its VAMS token or API key to the redirected request receives `400 Bad Request` from Amazon S3.
:::

:::warning[Presigned-redirect mode is required on API Gateway REST APIs]
Under the API Gateway REST API, inline binary delivery requires the API-wide `binaryMediaTypes` to include `*/*`, which is incompatible with the CORS `OPTIONS` preflight (it breaks the preflight's MOCK integration). Because of this, `ALWAYS_REDIRECT_TO_PRESIGNED` must be `True` so that all files are delivered by presigned redirect. The inline path is retained for potential future use (for example, a different API front-end that does not have this constraint).

The trade-off of always redirecting is an extra request hop (the redirect to S3) on every file fetch. Clients that issue many small requests — such as octree or 3D tile streaming viewers fetching numerous metadata and tile files — incur the redirect cost per request and load more slowly than with inline delivery.

:::note[Distribution control]
Both stream endpoints require the asset's `isDistributable` flag to be `true`. When it is `false` they return `403` regardless of the caller's role permissions, as do the download endpoints. See [The isDistributable flag](../concepts/assets.md#the-isdistributable-flag).
:::
:::

### Stream Asset File

`GET /database/{databaseId}/assets/{assetId}/download/stream/{proxy+}`

Streams a file from an asset. Supports HTTP range requests for partial content delivery, which enables seeking in video/audio files and progressive loading of large files. The Range request is served by S3 on the redirected presigned URL (presigned-redirect mode) or by the API directly (inline mode).

`HEAD /database/{databaseId}/assets/{assetId}/download/stream/{proxy+}`

Returns file metadata (size, content type) without the file body.

**Request Parameters:**

| Parameter             | Location | Type   | Required | Description                                                         |
| --------------------- | -------- | ------ | -------- | ------------------------------------------------------------------- |
| `databaseId`          | path     | string | Yes      | Database identifier.                                                |
| `assetId`             | path     | string | Yes      | Asset identifier.                                                   |
| `{proxy+}`            | path     | string | Yes      | The relative file path within the asset.                            |
| `versionId`           | query    | string | No       | Amazon S3 version ID of a specific file version.                    |
| `assetVersionId`      | query    | string | No       | VAMS asset version ID; the file version recorded in it is resolved. |
| `assetVersionIdAlias` | query    | string | No       | Alias of a VAMS asset version, resolved the same way.               |

Supply at most one of `versionId`, `assetVersionId` and `assetVersionIdAlias`. Supplying more than one
returns `400` with a message naming the three. Supplying none streams the current version.

**Response:**

In presigned-redirect mode, returns `307 Temporary Redirect` with a `Location` header pointing at an S3 presigned URL; the client follows it to retrieve the raw file content (with S3 serving `206 Partial Content` for range requests). In inline mode, files at or under ~4.4&nbsp;MB return the raw file content directly with appropriate `Content-Type` and `Content-Length` headers (`206 Partial Content` for range requests), and larger files return the `307` redirect.

**Error Responses:**

| Status | Description                                                                                                                                                                                                                                                                                              |
| ------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `400`  | The asset is quarantined without an exception and the deployment sets `app.compliance.quarantineBlocksDownload` (`message` "Asset is quarantined and cannot be downloaded"). A file's `{file}.previewFile.{ext}` preview image with an allowed image extension and no version parameter is still served. |
| `403`  | Not authorized to stream this file, whether or not the asset exists; or, for a caller allowed to stream it, the asset is not marked distributable.                                                                                                                                                       |
| `404`  | Asset or file not found; answered only to a caller allowed to stream the asset.                                                                                                                                                                                                                          |
| `500`  | Internal server error.                                                                                                                                                                                                                                                                                   |

---

### Stream Auxiliary Preview Asset

`GET /database/{databaseId}/assets/{assetId}/auxiliaryPreviewAssets/stream/{proxy+}`

Streams auxiliary preview files (e.g., Potree octree data, generated viewer files) from the auxiliary S3 bucket. These files are non-versioned and typically generated by processing pipelines. Delivery follows the same presigned-redirect / inline modes described under [Stream Endpoints](#stream-endpoints).

`HEAD /database/{databaseId}/assets/{assetId}/auxiliaryPreviewAssets/stream/{proxy+}`

Returns file metadata without the file body.

**Request Parameters:**

| Parameter    | Location | Type   | Required | Description                                                    |
| ------------ | -------- | ------ | -------- | -------------------------------------------------------------- |
| `databaseId` | path     | string | Yes      | Database identifier.                                           |
| `assetId`    | path     | string | Yes      | Asset identifier.                                              |
| `{proxy+}`   | path     | string | Yes      | The viewer data path `{file}/preview/{data path}` (see below). |

A file's viewer data lives in its own `preview/` folder, so the path is the file, then `/preview/`, then the data path a pipeline wrote (for example `scans/site.laz/preview/PotreeViewer/metadata.json`). The file part names a file the asset holds in either form, for folder and single-file assets:

-   its path in the asset with its leading `/`, the file list's `relativePath` (`/scans/site.laz`, so the request path has two slashes after `stream`);
-   its full S3 key, the `key` the file list returns (`vams/a1/scans/site.laz` for an asset in a bucket registered under the base prefix `vams/`), the form the web viewers send for a file the list showed.

The file part follows the [file path](#concepts) rule: a leading `/` marks the path in the asset, so `/a1/cloud.laz` in an asset stored at `a1/` is the file `a1/a1/cloud.laz` of a subfolder named like the asset, never `a1/cloud.laz`. A path without a leading `/` that starts with the asset's location key is read as the full key, and any other path as the path in the asset. URL-encode each segment and keep the slashes, so a viewer that reads the files beside `metadata.json` can resolve them. A path that names no file of this asset is refused with `400` and a `message` that contains `Requested file is not part of this asset`, and the data of another asset nested in this asset's folder answers `404`.

**Response:**

In presigned-redirect mode, returns `307 Temporary Redirect` with a `Location` header pointing at an S3 presigned URL that the client follows to retrieve the file. In inline mode, files at or under ~4.4&nbsp;MB return the raw file content directly with appropriate headers, and larger files return the `307` redirect.

**Error Responses:**

| Status | Description                                                                                                                                                                                                                                                                                  |
| ------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `400`  | The path names no file of this asset (a `message` that contains `Requested file is not part of this asset`); or the asset is quarantined without an exception and the deployment sets `app.compliance.quarantineBlocksDownload` (`message` "Asset is quarantined and cannot be downloaded"). |
| `403`  | Not authorized to stream this file, whether or not the asset exists; or, for a caller allowed to stream it, the asset is not marked distributable.                                                                                                                                           |
| `404`  | Asset or file not found; answered only to a caller allowed to stream the asset.                                                                                                                                                                                                              |
| `500`  | Internal server error.                                                                                                                                                                                                                                                                       |

---

## Preview Management

### Delete Asset Preview

`DELETE /database/{databaseId}/assets/{assetId}/deleteAssetPreview`

Deletes the asset-level preview image.

**Request Parameters:**

| Parameter    | Location | Type   | Required | Description          |
| ------------ | -------- | ------ | -------- | -------------------- |
| `databaseId` | path     | string | Yes      | Database identifier. |
| `assetId`    | path     | string | Yes      | Asset identifier.    |

**Response:**

```json
{
    "success": true,
    "message": "Asset preview deleted successfully",
    "assetId": "asset-001"
}
```

**Error Responses:**

| Status | Description                                              |
| ------ | -------------------------------------------------------- |
| `400`  | Invalid parameters, or asset or asset preview not found. |
| `403`  | Not authorized.                                          |
| `500`  | Internal server error.                                   |

---

### Delete Auxiliary Preview Files

`DELETE /database/{databaseId}/assets/{assetId}/deleteAuxiliaryPreviewAssetFiles`

Permanently deletes auxiliary preview files (e.g., Potree viewer data) from the auxiliary bucket for the specified asset, with every stored version.

**Request Parameters:**

| Parameter    | Location | Type   | Required | Description          |
| ------------ | -------- | ------ | -------- | -------------------- |
| `databaseId` | path     | string | Yes      | Database identifier. |
| `assetId`    | path     | string | Yes      | Asset identifier.    |

**Request Body:**

```json
{
    "filePath": "/models/building.ifc"
}
```

| Field      | Type   | Required | Description                                                   |
| ---------- | ------ | -------- | ------------------------------------------------------------- |
| `filePath` | string | Yes      | Relative file path whose auxiliary preview files are deleted. |

**Response:**

```json
{
    "success": true,
    "message": "Auxiliary preview files deleted successfully",
    "filePath": "/models/building.ifc",
    "deletedCount": 12
}
```

**Error Responses:**

| Status | Description                                                                                 |
| ------ | ------------------------------------------------------------------------------------------- |
| `400`  | Invalid parameters, asset not found, or no auxiliary preview files found for the file path. |
| `403`  | Not authorized.                                                                             |
| `500`  | Internal server error.                                                                      |
