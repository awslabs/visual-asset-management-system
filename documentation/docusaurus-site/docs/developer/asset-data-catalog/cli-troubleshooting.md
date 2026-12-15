---
sidebar_label: CLI Troubleshooting
title: Asset Data Catalog CLI Troubleshooting
---

# Asset Data Catalog CLI Troubleshooting

:::note In development

This page is a stub for the Asset Data Catalog add-on, which is in development and ships with that add-on. Nothing it names (configuration keys, routes, commands, tools) is available in this release.

:::

This page lists the refusals of `vamscli data-catalog` and how to recover from each.

## Command refusals

-   **"Asset is not set for Data Catalog" (`DATA_CATALOG_NOT_ENABLED_FOR_ASSET`).** The asset does not have the Data Catalog capability. Add it to the asset, then run `vamscli data-catalog status` until the status is `ready`.
-   **The command prints the add-on is not enabled for this deployment.** The profile's feature switches do not include `ASSET_DATA_CATALOG_ADDON`. If an administrator enabled the add-on after you logged in, run `vamscli auth login` again.
-   **`DATA_CATALOG_CONCURRENCY_LIMIT` (429).** No query slot is free. The error carries `retryAfterSeconds`. Wait that long and start the query again. The CLI sends the request once and does not retry it.
-   **`DATA_CATALOG_BYTES_BUDGET_EXCEEDED` (429).** Your queries scanned the hourly budget. `retryAfterSeconds` is the time to the next clock hour.
-   **`query status` exits 1 with "The query exceeded the maximum runtime."** The query was cancelled at the runtime cap. Narrow it with a tighter `--where` or a smaller `--limit`.
-   **`query status` exits 1 with `DATA_CATALOG_BYTES_SCANNED_LIMIT_EXCEEDED`.** The query was cut off at the bytes-scanned limit. Add a `--where` that narrows the files read.
-   **`query start --wait` exits 1 and says the query is still running.** The `--timeout` passed. The query keeps running; follow it with `vamscli data-catalog query status QUERY_ID`.

## Failure reasons shown by `status`

`vamscli data-catalog status` shows one of these codes as `failureReason` when the catalog run for the asset failed.

| Code                                   | Meaning                                                                                       |
| -------------------------------------- | --------------------------------------------------------------------------------------------- |
| `AssetNotSetForDataCatalog`            | The asset is not set for Data Catalog.                                                        |
| `DataCatalogFolderConflict`            | The asset has a `catalog/` folder without a valid `catalog/schema.json`.                      |
| `DataCatalogSchemaIncompatible`        | The tables in `catalog/schema.json` do not fit the files or the tables already registered.    |
| `DataCatalogBucketKeyNotConfigured`    | The asset's bucket uses KMS encryption and its registration has no key.                       |
| `DataCatalogAssetLocationNotSupported` | The asset's location is a single file, or the asset has no stored location.                   |
| `DataCatalogCommitConflict`            | Another catalog run held the asset's lease until the retries ran out. Reprocess the asset.    |
| `DataCatalogCommitFailed`              | Registering the tables failed. The previous registration was restored. Reprocess the asset.   |
| `DataCatalogAssetBucketCrossRegion`    | The asset's bucket is in another AWS Region than the deployment.                              |
| `DataCatalogAssetBucketNotVersioned`   | The asset's bucket does not have S3 versioning enabled.                                       |
| `DataCatalogTemplateValueInvalid`      | A value of the catalog run's launch context is not valid.                                     |
| `DataCatalogTableRegistrationFailed`   | A table could not be registered in the Glue database.                                         |
| `DataCatalogGlueCatalogAccessDenied`   | The catalog could not read or write the Glue database.                                        |
| `DataCatalogAssetLocationShared`       | Another asset is stored at this asset's location, which Data Catalog does not support.        |

## Alarms and queue recovery

The add-on creates five alarms with no action (see [Resources](resources.md#amazon-cloudwatch-alarms)). To be notified, attach an Amazon SNS topic of your own as an alarm action.

-   **Launcher dead-letter queue.** Run `assetDataCatalogReconcileSweep` with `{"operation": "enqueue"}`, then purge the dead-letter queue.
-   **File or asset dead-letter queue.** Inspect the function's CloudWatch Logs, fix the cause, then redrive the dead-letter queue.
-   **Query reaper.** `dataCatalogQueryService` runs every five minutes with `{"operation": "reapQueries"}`.
-   **Recursive-loop detection.** The catalog launcher and the reconcile sweep, and only those, run with detection off in the `aws` and `aws-eusc` partitions: the launcher sends a waiting or deferred launch back to its own queue, and the sweep continues a long pass by invoking itself, with a cap on its own invocations. The file and asset subscribers and the prune function keep detection on. What ends a chain is the catalog workflow stamp (guard LG2): a version written by the catalog's own run carries `vams-changesource: workflowExecution` and the catalog workflow's id, and the file subscriber ignores it (the `catalogSelfWrite` count in its `dataCatalogMetrics` line), so a chain ends within three to four hops, under the detection limit. No producer may write that stamp on a file that is not the catalog's own output, because the subscriber would never catalog it. The `RecursiveInvocationsDropped` metric of `assetDataCatalogAssetSync` (alarm `assetDataCatalogAssetSyncRecursionDropped`) staying at zero is the check.

## Enabling an asset

-   **The status is `failed` with `DataCatalogFolderConflict`.** The asset's `catalog/` folder holds something the catalog does not own (a file other than `schema.json` and `tables/`, a folder other than `tables/`, a `schema.json` that is not valid, or table files with no `schema.json`). Move or delete those objects, or fix the `schema.json`. The status clears the next time the reconciler runs for the asset: remove the capability and add it again.
-   **The status is `failed` with `DataCatalogAssetLocationNotSupported`.** The asset's location is a single file, or the asset has no stored location. The catalog needs a folder location.
-   **The status stays `building` and no run starts.** The asset is on a disconnected bucket. Reconnect the bucket. The reconcile sweep reports the asset as skipped (`bucketNotConnected`) and looks at it again on its next pass (`catalog.reconcileSweepIntervalHours`), when it sends the asset's reconcile body; to enable it at once, invoke the sweep with `{"operation": "enqueue"}` or send the asset's reconcile body as described in the next item.
-   **The status is `building` after the add-on was switched off and on.** The asset's last commit is older than the current Glue database, so its tables are gone. The status stays `building` until the asset's tables are registered in the new database (the record then carries `tablesRegisteredAt`, which A1 reads beside the last commit time). Nothing needs to be done: the reconcile sweep finds every such asset on its next pass (`catalog.reconcileSweepIntervalHours`, daily by default) and sends it a reconcile body, and asset sync registers the tables again from the kept records, runs the coverage diff and marks the asset `enabled` with no run when nothing changed. To see it at once, invoke the sweep (`{"operation": "enqueue"}`, optionally with a `databaseId`), reprocess the asset (`POST /addon/data-catalog/database/{databaseId}/assets/{assetId}/reprocess`), or send the asset's reconcile body to the asset sync queue: `aws sqs send-message --queue-url <ASSET_DATA_CATALOG_ASSET_SYNC_QUEUE_URL of the function assetDataCatalogAssetSync> --message-body '{"eventSource":"vams:reconcile","reconcileType":"asset","databaseId":"<databaseId>","assetId":"<assetId>"}'`. The queue is read only once the subscriber mappings are enabled. A status that cannot read the Glue database is `building` as well, never `ready`.
-   **An asset unarchived without its files shows `ready` but queries answer `Unknown table`.** The asset's files are still archived, so there is nothing to catalogue. Restore the files (`vamscli file unarchive`, or `vamscli assets unarchive --unarchive-files`); the restored files start the catalog run and the tables return. A query that names a table that is not registered answers 400 `Unknown table` for any asset, so an asset with no tables is not a special case; the status says `ready` because nothing is being built.

## Query lifecycle

-   **A query shows CANCELLED with "The query exceeded the maximum runtime."** The query ran longer than `query.maxQueryRuntimeSeconds` and was stopped by a status call or by the reaper (`dataCatalogQueryService` runs every five minutes with `{"operation": "reapQueries"}`). Narrow the query (a tighter `where`, a time range on a declared time column, or a smaller `limit`), or raise the cap in the add-on's configuration. A query nobody polls ends within the cap plus one reaper interval.
-   **A start answers 429 `DATA_CATALOG_CONCURRENCY_LIMIT`.** Every deployment or user slot is held. Wait `retryAfterSeconds` (5) and try again, or stop a query of your own that is no longer needed. A slot frees when its query ends; a lease expires `query.maxQueryRuntimeSeconds` plus 60 seconds after the start at the latest.
-   **A start answers 429 `DATA_CATALOG_BYTES_BUDGET_EXCEEDED`.** The queries you started in this clock hour scanned `query.maxBytesScannedPerUserPerHour` bytes. Retry after `retryAfterSeconds`, which is the time to the next hour, or ask an operator to raise the budget (0 turns it off).
-   **A start or a status call answers 503 `Service unavailable`.** The API could not read or write the query table, reach Athena or Glue, read the quarantine state or finish in time, and took nothing. Repeat the call. A status call that keeps answering 503 for a finished query points at the query table or Athena throttling; the query itself is not lost.
-   **A query shows FAILED with the code `DATA_CATALOG_BYTES_SCANNED_LIMIT_EXCEEDED`.** The workgroup cut the query off at `query.bytesScannedCutoffPerQuery` bytes scanned. Add a `where` that narrows the files read.
