# Data Model

This page documents the data model used by VAMS across Amazon DynamoDB, Amazon S3, and Amazon OpenSearch. It covers table schemas with partition keys, sort keys, and global secondary indexes; S3 bucket organization and key structure; OpenSearch index mappings; and data lifecycle patterns such as archiving and versioning.

## Amazon DynamoDB Table Schemas

All Amazon DynamoDB tables use on-demand billing (PAY_PER_REQUEST), point-in-time recovery, and optional AWS KMS customer-managed key encryption. Tables with DynamoDB Streams enabled are indicated below.

### Asset Storage Table

Stores the primary record for each asset within a database.

| Attribute    | Type   | Key           |
| ------------ | ------ | ------------- |
| `databaseId` | String | Partition Key |
| `assetId`    | String | Sort Key      |

**DynamoDB Streams:** NEW_AND_OLD_IMAGES (the stream relay flags a MODIFY that changed only the change-provenance attributes, so the search and Garnet asset indexers skip it)

**Global Secondary Indexes:**

| GSI Name      | Partition Key | Sort Key     | Projection |
| ------------- | ------------- | ------------ | ---------- |
| `BucketIdGSI` | `bucketId`    | `assetId`    | Keys Only  |
| `assetIdGSI`  | `assetId`     | `databaseId` | Keys Only  |

**Common Attributes:** `assetName`, `assetType`, `description`, `isDistributable`, `tags`, `assetLocation`, `previewLocation`, `bucketId`, `createdAt`, `updatedAt`

**Change provenance:** every upload completion writes `lastChangeSource` (`upload`, or `workflowExecution` when a workflow execution wrote the files back), `lastChangeWorkflowExecutionId` (that execution's id; absent for an upload) and `lastChangeAt`; a user upload's completion also writes `lastUploadAt`, which a workflow execution's write leaves as it is. Creating or reverting to an asset version writes `lastChangeSource` `assetVersion`, a new `lastChangeAt` and the same instant as `lastAssetVersionAt`, removes `lastChangeWorkflowExecutionId` and leaves `lastUploadAt` as it is. A revert also writes `lastAssetVersionStartedAt` (the instant it began, before its first copy) and, with its closing stamp, `lastAssetVersionRevertEndedAt` (the same instant as `lastAssetVersionAt`, so the pair tells a revert's stamp from a version create's); an asset edit that changes `assetName`, `description` or `tags` writes `lastChangeSource` `assetEdit` and a new `lastChangeAt` and removes `lastChangeWorkflowExecutionId`. A write of the asset's metadata, a file's metadata or attributes, or an asset link's metadata, and an asset-link create or delete, are recorded by the compliance trigger from the tables' streams rather than by the request: `lastChangeSource` `metadataEdit` (on both linked assets for a link's metadata) or `linkChange` (on both linked assets), `lastChangeAt` the change's own instant (the stream time rounded up to the next second) and `lastChangeRecordedAt` the instant it was recorded, with `lastChangeWorkflowExecutionId` removed; the write is conditioned on the live row (an archived or deleted asset is not stamped) and on `lastChangeAt` not being later, so an older event never moves it backwards. A row a workflow execution's metadata write-back wrote carries `lastChangeWorkflowExecutionId`, and a row it deleted `deletedByWorkflowExecutionId`; the trigger records those as `lastChangeSource` `workflowExecution` with the execution's id, as the file write-back does. `lastUploadAt` and `lastAssetVersionAt` are each moved only by their own kind of change: upload completions and workflow output writes leave `lastAssetVersionAt` as it is, and asset edits, metadata writes and link changes leave both. The compliance trigger reads these attributes from the table's stream image and the row to tell a pipeline rule's own output apart from a user change, to judge an uploaded object or an object a revert copied against the later of `lastUploadAt` and `lastAssetVersionAt`, and to re-evaluate an asset when a version is created, its name, description or tags are edited, its metadata is written or one of its links is created or deleted.

### Database Storage Table

Stores database (collection) records.

| Attribute    | Type   | Key           |
| ------------ | ------ | ------------- |
| `databaseId` | String | Partition Key |

**DynamoDB Streams:** NEW_IMAGE

### Asset Versions Storage Table (V2)

Stores version records for each asset, scoped by database.

| Attribute            | Type   | Key           |
| -------------------- | ------ | ------------- |
| `databaseId:assetId` | String | Partition Key |
| `assetVersionId`     | String | Sort Key      |

**Common Attributes:** `versionAlias`, `comment`, `isArchived`, `createdAt`, `createdBy`

### Asset File Versions Storage Table (V2)

Stores file records per asset version.

| Attribute                           | Type   | Key           |
| ----------------------------------- | ------ | ------------- |
| `databaseId:assetId:assetVersionId` | String | Partition Key |
| `fileKey`                           | String | Sort Key      |

**Global Secondary Indexes:**

| GSI Name                 | Partition Key        | Sort Key | Projection |
| ------------------------ | -------------------- | -------- | ---------- |
| `databaseIdAssetIdIndex` | `databaseId:assetId` | --       | ALL        |

### Asset File Metadata Versions Storage Table

Stores metadata snapshots per asset version for point-in-time metadata recovery.

| Attribute                           | Type   | Key           |
| ----------------------------------- | ------ | ------------- |
| `databaseId:assetId:assetVersionId` | String | Partition Key |
| `type:filePath:metadataKey`         | String | Sort Key      |

**Global Secondary Indexes:**

| GSI Name                 | Partition Key        | Sort Key | Projection |
| ------------------------ | -------------------- | -------- | ---------- |
| `databaseIdAssetIdIndex` | `databaseId:assetId` | --       | ALL        |

### Asset File Version History Storage Table

Records per-version file change provenance (who created a version and how): one row per version and per delete marker of an asset file. Populated as new file versions are created; a version that predates the table gets its row from the upgrade step `fileVersionHistoryBackfill` (`resolvedBy: upgradeBackfill`). A version the API finds without a row shows the change source its own object metadata names, else `direct`.

| Attribute                     | Type   | Key           |
| ----------------------------- | ------ | ------------- |
| `databaseId:assetId:filePath` | String | Partition Key |
| `versionId`                   | String | Sort Key      |

**Global Secondary Indexes:**

| GSI Name                   | Partition Key               | Sort Key                      | Projection |
| -------------------------- | --------------------------- | ----------------------------- | ---------- |
| `DatabaseIdAssetIdIndex`   | `databaseId:assetId`        | `versionId`                   | ALL        |
| `WorkflowExecutionIdIndex` | `changeWorkflowExecutionId` | `databaseId:assetId:filePath` | ALL        |

The `WorkflowExecutionIdIndex` is sparse: only versions produced by a workflow execution carry `changeWorkflowExecutionId`, so direct uploads and other change sources are absent from the index. It resolves which asset file versions a given workflow execution produced.

A row that bucket sync writes also names its ingest path in `ingestPath` (`static` for the function of one configured bucket, `runtime` for the shared function of the buckets registered at run time), so a version that arrived on one path is not processed again on the other while a registration moves between them. Provenance reaches this table through Amazon S3 object metadata. An action that creates a new file version stamps the provenance onto the Amazon S3 object as `vams-change*` object metadata, and the `sqsBucketSync` function reads that metadata on ingest and writes the record. A record the upgrade step `assetLocationFileToFolder` moved onto a relocated copy (a `move`) keeps its provenance and also carries `relocatedBy: fileRelocate`; for a source version that had no record, the step writes one with `changeSource` `fileRelocate`. Archive operations create a delete marker, which carries no object metadata, so the archive handler writes that provenance directly, a move or rename writes it for the marker it leaves at the source (`fileMove`, `fileRename`), and a workflow output that replaces a file's preview companion of another extension writes it with the output's change source (`workflowExecution`, with the workflow and execution ids). An upload through the API does not replace a preview of another extension: both stay current. `sqsBucketSync` records a delete marker made straight in Amazon S3 as `direct`, with a write conditional on no row being there, so the row VAMS writes for its own marker is never replaced. A folder import records every version of each imported key (`resolvedBy: import`), not only the current one.

### Asset History Storage Table

Records asset lifecycle operations (create, edit, archive, unarchive, permanent delete), one record per operation, queried newest first. Records are permanent: they survive asset permanent deletion, and an asset recreated with the same asset ID continues the same history partition.

| Attribute            | Type   | Key           |
| -------------------- | ------ | ------------- |
| `databaseId:assetId` | String | Partition Key |
| `historyRecordId`    | String | Sort Key      |

The sort key is `{recordDate}#{suffix}` (ISO-8601 UTC timestamp plus a uniqueness suffix), so records sort chronologically. Each record carries `recordDate`, `changeSource` (`create`, `createDirect`, `edit`, `archive`, `unarchive`, `unarchiveDirect`, `permanentDelete` — the `*Direct` variants mark changes originated from S3 bucket-sync ingestion), `changeUserId`, and `assetSnapshot`, an open-schema map of the asset fields as they stood after the operation (`assetName`, `description`, `isDistributable`, `tags`, `bucketId`, `assetLocationKey`, and `archivedReason`/`unarchivedReason` when applicable). Records backfilled by the deployment data migration carry `migratedRecord: true`.

### Sync Tracking Outbound Storage Table

Records outbound synchronizations of VAMS objects to external systems (for example, Physna and the Garnet Framework), one append-only record per sync attempt, queried newest first. Written best-effort by the addon sync handlers; the object data itself is not stored.

| Attribute      | Type   | Key           |
| -------------- | ------ | ------------- |
| `objectId`     | String | Partition Key |
| `syncRecordId` | String | Sort Key      |

The partition key is the hierarchical object identifier by `objectType`: `databaseId` (database), `databaseId:assetId` (asset), or `databaseId:assetId:/filePath` (assetFile). The sort key is `{recordDate}#{suffix}` (ISO-8601 UTC timestamp plus a uniqueness suffix), so records sort chronologically. Each record carries `objectType` (`database`, `asset`, `assetFile`), `systemType` and `systemUniqueId` (open-text identifiers of the target system — each sync handler defines its own system type constant, e.g. `physna`, `garnetFramework`), `action` (`create`, `modify`, `delete`), `syncStatus` (`pending`, `success`, `failed`, `skipped`), `errorMessage` (failed records), `s3VersionId` (assetFile records when known), `syncSystemEntityId` (the target system's own ID for the object when the sync response provides one), and `recordDate`.

**Global Secondary Indexes:**

| GSI Name              | Partition Key                          | Sort Key       | Projection |
| --------------------- | -------------------------------------- | -------------- | ---------- |
| `DatabaseIdIndex`     | `databaseId`                           | `syncRecordId` | ALL        |
| `DatabaseSystemIndex` | `databaseId:systemType:systemUniqueId` | `syncRecordId` | ALL        |
| `SystemIndex`         | `systemType:systemUniqueId`            | `syncRecordId` | ALL        |

### Asset Uploads Storage Table

Tracks in-progress file uploads. Each record carries `expiresAt` (epoch seconds; 7 days after an upload is initialized, 1 day for a workflow output upload), and the table's DynamoDB time to live on `expiresAt` removes a record after it expires.

| Attribute  | Type   | Key           |
| ---------- | ------ | ------------- |
| `uploadId` | String | Partition Key |
| `assetId`  | String | Sort Key      |

**Global Secondary Indexes:**

| GSI Name        | Partition Key | Sort Key    | Projection |
| --------------- | ------------- | ----------- | ---------- |
| `AssetIdGSI`    | `assetId`     | `uploadId`  | Keys Only  |
| `DatabaseIdGSI` | `databaseId`  | `uploadId`  | Keys Only  |
| `UserIdGSI`     | `UserId`      | `createdAt` | Keys Only  |

### Database Metadata Storage Table (V2)

Stores metadata key-value pairs at the database level.

| Attribute     | Type   | Key           |
| ------------- | ------ | ------------- |
| `metadataKey` | String | Partition Key |
| `databaseId`  | String | Sort Key      |

**DynamoDB Streams:** NEW_IMAGE

**Global Secondary Indexes:**

| GSI Name          | Partition Key | Sort Key      | Projection |
| ----------------- | ------------- | ------------- | ---------- |
| `DatabaseIdIndex` | `databaseId`  | `metadataKey` | ALL        |

### Asset File Metadata Storage Table (V2)

Stores metadata key-value pairs at the file level within an asset.

| Attribute                     | Type   | Key           |
| ----------------------------- | ------ | ------------- |
| `metadataKey`                 | String | Partition Key |
| `databaseId:assetId:filePath` | String | Sort Key      |

**DynamoDB Streams:** NEW_IMAGE

**Global Secondary Indexes:**

| GSI Name                         | Partition Key                 | Sort Key      | Projection |
| -------------------------------- | ----------------------------- | ------------- | ---------- |
| `DatabaseIdAssetIdFilePathIndex` | `databaseId:assetId:filePath` | `metadataKey` | ALL        |
| `DatabaseIdAssetIdIndex`         | `databaseId:assetId`          | `metadataKey` | ALL        |

### File Attribute Storage Table (V2)

Stores system-generated file attributes (distinct from user-defined metadata).

| Attribute                     | Type   | Key           |
| ----------------------------- | ------ | ------------- |
| `attributeKey`                | String | Partition Key |
| `databaseId:assetId:filePath` | String | Sort Key      |

**DynamoDB Streams:** NEW_IMAGE

**Global Secondary Indexes:**

| GSI Name                         | Partition Key                 | Sort Key       | Projection |
| -------------------------------- | ----------------------------- | -------------- | ---------- |
| `DatabaseIdAssetIdFilePathIndex` | `databaseId:assetId:filePath` | `attributeKey` | ALL        |
| `DatabaseIdAssetIdIndex`         | `databaseId:assetId`          | `attributeKey` | ALL        |

### Jobs Storage Table

Stores one item per job of the core Jobs framework (`JobsStorageTable`, built in the second storage nested stack). The record is small; large or kind-private data stays in the table or bucket of the kind.

| Attribute                                                                | Type              | Key                              | Notes                                                                                                                                                                                                                                                                            |
| ------------------------------------------------------------------------ | ----------------- | -------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `jobId`                                                                  | String            | Partition Key                    | 26 characters, time-sortable, opaque                                                                                                                                                                                                                                             |
| `kind`, `kindVersion`                                                    | String, Number    |                                  | `core.*`, `addon.*` or `custom.*`, and the version of the kind that wrote the row                                                                                                                                                                                                |
| `ownerUserId`                                                            | String            | `ByOwnerIndex` partition key     | The authenticated user who created the job; sort key `jobId`, so a user's jobs list newest first                                                                                                                                                                                 |
| `ownerOpenKey`                                                           | String            | `ByOwnerOpenIndex` partition key | `ownerUserId#kind`, present only while the job is open and removed in the write that ends it; a sparse, keys-only index that counts open jobs for the cap                                                                                                                        |
| `version`                                                                | Number            |                                  | Counts writes of the job's state and content; a state write is conditional on the version it read                                                                                                                                                                                |
| `scopeKey`, `databaseId`, `assetId`                                      | String            | `ByScopeIndex` partition key     | `databaseId#assetId` for an asset job, `databaseId#` for a database job (all of a database's database-level jobs share one index partition, fine at the documented rates; do not point a high-rate kind at a database scope); absent on a deployment-level job; sort key `jobId` |
| `state`, `stateReason`                                                   | String            |                                  | `QUEUED`, `RUNNING`, `SUCCEEDED`, `FAILED`, `CANCELLED` or `EXPIRED`; a generic reason code. Every write is conditional                                                                                                                                                          |
| `createdAt`, `updatedAt`, `reconciledAt`, `endedAt`, `cancelRequestedAt` | Number            |                                  | Epoch seconds                                                                                                                                                                                                                                                                    |
| `expiresAt`                                                              | Number            |                                  | Time to live: 30 days after creation while open, then the end time plus the retention of the kind (1 to 90 days)                                                                                                                                                                 |
| `paramsJson`, `progress`, `outputs`                                      | String, Map, List |                                  | The redacted params (at most 4 KB), a small progress object and up to 20 output references                                                                                                                                                                                       |
| `backendRef`                                                             | Map               |                                  | The reference to the run in its backend; never returned by the API                                                                                                                                                                                                               |

### Vector Embeddings Storage Table

Stores one item per embedded file version, plus one item per segment (a video time window or a text chunk) a run published for that version, written only by the vector indexer in the search stack. The table exists in every deployment; its vector index exists only while `app.vectorSearch.enabled` is true.

| Attribute                                                                                                | Type           | Key           | Notes                                                                                                                                                                                                                                                                                                                                                                                                                            |
| -------------------------------------------------------------------------------------------------------- | -------------- | ------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `databaseId:assetId`                                                                                     | String         | Partition Key | Composite key, so one query covers every item of an asset                                                                                                                                                                                                                                                                                                                                                                        |
| `fileVersionKey`                                                                                         | String         | Sort Key      | `<key path>#<versionId>` on a whole-file item, `<key path>#<versionId>#<segmentKey>` on a segment item — the file path, hash-bounded so the value stays within the 1,024-byte sort-key limit, then `#` and the S3 version id (`null` on unversioned buckets), then the segment's fixed-width key; `begins_with` on `<key path>#` groups one file's items across versions and on `<key path>#<versionId>#` one version's segments |
| `databaseId`, `isLatest`, `isArchived`, `fileClass`, `fileExt`, `embeddingModelId`, `segmentKind`        | String         |               | Inline-filter attributes of the vector index. Every item writes all seven — `isLatest`/`isArchived` as `"true"`/`"false"`, `fileExt` as `none` when the file has no extension, `segmentKind` as `none` on a whole-file item and `videoTime` or `textChunk` on a segment — because the index filters by equality only                                                                                                             |
| `assetId`, `filePath`, `versionId`, `contentType`, `indexedAt`, `previewFileKey`                         | String         |               | Projected into the index for display and joins; `indexedAt` is ISO-8601                                                                                                                                                                                                                                                                                                                                                          |
| `segmentKey`, `segmentLabel`                                                                             | String         |               | Projected into the index; empty on a whole-file item. A segment's key is `t` and its start millisecond (`t0000083456`) or `c` and its chunk index (`c000012`); the label is its display form (`00:01:23.456–00:01:33.456`, `chunk 12/200 · page 7`)                                                                                                                                                                              |
| `fileSize`                                                                                               | Number         |               | Projected into the index                                                                                                                                                                                                                                                                                                                                                                                                         |
| `segmentStartMs`, `segmentEndMs`                                                                         | Number         |               | Projected into the index; the time window of a `videoTime` segment, `null` otherwise                                                                                                                                                                                                                                                                                                                                             |
| `sourceModalities`                                                                                       | List of String |               | Projected into the index; which parts of the embedded text contributed (see [Vector search](../concepts/vector-search.md#what-is-embedded))                                                                                                                                                                                                                                                                                      |
| `embedding`                                                                                              | List of Number |               | The vector, rounded to nine significant digits; indexed, never returned by a search                                                                                                                                                                                                                                                                                                                                              |
| `embeddingDimensions`, `segmentCount`                                                                    | Number         |               | Stored on the item only; `segmentCount` is the number of segments the producing run set out to publish for the file version (the planned window count or the chunk count, carried by the whole-file item and every segment item alike; `0` for a run without segments)                                                                                                                                                           |
| `sourceText`, `contentEtag`, `bucketId`, `analysisModelId`, `pipelineExecutionId`, `workflowExecutionId` | String         |               | Stored on the item only; `sourceText` holds at most 8,000 characters of the embedded text, as the pipeline's Amazon Bedrock guardrail returned it (masked entities are type tokens)                                                                                                                                                                                                                                              |

**Vector index:** `vec-<embedding model slug>-<dimensions>` on `embedding`, `COSINE` distance, `INCLUDE` projection of the identity, filter, segment, and display attributes above. The seven filter attributes are fixed when the index is created. The index name is derived from `app.pipelines.useSystemGenAiMetadata.bedrockModels.embeddingModelId` and `embeddingDimensions`, so a model change creates a new index and the existing items are cleared and re-embedded rather than migrated. No DynamoDB Streams, TTL, or global secondary indexes.

### Metadata Schema Storage Table (V2)

Defines metadata schemas that govern which metadata keys are expected for a given entity type.

| Attribute                       | Type   | Key           |
| ------------------------------- | ------ | ------------- |
| `metadataSchemaId`              | String | Partition Key |
| `databaseId:metadataEntityType` | String | Sort Key      |

**Global Secondary Indexes:**

| GSI Name                            | Partition Key                   | Sort Key           | Projection |
| ----------------------------------- | ------------------------------- | ------------------ | ---------- |
| `DatabaseIdMetadataEntityTypeIndex` | `databaseId:metadataEntityType` | `metadataSchemaId` | ALL        |
| `MetadataEntityTypeIndex`           | `metadataEntityType`            | `metadataSchemaId` | ALL        |
| `DatabaseIdIndex`                   | `databaseId`                    | `metadataSchemaId` | ALL        |

### Asset Links Storage Table (V2)

Stores directional relationships between assets (parent, child, related).

| Attribute     | Type   | Key           |
| ------------- | ------ | ------------- |
| `assetLinkId` | String | Partition Key |

**DynamoDB Streams:** NEW_IMAGE

**Global Secondary Indexes:**

| GSI Name       | Partition Key                     | Sort Key                          | Projection |
| -------------- | --------------------------------- | --------------------------------- | ---------- |
| `fromAssetGSI` | `fromAssetDatabaseId:fromAssetId` | `toAssetDatabaseId:toAssetId`     | Keys Only  |
| `toAssetGSI`   | `toAssetDatabaseId:toAssetId`     | `fromAssetDatabaseId:fromAssetId` | Keys Only  |

### Asset Links Metadata Storage Table

Stores metadata attached to asset relationships.

| Attribute     | Type   | Key           |
| ------------- | ------ | ------------- |
| `assetLinkId` | String | Partition Key |
| `metadataKey` | String | Sort Key      |

**DynamoDB Streams:** NEW_IMAGE

### Pipeline Storage Table (legacy)

Stores pipeline definitions scoped to a database. Retained as the migration source for the V2 pipeline table.

| Attribute    | Type   | Key           |
| ------------ | ------ | ------------- |
| `databaseId` | String | Partition Key |
| `pipelineId` | String | Sort Key      |

### Workflow Storage Table (legacy)

Stores workflow definitions scoped to a database. Retained as the migration source for the V2 workflow table.

| Attribute    | Type   | Key           |
| ------------ | ------ | ------------- |
| `databaseId` | String | Partition Key |
| `workflowId` | String | Sort Key      |

### Workflow Executions Storage Table (legacy)

Stores individual workflow execution records. Retained as the migration source for the V2 execution tables.

| Attribute            | Type   | Key           |
| -------------------- | ------ | ------------- |
| `databaseId:assetId` | String | Partition Key |
| `executionId`        | String | Sort Key      |

**Local Secondary Indexes:**

| LSI Name      | Sort Key                        |
| ------------- | ------------------------------- |
| `WorkflowLSI` | `workflowDatabaseId:workflowId` |

**Global Secondary Indexes:**

| GSI Name         | Partition Key                   | Sort Key      | Projection |
| ---------------- | ------------------------------- | ------------- | ---------- |
| `WorkflowGSI`    | `workflowDatabaseId:workflowId` | `executionId` | Keys Only  |
| `ExecutionIdGSI` | `workflowId`                    | `executionId` | Keys Only  |

### Pipeline Storage Table (V2)

Stores pipeline definitions scoped to a database. The `(databaseId, pipelineId)` composite key keeps a pipeline unique even when its id is overridden to a known value.

| Attribute    | Type   | Key           |
| ------------ | ------ | ------------- |
| `databaseId` | String | Partition Key |
| `pipelineId` | String | Sort Key      |

**Global Secondary Indexes:**

| GSI Name                 | Partition Key         | Sort Key       | Projection | Purpose                                          |
| ------------------------ | --------------------- | -------------- | ---------- | ------------------------------------------------ |
| `PipelinesByDatabaseGSI` | `databaseId`          | `dateModified` | ALL        | List a database's pipelines newest-first         |
| `PipelinesByCategoryGSI` | `databaseId:category` | `pipelineId`   | ALL        | List a database's pipelines within a category    |
| `PipelinesByDateGSI`     | `allListPartition`    | `dateModified` | ALL        | Global (cross-database) pipeline list as a query |

The `allListPartition` attribute holds the constant value `pipeline` on every row, so the global "all pipelines" list resolves as a single newest-first query instead of a table scan.

Every row also carries `isSystem` (Boolean). The `vamsSchema` importer writes `true` for a pipeline it registers from a bundle that declares it; the API never writes the attribute, and a row without it reads as `false`.

### Workflow Storage Table (V2)

Stores workflow definitions scoped to a database.

| Attribute    | Type   | Key           |
| ------------ | ------ | ------------- |
| `databaseId` | String | Partition Key |
| `workflowId` | String | Sort Key      |

**Global Secondary Indexes:**

| GSI Name                 | Partition Key         | Sort Key       | Projection | Purpose                                          |
| ------------------------ | --------------------- | -------------- | ---------- | ------------------------------------------------ |
| `WorkflowsByDatabaseGSI` | `databaseId`          | `dateModified` | ALL        | List a database's workflows newest-first         |
| `WorkflowsByCategoryGSI` | `databaseId:category` | `workflowId`   | ALL        | List a database's workflows within a category    |
| `WorkflowsByDateGSI`     | `allListPartition`    | `dateModified` | ALL        | Global (cross-database) workflow list as a query |

The `allListPartition` attribute holds the constant value `workflow` on every row.

Every row also carries `isSystem` (Boolean). The `vamsSchema` importer writes `true` for a workflow it registers from a bundle that declares it; the API never writes the attribute, and a row without it reads as `false`.

### Workflow Triggers Storage Table

Stores the triggers that auto-launch a workflow. A workflow may carry several triggers of one type, each
with its own input-file filters and default templates.

| Attribute                       | Type   | Key           | Notes                                                                                                                                                                                                           |
| ------------------------------- | ------ | ------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `workflowDatabaseId:workflowId` | String | Partition Key | Composite key matching the workflow table                                                                                                                                                                       |
| `triggerType`                   | String | Sort Key      | The trigger's key: the bare type (`fileUpload`) for a workflow's first trigger of that type, or `<type>#<triggerId>` for an additional one                                                                      |
| `triggerBaseType`               | String |               | The bare type, always unsuffixed. The by-type index partitions on this                                                                                                                                          |
| `triggerId`                     | String |               | Distinguishes several triggers of one type; empty for the first trigger of a type                                                                                                                               |
| `triggerConfig`                 | Map    |               | For `fileUpload`: `inputFileFilters` plus `defaultTemplateIds` keyed by `<pipelineDatabaseId>:<pipelineId>`, and optionally `excludeAssetCapabilities` (capability ids, at most 16; stored only when not empty) |
| `enabled`                       | Bool   |               | A disabled trigger never fires                                                                                                                                                                                  |

**Global Secondary Indexes:**

| GSI Name                | Partition Key     | Sort Key                        | Projection | Purpose                                                        |
| ----------------------- | ----------------- | ------------------------------- | ---------- | -------------------------------------------------------------- |
| `TriggersByBaseTypeGSI` | `triggerBaseType` | `workflowDatabaseId:workflowId` | ALL        | Find every workflow with a trigger of a type, without scanning |

The index partitions on `triggerBaseType` rather than on the sort key because the upload dispatcher looks
a type up by exact match: a suffixed value would place each additional trigger in its own partition, and
that trigger would sit in the table without ever firing.

### Workflow Executions Storage Table (V2)

Stores the main workflow execution record. Executions are workflow-keyed; asset and database linkage lives in the workflow/pipeline input tables.

| Attribute                       | Type   | Key           |
| ------------------------------- | ------ | ------------- |
| `workflowExecutionId`           | String | Partition Key |
| `workflowDatabaseId:workflowId` | String | Sort Key      |

**Global Secondary Indexes:**

| GSI Name                          | Partition Key                   | Sort Key             | Projection | Purpose                                                 |
| --------------------------------- | ------------------------------- | -------------------- | ---------- | ------------------------------------------------------- |
| `WorkflowExecutionsByWorkflowGSI` | `workflowDatabaseId:workflowId` | `executionStartDate` | ALL        | List a workflow's executions newest-first               |
| `WorkflowExecutionsByGroupGSI`    | `executionGroupId`              | `executionStartDate` | ALL        | Enumerate a group's executions (sparse; abort-by-group) |
| `WorkflowExecutionsByDateGSI`     | `allListPartition`              | `executionStartDate` | ALL        | Global executions list as a newest-first query          |

The `allListPartition` attribute holds the constant value `execution` on every row, so the global executions list resolves as a single newest-first query bounded by an `executionStartDate` key condition (default 90-day recency window) rather than an unordered scan that could drop recent executions off the first page. `WorkflowExecutionsByGroupGSI` is sparse — only grouped executions carry `executionGroupId`.

An execution migrated from a release before the workflow overhaul may carry `startDateEstimated`. Those rows never started and recorded no start instant, so their `executionStartDate` is derived from the creation date of the workflow they referenced (a bound the execution cannot predate) to keep them in the date-ordered indexes. `startDateEstimated = true` marks the date as derived rather than recorded; a row without the attribute carries the start date its run reported.

The per-pipeline and per-input execution detail records live in supporting tables (`PipelineExecutionsStorageTable`, `PipelineExecutionInput*`/`Output*StorageTable`, `PipelineExecutionLogsStorageTable`, `WorkflowExecutionInputsStorageTable`, `WorkflowExecutionConfigurationStorageTable`), all keyed by `pipelineExecutionId` or `workflowExecutionId`. See [AWS Resources Inventory](aws-resources.md#workflow-execution-tables-v2-data-model) for the full table and index list.

#### What an execution stores

An execution is a snapshot as much as a status record: templates, tag schemas and pipeline configuration
can all change or be archived after a run finishes, so each run records what it was actually built from
rather than pointing at definitions that may since have moved.

**Main row** (`WorkflowExecutionsStorageTableV2`) — identity and status only: `executionStatus`,
`executionStartDate` / `executionStopDate`, `triggerType`, `triggeredByUserId`, `executionGroupId`,
`executionError`, the full `executionLog`, the Step Functions ARNs, `lastSfnSyncCheckDate` (which
bounds how often a status read polls Step Functions), and `isSystem` (the launched workflow's flag,
copied at launch; the execution lists hide `true` rows by default, and a row written before the flag
existed has no attribute and is listed as a user run). Deliberately carries no output-target or
configuration fields — those live on the configuration rows below, so a status list never pays to read
them.

A `SKIPPED` main row records the `fileUpload` trigger launches a concurrency lock refused, or that were
refused because the workflow's state machine could not be brought up to date. For a lock refusal its id
is a uuid5 of the lock key and the blocking execution's id, so every refusal by one blocking execution on
one lock lands on the same record. For a redeploy refusal (`skipScope` `deployment`, no blocking
execution) it is a uuid5 of the workflow, the launch's input assets and a hash of the refusal's message,
so the refusals of one workflow into one asset for one reason land on the same record. Each refusal writes the record's configuration row first (the trigger's
output target and its `pipelineExecutionParameters`, which a re-run replays; kept from the first
refusal), then its workflow-input rows (the refused launches' files, for the first 100 refusals), and
last the main row, with one `UpdateItem` that sets the identity fields only if absent and adds one to
`skippedLaunchCount`. The main row also carries `lastSkippedDate`, `skipScope`, `skipReason` and
`blockingExecutionId`, and has no ARNs; the record has no pipeline or lock rows. Rows written before skip
records existed carry none of these attributes and read as not skipped.

**Workflow configuration row** (`WorkflowExecutionConfigurationStorageTable`, `recordType` =
`configuration`) — the run's workflow-level inputs:

| Attribute                                                 | What it records                                                                                                                                                                                                        |
| --------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `specifiedPipelinesSnapshot`                              | The ordered pipeline references the workflow held at launch, so a later edit to the workflow does not rewrite history                                                                                                  |
| `inputMetadata` / `inputMetadataTruncated`                | The grouped input-metadata envelope handed to the pipelines (truncated inline when oversized)                                                                                                                          |
| `outputLocationType`, `outputAssetId`, `outputDatabaseId` | Where the run wrote: `asset` with a destination, or `none` for a results-only run                                                                                                                                      |
| `outputTypes`                                             | The output kinds the run produced (`File`, `Metadata`, `Result`, in that order), written at completion and at failure. Absent on a row recorded before the attribute existed, which the read paths report as `[]`      |
| `outputFileBaseExecutionPathExtension`                    | The **resolved** output path prefix (template tags already substituted), so a re-run reproduces the same layout rather than re-resolving per-run tags                                                                  |
| `inputMetadataDatabaseId` / `inputMetadataFileS3Key`      | Provenance of the metadata source. `inputMetadataDatabaseId` is the single database the caller **named**, populated only for a run with no input files                                                                 |
| `metadataSourceDatabases` / `metadataSourceAssets`        | Every database the run actually captured metadata from, and the assets named purely as metadata sources — the read paths gate access on the databases listed here, and a re-run reconstructs the same source selection |
| `outputDatabaseId:outputAssetId`                          | Composite index key backing the by-output-asset GSI below. Written only when the run targets an asset                                                                                                                  |

This row also carries the index that answers "which executions wrote to this asset?":

| GSI Name                             | Partition Key                    | Sort Key             | Projection | Purpose                                                   |
| ------------------------------------ | -------------------------------- | -------------------- | ---------- | --------------------------------------------------------- |
| `WorkflowExecConfigByOutputAssetGSI` | `outputDatabaseId:outputAssetId` | `executionStartDate` | ALL        | List executions whose **output** target was a given asset |

An asset's execution history is the union of two queries: the executions that consumed the asset as an
input (via `WorkflowExecutionInputsStorageTable`) and the executions that wrote to it as an output (via
this GSI). Without the second, a run that produced a file in an asset without reading anything from it —
the normal case for a conversion writing into a different asset — would not appear in that asset's history.

The GSI is **sparse**: the `outputDatabaseId:outputAssetId` attribute is written only when
`outputLocationType` is `asset` and both ids are present, so results-only runs stay out of the index
entirely rather than crowding it. Because a DynamoDB item missing the partition attribute is absent from
the index altogether, every path that writes a configuration row — including data migration — has to set
the attribute, or those executions silently vanish from the by-output-asset listing.

**Per-pipeline configuration row** (`PipelineExecutionInputConfigurationStorageTable`, `recordType` =
`configuration`) — one per pipeline step, recording the settings and configuration that step ran under:

| Attribute                                                 | What it records                                                                                                                                                                                            |
| --------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `inputConfiguration` / `inputConfigurationTruncated`      | The final rendered configuration body actually sent to the pipeline. The complete body is the per-execution S3 file at `inputConfigurationFileS3Key`; the inline copy is truncated to fit the item         |
| `configFormat`                                            | Format of that body (`json`, `yaml`, `openjd`, `xml`, `raw`), so a viewer highlights it correctly                                                                                                          |
| `templateId`, `templateSchemaVersion`, `tagSchemaVersion` | The template and schema versions resolved at run time — the run stays readable after the template changes or is archived                                                                                   |
| `templateTags`                                            | The resolved dynamic tag values passed (for example a prompt entered on the execute screen)                                                                                                                |
| `customTemplateOverrideUsed` / `customTemplateOverride`   | Whether a caller supplied a one-off configuration body, and the RAW pre-render body when they did — a template-less override run has no `templateId` to re-resolve, so a re-run needs this to reproduce it |
| `effectiveSystemConfig`                                   | **The systemConfig this step actually ran under**: the pipeline's own `systemConfig` merged with the chosen template's `overrides`. Only knowable at execute time, because the template is chosen per run  |
| `templateOverrides`                                       | Just the keys that template overrode, so a reader can see _why_ the effective config differs from the pipeline's own (for example a template raising `inputFileArity` from `none` to `one`)                |

`effectiveSystemConfig` is what makes a finished execution self-describing: without it the stored run
names its template but not the `inputFileArity` / `assetScope` / `metadataInputs` / `inputFileFilters`
that were enforced. Both fields are absent on runs recorded before they were captured, so readers treat
a missing value as "not recorded" rather than as empty settings.

**Input and output rows** — the two input tables record the same selected files at different scopes, and
only one of them pins a version:

-   `WorkflowExecutionInputsStorageTable` is the run-wide, asset-scoped source of truth. Each row carries
    the locator (`databaseId`, `assetId`, `inputAssetFileKey`) plus `s3Bucket` and `assetRootS3Key` — the
    bucket and bucket-relative asset-root prefix of _that file's own_ asset, stored per file because a
    single run can read files from several assets in different buckets — and the concrete S3 `versionId`
    the run read (empty for a folder or whole-asset selection, which has no single version). Capturing the
    version is what makes the history show the exact bytes used rather than the time-relative "latest".
    The sort key is `databaseId:assetId:inputAssetFileKey` with `#versionId` appended when the run
    resolved a version, so a run that reads two versions of one file records one row per version. A row
    that carries the key without the version suffix reads the same way.
    `versionPinned` records whether the caller named that version at launch (`true`) or the run resolved
    the file's current version (`false`). A `fileUpload` trigger launch (`SYSTEM_USER`) names the
    uploaded version so the run reads it, but records `false`: nobody chose that version. A re-run reads a pinned version again and takes the current
    version of every other file. A row with no `versionPinned` re-runs on the
    current version. The attribute is internal and is not returned by the execution APIs.
-   `PipelineExecutionInputFilesStorageTable` narrows the same selection to one pipeline step. Its rows
    carry only the `databaseId` / `assetId` / `inputAssetFileKey` locator and the owning
    `workflowExecutionId`; there is no `versionId` attribute, because the version for a given file is
    already pinned once per run on the workflow-inputs row.

`PipelineExecutionOutputFilesStorageTable` records each produced file with its `fileType` (`file` or
`preview`), `relativeFilePath`, `s3Bucket`, `s3Key`, `s3VersionId` (the staging copy's version), `assetFileVersionId` (the asset file's version, when known), size and content type; `Output*Metadata`
and `Output*Results` records carry metadata written back to the asset and results text from a results-only
run. `PipelineExecutionLogsStorageTable` holds the per-step result and error logs.

The same output-files table also holds each run's **ingest ledger**, under the partition
`ingest#{workflowExecutionId}` rather than a `pipelineExecutionId`, so no output listing reads it. The
end-state step writes one row per output it hands to ingestion (`ingestState` `moving`, then `ingested`),
which lets a retried step record outputs an earlier attempt already moved into the asset. An output over
1 GiB handed to the large object copy engine is `engine-copying` with its copy job's id (`engineJobId`)
until the run's finalize step reads the job's outcome: `ingested` when the copy landed, the row removed
when it did not. A `moving` row whose attempt stopped is taken over after 20 minutes; an `engine-copying`
row is never taken over or handed to ingestion again. Permanently deleting an execution deletes the
partition.

### Workflow Execution Locks Storage Table

Holds one row per lock a running execution took under its workflow's `concurrencyRestriction`: `perAsset`, `perInputFile`, or `perInputFileVersion`. A launch writes its rows with conditional puts before the state machine starts; the execution's release deletes them, conditional on the holder, when it ends. The time-to-live attribute covers a release that never ran. A system pipeline launch that asks for one of N concurrency slots of its workflow also holds one slot row, `{workflowDatabaseId}:{workflowId}|systemSlot|{n}` (`lockScope` `systemSlot`), for the run's whole life; at most N such runs of the workflow hold one at a time.

| Attribute             | Type   | Key           | Notes                                                                                                                  |
| --------------------- | ------ | ------------- | ---------------------------------------------------------------------------------------------------------------------- |
| `lockKey`             | String | Partition Key | `{workflowDatabaseId}:{workflowId}\|{lockScope}\|{scopeKey}`: the asset, the file, or the file version the lock covers |
| `workflowExecutionId` | String |               | The execution holding the lock; partition key of `WorkflowExecutionLocksByHolderGSI`                                   |
| `lockScope`           | String |               | `asset`, `assetFile`, or `assetFileVersion`: the restriction the row was taken under; `systemSlot` for a slot row      |
| `acquiredAt`          | String |               | ISO-8601 acquisition time                                                                                              |
| `expiresAt`           | Number |               | Epoch seconds; the table's time-to-live attribute, so a lock whose release never ran expires on its own                |

`scopeKey` is `{databaseId}:{assetId}` for an asset, `{databaseId}:{assetId}:{inputAssetFileKey}` for a file (the file's full key in its asset bucket, as the workflow execution inputs table stores it), and that followed by `#{versionId}` for a file version (empty on an unversioned bucket and for a folder or whole-asset selection).

| Index                               | Partition Key         | Sort Key | Projection |
| ----------------------------------- | --------------------- | -------- | ---------- |
| `WorkflowExecutionLocksByHolderGSI` | `workflowExecutionId` | --       | KEYS_ONLY  |

The holder index lets a release find every row an execution holds, including rows its input rows cannot rebuild: two versions of one file selected together, or a workflow whose restriction was edited while the run was going. No DynamoDB Streams.

### Compliance Tables

Compliance deploys unconditionally. Schemas are versioned (`internalVersion`); asset state records a bound
asset's latest verdict and the newest evaluation of it (`lastEvaluationId` / `lastEvaluatedAt`, written
when an evaluation starts and again when it completes); evaluations are per run; cascades gate
downstream re-evaluation on approval; the audit table is the compliance event trail.

| Table                            | Partition Key  | Sort Key          |
| -------------------------------- | -------------- | ----------------- |
| ComplianceSchemaStorageTable     | `schemaName`   | `internalVersion` |
| ComplianceAssetStateStorageTable | `databaseId`   | `assetId`         |
| ComplianceEvaluationStorageTable | `evaluationId` | --                |
| ComplianceCascadeStorageTable    | `cascadeId`    | --                |
| ComplianceAuditStorageTable      | `entryId`      | --                |

**Global Secondary Indexes:**

| Table                            | GSI Name                 | Partition Key        | Sort Key          | Purpose                                                                                                                                                                           |
| -------------------------------- | ------------------------ | -------------------- | ----------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| ComplianceSchemaStorageTable     | `DatabaseIdIndex`        | `databaseId`         | `schemaName`      | List a database's schemas                                                                                                                                                         |
| ComplianceSchemaStorageTable     | `LatestVersionIndex`     | `latestVersion`      | `schemaName`      | The latest version of each schema, by name (sparse; the paged schema listing)                                                                                                     |
| ComplianceAssetStateStorageTable | `SchemaNameIndex`        | `schemaName`         | `complianceState` | List a schema's assets by state (sweep, schema-deletion check)                                                                                                                    |
| ComplianceAssetStateStorageTable | `ComplianceStateIndex`   | `complianceState`    | `databaseId`      | Assets in one state across databases or in one database, paged (quarantine list, overview state filter and per-state counts)                                                      |
| ComplianceAssetStateStorageTable | `DatabaseAssetNameIndex` | `databaseId`         | `assetNameSort`   | A database's assets by name (overview `sort=name`)                                                                                                                                |
| ComplianceEvaluationStorageTable | `AssetIndex`             | `databaseId:assetId` | `evaluatedAt`     | An asset's evaluations, newest first                                                                                                                                              |
| ComplianceEvaluationStorageTable | `ExecutionIdIndex`       | `executionId`        | --                | Resolve the evaluation a pipeline-rule workflow run belongs to (workflow-completion callback)                                                                                     |
| ComplianceEvaluationStorageTable | `PipelineRuleWaitIndex`  | `waitingWorkflowKey` | `waitingSince`    | Pipeline rules waiting for a running execution of their workflow, oldest first (sparse; workflow-completion callback)                                                             |
| ComplianceCascadeStorageTable    | `StateIndex`             | `state`              | `createdAt`       | Pending / completed cascades by state                                                                                                                                             |
| ComplianceAuditStorageTable      | `AssetIndex`             | `databaseId:assetId` | `timestamp`       | An asset's audit trail                                                                                                                                                            |
| ComplianceAuditStorageTable      | `EventTypeIndex`         | `eventType`          | `timestamp`       | Audit entries by event type                                                                                                                                                       |
| ComplianceAuditStorageTable      | `AuditByDateGSI`         | `allListPartition`   | `timestamp`       | The unfiltered audit trail, newest first (every row carries the constant `allListPartition`)                                                                                      |
| ComplianceAuditStorageTable      | `DatabaseIndex`          | `databaseId`         | `timestamp`       | One database's audit trail, newest first: the listing filtered by database, and the listing of a caller who may read only some databases (one query per database, merged by time) |

### Zip Download Requests Storage Table

Holds one row per Download as Zip job. Every write and every get, cancel and delete starts from the authenticated caller's user ID, so a user changes only their own rows. The all-users list reads `AssetIndex` for one asset, for a caller allowed that route who may read the asset, and the download URL route signs another user's archive for a caller who may download from the asset. Status changes are conditional writes: a terminal status (`SUCCEEDED`, `FAILED`, `CANCELLED`) is final, and the Zip Archive container's writes are further conditional on its own run.

| Attribute                                            | Type   | Key           | Notes                                                                                                  |
| ---------------------------------------------------- | ------ | ------------- | ------------------------------------------------------------------------------------------------------ |
| `userId`                                             | String | Partition Key | The requesting user                                                                                    |
| `requestId`                                          | String | Sort Key      | Zero-padded base-36 epoch milliseconds, `-`, and a UUID4 hex, so lexicographic order is creation order |
| `userAssetKey`                                       | String |               | `{userId}#{databaseId}#{assetId}`; partition key of `UserAssetIndex`                                   |
| `assetKey`                                           | String |               | `{databaseId}#{assetId}`; partition key of `AssetIndex` (written from creation)                        |
| `databaseId`                                         | String |               | Database of the asset                                                                                  |
| `assetId`                                            | String |               | Asset archived                                                                                         |
| `assetName`                                          | String |               | Asset name when the job was created                                                                    |
| `status`                                             | String |               | `QUEUED`, `RUNNING`, `SUCCEEDED`, `FAILED`, or `CANCELLED`                                             |
| `archiveFormat`                                      | String |               | `zip`, `tar`, or `tar.gz`                                                                              |
| `compression`                                        | String |               | `store` or `deflate` (`store` for tar formats)                                                         |
| `archiveFileName`                                    | String |               | Sanitized archive file name, including its extension                                                   |
| `archiveKey`                                         | String |               | Archive object key in the auxiliary bucket                                                             |
| `manifestKey`                                        | String |               | Request manifest key in the auxiliary bucket                                                           |
| `resolvedManifestKey`                                | String |               | Resolved member list the Zip Archive container writes                                                  |
| `selectionSummary`                                   | Map    |               | `{files, folders, wholeAsset}` as requested                                                            |
| `selectionPreview`                                   | List   |               | The first 20 requested entries `{type, relativePath, versionId}`                                       |
| `assetVersionId`                                     | String |               | The asset version the job is pinned to, when it is                                                     |
| `filesTotal`, `bytesTotal`                           | Number |               | Totals of the resolved selection                                                                       |
| `filesDone`, `bytesDone`                             | Number |               | Progress the Zip Archive container writes                                                              |
| `archiveSizeBytes`                                   | Number |               | Size of the finished archive                                                                           |
| `errorMessage`                                       | String |               | User-safe failure reason                                                                               |
| `cancelledBy`                                        | String |               | `user` or `execution`                                                                                  |
| `workflowExecutionId`                                | String |               | The Zip Archive run; never returned by the API                                                         |
| `createdAt`, `startedAt`, `completedAt`, `updatedAt` | String |               | ISO-8601 UTC times                                                                                     |
| `expiresAt`                                          | Number |               | Epoch seconds, `createdAt` plus 7 days; the table's time-to-live attribute                             |

| Index            | Partition Key  | Sort Key    | Projection |
| ---------------- | -------------- | ----------- | ---------- |
| `UserAssetIndex` | `userAssetKey` | `requestId` | ALL        |
| `AssetIndex`     | `assetKey`     | `requestId` | ALL        |

Reads treat a row whose `expiresAt` has passed as absent, since DynamoDB removes expired items some time after they expire. No DynamoDB Streams.

### Authorization Tables

#### Constraints Storage Table

| Attribute      | Type   | Key           |
| -------------- | ------ | ------------- |
| `constraintId` | String | Partition Key |

**Global Secondary Indexes:**

| GSI Name                | Partition Key | Sort Key       | Projection |
| ----------------------- | ------------- | -------------- | ---------- |
| `GroupPermissionsIndex` | `groupId`     | `objectType`   | ALL        |
| `UserPermissionsIndex`  | `userId`      | `objectType`   | ALL        |
| `ObjectTypeIndex`       | `objectType`  | `constraintId` | ALL        |

#### Auth Entities Storage Table

| Attribute    | Type   | Key           |
| ------------ | ------ | ------------- |
| `entityType` | String | Partition Key |
| `sk`         | String | Sort Key      |

#### Other Authorization Tables

| Table                 | Partition Key | Sort Key                                    |
| --------------------- | ------------- | ------------------------------------------- |
| RolesStorageTable     | `roleName`    | --                                          |
| UserRolesStorageTable | `userId`      | `roleName` (GSI: `UserRolesByCreatedOnGSI`) |
| UserStorageTable      | `userId`      | --                                          |
| ApiKeyStorageTable    | `apiKeyId`    | -- (GSIs: `apiKeyHashIndex`, `userIdIndex`) |

`UserRolesByCreatedOnGSI` (partition key `allListPartition`, sort key `userListKey`, all attributes projected) serves `GET /user-roles` as one paged query. Every user-role row carries the constant `allListPartition` = `userRole` and a `userListKey` of the form `<createdOn>#<userId>`, the same on all of a user's rows, so the rows of one user are adjacent and users come back in the order of that key. A row written without these attributes is left out of the index; the listing adds them to such rows and lists from the index only once it has found none. Each instance of the user-roles function repeats that check at most once an hour, so a row written to the table outside VAMS (a table copy, a hand edit) is listed within an hour (see the user-role listing in the [API reference](../api/auth.md)). The deployment seeds the `admin` role of `SYSTEM_USER` and of `app.adminUserId` with a key whose time part never changes (`2026-12-03T00:00:00.000Z`) and keeps the key of a seeded row that already has one. A user whose rows carry different keys (two first roles created at the same moment, a seeded row next to roles the user already held, or rows split by a write outside VAMS) is moved to the smallest key by the next request that changes that user's roles and by the listing check; the listing also moves the seeded users on every request and lists them from their rows in the table, so a user is listed once with all of its roles.

### Classification Tables

| Table                       | Partition Key        | Sort Key                                                    |
| --------------------------- | -------------------- | ----------------------------------------------------------- |
| TagStorageTableV2           | `databaseId`         | `tagName`                                                   |
| TagTypeStorageTableV2       | `databaseId`         | `tagTypeName`                                               |
| SubscriptionsStorageTableV2 | `eventName`          | `entityName:databaseId:entityId`                            |
| CommentStorageTableV2       | `databaseId:assetId` | `commentId` (LSI `AssetVersionIdLSI`, SK: `assetVersionId`) |

Tags and tag types are database-namespaced. The partition key is the `databaseId` — the literal `GLOBAL` for global entries — and the sort key is the name, so `(databaseId, name)` is the uniqueness boundary and the same name can exist in different databases. Each table carries a name GSI (`tagNameIndex` on `TagStorageTableV2`, `tagTypeNameIndex` on `TagTypeStorageTableV2`) for cross-database name lookups. The former single-key `TagStorageTable`/`TagTypeStorageTable` are retained as legacy migration sources.

Comments and subscriptions are keyed by database and asset id, because the same asset id can exist in more than one database. A comment's partition is `databaseId:assetId` and its sort key is its own `commentId`; the asset version it is about is the `assetVersionId` attribute, which the `AssetVersionIdLSI` index lists by. A soft-deleted comment moves to the `databaseId:assetId#deleted` partition. A subscription's sort key is `entityName:databaseId:entityId`, and the row also carries `entityName`, `databaseId` and `entityId` as plain attributes. The v2.6 `CommentStorageTable` and `SubscriptionsStorageTable`, keyed by asset id alone, are retained as migration sources for the `commentSubscriptionKeys` migration step, which records each comment and subscriber it copies in the comment table under a partition `#commentSubscriptionKeys:<assetId>` that no API reads, so a repeat run never copies one again.

### Configuration Tables

| Table                         | Partition Key | Sort Key                                             |
| ----------------------------- | ------------- | ---------------------------------------------------- |
| AppFeatureEnabledStorageTable | `featureName` | --                                                   |
| S3AssetBucketsStorageTable    | `bucketId`    | `bucketName:baseAssetsPrefix` (GSI: `bucketNameGSI`) |

Each row of `S3AssetBucketsStorageTable` is a bucket registration: one entry of the asset bucket configuration, identified inside VAMS by its `bucketId`. Every deployment writes the configuration's rows, updating only the attributes it owns on each: `bucketName`, `baseAssetsPrefix`, `isVersioningEnabled`, `isDefault`, `bucketRegion`, `bucketAccountId`, `isAccelerated`, `tagSyncedObjects`, `syncCreatedQueueUrl`, `duplicateOfBucketId`, `source` (`static`), `defaultSyncDatabaseId` (bucket sync's fallback database), `bucketKmsKeyArn` (the declared key of an external bucket, or the deployment's key for the bucket it creates when `useKmsCmkEncryption` is on) and `retired`/`retiredAt`. Other attributes of a row stay. A deployment changes a row whose `source` is `runtime` only when the configuration names its bucket and prefix: it adopts the row, which keeps its `bucketId` and becomes a configuration row (`source` `static`, `adoptedAt`, a `transitions` entry, and `adoptedByDeployment` and `adoptionUndo` until the deployment finishes), and a rollback of that deployment puts the row back as it was, unless the row changed after the adoption. A row added at run time also carries what the registration routes write: `status` (`pending`, `active` or `disabled`), `description`, `registeredAt`, `activatedAt`, `layoutExplicit` (whether the request named `assetLayout`) and `validation`, the latest validation run, which the route starts and the validation function completes; bucket sync records the events of the run's test object under `validation` (`probeCreated`, `probeDeleted`). A registration is matched on its bucket name and its `baseAssetsPrefix` with one trailing `/`, so it keeps its `bucketId` when the prefix is written with or without the slash. A row the deployment creates records its creation in `transitions` (`none` to `static:active`, by `deployment`); a row an earlier version created has no such entry. The deployment and the registration routes write every `transitions` entry, and the row timestamp of the same change, to the second in UTC (for example `2026-12-24T19:45:20Z`). A row keeps at most 10 entries, newest first: the changes the Bucket Management history does not name (a disable, a re-enable, an enable after a key change) are dropped first, then, only when every entry names a step, the oldest one after the first step; the first step and the newest entry stay. A row a run-time registration created keeps that time in `createdAt`; a registration brought back at run time sets `registeredAt` and leaves `createdAt`. A registration removed from the configuration keeps its row with `retired` set to `true` and `isDefault` set to `false`, and its `transitions` record the removal (`static:active` to `static:disconnected`, by `deployment`) and, when the configuration names it again, its return (`static:disconnected` to `static:active`; for a row an earlier version removed, the removal is first recorded from `retiredAt`): assets and databases that name its `bucketId` still resolve, but it answers no lookup by bucket name, is never the default bucket and is not offered for a new database. Two rows for one registration are both kept; the one the others name in `duplicateOfBucketId` answers lookups by bucket name and prefix.

An enabled add-on can add tables of its own; the add-on's page describes their schemas (see [Add-ons Overview](../developer/addons-overview.md)).

## Amazon S3 Bucket Organization

### Asset Buckets

Asset buckets store all user-uploaded files and pipeline-generated outputs. Each bucket supports versioning and uses the following key structure:

```
{baseAssetsPrefix}{assetId}/{relative_path}/{filename}                 # registration layout {assetId}
{baseAssetsPrefix}{databaseId}/{assetId}/{relative_path}/{filename}    # registration layout {databaseId}/{assetId}
```

The layout is stored on the S3 asset buckets table row (`assetLayout`; a row without it is `{assetId}`), with `autoCreateAssets` and `autoCreateDatabases` for direct writes.

Where:

-   `baseAssetsPrefix` is the configured prefix for the bucket (default `/`, meaning root)
-   `assetId` is the unique asset identifier
-   `relative_path` is zero or more subdirectory levels within the asset
-   `filename` is the actual file name

An asset created on an existing bucket folder (`bucketExistingKey`, see [Assets](../concepts/assets.md)) uses that folder as its root instead of `{baseAssetsPrefix}{assetId}/`, so its keys need not contain the asset ID. A file's relative path is the part of its key after the asset's root. An asset created from a single object key (a `bucketExistingKey` with no trailing `/`) holds that object at `/{file name}`, its companion folder `{key}/` and its previews; see [Files](../api/files.md#list-files).

#### File Output Conventions

Pipeline outputs follow specific naming conventions within the asset key structure (shown for an asset whose root is `{assetId}/`):

| Output Type     | Key Pattern                                              | Example                                     |
| --------------- | -------------------------------------------------------- | ------------------------------------------- |
| Preview file    | `{assetId}/{relative_path}/{filename}.previewFile.{ext}` | `xd130a6d.../test/pump.e57.previewFile.gif` |
| Asset preview   | `{assetId}/preview.{ext}`                                | `xd130a6d.../preview.jpg`                   |
| Metadata output | `{assetId}/{relative_path}/metadata.json`                | `xd130a6d.../test/metadata.json`            |

:::warning[Preserving Relative Paths]
When pipelines write output files adjacent to input files, the relative subdirectory path within the asset must be preserved. The process-output step expects outputs at the same relative location as the input file.
:::

### Auxiliary Bucket

The auxiliary bucket stores non-versioned working files and viewer data. It uses two layouts, one keyed
by the input file that the data was derived from and one keyed by the execution that produced it:

```
{databaseId}/{assetFileKey}/preview/{viewer_subfolder}/{generated_files}
pipelines/{pipelineName}/{executionId}/{working_files}
vams.preparedDownloads/{databaseId}/{assetId}/{userHash}/{requestId}/{archiveFileName | manifest.json | resolved-manifest.jsonl}
```

Where:

-   `databaseId` scopes every derived object to the database that owns the asset, so a read is confined to
    one database's key space
-   `assetFileKey` is the **full asset-bucket key** of the input file (asset root location key plus the
    relative file path), not just the `assetId` — a bucket configured with a custom `baseAssetsPrefix`
    keeps that prefix in the auxiliary key
-   `preview` is the reserved subfolder for viewer data; a pipeline that writes viewer data appends its own
    subfolder (for example `PotreeViewer`) so several viewers can coexist for one file
-   `pipelineName` / `executionId` scope temporary working files to a single run, so concurrent runs of the
    same pipeline cannot collide
-   `vams.preparedDownloads/` holds Download as Zip jobs: each job's archive, its request manifest, and its
    resolved member list, under the first 16 hex characters of the SHA-256 of the requesting user's ID
    (`userHash`) and the job's `requestId`. Lifecycle rules expire the prefix after
    7 days. The prefix sits beside the per-database prefixes; a database ID
    cannot contain a dot, so the rules never reach a database's data

Common uses:

-   Potree octree data for point cloud visualization
-   Temporary pipeline processing files
-   Pipeline intermediate outputs
-   Download as Zip archives

:::note
Because the preview layout is keyed per input file, every file of an asset gets its own viewer-data
location, and the auxiliary objects for an asset are found by listing the `{databaseId}/{assetRootKey}/`
prefix rather than a bare `{assetId}/` prefix.
:::

### Web App Bucket

Stores the built React frontend static assets. Served as an origin for Amazon CloudFront or Application Load Balancer.

### Artefacts Bucket

Stores template notebooks and deployment artefacts. Populated at deploy time from `infra/lib/artefacts/`, with two prefixes that separate uploads write:

```text
{artefact files from infra/lib/artefacts/}
vamsSchema/{registrationHash}/pipeline.json, workflow.json, templates/*.json
addon/{addon}/...
```

`vamsSchema/` holds the pipeline registration bundles, one prefix per registration. `addon/` is reserved for the trees the add-on stacks upload, one prefix per add-on; an add-on's resources page describes its own (see [Add-ons](../developer/addons-overview.md)). The upload of `infra/lib/artefacts/` owns the bucket root and prunes any object absent from that directory, but excludes both prefixes.

### Access Logs Bucket

Stores server access logs from all other buckets, with 90-day lifecycle expiration. Separate prefixes are used per source:

-   `asset-bucket-logs/`
-   `assetAuxiliary-bucket-logs/`
-   `artefacts-bucket-logs/`
-   `cloudtrail-logs/` (when AWS CloudTrail is enabled)

## Amazon OpenSearch Index Schemas

VAMS uses a dual-index architecture with separate **asset index** and **file index** in Amazon OpenSearch.

### Dynamic Field Naming Convention

All indexed fields follow a type-prefix naming convention:

| Prefix  | OpenSearch Type                 | Example                           |
| ------- | ------------------------------- | --------------------------------- |
| `str_`  | `text` with `keyword` sub-field | `str_assetname`, `str_databaseid` |
| `num_`  | `long`                          | `num_filesize`                    |
| `bool_` | `boolean`                       | `bool_archived`                   |
| `date_` | `date`                          | `date_lastmodified`               |
| `list_` | `text` with `keyword` sub-field | `list_tags`                       |
| `gp_`   | `geo_point`                     | `gp_location` (from metadata)     |
| `gs_`   | `text` (JSON string)            | `gs_properties` (from metadata)   |

### Asset Index Schema

The asset index stores one document per asset.

**Document ID:** `{databaseId}:{assetId}`

| Field                           | Type           | Description                        |
| ------------------------------- | -------------- | ---------------------------------- |
| `str_databaseid`                | text + keyword | Database identifier                |
| `str_assetid`                   | text + keyword | Asset identifier                   |
| `str_assetname`                 | text + keyword | Asset display name                 |
| `str_assettype`                 | text + keyword | Asset type classification          |
| `str_description`               | text + keyword | Asset description                  |
| `str_bucketid`                  | text + keyword | Associated bucket identifier       |
| `str_bucketname`                | text + keyword | Bucket name                        |
| `str_bucketprefix`              | text + keyword | Bucket prefix                      |
| `str_asset_version_id`          | text + keyword | Current version identifier         |
| `str_asset_version_comment`     | text + keyword | Version comment                    |
| `str_assetlocationkey`          | text + keyword | S3 key from asset's assetLocation  |
| `str_previewfilekey`            | text + keyword | S3 key of asset preview image      |
| `bool_isdistributable`          | boolean        | Whether asset is distributable     |
| `list_tags`                     | text + keyword | Asset tags                         |
| `date_asset_version_createdate` | date           | Version creation timestamp         |
| `bool_has_asset_children`       | boolean        | Has child assets                   |
| `bool_has_asset_parents`        | boolean        | Has parent assets                  |
| `bool_has_assets_related`       | boolean        | Has related assets                 |
| `bool_archived`                 | boolean        | Archive status (`#deleted` marker) |
| `MD_`                           | flat_object    | Dynamic metadata fields            |
| `str_rectype`                   | text + keyword | Always `"asset"`                   |

### File Index Schema

The file index stores one document per file within an asset.

**Document ID:** `{databaseId}:{assetId}:{fileKey}`

| Field                | Type           | Description                            |
| -------------------- | -------------- | -------------------------------------- |
| `str_key`            | text + keyword | Full S3 file path (relative to bucket) |
| `str_databaseid`     | text + keyword | Database identifier                    |
| `str_assetid`        | text + keyword | Asset identifier                       |
| `str_assetname`      | text + keyword | Parent asset name                      |
| `str_bucketid`       | text + keyword | Bucket identifier                      |
| `str_bucketname`     | text + keyword | Bucket name                            |
| `str_bucketprefix`   | text + keyword | Bucket prefix                          |
| `str_fileext`        | text + keyword | File extension                         |
| `str_etag`           | text + keyword | Amazon S3 ETag                         |
| `str_s3_version_id`  | text + keyword | Amazon S3 version identifier           |
| `str_previewfilekey` | text + keyword | S3 key of associated preview file      |
| `date_lastmodified`  | date           | Last modification timestamp            |
| `num_filesize`       | long           | File size in bytes                     |
| `bool_archived`      | boolean        | Archive status (delete marker present) |
| `list_tags`          | text + keyword | Tags inherited from parent asset       |
| `MD_`                | flat_object    | Dynamic metadata fields                |
| `AB_`                | flat_object    | Dynamic attribute fields               |
| `str_rectype`        | text + keyword | Always `"file"`                        |

### Dynamic Templates

Both indexes use OpenSearch dynamic templates to handle fields that follow the type-prefix convention but are not explicitly mapped:

```json
{
    "dynamic_templates": [
        {
            "core_strings": {
                "match": "str_*",
                "mapping": { "type": "text", "fields": { "keyword": { "type": "keyword" } } }
            }
        },
        { "core_numeric": { "match": "num_*", "mapping": { "type": "long" } } },
        { "core_boolean": { "match": "bool_*", "mapping": { "type": "boolean" } } },
        { "core_dates": { "match": "date_*", "mapping": { "type": "date" } } },
        {
            "core_lists": {
                "match": "list_*",
                "mapping": { "type": "text", "fields": { "keyword": { "type": "keyword" } } }
            }
        }
    ]
}
```

:::info[Flat Object Fields for Metadata and Attributes]
The `MD_` and `AB_` fields use the OpenSearch `flat_object` type. This stores all dynamic metadata and attribute key-value pairs within a single field, preventing field explosion that would occur if each metadata key created a new top-level index field.
:::

### Excluded Fields

Fields prefixed with `VAMS_` or `_` are excluded from indexing. These are internal system fields not intended for search.

## Archived Data Pattern

VAMS uses a `#deleted` suffix on the `databaseId` partition key to mark archived assets:

```
Active asset:    PK = "my-database",         SK = "asset-123"
Archived asset:  PK = "my-database#deleted",  SK = "asset-123"
```

This pattern allows efficient queries for either active or archived assets using the partition key, without requiring a secondary index or scan filter.

In the OpenSearch indexes, archived assets and files are indicated by the `bool_archived` field set to `true`.

## Versioning Data Model

VAMS implements a versioning system that combines Amazon S3 object versioning with Amazon DynamoDB version records:

```mermaid
graph TD
    subgraph DynamoDB
        AVT["Asset Versions Table<br/>PK: databaseId:assetId<br/>SK: assetVersionId"]
        AFVT["Asset File Versions Table<br/>PK: databaseId:assetId:assetVersionId<br/>SK: fileKey"]
        AFMVT["Asset File Metadata Versions Table<br/>PK: databaseId:assetId:assetVersionId<br/>SK: type:filePath:metadataKey"]
    end

    subgraph Amazon S3
        S3V["S3 Object Versions<br/>(versioning enabled)"]
    end

    AVT -->|References| AFVT
    AFVT -->|References S3 version| S3V
    AVT -->|Snapshots metadata| AFMVT
```

### Version Lifecycle

1. **Create Version:** A new record is inserted into the Asset Versions table with a unique `assetVersionId`. File records are captured in the Asset File Versions table, each referencing the Amazon S3 object version ID at that point in time.
2. **Update Version:** The version's `versionAlias` and `comment` fields can be updated.
3. **Archive Version:** The version record's `isArchived` flag is set to `true`. The asset's `databaseId` in the main Asset Storage table gains the `#deleted` suffix.
4. **Unarchive Version:** The `isArchived` flag is reverted and the `#deleted` suffix is removed from the `databaseId`.

### Metadata Version Snapshots

The Asset File Metadata Versions table captures a snapshot of all metadata and attribute values at the time a version is created. The composite sort key `type:filePath:metadataKey` allows querying metadata for a specific file within a specific version, or all metadata across all files in a version.

## Next Steps

-   [Architecture Overview](overview.md) -- High-level system design
-   [AWS Resources](aws-resources.md) -- Complete resource inventory
-   [Security Architecture](security.md) -- Encryption, authorization, and compliance
