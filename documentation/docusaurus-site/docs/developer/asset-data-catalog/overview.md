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
