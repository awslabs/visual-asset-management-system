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

| Feature                        | Description                                                             |
| ------------------------------ | ----------------------------------------------------------------------- |
| `ASSET_DATA_CATALOG_ADDON`     | Asset Data Catalog add-on (catalog status, schemas, queries, reprocess) |
| `ASSET_DATA_CATALOG_ROS2_JOBS` | ROS 2 jobs (`data-catalog ros2 ...`): a ROS 2 compute sub-switch is on  |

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

Start a query on one asset (`-a`) or across the database's cataloged assets. A query is billed for the data it scans. The command returns at once with the `queryId` unless `--wait` is given.

A query is a JSON document in the query DSL, never SQL. The DSL is described in the add-on's [user guide](user-guide.md). Give it with `--json-input` (a JSON string or a file path), or build a simple one with `--table`, `--select` and `--where`.

| Option                | Description                                                                                    |
| --------------------- | ---------------------------------------------------------------------------------------------- |
| `-d`, `--database-id` | Database ID (required)                                                                         |
| `-a`, `--asset-id`    | Asset ID. Without it the query reads the database's cataloged assets                           |
| `--json-input`        | The query as a JSON string or the path of a JSON file. Not combined with the shorthand options |
| `--table`             | Table to query: lowercase letters, digits and underscores, starting with a letter              |
| `--select`            | Comma-separated lowercase column names (1 to 64)                                               |
| `--where`             | A clause `<column> <op> <value>`. Repeat it to combine clauses with AND (up to 20)             |
| `--mode`              | `rows`, `aggregate` or `files`. `files` lists matching asset files for `query resolve`         |
| `--limit`             | Most rows to return (1 to 10000). With `--mode files` the API refuses more than 1,500          |
| `--wait`              | Poll until the query ends and show its final status                                            |
| `--timeout`           | Seconds `--wait` polls before it stops waiting (default 900). The query keeps running          |

The `--where` shorthand supports `=`, `!=`, `<`, `<=`, `>`, `>=`. The column name is lowercase. The value is a number, `true`, `false` or a double-quoted string, so write strings as `name = "abc"`. `null`, lists, objects, `NaN`, `Infinity` and numbers too large to be finite (such as `1e400`) are refused. Integers keep every digit. Anything else (`in`, `between`, `or`, text matching) goes through `--json-input`.

```bash
vamscli data-catalog query start -d my-db -a my-asset --table imu --select t,x --where "x > 1" --wait
vamscli data-catalog query start -d my-db --json-input ./query.json --json-output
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

### data-catalog ros2 start

Start a ROS 2 job on one bag of an asset: camera topics to images (`camera`), PointCloud2 topics to LAS point clouds (`pointCloud`), or a conversion, split or merge to MCAP (`conversion`). The job runs on the add-on's isolated batch compute, is billed for the compute it uses, and writes only under the asset's `.vams-catalog/ros2/<jobId>/` folder. Needs `ASSET_DATA_CATALOG_ROS2_JOBS` as well as `ASSET_DATA_CATALOG_ADDON`.

| Option                | Description                                                                                |
| --------------------- | ------------------------------------------------------------------------------------------ |
| `-d`, `--database-id` | Database ID (required)                                                                     |
| `-a`, `--asset-id`    | Asset ID (required)                                                                        |
| `--kind`              | `camera`, `pointCloud` or `conversion` (required unless `--json-input`)                    |
| `--file`              | The bag's path in the asset (`.mcap`, `.db3`, `.db3.zstd`; required unless `--json-input`) |
| `--version-id`        | The bag's S3 version (default: its current version)                                        |
| `--topic`             | A topic to process (repeatable; default every topic)                                       |
| `--operation`         | Conversion only: `convert`, `split` or `merge` (required for a conversion)                 |
| `--merge-with`        | Merge only: another bag of the same asset (repeatable, 1 to 15)                            |
| `--start-ns`          | Split only: the first log time, in nanoseconds                                             |
| `--end-ns`            | Split only: the end log time (exclusive), in nanoseconds                                   |
| `--segment-seconds`   | Split only: one file per window of this many seconds                                       |
| `--interval-seconds`  | Point cloud only: one cloud per interval (0: one per message)                              |
| `--cap`               | Lower one of the deployment's caps for this job, `NAME=NUMBER` (repeatable)                |
| `--json-input`        | The whole request body as JSON or a JSON file path (not combined with the options above)   |
| `--wait`              | Poll until the job ends; exits 1 for a failed or cancelled job                             |
| `--timeout`           | Seconds `--wait` polls before it gives up (default 3600; the job keeps running)            |

```bash
vamscli data-catalog ros2 start -d my-db -a my-asset --kind camera --file /recordings/run_0.mcap --topic /camera/front --wait
vamscli data-catalog ros2 start -d my-db -a my-asset --kind conversion --file /recordings/run_0.db3 --operation convert
vamscli data-catalog ros2 start -d my-db -a my-asset --kind conversion --file /recordings/a.mcap --operation merge --merge-with /recordings/b.mcap
```

A kind whose sub-switch is off is refused with `ROS2_KIND_NOT_ENABLED`; an asset with 4 active jobs is refused with `ROS2_ACTIVE_JOB_LIMIT` (wait for one to end, the CLI does not retry it).

### data-catalog ros2 list

List an asset's ROS 2 jobs, newest first.

```bash
vamscli data-catalog ros2 list -d my-db -a my-asset
```

### data-catalog ros2 status

Show a job, its reason code, its counters and a page of its outputs. Exits 1 for a `failed` or `cancelled` job; a `capped` job (a cap stopped it, its files so far are kept) exits 0.

| Option                | Description                               |
| --------------------- | ----------------------------------------- |
| `-d`, `--database-id` | Database ID (required)                    |
| `-a`, `--asset-id`    | Asset ID (required)                       |
| `--outputs-start`     | The first output of the page              |
| `--outputs-page-size` | Outputs per page (1 to 1000, default 100) |
| `--wait`              | Poll until the job ends                   |
| `--timeout`           | Seconds `--wait` polls (default 3600)     |

```bash
vamscli data-catalog ros2 status -d my-db -a my-asset JOB_ID --wait
```

### data-catalog ros2 cancel

Cancel an active job. What it wrote stays in its output folder and cannot be promoted. Only the user who started the job, or a user who may also update the asset, can cancel it; for anyone else the job is not found (exit 1).

```bash
vamscli data-catalog ros2 cancel -d my-db -a my-asset JOB_ID
```

### data-catalog ros2 promote

Copy a succeeded or capped job's outputs into a folder of the asset as ordinary file copies, so they get versions and file indexing like any copied file. The default folder is beside the bag. The API copies up to 200 files a call; the command repeats until every output is copied. A folder that already holds a file is refused before anything is copied; an output skipped for its name, size or a clash is listed with its reason, and the command then exits 1. Only the user who started the job, or a user who may also update the asset, can promote it; for anyone else the job is not found.

| Option                 | Description                                                 |
| ---------------------- | ----------------------------------------------------------- |
| `-d`, `--database-id`  | Database ID (required)                                      |
| `-a`, `--asset-id`     | Asset ID (required)                                         |
| `--destination-folder` | A folder of the asset, starting and ending with `/`         |
| `--key`                | Promote only this output, as `status` lists it (repeatable) |

```bash
vamscli data-catalog ros2 promote -d my-db -a my-asset JOB_ID --destination-folder /recordings/run_0-images/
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
