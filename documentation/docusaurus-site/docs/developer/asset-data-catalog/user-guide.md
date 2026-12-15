---
sidebar_label: User Guide
---

# Asset Data Catalog User Guide

:::note In development

This page is a stub for the Asset Data Catalog add-on, which is in development and ships with that add-on. Nothing it names (configuration keys, routes, commands, tools) is available in this release.

:::

This page documents the Data tab, the database data catalog page and querying.

## The Data Catalog capability

An asset opts in to the catalog with the **Data Catalog** capability (`dataCatalogued`). It appears in the asset capability controls of the web app, the CLI and the MCP server while the add-on is on, with the helper text the registry carries: what it builds, which files it considers, what it produces and what removing it does.

:::note In development

Turning the capability on is accepted and stored, and the asset carries it. In this release nothing acts on it: no catalog run starts, no catalog is built and no table is registered, and the `/addon/data-catalog/` routes still answer 404 to a caller who holds the route. The pipeline that acts on the capability ships with a later part of the add-on.

:::

With the add-on off, the capability is still listed by `/secure-config` with `available` false, so the web app can label a capability an asset already carries as not available in this deployment; nothing offers it for turning on.

Who may turn it on, and for which assets:

-   **The database must allow it.** A database created after the add-on is on allows the capability when its bucket suits it, and its default list stays empty, so a new asset gets it only when someone turns it on or an administrator adds it to the database's default list. Assets that bucket sync creates for a new folder written straight to the bucket get the database's default list: none while the list is empty, and the capability once the list holds it. A database that already exists allows nothing until an administrator adds `dataCatalogued` to its allowed list.
-   **The caller needs the reprocess route.** Adding or removing the capability on an asset needs the asset `PUT` and `POST /addon/data-catalog/database/{databaseId}/assets/{assetId}/reprocess`. The API decides this on each call; the web app only shows a control from that answer.
-   **The asset's bucket must be eligible.** The bucket must be in the deployment's Region (Athena and Glue read table locations in that Region, so a bucket elsewhere would make every query a cross-Region read), and S3 versioning must be `Enabled`, because the catalog pins every file to an object version. The check runs only for a request that adds the capability, so an asset that already carries it is not refused on an unrelated save.
-   **The asset's location must be one the catalog can address.** The API refuses with `CAPABILITY_NOT_AVAILABLE_FOR_ASSET` when the location is not stored, is a single file, is being moved, is also the location of another asset, or is a custom location before the location index is built. The answer never says which of these applies.

## Permission templates

Two constraint templates for the add-on's routes ship in `documentation/permissionsTemplates/`. Each takes the single variable `ROLE_NAME`. Each is imported beside a core template, which supplies the Tier 2 database and asset constraints and the `web` rows; the add-on templates add only the API routes. Tier 2 still decides which databases and assets each route reaches.

| Template                     | File                               | Constraints | Grants                                                                                                                                                                                                                                                          |
| ---------------------------- | ---------------------------------- | ----------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Asset Data Catalog Read Only | `asset-data-catalog-readonly.json` | 3           | `GET` on every `/addon/data-catalog/` route; `POST` on the asset query, database query and query resolve routes; `GET` and `POST` on `/auth/loginProfile`; plus the core `bucket` read every shipped role template carries                                      |
| Asset Data Catalog User      | `asset-data-catalog-user.json`     | 4           | `GET` and `POST` on every `/addon/data-catalog/` route (queries, resolve and reprocess); `DELETE` on `/addon/data-catalog/queries/` (cancel a query); `GET` and `POST` on `/auth/loginProfile`; plus the core `bucket` read every shipped role template carries |

```bash
python tools/permissionsSetup/apply_template.py \
    --template documentation/permissionsTemplates/asset-data-catalog-user.json --role-name data-catalog-user
```

`apply_template.py` creates the role when it does not exist and then imports the constraints, so two templates applied to the same `--role-name` work in either order. `vamscli role constraint template import` imports constraints only and answers 400 `TemplateRoleNotFound` when the role does not exist, so create the role first. A role that holds a core template and an Asset Data Catalog template lists two `<role>-buckets` constraints of the same content, which changes nothing it can reach. A read-only role can run and resolve queries but cannot reprocess an asset or cancel a query. In a deployment with the add-on enabled, the seeded basic read-only role gets the same read routes.

## schema.json reference

An asset describes its tables in `catalog/schema.json`, relative to the asset's folder. The pipeline writes one when the asset has none (`"writtenBy": {"kind": "inferred"}`), and a file you write is never overwritten. A file that is not valid makes `catalog/` a folder the catalog does not own, and the asset fails with `DataCatalogFolderConflict` until it is fixed.

```json
{
    "schemaVersion": 1,
    "tables": [
        {
            "name": "imu",
            "source": "extract",
            "format": "mcap",
            "location": "bag/",
            "match": ["bag/*.mcap"],
            "columns": [{ "name": "t_ns", "type": "bigint", "nullable": false }]
        }
    ]
}
```

| Key             | Rule                                                                                                                                                                                                      |
| --------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `schemaVersion` | `1`.                                                                                                                                                                                                      |
| `tables`        | 0 to 64 tables. An empty list catalogs the asset in `file_index` only.                                                                                                                                    |
| `name`          | `^[a-z][a-z0-9_]{0,62}$`, unique, and not `file_index`.                                                                                                                                                   |
| `source`        | `extract` (the pipeline reads the matched files into Parquet), `inPlace` (Athena reads your Parquet, CSV or JSON Lines folder as it is) or `catalog` (your Parquet files under `catalog/tables/<name>/`). |
| `format`        | `parquet`, `csv`, `jsonl`, `mcap` or `bag`. `mcap` and `bag` need `extract`; `inPlace` takes `parquet`, `csv` or `jsonl`; `catalog` takes `parquet`.                                                      |
| `location`      | A folder ending in `/`, inside the asset: no `..` or `.` segment and no empty segment. A `catalog` table uses `catalog/tables/<name>/`.                                                                   |
| `match`         | 1 to 32 asset-relative globs. Required for `extract` and `inPlace`.                                                                                                                                       |
| `columns`       | 1 to 512 columns with a lower-case `name`, a Hive `type` and an optional `nullable` (default `true`), `description` and `role`.                                                                           |
| `timeColumn`    | A declared integer column (with `timeUnit` `ns`, `us`, `ms` or `s`) or a `timestamp` column (with `timeUnit` `timestamp`). An `extract` table may name `log_time_ns` or `publish_time_ns`.                |
| `csv`           | `separatorChar`, `quoteChar`, `escapeChar` (one character each) and `header` (default `true`).                                                                                                            |

A type is `boolean`, `tinyint`, `smallint`, `int`, `bigint`, `float`, `double`, `string`, `binary`, `date`, `timestamp`, `decimal(p,s)` (`p` up to 38), `array<T>`, `map<K,V>` (a scalar key) or `struct<name:T,...>`, nested at most 4 deep, with no spaces.

Checks beyond the structure above: an `extract` table does not declare `relative_key`, `version_id`, `log_time_ns`, `publish_time_ns` or `sequence` (the extractor adds them); column names are unique within a table; a table whose source is `inPlace` or `catalog` shares or nests its folder with no other table (Athena reads such a folder recursively), while `extract` tables may name one source folder together, as an MCAP file with several topics does; an `inPlace` folder has no `catalog` segment. The file is at most 256 KiB of UTF-8 JSON with no `NaN` or `Infinity`. `role`, `description` and `writtenBy` do not change the catalog's `schemaHash`.

Athena reads a table folder recursively and skips names below it that start with `_` or `.`. An asset's own folder may hold such a name, and a Location is passed to Athena as it is, so spaces, quotes, `+`, `%`, `#` and non-ASCII characters in a path are read normally.

## Querying: DSL reference

A query is a JSON body (at most 64 KiB). It never holds SQL: a `sql` key is ignored and reported as the warning `ignoredField:sql`.

```json
{
    "table": "imu",
    "select": [
        { "kind": "column", "ref": { "column": "t_ns" }, "as": "time" },
        { "kind": "column", "ref": { "column": "meta", "mapKey": "source" } }
    ],
    "where": {
        "kind": "and",
        "args": [
            { "kind": "cmp", "ref": { "column": "t_ns" }, "op": "ge", "literal": 1000 },
            { "kind": "text", "ref": { "column": "frame" }, "op": "startsWith", "literal": "base_" }
        ]
    },
    "orderBy": [{ "ref": { "column": "t_ns" }, "direction": "asc" }],
    "limit": 100
}
```

-   **Modes.** `rows` (default) takes column projections. `aggregate` needs at least one aggregate projection (`count`, `countDistinct`, `sum`, `min`, `max`, `avg`), and each column projection must be in `groupBy`. `countDistinct` is approximate and adds the warning `approximate:countDistinct`. A `groupBy` item may be a plain column, a struct field or a map key (`mapKey`) of a scalar type; the column or key must also be in `select` (a map key that is only grouped or ordered by answers 400), and an aggregate query may order by an aggregate alias or by a grouped column. `files` ignores `select` and returns the identity of the matching files.
-   **Predicates.** `and`, `or` (2 to 20 arguments), `not`, `cmp` (`eq`, `ne`, `lt`, `le`, `gt`, `ge`), `in` (1 to 100 literals, optional `negate`), `between` (two literals), `null` (optional `negate`), `text` (`startsWith`, `contains`, `endsWith`; `%`, `_` and `\` in the literal match themselves), `arrayContains` and `timeRange` (a half-open range `[from, to)`).
-   **References.** `column`, with `field` for a struct path (up to 3 names) and `mapKey` for a value of a `map<string,T>` column. On a map of strings, a numeric literal compares the value as a number and a value that is not a number never matches.
-   **Literals.** A string, an integer, a finite number, a boolean, or `{"kind": "date" | "timestamp" | "decimal", "value": ...}` (a timestamp has an offset and at most millisecond precision). The literal must fit the column type: an integer column takes integers in its range, a double takes integers and numbers, and a string column takes strings. A decimal literal has at most 38 digits and must also fit the column: with a column `decimal(p,s)`, the literal's integer digits (leading zeros do not count) and fraction digits must satisfy `max(p-s, integer digits) + max(s, fraction digits) <= 38`, otherwise the request is refused. A literal with more fraction digits than `s` compares exactly, so it may match no row. The bound is strict: a literal with an extreme number of fraction digits is refused even where Athena would accept it. A `float` column is compared with a double, so `f = 0.1` may not match a stored single-precision `0.1`; use `between` or a `double` column. A string literal is never trimmed, but text that is not valid Unicode (a lone surrogate) is refused.
-   **Column types.** Integer columns support comparison, `in`, `between`, `null` and, for a declared time column, `timeRange`. Strings add `text`. Booleans support `eq`, `ne` and `null`. Dates and timestamps support comparison, `in`, `between`, `null` and `timeRange`. Arrays support `arrayContains` and `null`. `binary` and whole maps and structs support `null` only.
-   **Output.** A string or binary value is cut at 2,048 characters, and an array, map or struct is returned as JSON text cut the same way; the query projects one character more than that so the results route can tell a cut cell from one that fits exactly, and it adds the warning `truncated:cells` to the page (see Results, paging and file resolution). Grouping by a map key groups on that cut value, so two values that share their first 2,048 characters fall into one group; a plain or struct column is grouped on its full value. A projection list holds at most 64 items, and at most 16 when one of them is an array, map, struct or binary column.
-   **Limits.** 200 predicate nodes, depth 8, 200 literals (a `timeRange` counts two), `limit` 1 to 10,000 (1 to 1,500 in `files` mode), 8 `groupBy` columns and 4 `orderBy` keys.

A request the API cannot accept answers 400 `DATA_CATALOG_QUERY_INVALID` with a message that names the part of the request and never repeats a value or a column name that is not in the table.

## Query scopes

A query reads one asset or one database. The API decides the scope on every call from the caller's permissions; nothing in the request widens it.

-   **Asset scope.** The caller needs `GET` on the asset (see [permissions model](../../concepts/permissions-model.md)), and the asset must be live, not archived, and carry the Data Catalog capability. A missing asset and an asset the caller may not read get the same answer. A removed capability hides the asset from an asset query at once, before its catalog is deregistered. A database query reads asset rows with an eventually consistent read, so a removed capability, an archive or a changed tag reaches it within seconds.
-   **Database scope.** The caller needs `GET` on the database. The API then classifies the caller's asset `GET` permissions on that database: **FULL** (every asset), **NONE** (no asset, a 403) or **PARTIAL** (some assets, or the policy cannot be decided in advance). FULL checks each candidate only for being live, not archived and carrying the capability. PARTIAL also checks each candidate with the caller's asset permissions, so a role limited by tag, name or type sees only the assets it may read. A role whose asset permission is written as `databaseId equals <database>` is classified PARTIAL, so its database queries check each asset.
-   **Cap and budget.** A database query covers at most 5,000 assets (`maxAssetsPerDatabaseQuery`), counted over live assets the caller may read, and the list is read within 5 seconds. Above either limit an `aggregate` query answers 400 `DATA_CATALOG_SCOPE_TOO_LARGE`. A `rows` or `files` query for a FULL caller reads the whole database and drops rows of assets that are no longer live or no longer carry the capability, page by page. For a PARTIAL caller it covers the first 5,000 readable assets in asset id order and carries the warning `truncated:assets`. A page that dropped rows carries `truncated:rows`.
-   **When nothing is readable.** A database query over no readable asset answers 200 with the status `SUCCEEDED` and no rows. No Athena query runs, no slot is taken and nothing is scanned.
-   **503.** The API shrinks an answer only with a warning (`truncated:assets`, `truncated:rows`, `excluded:quarantined`). It answers 503 and returns no partial answer when it cannot read the asset rows or the compliance state in full, when it could not evaluate the caller's permissions, or when the quarantine setting of the function is missing.
-   **Every page is checked again.** Each page of rows and each file resolution re-runs the caller's permissions on the stored query, so a caller whose permissions were narrowed or removed after the query started stops receiving rows from the next page, and assets archived, stripped of the capability or quarantined since the query started are dropped.
-   **Audit cost.** A caller denied on many assets of a database produces one authorization-log record for each denied asset it was checked against (written in batches, bounded by the cap and the 5 second budget).
-   **Quarantine.** While the compliance quarantine block is on (`app.compliance.quarantineBlocksDownload`), a database query leaves quarantined assets out, reports the warning `excluded:quarantined` only when the caller may read an excluded asset, and drops their rows from later pages. A query on a quarantined asset is refused with "Asset is quarantined and cannot be queried". An asset with a granted exception is queried as usual. A quarantined asset is still cataloged.

## Starting, watching and stopping a query

A query runs in the background and the call that starts it returns at once. Nothing in the API waits for Athena.

-   **Start.** `POST /addon/data-catalog/database/{databaseId}/assets/{assetId}/queries` queries one asset (any of its tables, and `file_index`). `POST /addon/data-catalog/database/{databaseId}/queries` queries the readable assets of a database and accepts the `file_index` table only; any other table name answers 400 `DATA_CATALOG_QUERY_INVALID` with the message "Unknown table", as does a table the asset has not registered. Both return `queryId`, `status` (`QUEUED`, or `SUCCEEDED` for a database query that reads no asset) and `warnings` (an asset query also returns `catalogStatus`). An asset whose catalog is still being built is queried with the warning `catalog:building`, and a query on an asset whose catalog was deregistered answers 400 `DATA_CATALOG_NOT_ENABLED_FOR_ASSET`.
-   **Status.** `GET /addon/data-catalog/queries/{queryId}` returns `queryId`, `status` (`RUNNING`, `SUCCEEDED`, `FAILED` or `CANCELLED`; Athena's own `QUEUED` is reported as `RUNNING`), `scope` (`databaseId`, `assetId`, `assetCount`), `mode`, `dataScannedInBytes`, `code`, `message`, `createdAt` and `completedAt`. `code` is `DATA_CATALOG_BYTES_SCANNED_LIMIT_EXCEEDED` for a query the workgroup cut off at `query.bytesScannedCutoffPerQuery`, and `null` for every other failure and for a cancel. `message` is a fixed text: "The query failed.", "The query exceeded the bytes-scanned limit." or "The query exceeded the maximum runtime."; Athena's own reason text is never returned. Poll with a back-off of 1, 2, 4 seconds, capped at 10.
-   **Cancel.** `DELETE /addon/data-catalog/queries/{queryId}` stops every running part of the query and returns `queryId` and `status`. A query that had already finished keeps its result: the answer then shows `SUCCEEDED`, `FAILED` or `CANCELLED` as recorded. A cancelled query is still billed by Athena for the data it scanned, and it is charged to your hourly budget at that figure (see the next item).
-   **Only the creator.** A query is visible to, and stoppable by, the user who started it. Anyone else, an unknown id and an expired record get the same 404 (`DATA_CATALOG_QUERY_NOT_FOUND`). Each status and cancel call also checks the caller's permissions on the stored scope again, so a caller who lost access to the asset or database gets 403.
-   **Slots and 429.** At most `query.maxConcurrentQueries` queries run in the deployment and `query.maxConcurrentQueriesPerUser` per user. A start with no free slot answers 429 with the code `DATA_CATALOG_CONCURRENCY_LIMIT`, `Retry-After: 5` and `retryAfterSeconds: 5`. The hourly budget `query.maxBytesScannedPerUserPerHour` (0 turns it off) counts the bytes a user's queries scanned in the clock hour in which they started. Athena reports what a query scanned only when it has ended, so the figure of a query that is stopped (a cancel, the runtime cap, a takeover, or a part stopped because another part failed) is read again after the stop has taken effect. If that final figure cannot be read in time, the query is charged `query.bytesScannedCutoffPerQuery`, the most one query can scan, and its record carries `dataScannedEstimated: true` (a fallback: normally the final figure is read after the stop); a start-then-cancel loop therefore cannot run free. When it is used up the start answers 429 with `DATA_CATALOG_BYTES_BUDGET_EXCEEDED` and `Retry-After` set to the seconds to the next hour. The counter is updated when a query ends, so queries already running can take a user above the budget by up to the per-user slots times the per-query cutoff. Neither 429 is retried by the web app or the CLI.
-   **503.** The API answers 503 `Service unavailable` when it cannot read or write the query table, read the asset table, read the quarantine state, reach Athena or Glue, or finish inside its time budget. A request stops calling dependencies after about 6 seconds and cleans up inside 4 more. Each call to DynamoDB, Glue or Athena is cut off at 6 seconds, name lookup and every address of the endpoint included, and the audit record is flushed within 1.5 seconds, so a request ends within about 23.5 seconds of its own calls, which leaves a margin under the 29 second API limit for a cold start. A timeout or a connection error is a 503 like any other, and the call can be repeated. What a 503 leaves behind depends on the start. A start that never reached Athena (a connect timeout or an unreachable endpoint) is a definite failure: both slots are freed at once and nothing is held. A start whose request left but whose answer was lost (a read timeout, a closed connection, a TLS error after the request was sent, or a call cut off at 6 seconds) is repeated once under the same client token, so it cannot start a second query; if the repeat fails too, or is refused, Athena may be running a query the API cannot name, so the record and both slots are kept until the runtime cap, when the reaper ends the record. Such a query is bounded by the workgroup's bytes-scanned limit and is not counted toward the hourly budget, and the caller who got the 503 cannot read it (the id was never returned). The API cannot always tell that nothing was sent, and then it keeps the slots on the safe side: a TLS handshake with Athena that fails (for example a certificate the function does not trust) or takes longer than half a second, and a start that waited 6 seconds behind other calls still running in the same function, are treated like a lost answer. A deployment whose connection to Athena fails this way on every start answers 503 and then 429 once each user's slots are held. Each such start keeps one of the deployment's query slots for `query.maxQueryRuntimeSeconds` plus one minute; the reaper runs every 5 minutes. While Athena is degraded, a few failed starts can hold every slot, and new starts answer 429 `DATA_CATALOG_CONCURRENCY_LIMIT` until those slots are freed. Authorization checks and the quarantine read run on shared clients with the SDK's own timeouts and are not part of this bound.
-   **Runtime cap and the reaper.** A query that runs longer than `query.maxQueryRuntimeSeconds` is stopped and reported `CANCELLED` with the message above, by the next status call or by the reaper, which runs every five minutes, looks at the query behind each deployment slot and records finished queries nobody polled. The worst case for a query nobody polls is the runtime cap plus one reaper interval. A slot whose lease expired is taken over only after its previous owner was stopped and recorded. The reaper reads the 200 slot rows the configuration allows, so a query that holds a slot above a limit that was lowered since is still observed, recorded and freed. One query that cannot be observed (a timeout, for example) is counted and logged and the pass goes on with the others.
-   **Quarantine.** While the compliance quarantine block is on, an asset query on a quarantined asset answers 400 with the message "Asset is quarantined and cannot be queried" (no `code`), unless an exception was granted. A database query leaves quarantined assets out and returns the warning `excluded:quarantined`.
-   **Disconnected bucket.** An asset query on an asset whose bucket registration is disconnected or retired answers the 409 that every VAMS route gives for such a bucket, and starts nothing. A database query, a status call and a cancel are not affected.
-   **Order of the checks.** The body is validated first (a malformed body answers 400 whatever the caller may read, and the same 400 for a database that does not exist), then the route, then the caller's permissions on the asset or database. A caller who holds the route but no grant therefore sees the body error for an invalid body; nothing about the asset or database is revealed by it.
-   **Row counts.** A finished query's record carries `chunkOutputRows` (the row count of each part). Athena can answer a finished query's runtime statistics without them for a moment, so the API reads them up to three times at the terminal write and logs when they are still missing; the record is written without them in that case. The results route reads them again from Athena when they are missing (and keeps them), and reports a count it still cannot read as unknown: the answer's `truncated` is then `true`, never `false`.
-   **Records.** A query record lives for `query.resultsRetentionDays` days. It keeps the scope, the SQL's digest and the Athena execution ids, never the request, a literal or the list of assets.

## Results, paging and file resolution

Two routes serve a query that has `SUCCEEDED`. Both belong to the user who started the query and answer the same 404 (`DATA_CATALOG_QUERY_NOT_FOUND`) as the status route for any other caller, an unknown id and an expired record. Before the query has succeeded, both answer 400 `DATA_CATALOG_QUERY_INVALID` with "Query results are available only after the query succeeds" (a failed or cancelled query included).

-   **Results.** `GET /addon/data-catalog/queries/{queryId}/results?startingToken=...&pageSize=...` returns `columns` (the names and types you asked for, never a physical name), `rows`, `NextToken`, `truncated` and `warnings`. `pageSize` is 1 to 1,000 and defaults to 200. Send the `NextToken` of a page back as `startingToken` to read the next page; a `NextToken` of `null` marks the last page. A page can be shorter than `pageSize`: it ends at the end of one Athena page or one part of the query, or early when the response would pass its size ceiling (about 5 MiB). Keep reading until `NextToken` is `null`, whatever the page length. Each call makes one Athena read.
-   **The token.** `startingToken` is bound to the query it came from. A token from another query, a token that was changed and a token Athena does not know answer 400 "Invalid paging token", and the text never says which check failed. A token is not a permission: every page checks your access again.
-   **Values.** Integers beyond 2^53 - 1 (9,007,199,254,740,991), either sign, arrive as strings, so a browser never rounds them. A `NaN` or infinite double arrives as the text `NaN`, `Infinity` or `-Infinity`, and a decimal as a string with its digits. Timestamps without a zone are ISO 8601 UTC (`2026-01-02T03:04:05.678Z`). A NULL is `null`. Arrays, maps, structures and JSON values arrive as the text Athena returns. A cell longer than 2,048 characters is cut and the page carries the warning `truncated:cells`.
-   **`truncated`.** `true` when a part of the query returned as many rows as its `limit`, so more rows may exist. It reports only the limit. When the row counts of the query are not known the answer is `true`.
-   **Warnings.** `approximate:*` (the query used an approximate function, for example `approximate:countDistinct`), `truncated:assets` (a database query left assets out because of the key cap), `truncated:cells`, `truncated:rows` (this page left out rows of assets you can no longer read), `excluded:quarantined` and `order:perChunk` (a multi-part query with an `orderBy` is ordered inside each part only; parts are returned one after the other). A warning describes what a scope or page left out or reordered and never sets `truncated`.
-   **Your access, on every page.** A database query is filtered page by page against what you may read at that moment: a row of an asset that is archived, no longer catalogued, denied to you now or quarantined is left out, whatever your access was when the query started. An aggregate over a database carries no asset column and is returned as computed when the query started. When your access to the whole scope is gone the call answers 403.
-   **Aggregates keep what they computed.** A database aggregate cannot be filtered page by page, so for as long as its record lives, `query.resultsRetentionDays` days after the query started (7 by default; the record's `expiresAt`), its counts, sums and group values still include assets that were quarantined, archived, denied to you or stripped of the capability after it ran. They are what you were allowed to read when it ran. Start a new aggregate to get the current picture; an administrator can shorten `query.resultsRetentionDays` to shorten the window.
-   **Quarantine.** While the compliance quarantine block is on, results and resolution of an asset query whose asset is now quarantined answer 400 "Asset is quarantined and cannot be queried", even for a query that started before the quarantine. A rows or files database query leaves the asset's rows out of each page with `excluded:quarantined`. An aggregate computed before the quarantine is returned as computed, since its rows name no asset.
-   **Results that expired.** Athena keeps results for `query.resultsRetentionDays` days. When they are gone, the same 404 as an unknown query answers.
-   **Assets nested in an asset.** The files an asset holds inside the folder of another asset belong to the inner asset, whether or not you may read the inner asset. A table that reads a folder in place reads every object under it, so a query on such a table answers 400 `DATA_CATALOG_QUERY_INVALID` ("This table reads a folder that another asset also holds, so it cannot be queried.") while another asset lies inside the folder (no slot is taken and nothing runs). If one is created after the query ran, resolution leaves its files out, as does a files query's page; an answer for those looks the same as an answer with no such file. A query on such a table is refused for every non-extract table of the asset (in place and catalog tables) even when you can read the nested asset; the remedy is to query the `file_index` table, or to move the table's folder. Resolution applies the same rule to the identities of `file_index` and extract tables of an asset query, so a stale row that names a file a nested asset now holds is left out (a database query resolves from `file_index` rows and has no such check). Two live assets stored at exactly the same location are not treated as nested, the rule the download route uses. The check uses the location index the download route uses; it is as complete as that index.
-   **Resolution.** `POST /addon/data-catalog/queries/{queryId}/resolve` takes the optional body `{"startingToken": ..., "pageSize": ...}` and applies to a `files` query only (any other mode answers 400 "Only a files-mode query can be resolved"). It returns `files`, each `{databaseId, assetId, relativeFileKey, versionId}`, and `NextToken`, with the same paging rules as the results. On the results route, a `files` query over an in-place table returns one empty row per file the asset can name, the same files `resolve` returns: paths outside the asset's folder, in a nested asset, or with an empty or dot segment are not counted, and the page carries no warning for them: a table registered over a folder that holds none of the asset's files answers exactly as an empty table does, in rows, warnings and `NextToken`. To keep the pages of such a table from showing how many objects the folder holds, the API reads on, inside the request's time budget (at most eight further pages), until a page has rows or the end; only past that bound does a page with no rows still carry a `NextToken`. A row that names a file in the asset's own folder resolves to its path in the asset (`/runs/day 1/a+b.csv`: a space, `+`, accents and `#` are kept as they are, never encoded). A table that reads files in place gives `versionId: null`, which means the latest version. A path outside the asset's folder, a path with an empty folder name (`runs//a.csv`; such a file is not catalogued), a path with a `.` or `..` segment and a duplicate are left out, never guessed. A path or key longer than 2,048 characters is never resolved, because the cell would have been cut and a cut path names another file.
-   **Disconnected bucket.** Resolving an asset query whose asset sits in a disconnected or retired bucket answers the 409 of the download route for that bucket. Results are still served. A database query resolves from the file index and reads no bucket registration.
-   **Downloading.** The API never mints a download link. To read a resolved file, send its keys to `POST /database/{databaseId}/assets/{assetId}/download` with `downloadType: "assetFile"` and `keys: [{key, versionId}]`. One request takes at most 1,500 keys, and it is also refused with 400 "Download request too large; split the keys across several requests" when its answer would pass the route's response size limit, which long keys reach below 1,500. A client that feeds resolved files to the download route splits the keys of a refused request and sends the halves.
-   **Audit.** Each successful call records one `read` action under the entity type `search` (`dataCatalogQueryResultsGet` and `dataCatalogQueryResolve`), with the query id, the page size and whether the call continued a read. The token and the rows are never recorded.
-   **Slow pages.** A results read that does not come back in time, or that Athena fails on its side, is repeated once with the same token and half as many rows (never fewer than the page's skip); a page that is too wide for one read therefore comes back smaller instead of failing every time. The read is repeated only while the request's time budget has room.
-   **503.** The API answers 503 `Service unavailable` when Athena, DynamoDB or the quarantine state cannot be read in time, or when the assets of a page cannot be decided in full (a page is then never served unfiltered). Repeat the call.

## How file changes reach the catalog

A file subscriber reads the S3 events that bucket sync forwards for catalog-enabled buckets and decides what each one means for the catalog. It looks at what the file is now, not at the event name: a file that is current is launched, a file that was archived has its catalog rows marked archived, and a file whose last version was deleted has its rows removed.

| Change                                                                                                                                   | What the catalog does                                                                                                               |
| ---------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------- |
| A file is uploaded, copied, moved, renamed, restored from the archive, reverted, or written by any workflow other than the catalog's own | A single-file run for the file's current version.                                                                                   |
| A file is archived                                                                                                                       | The file's catalog rows are marked archived. The next whole-asset run leaves them out.                                              |
| A file's last version is deleted                                                                                                         | The file's catalog rows are removed.                                                                                                |
| A file is archived or deleted and the asset itself was archived first                                                                    | Nothing. The asset is no longer catalogued, so there is nothing to keep in step.                                                    |
| `catalog/schema.json` changes                                                                                                            | A whole-asset run, unless the schema's hash equals the one the catalog already holds.                                               |
| Only the file's metadata changes (for example its primary type)                                                                          | Nothing.                                                                                                                            |
| The catalog writes under `catalog/` (parts, the file index, `schema.json`)                                                               | Nothing. The catalog's own writes carry the catalog workflow's stamp, so they never start another run.                              |
| Someone else writes, replaces or deletes a part file in a table's current folder                                                         | The affected source files are launched again (`catalogEdit`), or the file index is restored, or the next reconcile checks coverage. |
| A file in a table folder you supplied (`catalog/tables/{table}/`) is added, replaced or removed                                          | The file is catalogued as a source file of its own, or its rows are dropped.                                                        |

A key is catalogued under its exact name. A space, `+`, `%`, `#` or a non-ASCII character in a file name or folder name does not change which file the catalog holds, and two names that differ only by such a character stay two files.

These changes are left out, and the subscriber counts each one under its own name in a `dataCatalogMetrics` log line so you can see how often it happens:

-   A file whose path in the asset has an empty folder name (`a//b.csv`, metric `emptySegment`) or a `.` or `..` folder name (`nonCanonicalPath`). These names cannot be told apart from another file's.
-   A version written by relocating the asset's folder (`relocatedVersion`). The same bytes were already routed at their old key.
-   A file in a location that more than one asset claims (`ambiguousLocation`).
-   Every file of a bucket registration that is not connected (`bucketNotConnected`).
-   Preview companions, folders such as `preview/`, and staged uploads (`pathSkip`).
-   A file the subscriber cannot place in any asset (`unboundKey`), or whose asset does not have the Data Catalog capability or is not enabled (`assetNotIndexable`).

### Bursts and coalescing

More than 20 single-file launches for one asset in a 60-second window become one whole-asset run (`coalesced`). The window starts at the first launch and restarts when it is older than 60 seconds, so a burst that spans several queue batches is counted as one. A file written by another workflow counts as a whole burst on its own, so a workflow that writes several output files coalesces from its second file. When a file is overwritten many times, only its current version is launched, once for each delivery batch.

A change that arrives while a whole-asset run is pending, and before that run has listed the asset, is absorbed by it: nothing is launched for it and it does not count in the window. The files a folder import finds are absorbed the same way, and an imported file whose current version the catalog already holds starts no run (`importAlreadyCataloged`).

A record the subscriber cannot read, because a registration lookup or an S3 read failed, goes back to the queue and is tried again. Removals for one asset are sent to the prune function in one call per delivery batch.

Catalog files count as asset content for compliance. The catalog's own writes carry the workflow stamp and are skipped as workflow output, but the prune function's deletions, or a table you provide yourself and write to, can start a compliance evaluation of the asset in a database whose bound schema evaluates automatically.

## Troubleshooting a stopped run

A catalog run that was stopped, or that timed out, ends without its pipeline end step. Its files stay claimed for up to 6 hours (the claim expiry), so a run started in that time reports them as `skippedClaimed` and marks the asset for the coverage check. The stopped run no longer counts against the 20 runs an asset may have working after the same 6 hours. The reconcile sweep releases the claims and deletes the run's folders sooner once it runs; to catalog the files at once, start a reprocess after the claim expiry.

An abort that reaches a catalog run after it finished leaves the workflow execution shown as aborted while the catalog holds the run's commit; the asset's Data Catalog status and its tables show what was committed.
