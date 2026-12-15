---
sidebar_label: CLI Troubleshooting
title: Asset Data Catalog CLI Troubleshooting
---

# Asset Data Catalog CLI Troubleshooting

:::note In development

This page is a stub for the Asset Data Catalog add-on, which is in development and ships with that add-on. Nothing it names (configuration keys, routes, commands, tools) is available in this release.

:::

This page lists the refusals of `vamscli data-catalog` and how to recover from each.

## Alarms and queue recovery

The add-on creates five alarms with no action (see [Resources](resources.md#amazon-cloudwatch-alarms)). To be notified, attach an Amazon SNS topic of your own as an alarm action.

-   **Launcher dead-letter queue.** Run `assetDataCatalogReconcileSweep` with `{"operation": "enqueue"}`, then purge the dead-letter queue.
-   **File or asset dead-letter queue.** Inspect the function's CloudWatch Logs, fix the cause, then redrive the dead-letter queue.
-   **Query reaper.** `dataCatalogQueryService` runs every five minutes with `{"operation": "reapQueries"}`.
-   **Recursive-loop detection.** The catalog launcher and the reconcile sweep, and only those, run with detection off in the `aws` and `aws-eusc` partitions: the launcher sends a waiting or deferred launch back to its own queue, and the sweep continues a long pass by invoking itself, with a cap on its own invocations. The file and asset subscribers and the prune function keep detection on. What ends a chain is the catalog workflow stamp (guard LG2): a version written by the catalog's own run carries `vams-changesource: workflowExecution` and the catalog workflow's id, and the file subscriber ignores it (the `catalogSelfWrite` count in its `dataCatalogMetrics` line), so a chain ends within three to four hops, under the detection limit. No producer may write that stamp on a file that is not the catalog's own output, because the subscriber would never catalog it. The `RecursiveInvocationsDropped` metric of `assetDataCatalogAssetSync` (alarm `assetDataCatalogAssetSyncRecursionDropped`) staying at zero is the check.

## Enabling an asset

-   **The status is `failed` with `DataCatalogFolderConflict`.** The asset's `catalog/` folder holds something the catalog does not own (a file other than `schema.json` and `tables/`, a folder other than `tables/`, a `schema.json` that is not valid, or table files with no `schema.json`). Move or delete those objects, or fix the `schema.json`. The status clears the next time the reconciler runs for the asset: remove the capability and add it again.
-   **The status is `failed` with `DataCatalogAssetLocationNotSupported`.** The asset's location is a single file, or the asset has no stored location. The catalog needs a folder location.
-   **The status stays `building` and no run starts.** The asset is on a disconnected bucket. Reconnect the bucket. The reconcile sweep (Task 44b, not built yet) will enable the asset; until then remove the capability and add it again, or send the asset's reconcile body as described in the next item.
-   **The status is `building` after the add-on was switched off and on.** The asset's last commit is older than the current Glue database, so its tables are gone. The status stays `building` until a run commits into the new database. The sweep (Task 44b) is not built yet, so nothing finds these assets on its own. Two steps work now. Reprocess the asset (`POST /addon/data-catalog/database/{databaseId}/assets/{assetId}/reprocess`, allowed to a user who can reprocess that asset): the run registers the tables again and the status returns to `ready` when it commits. Or, once the subscriber mappings are enabled, an operator with `sqs:SendMessage` on the asset sync queue sends the asset's reconcile body: `aws sqs send-message --queue-url <ASSET_DATA_CATALOG_ASSET_SYNC_QUEUE_URL of the function assetDataCatalogAssetSync> --message-body '{"eventSource":"vams:reconcile","reconcileType":"asset","databaseId":"<databaseId>","assetId":"<assetId>"}'`. Until the mappings are enabled the queue is not read. A status that cannot read the Glue database is `building` as well, never `ready`.
-   **An asset unarchived without its files shows `ready` but queries answer `Unknown table`.** The asset's files are still archived, so there is nothing to catalogue. Restore the files (`vamscli file unarchive`, or `vamscli assets unarchive --unarchive-files`); the restored files start the catalog run and the tables return.

## Query lifecycle

-   **A query shows CANCELLED with "The query exceeded the maximum runtime."** The query ran longer than `query.maxQueryRuntimeSeconds` and was stopped by a status call or by the reaper (`dataCatalogQueryService` runs every five minutes with `{"operation": "reapQueries"}`). Narrow the query (a tighter `where`, a time range on a declared time column, or a smaller `limit`), or raise the cap in the add-on's configuration. A query nobody polls ends within the cap plus one reaper interval.
-   **A start answers 429 `DATA_CATALOG_CONCURRENCY_LIMIT`.** Every deployment or user slot is held. Wait `retryAfterSeconds` (5) and try again, or stop a query of your own that is no longer needed. A slot frees when its query ends; a lease expires `query.maxQueryRuntimeSeconds` plus 60 seconds after the start at the latest.
-   **A start answers 429 `DATA_CATALOG_BYTES_BUDGET_EXCEEDED`.** The queries you started in this clock hour scanned `query.maxBytesScannedPerUserPerHour` bytes. Retry after `retryAfterSeconds`, which is the time to the next hour, or ask an operator to raise the budget (0 turns it off).
-   **A start or a status call answers 503 `Service unavailable`.** The API could not read or write the query table, reach Athena or Glue, read the quarantine state or finish in time, and took nothing. Repeat the call. A status call that keeps answering 503 for a finished query points at the query table or Athena throttling; the query itself is not lost.
-   **A query shows FAILED with the code `DATA_CATALOG_BYTES_SCANNED_LIMIT_EXCEEDED`.** The workgroup cut the query off at `query.bytesScannedCutoffPerQuery` bytes scanned. Add a `where` that narrows the files read.
