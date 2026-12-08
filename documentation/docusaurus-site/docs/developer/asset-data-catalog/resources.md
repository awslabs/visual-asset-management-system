---
sidebar_label: Resources
---

# Asset Data Catalog Add-on Resources

The add-on adds two tables to the storage stack, `DatasetCatalogStateStorageTable` and `DatasetQueryStorageTable`, one AWS Glue database per VAMS database (`vams_data_catalog_{h}`), and the audit actions `assetDataCatalogFileSync`, `assetDataCatalogAssetSync`, `assetDataCatalogSweep` and `assetDataCatalogLaunch`. The add-on stack's deploy-time AWS SDK calls run as that stack's one custom resource role, `VamsAwsCustomResourceRole`.
