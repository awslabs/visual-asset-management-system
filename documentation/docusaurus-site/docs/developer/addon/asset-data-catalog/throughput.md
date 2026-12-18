# Throughput and Capacity

This page describes how the Asset Data Catalog add-on schedules catalog runs when files arrive at a high rate (for example an IoT bucket that receives a file every few seconds), and how to read its backlog.

## Per-asset batching

An upload does not start a catalog run of its own. Each asset has at most one run in flight and one waiting:

-   The first upload of an asset records the asset's waiting whole-asset run (reason `coalesced`) and sends its launch with a delay of `launcher.batchingWindowSeconds` (60 s by default, 0 to 900). Every upload that lands before the run lists the asset joins it.
-   An upload that lands after the run has listed the asset (it is in flight) records the asset's one next run. The launcher starts the next run once the run in flight has ended; uploads that land meanwhile join it.
-   A whole-asset run extracts only new and changed files; files already catalogued under the current schema are reused.

So a stream of uploads to one asset makes about one run per batching window or per run duration, whichever is longer, instead of one run per file. Repairs of a single file (`catalogEdit`) and reprocess requests still launch on their own.

No file is lost in the races between these steps. A record delivered again joins the run it recorded. A sender that stops between recording a run and sending its launch leaves a record with no send time; the next upload of the asset (after 30 s) or the reconcile sweep sends the launch. A launch sent twice is dropped by the launcher once its run has started.

## Fair launch slots

At most `launcher.maxConcurrency` catalog runs (5 by default) hold a launch slot at once, and at most one of them per asset: the launcher reads the asset's catalog record before it launches, and a launch for an asset with a run active waits. A busy asset therefore cannot take the slots while other assets wait, and an ordinary asset gets the next free slot.

## Slot checks and back-off

The launcher reads the workflow's slot rows itself (one consistent `BatchGetItem` on the execution locks table) before it calls the execute-workflow function. With no slot free it waits without that call; with free slots it names them as the launch's candidates. A slot whose row is older than 900 s may belong to a lost run, so it is offered to the execute-workflow function, which can take it over.

Launches that wait retry on their own jittered timers, so when more assets wait than there are slots, the next free slot goes to whichever launch's timer comes up first, not to the one that has waited longest; every launch is still bounded by its 180 waits, and the sweep catalogues what a dead-lettered launch missed. While every held slot's run is older than 900 s, those slots are offered as candidates on each wait (a lost holder can only be told apart by the execute-workflow function), so each of those waits calls it again, as before this change. Single-file repair launches (`catalogEdit`) are not serialised by a marker: two of them for one asset can both pass the asset check in the seconds between an execute-workflow answer and the run's claim on the asset, and the second one then meets the asset's execution lock.

A launch that waits (no free slot, or its asset busy) or defers (a held lock) is sent back to the launch queue after 30, 60, then 120 s, each delay a random point between half of it and all of it. A launch waits at most 180 times (about 6 hours) and defers at most 10 times; past that it goes to the launcher dead-letter queue with the reason `slotWaitLimit` or `deferLimit`. A launch given up this way, or one dead-lettered after its third receive, releases the asset's waiting run and sets `coverageCheckDue` on the asset, so the reconcile sweep's next pass (`catalog.reconcileSweepIntervalHours`, daily by default) runs the coverage diff and launches what the lost run would have catalogued.

## Backlog alarms and catalog lag

The add-on adds three alarms beside its dead-letter queue alarms. Like them they have no action; attach your own.

| Alarm (name suffix)             | Metric                                                                                      | Fires when, for 15 minutes |
| ------------------------------- | ------------------------------------------------------------------------------------------- | -------------------------- |
| `assetDataCatalogLaunchBacklog` | Launch queue `ApproximateNumberOfMessagesDelayed` plus `ApproximateNumberOfMessagesVisible` | more than 500 launches     |
| `assetDataCatalogLaunchAge`     | Launch queue `ApproximateAgeOfOldestMessage`                                                | older than 900 s           |
| `assetDataCatalogLag`           | `VAMS/AssetDataCatalog` `CatalogLagSeconds` (dimension `FunctionName`: the commit function) | more than 3,600 s          |

A launch that waits is sent again as a new message, so its age restarts at each wait: the queue's oldest-message age stays low while launches wait, and the backlog alarm counts the delayed launches for that reason.

The catalog lag is the time from the first change a whole-asset run covers (its `pendingSince`) to its commit. The commit step writes it once per committed run as an embedded metric format line in its log, with the asset's hashed key (`assetKey`) as a property, not a dimension, so a per-asset lag costs no custom metric per asset. Read it per asset with CloudWatch Logs Insights on the commit function's log group:

```
filter ispresent(CatalogLagSeconds)
| stats max(CatalogLagSeconds), count(*) by assetKey
| sort max(CatalogLagSeconds) desc
```

## Capacity

Measured on a sandbox with the default `launcher.maxConcurrency` (5) before batching (load test of 2026-12-17; every function at 5,308 MB):

| Load                                   | Runs started per minute (5 slots) | Per launch slot |
| -------------------------------------- | --------------------------------- | --------------- |
| Single-file runs, one asset (P1, P2)   | 15 to 15.6                        | about 3         |
| Short whole-asset runs, 50 assets (P3) | 63 at peak                        | about 12        |

With batching each asset starts at most one run per batching window or per run, whichever is longer. One hot asset therefore needs at most one run a minute at the default 60 s window, and the five default slots serve about 15 such assets. That figure is derived, not measured: the 15 runs started per minute measured above, divided by one run per hot asset per minute at the default 60 s window (15 / 1 = 15). It holds at the single-file rate and is higher when the runs are short. Beyond that, assets wait their turn for a slot and their lag grows by about one run time for each further 5 hot assets; raise `launcher.maxConcurrency` or the batching window. These batching figures follow from the measured rates and are not measurements of batching itself; the measured numbers come from the throughput load test run later.

## Messages per uploaded file

Batching reduces the catalog runs, not the messages each synced file produces. Per file, the 2026-12-17 load test counted about 19 file-sync and 10 asset-sync queue messages. They come from core indexing, which this add-on subscribes to:

-   Bucket sync publishes each S3 event batch of a registered bucket to the file topic: the data file and every object a pipeline writes into the asset folder.
-   The file topic also relays each DynamoDB stream record of the file metadata and file attribute tables (one publish per insert or modify).
-   The asset topic relays each stream record of the asset, file metadata and asset link tables (every asset row update, every file metadata write).

The add-on's own writes under the asset's `catalog/` folder were about 10 percent of the file-sync messages. They still reach the file-sync queue, and the file subscriber skips the object creations of the catalog's extract, commit and prune functions before it reads anything (see [Resources](resources.md#amazon-sqs-queues)); the Fargate extractor's writes, removals and the inferred `catalog/schema.json` are routed as before. The rest of the per-file messages above are core indexing traffic: reducing them is core work, outside this add-on.
