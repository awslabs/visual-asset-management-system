---
sidebar_label: Uninstall
---

# Uninstall the Asset Data Catalog Add-on

Disabling the add-on leaves its data behind. The Amazon Athena query-results bucket is retained and auto-named, so each time the add-on is disabled one such bucket is left to delete, and enabling the add-on again creates another.

The add-on's two tables, `AssetDataCatalogStateStorageTable` and `AssetDataCatalogQueryStorageTable`, are created by the core storage stack in every deployment (an idle on-demand table costs nothing), and are retained and auto-named, so disabling the add-on or deleting a stack never deletes them. Back up and delete them even when the add-on was never enabled. Back up and delete them with the other DynamoDB tables in [Uninstall VAMS](../../../deployment/uninstall.md), Step 3.

## Pre-uninstall steps

Turning the add-on off deletes the Glue database, the `file_index` table, every registered partition and every per-asset table the catalog pipeline registered (they live in that database). The `.vams-catalog/` objects stay in the asset buckets, and enabling the add-on again starts with an empty file index. The asset's state records stay. An asset whose record names the deleted database has the status `building` (not `ready`: its last commit is older than the new database) after the add-on is switched on again, and queries answer `Unknown table` until the asset sync function registers the asset's tables in the new database from the kept records. The reconcile sweep finds every such asset on its next pass (daily by default) and sends it the reconcile body that makes asset sync do this, so no operator step is needed; asset sync then checks the asset with the coverage diff and starts a run only for files that changed. To see the result at once, invoke the sweep (`{"operation": "enqueue"}`) or reprocess the asset. The retained results bucket keeps its bucket policy (the TLS-only deny), so it still refuses non-TLS requests until you delete it.

Each earlier disable of the add-on left one retained query results bucket. Find them by the `aws:cloudformation:logical-id` tag, which starts with `AssetDataCatalogQueryResultsBucket`, and delete the ones the current stack does not own. The bucket the current stack owns goes with the other retained buckets in [Uninstall VAMS](../../../deployment/uninstall.md), Step 2.

## Clean up after teardown

-   **Results bucket.** Delete it with the other retained buckets in core Step 2.
-   **Log groups.** The add-on's two named log groups and the log group of each of its six Lambda functions are created by the stack or by Lambda. Core Step 4 selects log groups from the AWS CloudFormation record of the deleted stack and its nested stacks, never by name prefix.
-   **Alarms.** The eight alarms are named `{name}-{baseStackName}-assetDataCatalog...` (see [Resources](resources.md#amazon-cloudwatch-alarms)) and are deleted with the stack. A copy left by a failed deletion blocks re-creation on the next deploy; delete it with `aws cloudwatch delete-alarms`.
-   **Catalog pipeline.** The state machine, its functions and, with the Fargate extractor, the Batch compute environment, queue and job definition are deleted with the stack. The pipeline, workflow and template records are archived, not deleted, and are restored when the add-on is enabled again. The container image stays in the deployment's CDK asset repository with the other images.
-   **ROS 2 jobs.** The launcher function is deleted with the stack (an active job's AWS Batch job ends with its compute environment). The job rows in the catalog-state table expire 30 days after each job ended; rows of jobs that never ended stay with the table's other records. Job requests and results under the auxiliary bucket's `pipelines/system-asset-data-catalog/ros2/` go with the auxiliary bucket. Job outputs under each asset's `.vams-catalog/ros2/` folder, and promoted files, stay in the asset buckets.
-   **Parameter.** The Systems Manager parameter is deleted with the stack. Core Step 6 removes it if a deletion fails partway.
-   **Glue database and workgroup.** Both are deleted with the stack. A failed deletion can leave them behind, and the next deploy then fails because their names are fixed. Check for them, and delete any that remain:

```bash
aws glue get-databases --query "DatabaseList[?starts_with(Name, 'vams_data_catalog_')].Name"
aws athena list-work-groups --query "WorkGroups[?starts_with(Name, 'vams-data-catalog-')].Name"
```

Delete each orphan with `aws glue delete-database --name <name>` and `aws athena delete-work-group --work-group <name> --recursive-delete-option`.

## Verification

A copy of the Glue database, the workgroup, either named log group, any of the eight alarms or the Systems Manager parameter left by a failed deletion blocks re-creation on the next deploy. Run the two commands above and delete what they list before you enable the add-on again.

## Cost impact after uninstall

Retained results bucket contents expire after `query.resultsRetentionDays` days while the bucket exists, and an empty bucket costs nothing. The `.vams-catalog/` objects of catalogued assets stay in the asset buckets and keep their storage cost until the assets are deleted or the objects are removed.
