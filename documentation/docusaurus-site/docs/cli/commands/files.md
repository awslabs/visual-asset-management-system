---
sidebar_label: Files
title: File Commands
---

# File Commands

Manage files within assets, including upload, listing, folder creation, move, copy, archive, unarchive, permanent deletion, version revert, primary type metadata, and preview management.

:::warning[Asset-relative paths on Windows]
Options that address a location inside an asset — `-p`/`--path`, `--source`, `--dest`, and `--asset-location` — take an asset-relative path that begins with a single `/`, such as `/model.gltf` or `/textures/diffuse.png`. A file path without the leading slash is rejected.

Git Bash, MSYS2, and Cygwin shells on Windows rewrite any argument that begins with `/` into a Windows path before the CLI receives it, and quoting does not prevent it. An argument passed as `-p "/model.gltf"` therefore arrives as `-p "C:/Program Files/Git/model.gltf"`, which either fails validation or resolves to a path the asset does not contain. Prefix the command with `MSYS_NO_PATHCONV=1`, or run it from PowerShell or the Command Prompt, where no rewriting occurs:

```bash
MSYS_NO_PATHCONV=1 vamscli file info -d my-db -a my-asset -p "/model.gltf"
```

:::

---

## file upload

Upload files or a directory to an asset with automatic chunking, multi-sequence batching, progress monitoring, and retry logic.

```bash
vamscli file upload [FILES_OR_DIRECTORY] [OPTIONS]
```

| Option               | Type    | Required    | Description                                                                                                                                           |
| -------------------- | ------- | ----------- | ----------------------------------------------------------------------------------------------------------------------------------------------------- |
| `FILES_OR_DIRECTORY` | PATH    | Conditional | One or more file paths or a single directory (omit when using `--directory`/`--json-input`)                                                           |
| `-d`, `--database`   | TEXT    | Yes         | Database ID                                                                                                                                           |
| `-a`, `--asset`      | TEXT    | Yes         | Asset ID                                                                                                                                              |
| `--directory`        | PATH    | No          | Directory to upload (mutually exclusive with file arguments)                                                                                          |
| `--asset-preview`    | FLAG    | No          | Upload as the asset preview (single file only; not valid with a directory; `.png`, `.jpg`, `.jpeg`, `.svg`, `.gif`, `.webp` or `.bmp`, at most 5 MiB) |
| `--asset-location`   | TEXT    | No          | Folder path in the asset to upload into, with a leading `/` (default: `/`)                                                                            |
| `--recursive`        | FLAG    | No          | Include subdirectories when uploading a directory                                                                                                     |
| `--parallel-uploads` | INTEGER | No          | Maximum parallel part uploads (default: 10)                                                                                                           |
| `--retry-attempts`   | INTEGER | No          | Retry attempts per part (default: 3)                                                                                                                  |
| `--force-skip`       | FLAG    | No          | Auto-skip failed parts after retries are exhausted                                                                                                    |
| `--hide-progress`    | FLAG    | No          | Hide the upload progress display                                                                                                                      |
| `--wait-async`       | FLAG    | No          | Wait until files over 1 GiB, which are processed asynchronously, have landed or failed                                                                |
| `--async-timeout`    | INTEGER | No          | Seconds `--wait-async` waits (default: 3600)                                                                                                          |
| `--json-input`       | TEXT    | No          | JSON parameters as a string or `@file` path; overrides matching command-line options                                                                  |
| `--json-output`      | FLAG    | No          | Output raw JSON response (implies `--hide-progress`)                                                                                                  |

```bash
# Single file
vamscli file upload -d my-db -a my-asset /path/to/file.gltf

# Multiple files
vamscli file upload -d my-db -a my-asset file1.jpg file2.png file3.obj

# Directory upload (recursive)
vamscli file upload -d my-db -a my-asset --directory /path/to/models --recursive

# Asset preview upload
vamscli file upload -d my-db -a my-asset --asset-preview preview.jpg

# Custom asset location
vamscli file upload -d my-db -a my-asset --asset-location /models/v2/ file.gltf

# JSON input from a file, machine-readable output
vamscli file upload --json-input @upload-config.json --json-output
```

:::note[Where a Directory Upload Lands]
A directory upload stores the directory's contents under `--asset-location` (default `/`) and drops the directory's own name: `--directory ./pack` stores `/scene.usda` and `/props/pallet.usda`. This matches the web app's **Upload folder contents** option. To keep the folder name, as the web app's **Upload folder** option does, pass it as the location: `--asset-location /scene/pack/`. Without `--recursive`, only the directory's top-level files are uploaded and its subfolders are skipped, so pass `--recursive` for multi-file content such as USD scenes with sublayers in subfolders. A change to these defaults is tracked in [#1474](https://github.com/awslabs/visual-asset-management-system/issues/1474).
:::

:::note[Upload Limits]
Files are split into parts and grouped into upload sequences. Each sequence is limited to 50 files, 1,000 total parts, and 3 GB; an individual file is limited to 1,000 parts with a 5 GB maximum part size. VamsCLI creates additional sequences automatically, so the total number of files is unbounded (for example, 200 files become 4 sequences of 50). The backend rate-limits upload initialization to 20 sequences per user per minute, which VamsCLI handles with exponential backoff. Files are chunked at 150 MB for files under 15 GB and at 1 GB for larger files. Zero-byte files are supported and created at completion.

A file's key, including its asset location, may be at most 998 bytes of UTF-8 in a bucket registered at its root, and the length of the bucket's base prefix less than that otherwise. The backend refuses an upload sequence that holds a longer key before any of its files is sent. The command lists each of that sequence's files under failed files with the reason, `Failed to initialize upload for sequence 1: Invalid upload data: VAMS General Error: File key is too long to upload: a file key, including its asset location, may be at most N bytes`, where N is the bound for the asset's bucket, and exits non-zero. See [Amazon S3 quotas](../../additional/quotas.md#amazon-s3).
:::

:::note[Failed Files]
A file that was not stored is listed under `Failed files:` with the reason, for example a permission denial (`Failed to initialize upload for sequence 1: Access forbidden. Not Authorized`), a refusal at completion, or a part that Amazon S3 did not accept (`part 2 of 3 did not upload: Amazon S3 answered HTTP 403 (AccessDenied)`), and the command exits non-zero. A refusal at initialization covers the whole upload sequence, up to 50 files, so every file in that sequence carries the same reason, including files the reason does not name. With `--json-output`, each entry of `sequence_results` lists the failed files' relative keys under `failed_files`, the same files with their reasons under `failed_file_errors` (`[{"relative_key": "...", "error": "..."}]`), and, when the whole sequence failed, its `error`. A reason is at most 500 characters, and credentials in it are masked.
:::

:::warning[Per-File Part Limit]
Only individual-file constraint violations stop an upload. A file requiring more than 1,000 parts (about 1,000 GB at 1 GB parts) is rejected; compress very large files before uploading.
:::

:::tip[File Extension Restrictions]
A database can restrict uploads to specific extensions (`restrictFileUploadsToExtensions`). When set, VamsCLI validates every file before upload and reports all violations at once. Asset preview uploads and `.previewFile.` auxiliary files are exempt from that list, but must still carry one of `.png`, `.jpg`, `.jpeg`, `.svg`, `.gif`, `.webp`, or `.bmp`; an empty list or `.all` allows any extension. Use `vamscli database get -d my-db` to view the restrictions.
:::

:::note[Large-File Asynchronous Processing]
A file over 1 GiB completes its upload and is then processed into the asset asynchronously. The result lists each such upload under `async_ingestion` with its status (`processing_async`) and the `vamscli file upload-status` command that checks it later. With `--wait-async` the command waits for the outcome, up to `--async-timeout` seconds, lists each file as `SUCCEEDED` or `FAILED` with a reason, counts a failed file as failed, and exits non-zero when a file failed or the wait timed out. When the status reads stop on an error that is not transient (throttling past the retries, a sign-in that stopped working, a denial, a blocked request), the wait ends: the upload result is still printed, each upload not yet settled is reported `unknown` with the error and its `vamscli file upload-status` command, and the command exits non-zero. The files were uploaded; check them with that command rather than uploading them again.

```bash
vamscli file upload -d my-db -a my-asset scan.e57 --wait-async --async-timeout 7200
```

:::

---

## file upload-status

Show the outcome of the files an upload processes asynchronously (files over 1 GiB).

```bash
vamscli file upload-status [OPTIONS]
```

| Option              | Type | Required | Description                                                   |
| ------------------- | ---- | -------- | ------------------------------------------------------------- |
| `-d`, `--database`  | TEXT | Yes      | Database ID                                                   |
| `-a`, `--asset`     | TEXT | Yes      | Asset ID                                                      |
| `-u`, `--upload-id` | TEXT | Yes      | Upload ID (reported by `file upload` under `async_ingestion`) |
| `--json-input`      | TEXT | No       | JSON parameters as a string or `@file` path                   |
| `--json-output`     | FLAG | No       | Output raw JSON response                                      |

```bash
vamscli file upload-status -d my-db -a my-asset -u <UPLOAD_ID>
vamscli file upload-status -d my-db -a my-asset -u <UPLOAD_ID> --json-output
```

The upload is `processing_async` while a file is `PENDING`, then `completed` or `completed_with_errors`. Each file is `PENDING`, `SUCCEEDED` or `FAILED` with a reason; a failed file is not in the asset, so upload it again. The command exits non-zero when a file failed. The status is kept for 7 days. An upload whose files all landed at completion keeps no status, so the command reports it as not found. The command calls `GET /uploads/{uploadId}`, which needs `GET` on the asset.

---

## file list

List files in an asset with prefix filtering, archived inclusion, asset-version snapshots, pagination, and a fast basic mode.

```bash
vamscli file list [OPTIONS]
```

| Option               | Type    | Required | Description                                                                                                                                                                                                                             |
| -------------------- | ------- | -------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `-d`, `--database`   | TEXT    | Yes      | Database ID                                                                                                                                                                                                                             |
| `-a`, `--asset`      | TEXT    | Yes      | Asset ID                                                                                                                                                                                                                                |
| `--prefix`           | TEXT    | No       | Filter files by prefix                                                                                                                                                                                                                  |
| `--include-archived` | FLAG    | No       | Include archived files                                                                                                                                                                                                                  |
| `--show-archived`    | FLAG    | No       | Also find an archived asset; its files are all archived and always listed                                                                                                                                                               |
| `--asset-version-id` | TEXT    | No       | Return the file list from a specific asset version snapshot                                                                                                                                                                             |
| `--include-metrics`  | FLAG    | No       | Add each file's usage counters (downloads); against a deployment older than this CLI the listing says "this deployment does not return usage metrics" instead of printing counters; `--json-output` carries a `metrics` object per file |
| `--basic`            | FLAG    | No       | Skip expensive lookups for faster listing                                                                                                                                                                                               |
| `--page-size`        | INTEGER | No       | Items per page (passed to the API)                                                                                                                                                                                                      |
| `--starting-token`   | TEXT    | No       | Token for manual pagination (mutually exclusive with `--auto-paginate`)                                                                                                                                                                 |
| `--auto-paginate`    | FLAG    | No       | Automatically fetch all items (default limit: 10,000)                                                                                                                                                                                   |
| `--max-items`        | INTEGER | No       | Maximum total items to fetch; applies only with `--auto-paginate`                                                                                                                                                                       |
| `--json-input`       | TEXT    | No       | JSON parameters as a string or `@file` path                                                                                                                                                                                             |
| `--json-output`      | FLAG    | No       | Output raw JSON response                                                                                                                                                                                                                |

```bash
vamscli file list -d my-db -a my-asset
vamscli file list -d my-db -a my-asset --basic --auto-paginate
vamscli file list -d my-db -a my-asset --prefix "models/"
vamscli file list -d my-db -a my-asset --asset-version-id ver-123 --basic
vamscli file list -d my-db -a my-asset --auto-paginate --max-items 5000 --page-size 500
vamscli file list -d my-db -a my-asset --starting-token "token123" --page-size 200
vamscli file list -d my-db -a my-archived-asset --show-archived
vamscli file list -d my-db -a my-asset --include-metrics
```

:::tip[Basic Mode Performance]
`--basic` skips version checks, preview file processing, and metadata lookups, running approximately 100x faster. Use it for large directories (1000+ files), file counting, and existence checks. The API default page size is 200 in full mode and 1500 in basic mode.
:::

:::note[Pagination Modes]
`--auto-paginate` and `--starting-token` cannot be combined. `--max-items` is a CLI-side aggregation limit (default 10,000) applied only in auto-paginate mode and is never sent to the API; supplying it in manual mode prints a warning and ignores it. `--page-size` is passed to the API in both modes.
:::

Each file entry shows its relative path, size, primary type, and change source on the main line, with the current-version creation date, version ID, Amazon S3 ETag, storage class, preview file, and — for a version written by a workflow execution — the workflow and execution ids (`Change Workflow`, `Change Execution`) listed as indented detail sub-lines. A file whose current version the upgrade step `assetLocationFileToFolder` relocated keeps its original change source and adds the mark, for example `[direct, relocated by fileRelocate]`. Every file has a change source in full mode: a file written straight to Amazon S3, or by VAMS before v2.6.0, shows `[direct]`, and an archived file (`--include-archived`) shows its delete marker's source, for example `[fileArchive by alice]`, or `[direct]` for a delete made straight in Amazon S3. Version-mismatch and permanently-deleted files are flagged. Fields skipped in `--basic` mode (such as version ID and preview file) are omitted. In manual pagination, the response includes a next token to retrieve the following page.

---

## file info

Get detailed information about a single file, optionally including its version history.

```bash
vamscli file info [OPTIONS]
```

| Option               | Type | Required | Description                                 |
| -------------------- | ---- | -------- | ------------------------------------------- |
| `-d`, `--database`   | TEXT | Yes      | Database ID                                 |
| `-a`, `--asset`      | TEXT | Yes      | Asset ID                                    |
| `-p`, `--path`       | TEXT | Yes      | File path to inspect                        |
| `--include-versions` | FLAG | No       | Include version history in the output       |
| `--show-archived`    | FLAG | No       | Also find a file of an archived asset       |
| `--json-input`       | TEXT | No       | JSON parameters as a string or `@file` path |
| `--json-output`      | FLAG | No       | Output raw JSON response                    |

```bash
vamscli file info -d my-db -a my-asset -p "/model.gltf"
vamscli file info -d my-db -a my-asset -p "/model.gltf" --include-versions
```

The output names the current version's change source and the user it is attributed to (`Change Source`, `Changed By`) and, when a workflow execution wrote it, the workflow and execution ids (`Change Workflow`, `Change Execution`) — the same pair the [file info API](../../api/files.md#get-file-info) returns as `changeWorkflowId` / `changeWorkflowExecutionId`. With `--include-versions`, each version lists its version ID, current/previous status, last-modified timestamp, size, associated asset versions, and any change-tracking fields (change source, user, workflow, and originating file path). A version the upgrade step `assetLocationFileToFolder` relocated also prints `Relocated By: fileRelocate`, for the current version and for that version's entry. Every version and delete marker prints a `Change Source`; `direct` is a version written, or a delete marker made, straight in Amazon S3, or a version VAMS wrote before v2.6.0, which stamped no change source.

---

## file create-folder

Create a folder in an asset. A trailing `/` is appended if omitted.

```bash
vamscli file create-folder [OPTIONS]
```

| Option             | Type | Required | Description                                 |
| ------------------ | ---- | -------- | ------------------------------------------- |
| `-d`, `--database` | TEXT | Yes      | Database ID                                 |
| `-a`, `--asset`    | TEXT | Yes      | Asset ID                                    |
| `-p`, `--path`     | TEXT | Yes      | Folder path to create (must end with `/`)   |
| `--json-input`     | TEXT | No       | JSON parameters as a string or `@file` path |
| `--json-output`    | FLAG | No       | Output raw JSON response                    |

```bash
vamscli file create-folder -d my-db -a my-asset -p "/models/subfolder/"
```

---

## file move

Move a file within an asset.

```bash
vamscli file move [OPTIONS]
```

| Option             | Type | Required | Description                                 |
| ------------------ | ---- | -------- | ------------------------------------------- |
| `-d`, `--database` | TEXT | Yes      | Database ID                                 |
| `-a`, `--asset`    | TEXT | Yes      | Asset ID                                    |
| `--source`         | TEXT | Yes      | Source file path                            |
| `--dest`           | TEXT | Yes      | Destination file path                       |
| `--json-input`     | TEXT | No       | JSON parameters as a string or `@file` path |
| `--json-output`    | FLAG | No       | Output raw JSON response                    |

```bash
vamscli file move -d my-db -a my-asset --source "/old/path.gltf" --dest "/new/path.gltf"
```

---

## file copy

Copy a file within an asset, to another asset, or across databases.

```bash
vamscli file copy [OPTIONS]
```

| Option             | Type | Required | Description                                                           |
| ------------------ | ---- | -------- | --------------------------------------------------------------------- |
| `-d`, `--database` | TEXT | Yes      | Source database ID                                                    |
| `-a`, `--asset`    | TEXT | Yes      | Source asset ID                                                       |
| `--source`         | TEXT | Yes      | Source file path                                                      |
| `--dest`           | TEXT | Yes      | Destination file path                                                 |
| `--dest-asset`     | TEXT | No       | Destination asset ID (for cross-asset copy)                           |
| `--dest-database`  | TEXT | No       | Destination database ID (for cross-database copy; defaults to source) |
| `--json-input`     | TEXT | No       | JSON parameters as a string or `@file` path                           |
| `--json-output`    | FLAG | No       | Output raw JSON response                                              |

```bash
vamscli file copy -d my-db -a my-asset --source "/file.gltf" --dest "/copy.gltf"
vamscli file copy -d my-db -a my-asset --source "/file.gltf" --dest "/file.gltf" --dest-asset other-asset
vamscli file copy -d my-db -a my-asset --source "/file.gltf" --dest "/file.gltf" --dest-asset other-asset --dest-database other-db
```

---

## file archive

Archive a file or every file in a folder (soft delete, recoverable).

```bash
vamscli file archive [OPTIONS]
```

| Option             | Type | Required | Description                                             |
| ------------------ | ---- | -------- | ------------------------------------------------------- |
| `-d`, `--database` | TEXT | Yes      | Database ID                                             |
| `-a`, `--asset`    | TEXT | Yes      | Asset ID                                                |
| `-p`, `--path`     | TEXT | Yes      | File path to archive                                    |
| `--prefix`         | FLAG | No       | Treat the path as a folder and archive every file in it |
| `--json-input`     | TEXT | No       | JSON parameters as a string or `@file` path             |
| `--json-output`    | FLAG | No       | Output raw JSON response                                |

```bash
vamscli file archive -d my-db -a my-asset -p "/file.gltf"
vamscli file archive -d my-db -a my-asset -p "/folder/" --prefix
```

---

## file unarchive

Restore a previously archived file.

```bash
vamscli file unarchive [OPTIONS]
```

| Option             | Type | Required | Description                                 |
| ------------------ | ---- | -------- | ------------------------------------------- |
| `-d`, `--database` | TEXT | Yes      | Database ID                                 |
| `-a`, `--asset`    | TEXT | Yes      | Asset ID                                    |
| `-p`, `--path`     | TEXT | Yes      | File path to unarchive                      |
| `--json-input`     | TEXT | No       | JSON parameters as a string or `@file` path |
| `--json-output`    | FLAG | No       | Output raw JSON response                    |

```bash
vamscli file unarchive -d my-db -a my-asset -p "/file.gltf"
```

---

## file delete

Permanently delete a file or every file in a folder.

```bash
vamscli file delete [OPTIONS]
```

| Option             | Type | Required | Description                                            |
| ------------------ | ---- | -------- | ------------------------------------------------------ |
| `-d`, `--database` | TEXT | Yes      | Database ID                                            |
| `-a`, `--asset`    | TEXT | Yes      | Asset ID                                               |
| `-p`, `--path`     | TEXT | Yes      | File path to delete                                    |
| `--prefix`         | FLAG | No       | Treat the path as a folder and delete every file in it |
| `--confirm`        | FLAG | Yes      | Confirm permanent deletion                             |
| `--json-input`     | TEXT | No       | JSON parameters as a string or `@file` path            |
| `--json-output`    | FLAG | No       | Output raw JSON response                               |

```bash
vamscli file delete -d my-db -a my-asset -p "/file.gltf" --confirm
vamscli file delete -d my-db -a my-asset -p "/folder/" --prefix --confirm
```

:::danger[Permanent Deletion]
Requires the `--confirm` flag. Without it, the command exits with an error (a JSON error object in `--json-output` mode). This action cannot be undone.
:::

When the API refuses the delete with `400`, the command prints `✗ File Deletion Error:` followed by the API's message, and exits `1`. With `--json-output` it prints one JSON object whose `error_type` is `InvalidAssetDataError`. The API answers `400` when Amazon S3 does not delete every version of the file or of a file under the prefix, for example because a bucket policy denies the delete or the objects are locked; the files Amazon S3 kept keep their records, and the delete can be run again once the cause is removed. It also answers `400` for a file that is already gone:

```json
{
    "error": "Invalid delete operation: VAMS General Error: File not found.",
    "error_type": "InvalidAssetDataError"
}
```

---

## file revert

Revert a file to a previous version. Creates a new version with the reverted content.

```bash
vamscli file revert [OPTIONS]
```

| Option             | Type | Required | Description                                 |
| ------------------ | ---- | -------- | ------------------------------------------- |
| `-d`, `--database` | TEXT | Yes      | Database ID                                 |
| `-a`, `--asset`    | TEXT | Yes      | Asset ID                                    |
| `-p`, `--path`     | TEXT | Yes      | File path to revert                         |
| `-v`, `--version`  | TEXT | Yes      | Version ID to revert to                     |
| `--json-input`     | TEXT | No       | JSON parameters as a string or `@file` path |
| `--json-output`    | FLAG | No       | Output raw JSON response                    |

```bash
vamscli file revert -d my-db -a my-asset -p "/file.gltf" -v "version-id-123"
```

---

## file set-primary

Set or remove the primary type metadata for a file.

```bash
vamscli file set-primary [OPTIONS]
```

| Option             | Type | Required    | Description                                                            |
| ------------------ | ---- | ----------- | ---------------------------------------------------------------------- |
| `-d`, `--database` | TEXT | Yes         | Database ID                                                            |
| `-a`, `--asset`    | TEXT | Yes         | Asset ID                                                               |
| `-p`, `--path`     | TEXT | Yes         | File path                                                              |
| `--type`           | TEXT | Yes         | One of `primary`, `lod1`–`lod5`, `other`, or an empty string to remove |
| `--type-other`     | TEXT | Conditional | Custom primary type; required when `--type` is `other`                 |
| `--json-input`     | TEXT | No          | JSON parameters as a string or `@file` path                            |
| `--json-output`    | FLAG | No          | Output raw JSON response                                               |

```bash
vamscli file set-primary -d my-db -a my-asset -p "/model.gltf" --type "primary"
vamscli file set-primary -d my-db -a my-asset -p "/lod.gltf" --type "lod1"
vamscli file set-primary -d my-db -a my-asset -p "/model.gltf" --type "other" --type-other "custom-type"
vamscli file set-primary -d my-db -a my-asset -p "/model.gltf" --type ""
```

---

## file delete-preview

Delete the asset preview file.

```bash
vamscli file delete-preview [OPTIONS]
```

| Option             | Type | Required | Description                                 |
| ------------------ | ---- | -------- | ------------------------------------------- |
| `-d`, `--database` | TEXT | Yes      | Database ID                                 |
| `-a`, `--asset`    | TEXT | Yes      | Asset ID                                    |
| `--json-input`     | TEXT | No       | JSON parameters as a string or `@file` path |
| `--json-output`    | FLAG | No       | Output raw JSON response                    |

```bash
vamscli file delete-preview -d my-db -a my-asset
```

---

## file delete-auxiliary

Delete auxiliary preview asset files under a path prefix.

```bash
vamscli file delete-auxiliary [OPTIONS]
```

| Option             | Type | Required | Description                                    |
| ------------------ | ---- | -------- | ---------------------------------------------- |
| `-d`, `--database` | TEXT | Yes      | Database ID                                    |
| `-a`, `--asset`    | TEXT | Yes      | Asset ID                                       |
| `-p`, `--path`     | TEXT | Yes      | File path prefix for auxiliary files to delete |
| `--json-input`     | TEXT | No       | JSON parameters as a string or `@file` path    |
| `--json-output`    | FLAG | No       | Output raw JSON response                       |

```bash
vamscli file delete-auxiliary -d my-db -a my-asset -p "/file.gltf"
```

---

## file metrics

Show the per-file usage counters of an asset: downloads and viewer downloads. Only files with recorded usage are listed. A row is history: it stays after its file is deleted, archived or moved, so a listed path may no longer be in the asset. A path longer than the table's key limit is listed as `(long path, hash <sha256>)`; `--json-output` carries `filePath` as `null` with `pathHash`. You need read access to the asset; an asset you cannot read gives the same "not found" error as a missing one.

```bash
vamscli file metrics [OPTIONS]
```

| Option             | Type    | Required | Description                                                             |
| ------------------ | ------- | -------- | ----------------------------------------------------------------------- |
| `-d`, `--database` | TEXT    | Yes      | Database ID                                                             |
| `-a`, `--asset`    | TEXT    | Yes      | Asset ID                                                                |
| `--prefix`         | TEXT    | No       | Only files whose path starts with this prefix                           |
| `--page-size`      | INTEGER | No       | Items per page, 1 to 1,000                                              |
| `--starting-token` | TEXT    | No       | Token for manual pagination (mutually exclusive with `--auto-paginate`) |
| `--auto-paginate`  | FLAG    | No       | Automatically fetch all items (default limit: 10,000)                   |
| `--max-items`      | INTEGER | No       | Maximum total items to fetch; applies only with `--auto-paginate`       |
| `--json-output`    | FLAG    | No       | Output raw JSON response                                                |

```bash
vamscli file metrics -d my-db -a my-asset
vamscli file metrics -d my-db -a my-asset --prefix "models/"
vamscli file metrics -d my-db -a my-asset --auto-paginate --max-items 5000
```

The last user of a metric (`lastBy`) is shown only when the API returns it, which it does for a caller who may also edit the asset.

---

## Related Pages

-   [Favorites Commands](favorites.md)
-   [Asset Commands](assets.md)
-   [Metadata Commands](metadata.md)
-   [Automation and Scripting](../automation.md)
