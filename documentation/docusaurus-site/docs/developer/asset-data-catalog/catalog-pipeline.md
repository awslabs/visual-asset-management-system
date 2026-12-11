---
sidebar_label: Catalog Pipeline
---

# Asset Data Catalog Catalog Pipeline

:::note In development

This page is a stub for the Asset Data Catalog add-on, which is in development and ships with that add-on. Nothing it names (configuration keys, routes, commands, tools) is available in this release.

:::

The catalog runs as the system pipeline and workflow `system-asset-data-catalog`.

The SYSTEM GenAI metadata pipeline and its asset summary skip the catalog's own files: their input filters exclude `/catalog/schema.json` and `/catalog/tables/*` at the asset root (in any letter case), whether or not the asset is catalogued, and the asset summary's file expansion honors the same list.

Catalog runs are system runs under the trigger value `System-AssetDataCatalog`, and their execution groups are `ana-` followed by 16 hexadecimal characters. A launch that finds every concurrency slot in use waits in the launch queue and is tried again later. A launch for an asset whose bucket registration is disconnected is dropped as rejected, and the reconcile sweep catalogs the asset after an administrator reconnects the bucket. An execute answered 403 or 404 (a catalog workflow that is missing, or that the system user may not run) is retried like any other retryable answer until the message reaches the launcher's dead-letter queue. An alarm on that queue is planned.
