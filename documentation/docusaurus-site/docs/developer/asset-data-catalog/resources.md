---
sidebar_label: Resources
---

# Asset Data Catalog Add-on Resources

:::note In development

This page is a stub for the Asset Data Catalog add-on, which is in development and ships with that add-on. Nothing it names (configuration keys, routes, commands, tools) is available in this release.

:::

This page lists what the add-on deploys when `app.addons.useAssetDataCatalog.enabled` is `true`, the default in the commercial templates. The add-on stack adds a Glue database, an Athena workgroup, a query results bucket, seven Lambda functions, three queues with their dead-letter queues, two schedules, nine API routes, five alarms, and the catalog pipeline (a Step Functions state machine, ten Lambda functions and its VAMS registration; with `catalog.useFargateExtractor`, an AWS Batch compute environment, job queue and job definition). The functions are handler shells in this release: the API routes check the caller's route permission (403 without it) and then answer 404, and the two subscriber mappings are created disabled, so the subscriber queues are inert: they receive the file and asset events and hold them until the messages expire (the queue default of four days), and nothing reads them. The stack catalogs nothing yet.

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
| **Amazon CloudWatch alarms** (5)                                                              | Deleted with the stack  | Yes, `{name}-{baseStackName}-assetDataCatalog...`                         | [Amazon CloudWatch alarms](#amazon-cloudwatch-alarms)             |
| **AWS Step Functions state machine** (1)                                                      | Deleted with the stack  | No (auto-named)                                                           | [Catalog pipeline](#catalog-pipeline)                             |
| **AWS Lambda functions** of the pipeline (10)                                                 | Deleted with the stack  | No (auto-named)                                                           | [Catalog pipeline](#catalog-pipeline)                             |
| **AWS Batch** compute environment, queue, job definition (with `catalog.useFargateExtractor`) | Deleted with the stack  | Yes, job definition `AssetDataCatalogExtract{name}_{baseStackName}{hash}` | [Catalog pipeline](#catalog-pipeline)                             |
| **VAMS pipeline, workflow and template records**                                              | Archived with the stack | Yes, the id `system-asset-data-catalog`                                   | [Catalog pipeline](#catalog-pipeline)                             |

`{h}` is a 12-character hash of the core stack name and the account. It does not change for a deployment, so a re-enabled add-on reuses the same names.

### AWS Glue Data Catalog

The stack creates one Glue database, `vams_data_catalog_{h}`, and in it one table, `file_index`. The table is an external Parquet table with the partition keys `db_key` and `asset_key` and partition filtering on. Its own Location is the empty prefix `file_index/` of the add-on's query results bucket, which nothing writes to (Glue adds no partition to a table without a Location); each catalogued asset gets one partition with its own Location in the asset's bucket, registered when the asset is catalogued. A partition index named `db_asset_idx` over the two keys is created with `glue:CreatePartitionIndex` at deploy time, because the Glue table resource has no property for it. The call ignores an index that already exists and is not undone on delete, because the index goes with the table. Deleting the stack, which includes turning the add-on off, deletes the database, the `file_index` table and every registered partition, so enabling the add-on again starts with an empty file index; the `catalog/` objects in the asset buckets stay and are indexed again by a later reindex. The partition index is created once: it is not rebuilt if the list of partition keys changes in a later release, which would need a new index name. The Data Catalog holds metadata only; the data stays in the asset buckets. Glue Data Catalog metadata encryption is an account-level setting that the operator owns.

### Amazon Athena

The workgroup `vams-data-catalog-{h}` uses Athena engine version 3 and enforces its own configuration, so a query cannot override the results location, the encryption or the scan limit. It writes results to `s3://<results bucket>/athena/`, with the account as the expected bucket owner. Results are encrypted with the deployment's customer managed key when `app.useKmsCmkEncryption.enabled` is `true` (`SSE_KMS`), otherwise with `SSE_S3`. Each query is limited to `query.bytesScannedCutoffPerQuery` bytes scanned (10 GB by default), and the workgroup publishes its CloudWatch metrics. Deleting the stack deletes the workgroup together with its saved queries and history.

### Amazon S3 bucket

The query results bucket is auto-named, encrypted (the customer managed key when it is on, otherwise S3 managed keys), private, and accepts TLS requests only. Results expire after `query.resultsRetentionDays` days (7 by default), and incomplete multipart uploads after 1 day. Server access logs go to the deployment's access logs bucket under the prefix `asset-data-catalog-results/`. AWS requires the log destination bucket to use SSE-S3 default encryption, and the access logs bucket takes the deployment's customer managed key when `app.useKmsCmkEncryption.enabled` is `true` (existing core behaviour, unchanged by the add-on). In a test with the key on, log objects for the results bucket did arrive and were readable; AWS does not guarantee delivery to a KMS-encrypted destination, so do not rely on these logs as a record with the key on. The bucket and its bucket policy (the TLS-only deny) are retained when the stack is deleted, so a retained bucket keeps refusing non-TLS requests. Each time the add-on is disabled, one results bucket stays in the account. Enabling the add-on again creates a new bucket, and nothing reads an earlier one. [Uninstall the Asset Data Catalog Add-on](uninstall.md) describes how to delete the retained buckets.

### AWS IAM roles

The add-on stack's `VamsAwsCustomResourceRole` runs the deploy-time partition index call. Its only statement allows `glue:CreatePartitionIndex` and `glue:UpdateTable` (the action AWS lists as a dependency of `CreatePartitionIndex`) on the Glue catalog, the database and the `file_index` table of this deployment.

Each of the five functions has its own role, with the actions the design assigns it:

-   The query function reads the Glue catalog, database and tables of this deployment, runs Athena queries on the add-on's own workgroup (start, read, stop, and read the runtime statistics of a query), reads and writes the results bucket, reads the current objects of the same-Region asset buckets, reads, writes and deletes single items of the query table and gets several by key (no query, no scan, no batch write, no index), reads the catalog-state and asset tables, queries the S3 asset buckets table and gets one item of the database table (those two on the table, not its indexes). While `app.compliance.quarantineBlocksDownload` is on it also reads the compliance asset-state table with `dynamodb:BatchGetItem`.
-   The service function reads one table in Glue, reads the catalog-state and asset tables and updates one catalog-state field (the reprocess marker).
-   The file and asset subscribers and the reconcile sweep read the asset buckets, write the catalog-state table, and send to the launcher queue. Asset sync also registers and deregisters Glue tables and partitions, and may invoke the execution service to abort a run. The sweep may invoke the execution details function and itself.
-   No function writes the asset, bucket or workflow input tables, and none writes to an asset bucket (the catalog pipeline of a later release does that, inside each asset's `catalog/` folder).

Glue grants name the catalog, the add-on's own database and `table/<database>/*`; the table names are created at runtime. With the shared encryption key on, each add-on role (the eleven pipeline roles, the five backend functions and the launcher) gets `kms:Decrypt`, `kms:GenerateDataKey*` and `kms:DescribeKey` on that key only through the services it uses (`kms:ViaService`: Amazon S3, Amazon SQS, Amazon EventBridge, Amazon Athena or Amazon DynamoDB). `kms:Encrypt` and `kms:ReEncrypt*` are granted only through DynamoDB, and `kms:CreateGrant` only for an AWS resource through DynamoDB. No add-on role holds a statement on the key without the `kms:ViaService` condition, so no role can call the key directly, and none holds `kms:ListKeys` or `kms:ListAliases`. The backend functions and the launcher get their table and queue permissions as explicit statements on the table, index and queue ARNs, so the CDK table and queue grants add no key statement of their own. The one statement on the key without the condition in the add-on stack belongs to the deploy-time role of the core schema registration construct (the CDK bucket deployment that copies the schema bundle), which is shared with the other system pipelines. Keys of external asset buckets are granted separately, to the roles that read those buckets.

## Security

Athena reads catalog and in-place dataset objects with the query function's identity (forward access sessions); there is no separate execution role, so the query role's S3 read scope is the add-on's read scope. The Glue Data Catalog's own encryption is an operator setting of the account. In `aws-us-gov`, do not put export-controlled data in database names, partition values, asset ids or folder names, which appear in Glue Locations. Authorization uses the existing route checks: the add-on adds no Casbin object type, and its launcher, abort and details calls run as the system user.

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
-   `assetDataCatalogPrune` is a container-image function (the pipeline's image, 3,008 MB, 900 seconds, deleted with the stack) with four operations on one asset: remove the parts of files that are gone, delete superseded run folders after the grace, delete a run folder no table names, and restore the `file_index` part. File sync, asset sync and the sweep invoke it by name. It writes and deletes only below an asset's `catalog/` folder, and every delete names a version.
-   `catalogLauncher`, built with the launcher queue, starts one catalog run per launch message. Its queue and dead-letter queue are described below.

Each function carries the `DATA_CATALOG_*` configuration values (one per key of the add-on's block except `enabled`) and the names of the Glue database, the workgroup and the launcher and asset-sync queue URLs. The functions hold no grants on the Glue database, Athena or the asset buckets yet.

### Catalog pipeline

The state machine runs the catalog steps (see [Catalog pipeline](catalog-pipeline.md)). It logs every transition to the state-machine log group without execution data, traces with AWS X-Ray, and times out after 20,700 seconds. Its Distributed Map reads the run's plan from, and writes its results to, the run's prefix of the auxiliary bucket; a Deny keeps its role out of every other key of that bucket. One run extracts at most a fixed number of files (130 at the default `catalog.distributedMapMaxConcurrency` of 10, or 60 in Lambda and 10 on the Fargate extractor with the extractor on; 13 waves of the concurrency without the extractor), so the run ends inside its timeout even when every file takes its full time. The files past it are left for a later run, which this release does not start by itself (plan Task 39).

Ten Lambda functions run the steps: six from the pipeline's code archive with the common layer (the workflow entry, `openPipeline`, the claim, the Fargate result, the report and the pipeline end) and four from one container image (the gate, the schema step, the extract step and the commit), at 2,048 to 4,096 MB with up to 10,240 MiB of temporary storage. None has provisioned or reserved concurrency, and none has a fixed name. The image is built with local Docker at deploy, or, with `catalog.useCodeBuild`, in AWS CodeBuild into the Amazon ECR repository `{name}-{baseStackName}-datacatalog` (`-kms` appended with the shared key; deleted with the stack, emptied first), with a CodeBuild project and a build custom resource the image functions wait for. The build times out after 45 minutes, inside the custom resource's 1-hour limit. The repository lets the Lambda service pull images only for functions of the same account and Region (`aws:SourceAccount` and `aws:SourceArn`).

Each function has its own role. The gate reads the asset buckets' versioning, encryption and listing and the run's template, the asset and bucket tables, and writes the asset's catalog-state record. The schema step lists and reads the asset's object versions, writes its plan files to the auxiliary bucket and updates the catalog-state record. `openPipeline` starts the state machine and registers the run on the orchestration bus; the workflow entry reads the run manifest and invokes `openPipeline`; these two and the pipeline end report on the workflow's task token, scoped to the account and Region. The extract step writes new objects inside each asset's `catalog/` folder and the commit also deletes superseded versions there; the claim, Fargate result and report steps reach no asset bucket (the report writes the run's results and records a failure code on the asset's catalog-state record). Only the commit holds Glue actions: get, create, update and delete a per-asset table (`a_*`), and create, update and delete the asset's `file_index` partition (the batch calls with the `UpdatePartition` and `DeletePartition` actions Glue also checks for them), on the add-on's database only, lists the catalog runs' prefix of the auxiliary bucket, and sends to the asset queue. The pipeline end releases a failed run's claims in the catalog-state table. The shared encryption key is usable only through Amazon DynamoDB, Amazon S3, Amazon SQS or Amazon EventBridge, as each role needs, and grants on it only for AWS resources; no pipeline function reads Parameter Store.

With `catalog.useFargateExtractor` (off by default; requires `app.useGlobalVpc.enabled`), files above `catalog.maxLambdaExtractFileSizeMb` are extracted by an AWS Batch job on Fargate (4 vCPU, 16 GiB, 200 GiB of storage, at most 1 hour 45 minutes per attempt and 2 hours for the step, retried only when its task fails to start) in the isolated subnets. Its job role writes new objects in the `catalog/` folders, deletes none, and holds no Glue, queue or task-token action; the job gets the same table and bucket names as the functions. The state machine can start only this job definition on this queue, and can stop only jobs tagged as this deployment's catalog jobs. The extractor's program is not in this release (plan Task 37), so leave the setting off.

The stack registers the pipeline, the workflow and the default template in VAMS on every deploy. Turning the add-on off archives them; turning it on again restores them.

**Idle cost.** None of the pipeline's resources bills while no run is active: the functions, the state machine and the Batch compute environment (which scales to zero vCPUs) charge per use. The container image is stored in the deployment's CDK asset repository.

### Amazon SQS queues

The file queue and the asset queue are subscribed to the deployment's file and asset indexer topics. Each queue has a dead-letter queue that keeps messages for 14 days, a visibility timeout of 960 seconds and three receives before a message moves to the dead-letter queue. The launcher has a queue and a dead-letter queue of its own. All six queues are auto-named, encrypted (the customer managed key when it is on, otherwise SQS managed keys), and accept TLS requests only. The subscriber mappings read 10 messages within 3 seconds and report item failures, and are disabled in this release; the launcher mapping is enabled.

### Amazon EventBridge rules

The reconcile sweep rule runs every `catalog.reconcileSweepIntervalHours` hours (24 by default) with `{"operation": "both"}`. The query reaper rule runs `dataCatalogQueryService` every five minutes with `{"operation": "reapQueries"}`. While the functions are shells, each invocation does nothing.

### Amazon CloudWatch alarms

Five alarms have no action: VAMS has no notification topic, so an operator attaches an Amazon SNS action of their own. Each fires when its metric exceeds 0 in a five-minute period.

| Alarm name (after `{name}-{baseStackName}-`) | Metric                                                       |
| -------------------------------------------- | ------------------------------------------------------------ |
| `assetDataCatalogLauncherDLQ`                | Visible messages in the launcher dead-letter queue           |
| `assetDataCatalogFileSyncDLQ`                | Visible messages in the file queue's dead-letter queue       |
| `assetDataCatalogAssetSyncDLQ`               | Visible messages in the asset queue's dead-letter queue      |
| `assetDataCatalogAssetSyncRecursionDropped`  | `RecursiveInvocationsDropped` of `assetDataCatalogAssetSync` |
| `assetDataCatalogReconcileSweepErrors`       | `Errors` of `assetDataCatalogReconcileSweep`                 |

### Audit actions of the functions

The functions that act without an API request record system actions in the audit log (`ADDON_AUDIT_SYSTEM_ACTIONS`).

| Action                     | Entity type | Recorded by          | Details                                                                                                                         |
| -------------------------- | ----------- | -------------------- | ------------------------------------------------------------------------------------------------------------------------------- |
| `assetDataCatalogLaunch`   | `execution` | the catalog launcher | `result`: `launched`, `deferred`, `waited`, `dropped` or `rejected`                                                             |
| `assetDataCatalogFileSync` | `file`      | the file subscriber  | `operation`: `launch`, `wholeAssetRun`, `removeFile`, `dropFileRows`, `markCoverageCheckDue`, `removeFiles`, `restoreFileIndex` |

A write that was not applied (an ignored event, a duplicate or an absorbed launch) records nothing.

### API routes

The add-on registers nine routes under `/addon/data-catalog/` (ten route and method pairs). In this release the asset status, asset schema, asset reprocess and database schema routes, the two query-start routes and the query status and cancel route answer; the query results and resolve routes answer 404 to a caller who holds the route (and 403 to one who does not) until their handlers ship. The permission templates for the routes are described in the [user guide](user-guide.md).

### Objects in the asset buckets

Each catalogued asset's `catalog/` folder stays in its asset bucket and goes with that bucket.

## AWS WAF exemption for database queries

The shipped web ACL policy carries no SQL injection managed rule group, so a query body, which holds caller literals, passes. The Common Rule Set body rules for cross-site scripting and server-side request forgery and the Known Bad Inputs body rules stay in force on every route: a literal of that shape gets a 403 with `blockedBy: "waf"`.

An operator who adds `AWSManagedRulesSQLiRuleSet` in block mode would block valid queries, because the group reads a quoted literal in a JSON body as an injection. With the add-on on, the add-on therefore relaxes two rules of that group, `SQLi_BODY` and `SQLiExtendedPatterns_BODY`, under the path prefix `/api/addon/data-catalog/database`, in both web ACLs. The prefix covers the asset and database routes (status, schema, reprocess, database schema and the two query-start routes). Only the two query-start routes carry caller literals, but a path prefix cannot be narrower, so the other four are exempt from the two rules as well; their bodies are not read as SQL and not the routes under `/api/addon/data-catalog/queries` (status, results, resolve, cancel), which take no caller literal. The rule `AssetDataCatalogSqliBodyReblock` blocks the two labels on every other path, so the rest of the API keeps the group's protection, and the group's other rules (query arguments, header, cookie, URI path) keep their action everywhere.

The compiler never concatenates a literal into SQL as written: each literal is rendered, quoted and escaped as one execution parameter, and each compiled statement is checked against the request before it runs. The exemption is inert under the shipped policy, which has no SQL injection group, and it applies in both web ACLs, the regional one and, with CloudFront, the CloudFront one.

## Data model

`DatasetCatalogStateStorageTable` has the partition key `databaseId:assetId` (the asset's database id, a colon and its asset id) and the sort key `recordKey`. A row's `recordKey` says what it is:

| `recordKey`                                   | Holds                                                                                                                                                                                                         |
| --------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `ASSET`                                       | The asset's catalog state (`enabling`, `enabled`, `deregistering` or `deregistered`), its generation counter, schema hash and Glue keys, the pending whole-asset run, the commit lease and the open runs.     |
| `FILE#{sha1(path)}#{versionId}`               | One cataloged file version: its path in the asset, schema hash, tables, content identity and state.                                                                                                           |
| `CLAIM#{sha1(path)}#{versionId}#{schemaHash}` | A claim taken before a file is extracted, so two runs do not extract the same version. It expires after 21,600 seconds (`expiresAt`).                                                                         |
| `TABLE#{tableName}`                           | One table of the asset: its Glue name, source (`extract`, `inPlace` or `catalog`), location and column hash, with the superseded locations awaiting deletion and, optionally, the Glue table input to replay. |

`DatasetQueryStorageTable` has the partition key `queryKey` only, and a time-to-live on `expiresAt`. A record that holds fewer `athenaQueryExecutionIds` than `chunkCount` is a start whose answer was lost: it is never recorded as finished and the runtime cap ends it. A row's key says what it is:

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

The stack provisions no capacity: no provisioned concurrency, no always-on compute. The Glue database, table, workgroup, functions, queues and alarms have no charge while unused apart from the standard alarm fee, and the bucket and log groups cost only for the data they hold. The two schedules invoke a function every 24 hours and every five minutes, a few hundred short invocations a day in all. Five CloudWatch alarms are billed at the standard rate per alarm. With no global VPC the stack creates no VPC, NAT gateway or interface endpoint. With `app.useGlobalVpc.useForAllLambdas` on, the VPC gains an Athena and a Glue interface endpoint, each billed hourly per Availability Zone while it exists.

## Core tables and access modes

The add-on uses two tables, `DatasetCatalogStateStorageTable` and `DatasetQueryStorageTable`, which the core storage stack creates in every deployment, whether or not the add-on is enabled, so the state survives a disable. Each is retained on delete and auto-named, so a redeploy never collides with a retained copy. Neither has a stream. Both carry a time-to-live on `expiresAt`. Only the add-on's Lambda functions are granted them. The add-on also adds one AWS Glue database for the deployment (`vams_data_catalog_{h}`), described above, and the audit actions `assetDataCatalogFileSync`, `assetDataCatalogAssetSync`, `assetDataCatalogSweep` and `assetDataCatalogLaunch`. The add-on stack's deploy-time AWS SDK calls run as that stack's one custom resource role, `VamsAwsCustomResourceRole`.

Catalog roles reach the asset buckets through one of three access modes. `queryRead` reads the current objects (the query role). `subscriberRead` reads and lists object versions (the file and asset subscribers and the reconcile sweep). `catalogWrite` reads, lists versions, checks a bucket's versioning and default encryption, and writes and deletes object versions (the catalog pipeline, the extractor job and the prune function). Its write grant names one pattern per bucket registration: the bucket, the registration's base prefix, then `*`, `/catalog/` and `*`. IAM `*` spans `/`, so the grant reaches any key under that base prefix that has a `catalog/` folder segment, version deletes and multipart aborts included, not only the `catalog/` folder of each asset. The handlers confine every write and every version delete to the asset's own catalog folder through `catalogPaths.catalog_key`, which also refuses a key a nested asset holds.
