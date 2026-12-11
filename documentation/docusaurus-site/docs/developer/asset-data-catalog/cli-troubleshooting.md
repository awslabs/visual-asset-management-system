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
-   **Recursive-loop detection.** The catalog launcher and the reconcile sweep, and only those, run with detection off in the `aws` and `aws-eusc` partitions: the launcher sends a waiting or deferred launch back to its own queue, and the sweep continues a long pass by invoking itself, with a cap on its own invocations. The file and asset subscribers keep detection on, because a catalog write that reaches them again carries the catalog stamp and is dropped, so a chain ends within three to four hops. The `RecursiveInvocationsDropped` metric of `assetDataCatalogAssetSync` staying at zero is the check.
