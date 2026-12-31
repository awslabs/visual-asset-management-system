# Asset Management

This guide covers the full lifecycle of asset management in VAMS, including viewing, editing, versioning, file operations, relationships, and deletion. For initial asset creation, see [Upload Your First Asset](upload-first-asset.md).

---

## Viewing Assets

You can access assets through several paths in the VAMS interface:

| Method               | Navigation                                                                                                                               |
| -------------------- | ---------------------------------------------------------------------------------------------------------------------------------------- |
| **Search page**      | Select **Assets and Files** in the side navigation. Use text search, property filters, and view modes (table, card, map) to find assets. |
| **Database listing** | Select **Databases**, then select a database row to view all assets within that database.                                                |
| **Direct URL**       | Navigate directly to `/#/databases/{databaseId}/assets/{assetId}` to open a specific asset.                                              |
| **Relationships**    | From an asset's **Relationships** tab, select a linked asset to navigate to it.                                                          |

---

## Asset Detail Page Layout

The asset detail page is organized into three vertically stacked sections:

### Details Pane

The details pane is the top section and displays the asset's core properties alongside action buttons.

![Asset detail page showing preview thumbnail, properties, and action buttons](/img/view_asset_page_20261109_v2.7.png)

| Element                  | Description                                                                                                                                                     |
| ------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Preview thumbnail**    | A clickable preview image (if available). Select it to open a full-size preview modal.                                                                          |
| **Asset Id**             | The unique system identifier for the asset.                                                                                                                     |
| **Description**          | The asset's description text.                                                                                                                                   |
| **Type / Distributable** | The asset type and download permission status. Hover over the info icon for a detailed explanation.                                                             |
| **Tags**                 | Tags assigned to the asset, displayed as a comma-separated list.                                                                                                |
| **Version selector**     | A dropdown showing all versions. Select a version to view the asset at that point in time. When viewing a historical version, file operations become read-only. |
| **Database**             | Shown in the breadcrumb trail.                                                                                                                                  |

### Usage and Favorites

With usage metrics on (`app.usageMetrics.enabled`, on by default), the details pane lets you mark the asset as a favorite, and the file manager shows how the asset is used. Nothing in this section shows, and the page asks for none of it, when the deployment turns usage metrics off.

![The asset details pane with the Favorite button beside Delete](/img/asset_usage_favorites_20261228.png)

| Element       | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| ------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Star**      | The **Favorite** button beside **Delete** adds the asset to, or removes it from, your own favorites, and shows in brackets the number of people who favorited the asset. When the asset is your favorite the star fills, the button reads **Favorited**, and its name says so (for example "Remove Widget from your favorites"). The star changes at once and goes back if the change is refused.                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| **Usage row** | Select the asset's top node in the file manager to see a **Usage** row in its details: one information icon. Select it, or focus it and press Enter, to open a tooltip with **Downloads** (with the number of files delivered), **Viewer downloads**, **Uploads**, **Workflow runs**, **Favorites**, and the dates of the **Last download**, **Last viewed**, **Last upload** and **Last workflow run**. A date that has not happened shows a dash. The name of the user who acted last appears only when the API returns it for your role, which is a role that may also edit the asset. The figures sit in columns by kind (favorites and workflow runs, downloads and views, uploads) that stack on a narrow screen. A count of 1,000 or more is shortened (`5.5k`, `2.5M`, `1.2B`, `3T`); hover over it or move the keyboard focus to it to see the full number. |

An archived asset shows a short notice in place of the star and has no usage row, because it has no live counters; restore the asset to see them again.

**Last viewed** is the last time a viewer read one of the asset's files. A viewer read counts once as a viewer download for each user and file in a short window (10 minutes by default), and a thumbnail or preview never counts. The window is tracked inside each API function instance, so when several instances serve your views in the same window a file can count once per instance (a few extra counts at most), and the same file opened again after the window counts again. If the usage cannot be read, the tooltip says usage metrics are not available instead of showing zeros. If your own favorite state cannot be read (the counts still show), the star is disabled with the name "Your favorite state for <asset> is not known" and **Retry** beside it reads it again; the star never guesses "not a favorite". If the star cannot be changed, a message says why: you reached the limit of favorites (5000 by default), many people changed favorites at once and you should try again in a moment, or favorites are turned off on this deployment. Archived assets show neither the star nor the usage row.

### Action Buttons

The buttons follow what your role may do. **Edit**, **Delete** and **Subscribe** are shown disabled, with the reason on hover or focus, when your role does not include the action. They are decided for this asset and its database, so a role allowed to update the assets of one database only is offered **Edit** there. A rule on the asset's name, type or tags cannot be decided that way: for a role with such a rule, **Edit** follows the role's route permissions alone, so it can be disabled for an asset the role may update, or enabled for one it may not. When the API refuses a save, the update asset modal stays open and shows the reason. The API checks every request, so a button that is enabled can still be refused for one asset. If the permission check could not run, the buttons say so and are checked again when you select one or return to the page. A server error while loading the asset says to try again in a moment.

The details pane header includes three action buttons:

| Button                     | Description                                                                                                                                        |
| -------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Delete**                 | Opens the deletion modal. You can choose between archiving (soft delete) and permanent deletion.                                                   |
| **Edit**                   | Opens the update asset modal to modify the asset name, description, type, distributable status, and tags.                                          |
| **Subscribe / Subscribed** | Toggles email notification subscription for asset version change events. When subscribed, you receive notifications when new versions are created. |

### Tabbed Container

The tabbed container sits below the details pane and contains five tabs: File Manager, Relationships, Executions, Comments, and Versions. Each tab is described in detail in the sections that follow.

### Metadata Section

The metadata section at the bottom of the page displays and allows editing of all key-value metadata pairs. See [Metadata Management](metadata-management.md) for details.

---

## Editing Asset Details

To modify an asset's properties:

1. Select the **Edit** button in the details pane header.
2. In the **Update Asset** modal, modify any of the following fields:

| Field                 | Description                                                                                                                                |
| --------------------- | ------------------------------------------------------------------------------------------------------------------------------------------ |
| **Asset Name**        | The display name of the asset.                                                                                                             |
| **Description**       | A description of the asset's contents or purpose.                                                                                          |
| **Asset Type**        | The file type classification.                                                                                                              |
| **Is Distributable**  | Whether file downloads are enabled for this asset.                                                                                         |
| **Tags**              | Add or remove tags to categorize the asset.                                                                                                |
| **Compliance Schema** | The asset's own compliance schema, or **Inherit from database**. Shown to users who may list compliance schemas and bind one to the asset. |

3. Select **Update Asset**. The asset is saved only when an asset field changed, and the compliance schema binding only when the schema changed. Once every request sent succeeds, the page refreshes to display the updated properties; a refused request is reported in the modal, which stays open.

---

## Asset History

VAMS keeps a permanent history of each asset's lifecycle operations: creation, edits to the asset's properties, archiving, unarchiving, and permanent deletion. Each history record shows when the operation happened, who performed it, and a snapshot of the asset's properties after the operation. Changes made through S3 bucket-sync ingestion (assets auto-created or auto-restored from direct S3 uploads) are labeled with an S3 Sync origin, and records inferred by a deployment data migration are marked as migrated.

To view an asset's history:

1. Open the asset detail page and select the **File Manager** tab.
2. Select the asset's root node at the top of the file tree.
3. In the details panel, select the **(history)** link next to the **Type** field.
4. The Asset History modal lists the operations newest first. Select an entry in the **Details** column to see the asset property snapshot for that operation. Use the pagination controls to load older records.

History records persist after an asset is permanently deleted. If an asset is later created with the same asset ID, its history view includes the prior asset's records, providing a continuous audit trail for that ID.

---

## Asset Versioning

VAMS maintains a complete version history for every asset. Versions capture the state of the asset's files and metadata at a specific point in time.

### Viewing Version History

1. Open the asset detail page.
2. Select the **Versions** tab in the tabbed container.
3. The version list displays all versions sorted by date (newest first), including:
    - **Version ID** -- The unique identifier for the version.
    - **Date Modified** -- When the version was created.
    - **Alias** -- An optional human-readable label.
    - **Comment** -- An optional description of what changed in this version.
    - **Archive status** -- Whether the version is archived.

![Asset versions tab showing version history](/img/view_asset_versions_tab_20261207_v2.7.png)

### Selecting a Version

Use the **version selector dropdown** in the details pane to switch between versions:

1. Select the version dropdown.
2. Choose a version from the list. Each entry shows the version ID, date, and alias (if set).
3. The page updates to show the asset as it existed at that version:

    - The File Manager tab displays files from the selected version (in read-only mode).
    - The Metadata section shows metadata as it was at that version.
    - The tab label updates to **File Manager (v\{versionId\})**.

4. To return to the current (latest) version, select the default option in the version dropdown or clear the version selection.

:::note
When viewing a historical version, all file operations (upload, move, copy, rename, delete) are disabled. The File Manager operates in read-only mode.
:::

### Creating a New Version

Uploading or changing files never creates an asset version. A version is recorded when the asset is created (version 0), when a user runs **Create Version** from the web interface, the API, or the CLI, and when a user reverts to an earlier version. Files uploaded since the last version show as not included in the current asset version until a version is created. See [Files and Versions](../concepts/files-and-versions.md) for how asset versions relate to Amazon S3 file versions.

To create a version:

1. Select the **Versions** tab.
2. Use the **Create New Version** action to create a new version snapshot of the current asset state.
3. Optionally provide a **version alias** (a human-friendly label like "v2.0-final") and a **version comment** describing the changes.

**Create New Version** is greyed out, with the reason, when your role may not create versions of the asset. When the API refuses a create, the dialog says that the version was not created and why.

### Editing Version Details

To update a version's alias or comment:

1. Select the **Versions** tab.
2. Find the version in the list and select the **Edit** action.
3. Modify the **alias** or **comment** fields.
4. Select **Save** to apply changes.

### Archiving and Unarchiving Versions

Archiving a version moves it to a lower-cost storage tier while retaining it in the version history:

1. Select the **Versions** tab.
2. Find the version and select the **Archive** action.
3. Confirm the archive operation.

To restore an archived version:

1. Find the archived version in the version list.
2. Select the **Unarchive** action. The version becomes fully accessible again.

In the version list, **Edit**, **Download**, **Archive** and **Unarchive** are greyed out, with the reason, when your role does not allow that action. **Download** needs your role to be allowed both to read the version's files and to download them. When the API refuses an unarchive, a message above the list says that the version was not unarchived and why.

### Reverting to a Previous Version

In the file versions list, each version's actions are icon buttons named for the version, for screen readers and in their tooltip: a download icon (**Download version**), an external-link icon (**View version**) and an undo icon (**Revert to version**). **Revert to version** and **Download version** are disabled, with the reason, when your role does not allow them. **Download version** is also disabled when the asset is not marked as distributable.

To restore the asset to the state of a previous version:

1. Select the **Versions** tab.
2. Find the target version and select the **Revert** action.
3. Choose whether to include metadata restoration:
    - **With metadata** -- Restores both files and metadata to the selected version's state. The option is greyed, with the reason, when your role may not remove the asset's metadata, or the file metadata of a version that holds files.
    - **Without metadata** -- Restores only files; current metadata is preserved.
4. Confirm the revert operation. A new version is created that reflects the reverted state.

:::warning
Reverting creates a new version rather than deleting later versions. The full version history is preserved for audit purposes.
:::

---

## File Management

The **File Manager** tab provides a split-pane interface for managing all files within an asset.

### File Tree Navigation

The left panel displays a hierarchical directory tree:

-   **Folders** are shown with folder icons and can be expanded or collapsed.
-   **Files** are shown with file icons and display their name.
-   Select any file or folder to view its details in the right panel.
-   The root node shows the asset name and represents the top-level directory.

![File Manager tab showing the tab strip, directory tree and File Operations menu](/img/file_manager_operations_20261207_v2.7.png)

### File Usage in the File Tree

With usage metrics on, each file in the tree has a small information button after its name. Select it, or focus it and press Enter, to open a popover beside the file tree that names the file and shows its downloads, viewer downloads, last download and last viewed. The file's **Usage** row in the details pane is the same kind of icon with the same tooltip. The tree itself shows no counts, so a long list stays readable, and selecting the button does not select the file.

![The file manager with the usage popover open on a file](/img/file_manager_usage_popover_20261228.png)

<!-- TODO screenshot: the asset usage popover in three columns, and a shortened count with its full number on hover -->

### File Details Panel

**Automation > Execute Workflow** is disabled, with the reason, when your role may not run workflows. When the asset's details cannot be loaded, the panel shows an error and hides the export actions, because it cannot tell whether the asset is distributable. The **Show archived files** and **Filter for non-included** toggles under the file tree wrap onto two lines in a narrow panel.

![Automation menu with Execute Workflow disabled and the reason shown for a read-only role](/img/file_manager_automation_readonly_20261204_v2.7.png)

When you select a file in the tree, the right panel displays:

| Property           | Description                                                                                                                                                                                                                                                                                                                                                                                                 |
| ------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **File name**      | The name of the selected file.                                                                                                                                                                                                                                                                                                                                                                              |
| **File path**      | The full relative path within the asset.                                                                                                                                                                                                                                                                                                                                                                    |
| **File size**      | The size of the file in human-readable format.                                                                                                                                                                                                                                                                                                                                                              |
| **Last modified**  | The date and time the file was last modified.                                                                                                                                                                                                                                                                                                                                                               |
| **Archive status** | Whether the file is currently archived.                                                                                                                                                                                                                                                                                                                                                                     |
| **Change source**  | How the current version was created (for example **Upload**, **Workflow Execution**, or **File Copy**) and the user it is attributed to. When a workflow execution wrote the version, a **View execution** link opens that execution's quick view beside the page; its **Open full details** link leads to the execution detail page. The link appears only when you are allowed to view execution details. |
| **Usage**          | With usage metrics on, an information icon whose tooltip shows the file's **Downloads**, **Viewer downloads**, **Last download** and **Last viewed** (the last time a viewer read the file), and who acted last when the API returns it for your role. A dash with the label "Usage not available" shows when none were returned.                                                                           |
| **Preview**        | If the file has a preview image, it is displayed inline.                                                                                                                                                                                                                                                                                                                                                    |
| **Actions**        | Contextual action buttons based on the file state.                                                                                                                                                                                                                                                                                                                                                          |

Select **(versions)** beside the **Version Date** to open the file's version history. Each version lists its date, size, the asset versions that include it, and its change source, with the workflow and execution for a version written by a workflow. Selecting **View execution** on such a version closes the version history and opens the execution detail page. From the version history you can also download a version, view it, or revert the file to it. A row marked **Archived** is the point at which the file was archived; it holds no content, so its **Download** and **View** are disabled. **View** says so, and **Download** says so unless your role or the asset's distribution setting already prevents downloading, in which case it gives that reason. A disabled action names its reason when you hover over it or move the keyboard focus to it.

### Uploading Additional Files

To add files to an existing asset:

1. In the File Manager, select the folder to add files to (or the asset root), then select **Upload Files**. The **Modify Asset Files** page opens with that folder as the **Destination folder**. The page header names the asset, its database and the destination. Beside the upload zone, the asset's overall preview file picker (asset root only), the database's upload restrictions, if any, and the **About preview files** guidance are shown. The guidance is expanded when the page opens; if you collapse it, it opens again on its own when the selection includes preview files.
2. Change the destination if needed. It is also kept in the page address as `?folder=/scene/`, so a refresh or a shared link keeps it. Relative segments (`.`, `..`) and backslashes are refused.
3. Add files with **Add files**, **Add folder**, or by dropping files and folders onto the upload zone. A picked folder and a dropped folder land at the same path:
    - **A folder keeps its name** under the destination: `textures/` added at `/scene/` lands under `/scene/textures/`. For a single folder you can switch to **Upload folder contents** to put its files directly in the destination instead.
    - **Loose files** land directly in the destination: `notes.txt` added at `/scene/` becomes `/scene/notes.txt`.
4. Review the preview. Every path includes the destination, and changing the destination moves every previewed file. Files whose path already exists in the asset are marked before the upload starts, and you can remove them from the selection:

    - **Exists: uploads a new version** -- the upload adds a new version of that file. The earlier versions stay in its history, and existing asset versions keep pointing at the version they captured.
    - **Archived: uploading restores it with a new version** -- the archived file becomes visible and current again, with the uploaded content as its new version.

    If VAMS cannot check every existing file (for example, the listing is refused or the folder holds more than 10,000 files), an info alert says so and no rows are marked; the upload still works the same way. Duplicate paths within the selection are errors and block the upload until removed. See [File versions](../concepts/files-and-versions.md#file-versions-amazon-s3).

    The view switch above the table narrows the list:

    - **All** -- every file in the selection.
    - **Errors (n)** -- the files that block the upload: **Duplicate path**, **Invalid path**, and an extension the database does not allow (for example **Extension .gltf not allowed**). The reason also shows beside the disabled **Finalize and Upload** button. The error alert's **Show errors only** action switches to this view.
    - **Existing (n)** -- appears once the existing-file check has finished, and lists the files marked **Exists** or **Archived**. These marks are warnings, not errors: they do not block the upload.

5. Select **Finalize and Upload**, or **Cancel** to return to the asset. While the button is disabled, the reason is shown beside it. Upload progress is displayed for each file.

![Add Files page with the destination folder /scene/, files at existing paths marked Exists: uploads a new version, and two Duplicate path errors](/img/upload_add_files_destination_20261117_v2.7.png)

:::tip
You can also navigate to the dedicated upload page for the asset from the asset detail page to use the full upload wizard with metadata and relationship options.
:::

![Move files modal for relocating files within the asset](/img/move_files_modal_20261207_v2.7.png)

### Moving and Renaming Files

The file details panel's **File Operations** menu greys out **Rename File**, **Move/Copy File** and **Delete File**, with the reason, when your role may not perform that action. **Delete File** stays available while your role may archive or permanently delete files; for a role that may only permanently delete, the dialog opens set to permanent deletion. In the move and copy dialog, an operation your role may not perform is greyed out the same way.

To move or rename a file:

1. Select the file in the directory tree.
2. Select the **Move/Rename** action in the file details panel.
3. Enter the new destination path or file name.
4. Confirm the operation. The file tree updates to reflect the new location.

:::info
Moving a file changes its path within the asset but preserves its version history and metadata.
:::

### Copying Files

VAMS supports several copy operations:

| Copy Type           | Description                                                |
| ------------------- | ---------------------------------------------------------- |
| **Same asset**      | Copy a file to a different location within the same asset. |
| **Different asset** | Copy a file to another asset in the same database.         |
| **Cross-database**  | Copy a file to an asset in a different database.           |

To copy a file:

1. Select the file in the directory tree.
2. Select the **Copy** action.
3. Choose the destination: same asset, different asset, or cross-database.
4. Specify the target path.
5. Confirm the copy operation.

### Creating Folders

To create a new folder in the asset's file structure:

1. Navigate to the parent location in the directory tree.
2. Select the **Create Folder** action.
3. Enter the folder name.
4. The new folder appears in the directory tree.

**Create Sub-Folder** is greyed out, with the reason, when your role may not create folders in the asset.

### Archiving and Unarchiving Files

Archiving a file moves it to lower-cost storage while retaining it in the file listing:

1. Select the file in the directory tree.
2. Select the **Archive** action.
3. Confirm the operation. The file is marked as archived and may not be downloadable until unarchived.

Archiving several selected files works the same way as deleting them: every file is attempted, and the dialog names each one the API refused. See [Permanently Deleting Files](#permanently-deleting-files).

To unarchive:

1. Enable the **Show archived files** toggle at the bottom of the File Manager file tree to display archived files.
2. Select the archived file.
3. Select the **Unarchive** action.
4. Confirm the operation.

**Unarchive File** and **Unarchive Files** are greyed out, with the reason, when your role may not unarchive files. A folder's **Delete Folder** is greyed out the same way when your role may neither archive nor permanently delete files; when it may only permanently delete, its dialog offers the permanent delete.

### Permanently Deleting Files

When you archive or delete several selected files, every file is attempted, even after one is refused. If the API refuses some, the dialog stays open and lists each refused item with the API's message and how many were done; closing it refreshes the list.

:::warning
Permanent deletion is irreversible. The file and all its versions are removed from Amazon S3.
:::

To permanently delete a file:

1. Select the file in the directory tree.
2. Select **Delete File** in the **File Operations** menu. The dialog that opens archives the file unless you change it.
3. Turn on **Permanently delete file instead of archiving**. The option is shown only when your role may permanently delete files.
4. Type `delete` in the **Confirmation** field and select **Delete**.
5. The file is permanently removed from the asset.

An archived file offers **Permanently Delete File** instead, which opens the same dialog already set to permanent deletion. It is unavailable, with the reason, when your role may not permanently delete files.

If Amazon S3 does not delete every version of the file, or of every file in a folder, an error is shown and the files that could not be deleted stay in the asset with their previews. If a file's previews are the part that could not be deleted, the error says so. Ask an administrator to check the bucket's permissions and object lock settings, then delete the file again.

### File Previews and Preview Management

Files can have associated preview thumbnails. These are generated by processing pipelines or uploaded manually.

-   **Automatic previews** -- When preview-generating pipelines (such as 3D preview, media preview for large images, TGA, TIFF and video, or point cloud preview) are configured and triggered via workflows, preview thumbnails are created automatically.
-   **Manual previews** -- Upload a file named `{originalFile}.previewFile.{ext}` (for example, `model.gltf.previewFile.png`) alongside the original file. Valid preview formats are `.png`, `.jpg`, `.jpeg`, `.svg`, `.gif`, `.webp`, and `.bmp`.
-   **Images as their own preview** -- An image in one of those formats that is under 5 MiB (5,242,880 bytes) is shown as its own preview, so no preview file is generated for it. Images of 5 MiB or more, TGA and TIFF files, and video files get a generated preview when the Media Preview Thumbnail workflow is enabled for the deployment. Generated previews are always under 5 MiB. When the workflow runs on an image that is already shown as its own preview, it finishes successfully without writing a preview, and the execution's results say that no preview was generated because the file is under 5 MiB and already shown as its own preview.

Preview images appear in the file details panel and are used as thumbnails in search results. When a file has more than one preview (for example a GIF from one pipeline run and a PNG from a later run), VAMS shows the newest one that is not archived.

### Comparing Files and Versions

Two files, or two versions of one file, can be opened side by side when a compare viewer supports their type. For text files the **Text Diff Viewer** shows the changes as **Side-by-side** or **Inline**, at **Line**, **Word** or **Character** granularity. See [File Viewers](../concepts/viewers.md) for the types each viewer compares.

-   **From the file manager.** Select two files in the tree; the file details panel shows a **Compare Selected Files** icon when they can be compared. Opening a single file offers a **Visualize** / **Compare** toggle when a compare viewer handles its type: **Compare** diffs it against another version of the same file.
-   **From search.** Select two files in the search results and choose **Compare Selected**. The files may belong to different assets.
-   **From a file's version list.** A text file's version history offers **Compare** on each version, between **View File** and **Download**; it compares that version with the latest one.
-   **Between asset versions.** On the **Versions** tab, choose **Compare Versions**, then **Compare Two Versions** or **Compare with Current Files**. A file that changed between the two offers **Compare** when a compare viewer handles its type.

The viewer opens on the mode you chose; when both modes apply, the toggle at the top of the viewer switches between them.

### Download and Share URLs

![Download dialog for multiple file selection](/img/download_file_multiple_20261109_v2.7.png)

For distributable assets, you can generate shareable download URLs:

1. Select a file in the directory tree.
2. Select the **Download** action to download the file directly, or select **Share** to open the Share File URLs modal.
3. Choose a URL type using the segmented control at the top of the modal:
    - **URLs (Embedded Auth)** -- Generates time-limited presigned URLs with embedded authentication. These expire after the timeout configured by your administrator (24 hours by default), or earlier if the credentials that signed them expire first.
    - **URLs (API Stream)** -- Generates long-lasting streaming URLs that require an Authorization header with a Bearer token. These do not expire as long as the caller is authenticated.

![Share files modal for generating presigned URLs](/img/share_files_modal_20261109_v2.7.png)

With usage metrics on, a file shared as a presigned URL counts as a download when the URL is created. A streaming URL copied from **URLs (API Stream)** is a link for viewing and streaming: each file read through it counts as a viewer download (once per user and file in a short window), not as a normal download.

Large uploads and downloads can be faster when your administrator has turned on Amazon S3 Transfer Acceleration for the asset bucket. Nothing changes in how you use VAMS.

### Downloading a Folder

**Export** > **Download Folder** on a folder or the asset root opens the download page, which writes each file into a folder you pick on your computer (Chrome or Edge). The toggle chooses how:

-   **Flatten Asset Paths on Download** (the default) writes every file directly into the picked folder. Files with the same name in different folders are refused with **Duplicate File Names Detected**; switch to Keep mode or rename them.
-   **Keep Asset Paths on Download** recreates the asset's folders. A file and a folder of the same name, such as the file `/a.txt` and the file `/a.txt/b.txt`, cannot both be written, because no folder holds a file and a folder of one name. The page then shows **File and Folder With the Same Name**, naming the file and one path in the folder, and does not start: download the file and the folder separately, or use Flatten mode. An asset converted from a single file by the upgrade can hold such a pair (`/model.glb` and `/model.glb/...`).
    A file whose path has an empty segment, such as `//x` beside `/x` (a key written straight to Amazon S3 with `//` after the asset's folder), would be saved at the same local path `x`. Only `/x` is written, and `//x` shows **Failed** with **another file of this download is saved at the same local path (/x)**; download it on its own.

A file that cannot be written or downloaded shows **Failed** with its reason in the **Status** column, the table's first, and the summary above the table shows a warning (or an error when no file arrived) instead of the success icon. A file shows **Completed** only once it is written to the picked folder; while it downloads and is written it shows **In Progress**, below 100%. A file the picked folder already holds as a folder, or whose folder it holds as a file, and a file whose type the download refuses, fail without retries.

### Download as Zip

When the deployment enables Download as Zip, the **Export** menu in the file details toolbar offers **Download as Zip** for any selection of files and folders, or for the asset root. VAMS builds one zip, tar, or tar.gz archive in the background from the current files or from an asset version, and lists the archive job in the asset's **Download Queue** tab, where you download, cancel, or delete it. The whole archive is refused when a selected file is archived, a deleted version, in an archive storage class, or has a blocked file type. See [Download as Zip and the Download Queue](zip-downloads.md).

---

## Asset Relationships

The **Relationships** tab allows you to view and manage links between assets. Relationships help model real-world hierarchies and associations between visual assets.

![Asset relationships tab showing parent, child, and related links](/img/view_asset_relationships_tab_20261207_v2.7.png)

### Relationship Types

| Type        | Description                                                                                       |
| ----------- | ------------------------------------------------------------------------------------------------- |
| **Parent**  | The current asset is a child of the parent asset. Models hierarchical "belongs to" relationships. |
| **Child**   | The selected asset is a child of the current asset. Inverse of the parent relationship.           |
| **Related** | A general association between two assets with no hierarchy implied.                               |

### Viewing Relationships

1. Select the **Relationships** tab on the asset detail page.
2. Relationships are organized by type (Parent, Child, Related).
3. Each linked asset shows its name, database, and any relationship metadata.
4. Select a linked asset to navigate to its detail page.

### Adding Relationships

![Creating a child asset link with cross-database search](/img/create_child_assetlink_20261207_v2.7.png)

1. In the Relationships tab, select the **Add** action for the desired relationship type.
2. Use the asset selector to search for and select the target asset. You can search across databases.
3. Optionally add metadata to the relationship link to describe the nature of the connection.
4. Confirm the relationship. It appears immediately in the relationships list.

### Removing Relationships

1. Find the relationship in the list.
2. Select the **Remove** action.
3. Confirm removal. The link is deleted, but neither asset is affected.

:::info
Relationships are bidirectional in display. If Asset A is a parent of Asset B, then Asset B's relationships tab shows Asset A as a parent. Removing the relationship from either side removes it from both.
:::

---

## Asset Archive and Unarchive

Archiving an asset is a soft-delete operation that hides it from default search results while preserving all data.

### Archiving an Asset

1. On the asset detail page, select the **Delete** button.
2. In the deletion modal, choose **Archive**.
3. Confirm the operation.
4. The asset is archived and no longer appears in standard search results.

### Viewing an Archived Asset

To open an archived asset, enable the option to show archived assets on the search page and select the asset, or open a link to its detail page. The page shows a **This asset is archived** banner with the archive date, the user who archived it, and the reason, and it presents the asset read-only:

-   The asset details, files (each marked archived), versions, metadata, file attributes, relationships, comments, and workflow executions are shown.
-   Every change is unavailable until the asset is unarchived: **Edit**, **Subscribe**, uploads, folder and file actions, metadata and relationship edits, version changes, new comments, and workflow runs. Files cannot be downloaded or viewed while the asset is archived.
-   The page header offers **Unarchive** and **Delete permanently**, each shown to users whose role allows that action.

A role sees an archived asset only when its permission constraints match the archived record, whose database ID is stored as `<databaseId>#deleted`. A constraint on the database ID using the `equals` operator does not match it; see [Reading an archived asset](../api/assets.md#reading-an-archived-asset).

### Unarchiving an Asset

1. In the search page, enable the option to show archived assets.
2. Find the archived asset.
3. On its detail page, select **Unarchive** and confirm. You can choose to also restore the files archived with the asset.
4. The asset becomes visible in standard search results again, and its page returns to the editable view.

---

## Permanent Asset Deletion

:::warning
Permanent deletion is irreversible. The asset, all its files in Amazon S3, all version history, metadata, and relationships are permanently destroyed, as are every user's [zip downloads](zip-downloads.md) of the asset.
:::

To permanently delete an asset:

1. On the asset detail page, select the **Delete** button. The dialog that opens archives the asset unless you change it.
2. Turn on **Permanently delete asset instead of archiving**. The option is shown only when your role may permanently delete assets.
3. Type `delete` in the **Confirmation** field to acknowledge the irreversible nature of the operation.
4. Select **Delete**.
5. You are redirected to the search page after successful deletion.

An archived asset's page offers **Delete permanently** instead, which opens the same dialog already set to permanent deletion.

The asset's files are deleted from Amazon S3 before any of its records. If Amazon S3 does not delete every file version, for example because VAMS is not allowed to delete objects in the asset's storage bucket or the objects are locked, the deletion modal shows an error and the asset stays, with the files that could not be deleted. Ask an administrator to check the bucket's permissions and object lock settings, then delete the asset again.

The deletion also removes every user's zip downloads of the asset and stops one that is still being built. If they cannot all be removed, the deletion modal shows an error saying so and the asset stays. Delete the asset again.

---

## Comments

The **Comments** tab provides a collaborative discussion space for each asset. Team members can leave notes, observations, or review feedback directly on the asset without needing external communication tools.

![Asset comments tab with rich text editor](/img/view_asset_comments_tab_20261207_v2.7.png)

### Adding a Comment

1. Select the **Comments** tab on the asset detail page.
2. Type your comment in the rich text editor at the bottom. The editor supports **bold**, _italic_, ~~strikethrough~~, underline, ordered/unordered lists, and links.
3. Select **Add Comment** to post.

### Viewing Comments

Comments are displayed in chronological order with the most recent at the top. Each comment shows:

-   The author's user ID
-   The timestamp
-   The full comment content with rich text formatting

### Editing and Deleting Comments

-   Comments can be deleted by selecting the delete icon next to a comment.
-   Currently, comments cannot be edited after posting — delete and re-add if changes are needed.

:::note
Comments are tied to the asset, not to a specific version. All comments remain visible regardless of which version is selected in the version selector.
:::

---

## Workflow Executions

The **Executions** tab shows the execution history of all workflows that have been run against the asset. This provides a centralized view of processing activities without needing to navigate to the workflow management pages.

![Asset workflow executions tab showing execution history](/img/view_asset_workflow_executions_tab_20261109_v2.7.png)

### Viewing Execution History

1. Select the **Executions** tab on the asset detail page.
2. Executions are grouped by workflow, with each workflow showing its list of individual executions.
3. Each execution displays:
    - The workflow name
    - Execution status (**Running**, **Succeeded**, **Failed**, **Timed Out**, **Aborted**)
    - Start time
    - Input file(s) that triggered the execution

### Executing a Workflow from the Asset Page

You can start a new workflow execution directly from the asset detail page, from either of two places:

-   **Executions tab** -- Select **Execute workflow** in the tab's toolbar.
-   **File Manager tab** -- Select the files you want to process, then choose **Execute Workflow** from the **Automation** menu in the file details toolbar, beside **Export**. Launching from here pre-fills your file selection.

Either entry point opens the same execution dialog: a step rail walks through choosing the workflow, the inputs, the configuration for each pipeline step, then a review before launching. For a walkthrough of each step, see [Executing workflows](pipelines-and-workflows.md#executing-workflows).

The new execution appears in the Executions tab immediately with a **Running** status. The tab auto-refreshes to show status updates.

### Auto-Triggered Workflows

If a workflow has auto-trigger configured (based on file extension matching), executions appear automatically after uploading files that match the trigger pattern. These are displayed the same way as manually triggered executions.

:::tip
For detailed workflow creation and management, see [Pipelines and Workflows](pipelines-and-workflows.md).
:::

---

## Subscription Notifications

VAMS can notify you when asset versions change. This is useful for staying informed about updates to assets you depend on.

### Subscribing to an Asset

1. On the asset detail page, select the **Subscribe** button in the details pane header.
2. A confirmation message appears indicating that a subscription has been created for the **Asset Version Change** event.
3. Check your email inbox for a subscription confirmation message and confirm the subscription.

### Unsubscribing from an Asset

1. On the asset detail page, the button displays **Subscribed** (with a bell icon) when you have an active subscription.
2. Select the **Subscribed** button to unsubscribe.
3. A confirmation message appears indicating successful unsubscription.

:::tip
Each user subscribes and unsubscribes only themselves, on the asset detail page. See [Subscriptions](subscriptions.md) for what the button needs from your role and how the unsubscribe link in a notification email differs.
:::

---

:::tip[CLI alternative]
Asset operations can also be performed via the command line. See [CLI Asset Commands](../cli/commands/assets.md) and [CLI File Commands](../cli/commands/files.md).
:::

## Favorites

A star marks an asset as a favorite. Favorites are yours alone: no one else sees them, and the only effect on others is that the asset's favorite count goes up by one.

-   You can hold up to 5000 favorites (a deployment can set another limit). At the limit, adding another is refused with a plain message; remove a favorite to make room.
-   Adding an asset that is already a favorite, or removing one that is not, does nothing and is not an error.
-   You can also star an asset in the **Asset list** and **Search** views, and show only your favorites with **Favorites only**. See [Favorites and usage](search-and-discovery.md#favorites-and-usage).
-   An archived asset, or one in a deleted database, drops out of your list and comes back when it is restored. Its favorite count does not change while it is archived. It still counts toward your limit, and you can remove it from your favorites while it is hidden.
-   When an asset is permanently deleted, every user's favorite of it is removed within seconds, and an asset created again with the same ID starts with no favorites. The usage counts of the deleted asset are removed with it, but the database's download, upload and workflow totals keep what the asset contributed (they are history and never go down). A database created again with the ID of a deleted database starts at zero.
-   An asset you can no longer read is left out of your list without being named.
-   The favorite counts of a whole database are kept up to date in the background and can be off by one for a while after a failure; an administrator can have them recomputed. After an administrator turns usage metrics off and on again, favorites of assets deleted in the meantime stay hidden but still count toward your limit until that recomputation runs.

See the [Favorites API](../api/favorites.md) for the routes the web app, the CLI and integrations use.

## Related Topics

-   [Upload Your First Asset](upload-first-asset.md) -- Step-by-step asset creation tutorial
-   [Web Interface Overview](web-interface.md) -- Complete tour of all VAMS pages
-   [Metadata Management](metadata-management.md) -- Working with metadata and metadata schemas
-   [Pipelines and Workflows](pipelines-and-workflows.md) -- Automating asset processing
-   [Tags](tags.md) -- Organizing assets with tags
-   [Subscriptions](subscriptions.md) -- Receiving change notifications
-   [Automating VAMS](automating-vams.md) -- Scripting bulk asset operations from the command line
