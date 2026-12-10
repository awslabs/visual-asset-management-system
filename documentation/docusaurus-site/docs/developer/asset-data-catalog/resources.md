---
sidebar_label: Resources
---

# Asset Data Catalog Add-on Resources

:::note In development

This page is a stub for the Asset Data Catalog add-on, which is in development and ships with that add-on. Nothing it names (configuration keys, routes, commands, tools) is available in this release.

:::

This page lists what the add-on deploys when `app.addons.useAssetDataCatalog.enabled` is `true`, the default in the commercial templates. The add-on stack adds a Glue database, an Athena workgroup and a query results bucket. The functions, queues, schedules, routes and alarms arrive with later parts of the add-on, so the stack does no work yet.

## Resources the add-on deploys

| Resource                                         | Removal on teardown    | Custom name (redeploy collision)                   | Details                                                           |
| ------------------------------------------------ | ---------------------- | -------------------------------------------------- | ----------------------------------------------------------------- |
| **AWS Glue database** and the `file_index` table | Deleted with the stack | Yes, `vams_data_catalog_{h}`                       | [AWS Glue Data Catalog](#aws-glue-data-catalog)                   |
| **Amazon Athena workgroup**                      | Deleted with the stack | Yes, `vams-data-catalog-{h}`                       | [Amazon Athena](#amazon-athena)                                   |
| **Amazon S3 bucket** for query results           | Retained               | No (auto-named)                                    | [Amazon S3 bucket](#amazon-s3-bucket)                             |
| **AWS IAM role** `VamsAwsCustomResourceRole`     | Deleted with the stack | No (auto-named)                                    | [AWS IAM roles](#aws-iam-roles)                                   |
| **AWS Systems Manager parameter** (1)            | Deleted with the stack | Yes, under the deployment's `resourceNames` prefix | [AWS Systems Manager parameters](#aws-systems-manager-parameters) |
| **Amazon CloudWatch log groups** (1 or 2)        | Deleted with the stack | Yes, vended log group names                        | [Amazon CloudWatch log groups](#amazon-cloudwatch-log-groups)     |

`{h}` is a 12-character hash of the core stack name and the account. It does not change for a deployment, so a re-enabled add-on reuses the same names.

### AWS Glue Data Catalog

The stack creates one Glue database, `vams_data_catalog_{h}`, and in it one table, `file_index`. The table is an external Parquet table with the partition keys `db_key` and `asset_key` and partition filtering on. It has no location of its own: each catalogued asset gets one partition, registered when the asset is catalogued. A partition index named `db_asset_idx` over the two keys is created with `glue:CreatePartitionIndex` at deploy time, because the Glue table resource has no property for it. The call ignores an index that already exists and is not undone on delete, because the index goes with the table. Deleting the stack, which includes turning the add-on off, deletes the database, the `file_index` table and every registered partition, so enabling the add-on again starts with an empty file index; the `catalog/` objects in the asset buckets stay and are indexed again by a later reindex. The partition index is created once: it is not rebuilt if the list of partition keys changes in a later release, which would need a new index name. The Data Catalog holds metadata only; the data stays in the asset buckets. Glue Data Catalog metadata encryption is an account-level setting that the operator owns.

### Amazon Athena

The workgroup `vams-data-catalog-{h}` uses Athena engine version 3 and enforces its own configuration, so a query cannot override the results location, the encryption or the scan limit. It writes results to `s3://<results bucket>/athena/`, with the account as the expected bucket owner. Results are encrypted with the deployment's customer managed key when `app.useKmsCmkEncryption.enabled` is `true` (`SSE_KMS`), otherwise with `SSE_S3`. Each query is limited to `query.bytesScannedCutoffPerQuery` bytes scanned (10 GB by default), and the workgroup publishes its CloudWatch metrics. Deleting the stack deletes the workgroup together with its saved queries and history.

### Amazon S3 bucket

The query results bucket is auto-named, encrypted (the customer managed key when it is on, otherwise S3 managed keys), private, and accepts TLS requests only. Results expire after `query.resultsRetentionDays` days (7 by default), and incomplete multipart uploads after 1 day. Server access logs go to the deployment's access logs bucket under the prefix `asset-data-catalog-results/`. AWS requires the log destination bucket to use SSE-S3 default encryption, and the access logs bucket takes the deployment's customer managed key when `app.useKmsCmkEncryption.enabled` is `true` (existing core behaviour, unchanged by the add-on). In a test with the key on, log objects for the results bucket did arrive and were readable; AWS does not guarantee delivery to a KMS-encrypted destination, so do not rely on these logs as a record with the key on. The bucket and its bucket policy (the TLS-only deny) are retained when the stack is deleted, so a retained bucket keeps refusing non-TLS requests. Each time the add-on is disabled, one results bucket stays in the account. Enabling the add-on again creates a new bucket, and nothing reads an earlier one. [Uninstall the Asset Data Catalog Add-on](uninstall.md) describes how to delete the retained buckets.

### AWS IAM roles

The add-on stack's `VamsAwsCustomResourceRole` runs the deploy-time partition index call. Its only statement allows `glue:CreatePartitionIndex` and `glue:UpdateTable` (the action AWS lists as a dependency of `CreatePartitionIndex`) on the Glue catalog, the database and the `file_index` table of this deployment.

### AWS Systems Manager parameters

The stack publishes the results bucket name as `addon/s3Buckets/assetDataCatalogQueryResults` under the deployment's `resourceNames` prefix, and the same name is packed into the root stack's resource-name chunk parameters. The parameter has an explicit name, so a copy left behind by a failed deletion blocks re-creation.

### Amazon CloudWatch log groups

The stack creates the state-machine log group `/aws/vendedlogs/VAMSStateMachine-AssetDataCatalog{hash}` for the catalog pipeline's state machine, and with `catalog.useFargateExtractor` the group `/aws/vendedlogs/Pipelines/AssetDataCatalogExtract{hash}` for the extractor container. Both keep logs for one year, use the customer managed key when it is on, and are deleted with the stack. Their names are fixed, so a copy left behind by a failed deletion blocks re-creation. The existing execution log read prefixes cover both, so no new read grant exists.

### Objects in the asset buckets

Each catalogued asset's `catalog/` folder stays in its asset bucket and goes with that bucket.

## Cost at idle

The stack provisions no capacity. The Glue database, table and workgroup have no charge while unused, and the bucket and log groups cost only for the data they hold. With no global VPC the stack creates no VPC, NAT gateway or interface endpoint.

## Core tables and access modes

The add-on uses two tables, `DatasetCatalogStateStorageTable` and `DatasetQueryStorageTable`, which the core storage stack creates in every deployment, whether or not the add-on is enabled, so the state survives a disable. Each is retained on delete and auto-named, so a redeploy never collides with a retained copy. Neither has a stream. Both carry a time-to-live on `expiresAt`. Only the add-on's Lambda functions are granted them. The add-on also adds one AWS Glue database for the deployment (`vams_data_catalog_{h}`), described above, and the audit actions `assetDataCatalogFileSync`, `assetDataCatalogAssetSync`, `assetDataCatalogSweep` and `assetDataCatalogLaunch`. The add-on stack's deploy-time AWS SDK calls run as that stack's one custom resource role, `VamsAwsCustomResourceRole`.

Catalog roles reach the asset buckets through one of three access modes. `queryRead` reads the current objects (the query role). `subscriberRead` reads and lists object versions (the file and asset subscribers and the reconcile sweep). `catalogWrite` reads, lists versions, checks a bucket's versioning and default encryption, and writes and deletes object versions (the catalog pipeline, the extractor job and the prune function). Its write grant names one pattern per bucket registration: the bucket, the registration's base prefix, then `*`, `/catalog/` and `*`. IAM `*` spans `/`, so the grant reaches any key under that base prefix that has a `catalog/` folder segment, version deletes and multipart aborts included, not only the `catalog/` folder of each asset. The handlers confine every write and every version delete to the asset's own catalog folder through `catalogPaths.catalog_key`, which also refuses a key a nested asset holds.
