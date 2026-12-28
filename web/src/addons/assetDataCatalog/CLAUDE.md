# CLAUDE.md - Asset Data Catalog Add-on (web module)

Auto-loaded when working within `web/src/addons/assetDataCatalog/`. The web half of the Asset Data Catalog add-on: its pages, components and API layer, and its entries in the add-on web lanes. See `web/CLAUDE.md` for the frontend-wide steering (section 7.5 for the lanes) and `.kiro/steering/ADDON_ASSET_DATA_CATALOG.md` for the Kiro mirror (root `CLAUDE.md` Rule 11).

---

## Module Layout

This section records the add-on's files in this directory, one line each.

-   `api/assetDataCatalogAPIService.ts`: the calls of all nine routes; the only file that imports `apiClient`. Each call resolves to `[true, body]` or `[false, DataCatalogApiFailure]`.
-   `constants.ts`: the switch reading, `FAILURE_REASON_TEXT`, `noTableRootFilesText` (the empty-state line shown only when the status route returns `noTableReason`), poll timing, `DATA_CATALOG_API_ROUTES`, the web route and the messages.
-   `dataCatalogStatusCache.ts`: the status route body cache, the once-per-session route listing and the tab predicate.
-   `DataCatalogTab.tsx`: the asset page's Data Catalog tab: a `SegmentedControl` of three views (Overview, Tables, Query), a status line beside it, and on Overview the status fields, Reprocess, the database page link, the failure and polling messages and the empty state. The default view follows the status (`ready` with data tables opens Query, anything else Overview); Tables and Query are disabled until the status is `ready`. The view is local state, not a URL parameter. The polling code is unchanged.
-   `TopicHealthPanel.tsx`, `topicStats.ts`: the Topics view of the asset tab, offered only while `ASSET_DATA_CATALOG_ROS2_HEALTH_STATS` is published (`isRos2HealthStatsFeatureEnabled()`, mounted on first open). One `file_index` query (`TOPIC_HEALTH_REQUEST`: bag formats with a non-null `topic_stats`, 200 files, not recorded in the query history) and a table per topic. `parseTopicStats()` treats the JSON as untrusted (an unexpected shape gives no entry); the panel derives no permission.
-   `DataCatalogPanel.tsx`: the schema explorer and the query builder, which the tab and the page both host. With the `view` prop (the tab) it shows `tables` or `query` and keeps the query view mounted, hidden, once opened; without it (the page) the two sit side by side. The recent-queries `ButtonDropdown` sits beside the table select. An asset scope reads its columns from the asset schema route, a database scope takes the tables of the database schema route. It adds no outer padding.
-   `dslTypes.ts`: the DSL types, `DSL_BOUNDS`, `parseColumnType`, `validateQuery`, `toRequestBody` (a `bigint` above 2^53 goes out through `JSON.rawJSON`), `parseQueryJson` and `FILE_INDEX_COLUMNS`. The backend model `backend/backend/models/addon/assetDataCatalog.py` is the authority for every bound.
-   `dslPreview.ts`: the readable request preview (words and symbols, never SQL, never sent).
-   `queryForm.ts`: the builder's form state; literals stay text until `formToRequest` parses them (`BigInt` for integers, never `Number`).
-   `timeRange.ts`: the time range of the query form (the date-range picker value, the UTC bounds of a relative or absolute range, the time columns of a table and the `timeRange` predicate it makes; the compiler reads `from` as included and `to` as excluded); the form holds `timeRange` and `timeColumn`, `formToRequest(form, tables, now)` ANDs the predicate in front of the conditions, `requestToForm` takes a top-level `timeRange` out of the request again, and Run builds the request again at click time so a relative range counts back from then.
-   `SchemaExplorer.tsx`, `QueryBuilder.tsx`: the table and column explorer, and the form that emits the DSL with its Run button. Run is gated by `DATA_CATALOG_API_ROUTES.assetQueries` or `.databaseQueries` through `useAllowedRoutes`, and on the asset scope also greyed with `NOT_DISTRIBUTABLE_MESSAGE` when the asset record the API returned has `isDistributable: false` (passed down as the tab prop `isDistributable`; a display hint only, the API refuses the query).
-   `useDataCatalogQuery.ts`: the query lifecycle (start the asset or database query route, poll the query status route at 1, 2, 4, 8, then 10 s, cancel, retry, refresh, the 429 and WAF texts, a start with no reply says the outcome is unknown; status reads stop on 404, on two 403s or WAF blocks in a row and after about 5 minutes of other failures, and pause while the tab is hidden) and the session-only history (`sessionStorage`, key per signed-in user, 20 newest, cleared on sign-out by a listener on the core's `onPresignedUrlCacheCleared`).
-   `QueryResultsTable.tsx`: one results page at a time (the results route, `NextToken` paging with cached pages), warnings, **Download page as CSV** and **Open files**; it loads `OpenFilesPanel` lazily. **Chart results** opens `TimeseriesChart` (from the viewer lane, loaded lazily) on the whole result: it reads every page (1,000 rows a page, from the start, cancellable, stopping at the first refused or failed read) and names the source, the row count and the limit under the chart (`chartCaption`).
-   `csvExport.ts`: RFC 4180 export with a UTF-8 byte-order mark; a cell starting with `=`, `+`, `-`, `@`, a tab or a carriage return gains a leading `'`, except a plain number in a numeric column. No cell passes through a number conversion (a test reads the file).
-   `datasetSelection.ts`, `OpenFilesPanel.tsx`: The file resolution route files as dataset `FileInfo` (the key exactly as given), the time window and each file's start from `file_index`, and the dialog that opens `DynamicViewer` in dataset mode.
-   `RefreshFailedLine.tsx`: the "Could not refresh" line of a failed read.
-   `pages/DatabaseDataCatalogPage.tsx`: the database page, opened from "Search files across this database" (asset tab Overview) and, with its breadcrumb `Databases > <database> > Data Catalog` (the database crumb links to the assets page only for a role that may open it, as `DatabaseCompliance` does), titled `DATABASE_PAGE_TITLE` ("Data Catalog") with a one-line description: it searches the files (`file_index`) of the cataloged assets the role may read, not their data tables. A `SegmentedControl` offers Overview, Tables and Query (Query when the count is above 0, else Overview); Tables and Query mount when first shown and stay mounted, hidden, on Overview. The count line comes from `countSentence` ("At least N" when the schema route returns `catalogedAssetCountTruncated`) and links "How is this counted?" to the Overview. `DatabaseOverview.tsx` says what is searched and holds the Assets included table (Cloudscape `Table` with filter and pagination). `useIncludedAssets` fills it on demand with two `file_index` queries built in `includedAssets.ts` (an aggregate of the files and last catalog time per asset, then each file's asset, format and `table_names`), through `useDataCatalogQuery` with `recordHistory: false` so they stay out of Recent queries. A file forms a data table when `table_names` is not empty (`namesATable`); never use `record_count`, which is empty for most CSV and Parquet table files. The DSL has no non-empty-array condition and cannot group an array, so the per-file read is counted in the browser and stops at the 10,000-row limit (the list then says the table counts are a lower bound, a zero reads "Not counted" and other counts "at least N", `tableFilesText`). The list's layout follows the width of its own container (`useContentWidth`, a ResizeObserver; not the viewport, so an open side navigation counts; `includedLayout`): below 600 px (`INCLUDED_CARDS_BELOW_PX`) one Cloudscape card per asset with every field stacked, up to 900 px (`INCLUDED_ID_COLUMN_FROM_PX`) a table without the id column (each name carries the id as its title), above it the full table with the id on one truncated line. An unmeasured width gets the full table. The wrapper carries `data-testid="data-catalog-included"` and `data-layout`. The list shows only assets with indexed files; `listedSentence` says how many counted assets that is and that the rest have no indexed files yet (still building, or no data files the catalog can read). `useAssetNames` resolves asset names for the visible page and the result rows with `fetchAssetWithStatus` (four reads at a time, each id once; a 403, 404 or failure keeps the id). The Query view shows an Assets filter (`withAssetFilter` adds `asset_id` IN, at most 100; a recent query loaded back goes through the panel's `onRestoreRequest`, where `splitAssetFilter` gives the condition back to the filter) and the results table adds an asset name column. The explorer on this page has no "Query this table" button (`file_index` is its only table); the asset tab keeps it. Nothing here derives a permission: the Load button follows the allowed routes, and names and scope come from the API. Its root is `<Box padding={{ top: "m", horizontal: "l" }}>` inside a `data-testid="data-catalog-database-page"` div (the e2e overlap check reads only that root) and its `h1` sits in a `TextContent` in its own `Grid` row.

Every Cloudscape import is a subpath import (`@cloudscape-design/components/<name>`). User-visible text that names an asset or a database composes `Synonyms`.

## Lane Entries

This section records each core lane file the add-on fills and the entry it adds there.

-   `web/src/addons/addonAssetTabs.ts`: the `assetDataCatalog` entry (label "Data Catalog"), loaded with `lazyWithRetry(..., { storage: null })`, visible through `isDataCatalogTabVisible`.
-   `web/src/addons/addonDatabaseLinks.ts`: the `addonDatabaseLinks` lane, links under a database's name on the Databases list next to Compliance. The add-on's entry is labelled `DATABASE_PAGE_TITLE` ("Data Catalog"), opens `databasePageHref`, and shows for a row only when the switch is on, the row's `allowedAssetCapabilities` (from the API) holds `DATA_CATALOG_CAPABILITY_ID` and the allowed-routes listing allows `GET` on `DATA_CATALOG_API_ROUTES.databaseSchema` for that database. `pages/Databases.tsx` reads the lane and names no add-on.
-   `web/src/addons/addonRoutes.tsx`: `/databases/:databaseId/data-catalog` with `active` `#/databases/` and `featuresEnabledRestriction` `ASSET_DATA_CATALOG_ADDON`. There is no navigation entry: the page needs a database id and is reached from "Search files across this database" or by URL.
-   `web/src/visualizerPlugin/config/addonViewerConfig.json`: the `parquet-table-viewer`, `timeseries-chart-viewer` and `image-set-viewer` entries, each with `featuresEnabledRestriction` `ASSET_DATA_CATALOG_ADDON` and `datasetMode` (1,500 files). The viewer folders are `ParquetTableViewerPlugin/`, `TimeseriesChartViewerPlugin/` and `ImageSetViewerPlugin/` under `web/src/visualizerPlugin/viewers/`.
-   `web/src/visualizerPlugin/viewers/addonManifest.ts`: the three component paths.

## Feature Switches

This section records the `ASSET_DATA_CATALOG_ADDON` switch and what the web app gates on it.

The three gates:

-   The tab predicate reads the switch from the cached config (`isAssetDataCatalogFeatureEnabled`), then the API's route listing (no status request for a role without `GET` on the status route), then the status route answer (`capabilityEnabled`).
-   The database page is mounted by its route restriction, which `AppRoutes` applies from `useFeaturesEnabled()`. With the switch off its URL reaches the not-found panel and Create Constraint does not offer it.
-   Route gates, all decided by the API: `DATA_CATALOG_API_ROUTES` through `useAllowedRoutes` and `routeDisabledReason` (Reprocess, Run, Cancel and Open files), the route listing for the tab predicate and the database page's no-access panel, and `useWebRouteAllowed` for the "Search files across this database" link only. The listing reports a route only when the grant matches the `{param}` template. The web app derives no permission.
-   Disconnected bucket: under `BucketDisconnectedContext` the tab shows `BUCKET_DISCONNECTED_REASON` in place of Reprocess and does not poll; a 409 is shown as the API's own message.

## API Layer

This section records the service module in `api/` and the routes it calls.

`api/assetDataCatalogAPIService.ts` holds the calls. the asset and database query routes pass `retryOnThrottle: false`; the status, query status, results and file resolution routes take the caller's `AbortSignal`, which polling and cancel use. A read that got no reply shows `NETWORK_FAILURE_MESSAGE`; a start (Reprocess here) says the outcome is unknown (`REPROCESS_OUTCOME_UNKNOWN_MESSAGE`) and reads the status once. The status route bodies are cached per asset for the life of the page (`dataCatalogStatusCache.ts`). A failed poll keeps the last status and shows `RefreshFailedLine`. An action outcome is announced with `useToast().notify` (an error with `duration: 0`) and a failure's text also stays inline.

## Content Security Policy

This section records the origins the add-on's viewers need.

The add-on adds no CSP source. Its viewers (Parquet Table, Time-Series Chart, Image Set) read presigned S3 URLs, which the policy already admits through the partition wildcard of the S3 DNS suffix, and the chart library (uPlot) and the Parquet reader (hyparquet) are bundled, with no runtime CDN. `infra/test/addon/assetDataCatalog/assetDataCatalogCsp.test.ts` holds the whole policy unchanged with the add-on on and off in each partition.

## Tests

This section records where the add-on's tests live and the invariant each pins.

-   `api/assetDataCatalogAPIService.test.ts`: paths, options, failure mapping.
-   `constants.test.ts`: the route templates, poll delays, and `FAILURE_REASON_TEXT` against the codes in `backendPipelines/system/assetDataCatalog/lambda/catalogConstants.py`.
-   `dataCatalogStatusCache.test.ts`: the tab predicate. `DataCatalogTab.test.tsx`, `pages/DatabaseDataCatalogPage.test.tsx`, `lanes.test.tsx`: the tab, the page and the lane entries.
-   `dslTypes.test.ts`, `queryForm.test.ts`, `dslPreview.test.ts`, `fileIndexColumns.parity.test.ts` (the column list equals the infra table definition), `csvExport.test.ts`, `datasetSelection.test.ts`: the DSL, the form, the preview, the CSV escaping and the dataset helpers. `QueryBuilder`, `SchemaExplorer`, `useDataCatalogQuery`, `QueryResultsTable`, `OpenFilesPanel` and `DataCatalogPanel` have their own `.test` files.
-   `web/e2e/assetDataCatalog.databasePage.spec.ts`: the database page, its views, the Assets included list, the Assets filter, no dead Query this table button, no overlapping controls, and the builder; it creates no data, runs no query and skips without the switch, a database or the route.

## Naming

The add-on's web name is Data Catalog (the asset tab label and the database page title), never "Analysis": `DataCatalogPanel`, `DataCatalogScope`, `pages/DatabaseDataCatalogPage`, `DATABASE_DATA_CATALOG_WEB_ROUTE` and `web/e2e/assetDataCatalog.databasePage.spec.ts`. The failure-reason texts in `constants.ts` carry the same meaning and remedy per code as the "Failure reasons shown by `status`" table of the CLI troubleshooting page; change both together.
