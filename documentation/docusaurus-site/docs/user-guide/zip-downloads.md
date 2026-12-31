# Download as Zip and the Processed Download Queue

Download as Zip packages files, folders, or a whole asset into a single zip, tar, or tar.gz file. VAMS builds the archive in the background, so large selections do not have to finish while the browser waits, and the archive can reach 5 TiB. When the archive is ready, you download it from your **Processed Download Queue**.

Download as Zip is available when your administrator enables it for the deployment (`app.pipelines.useZipDownloads.enabled`). The controls appear only when the deployment has the feature and your role allows the zip download routes.

## What you can download

-   Any mix of files and folders from one asset, or the whole asset.
-   The current files, or the file versions recorded in an asset version.
-   Only assets that are distributable and not archived.
-   Only assets whose location is a folder. Download the files of an asset created on a single Amazon S3 object, which the upgrade step `assetLocationFileToFolder` has not converted to a folder, directly instead.

The archive holds the files the **File Manager** lists. The generated preview images of files (`{file}.previewFile.{ext}`, such as `model.glb.previewFile.png`), which the file list does not show, are left out of every zip download, under a folder, in the whole asset and in an asset version alike. A selection that holds nothing but such preview files is refused with **The selection has no files**.

VAMS refuses the whole archive, rather than leaving files out, when a selected file is archived, a deleted version, in an archive storage class (Amazon S3 Glacier Flexible Retrieval or Glacier Deep Archive), or has a blocked executable file type, and when the selection exceeds the deployment's limits on file count or total size. The reason names the file, so you can adjust the selection and try again.

VAMS also refuses an archive that holds a file and a folder of the same name, such as the file `/a.txt` and the file `/a.txt/b.txt`, because no folder can hold both when the archive is extracted. The reason names the file and one path in the folder (`'/a.txt' is a file and '/a.txt/b.txt' is in a folder of the same name`). Download the file and the folder separately: select the file alone in one zip download and the folder alone in another. An asset converted from a single file by the upgrade step `assetLocationFileToFolder` holds such a pair when its file had a companion folder, for example `/model.glb` and `/model.glb/notes.txt`, so its whole asset is refused the same way.

## Creating a zip download

1. Open the asset and select the **File Manager** tab.
2. Select the files and folders to include. Select the asset root to include the whole asset.
3. Open the **Export** menu in the file details toolbar and choose **Download as Zip**.
4. In the **Download as Zip** dialog, review the **Selection** summary and choose:
    - **Contents** -- **Current files**, or **An asset version** to archive the file versions recorded in the asset version you pick.
    - **Format** -- **ZIP (.zip)** (default), **TAR (.tar)**, or **Compressed TAR (.tar.gz)**.
    - **Compression** -- for ZIP, **No compression** (default) or **Compress (deflate)**. Most 3D formats are already compressed, so no compression is usually as small and faster.
    - **Archive name** -- optional. VAMS adds the extension for the format and replaces characters that are not allowed in file names.
5. Choose **Create zip download**. The archive job appears with the status **Queued** in the asset's **Processed Download Queue** tab and in **Processed Download Queue**. The confirmation message's **View Processed Download Queue** switches this asset page to its **Processed Download Queue** tab (the page address gains `?tab=zipDownloads`, so the link can be bookmarked or shared).

![Export menu on the File Manager tab with three files selected, listing Download Files, Download as Zip and Share File(s) URL](/img/download_as_zip_export_menu_20261208_v2.7.png)

![Download as Zip dialog showing the selection, contents, format, compression and archive name options](/img/download_as_zip_dialog_20261208_v2.7.png)

**Download as Zip** is hidden for an asset that is not distributable or is archived.

When the selection includes an archived or deleted file or folder, the dialog lists it and **Create zip download** stays unavailable; remove it from the selection, or restore it first. A selection can hold up to 1,000 files and folders; files inside a selected folder count as that folder, so select folders for larger selections.

## The Processed Download Queue

The Processed Download Queue lists your download jobs. Archive jobs from Download as Zip are the only kind today. Each asset has a **Processed Download Queue** tab that lists your jobs for that asset. The **Processed Download Queue** entry in the profile menu (the menu with your user name in the top bar) lists them across every asset, and shows only your own jobs. On a deployment with resumable uploads it opens the queue in the **Downloads** segment of the **Transfers** page (`#/transfers?view=processed`), below the active downloads; otherwise, or when your role may not open the Transfers page, it shows the queue on its own page. The old address `#/zipdownloads` works the same way, so existing links and bookmarks keep working.

![The Processed Download Queue in the Downloads segment of the Transfers page](/img/transfers_downloads_processed_queue_20261231_v2.8.png)

![The asset page's Processed Download Queue tab listing a finished archive job with its selection, format, size, status, expiry and download and delete actions, and the My jobs / Show all users toggle](/img/download_queue_tab_20261231_v2.8.png)

### Your jobs and every user's jobs

The asset's **Processed Download Queue** tab opens on **My jobs**. When your role allows it, a **My jobs** / **Show all users** toggle at the right end of the row above the table lists every user's jobs for that asset, with a **Requested by** column. Your administrator grants it through the all-users list route (see [Permissions](../developer/permissions.md#zip-download-routes-on-roles-built-from-earlier-templates)); you also need read access to the asset. Without it, the choice is not shown. A finished job shows its download button only when the download would be allowed, in **My jobs** and on the **Processed Download Queue** page as well: on an asset that is quarantined without an exception, while `app.compliance.quarantineBlocksDownload` is on, no row offers one.

-   You can download another user's finished archive when your role lets you download files from that asset. Its files are checked again when you choose **Download**, as for your own jobs.
-   Only the user who requested a job can cancel or delete it, so another user's job shows no **Cancel** or **Delete**.
-   Another user's job shows its selection summary (counts of files and folders), not the list of selected paths.
-   A job whose record has no asset key (a record that predates the asset index) appears only to its requester until it expires.
-   Each download of another user's archive is recorded in the audit log with both user IDs.

The search box above each list finds jobs by asset ID, asset name, request ID, archive name, or (with **Show all users**) the requester, and the refresh button beside it reloads the list. The search covers the jobs already loaded; when more jobs exist than one load holds, choose **Load more** to add older jobs, which the search then includes.

| Status        | Meaning                                                                                                                                                                                                   |
| ------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Queued**    | The job is starting.                                                                                                                                                                                      |
| **Preparing** | The archive is being written. The progress bar shows files and bytes written.                                                                                                                             |
| **Ready**     | The archive is ready to download.                                                                                                                                                                         |
| **Failed**    | No archive was produced. The reason is shown with the job, for example the path of a file that was refused. A run aborted from the **Executions** page fails with **Cancelled from workflow executions**. |
| **Cancelled** | You cancelled the job before it finished.                                                                                                                                                                 |

If a job fails with **The archive job was stopped** or **The archive job stopped responding**, its archive job ended before it finished, for example because it was stopped by an administrator or ran out of memory; create the job again. If it fails with **The archive job waited too long to start**, too many archive jobs were running at once; create it again later. See [Zip Archive troubleshooting](../pipelines/zip-archive.md#troubleshooting) if a failure recurs.

While a job is queued or running, the list refreshes itself every few seconds. A job on the first page that was deleted in another window leaves the list at the next refresh. When two refreshes in a row fail, **Could not refresh the Processed Download Queue** appears above the list: the list keeps the last answer and keeps trying, and **Retry** refreshes it at once.

Each job's actions are icon buttons in its **Actions** column, named for screen readers and in their tooltip: a download icon (**Download**), a close icon (**Cancel**) and a remove icon (**Delete**). An action your role does not allow is greyed, with its reason when you hover or focus it.

-   **Download** -- available when the job has succeeded. VAMS checks the archive's files again first: if a file in it has since been archived, deleted, or blocked, the download is refused with **A file in this archive has since been archived or deleted. Restore it, or create a new zip download without it.** If VAMS cannot check all of the archive's files in time, which can happen for a very large archive, the message is **The files in this archive could not be checked right now. Try again in a moment.** Nothing is wrong with the archive: choose **Download** again. Otherwise VAMS issues a short-lived link and the archive downloads through the transfer queue, like a file's **Download**: it appears under **Active downloads** on the **Transfers** page and in the **Transfers** list in the top bar as a **Processed download**, with progress, **Cancel** and **Retry**. In Chrome and Edge you choose where to save it, and a dropped connection or an expired link picks up where it stopped (VAMS asks for a new link for the same job, and a job that has expired or was deleted stops with that reason). In other browsers, or when the bucket does not let the browser read the range headers, the browser saves the archive under its archive name and the list shows it as handed to the browser. Choose **Download** again for each later download.
-   **Cancel** -- available while a job is queued or running. The Zip Archive run stops and nothing is kept. A cancel never deletes a job. If the job finishes while the cancel dialog is open, the dialog says so and no longer offers the cancel; close it and download or delete the job from the list. If the job finishes just before your cancel reaches it, it keeps its outcome and a message says it finished before it could be cancelled.
-   **Delete** -- available when a job has finished. The archive and the job are removed.

## Retention

A zip download is available for 7 days after the job was created; the **Expires** column shows when. After that it is removed from the list and its archive can no longer be downloaded. The archive file itself is deleted automatically by an Amazon S3 lifecycle rule, usually within a day or two after the job expires. An archive of an asset that is later archived can no longer be downloaded either, and is deleted the same way. When an asset is permanently deleted, every user's zip downloads of it are deleted with it, including one that is still being built. The Zip Archive run of such a job ends **Failed** on the **Executions** page (with **Show system runs**); this failure is expected and needs no action. Download the archive before it expires, or create a new zip download.

## Limits

Your administrator sets these limits for the deployment:

| Limit                                         | Configuration key                                        | Default |
| --------------------------------------------- | -------------------------------------------------------- | ------- |
| Files in one archive                          | `app.pipelines.useZipDownloads.maxFilesPerRequest`       | 100,000 |
| Total size of one archive                     | `app.pipelines.useZipDownloads.maxTotalBytesPerRequest`  | 5 TiB   |
| Your active (queued or running) zip downloads | `app.pipelines.useZipDownloads.maxActiveRequestsPerUser` | 5       |
| Entries in one selection                      | --                                                       | 1,000   |

Select a folder rather than its files one by one to stay within the selection limit; a folder counts as one entry.

The active-job limit is checked when a job is created, so several zip downloads created at the same moment can briefly exceed it.

If you lose access to an asset, its zip downloads disappear from your lists and can no longer be downloaded, cancelled, or deleted. A queued or running one ends with its run (at most 12 hours) and counts toward your active-job limit until then.

## Permissions

Creating a zip download requires the same asset permission as downloading a file, plus access to the zip download routes, which the shipped database user, database administrator, and read-only permission templates include. A role built from a template of an earlier release may reach only some of the routes, for example create a job but not cancel it; your administrator can check it against [Zip download routes on roles built from earlier templates](../developer/permissions.md#zip-download-routes-on-roles-built-from-earlier-templates). Your permission on the asset is checked again each time you list, open, or download a job, so a job on an asset you can no longer read stops appearing. See [Permissions](permissions.md).

## Related topics

-   [Asset Management](asset-management.md#download-and-share-urls) -- Downloading and sharing individual files
-   [Zip Download Commands](../cli/commands/zip-downloads.md) -- Create and download zip downloads with `vamscli`
-   [Zip Downloads API](../api/zip-downloads.md) -- The REST endpoints
-   [Zip Archive Pipeline](../pipelines/zip-archive.md) -- How the archives are built
