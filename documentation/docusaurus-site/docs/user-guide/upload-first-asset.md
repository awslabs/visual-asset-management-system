# Upload Your First Asset

This tutorial walks you through creating a database, uploading your first asset, and viewing it in the VAMS web interface. By the end, you will have a working database with an asset containing files, metadata, and optional relationships.

:::note[Prerequisites]
You must be signed in to VAMS with a role that grants access to the **Databases**, **Create Asset**, and **Assets and Files** navigation pages. If you do not see these items in the side navigation, contact your administrator.
:::

---

## Step 1: Create a Database

Assets in VAMS are organized into databases. If your administrator has already created a database for you, skip to [Step 2](#step-2-navigate-to-the-upload-page).

1. In the side navigation, select **Databases**.
2. Select the **Create Database** button in the top-right corner of the page.
3. In the **Create Database** modal, fill in the following fields:

| Field                                 | Requirements                                                             | Description                                                                                                                                                                                                   |
| ------------------------------------- | ------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Database Name**                     | 4-63 characters, alphanumeric plus `-` and `_` only. Cannot be "GLOBAL". | A unique identifier for your database. This cannot be changed after creation.                                                                                                                                 |
| **Database Description**              | 4-256 characters.                                                        | A human-readable description of the database's purpose.                                                                                                                                                       |
| **Default Bucket and Prefix**         | Required. Select from available buckets.                                 | The Amazon S3 bucket where assets in this database will be stored. If only one bucket is available, it is selected automatically. A bucket with S3 Transfer Acceleration turned on is marked `(accelerated)`. |
| **Restrict Metadata Outside Schemas** | Optional checkbox.                                                       | When enabled, only metadata fields defined in applied metadata schemas are allowed.                                                                                                                           |
| **Restrict File Upload Extensions**   | Optional. Comma-separated list (e.g., `.jpg,.png,.pdf`).                 | Limits file uploads to specified extensions. Leave blank or enter `.all` to allow all file types.                                                                                                             |

4. Select **Create Database**.

![Database listing page with databases](/img/database_page_20261109_v2.7.png)

:::tip
Choose a descriptive database name that reflects the type of assets it will contain, such as `building-models` or `site-scans-2024`. The name becomes part of asset URLs and cannot be changed later.
:::

---

## Step 2: Navigate to the Upload Page

1. In the side navigation, select **Create Asset**.
2. The upload wizard opens with the first step: **Asset Details**.

![Create Asset page showing the Asset Details wizard step](/img/create_asset_first_20261109_v2.7.png)

---

## Step 3: Enter Asset Details

Fill in the required fields on the **Asset Details** step:

1. **Asset Name** -- Enter a descriptive name for your asset. This is the primary display name used throughout VAMS.

2. **Database** -- Select the database you created in Step 1 (or any database you have access to) from the dropdown.

3. **Is Distributable?** -- Select **Yes** or **No**.

    :::info
    The **Is Distributable** setting controls whether file downloads are enabled for this asset. Select **Yes** if users should be able to download files from this asset. Select **No** to restrict the asset to viewing only.
    :::

4. **Description** -- Enter a description of at least 4 characters. This helps other users understand what the asset contains.

5. **Tags** (optional) -- Select one or more tags from the dropdown to categorize your asset. Tags are defined by your administrator in the **Tags Management** page.

    :::warning
    If your administrator has configured required tag types, you must select at least one tag from each required type before proceeding. Required tag types are listed in the constraint text below the Tags field.
    :::

6. **Compliance Schema** (optional) -- Select a compliance schema to bind to this asset instead of the database's schema, or leave it empty to inherit the database's. The field is available once a database is chosen. VAMS binds it once the upload completes. The field appears only when your role may list compliance schemas and bind one to an asset; see [Compliance](compliance.md#overriding-the-schema-of-one-asset).

7. Select **Next** to proceed to the metadata step.

<!-- The create asset screenshot above shows the Asset Details form -->

---

## Step 4: Add Metadata

The **Asset Metadata** step allows you to attach key-value metadata pairs to your asset.

1. If a metadata schema is applied to the selected database, required fields are displayed automatically. Fill in all required fields.
2. To add custom metadata, use the metadata editor to add key-value pairs. Each entry requires a key name, a value, and a value type (string, number, or boolean).
3. Select **Commit changes** to save your metadata entries before proceeding.

:::tip
Metadata makes your assets searchable and organizable. Common metadata keys include `project`, `location`, `captureDate`, `equipment`, and `author`.
:::

4. Select **Next** to proceed to the relationships step.

---

## Step 5: Configure Asset Relationships (Optional)

The **Asset Relationships** step lets you link your new asset to existing assets. This step is optional -- select **Next** to skip it.

VAMS supports three relationship types:

| Relationship | Description                                                                                                                                            |
| ------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------ |
| **Parent**   | The current asset is a child of the selected parent asset. Use this for hierarchical structures (for example, a building scan that belongs to a site). |
| **Child**    | The selected asset becomes a child of the current asset.                                                                                               |
| **Related**  | A general bidirectional association between assets with no hierarchy implied.                                                                          |

To add a relationship:

1. Select the relationship type tab (**Parent**, **Child**, or **Related**).
2. Use the asset selector to search for and select an existing asset.
3. Optionally add metadata to the relationship link.
4. Repeat for additional relationships.

:::info
Relationships can cross database boundaries. You can link an asset in one database to an asset in a different database.
:::

5. Select **Next** to proceed to the file selection step.

---

## Step 6: Select Files to Upload

The **Select Files to Upload** step lets you attach files to your asset. This step is optional -- you can create an asset without files and upload them later.

### Selecting Files

1. Add what you want to upload, in any combination:

    - **Add files** -- Pick one or more individual files.
    - **Add folder** -- Pick a folder. Its subfolders and their files come along, with the folder structure kept. This works in every current browser.
    - **Drop** files and folders together onto the upload zone.

    You can add more items at any time; each addition joins the current selection.

2. Check where the files will land. A picked folder and a dropped folder always land at the same path:

    - **A single folder added on its own** becomes the asset's contents, so its own name is dropped. For a folder `pack/` holding `scene.usda` and `props/pallet.usda`, the asset gets `/scene.usda` and `/props/pallet.usda`.
    - **Every other selection** keeps each folder's name as its top-level folder: several folders, or folders mixed with loose files. If you add a loose file after a single folder, the folder switches to keeping its name (`/pack/scene.usda`), and an info line says why.
    - **Loose files** keep their file name only, at the asset root.

3. For a single folder, choose **Upload folder contents** (the default here, name dropped) or **Upload folder** (name kept) under **How to add this folder**. This choice appears in its own box beside the drop area when there is room, and under it otherwise; without a single folder it is not shown and the drop area takes the whole width. The preview updates as you switch.

    ![Create Asset file step with a single folder added: the How to add this folder box beside the drop area, How files are added on the right, and the preview of each file's final path](/img/upload_create_asset_single_folder_20261231_v2.8.png)

4. Review the preview table below the upload zone. It lists the final asset path of every file, sorted by path, with its status and size underneath, and the total file count and size. You can filter by path, remove single files, selected files, or all files, and switch the view:

    - **All** -- every file in the selection.
    - **Errors (n)** -- the files that block the upload: **Duplicate path**, **Invalid path**, and an extension the database does not allow (for example **Extension .gltf not allowed**, or a preview file that is not one of `.png`, `.jpg`, `.jpeg`, `.svg`, or `.gif`).

    Also note:

    - **Duplicate paths are errors.** When two files would land at the same path (for example, two different folders with the same name), both rows are marked **Duplicate path** and **Next** stays blocked until you remove one. Nothing is skipped silently. An alert above the table gives the number of files with path errors, and its **Show errors only** action switches the table to the **Errors** view.
    - **Multi-file formats.** When a loose file can reference other files by relative path (`.usd*`, `.gltf`, `.obj`, `.fbx`, `.dae`, STEP, IFC, IGES and CAD assemblies, or `tileset.json`), an info alert suggests adding the whole folder with **Add folder** instead, so those references keep working. The alert does not block the upload.

    ![Create Asset file step with two folders added: each folder keeps its name as a top-level folder](/img/upload_create_asset_two_folders_20261117_v2.7.png)

### How Files Are Added

When the deployment uses upload sessions, the step also asks how the files reach the asset. **Use an upload session (recommended)**, the default, adds every file to the asset together once all of them have uploaded, so the asset does not change until then. **Add each file to the asset as it finishes** adds each file as soon as it has uploaded while the rest are still sending. Your last choice is remembered for you in this browser. Deployments without upload sessions do not show the choice.

![The Add Files form: the asset details box, the action row, then the files box with the destination folder above the drop area and the How to add this folder box beside it, and How files are added on the right](/img/upload_add_files_choice_action_row_20261231_v2.8.png)

**The action row.** **Cancel**, **Previous** and **Next** (on Create Asset) or **Cancel** and **Finalize and Upload** (on Add Files) sit in one row above the file list, with the number and total size of the selected files, so they stay in the same place however many files you add. The buttons look like the ones in the wizard's footer. Steps 1 to 4 of Create Asset all use this row at the top of the step (Cancel, Previous from step 2 on, **Skip to Review and Upload** where it is offered, and Next); on a narrow screen Next moves to its own full-width line at the end. The Review and Upload step has the same row, with **Create and Upload Asset** as its main button. While the main button is disabled, the reason is shown in that row.

**The layout.** Both pages follow the same order: the action row, one notice area (the database's extension restrictions, files that cannot be uploaded with a **Show errors** action, and notes about the selection), a files box with the drop area, which fills the box (on Add Files the **Destination folder** sits in this box, above the drop area), **How files are added** (two options with a one-line description and **Learn more**, in a side panel beside the files box on screens 1024 px wide or more, and under it on narrower ones), the **Selected files** list and a **More options** section that holds the overall preview image and the preview-file rules. The list opens by default for up to 20 files and starts collapsed above that; its header keeps showing the count and size. Sections with nothing to show are left out.

### File Extension Restrictions

If the selected database has file upload extension restrictions, an alert banner displays the allowed extensions. Files with disallowed extensions are marked with an error on their row in the preview table (for example **Extension .gltf not allowed**), count toward its errors, and block the upload until you remove them.

:::note
Preview files (filenames containing `.previewFile.`) are exempt from the database's extension restrictions, but must still be one of `.png`, `.jpg`, `.jpeg`, `.svg`, `.gif`, `.webp`, or `.bmp`. A preview file with any other extension is flagged before the upload starts, and rejects the whole upload request if it reaches the API.
:::

### Preview Files

VAMS supports two types of preview files:

-   **Overall asset preview** -- Use the **Asset Overall Preview File** uploader on the right side to select a single image (`.png`, `.jpg`, `.jpeg`, `.svg`, `.gif`, `.webp`, or `.bmp`, 5 MiB (5,242,880 bytes) or less) that represents the entire asset.
-   **File-level previews** -- Include files named with the `.previewFile.{ext}` convention in your upload. For example, `model.gltf.previewFile.png` is automatically used as the preview thumbnail for `model.gltf`.

5. Select **Next** to proceed to the review step, which lists the same final paths.

![The Select Files step with the action row, How files are added and the collapsible list](/img/upload_create_asset_files_step_20261231_v2.8.png)

---

## Step 7: Review and Submit

The **Review and Upload** step displays a summary of everything you have configured:

-   **Asset details** -- Name, database, description, distributable status, tags, the storage location and file-extension restrictions of the database, and the compliance schema in force (chosen for this asset or inherited from the database) with the rules it requires, when your role may read schemas.
-   **Files** -- The number and size of the files, the target folder, the preview image, how the files are added, and the list of all files with their paths, sizes, and types (asset file or preview file). The list starts collapsed above 20 files.
-   **Metadata** -- All key-value metadata pairs in a table with a count and paging. Left out when you entered none.
-   **Linked assets** -- A table with a count and paging: the link type (related, child or parent), then the linked asset. Left out when you linked none.

1. Review all information carefully. To make changes, select **Edit** on a section or use **Previous** to go back one step.
2. Each section can be collapsed, and **Edit** on a section returns to the step that holds it. The **Files** section lists the number and size of the files, the target folder, the preview image and how the files are added (an upload session or each file as it finishes). Sections for metadata and linked assets appear only when you entered some.
3. When satisfied, select **Create and Upload Asset** to begin the upload. The button is in the action row at the top of the step, beside **Cancel** and **Previous**.

![The Review and Upload step with collapsible sections](/img/upload_create_asset_review_20261231_v2.8.png)

![Upload progress showing file upload status](/img/upload_asset_finalprogress_20261109_v2.7.png)

---

## Step 8: Monitor Upload Progress

A finished file shows no time remaining in its progress bar.

After submitting, the upload workflow begins:

1. The wizard transitions to a progress view showing the status of each operation:

    - Asset creation in the VAMS backend
    - File uploads to Amazon S3 (with individual progress bars per file)
    - Workflow execution (if auto-triggered workflows are configured)

2. For large files, VAMS uses multipart upload to Amazon S3 for reliability. The progress bar updates in real time as each part completes. A file over 1 GiB is processed into the asset after its upload completes: the page then lists it under **Large files** as Processing, In the asset or Failed, and names each failed file with its reason. The page checks for up to an hour; `vamscli file upload-status` reads the same outcome later.

3. If VAMS refuses the upload before it starts, for example because a file has a blocked extension such as `.exe` (see [Blocked File Types](../architecture/security.md#blocked-file-types)), **Upload Initialization** shows the reason and lists the refused files. Sending the same files again fails the same way, so no **Retry Initialization** is offered: choose **Skip and Continue**, then remove or rename those files and start the upload again. A failure that may pass on a second try, such as a timeout, still offers **Retry Initialization**.

4. On a deployment without resumable upload sessions, do not close or navigate away from the page until all uploads complete.

:::warning
On a deployment without resumable upload sessions, closing the browser tab during an upload interrupts the files in progress. Completed files are kept, and you can add the remaining files from the asset detail page. With resumable upload sessions (the default in v2.8.0) the upload stays open on the server after you close the tab or reload the page; see [Uploads that continue in the Transfers panel](#uploads-that-continue-in-the-transfers-panel). VAMS still asks you to confirm before you close a tab that is sending files.
:::

### Uploads that continue in the Transfers panel

On a deployment with resumable upload sessions, the wizard creates the asset and then hands the files to the transfer queue. The page shows **Upload continues in the transfer queue**, and a **Transfers** button with the overall percentage appears in the top bar. The upload does not stop when you leave the page or open another one. Keep the browser tab open until it finishes.

While the queue holds the upload, the page's upload step reads **Handed to the Transfers queue** with a progress bar and a live count such as "1 of 2 files complete", and an **Open Transfers page** link when your role allows the page. It reads **Completed** only when the queue's upload has finished. The step shows no parts count, because the queue sends the files and reports them in Transfers.

![The upload step while the transfer queue holds the upload](/img/upload_step_in_transfer_queue_20261227_v2.8.png)

Select **Transfers** to open the panel. While uploads are running, its header shows how many are in progress and one overall progress bar with the percentage, the data sent, the current speed and the time left. When an upload finishes, fails, is cancelled or expires, a notification appears in the corner of the page. The **Transfers** button is in the top bar whenever the deployment enables resumable uploads, even with no transfers, and the panel's **Open Transfers page** link opens the same uploads on a full page (see [Transfers Page](web-interface.md#transfers-page)). Each upload is one compact row: its name, a status label, a thin progress bar, the data sent, and at most two small icon buttons on the right (the main action, such as Pause, Resume or Choose files, and Dismiss once it has ended) and a **More actions** menu (the three dots) with the rest: Cancel, Choose a folder, and Upload again for a changed file. A failed upload shows **Retry failed files** and **Submit with the failed files left out** as its two buttons, and **Abort upload session** and **Dismiss** in its menu. Hold the pointer over an icon or a status label to read its full name or explanation; a line of explanation shows under the bar only when the upload needs you. Several uploads to the same asset share one header. What each status means and what to do next:

| Status                        | What it means and what you can do                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| ----------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Queued**                    | Waiting for a free upload slot. It starts on its own.                                                                                                                                                                                                                                                                                                                                                                                                               |
| **Preparing**                 | The files are being registered with the server.                                                                                                                                                                                                                                                                                                                                                                                                                     |
| **Uploading**                 | Files are being sent. Select **Pause** to stop and **Resume** to continue where it stopped.                                                                                                                                                                                                                                                                                                                                                                         |
| **Retrying**                  | A part did not go through and is sent again after a short wait, for up to about three minutes, so a cut connection or a flaky link does not end the upload. The row shows the wait. If the part still fails, the upload becomes **Failed** and **Resume** tries again.                                                                                                                                                                                              |
| **Offline**                   | The device lost its connection. The upload continues when the connection returns. The panel shows **Offline** instead of a speed and a time left.                                                                                                                                                                                                                                                                                                                   |
| **Paused**                    | You paused it. Select **Resume**.                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| **Needs files**               | The tab was reloaded, so the browser no longer has the files. After a reload the queue continues each upload it can on its own and opens the Transfers panel when it needs you (see below). In Chrome and Edge, select **Allow access and continue**. Otherwise select **Choose files to continue**, or **Choose a folder** from **More actions**, and pick the same files. A file that changed since it was selected shows **Failed** with the reason (see below). |
| **Sign in required**          | Your sign-in expired. Sign in again, then select **Resume**. The upload keeps its place.                                                                                                                                                                                                                                                                                                                                                                            |
| **Finalizing**                | All files are sent and the server is adding them to the asset.                                                                                                                                                                                                                                                                                                                                                                                                      |
| **Complete**                  | All files are in the asset. Select **Dismiss** to remove the entry.                                                                                                                                                                                                                                                                                                                                                                                                 |
| **Failed**                    | Some files did not upload. Select **Retry failed files** to try them again, or **Submit with the failed files left out** to finish the upload with the files that landed. **More actions** has **Abort upload session** and **Dismiss**. See [When an upload fails](#when-an-upload-fails).                                                                                                                                                                         |
| **Cancelled**                 | You cancelled it. Files already added to the asset stay.                                                                                                                                                                                                                                                                                                                                                                                                            |
| **Expired**                   | The upload session ran out of time. Select **Start again** to send the files in a new upload to the same asset (when this tab still holds the files; otherwise you choose them again), or **Dismiss**.                                                                                                                                                                                                                                                              |
| **Started on another device** | An open upload for the same user that this browser does not hold, started in the command line or in another browser. Select **Choose files to continue** (see below).                                                                                                                                                                                                                                                                                               |

#### Folders reserved for system data

Inside an asset any folder name is fine: a folder named `pipeline`, `preview`, `temp-upload` or `workspace` (or its plural) below the asset is asset data, and its files are indexed, searchable and eligible for workflow triggers like any other file. Only VAMS's own top-level folders in the bucket (`pipelines`, `previews`, `temp-uploads` and `workspaces`, directly under the bucket's base prefix) are reserved. A file whose path would put it in one of them is refused with "The folder name 'pipelines' is reserved for system data. Rename the folder or upload without it."

#### When an upload fails

A failed upload lists its first three failed files with the reason for each. Select **Show all N failed files** to open the full list: filter it by path or reason, select **Copy list** to copy the paths and reasons, or download them as CSV or text. The list stays on the upload's row in the panel and on the **Transfers** page after the notification has gone. What the actions do:

-   **Retry failed files** sends the failed files again. The files that already landed are not sent again.
-   **Submit with the failed files left out** finishes the upload session with the files that uploaded. For an upload that adds each file as it finishes, those files are already in the asset and the session closes. For an upload that adds its files when the whole session completes, the uploaded files are added now. The failed files are left out and any parts of them already sent are discarded.
-   **Abort upload session** (in **More actions**) cancels the whole session. Files already added to the asset stay; files only staged on the server are discarded. While the server is finishing the session, the row says "Finishing up: try again in a minute."
-   **Dismiss** (in **More actions**) only hides the row in this browser. It does not abort or complete the session on the server; the session expires on its own if nothing else finishes it.

Submit, Abort and Dismiss ask first. The confirmation says how the upload adds files, how many are already in the asset, what is discarded, and that the action cannot be undone. The buttons follow what the server allows for the upload: when it does not allow resuming, **Retry failed files** is greyed with the reason and **Submit** is not shown.

A file refused because of a folder name says which name: for example, "The folder name 'pipeline' is reserved for system data. Rename the folder or upload without it."
**A file that changed.** When you choose a file again and its size is not the one the upload started with, or its size is the same but its contents are not (the queue compares a hash of the first and last MiB that it recorded when the file was first sent), that file stays **Failed** with "This file changed since the upload started." A copy with the same contents and only a new modification time (for example a file you downloaded or exported again) is not a change, and the upload resumes with it. The other files go on. Open **More actions** on the upload and select **Upload <file> again** to send its current copy in a new upload for the same asset and path; the old copy is dropped from the first upload. **Upload again** is available only when the server allows a new upload for the asset, and a disabled button says so. You can also select **Submit with the failed files left out** to leave the changed file out.

**After a page reload.** The queue tries to continue your open uploads by itself as soon as the page loads. Chrome and Edge can remember the files or folder you picked with **Add files** or **Add folder**, or dropped on the page. When the browser still lets VAMS read them (for example because you allowed VAMS to keep access on every visit), those uploads continue with no action from you. When the browser needs your permission first, the Transfers panel opens with a message at the top: select **Allow access and continue** once and allow the browser's prompt, and every upload with remembered files continues from where it stopped. Uploads without remembered files (Firefox, Safari, or files the browser could not remember) show **Choose files to continue**: pick the same files or folder, and they are matched by path and size. You can close the message; each upload keeps its own **Allow access and continue** or **Choose files to continue** button. The browser keeps one reference to a folder you chose, not one per file, and never keeps the file contents. A folder of 10,000 files takes about 240 KB of browser storage for its file paths (about 24 bytes a path) plus that one reference. If you do not allow access, or the files or folder were moved or removed, the page says so and you choose the files again as before (**Choose files** and **Choose a folder** are in the row's **More actions** menu while the saved access is offered, and on the row itself once it is not). The saved references are removed when the upload finishes, expires or is cancelled, when a different user signs in, and when you sign out. Firefox and Safari have no such option; they always ask you to choose the files again.

If the page says **Close your other VAMS tabs**, another VAMS tab from an older version still holds the browser storage that remembers uploads. Uploads in this tab keep running, but they cannot be resumed after a reload until you close the other tabs and reload this one.

**Continue an upload started elsewhere.** The Transfers panel and the Transfers page also list your open uploads that this browser does not hold, for example one started with `vamscli file upload` that was stopped, or one started in another browser. Each shows **Started on another device**, the asset, how many files the server already has, and when the upload expires. Select **Choose files to continue** (or **Choose a folder to continue** in **More actions**) and pick the same files or folder. VAMS matches each chosen file to the upload by its path under the folder (or its name for a single file) and its size, and sends only the files the server does not have yet. A file whose size differs from the one the upload started with stays **Failed** with the reason and can be sent again on its own with **Upload again**; files you did not choose are listed on the row and stay pending. After you choose, the row behaves like any other upload. **Cancel** is in **More actions**. The list comes from the server: **Choose files to continue** and **Cancel** are greyed out when the server does not allow them for you.

![The Transfers page with an upload started on another device](/img/transfers_started_elsewhere_20261227_v2.8.png)

**Which browsers resume what.**

| Browser                    | Resume after a reload without choosing files again | Folder picker that keeps access | Large downloads resume after a break                                   |
| -------------------------- | -------------------------------------------------- | ------------------------------- | ---------------------------------------------------------------------- |
| Chrome and Edge (Chromium) | Yes, with **Allow access and continue**            | Yes                             | Yes (see the Transfers page)                                           |
| Firefox                    | No: choose the same files again                    | No: folder input                | No: the browser performs the download and the row cannot show progress |
| Safari                     | No: choose the same files again                    | No: folder input                | No: the browser performs the download and the row cannot show progress |

Uploads resume on every browser; what differs is whether the browser can remember your files across a reload.

**Resume** and **Cancel** are available only when the server allows them for your role and the upload; a disabled button or menu item shows why. An upload keeps its place for the session's lifetime (7 days by default). If your role cannot use upload sessions, or the deployment does not have them, the wizard uploads as before and the files appear in the progress view of the page.

:::note[Asset Ingestion uses the transfer queue]
When upload sessions are on, the Asset Ingestion page (create an asset and upload its file in one step) first creates the asset, then hands the file to the transfer queue, so the upload resumes after a reload and shows in the transfers panel. If the queue cannot take the file, or the server stays unavailable for about ten seconds (the page asks at most three times and honours the server's wait time), the page says the new asset exists with no files, links to it, and offers **Upload files now** or **Delete empty asset** (shown only when your role may delete the asset). If an upload is cancelled or expires, the asset page shows an **Upload incomplete** warning; add the missing files from the File Manager. Dismiss the warning with its close button; it also disappears once newer files have landed in the asset. Without upload sessions the page uploads directly and shows its own progress, so keep it open until it finishes. The `/ingest-asset` API route is unchanged for API, CLI and connector callers.
:::

---

## Step 9: View Your Asset

After the upload completes:

1. Navigate to the asset by selecting the link in the upload completion summary, or:

    - Go to **Assets and Files** in the side navigation and search for your asset.
    - Go to **Databases**, select your database, then find your asset in the list.

2. On the asset detail page, verify:
    - The **details pane** shows the correct name, description, tags, and distributable status.
    - The **File Manager** tab displays your uploaded files in a directory tree.
    - The **Metadata** section at the bottom shows your key-value pairs.

![Asset detail page showing metadata, files, and properties](/img/view_asset_page_20261109_v2.7.png)

---

## Step 10: Try the File Viewer

If you uploaded a file in a supported format (such as `.gltf`, `.obj`, `.e57`, `.png`, `.pdf`, or `.mp4`), you can view it directly in the browser:

1. In the **File Manager** tab, select a file in the directory tree.
2. In the file details panel on the right, select **View File**.
3. VAMS opens the file in the appropriate viewer plugin. For 3D models, you can rotate, zoom, and pan the model interactively.

### Commonly Used File Formats

| Format                                          | Viewer                | Description                                                                                                                               |
| ----------------------------------------------- | --------------------- | ----------------------------------------------------------------------------------------------------------------------------------------- |
| `.gltf`, `.glb`, `.obj`, `.fbx`, `.stl`         | Three.js Viewer       | 3D models with full rotation and zoom                                                                                                     |
| `.e57`, `.las`, `.laz`                          | Potree Viewer         | Point cloud data with 3D navigation                                                                                                       |
| `.usd`, `.usda`, `.usdc`, `.usdz`               | Three.js Viewer       | Universal Scene Description files                                                                                                         |
| `.png`, `.jpg`, `.svg`, `.gif`, `.webp`, `.bmp` | Image Viewer          | Raster and vector images                                                                                                                  |
| `.tga`, `.tif`, `.tiff`                         | TIFF/TGA Image Viewer | Images browsers cannot show, decoded in the page; with location services, the GeoTIFF Map Viewer also opens `.tif` and `.tiff` on the map |
| `.mdl`                                          | Text Viewer           | NVIDIA MDL material files as text                                                                                                         |
| `.mp4`, `.webm`, `.mov`                         | Video Player          | Video playback with controls                                                                                                              |
| `.pdf`                                          | PDF Viewer            | Multi-page document viewing                                                                                                               |
| `.csv`                                          | Text Viewer           | Tabular data; Columnar Data Viewer also opens it                                                                                          |

:::tip
If a file has a preview image, the file page offers a **Preview** option that shows the image, including for a file that has no dedicated viewer. When you view an older version of the file, a notice on **Preview** says the preview belongs to the latest version.
:::

---

## Next Steps

Congratulations -- you have created your first database and asset in VAMS. To continue learning:

-   [Asset Management](asset-management.md) -- Learn about versioning, file operations, relationships, and advanced asset management
-   [Web Interface Overview](web-interface.md) -- Explore all pages and features of the VAMS interface
-   [Metadata Management](metadata-management.md) -- Deep dive into metadata schemas and metadata operations
-   [Tags](tags.md) -- Organize assets with tags
-   [Subscriptions](subscriptions.md) -- Receive change notifications
