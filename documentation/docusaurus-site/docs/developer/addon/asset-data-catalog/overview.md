---
sidebar_label: Overview
---

# Asset Data Catalog Add-on

The Asset Data Catalog add-on makes the tabular and robotics files of an opted-in asset queryable: a subscriber and the catalog system pipeline keep a catalog of those files current in the AWS Glue Data Catalog, and queries run in Amazon Athena. It is configured with `app.addons.useAssetDataCatalog`, deploys under `AddonBuilder`, publishes the `ASSET_DATA_CATALOG_ADDON` feature switch and serves the `/addon/data-catalog/*` API. Its code is in `backend/backend/handlers/addon/assetDataCatalog/`, `infra/lib/nestedStacks/addon/assetDataCatalog/` and `web/src/addons/assetDataCatalog/`.

The add-on uses the AWS Glue Data Catalog in IAM-only mode. Accounts where AWS Lake Formation permissions are enforced on the catalog are not supported.

-   [Enable](enable.md)
-   [User Guide](user-guide.md)
-   [Resources](resources.md)
-   [Uninstall](uninstall.md)
-   [CLI Commands](cli-commands.md)
-   [CLI Troubleshooting](cli-troubleshooting.md)
-   [External Producers](external-producers.md)
-   [Catalog Pipeline](catalog-pipeline.md)
-   [MCP Tools](mcp-tools.md)

## Limits for producers

A producer that writes files into asset folders meets these limits. [External Producers](external-producers.md#limits) lists them with their effect.

-   **Batching.** Uploads to an asset do not start a run each. Each asset has at most one catalog run in flight and one waiting, and every upload that lands meanwhile joins the waiting run. The first upload of a waiting run delays its launch by `launcher.batchingWindowSeconds` (60 s by default), so a stream of uploads groups into one run.
-   **Upload and key limits.** An upload request holds at most 1,000 files. An object key written directly to Amazon S3 is at most 1,024 UTF-8 bytes. A file sent through the upload API is staged under a longer key first, so its key is at most 998 UTF-8 bytes less the bucket's prefix.
-   **Concurrency.** At most `launcher.maxConcurrency` catalog runs (5 by default) hold a slot at once, and at most one of them per asset, so a busy asset cannot keep other assets waiting. A launch with no free slot waits in the queue without calling the execute-workflow function, for 30, 60, then 120 s (jittered) each time, at most 180 times; past that it goes to the launcher dead-letter queue and the reconcile sweep catalogues the asset on its next pass. See [Throughput and capacity](throughput.md).

## Other pipelines on catalogued assets

While the add-on is on, an asset that carries the Data Catalog capability does not start the GenAI metadata, 3D preview thumbnail or media preview thumbnail workflow on upload: the add-on adds `dataCatalogued` to the excluded capabilities of their upload triggers on every deploy, and turning the add-on off removes it, which re-runs the three workflow imports once on the next deploy. A manual run of those workflows on such an asset still works. The exclusion applies from the moment the asset holds the capability: files uploaded before that still start those workflows. The entry is in the add-on lane of the trigger exclusions (`infra/common/addonTriggerExclusions.ts`); see [Customizing VAMS](../../customizing-vams.md).

## Glue tables and sessions

Each table of each catalogued asset is one table in the add-on's Glue database, named from the asset's key and the table's name, so the number of Glue tables grows with the number of assets and the number of tables each declares or infers. AWS allows 200,000 tables per Glue database. The reconcile sweep logs a warning when the database holds more than 160,000 tables. Above the quota a table's registration fails with `glueTableQuotaExceeded` in the run report, and the asset records `DataCatalogTableRegistrationFailed`.

A producer that creates one asset per session (one asset for each robot run or each recording, for example) adds that session's tables each time, so it reaches the quota sooner than one that appends to a long-lived asset. Two ways to model sessions work. Folders of one asset keep the table count low (tables grow with tables per schema, not with sessions). One asset per session is queried together with a [query across assets](user-guide.md#querying-one-table-across-assets), which names the table once and reads every readable session; the table count is then sessions times tables per session, against the 200,000-table quota. Keep the number of tables a schema declares low in both. A ROS transform topic (`/tf`, `/tf_static`) adds one more table, its derived transforms table. ([#3190](https://github.com/awslabs/visual-asset-management-system/issues/3190))

## Run folders

A table the pipeline owns (extracted tables and `file_index`) changes folder only when a commit rebuilds it; new files are appended into the current folder. A superseded folder is deleted `query.maxQueryRuntimeSeconds` + 60 seconds after the swap, about 11 minutes by default, so a file unarchived after that is extracted again rather than pointed at its old parts.

A run's outputs manifest lists at most 10,000 of the objects it wrote; the rest are counted in `directWritesOmitted`.

## Partitions

AWS Glue and Amazon Athena are available in the `aws`, `aws-us-gov` and `aws-eusc` partitions. The shipped commercial templates turn the add-on on for a new installation, the GovCloud and EU Sovereign templates leave it off, and a configuration with no block for it leaves it off. Only the commercial partition is live-tested; the other two are checked by synthesizing the templates, so a deployment there is the operator's first run.

| Concern                                                     | `aws`                                                  | `aws-us-gov`                                                                                                                                                                                                                                         | `aws-eusc`                         |
| ----------------------------------------------------------- | ------------------------------------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------- |
| Athena active DML queries (queued and running)              | 200 in us-east-1, 20 elsewhere                         | 20                                                                                                                                                                                                                                                   | UNVERIFIED                         |
| Export control                                              | not applicable                                         | database names, partition values and query strings must not carry export-controlled data; asset ids and folder names appear in AWS Glue table locations                                                                                              | not applicable                     |
| Lambda event source mapping `Tags`                          | kept                                                   | removed (the add-on's mappings follow `app.govCloud.enabled`)                                                                                                                                                                                        | removed                            |
| Lambda recursive-loop detection                             | on; off for the two functions that continue themselves | not available                                                                                                                                                                                                                                        | on; off for the same two functions |
| Lambda queue concurrency cap (launcher and asset sync)      | the mapping's `ScalingConfig.MaximumConcurrency`       | UNVERIFIED; the mapping carries no `ScalingConfig` and each function's reserved concurrency holds the same cap (`launcher.maxConcurrency`, at least 5, and 5 for asset sync); the account's unreserved concurrency must stay at least 100 after both | UNVERIFIED; as in `aws-us-gov`     |
| Conditional S3 copy (`If-None-Match: *`) in the append path | supported                                              | UNVERIFIED; if absent, a commit rebuilds every table it touches                                                                                                                                                                                      | UNVERIFIED                         |
| Athena and AWS Glue VPC endpoint service names              | standard                                               | standard                                                                                                                                                                                                                                             | UNVERIFIED                         |
| Prices                                                      | published                                              | UNVERIFIED                                                                                                                                                                                                                                           | UNVERIFIED                         |

The recursive-loop guarantee in every partition is the add-on's self-provenance skip, which ends a chain of catalog writes within three to four hops. Detection is not the guard.

## Quotas and cost

| Limit                              | Value                                      | Effect                                                                                                         |
| ---------------------------------- | ------------------------------------------ | -------------------------------------------------------------------------------------------------------------- |
| Athena query string                | 262,144 bytes                              | the query compiler stops at 250,000 bytes                                                                      |
| Athena active DML queries          | 200 in us-east-1, 20 in every other Region | `query.maxConcurrentQueries` defaults to 5; the configuration check warns above 20; a `429` is a normal answer |
| AWS Glue tables per database       | 200,000                                    | see [Glue tables and sessions](#glue-tables-and-sessions)                                                      |
| AWS Glue partitions per table      | 10,000,000                                 | `file_index` holds one partition per asset                                                                     |
| Outputs manifest of one run        | 10,000 listed objects                      | the rest are counted in `directWritesOmitted`                                                                  |
| Step Functions payload and history | 256 KiB and 25,000 events                  | the pipeline passes locations, not content                                                                     |
| Lambda                             | 900 s and a 6 MB synchronous payload       | bounds extraction routing and prune invocations                                                                |
| Bulk download keys per request     | 1,500                                      | a larger request is split                                                                                      |

Athena bills $5 per TB scanned, rounded up per MB with a 10 MB minimum per query, and it bills cancelled queries. With the default cutoff of 10 GiB, one query costs at most about $0.05, and the default budget of 100 GiB scanned per user per hour bounds one user at about $0.50 per hour plus queries already running. The first million objects in the AWS Glue Data Catalog are free; each catalogued asset adds one partition and one table for each table it holds.

The add-on has no provisioned compute. Idle cost is storage: the catalog Parquet files in the asset buckets, query results for `query.resultsRetentionDays`, and the AWS Glue objects. Each catalog write costs one `GetObjectTagging` request and, unless the bucket registration turns object tagging off, one `PutObjectTagging` request, in addition to the S3 requests of the write. A commit that rebuilds a table copies each unchanged part again, so a rebuild costs in proportion to the table, and an append costs in proportion to the new parts. Every write to an asset record stamps its provenance, so the asset table stream carries more modify records than asset edits; the add-on's asset subscriber exits on a record whose capabilities are unchanged before it calls AWS Glue.

Every file and asset event of the deployment reaches the two add-on subscriber queues, whether or not any database allows the capability, because the subscriptions carry no filter; each event costs one short Lambda invocation that returns when no asset holds the capability. The restricted-partition validation decides whether the queue mappings can carry `ScalingConfig` there.

Catalog writes launch no GenAI metadata run. The GenAI pipeline, its asset summary and their workflows and triggers exclude `/.vams-catalog/schema.json`, `/.vams-catalog/tables/*` and `/.vams-catalog/ros2/*`. Other source files of a catalogued asset keep their ordinary GenAI run when that pipeline is enabled, which is a cost of that pipeline.

## Audit

Each route that answers records one audit action, with the entity type shown:

| Action                         | Route                                                                       | Entity type | Kind  |
| ------------------------------ | --------------------------------------------------------------------------- | ----------- | ----- |
| `assetDataCatalogStatusGet`    | `GET /addon/data-catalog/database/{databaseId}/assets/{assetId}/status`     | `asset`     | read  |
| `assetDataCatalogSchemaGet`    | `GET /addon/data-catalog/database/{databaseId}/assets/{assetId}/schema`     | `asset`     | read  |
| `databaseDataCatalogSchemaGet` | `GET /addon/data-catalog/database/{databaseId}/schema`                      | `database`  | read  |
| `assetDataCatalogReprocess`    | `POST /addon/data-catalog/database/{databaseId}/assets/{assetId}/reprocess` | `asset`     | write |

A reprocess records the run it queued (`pendingReprocessRunId` and `pendingReprocessSince`) and, in its details, the path, the result (`queued` or `alreadyQueued`) and the execution group. A failed request is recorded as `failed` by the request decorator, and a 401 or 403 adds nothing: the authorization record is the denial's record. The query routes record their own actions when their handlers ship.
