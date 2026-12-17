---
sidebar_label: Overview
---

# Asset Data Catalog Add-on

:::note In development

This page is a stub for the Asset Data Catalog add-on, which is in development and ships with that add-on. Nothing it names (configuration keys, routes, commands, tools) is available in this release.

:::

The Asset Data Catalog add-on makes the tabular and robotics files of an opted-in asset queryable: a subscriber and the catalog system pipeline keep a catalog of those files current in the AWS Glue Data Catalog, and queries run in Amazon Athena. It is configured with `app.addons.useAssetDataCatalog`, deploys under `AddonBuilder`, publishes the `ASSET_DATA_CATALOG_ADDON` feature switch and serves the `/addon/data-catalog/*` API. Its code is in `backend/backend/handlers/addon/assetDataCatalog/`, `infra/lib/nestedStacks/addon/assetDataCatalog/` and `web/src/addons/assetDataCatalog/`.

The add-on uses the AWS Glue Data Catalog in IAM-only mode. Accounts where AWS Lake Formation permissions are enforced on the catalog are not supported.

-   [Enable](enable.md)
-   [User Guide](user-guide.md)
-   [Resources](resources.md)
-   [Uninstall](uninstall.md)
-   [CLI Commands](cli-commands.md)
-   [CLI Troubleshooting](cli-troubleshooting.md)
-   [External Producers](external-producers.md)
-   [Catalog Pipeline](catalog-pipeline.md)
-   [MCP Tools](mcp-tools.md)

## Limits for producers

A producer that writes files into asset folders meets these limits. [External Producers](external-producers.md#limits) lists them with their effect.

-   **Burst.** More than 20 single-file launches for one asset within a 60 s window become one whole-asset run, and a later change is absorbed by that run until it has listed the asset.
-   **Upload and key limits.** An upload request holds at most 1,000 files. An object key written directly to Amazon S3 is at most 1,024 UTF-8 bytes. A file sent through the upload API is staged under a longer key first, so its key is at most 998 UTF-8 bytes less the bucket's prefix.
-   **Concurrency.** At most `launcher.maxConcurrency` catalog runs (5 by default) hold a slot at once. A launch with no free slot waits in the queue.

## Glue tables and sessions

Each table of each catalogued asset is one table in the add-on's Glue database, named from the asset's key and the table's name, so the number of Glue tables grows with the number of assets and the number of tables each declares or infers. AWS allows 200,000 tables per Glue database. The reconcile sweep logs a warning when the database holds more than 160,000 tables. Above the quota a table's registration fails with `glueTableQuotaExceeded` in the run report, and the asset records `DataCatalogTableRegistrationFailed`.

A producer that creates one asset per session (one asset for each robot run or each recording, for example) adds that session's tables each time, so it reaches the quota sooner than one that appends to a long-lived asset. Put sessions of one dataset into folders of one asset when the data is queried together, and keep the number of tables a schema declares low.

## Run folders

A table the pipeline owns (extracted tables and `file_index`) changes folder only when a commit rebuilds it; new files are appended into the current folder. A superseded folder is deleted `query.maxQueryRuntimeSeconds` + 60 seconds after the swap, about 11 minutes by default, so a file unarchived after that is extracted again rather than pointed at its old parts.

A run's outputs manifest lists at most 10,000 of the objects it wrote; the rest are counted in `directWritesOmitted`.

## Audit

Each route that answers records one audit action, with the entity type shown:

| Action                         | Route                                                                       | Entity type | Kind  |
| ------------------------------ | --------------------------------------------------------------------------- | ----------- | ----- |
| `assetDataCatalogStatusGet`    | `GET /addon/data-catalog/database/{databaseId}/assets/{assetId}/status`     | `asset`     | read  |
| `assetDataCatalogSchemaGet`    | `GET /addon/data-catalog/database/{databaseId}/assets/{assetId}/schema`     | `asset`     | read  |
| `databaseDataCatalogSchemaGet` | `GET /addon/data-catalog/database/{databaseId}/schema`                      | `database`  | read  |
| `assetDataCatalogReprocess`    | `POST /addon/data-catalog/database/{databaseId}/assets/{assetId}/reprocess` | `asset`     | write |

A reprocess records the run it queued (`pendingReprocessRunId` and `pendingReprocessSince`) and, in its details, the path, the result (`queued` or `alreadyQueued`) and the execution group. A failed request is recorded as `failed` by the request decorator, and a 401 or 403 adds nothing: the authorization record is the denial's record. The query routes record their own actions when their handlers ship.
