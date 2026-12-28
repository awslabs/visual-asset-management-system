---
sidebar_label: MCP Tools
title: Asset Data Catalog MCP Tools
---

# Asset Data Catalog MCP Tools

The VAMS MCP server registers the add-on's tools only when the deployment publishes the `ASSET_DATA_CATALOG_ADDON` feature switch, which the server reads once when it starts. This page lists each tool with its tier, what it does and its parameters.

:::note[Tool sets and gates]
The `data-catalog` set holds every tool of the add-on. Write tools need `VAMS_ENABLE_WRITES=true`. The API's authorizer and the caller's role decide what each call may do; a tool a role may not use answers `403`. See [MCP Server](../../../mcp/mcp-server.md) for installation, the gates and the tool sets.
:::

After an administrator enables the add-on, sign in again with `vamscli auth login` and restart the server in the client, because the server reads the feature switches once, when it starts.

| Tool                               | Tier                    | What it does                                                                                                                                                                     | Parameters                                     |
| ---------------------------------- | ----------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------- |
| `get_asset_data_catalog_status`    | Read                    | Reads an asset's catalog status (`catalogStatus`, `failureReason`, `noTableReason`) and its tables.                                                                              | `database_id`, `asset_id`                      |
| `get_asset_data_catalog_schema`    | Read                    | Reads the tables and columns of one asset's catalog.                                                                                                                             | `database_id`, `asset_id`                      |
| `get_database_data_catalog_schema` | Read                    | Reads the combined catalog schema of a database's cataloged assets and the count of those you may read (`catalogedAssetCountTruncated` is true when the count is a lower bound). | `database_id`                                  |
| `get_data_catalog_query`           | Read                    | Reads the status of a query you started (`QUEUED`, `RUNNING`, `SUCCEEDED`, `FAILED`, `CANCELLED`).                                                                               | `query_id`                                     |
| `get_data_catalog_query_results`   | Read                    | Pages the rows of a succeeded query, with `columns`, `warnings` and `resultTruncated`.                                                                                           | `query_id`, `max_items`, `starting_token`      |
| `resolve_data_catalog_query_files` | Read                    | Pages the asset files a `files`-mode query matched.                                                                                                                              | `query_id`, `max_items`, `starting_token`      |
| `query_asset_data_catalog`         | Read (billed query)     | Starts a query on one asset's tables; it creates a short-lived query record, is billed for the data it scans and takes the JSON DSL, never SQL.                                  | `database_id`, `asset_id`, `query`             |
| `query_database_data_catalog`      | Read (billed query)     | Starts a query across a database's cataloged assets; it creates a short-lived query record, is billed for the data it scans and takes the JSON DSL, never SQL.                   | `database_id`, `query`                         |
| `reprocess_asset_data_catalog`     | Write (starts compute)  | Queues a catalog rebuild for an asset or one of its files; `alreadyQueued` returns the pending run and queues nothing.                                                           | `database_id`, `asset_id`, `relative_file_key` |
| `cancel_data_catalog_query`        | Write (cancels a query) | Cancels a query you started.                                                                                                                                                     | `query_id`                                     |

**Time buckets.** Both query tools take the `bucket` projection in `aggregate` mode: `{"kind": "bucket", "ref": {"column": "log_time_ns"}, "width": 1000000000, "as": "t"}` on an integer time column (the width in the column's own unit), or `{"kind": "bucket", "ref": {"column": "ts"}, "unit": "hour", "as": "t"}` on a timestamp column (`second`, `minute`, `hour` or `day`). One per query. The bucket is grouped by itself and is never listed in `groupBy`; the series columns are. Order by its alias. The start answer warns `buckets:overLimit` when a time range on the bucket column holds more buckets than the limit returns. The tool descriptions say the same, so an agent can build the request without this page.

The six plain reads suit an approval list. The two billed query tools are registered with the reads but are not read-only (`readOnlyHint` is false, because each creates a query record), and they and the two write tools stay off it; see [auto-approval](../../../mcp/mcp-server.md#auto-approval).
