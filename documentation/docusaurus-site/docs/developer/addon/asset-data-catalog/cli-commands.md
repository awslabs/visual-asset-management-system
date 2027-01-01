---
sidebar_label: CLI Commands
title: Asset Data Catalog CLI Commands
---

# Asset Data Catalog CLI Commands

The `vamscli data-catalog` command group shows an asset's catalog status and schemas, reprocesses an asset, and starts, follows, cancels and pages queries and resolves their files. The group is present in every CLI build. `vamscli --help` lists it only when the profile's feature switches, read at its last `vamscli auth login`, include `ASSET_DATA_CATALOG_ADDON`. `vamscli data-catalog ...` still runs elsewhere, and each command refuses to run, before any API call, when the deployment has not enabled the add-on.

An AI agent can run the same operations through the VAMS MCP server; see [MCP tools](mcp-tools.md).

---

## Feature switches

The feature switch is read from the deployment at `vamscli auth login` and stored in the profile, so an add-on enabled after you logged in becomes visible only after another `vamscli auth login`. Check with `vamscli features check ASSET_DATA_CATALOG_ADDON`.

| Feature                        | Description                                                                  |
| ------------------------------ | ---------------------------------------------------------------------------- |
| `ASSET_DATA_CATALOG_ADDON`     | Asset Data Catalog add-on (catalog status, schemas, queries, reprocess)      |
| `ASSET_DATA_CATALOG_ROS2_JOBS` | ROS 2 job actions (`data-catalog job ...`): a ROS 2 compute sub-switch is on |

---

## Commands

Every command takes `--json-output`, which prints the API's response body unchanged. Result values the API sends as strings (large integers) stay strings.

### data-catalog status

Show an asset's catalog status: `catalogStatus`, `generation`, the registered tables, any `failureReason` and, when the status carries one, `Failure detail:` (for a folder conflict how many objects in the asset's `.vams-catalog/` folder are not catalog files, never their names; control characters are shown as `?`). When the catalog is ready, only `file_index` exists and data files sit directly at the asset root, the output adds a line naming them: a file at the asset root never forms a table, so move the data files into a folder under the asset. When only `file_index` exists for another reason, the line says so: data files in the asset's folders that the last run skipped (its catalog report names each file and why), or no live file outside `.vams-catalog/` (for example every file archived). `--json-output` carries `noTableReason`, `rootDataFileCount` and `folderDataFileCount`. See [CLI troubleshooting](cli-troubleshooting.md) for the failure reasons.

| Option                | Description            |
| --------------------- | ---------------------- |
| `-d`, `--database-id` | Database ID (required) |
| `-a`, `--asset-id`    | Asset ID (required)    |

```bash
vamscli data-catalog status -d my-db -a my-asset
```

### data-catalog schema

Show the tables and columns a query can use. With `-a` the command shows one asset's schema. Without it, it shows the combined schema of the database's cataloged assets.

Without `-a`, the output also lists the database's logical tables, the tables a query across assets can name, each with the number of readable assets that hold it (`held by 42 assets`; `at least` when the count was cut by time). A note follows when more tables may exist.

| Option                | Description            |
| --------------------- | ---------------------- |
| `-d`, `--database-id` | Database ID (required) |
| `-a`, `--asset-id`    | Asset ID (optional)    |

```bash
vamscli data-catalog schema -d my-db -a my-asset
vamscli data-catalog schema -d my-db
```

### data-catalog reprocess

Queue a catalog rebuild for an asset, or for one of its files. A reprocess that is already queued for the asset exits 0 and says so.

| Option                | Description                                                      |
| --------------------- | ---------------------------------------------------------------- |
| `-d`, `--database-id` | Database ID (required)                                           |
| `-a`, `--asset-id`    | Asset ID (required)                                              |
| `--file`              | Relative file key (for example `/runs/a.csv`) to reprocess alone |

```bash
vamscli data-catalog reprocess -d my-db -a my-asset --file /runs/a.csv
```

### data-catalog query start

Start a query on one asset (`-a`) or across the database's cataloged assets. A query is billed for the data it scans. The command returns at once with the `queryId` unless `--wait` is given. A query is a core job of kind `addon.assetDataCatalog.query` and the query id is its job id, so `vamscli job list` and `vamscli job get` show it too; `query start` calls the add-on's query route (the core jobs service serves it), `status` and `cancel` call the job routes, and all three print the query fields.

A query is a JSON document in the query DSL, never SQL. The DSL is described in the add-on's [user guide](user-guide.md). Give it with `--json-input` (a JSON string or a file path), or build a simple one with `--table`, `--select` and `--where`.

| Option                | Description                                                                                                                                                                        |
| --------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| --------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `-d`, `--database-id` | Database ID (required)                                                                                                                                                             |
| `-a`, `--asset-id`    | Asset ID. Without it the query reads the database's cataloged assets                                                                                                               |
| `--json-input`        | The query as a JSON string or the path of a JSON file. Not combined with the shorthand options                                                                                     |
| `--table`             | Table to query: lowercase letters, digits and underscores, starting with a letter. Without `-a`, a table other than `file_index` is read across every readable asset that holds it |
| `--select`            | Comma-separated lowercase column names (1 to 64)                                                                                                                                   |
| `--where`             | A clause `<column> <op> <value>`. Repeat it to combine clauses with AND (up to 20)                                                                                                 |
| `--mode`              | `rows`, `aggregate` or `files`. `files` lists matching asset files for `query resolve`                                                                                             |
| `--limit`             | Most rows to return (1 to 10000). With `--mode files` the API refuses more than 1,500                                                                                              |
| `--bucket`            | One row per time bucket: `<column>:<width>` for an integer time column, `<column>:<unit>` for a timestamp column                                                                   |
| `--agg`               | With `--bucket`: `<function>:<column>`, function `count`, `countDistinct`, `sum`, `min`, `max` or `avg`. Repeat it                                                                 |
| `--wait`              | Poll until the query ends and show its final status                                                                                                                                |
| `--timeout`           | Seconds `--wait` polls before it stops waiting (default 900). The query keeps running                                                                                              |

The `--where` shorthand supports `=`, `!=`, `<`, `<=`, `>`, `>=`. The column name is lowercase. The value is a number, `true`, `false` or a double-quoted string, so write strings as `name = "abc"`. `null`, lists, objects, `NaN`, `Infinity` and numbers too large to be finite (such as `1e400`) are refused. Integers keep every digit. Anything else (`in`, `between`, `or`, text matching) goes through `--json-input`.

```bash
vamscli data-catalog query start -d my-db -a my-asset --table imu --select t,x --where "x > 1" --wait
vamscli data-catalog query start -d my-db --json-input ./query.json --json-output
```

**Time buckets.** `--bucket` builds an `aggregate` query with one row per time bucket. For an integer time column give the width in the column's own unit: `log_time_ns:1000000000` is one second for a nanosecond column. For a timestamp column give a unit: `second`, `minute`, `hour` or `day` (for example `ts:hour`). Each `--agg` adds one summary per bucket, named `<function>_<column>` (`avg:ax` gives `avg_ax`, `countDistinct:id` gives `count_distinct_id`, `count:*` counts rows as `count_rows`). The bucket start comes back as `bucket_start`, and the rows are ordered by it. `--select` names the series columns (for example `topic`, or `asset_id` for a table across assets): each gets its own rows and is grouped; the bucket groups itself. `--where` and `--limit` work as above; `--mode` may be left out or be `aggregate`. When a `timeRange` on the bucket column spans more buckets than `--limit` returns, the start answer warns `buckets:overLimit` and the text output says to choose a wider bucket or a shorter range. Anything else goes through `--json-input`; the projection is described in the [user guide](user-guide.md).

```bash
vamscli data-catalog query start -d my-db -a my-asset --table imu --select topic \
  --bucket log_time_ns:1000000000 --agg avg:ax --agg min:ax --agg max:ax \
  --where "log_time_ns >= 1700000000000000000" --where "log_time_ns < 1700086400000000000" --wait
vamscli data-catalog query start -d my-db --table events --bucket ts:hour --agg count:* --json-output
```

Without `-a`, `--table imu` reads the `imu` table of every readable asset that holds one (see [Querying one table across assets](user-guide.md#querying-one-table-across-assets)); the output adds `Assets: N of M read`, with the assets left out counted by reason (assets that do not hold the table are not left out and are never shown), and `--json-output` carries `assetsIncluded`, `assetsReadable` and `assetsExcluded` (kept in the final body with `--wait`). The rows carry `asset_id` and `asset_name`. Assets left out as `unsupportedSource` hold the table as one that reads its files in place, and the output says to query those with `--asset-id`. When every readable asset that holds the table reads it in place, nothing runs and the command reports "This table reads files in place and cannot be queried across assets. Query it from its asset."; `--json-output` carries `"reason": "tableNotJoinable"` beside the code.

```bash
vamscli data-catalog query start -d my-db --table imu --select ax,log_time_ns --where "log_time_ns >= 1700000000000000000" --wait
```

With `--wait` the command polls with a back-off of 1, 2, 4 and 8 seconds, then every 10 seconds. With `--json-output` it prints the final status body, and its `warnings` hold the start response's warnings followed by the final ones, without repeats.

**Exit codes.** 0 for a query that was started, or that ended `SUCCEEDED`. 1 for a query that ended `FAILED` or `CANCELLED` (the message and code are printed), for a `--wait` that timed out, and for any error.

### data-catalog query status

Show a query's status, bytes scanned, and the `code` and `message` of a query that did not succeed. Exits 1 for a `FAILED` or `CANCELLED` query.

```bash
vamscli data-catalog query status QUERY_ID
```

### data-catalog query cancel

Cancel a running query.

```bash
vamscli data-catalog query cancel QUERY_ID
```

### data-catalog query results

Show one page of a `SUCCEEDED` query's rows as a table. Two separate signals follow the table:

-   `NextToken` set: another page exists. The output prints `Next page: --starting-token <token>`.
-   `truncated` true: the query reached its `--limit` (or its row counts were not known), so more matching rows may exist beyond what the query returned. This says nothing about a next page, and it can be true on the last page. The output then suggests a higher `--limit` or a narrower `--where`.

With `--json-output` the body is printed as returned, with no hint text.

| Option             | Description                      |
| ------------------ | -------------------------------- |
| `--starting-token` | `NextToken` of the previous page |
| `--page-size`      | Rows per page (1 to 1000)        |

```bash
vamscli data-catalog query results QUERY_ID --page-size 500
vamscli data-catalog query results QUERY_ID --starting-token TOKEN --json-output
```

### data-catalog query resolve

List the asset files a `--mode files` query matched, one page at a time.

| Option             | Description                      |
| ------------------ | -------------------------------- |
| `--starting-token` | `NextToken` of the previous page |
| `--page-size`      | Files per page (1 to 1000)       |

```bash
vamscli data-catalog query resolve QUERY_ID --page-size 200
```

The resolved `files` are downloaded through the asset download route, which takes at most 1,500 keys per request. A request whose answer would be too large is refused with a 400 that asks for the keys to be split. A script sends the keys in smaller batches and retries.

---

### ROS 2 jobs

A ROS 2 job turns camera topics of one bag into images (`camera`), PointCloud2 topics into LAS point clouds (`pointCloud`), or converts, splits or merges bags to MCAP (`conversion`). It runs on the add-on's isolated batch compute, is billed for the compute it uses, and writes only under the asset's `.vams-catalog/ros2/<jobId>/` folder. ROS 2 jobs are job kinds of the core Jobs framework: start, list, follow and cancel them with [`vamscli job`](../../../cli/commands/jobs.md), using the kinds `addon.assetDataCatalog.ros2.camera`, `addon.assetDataCatalog.ros2.pointCloud` and `addon.assetDataCatalog.ros2.conversion`. A kind is offered while its sub-switch is on (`vamscli job kinds` lists it with its parameters).

```bash
vamscli job create --kind addon.assetDataCatalog.ros2.camera --param databaseId=my-db --param assetId=my-asset \
    --param relativeFileKey=/recordings/run_0.mcap
vamscli job create --kind addon.assetDataCatalog.ros2.conversion --params-file split.json
vamscli job list -d my-db -a my-asset
vamscli job get JOB_ID
vamscli job cancel JOB_ID
```

`split.json` holds the whole params object, for example `{"databaseId": "my-db", "assetId": "my-asset", "relativeFileKey": "/recordings/run_0.db3", "params": {"operation": "split", "topics": ["/imu"], "segmentSeconds": 60}, "caps": {"maxSecondsPerRun": 1800}}`. The inner `params`: camera takes `topics`; pointCloud takes `topics` and `intervalSeconds`; conversion needs `operation` (`convert`, `split` or `merge`), split takes `topics`, `startNs`, `endNs` and `segmentSeconds`, merge takes `mergeWith`. `caps` can only lower the deployment's caps. An asset with 4 active jobs is refused with `ROS2_ACTIVE_JOB_LIMIT` (wait for one to end; the CLI does not retry it).

The two commands below are the add-on's own job actions. They need `ASSET_DATA_CATALOG_ROS2_JOBS` as well as `ASSET_DATA_CATALOG_ADDON`, and only the user who started the job, or a user who may also update the asset, reaches it; for anyone else the job is not found (exit 1).

### data-catalog job outputs

Show a job's report (kind, bag, reason code, counters, statistics, promotions) and a page of its outputs. Exits 1 for a `failed` or `cancelled` job; a `capped` job (a cap stopped it, its files so far are kept) exits 0.

| Option                | Description                               |
| --------------------- | ----------------------------------------- |
| `-d`, `--database-id` | Database ID (required)                    |
| `-a`, `--asset-id`    | Asset ID (required)                       |
| `--outputs-start`     | The first output of the page              |
| `--outputs-page-size` | Outputs per page (1 to 1000, default 100) |

```bash
vamscli data-catalog job outputs -d my-db -a my-asset JOB_ID
```

### data-catalog job promote

Copy a succeeded or capped job's outputs into a folder of the asset as ordinary file copies, so they get versions and file indexing like any copied file. The default folder is beside the bag. The API copies up to 200 files a call; the command repeats until every output is copied. A folder that already holds a file is refused before anything is copied; an output skipped for its name, size or a clash is listed with its reason, and the command then exits 1.

| Option                 | Description                                                  |
| ---------------------- | ------------------------------------------------------------ |
| `-d`, `--database-id`  | Database ID (required)                                       |
| `-a`, `--asset-id`     | Asset ID (required)                                          |
| `--destination-folder` | A folder of the asset, starting and ending with `/`          |
| `--key`                | Promote only this output, as `outputs` lists it (repeatable) |

```bash
vamscli data-catalog job promote -d my-db -a my-asset JOB_ID --destination-folder /recordings/run_0-images/
```

## Scripting a query

Start with `--wait --json-output`, check the exit code, then page the results. A 429 refusal carries the wait in `retryAfterSeconds`:

```json
{
    "error": "Too many concurrent queries. Retry later.",
    "error_type": "DataCatalogConcurrencyLimitError",
    "code": "DATA_CATALOG_CONCURRENCY_LIMIT",
    "retryAfterSeconds": 5
}
```

```bash
while true; do
  out=$(vamscli data-catalog query start -d my-db --table imu --wait --json-output)
  code=$?
  retry=$(printf '%s' "$out" | jq -r '.retryAfterSeconds // empty')
  [ -z "$retry" ] && break
  sleep "$retry"
done
[ "$code" -eq 0 ] && vamscli data-catalog query results "$(printf '%s' "$out" | jq -r .queryId)" --json-output
```

Both 429 refusals (`DATA_CATALOG_CONCURRENCY_LIMIT` and `DATA_CATALOG_BYTES_BUDGET_EXCEEDED`) are sent once and never retried by the client.
