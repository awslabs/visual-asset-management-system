---
sidebar_label: Uninstall
---

# Uninstall the Asset Data Catalog Add-on

Disabling the add-on leaves its data behind. The Amazon Athena query-results bucket is retained and auto-named, so each time the add-on is disabled one such bucket is left to delete, and enabling the add-on again creates another.

The add-on's two tables, `AssetDataCatalogStateStorageTable` and `AssetDataCatalogQueryStorageTable`, belong to the add-on stack and are retained and auto-named, so disabling the add-on or deleting its stack never deletes them. Each disable leaves the two tables orphaned: a later enable creates new, empty ones and never reads the old records. A deployment that never enabled the add-on holds neither. Back up and delete them with the other DynamoDB tables in [Uninstall VAMS](../../../deployment/uninstall.md), Step 3.

## Pre-uninstall steps

Turning the add-on off deletes the Glue database, the `file_index` table, every registered partition and every per-asset table the catalog pipeline registered (they live in that database). The `catalog/` objects stay in the asset buckets, and enabling the add-on again starts with an empty file index. Turning the add-on off removes its two DynamoDB tables, `AssetDataCatalogStateStorageTable` and `AssetDataCatalogQueryStorageTable`, from the stack. Their removal policy is `RETAIN`, so the tables and their records stay in the account, but nothing reads them again: turning the add-on on creates two new, empty tables. The catalog state is not carried over, and no message says so. After the switch-on, the reconcile sweep's first pass (`catalog.reconcileSweepIntervalHours`, daily by default) finds every asset that carries the capability and has no catalog record, and sends it a reconcile body. Asset sync enables it as a new asset and starts one whole-asset run, which rebuilds its tables from the asset's files. Until that run commits, the status is `building` and a query answers `Unknown table`. The `catalog/` objects of earlier runs stay in the asset buckets; the new records do not list them, so the add-on does not delete them. The retained results bucket keeps its bucket policy (the TLS-only deny), so it still refuses non-TLS requests until you delete it.

Each earlier disable of the add-on left one retained query results bucket. Find them by the `aws:cloudformation:logical-id` tag, which starts with `AssetDataCatalogQueryResultsBucket`, and delete the ones the current stack does not own. The bucket the current stack owns goes with the other retained buckets in [Uninstall VAMS](../../../deployment/uninstall.md), Step 2.

## Clean up after teardown

-   **Results bucket.** Delete it with the other retained buckets in core Step 2.
-   **Log groups.** The add-on's two named log groups and the log group of each of its six Lambda functions are created by the stack or by Lambda. Core Step 4 selects log groups from the AWS CloudFormation record of the deleted stack and its nested stacks, never by name prefix.
-   **Alarms.** The five alarms are named `{name}-{baseStackName}-assetDataCatalog...` (see [Resources](resources.md#amazon-cloudwatch-alarms)) and are deleted with the stack. A copy left by a failed deletion blocks re-creation on the next deploy; delete it with `aws cloudwatch delete-alarms`.
-   **Catalog pipeline.** The state machine, its functions and, with the Fargate extractor, the Batch compute environment, queue and job definition are deleted with the stack. The pipeline, workflow and template records are archived, not deleted, and are restored when the add-on is enabled again. The container image stays in the deployment's CDK asset repository with the other images.
-   **Parameter.** The Systems Manager parameter is deleted with the stack. Core Step 6 removes it if a deletion fails partway.
-   **Glue database and workgroup.** Both are deleted with the stack. A failed deletion can leave them behind, and the next deploy then fails because their names are fixed. Check for them, and delete any that remain:

```bash
aws glue get-databases --query "DatabaseList[?starts_with(Name, 'vams_data_catalog_')].Name"
aws athena list-work-groups --query "WorkGroups[?starts_with(Name, 'vams-data-catalog-')].Name"
```

Delete each orphan with `aws glue delete-database --name <name>` and `aws athena delete-work-group --work-group <name> --recursive-delete-option`.

## Verification

A copy of the Glue database, the workgroup, either named log group, any of the five alarms or the Systems Manager parameter left by a failed deletion blocks re-creation on the next deploy. Run the two commands above and delete what they list before you enable the add-on again.

## Cost impact after uninstall

Retained results bucket contents expire after `query.resultsRetentionDays` days while the bucket exists, and an empty bucket costs nothing. The `catalog/` objects of catalogued assets stay in the asset buckets and keep their storage cost until the assets are deleted or the objects are removed.
