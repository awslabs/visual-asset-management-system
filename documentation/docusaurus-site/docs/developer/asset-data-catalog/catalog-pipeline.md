---
sidebar_label: Catalog Pipeline
---

# Asset Data Catalog Catalog Pipeline

:::note In development

This page is a stub for the Asset Data Catalog add-on, which is in development and ships with that add-on. Nothing it names (configuration keys, routes, commands, tools) is available in this release.

:::

The catalog runs as the system pipeline and workflow `system-asset-data-catalog`.

Catalog runs are system runs under the trigger value `System-AssetDataCatalog`, and their execution groups are `ana-` followed by 16 hexadecimal characters. A launch that finds every concurrency slot in use waits in the launch queue and is tried again later. A launch for an asset whose bucket registration is disconnected is dropped as rejected, and the reconcile sweep catalogs the asset after an administrator reconnects the bucket. An execute answered 403 or 404 (a catalog workflow that is missing, or that the system user may not run) is retried like any other retryable answer until the message reaches the launcher's dead-letter queue. An alarm on that queue is planned.

## The catalog pipeline

The catalog is one system pipeline and one system workflow, both with the id `system-asset-data-catalog`, the pipeline name `SYSTEM - Asset Data Catalog Catalog` and the category `SYSTEM - Data Catalog`. Like every system record it is read-only through the API except its `enabled` switch. A disabled catalog workflow starts no run: a launch it refuses is retried like any other retryable refusal, and the reconcile sweep catalogs the asset after an administrator enables it again.

The bundle sources are under `backendPipelines/system/assetDataCatalog/` (`vamsSchema/` and `lambda/`); the add-on's nested stack builds the pipeline's functions and state machine. The pipeline takes the whole asset as one input, requires a template and allows no custom template override, and has no trigger. The workflow allows one run per input file version at a time and writes into the input asset.

The single default template, `system-asset-data-catalog-default`, renders `{"schemaVersion":1,"reason":"<reason>","runId":"<runId>"}` from two template tags:

| Tag      | Type   | Default  | Meaning                                                                                                                               |
| :------- | :----- | :------- | :------------------------------------------------------------------------------------------------------------------------------------ |
| `reason` | enum   | `direct` | Why the run started: `upload`, `coalesced`, `schemaChange`, `catalogEdit`, `capabilityEnabled`, `reprocess`, `reconcile` or `direct`. |
| `runId`  | string | empty    | The launcher's run id, 1 to 64 letters, digits, hyphens or underscores. Empty for a direct run.                                       |

A launcher run carries its launch context (`{"v": 1, "reason", "runId", "chunk"}`) in the run manifest, where core writes it only for a system run the launcher started; the pipeline validates that context and takes the run's reason and run id from it, and from nothing else. A run started by hand or by another workflow has no launch context. Its template tags are not read, because a user can edit them and the permission of the route that matches a reason (reprocess, for one) was never checked for that caller: such a run is always `reason` `direct` with run id `direct`.

The workflow's task starts the `vams` function of the pipeline, which reads the run manifest, takes the asset root, the file's path in the asset, its S3 version and the nested asset locations from the manifest as core wrote them (it never builds a root from an asset id), and invokes `openPipeline` once. `openPipeline` starts the pipeline's state machine on the same task token and registers the state machine's log group, each function's log group and, when the Fargate extractor is deployed, its container log group as log sources of the run. The last state reports the token: a caught error fails it, and every other end, including a failure the machine recorded, succeeds it so that the workflow does not retry a refusal.

An asset bucket in another AWS Region is refused before any compute starts, with `DataCatalogAssetBucketCrossRegion`. A failure before the state machine starts fails the task token at once with `AssetDataCatalogPipelineError`; the workflow does not wait for its task timeout.

The state machine runs these steps: the gate, the schema step (which plans the run), then, when the plan has items, a Distributed Map whose children each claim one file and extract it in Lambda, on the Fargate extractor, or record a skip (a file too large for Lambda without the extractor, or one another run holds); then the commit, the report and the pipeline end. A recorded failure goes straight to the report; a raised error goes to the pipeline end, which fails the task token. The commit retries a held commit lease for up to about 43 minutes. One extraction may run 4.5 hours and wait 1 hour in the Batch queue; the state machine allows 20,700 seconds in all, below the pipeline's 21,600-second task timeout.

The four image functions share one container image, installed from a hashed `requirements.txt` exported from `uv.lock` and run as a non-root user. Every client comes from one module, with the adaptive retry configuration; the one exception is the invoke of `openPipeline`, which makes a single attempt (the call starts a run and is not safe to repeat) and retries only a throttle the function never ran for. No function reads AWS Systems Manager Parameter Store, and none names an AWS Region: names and settings arrive as environment variables.

## Gate checks

The first step of every run reads the asset row, the asset's bucket registration and the asset's catalog-state record, and refuses the run at the first check that fails. The refusal is recorded as the run's outcome (a failure with one of the codes below and a fixed sentence that names no key or value) and the run ends without doing work. A run's reason and run id come from its launch context when the launcher started it, and are fixed (`direct`) when it was started by hand; a context value that is not valid is refused with `DataCatalogTemplateValueInvalid`.

| Order | Check                                                                                                                                                                           | Code                                   |
| :---- | :------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | :------------------------------------- |
| 1     | The bucket registration is no longer active: the run ends with the skip `bucketNotConnected`, no failure, and no S3 call. The sweep launches the asset again after a reconnect. | none (a recorded skip)                 |
| 2     | The bucket has S3 versioning `Enabled`.                                                                                                                                         | `DataCatalogAssetBucketNotVersioned`   |
| 3     | The launch context, when the run has one, is valid.                                                                                                                             | `DataCatalogTemplateValueInvalid`      |
| 4     | The live asset row carries the `dataCatalogued` capability.                                                                                                                     | `AssetNotSetForDataCatalog`            |
| 5     | The catalog-state record is `enabling` or `enabled`. An absent record is created as `enabling`.                                                                                 | `AssetNotSetForDataCatalog`            |
| 6     | No asset is stored inside this asset's `catalog/` folder.                                                                                                                       | `DataCatalogFolderConflict`            |
| 7     | The `catalog/` folder is empty, or holds a valid `schema.json` and nothing but `tables/`.                                                                                       | `DataCatalogFolderConflict`            |
| 8     | A bucket with KMS default encryption has its key on its registration.                                                                                                           | `DataCatalogBucketKeyNotConfigured`    |
| 9     | The asset is stored in a folder location. An asset stored as a single object has no root and is refused.                                                                        | `DataCatalogAssetLocationNotSupported` |
| 10    | The location the run was launched with is the asset's current location.                                                                                                         | `DataCatalogAssetLocationNotSupported` |
| 11    | No other live asset is stored at the same location (the location index is queried only when the row carries its location attributes).                                           | `DataCatalogAssetLocationShared`       |
| 12    | The location holds no character that the Athena location test recorded as unreadable. A root with a `_`- or `.`-leading folder name is supported.                               | `DataCatalogAssetLocationNotSupported` |

An asset or database id that holds a `#` (a legacy id) is refused first, with `AssetNotSetForDataCatalog`, before any read or write: the catalog's keys never carry that character.

A run that passes appends itself to the asset's open runs and records the generation it started at. The append fails when the list already holds 20 entries, whatever their age; that error is raised and not recorded, so the asset's record is left unchanged and the sweep removes stale entries.

## Plan

The second step resolves the schema (see below), lists the files of the run and plans the work. A whole-asset run lists the latest version of every object under the asset's root and pins each file to it; a single-file run reads only the version it was launched for. These are not files of the run: objects below the location of an asset nested in this asset's folder (they belong to that asset), `catalog/`, `.previewFile.` objects, reserved folders such as `pipelines/` and `temp-uploads/`, folder markers, and files whose path has an empty folder name (`//`). A path with an empty folder name, or with a `.` or `..` folder name (S3 accepts such keys), is reported as skipped with the reason `emptySegment` (the spec's one reason for a path that cannot be keyed) and is never cataloged; a single-file run for such a path plans nothing and a run never ends because of a key. A file the plan cannot process for a reason of its own key is reported with `unreadableFile`.

Each remaining file gets one mode:

| Mode           | When                                                                                                                                                                                                                       |
| :------------- | :------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `skip`         | The file's version is already catalogued under the current schema, or a file of another version has the same content (a checksum of the whole object, never the ETag). A reprocess, or a repair of that file, never skips. |
| `reuse`        | The file's version was copied or moved from a catalogued version whose parts can still be read and whose content matches.                                                                                                  |
| `extract`      | The file belongs to an `extract` table.                                                                                                                                                                                    |
| `inPlaceCheck` | The file belongs to an `inPlace` table; it is checked against the declared columns and nothing is written. Files under `catalog/` are never files of the run, so a `catalog` table's files get no item.                    |
| `indexOnly`    | Any other file: it gets a `file_index` row only.                                                                                                                                                                           |

Folder exclusivity is checked again on every run. A user-declared `inPlace` table whose folder stops being exclusive (for example a `.previewFile.` object appears beside its data files) is left out of the run's planning document and reported with the reason `inPlaceLocationNotExclusive`; it is deregistered until the folder is fixed. In an inferred schema the table becomes an `extract` table. A column added to an `extract` table changes only that table's definition: the registered table is updated in place and files already catalogued under the previous schema are not extracted again. Any other change to a table's columns extracts its files again.

The step writes five objects under the run's auxiliary prefix, in `catalog-plan/`: the plan items, the hint refreshes (rows whose change hints or schema hash are updated at commit without extracting), the skipped paths (at most 1,000, with the full count in the run's counts), the inference skips (files left out of an inferred schema and files no table matches, at most 1,000 and 10,000 entries, with totals) and the planning schema document. It reports whether `catalog/schema.json` has to be written; it does not write it.

## How a schema is chosen

Each run resolves the schema of the asset in this order:

1.  A valid `catalog/schema.json` whose current version was not written by the catalog workflow is a user schema. It is used as is, and it is never overwritten, whatever the reason for the run.
2.  An invalid `catalog/schema.json` makes `catalog/` a folder the catalog does not own. The run fails with `DataCatalogFolderConflict` and the last registration stays in place.
3.  An absent file after a user schema keeps the last registration and is reported as `schemaMissing`. An explicit Reprocess infers a schema afresh.
4.  Otherwise the pipeline infers a schema. A valid file written by the catalog workflow is inferred again on every run and is written back only when the inferred `schemaHash` differs from the file's. An asset with no data table gets a valid file with `"tables": []`.

Inference reads Parquet footers, text samples and message definitions through ranged reads. It never calls AWS and never runs or evaluates file content.

### What inference reads

| Format        | Sample                                                                 | Result                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| :------------ | :--------------------------------------------------------------------- | :---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Parquet       | The footer of up to 1,000 files per folder, picked in a fixed order    | Columns united by lower-case name. `int` with `bigint` gives `bigint` and `float` with `double` gives `double`. Spec 5.4 says other conflicts split the files into separate tables per folder, which a table per folder already does; two files of one folder that disagree make that column `string` and the table `extract`, so no value is lost.                                                                                                   |
| CSV           | The header and up to 10,000 rows or 8 MiB of up to 20 files per folder | `boolean`, `bigint` or `double` only when no sampled value is empty; text is `string`.                                                                                                                                                                                                                                                                                                                                                                |
| JSON Lines    | Up to 10,000 lines of up to 20 `.jsonl` or `.ndjson` files per folder  | Objects become `struct`, lists `array`, to depth 4; mixed scalar types become `string` (a column holding `1` and `1.5` is `string`, as spec 5.4 says). A number that is not finite, such as `1e999`, makes the file unreadable. Any type conflict in a folder's JSON (`1` with `"a"`, `1` with `1.5`, mixed array elements) makes the table `extract`, whether the values are in one file or in several; an empty list or a `null` is not a conflict. |
| MCAP          | The file summary, or the whole file when it has none                   | One `extract` table per topic, with columns from the message definition and the `payload_bytes` column.                                                                                                                                                                                                                                                                                                                                               |
| ROS 1 bag     | The connection records                                                 | As MCAP.                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| Anything else | None                                                                   | A row in `file_index` only.                                                                                                                                                                                                                                                                                                                                                                                                                           |

Message bytes are never decoded, and one message definition shared by many channels is parsed once. A `uint8`, `byte` or `char` sequence of unbounded length, or of more than 65,536 elements, is declared as `<field>__bytes bigint`.

CSV time columns: an integer column whose lower-case name ends `time`, `timestamp`, `_ts` or `_at`, or is `ts`, with every sampled value from 946684800000 up to (not including) 4102444800000, is a `timestamp` in UNIX milliseconds. A column whose name ends `date` or `day`, with every sampled value from 10957 up to (not including) 47482, is a `date` in days since the epoch. Any other integer column is `bigint`, and ISO 8601 text stays `string`. A number with a leading zero, `NaN` and `inf` stay `string`.

Names: column and field names are lower-cased and every character outside `a-z`, `0-9` and `_` becomes `_` (non-ASCII letters are not transliterated). A leading digit gets the prefix `c_`, an empty name becomes `col_<position>`, and a name already taken or reserved gets `_2`, `_3`. Table names follow the same rules for the last folder name or the topic, with `t_` for a leading digit, at most 63 characters, and `file_index` reserved.

### Tables, `match` and folders

Each folder with data files gets one table per format, named from its last folder name and emitted deepest folder first. A file belongs to the first table in the document whose `match` glob fits it. The glob is applied with case-sensitive matching to the file's path in the asset without its first `/`, and `*` crosses `/`. A file whose path in the asset has an empty folder name (`//`) belongs to no table and is reported with the reason `emptySegment`. S3 lists such a key under its parent folder, so an `inPlace` folder that holds one is `extract` instead; spike S0e (2026-12-12, Athena engine version 3) showed that Athena does read an object whose key holds `//`, directly under a raw Location or below a subfolder, so the stray file would become table rows. A file at the asset root belongs to no table either, because a table location must be a folder inside the asset.

### Folder exclusivity

Athena reads every object at or below a table's location, including subfolders, and skips names that start with `_` or `.`. A table is `inPlace` only when its folder holds nothing but files of that table: no `.previewFile.` objects, no objects of another extension or another table, and no `_` or `.` segment below the location. Otherwise the table is `extract`. An `inPlace` location never overlaps another table's location, so a folder that contains another table's folder is `extract`. A user-declared `inPlace` table whose folder stops being exclusive is deregistered with the reason `inPlaceLocationNotExclusive`.

### Schema evolution

Added columns and the widenings above update the registered table in place. A removed column, a narrowing, any other type change, or a reorder of a CSV table's columns is incompatible. A table the pipeline owns is extracted again into a new run folder, and a user-authored or `inPlace` table is deregistered with the reason `schemaIncompatible`.

### Files the readers skip

A file that cannot be read is skipped with one reason and does not stop the others: `emptyFile`, `csvRaggedRows` (the folder's table becomes `extract`), `csvNoHeader`, `truncatedContainer`, `unreadableFile` (any other reader error of any type, and any file that breaks a size, row, column, time or nesting limit) and `emptySegment`. A data condition never ends the run, and a failed read is not a data condition. Parse errors of a file's bytes (any exception type) are `unreadableFile` for that file. A column name the extractor adds (`relative_key`, `version_id`, `log_time_ns`, `publish_time_ns`, `sequence`) is renamed with a `_2` suffix in every format. A folder whose escaped `match` glob would pass 1,024 characters, a folder deeper than 64 levels, a topic the schema cannot hold (empty or over 512 characters) and a table the schema would refuse are skipped with `unreadableFile`. Tables stop being added when the serialised document would pass 240,000 bytes (the schema file limit is 262,144): the files of the tables left out are reported with `documentTooLarge`, later folders are counted and not read, and a table that does not fit even alone is left out while later folders are still tried. An error raised by the caller's `read_range` or `read_object` (throttling, a timeout, a 5xx answer, a reset connection) comes out of `infer_schema` as `InferenceReadError` and fails the run so that it can be retried; it never becomes `unreadableFile` and never gives a catalog with fewer tables. A listing that would give more than 64 tables keeps the first 64 and reports the files of the others with the reason `tableLimit`; folders after the 64th table are counted, not read. The skipped list holds at most 1,000 entries, followed by `{"moreSkipped": n, "reason": ...}` for the rest, and the unmatched list at most 10,000. A run writes exactly the bytes `validated_schema_bytes(document)` returns (the stamped form takes the `writtenBy` arguments), which were validated in the form they are written; Task 36 and Task 37 must not serialise the document another way. One uploader can still make a run slow: each file may take 30 seconds and the run 600 seconds, after which it fails closed.

### Existing `catalog/` folders

The pre-flight lists the direct children of `catalog/` with the `/` delimiter (1,000 entries a page) and passes when the folder is empty, or when `schema.json` is valid and the only other child is the `tables/` folder. Any other child, in any sort position, is a conflict, so a long list of table files cannot hide a foreign object. Without a `schema.json`, the `tables/` folder must hold no object that is not a folder marker (the probe reads at most 10,000 keys and refuses when they are all markers). Otherwise it reports `catalogFolderConflict`.
