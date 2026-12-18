---
sidebar_label: Resources
---

# Asset Data Catalog Add-on Resources

:::note In development

This page is a stub for the Asset Data Catalog add-on, which is in development and ships with that add-on. Nothing it names (configuration keys, routes, commands, tools) is available in this release.

:::

This page lists what the add-on deploys when `app.addons.useAssetDataCatalog.enabled` is `true`, the default in the commercial templates. The add-on stack adds a Glue database, an Athena workgroup, a query results bucket, six Lambda functions, three queues with their dead-letter queues, two schedules, nine API routes and five alarms. The functions are handler shells in this release: the API routes check the caller's route permission (403 without it) and then answer 404, and the two subscriber mappings are created disabled, so the subscriber queues are inert: they receive the file and asset events and hold them until the messages expire (the queue default of four days), and nothing reads them. The stack catalogs nothing yet.

## Resources the add-on deploys

| Resource                                         | Removal on teardown    | Custom name (redeploy collision)                   | Details                                                           |
| ------------------------------------------------ | ---------------------- | -------------------------------------------------- | ----------------------------------------------------------------- |
| **AWS Glue database** and the `file_index` table | Deleted with the stack | Yes, `vams_data_catalog_{h}`                       | [AWS Glue Data Catalog](#aws-glue-data-catalog)                   |
| **Amazon Athena workgroup**                      | Deleted with the stack | Yes, `vams-data-catalog-{h}`                       | [Amazon Athena](#amazon-athena)                                   |
| **Amazon S3 bucket** for query results           | Retained               | No (auto-named)                                    | [Amazon S3 bucket](#amazon-s3-bucket)                             |
| **AWS IAM role** `VamsAwsCustomResourceRole`     | Deleted with the stack | No (auto-named)                                    | [AWS IAM roles](#aws-iam-roles)                                   |
| **AWS Systems Manager parameter** (1)            | Deleted with the stack | Yes, under the deployment's `resourceNames` prefix | [AWS Systems Manager parameters](#aws-systems-manager-parameters) |
| **Amazon CloudWatch log groups** (1 or 2)        | Deleted with the stack | Yes, vended log group names                        | [Amazon CloudWatch log groups](#amazon-cloudwatch-log-groups)     |
| **AWS Lambda functions** (6)                     | Deleted with the stack | No (auto-named)                                    | [AWS Lambda functions](#aws-lambda-functions)                     |
| **Amazon SQS queues** (6)                        | Deleted with the stack | No (auto-named)                                    | [Amazon SQS queues](#amazon-sqs-queues)                           |
| **Amazon EventBridge rules** (2)                 | Deleted with the stack | No (auto-named)                                    | [Amazon EventBridge rules](#amazon-eventbridge-rules)             |
| **Amazon CloudWatch alarms** (5)                 | Deleted with the stack | Yes, `{name}-{baseStackName}-assetDataCatalog...`  | [Amazon CloudWatch alarms](#amazon-cloudwatch-alarms)             |
This page lists what the add-on deploys when `app.addons.useAssetDataCatalog.enabled` is `true`, the default in the commercial templates. The add-on stack adds a Glue database, an Athena workgroup, a query results bucket, seven Lambda functions, three queues with their dead-letter queues, two schedules, nine API routes, eight alarms, and the catalog pipeline (a Step Functions state machine, ten Lambda functions and its VAMS registration; with `catalog.useFargateExtractor`, an AWS Batch compute environment, job queue and job definition). The two subscriber mappings are enabled, so the file and asset queues are read as events arrive and an asset given the capability is cataloged. The asset sync mapping carries a concurrency cap of 5, except where `govCloud.enabled` is true.

## Resources the add-on deploys

| Resource                                                                                      | Removal on teardown     | Custom name (redeploy collision)                                          | Details                                                           |
| --------------------------------------------------------------------------------------------- | ----------------------- | ------------------------------------------------------------------------- | ----------------------------------------------------------------- |
| **AWS Glue database** and the `file_index` table                                              | Deleted with the stack  | Yes, `vams_data_catalog_{h}`                                              | [AWS Glue Data Catalog](#aws-glue-data-catalog)                   |
| **Amazon Athena workgroup**                                                                   | Deleted with the stack  | Yes, `vams-data-catalog-{h}`                                              | [Amazon Athena](#amazon-athena)                                   |
| **Amazon S3 bucket** for query results                                                        | Retained                | No (auto-named)                                                           | [Amazon S3 bucket](#amazon-s3-bucket)                             |
| **AWS IAM role** `VamsAwsCustomResourceRole`                                                  | Deleted with the stack  | No (auto-named)                                                           | [AWS IAM roles](#aws-iam-roles)                                   |
| **AWS Systems Manager parameter** (1)                                                         | Deleted with the stack  | Yes, under the deployment's `resourceNames` prefix                        | [AWS Systems Manager parameters](#aws-systems-manager-parameters) |
| **Amazon CloudWatch log groups** (1 or 2)                                                     | Deleted with the stack  | Yes, vended log group names                                               | [Amazon CloudWatch log groups](#amazon-cloudwatch-log-groups)     |
| **AWS Lambda functions** (7)                                                                  | Deleted with the stack  | No (auto-named)                                                           | [AWS Lambda functions](#aws-lambda-functions)                     |
| **Amazon SQS queues** (6)                                                                     | Deleted with the stack  | No (auto-named)                                                           | [Amazon SQS queues](#amazon-sqs-queues)                           |
| **Amazon EventBridge rules** (2)                                                              | Deleted with the stack  | No (auto-named)                                                           | [Amazon EventBridge rules](#amazon-eventbridge-rules)             |
| **Amazon CloudWatch alarms** (8)                                                              | Deleted with the stack  | Yes, `{name}-{baseStackName}-assetDataCatalog...`                         | [Amazon CloudWatch alarms](#amazon-cloudwatch-alarms)             |
| **AWS Step Functions state machine** (1)                                                      | Deleted with the stack  | No (auto-named)                                                           | [Catalog pipeline](#catalog-pipeline)                             |
| **AWS Lambda functions** of the pipeline (10)                                                 | Deleted with the stack  | No (auto-named)                                                           | [Catalog pipeline](#catalog-pipeline)                             |
| **AWS Batch** compute environment, queue, job definition (with `catalog.useFargateExtractor`) | Deleted with the stack  | Yes, job definition `AssetDataCatalogExtract{name}_{baseStackName}{hash}` | [Catalog pipeline](#catalog-pipeline)                             |
| **VAMS pipeline, workflow and template records**                                              | Archived with the stack | Yes, the id `system-asset-data-catalog`                                   | [Catalog pipeline](#catalog-pipeline)                             |

`{h}` is a 12-character hash of the core stack name and the account. It does not change for a deployment, so a re-enabled add-on reuses the same names.

### AWS Glue Data Catalog

The stack creates one Glue database, `vams_data_catalog_{h}`, and in it one table, `file_index`. The table is an external Parquet table with the partition keys `db_key` and `asset_key` and partition filtering on. It has no location of its own: each catalogued asset gets one partition, registered when the asset is catalogued. A partition index named `db_asset_idx` over the two keys is created with `glue:CreatePartitionIndex` at deploy time, because the Glue table resource has no property for it. The call ignores an index that already exists and is not undone on delete, because the index goes with the table. Deleting the stack, which includes turning the add-on off, deletes the database, the `file_index` table and every registered partition, so enabling the add-on again starts with an empty file index; the `catalog/` objects in the asset buckets stay and are indexed again by a later reindex. The partition index is created once: it is not rebuilt if the list of partition keys changes in a later release, which would need a new index name. The Data Catalog holds metadata only; the data stays in the asset buckets. Glue Data Catalog metadata encryption is an account-level setting that the operator owns.
The stack creates one Glue database, `vams_data_catalog_{h}`, and in it one table, `file_index`. The table is an external Parquet table with the partition keys `db_key` and `asset_key` and partition filtering on. Its own Location is the empty prefix `file_index/` of the add-on's query results bucket, which nothing writes to (Glue adds no partition to a table without a Location); each catalogued asset gets one partition with its own Location in the asset's bucket, registered when the asset is catalogued. A partition index named `db_asset_idx_` plus a hash of the key list, over the two keys, is created with `glue:CreatePartitionIndex` at deploy time, because the Glue table resource has no property for it. The call ignores an index that already exists and is not undone on delete, because the index goes with the table. Deleting the stack, which includes turning the add-on off, deletes the database, the `file_index` table and every registered partition, so enabling the add-on again starts with an empty file index; the `catalog/` objects in the asset buckets stay and are indexed again by a later reindex. The partition index is created once: it is not rebuilt if the list of partition keys changes in a later release, which would need a new index name. The Data Catalog holds metadata only; the data stays in the asset buckets. Glue Data Catalog metadata encryption is an account-level setting that the operator owns.

### Amazon Athena

The workgroup `vams-data-catalog-{h}` uses Athena engine version 3 and enforces its own configuration, so a query cannot override the results location, the encryption or the scan limit. It writes results to `s3://<results bucket>/athena/`, with the account as the expected bucket owner. Results are encrypted with the deployment's customer managed key when `app.useKmsCmkEncryption.enabled` is `true` (`SSE_KMS`), otherwise with `SSE_S3`. Each query is limited to `query.bytesScannedCutoffPerQuery` bytes scanned (10 GB by default), and the workgroup publishes its CloudWatch metrics. Deleting the stack deletes the workgroup together with its saved queries and history.

### Amazon S3 bucket

The query results bucket is auto-named, encrypted (the customer managed key when it is on, otherwise S3 managed keys), private, and accepts TLS requests only. Results expire after `query.resultsRetentionDays` days (7 by default), and incomplete multipart uploads after 1 day. Server access logs go to the deployment's access logs bucket under the prefix `asset-data-catalog-results/`. AWS requires the log destination bucket to use SSE-S3 default encryption, and the access logs bucket takes the deployment's customer managed key when `app.useKmsCmkEncryption.enabled` is `true` (existing core behaviour, unchanged by the add-on). In a test with the key on, log objects for the results bucket did arrive and were readable; AWS does not guarantee delivery to a KMS-encrypted destination, so do not rely on these logs as a record with the key on. The bucket and its bucket policy (the TLS-only deny) are retained when the stack is deleted, so a retained bucket keeps refusing non-TLS requests. Each time the add-on is disabled, one results bucket stays in the account. Enabling the add-on again creates a new bucket, and nothing reads an earlier one. [Uninstall the Asset Data Catalog Add-on](uninstall.md) describes how to delete the retained buckets.

### AWS IAM roles

The add-on stack's `VamsAwsCustomResourceRole` runs the deploy-time partition index call. Its only statement allows `glue:CreatePartitionIndex` and `glue:UpdateTable` (the action AWS lists as a dependency of `CreatePartitionIndex`) on the Glue catalog, the database and the `file_index` table of this deployment.

Each of the five functions has its own role, with the actions the design assigns it:

-   The query function reads the Glue catalog, database and tables of this deployment, runs Athena queries on the add-on's own workgroup, reads and writes the results bucket, reads the current objects of the same-Region asset buckets, reads and writes the query table, and reads the catalog-state and asset tables.
-   The service function reads one table in Glue, reads the catalog-state and asset tables and updates one catalog-state field (the reprocess marker).
-   The file and asset subscribers and the reconcile sweep read the asset buckets, write the catalog-state table, and send to the launcher queue. Asset sync also registers and deregisters Glue tables and partitions, and may invoke the execution service to abort a run. The sweep may invoke the execution details function and itself.
-   No function writes the asset, bucket or workflow input tables, and none writes to an asset bucket (the catalog pipeline does that, inside each asset's `catalog/` folder).

Glue grants name the catalog, the add-on's own database and `table/<database>/*`; the table names are created at runtime. With the shared encryption key on, every function role holds the same core statement on that key that every VAMS Lambda role holds: `kms:Decrypt`, `kms:DescribeKey`, `kms:Encrypt`, `kms:GenerateDataKey*`, `kms:ReEncrypt*`, `kms:CreateGrant`, `kms:ListKeys` and `kms:ListAliases`. The add-on adds no narrower KMS grant, so the service and file sync roles can also encrypt, generate data keys and create grants on the shared key through that baseline. Keys of external asset buckets are granted separately, to the roles that read those buckets.

## Security

Athena reads catalog and in-place dataset objects with the query function's identity (forward access sessions); there is no separate execution role, so the query role's S3 read scope is the add-on's read scope. The Glue Data Catalog's own encryption is an operator setting of the account. In `aws-us-gov`, do not put export-controlled data in database names, partition values, asset ids or folder names, which appear in Glue Locations. Authorization uses the existing route checks: the add-on adds no Casbin object type, and its launcher, abort and details calls run as the system user.

The two steps that parse the bytes of an asset file (the extract Lambda and the Fargate extractor job) have the narrowest write grant of the catalog roles: `PutObject`, `PutObjectAcl` and `AbortMultipartUpload` only on keys under `<registration base prefix>*/catalog/tables/*`, which is where staged parts are written, with no version delete. They still read every object of every same-Region asset bucket, because the file they parse can sit in any of them; that read breadth is the remaining exposure if a parser flaw is reached through a hostile file, and the handlers confine every write to the asset's own catalog folder.

Athena receives the literals of a query filter as `ExecutionParameters`, so they appear in Athena's query history and in CloudTrail for the account; the query text never holds them. The bucket grants of every catalog role are fixed when the stack is synthesized: an asset bucket registered through the API afterwards is not granted until the next deploy, and an asset in it ends its catalog run with a permission failure.

### AWS Systems Manager parameters

The stack publishes the results bucket name as `addon/s3Buckets/assetDataCatalogQueryResults` under the deployment's `resourceNames` prefix, and the same name is packed into the root stack's resource-name chunk parameters. The parameter has an explicit name, so a copy left behind by a failed deletion blocks re-creation.

### Amazon CloudWatch log groups

The stack creates the state-machine log group `/aws/vendedlogs/VAMSStateMachine-AssetDataCatalog{hash}` for the catalog pipeline's state machine, and with `catalog.useFargateExtractor` the group `/aws/vendedlogs/Pipelines/AssetDataCatalogExtract{hash}` for the extractor container. Both keep logs for one year, use the customer managed key when it is on, and are deleted with the stack. Their names are fixed, so a copy left behind by a failed deletion blocks re-creation. The existing execution log read prefixes cover both, so no new read grant exists.

### AWS Lambda functions

All functions use the backend code archive and the common layer, run for the API default of 29 seconds (the two services) or 900 seconds (the others), and run inside the global VPC only when `app.useGlobalVpc.useForAllLambdas` is `true`. None has provisioned or reserved concurrency.

-   `assetDataCatalogService` serves the asset status, asset schema, reprocess and database schema routes.
-   `dataCatalogQueryService` serves the query routes and runs the query reaper every five minutes.
-   `assetDataCatalogFileSync` consumes the file queue.
-   `assetDataCatalogAssetSync` consumes the asset queue.
-   `assetDataCatalogReconcileSweep` runs on a schedule and on an operator invoke.
-   `catalogLauncher`, built with the launcher queue, starts one catalog run per launch message. Its queue and dead-letter queue are described below.

Each function carries the `DATA_CATALOG_*` configuration values (one per key of the add-on's block except `enabled`) and the names of the Glue database, the workgroup and the launcher and asset-sync queue URLs. The functions hold no grants on the Glue database, Athena or the asset buckets yet.

### Amazon SQS queues

The file queue and the asset queue are subscribed to the deployment's file and asset indexer topics. Each queue has a dead-letter queue that keeps messages for 14 days, a visibility timeout of 960 seconds and three receives before a message moves to the dead-letter queue. The launcher has a queue and a dead-letter queue of its own. All six queues are auto-named, encrypted (the customer managed key when it is on, otherwise SQS managed keys), and accept TLS requests only. The subscriber mappings read 10 messages within 3 seconds and report item failures, and are disabled in this release; the launcher mapping is enabled.

The file queue's subscription has no filter policy: every message reaches the queue. The file subscriber skips, record by record and before any read, an object creation by the catalog's extract or commit function or the prune function (named by the record's `userIdentity.principalId`, `AWS:<role id>:<function name>`, which the stack passes as `ASSET_DATA_CATALOG_SELF_WRITER_PRINCIPALS`), except `catalog/schema.json`, and counts it as `selfWriteEarlySkip`. A record it cannot prove a self-write (another writer, a removal, no writer, the inferred schema) is routed as before. An SNS filter policy was not used: SNS matches a key under an array of records when any record matches and has no rule for every record, so a policy that drops self-write batches could also drop a batch that holds a record it cannot classify. The Fargate extractor's writes are routed and ignored as before, because its sessions have no fixed name. With `app.iamRoleConfig.useCustomVamsStackRoles` (pre-created roles) the role ids are not in the template and nothing is skipped early.

### Amazon EventBridge rules

The reconcile sweep rule runs every `catalog.reconcileSweepIntervalHours` hours (24 by default) with `{"operation": "both"}`. The query reaper rule runs `dataCatalogQueryService` every five minutes with `{"operation": "reapQueries"}`. While the functions are shells, each invocation does nothing.

### Amazon CloudWatch alarms

Eight alarms have no action: VAMS has no notification topic, so an operator attaches an Amazon SNS action of their own. The first five fire when their metric exceeds 0 in a five-minute period; the last three, the launch backlog and catalog lag alarms, fire after three five-minute periods above their threshold ([Throughput and Capacity](throughput.md#backlog-alarms-and-catalog-lag)).

| Alarm name (after `{name}-{baseStackName}-`) | Metric                                                       |
| -------------------------------------------- | ------------------------------------------------------------ |
| `assetDataCatalogLauncherDLQ`                | Visible messages in the launcher dead-letter queue           |
| `assetDataCatalogFileSyncDLQ`                | Visible messages in the file queue's dead-letter queue       |
| `assetDataCatalogAssetSyncDLQ`               | Visible messages in the asset queue's dead-letter queue      |
| `assetDataCatalogAssetSyncRecursionDropped`  | `RecursiveInvocationsDropped` of `assetDataCatalogAssetSync` |
| `assetDataCatalogReconcileSweepErrors`       | `Errors` of `assetDataCatalogReconcileSweep`                 |
| `assetDataCatalogLaunchBacklog`              | Delayed plus visible launches in the launch queue, above 500 |
| `assetDataCatalogLaunchAge`                  | Age of the oldest visible launch, above 900 s                |
| `assetDataCatalogLag`                        | `CatalogLagSeconds` of the commit function, above 3,600 s    |

### API routes

The add-on registers nine routes under `/addon/data-catalog/` (ten route and method pairs). In this release every route answers 404 to a caller who holds the route (and 403 to one who does not) until its handler ships. The permission templates for the routes are described in the [user guide](user-guide.md).
The add-on registers nine routes under `/addon/data-catalog/` (ten route and method pairs). The asset status, asset schema, asset reprocess and database schema routes, the two query-start routes, the query status and cancel route, and the query results and resolve routes all answer; a caller who lacks the route gets 403. The permission templates for the routes are described in the [user guide](user-guide.md).

### Objects in the asset buckets

Each catalogued asset's `catalog/` folder stays in its asset bucket and goes with that bucket.

## Data model

`AssetDataCatalogStateStorageTable` has the partition key `databaseId:assetId` (the asset's database id, a colon and its asset id) and the sort key `recordKey`. A row's `recordKey` says what it is:

| `recordKey`                                   | Holds                                                                                                                                                                                                         |
| --------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `ASSET`                                       | The asset's catalog state (`enabling`, `enabled`, `deregistering` or `deregistered`), its generation counter, schema hash and Glue keys, the pending whole-asset run, the commit lease and the open runs.     |
| `FILE#{sha1(path)}#{versionId}`               | One cataloged file version: its path in the asset, schema hash, tables, content identity and state.                                                                                                           |
| `CLAIM#{sha1(path)}#{versionId}#{schemaHash}` | A claim taken before a file is extracted, so two runs do not extract the same version. It expires after 41,400 seconds (`expiresAt`).                                                                         |
| `TABLE#{tableName}`                           | One table of the asset: its Glue name, source (`extract`, `inPlace` or `catalog`), location and column hash, with the superseded locations awaiting deletion and, optionally, the Glue table input to replay. |

`AssetDataCatalogQueryStorageTable` has the partition key `queryKey` only, and a time-to-live on `expiresAt`. A record that holds fewer `athenaQueryExecutionIds` than `chunkCount` is a start whose answer was lost: it is never recorded as finished and the runtime cap ends it. A row's key says what it is:

| `queryKey`                          | Holds                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| ----------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `QUERY#{queryId}`                   | One query: `queryId` (32 hex), `createdBy`, `databaseId`, `assetId` (absent for a database scope), `assetCount` (1 for an asset scope), `scopeDigest`, `sqlSha256`, `mode`, `status` (`QUEUED` until the terminal write, then `SUCCEEDED`, `FAILED` or `CANCELLED`), `athenaQueryExecutionIds` (one per chunk), `chunkCount`, `slotKey`, `userSlotKey`, `createdAt` and `createdAtEpoch`, `expiresAt` (`createdAt` plus `resultsRetentionDays`), `scopeClass`, `columns`, `hidden`, `aliases` and `limit` (what the result page reads), `warnings` and `generationAtStart`. A terminal write adds `completedAt`, `completedAtEpoch`, `dataScannedInBytes` (for a stopped part, the figure read after the stop, or `query.bytesScannedCutoffPerQuery` with `dataScannedEstimated` true when that figure could not be read), `errorCode` (the code of a bytes-cutoff failure), `cancelReason` (`runtime` or `user`) and `chunkOutputRows` (one number per chunk, read from the runtime statistics). |
| `SLOT#{k}`, `USERSLOT#{userId}#{k}` | A lease: `leaseOwnerQueryId`, `leaseExpiresAt` (acquire time plus the runtime cap plus 60 seconds) and `expiresAt` (a day later). A slot is taken by a conditional write on `attribute_not_exists(queryKey) OR leaseExpiresAt < :now` and released by a delete conditioned on the owner.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| `USERBYTES#{userId}#{hourBucket}`   | The bytes the user's queries scanned in one clock hour (`bytes`), with `expiresAt` one day after the hour ends.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |

The record holds the digest of the compiled SQL and of the scope, never the request, a literal, a key or the list of assets. A query ends with one transaction that writes the terminal state and adds the bytes to the user's hour, so the bytes are counted once.

A file's path in the asset is `/` plus the S3 key after the asset's folder location. Nothing is decoded or stripped, so `a1//x.csv` under `a1/` is the path `//x.csv`, a different file from `/x.csv`; a path with an empty segment is left out of the catalog and counted as `emptySegment`.

Two global secondary indexes are sparse: `CatalogedAssetsByDatabaseGSI` (`catalogedDatabaseId` and `assetId`) and `CatalogedAssetsGSI` (`allListPartition` and `dateModified`). Only an `ASSET` row in the `enabling` or `enabled` state carries their keys, so a deregistered asset leaves both indexes. The table has a time-to-live on `expiresAt`, which only `CLAIM#` rows and the query slots in the second table carry.

## Role policy size

The role policies name every same-Region asset bucket, about 200 characters per bucket and access mode. The largest inline policy (the reconcile sweep's) measures about 5,900 characters with the default asset buckets, 6,300 with three external buckets and 6,350 with ten, against the IAM limit of 10,240 per role. CDK moves the statements that do not fit into an overflow policy; each add-on role holds at most one today, and a guard allows two. A deployment with about 20 external asset buckets reaches the 500-resource limit of the storage stack (each bucket adds notification and queue resources) before it reaches an IAM limit, and later releases add statements to the same roles.

## Cost at idle

The stack provisions no capacity: no provisioned concurrency, no always-on compute. The Glue database, table, workgroup, functions, queues and alarms have no charge while unused apart from the standard alarm fee, and the bucket and log groups cost only for the data they hold. The two schedules invoke a function every 24 hours and every five minutes, a few hundred short invocations a day in all. Eight CloudWatch alarms are billed at the standard rate per alarm. With no global VPC the stack creates no VPC, NAT gateway or interface endpoint. With `app.useGlobalVpc.useForAllLambdas` on, the VPC gains an Athena and a Glue interface endpoint, each billed hourly per Availability Zone while it exists.

## Tables and access modes

The add-on uses two tables, `AssetDataCatalogStateStorageTable` and `AssetDataCatalogQueryStorageTable`, which the core storage stack creates in every deployment, with the add-on on or off, so the catalog state survives an add-on off and on. A re-enable finds the records and the sweep registers each asset's tables in the new Glue database again. Each is retained on delete and auto-named, so a redeploy never collides with a retained copy. Neither has a stream. Both carry a time-to-live on `expiresAt`. Only the add-on's Lambda functions are granted them. The add-on also adds one AWS Glue database for the deployment (`vams_data_catalog_{h}`), described above, and the audit actions `assetDataCatalogFileSync`, `assetDataCatalogAssetSync`, `assetDataCatalogSweep` and `assetDataCatalogLaunch`. The add-on stack's deploy-time AWS SDK calls run as that stack's one custom resource role, `VamsAwsCustomResourceRole`.

Catalog roles reach the asset buckets through one of three access modes. `queryRead` reads the current objects (the query role). `subscriberRead` reads and lists object versions (the file and asset subscribers and the reconcile sweep). `catalogWrite` reads, lists versions, checks a bucket's versioning and default encryption, and writes and deletes object versions (the catalog pipeline and the prune function). The extract Lambda and the extractor job use a fourth mode, `catalogStage`, which is `catalogWrite` without the version delete and with its writes limited to `catalog/tables/`. Its write grant names one pattern per bucket registration: the bucket, the registration's base prefix, then `*`, `/catalog/` and `*`. IAM `*` spans `/`, so the grant reaches any key under that base prefix that has a `catalog/` folder segment, version deletes and multipart aborts included, not only the `catalog/` folder of each asset. The handlers confine every write and every version delete to the asset's own catalog folder through `catalogPaths.catalog_key`, which also refuses a key a nested asset holds.
