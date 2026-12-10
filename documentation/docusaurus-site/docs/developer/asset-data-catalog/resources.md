---
sidebar_label: Resources
---

# Asset Data Catalog Add-on Resources

:::note In development

This page is a stub for the Asset Data Catalog add-on, which is in development and ships with that add-on. Nothing it names (configuration keys, routes, commands, tools) is available in this release.

:::

The add-on uses two tables, `DatasetCatalogStateStorageTable` and `DatasetQueryStorageTable`, which the core storage stack creates in every deployment, whether or not the add-on is enabled, so the state survives a disable. Each is retained on delete and auto-named, so a redeploy never collides with a retained copy. Neither has a stream. Both carry a time-to-live on `expiresAt`. Only the add-on's Lambda functions are granted them. The add-on also adds one AWS Glue database per VAMS database (`vams_data_catalog_{h}`), and the audit actions `assetDataCatalogFileSync`, `assetDataCatalogAssetSync`, `assetDataCatalogSweep` and `assetDataCatalogLaunch`. The add-on stack's deploy-time AWS SDK calls run as that stack's one custom resource role, `VamsAwsCustomResourceRole`.

Catalog roles reach the asset buckets through one of three access modes. `queryRead` reads the current objects (the query role). `subscriberRead` reads and lists object versions (the file and asset subscribers and the reconcile sweep). `catalogWrite` reads, lists versions, checks a bucket's versioning and default encryption, and writes and deletes versions only under each asset's `catalog/` folder (the catalog pipeline, the extractor job and the prune function). Each mode names the eligible buckets in full and takes an optional reason for the IAM wildcard suppression that replaces the mode's default.
