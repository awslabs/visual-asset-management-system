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

A launch that waits (no free slot, or its asset busy) or defers (a held lock) is sent back to the launch queue after 30, 60, then 120 s, each delay a random point between half of it and all of it. A launch waits at most 180 times (about 6 hours) and defers at most 10 times; past that it goes to the launcher dead-letter queue with the reason `slotWaitLimit` or `deferLimit`. A launch given up this way, or one dead-lettered after its third receive, releases the asset's waiting run and sets `coverageCheckDue` on the asset, so the reconcile sweep's next pass (`catalog.reconcileSweepIntervalHours`, daily by default) runs the coverage diff and launches what the lost run would have catalogued.
