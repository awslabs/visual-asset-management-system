# Web Interface Overview

This page provides a comprehensive tour of the VAMS web interface, covering each major page and its capabilities. For first-time setup, see [Getting Started](getting-started.mdx).

---

## Navigation Structure

The VAMS interface uses a persistent side navigation panel on the left and a top navigation bar. The side panel groups shared pages into six sections: **Home**, **Manage**, **Orchestrate & Automate**, **Admin - Data**, **Admin - Compliance**, and **Admin - Auth**. Your own pages, such as **API Key Management**, are in the profile menu in the top bar (see [Profile menu](#profile-menu)). Pages in both places are filtered based on your role permissions -- you will only see navigation items you are authorized to access. For the Compliance pages, see [Compliance](compliance.md). Add-ons a deployment enables can add navigation sections and pages of their own; see [Add-ons Overview](../developer/addons-overview.md).

:::info
If the navigation panel shows **No Access**, your account does not have any web route permissions assigned. Contact your administrator to request the necessary role assignments.

If it shows **Your pages are in the profile menu**, your role allows only pages that live in the profile menu. Open the menu with your user name in the top bar to reach them.

If it shows **Navigation could not be loaded**, the check for which pages you can open did not complete. Choose **Retry**. While the check has failed, Home still opens, and other pages show **Page access could not be checked** with a **Retry** button.
:::

The side navigation panel can be collapsed or expanded using the toggle control. VAMS remembers your panel state across page navigations within a session.

### Profile menu

The menu with your user name in the top bar lists the pages that belong to you, then **Sign out**:

| Item                   | Description                                                                                                                                                                                                                                     |
| ---------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **My Download Queue**  | Opens your download jobs across every asset, when the deployment enables Download as Zip. See [My Download Queue Page](#my-download-queue-page).                                                                                                |
| **API Key Management** | Opens your own API keys (**My Keys**). See [API keys](api-keys.md).                                                                                                                                                                             |
| **Sign out**           | Ends your session on this device. It is always the last item and is available even when your pages cannot load. See [Sign-Out and Identity Provider Sessions](../troubleshooting/known-limitations.md#sign-out-and-identity-provider-sessions). |

The page you are on is marked with a check mark in the menu, as the side navigation highlights the active page; it stays selectable. The menu lists only the pages your role allows. While the check for which pages you can open is loading, or if it did not complete, the menu shows **Sign out** only; the pages appear after you next move to another page. The menu is keyboard-operable: focus it, press **Enter** to open it, use the arrow keys to move, and press **Escape** to close it. On phone-width screens the menu is the user icon in the top bar; only on the narrowest screens (about 280 px) does it move into the **More** menu.

The **Settings** menu next to it holds the theme choice, which is stored in your browser. See [Setting your theme preference](getting-started.mdx#setting-your-theme-preference).

---

## Database Listing Page

Map thumbnails are read only for the databases on screen, a few at a time, as you scroll. The page for a database your role cannot read shows "This database does not exist or your role cannot read it." instead of an empty search result, in the Search view and in the Asset list view alike.

The **Databases** page displays all databases you have access to in a searchable, sortable table.

![Database listing page showing all databases in a searchable table](/img/database_page_20261109_v2.7.png)

### Key Features

| Feature             | Description                                                                                                                                                     |
| ------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Create Database** | Opens a modal dialog to create a new database with a name, description, default bucket, and optional restrictions.                                              |
| **Edit Database**   | Modify an existing database's description, bucket assignment, metadata schema restrictions, and file extension restrictions.                                    |
| **Metadata modal**  | Select a database to view and edit its metadata in a dedicated modal.                                                                                           |
| **Map thumbnails**  | When Amazon Location Service is enabled, toggle the **Show map thumbnails** option to display geographic previews for databases that contain geospatial assets. |
| **Text filtering**  | Use the search box to filter databases by name or other visible fields.                                                                                         |
| **Column sorting**  | Select any column header to sort the table in ascending or descending order.                                                                                    |
| **Pagination**      | Navigate through large database lists using pagination controls.                                                                                                |

**Create Database** is disabled, with the reason shown on hover or focus, unless the user's role may call `POST /database`. **Edit** and **Delete Selected** appear only to users whose role may call `PUT /database/{databaseId}` and `DELETE /database/{databaseId}`. A role that may only list databases, such as one built from the Compliance Admin template, sees the list with its **Compliance** links. The editor reads the bucket list (`GET /buckets`, an administrator route) only when it opens. A database name opens the database's assets page when the role may call the route that page lists from (`POST /search`, or `GET /database/{databaseId}/assets` in a deployment without OpenSearch); otherwise it opens the database's compliance page, or is not a link when that page is not allowed either. The **Metadata** link appears only when the role may call `GET /database/{databaseId}/metadata`. On the compliance pages the same rule applies: the database name in the database compliance page's breadcrumb opens the database's assets page only when the role may call the route that page lists from, and an asset name on the database compliance, Quarantine and Audit Log pages opens the asset's page only when the role may call `GET /database/{databaseId}/assets/{assetId}`; otherwise each is plain text.

The **Default Bucket and Prefix** field lists the buckets the API returns for the user's role (a `bucket` permission). A bucket an administrator added at run time (see [Bucket Management Page](#bucket-management-page)) is listed once it is enabled, marked "(added at run time, layout ...)" with its asset layout. The list holds every bucket the API returns (it reads every page of the answer), the VAMS default bucket first and then by bucket and prefix, and typing in it narrows the list to the buckets whose name, prefix or Region match. With none, the field says no bucket is available to the role. On **Edit**, a database whose bucket the role does not list shows that bucket's name and prefix as the current bucket; saving keeps it.

### Database Properties

Each database record displays the following information:

| Column                                                                    | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| ------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Database Name**                                                         | The unique identifier for the database.                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| **Description**                                                           | A human-readable description of the database's purpose.                                                                                                                                                                                                                                                                                                                                                                                                                      |
| **Total Asset Count**                                                     | The number of active assets in the database, including assets you cannot open.                                                                                                                                                                                                                                                                                                                                                                                               |
| **Downloads**                                                             | With usage metrics on: how many downloads were made from the database. Shown by default.                                                                                                                                                                                                                                                                                                                                                                                     |
| **Uploads**                                                               | With usage metrics on: how many uploads were made to the database. Shown by default.                                                                                                                                                                                                                                                                                                                                                                                         |
| **Favorites**                                                             | With usage metrics on: how many favorites the database's assets hold in total. Shown by default.                                                                                                                                                                                                                                                                                                                                                                             |
| **Viewer downloads**, **Last download**, **Last viewed**, **Last upload** | With usage metrics on: offered in the column preferences, not shown by default. **Last viewed** is the last time a viewer read one of the database's files.                                                                                                                                                                                                                                                                                                                  |
| **Metadata**                                                              | Opens the database's metadata, when your role may read it.                                                                                                                                                                                                                                                                                                                                                                                                                   |
| **Bucket Name**                                                           | The Amazon S3 bucket of the database's bucket registration, marked **Disconnected** when that registration left the deployment's configuration.                                                                                                                                                                                                                                                                                                                              |
| **Asset Location**                                                        | Where a new asset of the database is written: the base prefix and the layout below resolved for this database, for example `aba/test/{assetId}/` for the prefix `/aba`, the layout `{databaseId}/{assetId}` and the database `test`. `{assetId}` stands for each asset's ID. An asset that already has a stored location keeps it. A **Disconnected** registration takes no new assets, so its location shows where they went before. Empty when the database has no bucket. |
| **Base Bucket Prefix**                                                    | The prefix in that bucket under which the database's files are stored; `/` is the bucket root.                                                                                                                                                                                                                                                                                                                                                                               |
| **Bucket Layout**                                                         | The folder layout of new assets under the prefix: `{databaseId}/{assetId}` (a folder per database, then per asset) or `{assetId}` (a folder per asset), as **Bucket Management** shows it.                                                                                                                                                                                                                                                                                   |

**Base Bucket Prefix**, **Bucket Layout**, **Restrict Metadata Outside Schemas** and **Restrict File Upload Extensions** start hidden, so the table fits beside the navigation on a laptop screen; the table's preferences (the gear icon) show them, or hide any other column.

A database whose usage could not be read shows a dash, with the label "Usage not available", never a zero. Each usage column sorts like the others. With the usage columns on, **Restrict Metadata Outside Schemas** and **Restrict File Upload Extensions** and the **Metadata** link column start hidden along with **Base Bucket Prefix**, so the table keeps eight columns and fits a 1280 px page. Choose them in the column preferences to show them again.

---

## Asset Search Page

The **Assets and Files** page is the primary interface for discovering and browsing assets. A switch in the page title row chooses between two views: **Search**, available when Amazon OpenSearch or natural-language search is enabled, offers keyword and natural-language queries with filters and multiple view modes; **Asset list**, always available, lists the assets you are authorized to see with archive, permanent-delete, and unarchive actions. In both views an action your role does not allow, such as **Unarchive Selected** for a role built from the `database-user` template, is shown disabled with the reason. With only the asset list available, the page shows no switch. The active view is carried in the URL (`?tab=`).

The breadcrumb above the title ends with the page itself: on the all-databases page (`#/assets/`) it is the page title alone, and on a database's page it reads **Databases > Assets for {databaseId}**.

![Assets and Files page in the Search view: the Search and Asset list switch in the title row, the Keyword and Natural language switch above the search box, and the asset results for gearbox in the table](/img/asset_search_table_20261110_v2.7.png)

### View Modes

VAMS provides three ways to browse assets in the Search view:

| View Mode      | Description                                                                                                                                                                                         |
| -------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Table view** | A detailed tabular layout with sortable columns. Best for reviewing asset properties in bulk.                                                                                                       |
| **Card view**  | A grid of asset cards showing preview thumbnails. Best for visual browsing.                                                                                                                         |
| **Map view**   | A geographic map display showing asset locations. Available only when Amazon Location Service is enabled. In natural-language mode it pages through the natural-language answer, as the table does. |

### Search and Filtering

The Search view provides several mechanisms for finding assets:

-   **Keyword** / **Natural language** -- When both engines are enabled, choose how the query is read: keyword matching across indexed fields, or a natural-language description ranked by semantic similarity of each file's generated metadata, text, and renders. With only one engine enabled the control is fixed to that engine.
-   **Text search** -- Enter keywords to search across asset names and properties.
-   **Database filter** -- Filter assets to a specific database by navigating from the Databases page or using the database selector. On a database's page the filter is locked to that database and shows its name.
-   **Search notice and failures** -- Rare natural-language warnings, such as "Some result details couldn't be loaded. The matches are still shown.", appear in a dismissible **Search notice** above the results, as does a keyword search page the search time limit cut short ("The search ran out of time before every match on this page was checked ..."), whose count then shows as a minimum. A search that cannot finish, for example "Search is busy right now. Try again in a moment.", shows a **Search failed** notification with the reason and keeps every search control; when no results are on screen yet, a **Search did not finish** message above the results also says so. See [Search and Discovery](search-and-discovery.md#the-query-band).
-   **Column customization** -- Show or hide table columns to focus on the properties that matter to you.
-   **Property filtering** -- Use the filter bar to build complex queries combining multiple properties with AND/OR logic (keyword mode, or natural-language mode with Amazon OpenSearch enabled).

### Preview Thumbnails

When assets have preview images, thumbnails are displayed alongside each asset in all view modes. Previews are generated automatically by configured pipelines (3D files, and, when media previews are enabled, large images, TGA, TIFF and video) or can be uploaded manually during asset creation. An image under 5 MiB in an allowed preview format is shown as its own preview.

### Navigating to an Asset

Select any asset row in the table view or any card in the card view to navigate to the [asset detail page](#asset-detail-page). You can also access an asset directly using its URL in the format `/#/databases/{databaseId}/assets/{assetId}`.

---

## Asset Detail Page

The asset detail page is the central hub for viewing and managing a single asset. It is divided into three main sections: the **details pane**, the **tabbed container**, and the **metadata section**.

![Asset detail page showing preview, properties, and tabbed container](/img/view_asset_page_20261109_v2.7.png)

### Breadcrumb Navigation

A breadcrumb trail at the top of the page shows your current location in the hierarchy: **Databases > {Database Name} > {Asset Name}**. Select any breadcrumb segment to navigate back to that level.

### Details Pane

The details pane displays the asset's core properties and provides action buttons.

| Element                           | Description                                                                                                                                                                                                                                                |
| --------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Asset Name**                    | The display name of the asset, shown as the container header.                                                                                                                                                                                              |
| **Preview thumbnail**             | If a preview image exists, a clickable thumbnail is displayed. Select it to open a larger preview modal.                                                                                                                                                   |
| **Asset Id**                      | The unique identifier assigned to the asset.                                                                                                                                                                                                               |
| **Description**                   | The asset's description text.                                                                                                                                                                                                                              |
| **Type / Distributable**          | The asset type (file extension or "folder" for multi-file assets) and whether downloads are enabled. An info tooltip explains these fields.                                                                                                                |
| **Tags**                          | Any tags applied to the asset.                                                                                                                                                                                                                             |
| **Version selector**              | A dropdown to switch between asset versions. The current (latest) version is selected by default.                                                                                                                                                          |
| **Star and usage**                | With usage metrics on: a star that adds or removes the asset from your favorites, and counts of downloads, viewer downloads, uploads, workflow runs and favorites with the last dates. See [Usage and Favorites](asset-management.md#usage-and-favorites). |
| **Delete button**                 | Opens the asset deletion dialog (archive or permanent delete).                                                                                                                                                                                             |
| **Edit button**                   | Opens the update asset modal to modify name, description, type, distributable status, and tags.                                                                                                                                                            |
| **Subscribe / Subscribed button** | Toggle notification subscription for this asset's version change events.                                                                                                                                                                                   |

### Tabbed Container

Below the details pane, a tabbed interface provides access to the following sections:

| Tab                | Description                                                                                                                                                                                                                                                                                                                                                |
| ------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **File Manager**   | A split-pane file browser with a directory tree on the left and file details on the right. Supports uploading, moving, copying, renaming, archiving, and deleting files. When viewing a specific version, the label updates to **File Manager (v\{versionId\})** and file operations are read-only.                                                        |
| **Relationships**  | View and manage asset-to-asset relationships. Supports parent, child, and related link types, including cross-database relationships.                                                                                                                                                                                                                      |
| **Executions**     | View workflow execution history for this asset and trigger new workflow executions.                                                                                                                                                                                                                                                                        |
| **Comments**       | View and add comments on the asset using a rich text editor.                                                                                                                                                                                                                                                                                               |
| **Versions**       | View the full version history of the asset, including version aliases, comments, and archive status.                                                                                                                                                                                                                                                       |
| **Download Queue** | Your download jobs for this asset (archive jobs from Download as Zip), with status and progress, a search box with a refresh button, **Show all users** when your role allows it, and **Download**, **Cancel**, and **Delete** actions. Shown when the deployment enables Download as Zip. See [Download as Zip and the Download Queue](zip-downloads.md). |

### Metadata Section

Below the tabbed container, the metadata section displays all key-value metadata pairs associated with the asset. When a metadata schema is applied to the database, the interface enforces schema-defined fields and types. In online mode, edits are saved directly to the backend.

---

## File Viewer Page

When you select a file in the file manager and choose to view it, VAMS opens a dedicated file viewer page. If only one viewer plugin supports the file extension, the page opens the file in it; if several do, you choose one from the viewer dropdown.

![File viewer page displaying a USDZ 3D model in the Three.js Viewer](/img/view_file_page_usdz_20261109_v2.7.png)

### Supported Viewer Types

VAMS includes 26 built-in viewer plugins covering 3D models, point clouds, Gaussian splats, images (including TIFF and TGA, which browsers cannot show, plus WebP and BMP), video, audio, documents, text files such as NVIDIA MDL materials, and tabular data. The viewer is selected automatically when exactly one viewer supports the file extension, or when the top-priority viewer is configured to open automatically. Otherwise, when multiple viewers support the same extension, you choose one from a dropdown and can switch between them.

For the complete list of supported file viewers and extensions, see [File Viewers](../concepts/viewers.md).

:::tip
If a file's extension matches multiple viewers, the viewer dropdown lists them with the lowest priority number first, and the file opens once you choose one. If the file has a preview image, the file page also offers a **Preview** option that shows it in the Preview Viewer. The preview is always the one for the file's latest version. When you open an older version of the file and choose **Preview**, a notice above the viewer says the preview belongs to the latest version, not the version you are viewing; it does not appear for the latest version, on the **File** option, or when you view the file through an asset version.
:::

---

## Upload Page

The **Create Asset** page uses a multi-step wizard to guide you through asset creation. For a detailed walkthrough, see [Upload Your First Asset](upload-first-asset.md).

The wizard consists of five steps:

1. **Asset Details** -- Enter the asset name, select a database, set distributable status, provide a description, and assign tags.
2. **Asset Metadata** -- Add key-value metadata pairs. If the database has a metadata schema, required fields are enforced.
3. **Asset Relationships** (optional) -- Define parent, child, or related relationships with existing assets.
4. **Select Files to Upload** (optional) -- Choose files or folders to upload, with drag-and-drop support. Optionally provide an overall preview image.
5. **Review and Upload** -- Review all details and submit.

---

## Pipeline and Workflow Management Pages

### Pipelines Page

The **Pipelines** page lists all registered processing pipelines. Pipelines define individual processing steps such as 3D model conversion, point cloud processing, preview thumbnail generation (3D files, images and video), or GenAI metadata generation.

Each pipeline entry shows its name and id, its execution type, its owning database, its category, and how many configuration templates it carries, together with **Disabled**, **Archived**, or **System** where any applies. Entries are grouped by category or by database, and the list can be filtered by execution type, status, and database. A **System** pipeline is owned by the deployment: its entry opens read-only, only its `enabled` switch can be changed, its templates can have their configuration body and tag schema edited but cannot be added or deleted, and the Edit and Archive actions are hidden.

![Pipelines page grouped by category, with the two SYSTEM - GenAI pipelines carrying the System badge](/img/pipelines_page_system_badge_20261110_v2.7.png)

Each entry's **⋮** actions menu holds **Edit**, **Templates**, and **Archive**, limited to the actions your permissions allow. **Create Pipeline** in the page header starts a new one. Deleting a template from the **Templates** list reports a warning, kept on the list, when an auto-triggered workflow's trigger had chosen it as this pipeline's default.

![Pipelines page listing two built-in pipelines grouped by category](/img/pipelines_page_20261109_v2.7.png)

### Workflows Page

The **Workflows** page lets you create and manage workflows that chain multiple pipelines into automated processing sequences. Workflows run automatically when one of their triggers matches an upload, or manually from the workflow's own **Execute** action or an asset's **Automation** menu.

![Workflows page listing two built-in workflows with pipeline, execution, and trigger counts](/img/workflows_page_20261109_v2.7.png)

Each entry shows the workflow's name and id, its database and category, how many pipelines it runs, how many executions it has, and how many triggers it defines — with the number currently enabled called out when some are off — together with **Disabled**, **Archived**, or **System** where any applies. Filters narrow the list by status, by whether the workflow has an enabled trigger, and by database. A **System** workflow opens read-only: only its `enabled` switch and its triggers' `enabled` switches can be changed.

Each entry's **⋮** actions menu holds **Edit**, **Execute**, **View Executions**, and **Archive**, limited to the actions your permissions allow.

Creating or editing a workflow opens a step-by-step wizard, whose **Pipelines** step lists the steps in order alongside a graph of the resulting sequence.

![Workflow editor showing pipeline steps and visual graph](/img/workflow_editor_20261109_v2.7.png)

### Executions Page

The **Executions** page lists workflow executions across every workflow and database you may see. Filters narrow the list by status, trigger, workflow, workflow database, and time window; the output columns identify the asset each run wrote to. Runs of system workflows are hidden until you select **Show system runs**, and shown runs carry a **System** badge. Selecting a run opens its detail view, with tabs for its inputs, pipelines, outputs, settings, and logs.

A **Skipped** row records file-upload trigger launches that the workflow's concurrency restriction refused while another execution held the asset, file or file version. One row counts every launch that execution refused, shows how many under the badge and gives the reason on hover. Its detail view lists the files and, when you may read it, links the execution that blocked them. Skipped rows have no Abort action. Choose **All except skipped** in the status filter to hide them.

![Executions page listing workflow executions with status, trigger, and output columns](/img/executions_page_20261109_v2.7.png)

## My Download Queue Page

When the deployment enables Download as Zip, the **My Download Queue** page (`#/zipdownloads`), opened from the profile menu in the top bar, lists your download jobs across every asset, newest first, with each job's asset, archive name, request ID, status, progress, and expiry. Archive jobs are the only kind of download job today. The search box finds jobs by asset ID, asset name, request ID, or archive name among the jobs loaded, and the refresh button beside it reloads the list. A job that has succeeded can be downloaded; a queued or running job can be cancelled; a finished job can be deleted. The page lists only your own jobs. See [Download as Zip and the Download Queue](zip-downloads.md).

---

## Bucket Management Page

The **Bucket Management** page (`#/buckets`, in **Admin - Data**) lists every Amazon S3 bucket and prefix the deployment keeps assets in that your role may read: those of the deployment configuration and those added at run time, whatever their status. The seeded `admin` role opens it, and so does a role built from the Database Admin permission template (`database-admin.json`), read-only: that role lists and reads the buckets and, with run-time registration on, sees **Register bucket** greyed with the reason and gets no row action. Other roles need a web route permission for `/buckets`; a role built from the Database Admin template before 2.8.0 needs it added (see [Permissions: Database administrator](../developer/permissions.md#database-administrator)). Each row shows the bucket, prefix, Region, source (**Deployment configuration** or **Added at run time**), status (**Active**, **Pending**, **Disabled** or **Disconnected**), asset layout, fallback database, whether it is the VAMS default bucket, whether it uses Transfer Acceleration, its KMS key, a note when it is a second record of the same location, and a one-line history such as "Registered on 2027-01-05, enabled on 2027-01-06" (for a bucket the deployment configuration added: "Added by the deployment on 2027-01-04", which a bucket added by a version before 2.8.0 does not show; for a bucket the deployment configuration took over: "Added at run time on 2027-01-05, adopted by the deployment on 2027-02-01"; for a location registered again after it was deleted: "Registered on 2027-01-05, enabled on 2027-01-06, deleted on 2027-03-01, brought back at run time on 2027-03-02"; for a bucket a later deployment put back in the configuration: "Added by the deployment on 2027-01-04, removed from the deployment configuration on 2027-02-01, added again by the deployment on 2027-03-01"). The history names each time a bucket was added, registered, enabled after it was registered or brought back, adopted, removed or deleted, brought back, added again, or returned to run time by a rollback, in date order; disabling and enabling it again show in its status, not in the history, and do not push older steps out of it. The list starts sorted by bucket and then prefix, so the prefixes of one bucket stand together; sorting by another column replaces that order. The search box finds rows by bucket, prefix, ID, Region, fallback database or description, the **Source** and **Status** filters narrow the list, **Clear filters** resets them, and the refresh button beside the search box reloads the list from the start. The API returns the list 100 rows at a time: **Load more** adds the next rows, and while more remain the page says that the search, the filters and column sorting cover the rows loaded so far. The page uses the same layout, table and dialogs as the Pipelines, Workflows and Executions pages, in the light and the dark theme. On a narrower page (a laptop screen with the side navigation open, or a small window) the table leaves out the Source, Settings and History columns and shows their values under each bucket's location, so the table never scrolls sideways; when the page is too narrow for that (a phone or a tablet), each bucket shows as a card with the same values and actions (the status and the actions menu on top, the bucket and prefix under them across the card), the search box and the two filters line up with the cards, and column sorting is then not offered. A row that is a second record of the same location says "Second record of" and the location.

When run-time bucket registration is off for the deployment (`app.assetBuckets.runtimeRegistration.enabled` is `false`, the default), the page says it is read-only and offers no action. Buckets of the deployment configuration are always read-only here and show "Defined in the deployment configuration"; you change them in the configuration and deploy. A bucket a deployment removed from the configuration shows **Disconnected** and says how to bring it back: register the same bucket and prefix at run time, or add it to the configuration again.

With run-time registration on, **Register bucket** opens a wizard as a page of its own (`#/buckets/?register=1`, with a breadcrumb back to the list and a step indicator; a completed step can be reopened from the indicator). The button is greyed, with the reason, when your role's API permissions do not allow registering buckets:

1. **Details**: the bucket name (a bucket of the deployment account; a bucket of another account goes in the deployment configuration, see [Before you register a bucket at run time](../deployment/external-s3-setup.md#before-you-register-a-bucket-at-run-time)), prefix (`/` is the whole bucket), Region (a list of the Regions the deployment allows for run-time buckets, the deployment Region chosen first), layout, fallback database, KMS key, the direct-write settings and a description. The layout is **{databaseId}/{assetId} (recommended)**, a folder per database and then per asset (a location registered before keeps the layout it had), or **{assetId}**, a folder per asset. The fallback database is where bucket sync puts a file written directly to the bucket whose folder names no database it can use: a new registration has no database yet, so the name you enter is the base of a new database bucket sync creates on this bucket, named `<name>-<8 hex characters>`, so the name has at most 54 characters; a database that is on another bucket is refused. The description takes no control characters (line breaks, tabs, escape sequences). Name the KMS key when the bucket's default encryption uses a customer managed key, so the access setup includes its key-policy statements; validation fails otherwise. **Next** registers the bucket as **Pending**; when a field needs a change, the page says how many and moves to the first of them. When the same bucket and prefix were registered before (a configuration entry that was removed, or a run-time registration that was deleted after it was enabled), the registration comes back and the page says "This location was registered before; it keeps its ID, layout and assets".
2. **Access setup**: what the bucket needs before validation, as the API generated it for the registration: the bucket policy statements for this deployment's roles (with their size against the 20 KB bucket policy limit), the key-policy statements for a customer managed key, the Amazon EventBridge entry, and the CORS rule for this web app's origin, each with a copy button and the commands that apply it, and the API's notes: what the statements leave open by design, the advice to reserve the `vams:` tag keys, and anything you must add to the bucket policy yourself (see [The generated access policy](../deployment/external-s3-setup.md#the-generated-access-policy)).
3. **Validate**: **Run validation** checks the bucket and shows each check with its result (**Passed**, **Failed**, **Warning**, or **Not run** for a check that did not run because an earlier one failed) and reason until the run finishes (up to about two minutes). When checks failed, a line above the checks names them and says how many did not run because of them; only the failed checks count as failures, in the report and its notification. A run that is already going, started by another administrator, the CLI or an earlier dialog, is shown the same way until it finishes, and **Run validation** is greyed meanwhile. The step indicator marks Validate done only after a run that passed; when you move on without one it says **Not run** (with the reason, for example that your role does not allow validating buckets), or the state of the run (**Failed**, **Running**). [Validating a bucket registered at run time](../deployment/external-s3-setup.md#validating-a-bucket-registered-at-run-time) explains each check and its fix.
4. **Enable**: **Enable bucket** needs a run of the current settings that passed in the last 24 hours; it is greyed with the reason until the latest run passed for the current settings, and the API still decides the request. **Finish later**, the breadcrumb or the browser's Back button leaves the bucket pending in the list, and the page says so.

The actions menu of a run-time row offers **Edit settings** (fallback database, KMS key, direct-write settings, description; a new key sets the bucket back to pending; the fallback database is a database on this bucket, which the field suggests, or the base name of a new one bucket sync creates on it; when your role may not read the registration's fallback database the field is empty, says why, and is not sent, so the stored database stays), **Validate**, **Access policy** (the same generated bucket policy, key policy, EventBridge and CORS settings as the wizard's access setup step), **Enable**, **Disable** and **Delete**. The menu lists only the actions the API allows your role on that row (the API answers them per row and still decides each request); an action whose route your role's API permissions refuse, or that the row's state does not take, is greyed with the reason (for example, disable a bucket before you delete it). **Delete** asks you to type the bucket name and says what happens, as the API answers it: a bucket that was never enabled is removed; one that was enabled is disconnected and keeps its ID, and its databases and assets stay but cannot read or write files until the same bucket and prefix are registered again. Nothing in Amazon S3 changes, and the bucket policy statements you added stay until you remove them. **Enable** opens a dialog that names what enabling needs, reads the bucket's latest validation run, and greys its **Enable** button, saying to run a validation that passes first, when that run did not pass for the current settings. A row of the deployment configuration that a deployment removed says, under its status, how to bring it back. Each change is confirmed with a notification in the top right of the page. When the API refuses a request, the dialog stays open and shows the API's message, and a notification repeats it.

---

## Settings and Theme Toggle

The **Settings** dropdown in the top navigation bar provides access to theme preferences. VAMS offers two themes:

| Theme           | Description                                                                       |
| --------------- | --------------------------------------------------------------------------------- |
| **Dark Theme**  | Default theme with a dark background. Reduces eye strain in low-light conditions. |
| **Light Theme** | Light background theme for bright environments.                                   |

Select a theme from the dropdown to switch immediately. The active theme is marked with a checkmark. Your preference persists across browser sessions.

---

## Hash-Based URLs and Deep Linking

VAMS uses hash-based routing (URLs contain `#/`), which ensures compatibility across all deployment modes including Amazon CloudFront and Application Load Balancer distributions. You can construct direct links to any page in VAMS using these URL patterns.

### URL Patterns

| Target                    | URL Pattern                                                                                                             |
| ------------------------- | ----------------------------------------------------------------------------------------------------------------------- |
| Database list             | `https://<VAMS_WEBSITE>/#/databases/`                                                                                   |
| Specific database         | `https://<VAMS_WEBSITE>/#/databases/<databaseId>`                                                                       |
| Search page, a given view | `https://<VAMS_WEBSITE>/#/search?tab=asset-list` or `?tab=unified-search`                                               |
| Asset detail              | `https://<VAMS_WEBSITE>/#/databases/<databaseId>/assets/<assetId>`                                                      |
| File viewer               | `https://<VAMS_WEBSITE>/#/databases/<databaseId>/assets/<assetId>/file/<encodedFilePath>`                               |
| File at version           | `https://<VAMS_WEBSITE>/#/databases/<databaseId>/assets/<assetId>/file/<encodedFilePath>?version=<fileVersionId>`       |
| File at asset version     | `https://<VAMS_WEBSITE>/#/databases/<databaseId>/assets/<assetId>/file/<encodedFilePath>?assetVersion=<assetVersionId>` |
| Upload page               | `https://<VAMS_WEBSITE>/#/upload/`                                                                                      |
| Upload to a database      | `https://<VAMS_WEBSITE>/#/upload/<databaseId>`                                                                          |
| My Download Queue         | `https://<VAMS_WEBSITE>/#/zipdownloads`                                                                                 |
| Bucket Management         | `https://<VAMS_WEBSITE>/#/buckets`                                                                                      |
| Your API keys             | `https://<VAMS_WEBSITE>/#/auth/api-keys/?mode=user`                                                                     |
| All users' API keys       | `https://<VAMS_WEBSITE>/#/auth/api-keys/?mode=admin`                                                                    |

The `?mode=` value on the API keys page is a preference. The page opens the requested mode only if the API allows it for your role; otherwise it opens the mode your role does have (all users' keys for an administrator, your own keys for everyone else). The API still checks every call.

### File Path Encoding

File paths in URLs must be encoded using standard URL encoding (`encodeURIComponent` in JavaScript). Forward slashes in the file path become `%2F`.

**Examples:**

```
# File at asset root
https://vams.example.com/#/databases/building/assets/x7150abc/file/photo.jpg

# File in a subdirectory
https://vams.example.com/#/databases/building/assets/x7150abc/file/images%2Ffloor-plan.png

# File with specific version
https://vams.example.com/#/databases/building/assets/x7150abc/file/scan.e57?version=v2
```

:::tip[Sharing and bookmarking]
When sharing links or creating bookmarks, always include the `#/` portion of the URL. These deep links work without any server-side routing configuration and can be used in external tools, documentation, emails, or ticketing systems to link directly to specific VAMS content.
:::

:::note[Version query parameters]
When both `version` and `assetVersion` query parameters are provided, `assetVersion` takes priority. The `assetVersion` parameter shows the file as it existed at that specific asset version snapshot.
:::
