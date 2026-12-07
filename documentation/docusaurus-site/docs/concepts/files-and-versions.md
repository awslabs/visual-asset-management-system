# Files and Versions

**Files** are the individual Amazon S3 objects that make up an [asset](assets.md). VAMS provides a comprehensive set of file operations including upload, download, move, copy, archive, and permanent delete. Two distinct versioning mechanisms work together: Amazon S3 object versioning for individual files, and VAMS asset versions for point-in-time snapshots of the entire asset.

## What files represent

Each file in VAMS corresponds to a single Amazon S3 object stored within an asset's prefix. Files can be organized into virtual folders using Amazon S3 key prefixes, and each file can carry its own metadata, attributes, and a primary type designation.

### File properties

| Property                    | Description                                                                        |
| --------------------------- | ---------------------------------------------------------------------------------- |
| `fileName`                  | The name of the file (last segment of the key).                                    |
| `key`                       | The full Amazon S3 object key.                                                     |
| `relativePath`              | The path relative to the asset root.                                               |
| `isFolder`                  | Whether this entry represents a virtual folder.                                    |
| `size`                      | File size in bytes.                                                                |
| `dateCreatedCurrentVersion` | Timestamp of the current Amazon S3 version.                                        |
| `versionId`                 | The Amazon S3 version ID of the current version.                                   |
| `storageClass`              | The Amazon S3 storage class (e.g., `STANDARD`).                                    |
| `isArchived`                | Whether the file is currently archived (has a delete marker).                      |
| `primaryType`               | The file's primary type designation (see [Primary file type](#primary-file-type)). |
| `previewFile`               | Path to a preview image for this specific file.                                    |

## File operations

Copy, move, rename, unarchive, revert, and setting the primary type keep the content type and the other content headers (`Content-Encoding`, `Content-Disposition`, `Content-Language`, `Cache-Control`, and `Expires`) of the file version they copy from. The final copy of an upload keeps the content headers of the staged object, so a workflow output keeps the content type it was written with.

### Upload

Files are uploaded using a multipart upload process:

1. **Initialize** -- Request upload URLs by providing the file names, sizes, and number of parts. VAMS creates multipart upload sessions in Amazon S3 and returns pre-signed URLs for each part.
2. **Upload parts** -- Upload file data directly to Amazon S3 using the pre-signed URLs.
3. **Complete** -- Notify VAMS that all parts have been uploaded. VAMS completes the multipart upload in Amazon S3.

VAMS supports uploading up to 1,000 files per request, with a maximum of 1,500 total parts across all files. A request whose pre-signed URL response would be too large for the API, which can happen below 1,500 parts when file names are long and use non-ASCII characters, is refused; see [Upload request size limits](../troubleshooting/known-limitations.md#upload-request-size-limits). Zero-byte files are supported with special handling (no multipart upload needed).

Uploading to a path that already exists in the asset adds a new Amazon S3 version of that file; nothing is refused or asked. Uploading to the path of an archived file restores it, with the uploaded content as its new current version. The web upload page marks both cases in its preview before the upload starts.

:::info[Upload types]
Two upload types are supported: `assetFile` for regular asset files, and `assetPreview` for asset-level preview images. Preview uploads accept exactly one file.
:::

### Download

File downloads are served through pre-signed Amazon S3 URLs that expire after a configurable timeout (default: 24 hours), or earlier if the credentials that signed them expire first. Downloads can target:

-   A specific file by key.
-   A specific Amazon S3 version by `versionId`.
-   A file as it existed in a particular asset version by `assetVersionId` or `assetVersionIdAlias`.

:::warning[isDistributable flag]
Downloads are only available when the parent asset's `isDistributable` flag is set to `true`. See [Assets -- The isDistributable flag](assets.md#the-isdistributable-flag).
:::

### Move and rename

Moving or renaming a file creates a copy at the destination path and archives (soft-deletes) the source. Both source and destination paths are relative to the asset root.

```json
{
    "sourcePath": "/models/old-name.glb",
    "destinationPath": "/models/new-name.glb"
}
```

### Copy

Files can be copied within the same asset, to a different asset in the same database, or across databases entirely. When copying across databases, file metadata is merged into the destination.

| Parameter               | Required | Description                                                |
| ----------------------- | -------- | ---------------------------------------------------------- |
| `sourcePath`            | Yes      | Relative path of the source file within the current asset. |
| `destinationPath`       | Yes      | Relative path for the copy in the destination asset.       |
| `destinationAssetId`    | No       | Target asset ID. If omitted, copies within the same asset. |
| `destinationDatabaseId` | No       | Target database ID. If omitted, uses the same database.    |

:::tip[Cross-database copy]
When copying a file to a different database, the operation copies the Amazon S3 object from the source bucket to the destination bucket. File metadata is also copied to the destination asset's metadata tables.
:::

### Create folder

Virtual folders can be created within an asset by specifying a relative key ending with `/`. Folders are represented as zero-byte Amazon S3 objects and serve as organizational containers in the file tree.

```json
{
    "relativeKey": "textures/high-res/"
}
```

### Archive (soft delete)

Archiving a file creates an Amazon S3 delete marker on the object, which hides the file from normal listing operations without removing any version history. Archived files can be restored later.

-   Single files can be archived by path.
-   All files in a folder can be archived at once by setting `isPrefix: true` (`/sub` is the folder `/sub/`).

### Unarchive (restore)

Unarchiving copies the most recent content version of an archived file forward as its new current version, so the file is visible again. The delete marker and the file's complete version history remain intact.

### Permanent delete

Permanent deletion removes a file and all of its Amazon S3 versions irreversibly. This operation requires explicit confirmation via `confirmPermanentDelete: true`.

-   Single files or entire prefixes can be permanently deleted.
-   All Amazon S3 object versions are removed -- the data cannot be recovered.

### Revert file version

Reverting a file copies the content from a previous Amazon S3 version to create a new current version. This operation does not delete any existing versions -- it adds a new version with the content of the specified older version.

## Asset versions vs. file versions

VAMS has two complementary versioning systems that serve different purposes.

```mermaid
graph TB
    subgraph "Asset Version (VAMS snapshot)"
        AV["Asset Version v3\n(Amazon DynamoDB record)"]
        AV --> FRef1["model.glb @ S3 version abc123"]
        AV --> FRef2["texture.png @ S3 version def456"]
        AV --> FRef3["config.json @ S3 version ghi789"]
    end

    subgraph "File Versions (Amazon S3)"
        FV1["model.glb"]
        FV1 --> V1a["S3 version abc123 (latest)"]
        FV1 --> V1b["S3 version xyz987 (previous)"]
        FV1 --> V1c["S3 version lmn654 (oldest)"]

        FV2["texture.png"]
        FV2 --> V2a["S3 version def456 (latest)"]
        FV2 --> V2b["S3 version opq321 (previous)"]
    end

    style AV fill:#e8eaf6,stroke:#3f51b5,color:#1a237e
    style FRef1 fill:#e3f2fd,stroke:#1976d2,color:#0d47a1
    style FRef2 fill:#e3f2fd,stroke:#1976d2,color:#0d47a1
    style FRef3 fill:#e3f2fd,stroke:#1976d2,color:#0d47a1
    style V1a fill:#e8f5e9,stroke:#388e3c,color:#1b5e20
    style V1b fill:#e8f5e9,stroke:#388e3c,color:#1b5e20
    style V1c fill:#e8f5e9,stroke:#388e3c,color:#1b5e20
    style V2a fill:#e8f5e9,stroke:#388e3c,color:#1b5e20
    style V2b fill:#e8f5e9,stroke:#388e3c,color:#1b5e20
```

### File versions (Amazon S3)

File versions are managed automatically by Amazon S3 versioning on the asset bucket:

-   Every upload or modification to a file creates a new Amazon S3 version.
-   Each version has a unique `versionId` assigned by Amazon S3.
-   Previous versions are retained and accessible by version ID.
-   Archiving a file creates a delete marker (a special version) rather than removing data.
-   Permanent deletion of a specific version removes only that version from Amazon S3.

When viewing file details with `includeVersions: true`, the response lists all Amazon S3 versions including:

| Property          | Description                                                                     |
| ----------------- | ------------------------------------------------------------------------------- |
| `versionId`       | The Amazon S3 version identifier.                                               |
| `lastModified`    | When this version was created.                                                  |
| `size`            | Size of this version in bytes.                                                  |
| `isLatest`        | Whether this is the current version.                                            |
| `storageClass`    | Amazon S3 storage class for this version.                                       |
| `isArchived`      | Whether this version is a delete marker.                                        |
| `assetVersionIds` | Which asset versions reference this file version.                               |
| `changeSource`    | How this version was created (see [File change history](#file-change-history)). |
| `changeUserId`    | User (or `SYSTEM_USER`) that created this version.                              |

Each version also carries change provenance fields (`changeWorkflowId`, `changeWorkflowExecutionId`, `changeAssetIdFrom`, `changeDatabaseIdFrom`, `changeAssetFilePathFrom`, `changeAssetFileVersionFrom`) for workflow-produced, copied, moved, renamed, reverted, and primary-type-changed versions. See [File change history](#file-change-history) for details.

### Asset versions (VAMS snapshots)

Asset versions are higher-level snapshots managed by VAMS in Amazon DynamoDB:

-   Each asset version records the exact Amazon S3 `versionId` of every file at the time the snapshot was created.
-   Creating an asset version does not duplicate any Amazon S3 data -- it only records references.
-   Asset versions can include versioned metadata snapshots (metadata and attribute values at the time of the snapshot).
-   Reverting to an asset version creates new Amazon S3 versions of files to restore the recorded state.

### How they work together

| Scenario                | File Version (Amazon S3)                              | Asset Version (VAMS)                           |
| ----------------------- | ----------------------------------------------------- | ---------------------------------------------- |
| Upload a new file       | New Amazon S3 version created automatically           | No asset version created automatically         |
| Modify an existing file | New Amazon S3 version created automatically           | No asset version created automatically         |
| Create asset version    | No change to Amazon S3                                | Snapshot records current Amazon S3 version IDs |
| Revert to asset version | New Amazon S3 versions created by copying old content | New asset version created as the revert target |
| Archive a file          | Delete marker created in Amazon S3                    | No change to existing asset versions           |

:::tip[When to create asset versions]
Asset versions are most useful at milestone points: after completing a round of edits, before sharing with a client, or when a processing pipeline produces final outputs. They let you return to a known-good state across all files simultaneously.
:::

## File change history

VAMS records change provenance for each file version, capturing how the version was created and which user (or system process) created it. This makes it possible to trace the origin of any file version across uploads, pipeline runs, copies, moves, and archive operations.

Each tracked file version records a change source, the responsible user, and -- where applicable -- the workflow or source location that produced it. The change source is returned as the `changeSource` field on file and version responses.

| Change source        | Description                                                                                                                                                                                                                                           |
| -------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `direct`             | The version was written, or the delete marker made, straight in Amazon S3 (outside VAMS), for a new file and for a later overwrite or delete, or the version was written by VAMS before v2.6.0, which stamped no change source. Shown as "Direct S3". |
| `upload`             | The version was created through a VAMS file upload.                                                                                                                                                                                                   |
| `workflowExecution`  | The version was produced by a pipeline workflow execution.                                                                                                                                                                                            |
| `fileCopy`           | The version was created by copying a file.                                                                                                                                                                                                            |
| `fileMove`           | The version was created by moving a file.                                                                                                                                                                                                             |
| `fileRename`         | The version was created by renaming a file.                                                                                                                                                                                                           |
| `fileArchive`        | The version is a delete marker created by archiving the file.                                                                                                                                                                                         |
| `fileUnarchive`      | The version was created by unarchiving (restoring) the file.                                                                                                                                                                                          |
| `assetArchive`       | The version is a delete marker created by archiving the asset.                                                                                                                                                                                        |
| `assetUnarchive`     | The version was restored by unarchiving the asset.                                                                                                                                                                                                    |
| `fileRevert`         | The version was created by reverting the file to a prior version.                                                                                                                                                                                     |
| `fileMetadataUpdate` | The version was created by changing the file's primary type.                                                                                                                                                                                          |
| `fileRelocate`       | The version was copied to a new key by the v2.7 upgrade step `assetLocationFileToFolder` (a `move`) from a source version that had no provenance record; it starts no workflow.                                                                       |

A version that the upgrade step `assetLocationFileToFolder` copied to a new key (a `move`) keeps the provenance of the version it was copied from, so its `changeSource` still says who wrote that content and how, and it also carries `relocatedBy: fileRelocate`, which file listings, file details and version history return. The web app shows both, for example "Direct S3 · relocated (upgrade)". When the source version had no provenance record, the step writes one for the copy with `changeSource` `fileRelocate`, so the copy reads "File Relocate (upgrade)". Every other version returns `relocatedBy` as `null`.

For copy, move, and rename operations, the source location (`changeAssetIdFrom`, `changeDatabaseIdFrom`, `changeAssetFilePathFrom`) and the source Amazon S3 version (`changeAssetFileVersionFrom`) are recorded. For file revert operations, `changeAssetFileVersionFrom` records the Amazon S3 version that was reverted to; for a primary type change, the version whose content the new version keeps. For workflow-produced versions, the originating `changeWorkflowId` and `changeWorkflowExecutionId` are recorded.

Provenance is recorded as each version is created, and is surfaced in two places:

-   **File listings and current-file details** show the current version's change source and the user who created it.
-   **Version history** (file details requested with versions included) shows the full per-version provenance, including workflow and source-location fields.

Every file version and every delete marker has a change source, by one rule: its provenance record; else, for a version, the change source its own Amazon S3 object metadata names (a version VAMS wrote keeps what VAMS stamped on it); else `direct`. A version without a record and without a VAMS change source stamp reads `direct` whether it was written straight to Amazon S3 or by a VAMS release earlier than v2.6.0, which wrote no stamp: its data does not say which. A delete marker carries no metadata, so one without a record was made straight in Amazon S3 and reads `direct`; VAMS records the markers it makes itself (archive, and the source of a move or rename). Only a folder has no change source, and a version whose provenance record or object could not be read when the request ran (its change fields are then empty, never `direct`).

Bucket sync records the change source of a file written straight to Amazon S3 for its first version and every later one, of each version of a folder's existing files when the folder becomes an asset's location (a `bucketExistingKey` asset), and of a delete marker made straight in Amazon S3. A version deleted by its version id leaves the version list, so it gets no record. An import of a folder whose files have many versions takes proportionally longer, because each version is read and recorded. The upgrade step `fileVersionHistoryBackfill` records the versions and delete markers that have no record (see [Update the solution](../deployment/update-the-solution.md#v26-to-v27)).

A delete marker VAMS made without a record reads `direct` too: the marker a move or rename leaves at the source (of the file and of each preview file that moves with it), the markers of the preview files an archive archives with their file, and the marker of a preview companion of another extension that a workflow output replaced, when the deployment holds them from a release that did not record them. `fileVersionHistoryBackfill` records a move or rename source marker as `fileMove` or `fileRename` with the user who made it when the moved copy names that file and the version right before the marker as its source, and every other such marker as `direct`.

The same per-version provenance is available from the CLI for scripted review -- see [CLI: Files](../cli/commands/files.md#file-info). For how the records are stored, see the [Asset File Version History Storage Table](../architecture/data-model.md#asset-file-version-history-storage-table).

## File metadata and file attributes

Files support two distinct data annotation mechanisms:

### File metadata

File metadata follows the same metadata system as asset-level metadata. Metadata values are typed (string, number, boolean, date, JSON) and can be validated against metadata schemas when the database has `restrictMetadataOutsideSchemas` enabled.

File metadata is keyed by `databaseId:assetId:filePath` and `metadataKey`, allowing each file to have its own set of metadata fields independent of other files in the same asset.

### File attributes

File attributes are a simpler key-value store where both keys and values are strings. Attributes are useful for lightweight annotations that do not require type validation or schema enforcement.

File attributes are stored in a separate Amazon DynamoDB table from metadata, keyed by the same `databaseId:assetId:filePath` composite key.

:::info[Metadata vs. attributes]
Use **metadata** when you need typed values, schema validation, or versioning with asset snapshots. Use **attributes** for simple string-only annotations that do not need schema governance.
:::

## Preview files

Individual files within an asset can have associated preview images. Preview files follow a naming convention:

```
{originalFileName}.previewFile.{extension}
```

For example, a file named `pump.e57` might have a preview at `pump.e57.previewFile.gif`. Allowed preview extensions are `.png`, `.jpg`, `.jpeg`, `.svg`, `.gif`, `.webp`, and `.bmp`.

Preview files are typically generated by processing pipelines (such as the 3D thumbnail pipeline, or the media preview pipeline for images, TGA/TIFF and video) but can also be uploaded manually. A generated preview is always under 5 MiB. `.tga`, `.tif` and `.tiff` are not accepted as uploaded previews because browsers cannot display them; the media preview pipeline writes a JPEG preview for them. The `previewFile` property in the file listing response contains the path to the preview if one exists.

A file can have more than one preview object, for example a `.gif` from one pipeline run and a `.png` from a later run in another format, or an uploaded preview beside a generated one. VAMS attaches one of them: a preview that is not archived is preferred over an archived one, and among those the most recently written object is used. The file listing, the version listing, the file information response and the asset export all apply this rule, so `previewFile` holds the same value in each.

:::note[Asset previews vs. file previews]
**Asset previews** are single representative images for the entire asset, stored at the `previewLocation`. **File previews** are per-file thumbnail images stored alongside the files using the `.previewFile.{ext}` naming pattern. These are separate concepts.
:::

## Primary file type

Each file can be assigned a `primaryType` designation that indicates its role within the asset:

| Value                 | Description                                                                                     |
| --------------------- | ----------------------------------------------------------------------------------------------- |
| `primary`             | The main/primary file in the asset.                                                             |
| `lod1` through `lod5` | Level-of-detail variants, from highest (lod1) to lowest (lod5).                                 |
| `other`               | A custom type. Requires a `primaryTypeOther` string (up to 30 characters) to describe the type. |
| _(empty string)_      | Clears any previously set primary type.                                                         |

Primary type metadata is stored as Amazon S3 object metadata on the file itself, making it accessible even when reading the file directly from Amazon S3.

Setting or clearing a primary type writes the file as a new Amazon S3 version with the same content, recorded with the change source `fileMetadataUpdate`. Because the content is unchanged, that version does not start `fileUpload` workflow triggers.

## Folder structure within assets

Assets support virtual folder hierarchies using Amazon S3 key prefixes. For example:

```
asset-001/
    model.glb
    textures/
        diffuse.png
        normal.png
    documentation/
        readme.txt
```

Folders can be created explicitly (as zero-byte Amazon S3 objects with a trailing `/`) or implicitly by uploading files with path separators in their relative keys.

When listing files, you can filter by prefix to view only files within a specific folder:

```
prefix=textures/
```

## File type restrictions

File upload restrictions operate at two levels:

1. **System-wide restrictions** -- Certain file extensions (`.exe`, `.dll`, `.bat`, `.jar`, `.cmd`, etc.) are always blocked on upload, regardless of database settings. A list of blocked MIME types applies to the content type Amazon S3 reports for a stored file; it does not refuse an upload. See [Blocked File Types](../architecture/security.md#blocked-file-types).
2. **Database-level restrictions** -- When `restrictFileUploadsToExtensions` is configured on a database, only files whose names end with one of the listed extensions can be uploaded. An extension starts with a dot and can contain letters, digits, `_` and further dots, so `.x_t` and a multi-part extension such as `.tar.gz` can be listed; the match is case-insensitive. The web interface and the CLI check the names before the upload starts, and the API refuses the rest.

## Cross-database file copy with metadata

When copying a file from one database to another, VAMS performs the following:

1. Copies the Amazon S3 object from the source bucket to the destination bucket.
2. Copies file metadata from the source to the destination, merging it into the destination's metadata tables.
3. The copy creates a new Amazon S3 object in the destination -- subsequent changes to the source do not affect the copy.

:::info[Metadata merging]
If the destination file already has metadata with the same keys, the copy operation updates those keys with the source values. Metadata keys that exist only in the destination are preserved.
:::

## Viewing files

VAMS includes 26 built-in viewer plugins that render files directly in the browser. When you select a file in the file manager, VAMS opens it in the viewer that supports its file extension, or, when several viewers support it, lets you choose one from a dropdown unless the top-priority viewer is configured to open automatically. Viewers cover 3D models, point clouds, Gaussian splats, USD scenes, images, video, audio, documents, and tabular data.

For the complete list of supported file viewers and extensions, see [File Viewers](viewers.md).

## What's next

-   Learn about the parent data model: [Assets](assets.md)
-   Understand metadata and schema governance: [Metadata and Schemas](metadata-and-schemas.md)
-   Explore how pipelines process files: [Pipelines and Workflows](pipelines-and-workflows.md)
-   Browse all file viewers: [File Viewers](viewers.md)
