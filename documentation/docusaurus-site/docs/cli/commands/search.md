---
sidebar_label: Search
title: Search Commands
---

# Search Commands

Search assets and files using the dual-index Amazon OpenSearch Service system. VAMS maintains separate indexes for assets and files, allowing optimized queries and precise results per entity type.

:::note[Prerequisite]
The keyword commands (`search assets`, `search files`, `search simple`, `search mapping`) require Amazon OpenSearch Service to be enabled in your VAMS deployment. If the `NOOPENSEARCH` feature switch is enabled they exit with a "Search Disabled" error that names the alternative: `vamscli search nlp` or `vamscli assets list` when the `VECTORSEARCH` switch is on, `vamscli assets list` otherwise. `search nlp` is the exception: it requires the `VECTORSEARCH` feature switch instead and works with or without OpenSearch.
:::

---

## search assets

Search the asset index with general text search, advanced filters, metadata search, sorting, geospatial filtering, and pagination.

```bash
vamscli search assets [OPTIONS]
```

| Option                                 | Type    | Required | Description                                                                   |
| -------------------------------------- | ------- | -------- | ----------------------------------------------------------------------------- |
| `-q`, `--query`                        | TEXT    | No       | General text search query                                                     |
| `--metadata-query`                     | TEXT    | No       | Metadata search query in `field:value` format; supports `AND`/`OR`            |
| `--metadata-mode`                      | CHOICE  | No       | Metadata search scope: `key`, `value`, or `both` (default `both`)             |
| `--include-metadata` / `--no-metadata` | Flag    | No       | Include metadata fields in the general search (default: include)              |
| `--explain-results`                    | Flag    | No       | Include match explanations in results                                         |
| `--sort-field`                         | TEXT    | No       | Field to sort by (for example, `str_assetname`); omit to sort by `_score`     |
| `--sort-desc`                          | Flag    | No       | Sort descending (default is ascending when `--sort-field` is set)             |
| `--from`                               | INTEGER | No       | Pagination start offset (default: 0)                                          |
| `--size`                               | INTEGER | No       | Results per page (default: 100, max: 2000)                                    |
| `--filters`                            | TEXT    | No       | Advanced filters in query string or JSON array format                         |
| `--include-archived`                   | Flag    | No       | Include archived assets                                                       |
| `--favorites-only`                     | Flag    | No       | Only your own favorite assets (needs the `USAGEMETRICS` switch)               |
| `--include-metrics`                    | Flag    | No       | Add `isFavorite` (your star) to each asset hit                                |
| `--downloads-min`                      | INTEGER | No       | Only assets with at least this many downloads (an asset with none reads as 0) |
| `--downloads-max`                      | INTEGER | No       | Only assets with at most this many downloads                                  |
| `--last-upload-from`                   | TEXT    | No       | Only assets last uploaded on or after this ISO date or date-time              |
| `--last-upload-to`                     | TEXT    | No       | Only assets last uploaded on or before this ISO date or date-time             |
| `--geo-point`                          | TEXT    | No       | Geo point filter: `lat,lon` or `lat,lon,radiusMeters`                         |
| `--geo-bbox`                           | TEXT    | No       | Geo bounding box: `topLeftLat,topLeftLon,bottomRightLat,bottomRightLon`       |
| `--geo-geojson`                        | PATH    | No       | Path to a GeoJSON file (Geometry, Feature, or FeatureCollection)              |
| `--geo-relation`                       | CHOICE  | No       | Spatial relation: `intersects` (default), `within`, `contains`, `disjoint`    |
| `--output-format`                      | CHOICE  | No       | `table` (default), `json`, or `csv`                                           |
| `--json-output`                        | Flag    | No       | Output the raw API response as JSON                                           |

:::note
`--output-format json` and `--json-output` are equivalent: both emit the raw API response. Use `--output-format csv` to write comma-separated rows to standard output, suitable for redirecting to a file.
:::

`--query` is split at whitespace into words. Each word matches anywhere inside a value, and a record matches when at least one of the words does, so `-q "maintenance log"` finds a file whose metadata reads `night shift, maintenance log`. `*` and `?` are literal characters here. The same applies to `search files` and `search simple`.

### Filter syntax

The `--filters` option accepts two formats. A query string is converted to an OpenSearch `query_string` clause. A JSON array is sent as it is, and each item must be a `query_string` clause; the API rejects any other clause type, such as `term` or `range`, with a 400 error.

Identifier fields such as `str_databaseid` are analyzed text: the index splits an id on hyphens and ignores case, so a quoted id on the field itself also matches similar ids (`smoke-db` matches `smoke-db-2` and `Smoke-DB`). Filter an identifier on its `.keyword` subfield, which matches the exact, case-sensitive value.

**Query string format (recommended):**

```bash
--filters 'str_databaseid.keyword:"my-db"'
--filters 'str_databaseid.keyword:"my-db" AND str_assettype:"3d-model"'
--filters 'list_tags:("training" OR "simulation")'
--filters 'str_assetname:model*'
--filters '(str_assettype:"3d-model" OR str_assettype:"texture") AND str_databaseid.keyword:"my-db"'
```

**JSON array format (one `query_string` clause per item; the items are combined with AND):**

```bash
--filters '[{"query_string": {"query": "str_assettype.keyword:\"3d-model\""}}]'
--filters '[{"query_string": {"query": "bool_has_asset_children:true"}}]'
--filters '[{"query_string": {"query": "str_assettype.keyword:\"3d-model\""}}, {"query_string": {"query": "bool_isdistributable:true"}}]'
```

### Metadata search

`--metadata-query` searches indexed metadata fields. The query supports `AND`/`OR` operators within the metadata group, and the group as a whole is combined with `--query` and `--filters` using `AND` logic. `--metadata-mode` controls whether the query matches metadata field names (`key`), field values (`value`), or both (`both`, the default). `field:value` terms are parsed only in `both` mode; in `key` and `value` mode each `AND`/`OR` term is a field name or a value. A value of several words is one value: `Plant:Line 3` matches that exact value, `Plant:Line 3*` a value starting with `Line 3`, and a `value`-mode term without wildcards a record whose values contain every word. In `search simple`, a wildcard value of `--asset-name`, `--asset-id`, `--asset-type`, `--file-key` or `--tags` matches a record whose field holds every word (`--asset-name "gearbox hous*"`).

A value wrapped in one pair of double quotes is matched exactly: `--metadata-query '"SBXC-325"'` and `--metadata-query 'ProjectCode:"SBXC-325"'` match a value that is exactly `SBXC-325`, in `value` mode too, and `--metadata-value '"Line 3"'` matches the whole value `Line 3` and not `Line 30`. Inside the quotes `*` and `?` are literal characters. The same holds for the `search simple` options above. Put single quotes around the argument so the shell passes the double quotes on.

The key may be given bare, with the `MD_` / `AB_` entity prefix, or with a type prefix; all three address the same field. See [Search field reference](#search-field-reference).

```bash
# Exact field:value match, key given bare
vamscli search assets --metadata-query "product:Training"

# The same field, addressed with the entity prefix and with a type prefix
vamscli search assets --metadata-query "MD_product:Training"
vamscli search assets --metadata-query "MD_str_product:Training"

# Wildcard in the metadata value
vamscli search assets --metadata-query "MD_str_product:Train*"

# Multiple metadata conditions (both must match)
vamscli search assets --metadata-query "MD_str_product:Training AND MD_num_version:1"

# Multiple metadata conditions (either may match)
vamscli search assets --metadata-query "MD_str_color:red OR MD_str_color:blue"

# Match metadata field names only
vamscli search assets --metadata-query "product" --metadata-mode key

# Match metadata field values only
vamscli search assets --metadata-query "Training" --metadata-mode value

# An exact value: the double quotes inside the single quotes reach the search
vamscli search assets --metadata-query '"SBXC-325"'

# Combine text query with metadata search (both must match)
vamscli search assets -q "model" --metadata-query "MD_str_category:Training"

# Exclude metadata from the general text search
vamscli search assets -q "model" --no-metadata
```

### Geospatial filtering

The `--geo-*` options filter results by the derived `geo_MD_location` field on each indexed document. The indexer populates that field from a `location` metadata key (GeoJSON or a `{latitude, longitude, altitude}` payload) or from individual `latitude` / `longitude` / `altitude` metadata fields. Provide exactly one of `--geo-point`, `--geo-bbox`, or `--geo-geojson`; supplying more than one is rejected as invalid parameters.

| Option           | Payload shape sent to the API                                                           |
| ---------------- | --------------------------------------------------------------------------------------- |
| `--geo-point`    | `{ point: { lat, lon[, radiusMeters] } }`                                               |
| `--geo-bbox`     | `{ bbox: { topLeft: { lat, lon }, bottomRight: { lat, lon } } }`                        |
| `--geo-geojson`  | `{ geoJson: <parsed file contents> }`                                                   |
| `--geo-relation` | Adds `relation` to the payload (`intersects` default, `within`, `contains`, `disjoint`) |

```bash
# Within 5 km of Seattle (point + radius)
vamscli search assets --geo-point "47.6062,-122.3321,5000"

# Inside a bounding box, requiring full containment
vamscli search assets --geo-bbox "47.7,-122.5,47.5,-122.2" --geo-relation within

# Inside an arbitrary GeoJSON polygon stored on disk
vamscli search assets --geo-geojson ./aoi.geojson

# Combined with text and metadata filters
vamscli search assets -q "tower" --metadata-query "MD_str_status:active" --geo-point "47.6,-122.3,2000"
```

### Examples

```bash
vamscli search assets -q "training model"
vamscli search assets --filters 'str_databaseid.keyword:"my-db" AND str_assettype:"3d-model"'
vamscli search assets -q "model" --sort-field "str_assetname" --sort-desc
vamscli search assets -q "model" --from 20 --size 50
vamscli search assets -q "model" --explain-results --json-output
vamscli search assets -q "model" --output-format csv > results.csv
```

---

## search files

Search the file index with file-specific filtering, metadata search, sorting, geospatial filtering, and pagination. Accepts the same options as `search assets`, including all `--geo-*` flags and `--metadata-query` / `--metadata-mode`.

```bash
vamscli search files [OPTIONS]
```

The options table is identical to [`search assets`](#search-assets), with three differences: `--include-archived` includes archived files, `--sort-field` typically targets file fields such as `str_key` or `str_fileext`, and `--favorites-only` limits the search to the files of your favorite assets and `--include-metrics` adds `isFavorite` to each file hit, which is the star of the file's asset (read-only; change it with `vamscli favorites`). `search files` takes `--downloads-min` and `--downloads-max` (Total Downloads of the file) but not the last-upload options. The `--size` maximum is 2000.

Usage counters are search fields on both indexes (`num_um_dl_count`, `num_um_fav_count`, `date_um_dl_last` and the others; see the search API's usage counters section). Sort with `--sort-field num_um_dl_count --sort-desc` and filter with `--filters 'num_um_fav_count:>=3'`. Counters in search can lag the API by a minute or more.

### File filter examples

```bash
vamscli search files --filters 'str_fileext:"gltf"'
vamscli search files --filters 'str_fileext:"png" AND str_databaseid.keyword:"my-database"'
vamscli search files --filters 'str_key:*texture* AND str_fileext:"png"'
vamscli search files --filters 'list_tags:("ui" OR "interface")'

# File size range in bytes, as JSON array items
vamscli search files --filters '[{"query_string": {"query": "num_filesize:[0 TO 1048576]"}}]'
vamscli search files --filters '[{"query_string": {"query": "num_filesize:[1048576 TO 10485760]"}}]'

# Metadata and geospatial
vamscli search files --metadata-query "MD_str_format:GLTF2.0"
vamscli search files --geo-bbox "47.7,-122.5,47.5,-122.2" --geo-relation within

# Text query and output formats
vamscli search files -q "texture" --sort-field "str_key"
vamscli search files -q "texture" --output-format csv > files.csv
```

---

## search simple

Simplified search interface with user-friendly parameters. Resolves to a single combined request across the asset and file indexes and is easier to use than `search assets` / `search files` for most needs.

```bash
vamscli search simple [OPTIONS]
```

| Option               | Type    | Required | Description                                                                |
| -------------------- | ------- | -------- | -------------------------------------------------------------------------- |
| `-q`, `--query`      | TEXT    | No       | General keyword search                                                     |
| `--asset-name`       | TEXT    | No       | Search by asset name                                                       |
| `--asset-id`         | TEXT    | No       | Search by asset ID                                                         |
| `--asset-type`       | TEXT    | No       | Filter by asset type                                                       |
| `--file-key`         | TEXT    | No       | Search by file key                                                         |
| `--file-ext`         | TEXT    | No       | Filter by file extension                                                   |
| `-d`, `--database`   | TEXT    | No       | Filter by database ID                                                      |
| `--tags`             | TEXT    | No       | Filter by tags (comma-separated)                                           |
| `--metadata-key`     | TEXT    | No       | Search metadata field names                                                |
| `--metadata-value`   | TEXT    | No       | Search metadata field values; a value in double quotes is matched exactly  |
| `--entity-types`     | TEXT    | No       | Entity types to search: `asset`, `file`, or `asset,file` (comma-separated) |
| `--include-archived` | Flag    | No       | Include archived items                                                     |
| `--geo-point`        | TEXT    | No       | Geo point filter: `lat,lon` or `lat,lon,radiusMeters`                      |
| `--geo-bbox`         | TEXT    | No       | Geo bounding box: `topLeftLat,topLeftLon,bottomRightLat,bottomRightLon`    |
| `--geo-geojson`      | PATH    | No       | Path to a GeoJSON file (Geometry, Feature, or FeatureCollection)           |
| `--geo-relation`     | CHOICE  | No       | Spatial relation: `intersects` (default), `within`, `contains`, `disjoint` |
| `--from`             | INTEGER | No       | Pagination start offset (default: 0)                                       |
| `--size`             | INTEGER | No       | Results per page (default: 100, max: 2000)                                 |
| `--output-format`    | CHOICE  | No       | `table` (default), `json`, or `csv`                                        |
| `--json-output`      | Flag    | No       | Output the raw API response as JSON                                        |

:::note
`--entity-types` accepts only `asset` and `file`; any other value is rejected as invalid parameters. When omitted, both indexes are searched.
:::

```bash
vamscli search simple -q "training"
vamscli search simple --asset-name "model" --entity-types asset
vamscli search simple --asset-type "3d-model" --entity-types asset
vamscli search simple --file-key "texture" --file-ext "png" --entity-types file
vamscli search simple --metadata-key "product" --metadata-value "Training"
vamscli search simple -d my-database --tags "simulation,training"
vamscli search simple --geo-point "47.6062,-122.3321,5000"
vamscli search simple -q "model" --output-format csv > results.csv
```

---

## search mapping

Retrieve the Amazon OpenSearch Service index mapping, listing the available fields and types for the asset and file indexes. Use this to discover field names for building `--filters` and sort queries.

```bash
vamscli search mapping [OPTIONS]
```

| Option            | Type   | Required | Description                             |
| ----------------- | ------ | -------- | --------------------------------------- |
| `--output-format` | CHOICE | No       | `table` (default), `json`, or `csv`     |
| `--json-output`   | Flag   | No       | Output the raw mapping response as JSON |

In `table` and `csv` modes the output lists each index, field name, and field type.

```bash
vamscli search mapping
vamscli search mapping --output-format csv > fields.csv
vamscli search mapping --json-output
```

---

## search nlp

Search files by meaning. The query is embedded with the deployment's Amazon Bedrock embedding model and ranked against the latest live version of every indexed file; `_score` is `1 - distance`. Works with or without Amazon OpenSearch Service; requires the `VECTORSEARCH` feature switch.

```bash
vamscli search nlp -q TEXT [OPTIONS]
```

| Option               | Type    | Required | Description                                                                                                                                                                                                                                                          |
| -------------------- | ------- | -------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `-q`, `--query`      | TEXT    | Yes      | Natural-language description of what to find (1–1000 characters)                                                                                                                                                                                                     |
| `--entity-type`      | CHOICE  | No       | `file` (default, one hit per file) or `asset` (file hits grouped by asset, best score kept)                                                                                                                                                                          |
| `-d`, `--database`   | TEXT    | No       | Restrict to a database ID; repeatable, at most 100. Intersected with the databases you can access                                                                                                                                                                    |
| `--include-archived` | Flag    | No       | Include archived files                                                                                                                                                                                                                                               |
| `--size`             | INTEGER | No       | Number of hits to return (1–100, default 25)                                                                                                                                                                                                                         |
| `--file-class`       | TEXT    | No       | Hard filter on the indexed file class; repeatable. One of `image`, `video`, `audio`, `document`, `text`, `data`, `tiles3d`, `raster`, `mesh`, `usd`, `cad`, `pointcloud`, `splat`, `ifc`, `other` (3D models are `mesh`, `usd` or `cad`); any other value is refused |
| `--file-ext`         | TEXT    | No       | Hard filter on the file extension; repeatable                                                                                                                                                                                                                        |
| `--no-segments`      | Flag    | No       | Match whole-file vectors only; skip video time windows and text chunks                                                                                                                                                                                               |
| `--no-enrich`        | Flag    | No       | Skip the OpenSearch enrichment step (the API field `enrich`, default on); hits then carry no OpenSearch fields                                                                                                                                                       |
| `--favorites-only`   | Flag    | No       | Only your own favorite assets and their files (needs the `USAGEMETRICS` switch; works without OpenSearch)                                                                                                                                                            |
| `--include-metrics`  | Flag    | No       | Add `isFavorite` (the asset's star) and the usage counters to each hit, read from the usage tables                                                                                                                                                                   |
| `--downloads-min`    | INTEGER | No       | Only hits with at least this many downloads (no downloads reads as 0)                                                                                                                                                                                                |
| `--downloads-max`    | INTEGER | No       | Only hits with at most this many downloads                                                                                                                                                                                                                           |
| `--last-upload-from` | TEXT    | No       | With `--entity-type asset` only: assets last uploaded on or after this ISO date or date-time                                                                                                                                                                         |
| `--last-upload-to`   | TEXT    | No       | With `--entity-type asset` only: assets last uploaded on or before this ISO date or date-time                                                                                                                                                                        |
| `--filters`          | TEXT    | No       | OpenSearch filters (JSON array or query string, as for `search assets`); ignored with a warning when OpenSearch is disabled                                                                                                                                          |
| `--metadata-query`   | TEXT    | No       | Metadata `key:value` constraint; OpenSearch-only, like `--filters`                                                                                                                                                                                                   |
| `--output-format`    | CHOICE  | No       | `table` (default), `json`, or `csv`                                                                                                                                                                                                                                  |
| `--json-output`      | Flag    | No       | Output the raw API response as JSON                                                                                                                                                                                                                                  |

`--filter` is accepted as an alias of `--filters`.

When no `--file-class` is given, type words in the query (`video`, `pdf`, `point cloud`, …) give matching classes a ranking bonus of 0.1 rather than filtering: a hit of a named class moves ahead of one of another class that scores less than 0.1 higher, and the `score` column still shows the similarity without the bonus. Words that describe content, such as `report` or `manual`, name no type. The classes detected are echoed in `nlp.classIntent` of the JSON response.

The `table` output shows `score`, `database`, `asset`, `file` and `class` for every hit, and adds a `segment` column with the best-matching window or chunk label whenever a hit was found through a segment. Every total that is not zero reads `N+`, because the vector index uses approximate nearest-neighbour search and can miss a weak match even when no window filled, and so does a zero total when the answer is truncated (`0+`); a filled window or an unsearched database (the `truncated:*` warnings) means more files may match than were ranked. Each `warnings[]` entry of the response is printed as a `Warning:` line (`truncated:window`, `truncated:targets`, `databases:none_accessible`, `opensearch:fields_ignored`, `opensearch:enrichment_failed`, `location:unavailable`, `segments:window_full`). Narrow with `-d`, `--file-class` or `--file-ext` rather than raising `--size`.

`--filters` and `--metadata-query` are applied by the OpenSearch index of the entity type, as in `search assets` and `search files`: the file index by default, which holds each file's own metadata, and the asset index with `--entity-type asset`, which holds each asset's own metadata. When OpenSearch is enabled but cannot apply them, the command fails with `Search Unavailable` and the server's message instead of printing hits the filters were not applied to. The same error, with its own message, is printed while the vector index is still being built and when the search service is busy; retry in a few minutes. An unknown `--file-class` or a malformed `--filters` value fails with `Invalid search parameters` and the server's message.

```bash
vamscli search nlp -q "rusty pipe near the north tank"
vamscli search nlp -q "forklift safety training video" -d plant-a -d plant-b --size 10
vamscli search nlp -q "hydraulic schematic" --file-class document --no-segments
vamscli search nlp -q "turbine blade" --entity-type asset --json-output
vamscli search nlp -q "pump" --favorites-only --include-metrics --downloads-min 5
vamscli search nlp -q "pump" --entity-type asset --last-upload-from 2026-12-01
```

---

## Output formats

All search commands support three output formats via `--output-format` (default `table`):

-   **table** — Aligned columns derived from the `_source` fields of each hit, prefixed with the total result count. The mapping command renders `Index | Field | Type` rows. The `nlp` command instead projects `score | database | asset | file | class [| segment]` (see above).
-   **json** — The raw API response. Equivalent to passing `--json-output`.
-   **csv** — Comma-separated rows written directly to standard output, with list values joined by semicolons. Suitable for redirecting to a file.

:::note[Minimum totals]
Search totals count only the records you are permitted to open. When some of your permission rules can only be counted as a minimum, the API reports `hits.total.relation` as `gte`, and table output shows the total with a trailing plus sign (for example `Found 120+ assets`): at least that many records match. The JSON output is the API response unchanged, so `hits.total.value` stays a number and `hits.total.relation` carries `eq` or `gte`. The same marker appears in the VAMS MCP server's search results as `total_display`, with `total_is_lower_bound` set to `true`. When the search's time limit stopped the permission checks before the page was full, table output also prints `Warning: truncated:time: ...` under the results: the page shows fewer records than match; run the search again or narrow it. JSON output carries it in `warnings`.
:::

---

## Search field reference

Field names follow type-prefixed conventions. Use `search mapping` to enumerate the fields available in your deployment.

| Prefix            | Type      | Example fields                                                                                                 |
| ----------------- | --------- | -------------------------------------------------------------------------------------------------------------- |
| `str_*`           | String    | `str_assetname`, `str_description`, `str_databaseid`, `str_assettype`, `str_assetid`, `str_key`, `str_fileext` |
| `num_*`           | Numeric   | `num_filesize` (file index)                                                                                    |
| `date_*`          | Date      | `date_lastmodified`                                                                                            |
| `bool_*`          | Boolean   | `bool_isdistributable`, `bool_archived`                                                                        |
| `list_*`          | List      | `list_tags`                                                                                                    |
| `MD_`             | Metadata  | One `flat_object` holding every metadata key, on both indexes                                                  |
| `AB_`             | Attribute | One `flat_object` holding every file attribute, file index only                                                |
| `geo_MD_location` | geo_shape | Derived from `location` or `latitude` / `longitude` / `altitude` metadata                                      |

Metadata is the one exception to the type-prefix convention. All of a record's metadata is stored in a single field named `MD_`, with the keys carried verbatim, so metadata `{"product": "Training"}` is stored as `"MD_": {"product": "Training"}` and `search mapping` lists `MD_` rather than a field per key. File attributes work the same way in `AB_`.

`--metadata-query` accepts the key in any of three spellings, all resolving to the same field: the bare key (`product:Training`), the key with its entity prefix (`MD_product:Training`, or `AB_colour:red` for a file attribute), or with a type prefix (`MD_str_product:Training`). Do not write `MD_.product` — the dot belongs to the internal query path, not to a submitted key, and a query using it matches nothing.

Asset-only fields such as `str_description` and `bool_isdistributable` live in the asset index; file-only fields such as `str_key`, `str_fileext`, and `num_filesize` live in the file index.

Every document carries `str_rectype`, which is `asset` or `file`. It appears as a column in the table and CSV output, and distinguishes the two record types in a `search simple` result that covers both indexes.

## Related Pages

-   [Asset Commands](assets.md)
-   [File Commands](files.md)
-   [Metadata Commands](metadata.md)
