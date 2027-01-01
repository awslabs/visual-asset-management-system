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

A launch that waits (no free slot, or its asset busy) or defers (a held lock) is sent back to the launch queue after 30, 60, then 120 s, each delay a random point between half of it and all of it. A launch waits at most 180 times (about 6 hours) and defers at most 10 times; past that it goes to the launcher dead-letter queue with the reason `slotWaitLimit` or `deferLimit`. A launch given up this way, or one dead-lettered after its fifth receive, releases the asset's waiting run and sets `coverageCheckDue` on the asset, so the reconcile sweep's next pass (`catalog.reconcileSweepIntervalHours`, daily by default) runs the coverage diff and launches what the lost run would have catalogued.

## Launch limits

Three limits shape how fast catalog runs start, from the tightest to the loosest at the shipped settings:

1.  **Launch slots.** At most `launcher.maxConcurrency` runs (5 by default) hold a slot at once, so at most 5 catalog runs are in flight.
2.  **The workflow execution queue.** A catalog run is a system run, so it counts against the queue's `system` lane (25 in flight by default, shared with the preview and metadata pipelines). With 5 slots the catalog leaves 20 of them to the others. A run over the cap waits in the queue and starts when a slot frees.
3.  **Launch rate.** `launcher.launchRate` limits how many runs the launcher starts per minute: 6 per asset and 60 for the workflow by default (0 is unlimited). At 5 slots it does not bind. It is the limit for a deployment that raises `launcher.maxConcurrency`: 60 runs a minute is about 600 extraction functions in flight at a minute per run, inside Lambda's default account concurrency of 1,000.

The launcher takes the rate after the asset check and the slot read, just before it calls the execute-workflow function, so a launch that waits for an asset or a slot spends none of the minute's count. A launch over a rate limit waits like one with no free slot: it is sent back to the launch queue after 30, 60, then 120 s with jitter and counts toward the same 180 waits, so it is deferred and never dropped. A rate counter that cannot be read lets the launch through. The value is stored on the catalog workflow as `systemConfig.launchRate` and set again on every deploy; the system workflow itself is read-only through the API, so you change it in the configuration.

ROS 2 jobs are not catalog runs. They go straight to AWS Batch and are limited by 4 active jobs per asset, the per-job caps, and the Batch compute environment's maximum vCPUs.

To check the limits under load, run `r16_catalog_launch_load.py` (burst of uploads across assets and to one asset), then read the launch queue depth, the `waited` results of the launcher's audit log and the dead-letter queue, which stays empty.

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

### Measured on a test deployment, 2026-12-18

Three load phases wrote small CSV files (1 to 20 KB) into bucket-synced assets of a catalogued database on one deployment (upgraded from the previous release, default `launcher.maxConcurrency` of 5, batching window 60 s, every function at 5,308 MB). The same three phases had run on 2026-12-17 before batching, so the table compares like with like. "Before" is the 2026-12-17 run, "after" is 2026-12-18.

| Phase                                    | Files | Catalogued (before, after)     | Lag per file p50 / p90 / max, before | Lag per file p50 / p90 / max, after | Runs per file, before, after | Commit errors, before, after | Cost per file, before, after (USD) |
| ---------------------------------------- | ----- | ------------------------------ | ------------------------------------ | ----------------------------------- | ---------------------------- | ---------------------------- | ---------------------------------- |
| 1 asset, 1 file every 4 s, 20 min        | 298   | 301 of 301, 298 of 298         | 13 / 34 / 243 s                      | 42 / 71 / 81 s                      | 0.96, 0.07                   | 51 of 338, 0 of 20           | 0.0122, 0.00027                    |
| 1 asset, 2 files per second, 5 min       | 602   | 601 of 601, 602 of 602         | 70 / 220 / 7,375 s                   | 62 / 91 / 102 s                     | 0.29, 0.01                   | 64 of 187, 0 of 6            | 0.0110, 0.0001                     |
| 50 assets, 1 file every 10 s each, 220 s | 1,096 | 1,086 of 1,098, 1,096 of 1,096 | 198 / 1,376 / 5,116 s                | 58 / 163 / 382 s                    | 2.9, 0.13                    | 13 errors of 3,138, 0 of 142 | 0.0236, 0.00042                    |

The commit errors column counts different things before and after. Before: in the 4 s and 2-per-second streams, retried commits that lost the commit lease to a concurrent run; in the 50-asset stream, errors of the commit function (13 in 3,138 invocations), where the share caused by the lease was not separated out. After: commit invocations that found the lease held (`CommitLeaseHeld`), 0 in every phase.

The cost per file is everything the deployment spent in the measurement window (the catalog's Lambda functions and state machines, DynamoDB, and the share of core functions that the same files triggered), divided by the files written. Before 2026-12-18 it included a metadata-generation run per file; the after figures include none because the catalogued assets are excluded from those triggers (see [workflow trigger dispatch](../../../architecture/workflow-trigger-dispatch.md)).

More from the 2026-12-18 run:

-   **Lag is set by the batching window.** A file waits for the 60 s window, so p50 sits at about one window (42 to 62 s) where the single-file runs before batching were faster at p50 (13 s in the 4 s stream) and far slower in the tail. `CatalogLagSeconds` averaged 63 s (4 s stream, 20 commits), 63 s (2-per-second stream, 6 commits) and 89 s with a maximum of 370 s (50-asset stream, 142 commits). The `assetDataCatalogLag` alarm threshold is 3,600 s; no phase came within 10 percent of it.
-   **Fairness across assets.** Per asset, the median lag ran from 36 s to 275 s (median of assets 54 s) and the worst file per asset from 72 s to 382 s (median 129 s). 45 of 50 assets had a worst file under 240 s. An ordinary upload to another asset during the phase was ready in 60.5 s, against 3,267 s before.
-   **Launch slots.** The launcher waited 158 times in all: 13 answered by the core execute function (a slot lost between the launcher's check and the call) and 145 decided in the launcher without that call. Of the 5 slots at most 4 ran at once, and the launch queue held at most 45 delayed or visible messages. The launcher handled 300 messages for 1,096 files (0.27 per file), against 24,981 before. No launch was dead-lettered and the reconcile sweep had nothing to re-send.
-   **Commit leases.** 0 collisions on 20, 6 and 142 commit invocations.
-   **Queues.** In the 4 s stream the file-sync queue received 310 messages for 298 files (1.0 per file, about 19 before) and the asset-sync queue 24 (about 10 per file before). The cause of the fall was not isolated.
-   **Errors.** 0 Lambda throttles, 0 DynamoDB throttles or errors, no message in any dead-letter queue from these runs, and every state machine run succeeded.

Not measured: AWS Glue requests, Amazon CloudWatch Logs ingestion, AWS Fargate extraction and AWS KMS requests, so they are outside the cost per file above. The phases ran on small files; a file that needs Fargate extraction takes longer and uses the extractor, so measure it with your own files.

### Sizing rule

Each hot asset makes at most one run per batching window or per run, whichever is longer, so a stream to one asset costs about one run a minute at the default 60 s window whatever the file rate (the 2-per-second stream: 602 files in 6 runs). The load that fills the slots is the number of hot assets, not the number of files:

1.  Count the assets that receive files continuously. Each needs one run a minute at the default window.
2.  Compare that with the runs per minute your slots sustain. Short whole-asset runs reached 63 starts a minute on 5 slots before batching (50-asset stream, 2026-12-17), and 50 hot assets at 1 file every 10 s stayed within 4 of 5 slots in the 2026-12-18 run.
3.  Expect a file's lag to be about one batching window plus the wait for a slot. This is a derived rule, not a measured one: the wait for a slot is about (hot assets / slots, rounded up, minus 1) x run time, so with more hot assets than slots it grows by about one run time for each further group of assets equal to the slot count. The only run measured against it lasted 220 s with 50 hot assets, so treat it as a planning estimate and check it against `CatalogLagSeconds`. If the p90 of `CatalogLagSeconds` rises past three windows, raise `launcher.maxConcurrency` first, then the batching window to make fewer, larger runs.
4.  Watch `assetDataCatalogLaunchBacklog` and `assetDataCatalogLag` (above). Beyond the tested 50 hot assets there is no measurement.

The earlier figure of about 15 hot assets for 5 slots was derived from 15 single-file runs a minute (before batching) and one run per hot asset per minute. The 2026-12-18 run, with 50 hot assets on 5 slots and a worst lag of 382 s, shows that it was a lower bound for short runs; treat it as derived, not as the limit.

### Receive limits where reserved concurrency is the cap

With `app.govCloud.enabled` (the GovCloud and EU Sovereign templates) the launcher and asset-sync event source mappings carry no maximum concurrency, and the same number is the function's reserved concurrency. SQS can then deliver a message to a function that is throttled, and each such delivery counts as a receive. So the launcher queue and the asset-sync queue move a message to their dead-letter queue after five receives (AWS guidance for SQS with reserved concurrency is at least five), in every partition so that one number holds. The file-sync queue has no cap and keeps three. The launcher's reprocess marker window grows with the launcher's receive count, from 3,780 to 5,700 seconds (960 s visibility x 5 + 900 s). The reconcile sweep re-sends a pending run after 1,200 seconds and attempts a reconcile three times, and the backlog and lag alarms read queue depth, message age and catalog lag, so none of them depends on the receive count.

## Messages per uploaded file

Batching reduces the catalog runs, not the messages each synced file produces. Per file, the 2026-12-17 load test counted about 19 file-sync and 10 asset-sync queue messages. They come from core indexing, which this add-on subscribes to:

-   Bucket sync publishes each S3 event batch of a registered bucket to the file topic: the data file and every object a pipeline writes into the asset folder.
-   The file topic also relays each DynamoDB stream record of the file metadata and file attribute tables (one publish per insert or modify).
-   The asset topic relays each stream record of the asset, file metadata and asset link tables (every asset row update, every file metadata write).

The add-on's own writes under the asset's `.vams-catalog/` folder were about 10 percent of the file-sync messages. They still reach the file-sync queue, and the file subscriber skips the object creations of the catalog's extract, commit and prune functions before it reads anything (see [Resources](resources.md#amazon-sqs-queues)); the Fargate extractor's writes, removals and the inferred `.vams-catalog/schema.json` are routed as before. The rest of the per-file messages above are core indexing traffic: reducing them is core work, outside this add-on.
