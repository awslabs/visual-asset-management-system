# Search

This page documents the search endpoints in the VAMS API. VAMS uses Amazon OpenSearch to provide full-text and structured search across assets and files through a dual-index architecture.

For asset management, see [Assets](assets.md). For file operations, see [Files](files.md).

---

## Concepts

-   **Dual-Index Architecture**: VAMS maintains two separate OpenSearch indexes -- one for assets and one for files. Search queries can target either or both indexes.
-   **Entity Types**: Search results are categorized as either `asset` or `file`. You can filter by entity type.
-   **AND Query Logic**: The `query`, `metadataQuery`, and `filters` parameters are combined using AND logic. Results must match ALL specified criteria. Within a `metadataQuery`, individual field conditions can use AND or OR (e.g., `"color:red AND size:large"` or `"color:red OR color:blue"`).
-   **Metadata Search**: Metadata is indexed alongside the core fields, enabling search by metadata keys, values, or both. It is stored differently from a core field -- see [Metadata Fields](#metadata-fields).
-   **Field Prefixes**: The core OpenSearch fields use type prefixes for proper mapping: `str_` (text with a keyword subfield), `num_` (number), `date_` (date), `bool_` (boolean), `list_` (array). Metadata keys do not carry one.
-   **Aggregations**: Search responses can include faceted aggregation data (e.g., counts by asset type, file extension, database). Totals, aggregations and `aggregationTotal` count only records the caller can open; some permission rules make them a lower bound (see [Counts and permissions](#counts-and-permissions)).

---

## Endpoints

### Advanced Search

`POST /search`

Executes a search query across the asset and file indexes with full control over query construction, filtering, sorting, pagination, and aggregations.

**Request Body:**

```json
{
    "query": "building model",
    "tokens": [
        {
            "operation": "AND",
            "operator": "=",
            "propertyKey": "str_assettype",
            "value": "ifc"
        }
    ],
    "filters": [
        {
            "query_string": {
                "query": "str_databaseid.keyword:\"my-database\""
            }
        }
    ],
    "sort": ["_score"],
    "operation": "AND",
    "entityTypes": ["asset", "file"],
    "includeArchived": false,
    "aggregations": true,
    "metadataQuery": "material:concrete",
    "metadataSearchMode": "both",
    "includeMetadataInSearch": true,
    "explainResults": false,
    "includeHighlights": true,
    "geoSearch": {
        "relation": "intersects",
        "point": { "lat": 47.6062, "lon": -122.3321, "radiusMeters": 5000 }
    },
    "from": 0,
    "size": 100
}
```

| Field                     | Type    | Default      | Description                                                                                                                                                                                                                                                   |
| ------------------------- | ------- | ------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `query`                   | string  | --           | General text search across all fields (AND with filters and metadata query). Max 5,000 characters.                                                                                                                                                            |
| `tokens`                  | array   | `[]`         | Accepted for request compatibility but does not affect results. Use `filters` or `metadataQuery` for field-specific queries.                                                                                                                                  |
| `filters`                 | array   | `[]`         | Additional OpenSearch query_string filters. See [Search Filters](#search-filters).                                                                                                                                                                            |
| `sort`                    | array   | `["_score"]` | Sort configuration. See [Sorting](#sorting).                                                                                                                                                                                                                  |
| `operation`               | string  | `"AND"`      | Accepted for request compatibility but does not affect results.                                                                                                                                                                                               |
| `entityTypes`             | array   | `null`       | Filter by entity type: `["asset"]`, `["file"]`, or `["asset", "file"]`. When `null`, searches both.                                                                                                                                                           |
| `includeArchived`         | boolean | `false`      | Include archived items in results.                                                                                                                                                                                                                            |
| `aggregations`            | boolean | `true`       | Include aggregation facets in the response.                                                                                                                                                                                                                   |
| `metadataQuery`           | string  | --           | Metadata search query (AND with general query and filters). Supports AND/OR within the metadata group. Max 5,000 characters.                                                                                                                                  |
| `metadataSearchMode`      | string  | `"both"`     | Metadata search scope: `"key"` (every term is a key), `"value"` (every term is a value, even one containing `:`), or `"both"` (a `key:value` term addresses one field, a bare term is matched as a value). A `metadataQuery` that yields no term returns 400. |
| `includeMetadataInSearch` | boolean | `true`       | Include metadata fields in the general `query` search.                                                                                                                                                                                                        |
| `explainResults`          | boolean | `false`      | Include match explanations in results.                                                                                                                                                                                                                        |
| `includeHighlights`       | boolean | `true`       | Include highlighted matching text in results. `false` omits the `highlight` field from each hit, unless `explainResults` is `true`, which needs the highlights to build its explanations.                                                                     |
| `geoSearch`               | object  | --           | Geospatial filter against the `geo_MD_location` field. See [Geospatial Search](#geospatial-search).                                                                                                                                                           |
| `from`                    | integer | `0`          | Starting offset for pagination (0-10,000).                                                                                                                                                                                                                    |
| `size`                    | integer | `100`        | Number of results to return (1-2,000).                                                                                                                                                                                                                        |

The `query` text is read as terms. Each word, split at whitespace, matches anywhere inside a value, so `pump` finds `hydraulic-pump-housing`. A span wrapped in one pair of double quotes is a phrase: `"maintenance log"` finds the values that contain those words next to each other, in that order. A record matches when at least one term does, so `"maintenance log" pump` finds a record with the phrase or with `pump`, and `maintenance log` (no quotes) finds a file whose metadata reads `night shift, maintenance log` as well as one whose file name contains `log`. Letter case is ignored in every searched field, metadata and attribute values included, so `notes`, `Notes` and `NOTES` find the same records. Metadata and attribute values are matched on a lower-cased copy that the indexers write (`txt_md_values`, `txt_ab_values`); a deployment upgraded from 2.6 finds a value that differs only in case once the `searchValueCopies` migration step has re-indexed its documents, and keeps today's case-sensitive matches until then. `*`, `?` and the words `AND`, `OR` and `NOT` are matched as literal text. An unbalanced quote, empty quotes (`""`) and a quote inside a word are literal characters. A text with more than 40 distinct terms is refused with `400` (`The search text has more than 40 distinct words or phrases; use 40 or fewer.`); a phrase is one term. `POST /search/simple` reads its `query` the same way. The `metadataValue` "contains" form of `POST /search/simple` and a `value`-mode `metadataQuery` also ignore case; an exact value (`=`, or a value wrapped in double quotes) and a pattern with `*` or `?` stay case-sensitive. The finished query is also held under the search engine's clause limit (1,000 clauses counted by VAMS, against the engine's 1,024): a keyword term uses about 24 clauses on the file index, a metadata value word 4, a `field:value` pair of `metadataQuery` about 1 and each tag about 1, so 40 keyword terms alone are accepted, 40 keyword terms with a few metadata words or tags are accepted, and a request that adds up over the limit answers `400` naming the fields sent, before any search runs.

:::warning[Pagination Limits]
The combined value of `from` + `size` cannot exceed 10,000. This is an OpenSearch limitation. For deep pagination, use more specific search criteria to narrow results.
:::

**Response:**

```json
{
    "took": 42,
    "timed_out": false,
    "_shards": {
        "total": 2,
        "successful": 2,
        "skipped": 0,
        "failed": 0
    },
    "hits": {
        "total": {
            "value": 150,
            "relation": "eq"
        },
        "max_score": 8.5,
        "hits": [
            {
                "_index": "vams-assets",
                "_id": "my-database:asset-001",
                "_score": 8.5,
                "_source": {
                    "str_rectype": "asset",
                    "str_databaseid": "my-database",
                    "str_assetid": "asset-001",
                    "str_assetname": "Building Model",
                    "str_assettype": ".ifc",
                    "str_description": "Main building 3D model",
                    "list_tags": ["architecture", "building"],
                    "bool_isdistributable": true,
                    "date_lastmodified": "2024-06-15T10:30:00Z",
                    "str_asset_version_id": "v1",
                    "MD_": { "material": "concrete" }
                },
                "highlight": {
                    "str_assetname": ["<em>Building</em> <em>Model</em>"]
                }
            },
            {
                "_index": "vams-files",
                "_id": "my-database:asset-001:/models/building.ifc",
                "_score": 7.2,
                "_source": {
                    "str_rectype": "file",
                    "str_databaseid": "my-database",
                    "str_assetid": "asset-001",
                    "str_key": "/models/building.ifc",
                    "str_fileext": "ifc",
                    "num_filesize": 15728640,
                    "str_etag": "\"d41d8cd98f00b204e9800998ecf8427e\"",
                    "str_s3_version_id": "abc123",
                    "date_lastmodified": "2024-06-15T10:30:00Z"
                },
                "highlight": {
                    "str_key": ["/models/<em>building</em>.ifc"]
                }
            }
        ]
    },
    "aggregations": {
        "str_assettype": {
            "buckets": [
                { "key": ".ifc", "doc_count": 45 },
                { "key": ".obj", "doc_count": 30 },
                { "key": ".glb", "doc_count": 25 }
            ]
        },
        "str_fileext": {
            "buckets": [
                { "key": "ifc", "doc_count": 50 },
                { "key": "jpg", "doc_count": 120 },
                { "key": "png", "doc_count": 80 }
            ]
        },
        "str_databaseid": {
            "buckets": [
                { "key": "my-database", "doc_count": 100 },
                { "key": "other-db", "doc_count": 50 }
            ]
        },
        "list_tags": {
            "buckets": [
                { "key": "architecture", "doc_count": 60 },
                { "key": "building", "doc_count": 40 }
            ]
        }
    },
    "aggregationTotal": 150
}
```

**Error Responses:**

| Status | Description                                                                                                    |
| ------ | -------------------------------------------------------------------------------------------------------------- |
| `400`  | Invalid search parameters.                                                                                     |
| `403`  | Not authorized to access search.                                                                               |
| `404`  | Search is not available when the OpenSearch feature is not enabled.                                            |
| `503`  | OpenSearch is enabled but cannot be reached now (`Search is temporarily unavailable. Try again in a moment.`). |
| `500`  | Internal server error.                                                                                         |

---

### Simple Search

`POST /search/simple`

Executes a simplified search with basic parameters for easy API integration. The system automatically constructs the OpenSearch query from the provided fields.

**Request Body:**

```json
{
    "query": "building",
    "entityTypes": ["asset"],
    "databaseId": "my-database",
    "assetName": "Building",
    "assetType": ".ifc",
    "tags": ["architecture"],
    "metadataKey": "material",
    "metadataValue": "concrete",
    "includeArchived": false,
    "from": 0,
    "size": 100
}
```

| Field             | Type          | Default | Description                                              |
| ----------------- | ------------- | ------- | -------------------------------------------------------- |
| `query`           | string        | --      | General keyword search across all fields.                |
| `entityTypes`     | array         | --      | Filter by entity type: `["asset"]`, `["file"]`, or both. |
| `assetName`       | string        | --      | Search by asset name.                                    |
| `assetId`         | string        | --      | Search by asset ID.                                      |
| `assetType`       | string        | --      | Filter by asset type.                                    |
| `fileKey`         | string        | --      | Search by S3 file key.                                   |
| `fileExtension`   | string        | --      | Filter by file extension (e.g., `"ifc"` or `".ifc"`).    |
| `databaseId`      | string        | --      | Filter by database ID.                                   |
| `tags`            | array[string] | --      | Search by tags.                                          |
| `metadataKey`     | string        | --      | Search metadata field names.                             |
| `metadataValue`   | string        | --      | Search metadata field values.                            |
| `includeArchived` | boolean       | `false` | Include archived items.                                  |
| `from`            | integer       | `0`     | Starting offset (0-10,000).                              |
| `size`            | integer       | `100`   | Number of results (1-2,000).                             |

A field filter narrows the results, so a value of several words asks for every word:

-   `assetName`, `assetId`, `assetType`, `fileKey` and each `tags` entry: a value without `*` or `?` matches the field's exact value. A value with `*` or `?` matches a record whose field contains every word, each word with its own wildcards: `gearbox hous*` finds `gearbox housing`, and `gearbox zzz*` does not find `gearbox`.
-   `metadataValue`: a value without wildcards matches a record whose metadata (and, on files, attribute) values contain every word, each anywhere inside a value; the words may sit in different keys. A value with wildcards is one pattern for a whole value: `Line 3*` matches a value that starts with `Line 3`.
-   A value of any of these fields wrapped in one pair of double quotes is matched exactly: `"Line 3"` matches the whole value `Line 3` and not `Line 30` or `Assembly Line 3`, and `*` and `?` inside the quotes are literal characters. A quote that is not part of such a pair is a character of the value.

:::tip[When to Use Simple Search]
Use simple search when you need basic filtering by known fields. Use [Advanced Search](#advanced-search) when you need structured tokens, custom filters, or fine-grained control over query behavior.
:::

**Response:**

Same format as [Advanced Search](#advanced-search).

**Error Responses:**

| Status | Description                                                                                                    |
| ------ | -------------------------------------------------------------------------------------------------------------- |
| `400`  | Invalid search parameters.                                                                                     |
| `403`  | Not authorized to access search.                                                                               |
| `404`  | Search is not available when the OpenSearch feature is not enabled.                                            |
| `503`  | OpenSearch is enabled but cannot be reached now (`Search is temporarily unavailable. Try again in a moment.`). |
| `500`  | Internal server error.                                                                                         |

---

### NLP Search

`POST /search/nlp`

Searches by meaning. The query is embedded with the deployment's embedding model and matched against the vector embeddings of the latest, non-archived files in every database the caller may read. The route exists only when `app.vectorSearch.enabled` is set; it does not need OpenSearch. It carries the `VECTORSEARCH` feature switch, so `GET /auth/routes/api` and `GET /auth/routes/api/allowed` list it only while natural-language search is on.

**Request Body:**

```json
{
    "query": "drone footage of the harbour crane",
    "entityTypes": ["file"],
    "databaseIds": ["site-surveys"],
    "includeArchived": false,
    "includeSegments": true,
    "fileClasses": [],
    "fileExtensions": [],
    "size": 25
}
```

| Field                | Type          | Default    | Description                                                                                                                                                                                                                                                                                          |
| -------------------- | ------------- | ---------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `query`              | string        | --         | Natural-language query (1-1,000 characters). Required.                                                                                                                                                                                                                                               |
| `entityTypes`        | array         | `["file"]` | Exactly one of `["file"]` or `["asset"]`. Asset mode keeps the highest-ranked file hit of each asset.                                                                                                                                                                                                |
| `databaseIds`        | array[string] | `[]`       | Databases to search (at most 100), intersected with the caller's accessible databases. Empty searches every accessible database.                                                                                                                                                                     |
| `includeArchived`    | boolean       | `false`    | Include archived files.                                                                                                                                                                                                                                                                              |
| `includeSegments`    | boolean       | `true`     | Also match video time windows and text chunks. A file found through a segment reports it in `_vector.bestSegment`.                                                                                                                                                                                   |
| `fileClasses`        | array[string] | `[]`       | File classes to keep, from exactly `image`, `video`, `audio`, `document`, `text`, `data`, `tiles3d`, `raster`, `mesh`, `usd`, `cad`, `pointcloud`, `splat`, `ifc`, `other` (3D models are `mesh`, `usd` or `cad`); any other value is refused with `400`. One value is pushed into the index filter. |
| `fileExtensions`     | array[string] | `[]`       | Extensions to keep, with or without the leading dot (at most 100, each at most 256 characters).                                                                                                                                                                                                      |
| `size`               | integer       | `25`       | Hits returned (1-100). There is no pagination: `size` is the whole window.                                                                                                                                                                                                                           |
| `filters`            | array         | --         | OpenSearch-only: `query_string` filter clauses as on [Advanced Search](#advanced-search), with the same bounds (at most 100).                                                                                                                                                                        |
| `metadataQuery`      | string        | --         | OpenSearch-only: metadata search text as on Advanced Search.                                                                                                                                                                                                                                         |
| `metadataSearchMode` | string        | --         | OpenSearch-only: `key`, `value`, or `both`.                                                                                                                                                                                                                                                          |
| `geoSearch`          | object        | --         | OpenSearch-only: [geospatial filter](#geospatial-search).                                                                                                                                                                                                                                            |
| `tags`               | array[string] | --         | OpenSearch-only: keep hits carrying any of these tags (at most 500, each at most 256 characters).                                                                                                                                                                                                    |
| `enrich`             | boolean       | `true`     | When an OpenSearch mode is enabled, merge the file index document (metadata fields, preview key) into a file hit's `_source`; an asset hit gets its asset's location from the asset index.                                                                                                           |
| `favoritesOnly`      | boolean       | `false`    | Keep only hits of your own favorite assets. Read from the favorites table (at most the per-user limit, 5,000 by default) after the per-hit permission check; works without OpenSearch. `404` when usage metrics are turned off, `500` when the favorites could not be read.                          |
| `includeMetrics`     | boolean       | `false`    | Add `isFavorite` (the asset's star; `null` when unreadable) and the usage counters (`num_um_*`, `date_um_*`; `null` when unreadable) to each hit of the returned page, read from the usage tables. Keys are absent when usage metrics are turned off.                                                |
| `totalDownloadsMin`  | integer       | --         | Keep hits with at least this many downloads (no downloads reads as 0). `totalDownloadsMax` is the upper bound.                                                                                                                                                                                       |
| `lastUploadFrom`     | string        | --         | Assets only (`entityTypes: ["asset"]`, else `400`): keep assets last uploaded on or after this ISO 8601 date or date-time. `lastUploadTo` is the upper bound (a date alone runs to the end of that day). An asset with no upload is left out.                                                        |

The four usage fields are answered from the favorites and usage metrics tables, never from the index, so they work with or without OpenSearch. Cost per request: `favoritesOnly` is one query of your favorites per 1,000 (at most 5); a download or last-upload range is one batched read per 100 hits of the ranked answer (bounded by the search window); `includeMetrics` is one batched read per 100 hits of the returned page plus one favorites read per 100 distinct assets of the page. A failed counter or favorites read for a range or `favoritesOnly` is a `500`, never an unfiltered answer. Every field is optional and a request without them is answered as before.

`favoritesOnly` and the usage ranges narrow the semantic matches the search already found; they do not search the whole catalog. Each searched database contributes its closest matches, `min(100, 2 × size)` files (50 with the default `size` of 25, and 100 in a database you may open only in part), and the filters keep those that qualify. So a filter can return fewer than `size` hits, or none, while more assets or files in the catalog meet it; use keyword search for a complete filtered list.

The OpenSearch-only fields are applied, and hits enriched, only when an OpenSearch mode is enabled. They are applied to the index of `entityTypes`, as in [Advanced Search](#advanced-search): the file index for `file`, whose documents hold each file's own metadata and attributes, and the asset index for `asset`, whose documents hold the asset's own metadata, tags and location; an asset metadata filter therefore finds assets in asset mode and matches no file in file mode. In asset mode an enriched hit also carries its asset's location from the asset index, the fields the web app's Map view plots: `geo_MD_location`, and in `MD_` only the `location`, `latitude`, `lat`, `longitude`, `lon` and `long` keys (in any letter case). A file hit carries its own file's location with the rest of the file index document. Without OpenSearch they are ignored and the response carries an `opensearch:fields_ignored` warning. The hits still carry their location, read after the per-hit permission check from the asset's or file's own metadata records: `geo_MD_location` and, in `MD_`, only the `location`, `latitude`, `lat`, `longitude`, `lon` and `long` keys, for the first `size` hits of the answer (one read each, at most 100). A read that fails leaves its hit without a location and adds one `location:unavailable` warning; the geospatial filter (`geoSearch`) stays unavailable. They are validated like the [Advanced Search](#advanced-search) fields, so a malformed value is refused with `400`. When an OpenSearch mode is enabled and the request carries an OpenSearch-only constraint that the index cannot apply (the index cannot be reached, does not answer in time, or the query fails), the request fails with `503` instead of returning hits the constraint was not applied to. The OpenSearch reads are bounded by the same deadline as keyword search, 26.5 seconds after Amazon API Gateway received the request: none starts later than 26 seconds after that, each waits at most the time left for its connection and for its answer, and none is retried. A slow index (the first search after idle time can take 10 to 30 seconds) therefore costs the file details, with the `opensearch:enrichment_failed` warning, or fails a constrained request with `503`, instead of ending the request with API Gateway's `504`.

File-type words in the query (`video`, `footage`, `point cloud`, `pdf`, `3D model`, ...) add a fixed bonus of 0.1 to the ranking value of hits of those file classes, so such a hit moves ahead of a hit of another class that scores less than 0.1 higher; the detected classes are reported in `nlp.classIntent`. The bonus changes the order only: `_score` and `_vector.distance` are the similarity without it. Words that describe content rather than a file type, such as `report` or `manual`, are not type words. This is a soft preference, not a filter; use `fileClasses` to filter.

**Response:**

The OpenSearch-style envelope of [Advanced Search](#advanced-search) with an `nlp` summary and a `warnings` list. Each hit's `_source` carries the same keys as a file hit of the OpenSearch file index; the vector-specific values are under `_vector`.

```json
{
    "took": 412,
    "timed_out": false,
    "_shards": { "total": 1, "successful": 1, "skipped": 0, "failed": 0 },
    "hits": {
        "total": { "value": 3, "relation": "gte" },
        "max_score": 0.81,
        "hits": [
            {
                "_index": "vams-vectors",
                "_id": "site-surveys#asset-123#/videos/crane.mp4#3sL9kQ",
                "_score": 0.81,
                "_index_type": "file",
                "_source": {
                    "str_rectype": "file",
                    "str_databaseid": "site-surveys",
                    "str_assetid": "asset-123",
                    "str_key": "/videos/crane.mp4",
                    "str_fileext": "mp4",
                    "str_assetname": "Harbour crane survey",
                    "str_assettype": "video",
                    "list_tags": ["survey"],
                    "bool_archived": false,
                    "str_s3_version_id": "3sL9kQ",
                    "num_filesize": 734003200
                },
                "_vector": {
                    "distance": 0.19,
                    "embeddingModelId": "amazon.titan-embed-text-v2:0",
                    "sourceModalities": [
                        "asset-metadata",
                        "file-identity",
                        "segment-frames",
                        "genai-metadata"
                    ],
                    "indexedAt": "2026-09-13T10:22:41Z",
                    "fileClass": "video",
                    "segmentHits": 2,
                    "bestSegment": {
                        "segmentKey": "t0000083456",
                        "segmentKind": "videoTime",
                        "segmentLabel": "00:01:23.456–00:01:28.456",
                        "segmentStartMs": 83456,
                        "segmentEndMs": 88456
                    }
                }
            }
        ]
    },
    "aggregations": {
        "str_fileext": {
            "doc_count_error_upper_bound": 0,
            "sum_other_doc_count": 0,
            "buckets": [
                { "key": "mp4", "doc_count": 2 },
                { "key": "jpg", "doc_count": 1 }
            ]
        },
        "str_databaseid": {
            "doc_count_error_upper_bound": 0,
            "sum_other_doc_count": 0,
            "buckets": [{ "key": "site-surveys", "doc_count": 3 }]
        },
        "list_tags": {
            "doc_count_error_upper_bound": 0,
            "sum_other_doc_count": 0,
            "buckets": [{ "key": "survey", "doc_count": 3 }]
        }
    },
    "aggregationTotal": 3,
    "nlp": {
        "query": "drone footage of the harbour crane",
        "embeddingModelId": "amazon.titan-embed-text-v2:0",
        "databasesSearched": 1,
        "candidatesEvaluated": 5,
        "itemsCollapsed": 2,
        "classIntent": ["video"],
        "truncated": false
    },
    "warnings": []
}
```

-   `_id` is `databaseId#assetId#filePath#versionId` for a file hit and `databaseId#assetId` for an asset hit. `_score` is `1 - distance`, clipped to `[0, 1]`.
-   Segment items collapse to one hit per file version. `_vector.segmentHits` counts the file's segment items among the candidates; `_vector.bestSegment` names the winning segment when a segment matched better than the whole file, else it is `null`.
-   `hits.total.value` and `aggregationTotal` count the authorized hits before the `size` cut. `hits.total.relation` is `gte` for every answer with at least one hit: the vector index uses approximate nearest-neighbour (ANN) search ([Using vector indexes in DynamoDB](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/VectorSearch.html)), so a weak match can be left out even when no window filled, and identical requests can differ in their weakest matches. A total of `0` is `eq`, unless `nlp.truncated` is `true`. `nlp.truncated` is `true` when a whole-file result window filled, when the accessible database list was cut, or when a searched database is one the caller may open only in part (see [Vector search](../concepts/vector-search.md#searching)).
-   `aggregations` carries terms buckets in the shape [Advanced Search](#advanced-search) returns, counted over the same authorized hits before the `size` cut, so the filter counts match `hits.total.value`. File mode returns `str_fileext` (the extension in lower case without the dot; a file without an extension is in no bucket), `str_databaseid`, and `list_tags`; asset mode returns `str_assettype`, `str_databaseid`, and `list_tags`, counting each asset once. Buckets are ordered by `doc_count`, then by `key`, at most 1,000 per aggregation, with the remainder summed in `sum_other_doc_count`. `aggregations` is `{}` when the answer holds no hits.
-   `nlp.candidatesEvaluated` is the number of distinct vector items of the files the caller may open, after the per-database results were merged; `nlp.itemsCollapsed` is how many of those items folded into another hit of the same file. Neither counts an item of a file the caller cannot open. Both are counted before the OpenSearch-only constraints (`filters`, `metadataQuery`, `geoSearch`, `tags`) are applied, so an answer those constraints empty can still report them above 0.

**Warnings:**

| Code                           | Meaning                                                                                                                                                                                                                                                                                  |
| ------------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `truncated:window`             | A whole-file result window filled, or a searched database is one the caller may open only in part (see [Vector search](../concepts/vector-search.md#searching)), so more files may match. `nlp.truncated` is `true`.                                                                     |
| `truncated:targets`            | The caller can read more than 200 databases and only the first 200 were searched. `nlp.truncated` is `true`.                                                                                                                                                                             |
| `databases:none_accessible`    | No searchable database is accessible to the caller; the answer is empty, its total is `0` (`eq`), and the query was not embedded.                                                                                                                                                        |
| `opensearch:fields_ignored`    | OpenSearch-only fields were sent to a deployment without an OpenSearch mode; the message names them.                                                                                                                                                                                     |
| `opensearch:enrichment_failed` | File details from the OpenSearch file index, or asset locations from the asset index, could not be loaded, or not before the search's deadline; the hits are returned without them. Sent only for a request with no OpenSearch-only constraint (one with a constraint fails with `503`). |
| `location:unavailable`         | Without an OpenSearch mode: a location the hits of the page carry could not be read from the metadata table, or not within the step's time limit; the hits are returned without it.                                                                                                      |
| `segments:window_full`         | A segment result window filled while the whole-file windows did not, in databases the caller may open in full, so more segments may match. `nlp.truncated` stays `false`.                                                                                                                |

**Error Responses:**

| Status | Description                                                                                                                                                                                                                                                                                                                                                                                                                          |
| ------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `400`  | Invalid search parameters, or the query could not be embedded.                                                                                                                                                                                                                                                                                                                                                                       |
| `403`  | Not authorized to access search.                                                                                                                                                                                                                                                                                                                                                                                                     |
| `503`  | Retry later. The message is one of `Vector index is being built` (the index is still being created), `The search filters could not be applied. Try again; if it keeps failing, contact your administrator.` (an OpenSearch-only constraint could not be applied, or not before the search's deadline), or `Search is busy right now. Try again in a moment.` (Amazon Bedrock or Amazon DynamoDB throttled or timed out the request). |
| `500`  | Internal server error.                                                                                                                                                                                                                                                                                                                                                                                                               |

A query longer than 1,000 characters is refused with `400` and the message `The query is <length> characters; the limit is 1000.` A query that is empty or only whitespace is refused with `400` and the message `The query must not be blank.`, before the query is embedded. When the embedding model call fails, the response is `400` with the message `The query could not be prepared for search. Try again; if it keeps failing, contact your administrator.`; the cause is written to the function's log.

---

### Get Index Mappings

`GET /search`

Retrieves the field mappings for both asset and file indexes. Use this to discover available search fields, their types, and the field prefix naming convention.

**Request Parameters:**

None.

**Response:**

The response returns the mappings for both indexes, keyed by `asset_index` and `file_index`.

```json
{
    "mappings": {
        "asset_index": {
            "mappings": {
                "properties": {
                    "str_rectype": {
                        "type": "text",
                        "fields": { "keyword": { "type": "keyword" } }
                    },
                    "str_databaseid": {
                        "type": "text",
                        "fields": { "keyword": { "type": "keyword" } }
                    },
                    "str_assetid": {
                        "type": "text",
                        "fields": { "keyword": { "type": "keyword" } }
                    },
                    "str_assetname": {
                        "type": "text",
                        "fields": { "keyword": { "type": "keyword" } }
                    },
                    "str_assettype": {
                        "type": "text",
                        "fields": { "keyword": { "type": "keyword" } }
                    },
                    "str_description": {
                        "type": "text",
                        "fields": { "keyword": { "type": "keyword" } }
                    },
                    "date_lastmodified": { "type": "date" },
                    "bool_isdistributable": { "type": "boolean" },
                    "list_tags": {
                        "type": "text",
                        "fields": { "keyword": { "type": "keyword" } }
                    }
                }
            }
        },
        "file_index": {
            "mappings": {
                "properties": {
                    "str_rectype": {
                        "type": "text",
                        "fields": { "keyword": { "type": "keyword" } }
                    },
                    "str_databaseid": {
                        "type": "text",
                        "fields": { "keyword": { "type": "keyword" } }
                    },
                    "str_assetid": {
                        "type": "text",
                        "fields": { "keyword": { "type": "keyword" } }
                    },
                    "str_key": {
                        "type": "text",
                        "fields": { "keyword": { "type": "keyword" } }
                    },
                    "str_fileext": {
                        "type": "text",
                        "fields": { "keyword": { "type": "keyword" } }
                    },
                    "num_filesize": { "type": "long" },
                    "date_lastmodified": { "type": "date" },
                    "list_tags": {
                        "type": "text",
                        "fields": { "keyword": { "type": "keyword" } }
                    }
                }
            }
        }
    }
}
```

**Error Responses:**

| Status | Description                                                                                                    |
| ------ | -------------------------------------------------------------------------------------------------------------- |
| `403`  | Not authorized to access search.                                                                               |
| `404`  | Search is not available when the OpenSearch feature is not enabled.                                            |
| `503`  | OpenSearch is enabled but cannot be reached now (`Search is temporarily unavailable. Try again in a moment.`). |
| `500`  | Internal server error.                                                                                         |

---

## Search Tokens

:::warning[Not applied to results]
The `tokens` array and the top-level `operation` field are accepted by the request model for compatibility but are not applied by the query builder — they do not affect which results are returned. For field-specific queries, use `filters` (see [Search Filters](#search-filters)) or `metadataQuery`.
:::

The token structure is described below for reference.

```json
{
    "operation": "AND",
    "operator": "=",
    "propertyKey": "str_assettype",
    "value": "ifc"
}
```

| Field         | Type   | Default | Description                                                                                            |
| ------------- | ------ | ------- | ------------------------------------------------------------------------------------------------------ |
| `operation`   | string | `"AND"` | How to combine with other tokens: `"AND"` or `"OR"`.                                                   |
| `operator`    | string | `"="`   | Comparison operator: `"="` (exact match), `":"` (contains), `"!="` (not equal), `"!:"` (not contains). |
| `propertyKey` | string | --      | The field to search. Use `null` or `"all"` for multi-field search.                                     |
| `value`       | string | --      | The value to search for. Required, minimum 1 character.                                                |

### Token Examples

**Exact match on asset type:**

```json
{ "operator": "=", "propertyKey": "str_assettype", "value": "ifc" }
```

**Contains search on asset name:**

```json
{ "operator": ":", "propertyKey": "str_assetname", "value": "building" }
```

**Exclude a database:**

```json
{ "operator": "!=", "propertyKey": "str_databaseid", "value": "test-database" }
```

**Multi-field search:**

```json
{ "operator": ":", "propertyKey": null, "value": "building" }
```

---

## Search Filters

Filters use OpenSearch query_string syntax for advanced filtering.

```json
{
    "query_string": {
        "query": "str_databaseid.keyword:\"my-database\" AND str_assettype:ifc"
    }
}
```

The `query` value follows [OpenSearch query_string syntax](https://opensearch.org/docs/latest/query-dsl/full-text/query-string/), supporting:

-   Field-specific queries: `str_assettype:ifc`
-   Boolean operators: `AND`, `OR`, `NOT`
-   Wildcards: `str_assetname:build*`
-   Range queries: `num_filesize:[1000 TO 5000]`
-   Grouping: `(str_assettype:ifc OR str_assettype:obj)`

---

## Sorting

The `sort` field accepts an array of sort specifications. Each item can be a string (field name, ascending) or an object with field and order.

**Sort by score (default):**

```json
"sort": ["_score"]
```

**Sort by field:**

```json
"sort": [
    {"str_assetname": {"order": "asc"}},
    "_score"
]
```

:::note[Sort Field Prefixes]
When sorting by indexed fields, use the prefixed field names (e.g., `str_assetname`, `date_lastmodified`, `num_filesize`). Sorting on non-prefixed or text-analyzed fields may produce unexpected results.
:::

**Sort by usage:** the usage counter fields (see [Usage counters](#usage-counters)) sort like any numeric or date field. An asset or file with no recorded activity has no value and sorts last in both directions, and a field one index lacks (`num_um_fav_count` on the file index) sorts that index as if every record lacked it.

```json
"sort": [{"num_um_dl_count": {"order": "desc"}}]
```

Records equal on every sort key you give are ordered by their database ID, asset ID, archive state and, for files, file path, all ascending. The search adds these keys after your sort (a key your sort already names keeps your direction), so every record has one place in the order: following `from`/`size` pages lists each record once, also when records are re-indexed between pages without a change to the values they are sorted by. `POST /search/simple` sorts by `_score` with the same keys after it.

---

## Geospatial Search

VAMS indexes a derived `geo_MD_location` field of OpenSearch type `geo_shape` on every asset and file document. The indexer populates it from each entity's metadata using the following priority:

1. A metadata key named `location` (case-insensitive) containing either:
    - A GeoJSON Geometry, Feature, or FeatureCollection (Point, Polygon, MultiPolygon, etc.).
    - A JSON object with `latitude` / `longitude` and optional `altitude` keys.
    - A `"lat,lon"` or `"lat,lon,altitude"` string.
2. Individual `latitude`, `longitude`, and optional `altitude` metadata fields.

If neither is present, the document has no `geo_MD_location` and is excluded from geospatial filters.

To filter search results by location, supply a `geoSearch` object on the request body. Provide **exactly one** of `point`, `bbox`, or `geoJson`:

```json
{
    "geoSearch": {
        "relation": "intersects",
        "point": { "lat": 47.6062, "lon": -122.3321, "radiusMeters": 5000 }
    }
}
```

```json
{
    "geoSearch": {
        "relation": "within",
        "bbox": {
            "topLeft": { "lat": 47.7, "lon": -122.5 },
            "bottomRight": { "lat": 47.5, "lon": -122.2 }
        }
    }
}
```

```json
{
    "geoSearch": {
        "relation": "intersects",
        "geoJson": {
            "type": "Polygon",
            "coordinates": [
                [
                    [-122.5, 47.7],
                    [-122.2, 47.7],
                    [-122.2, 47.5],
                    [-122.5, 47.5],
                    [-122.5, 47.7]
                ]
            ]
        }
    }
}
```

| Field                | Type   | Description                                                                                                                                            |
| -------------------- | ------ | ------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `relation`           | string | `"intersects"` (default), `"within"`, `"contains"`, or `"disjoint"`. Spatial relation between the input shape and the indexed `geo_MD_location` shape. |
| `point.lat`          | number | Latitude in decimal degrees (-90 to 90).                                                                                                               |
| `point.lon`          | number | Longitude in decimal degrees (-180 to 180).                                                                                                            |
| `point.radiusMeters` | number | Optional radius around the point. When provided, the input is treated as a circle.                                                                     |
| `bbox.topLeft`       | object | Northwest corner of the bounding box (`{lat, lon}`).                                                                                                   |
| `bbox.bottomRight`   | object | Southeast corner of the bounding box.                                                                                                                  |
| `geoJson`            | object | GeoJSON Geometry, Feature, or FeatureCollection. See the limits below.                                                                                 |

:::note[GeoJSON Filter Limits]
A submitted `geoJson` shape carries at most 100,000 coordinate positions and nests `GeometryCollection` members at most 32 levels deep. A shape exceeding either limit is rejected with a `400` naming it, so the whole search request fails rather than returning partial results. The nesting limit is the same one the `geojson` metadata value type enforces (see [Metadata](metadata.md)), which keeps the shapes a filter accepts and the shapes indexed in `geo_MD_location` aligned.
:::

:::note[Backward Compatibility]
Documents indexed before the introduction of `geo_MD_location` will not match geospatial filters until reindexed. Map views in the web UI continue to render points and shapes from legacy `MD_.location` and `MD_.latitude` / `MD_.longitude` metadata as a fallback.
:::

---

## Available Search Fields

Fields typed `text + keyword` are analyzed text with a `.keyword` subfield that holds the exact value. A filter on the text field matches words: an id is split on hyphens and matched in any letter case. Name the subfield, as in `str_databaseid.keyword:"my-database"`, for an exact, case-sensitive match. A sort on a `str_` or `list_` field is applied to the subfield without the suffix being named.

### Asset Index Fields

| Field                  | Type           | Description                                                                       |
| ---------------------- | -------------- | --------------------------------------------------------------------------------- |
| `str_rectype`          | text + keyword | Always `"asset"`.                                                                 |
| `str_databaseid`       | text + keyword | Database identifier.                                                              |
| `str_assetid`          | text + keyword | Asset identifier.                                                                 |
| `str_assetname`        | text + keyword | Asset display name.                                                               |
| `str_assettype`        | text + keyword | File type classification.                                                         |
| `str_description`      | text + keyword | Asset description.                                                                |
| `list_tags`            | text + keyword | Asset tags (array).                                                               |
| `bool_isdistributable` | boolean        | Whether asset can be downloaded.                                                  |
| `date_lastmodified`    | date           | Last modification date.                                                           |
| `str_asset_version_id` | text + keyword | Current asset version ID.                                                         |
| `geo_MD_location`      | geo_shape      | GeoJSON shape derived from metadata. See [Geospatial Search](#geospatial-search). |

### File Index Fields

| Field               | Type           | Description                                                                       |
| ------------------- | -------------- | --------------------------------------------------------------------------------- |
| `str_rectype`       | text + keyword | Always `"file"`.                                                                  |
| `str_databaseid`    | text + keyword | Database identifier.                                                              |
| `str_assetid`       | text + keyword | Parent asset identifier.                                                          |
| `str_assetname`     | text + keyword | Parent asset name.                                                                |
| `str_key`           | text + keyword | S3 object key (relative file path).                                               |
| `str_fileext`       | text + keyword | File extension.                                                                   |
| `num_filesize`      | long           | File size in bytes.                                                               |
| `str_etag`          | text + keyword | S3 ETag.                                                                          |
| `str_s3_version_id` | text + keyword | S3 version ID.                                                                    |
| `date_lastmodified` | date           | Last modification date.                                                           |
| `geo_MD_location`   | geo_shape      | GeoJSON shape derived from metadata. See [Geospatial Search](#geospatial-search). |

### Usage counters

Both indexes carry the usage counters of each asset and file (`app.usageMetrics.enabled`). The values come from the usage metrics table and reach the index within about a minute of the change (the index sync collects changes for 60 seconds, then updates the documents); under a large burst they can lag further. The asset details page, the file manager and the list APIs read the table directly and are always current. Who acted last is never indexed. The v2.8.0 migration backfills each asset's and database's upload count and last upload from the file version history and then reindexes the search indexes (step `infra/deploymentDataMigration/v2.7_to_v2.8/upgrade/usage_search_reindex.py`), so search carries those upload fields and every counter held at that time. Download and viewer counts and dates are not backfilled: they start at the upgrade. A deployment that skips the migration reindex shows a counter in search from its first change after the upgrade, or after the next reindex. The counters of a file with a very long path (over about 1,000 bytes) reach search only at the next reindex.

| Field                       | Index       | Type | Description                         |
| --------------------------- | ----------- | ---- | ----------------------------------- |
| `num_um_dl_count`           | asset, file | long | Standard downloads.                 |
| `num_um_dl_filecount`       | asset       | long | Files delivered by those downloads. |
| `date_um_dl_last`           | asset, file | date | Last standard download.             |
| `num_um_dlviewer_count`     | asset, file | long | Viewer loads.                       |
| `num_um_dlviewer_filecount` | asset       | long | Files delivered to viewers.         |
| `date_um_dlviewer_last`     | asset, file | date | Last viewer load.                   |
| `num_um_ul_count`           | asset       | long | Completed uploads.                  |
| `date_um_ul_last`           | asset       | date | Last completed upload.              |
| `num_um_wf_count`           | asset       | long | Workflow runs.                      |
| `date_um_wf_last`           | asset       | date | Last workflow run.                  |
| `num_um_fav_count`          | asset       | long | Users who starred the asset.        |

A record with no activity has none of these fields. Filter with a range in a `filters` entry, for example `{"query_string": {"query": "num_um_fav_count:>=3"}}`.

**Your favorites:** `"favoritesOnly": true` limits both indexes to your own favorite assets and their files. Your favorites are read when the search runs (never stored per user in the index), up to the per-user favorites limit. Your permissions still apply. With usage metrics turned off, a `favoritesOnly` search answers `404`. `"includeMetrics": true` adds `isFavorite` to each asset hit and, as the star of the file's parent asset, to each file hit (from the same per-page favorites read, no extra read per hit).

**Total Downloads and Last Upload Date:** filter and sort on `num_um_dl_count` (assets and files) and `date_um_ul_last` (assets only), for example `{"query_string": {"query": "num_um_dl_count:[5 TO *]"}}` or `{"query_string": {"query": "date_um_ul_last:[\"2026-12-01\" TO \"2026-12-30\"]"}}`. An asset or file without downloads has no counter field and reads as zero: add `OR (*:* AND NOT _exists_:num_um_dl_count)` to a range that includes zero (`(num_um_dl_count:[* TO 5] OR (*:* AND NOT _exists_:num_um_dl_count))`) to keep those records. A search that mixes assets and files with a `date_um_ul_last` filter returns no files, so send `entityTypes: ["asset"]`. No new request field is needed.

### Metadata Fields

Metadata does not follow the prefix convention above. Both indexes store all of a record's metadata in one field, `MD_`, mapped as an OpenSearch `flat_object`, and the file index stores file attributes the same way in `AB_`. Keys appear inside those objects verbatim, with no type prefix, so metadata `{"product": "Training"}` reads back in a hit's `_source` as:

```json
"MD_": { "product": "Training" }
```

One field per index rather than one field per key is what keeps a deployment's metadata vocabulary from growing the index mapping without bound.

| Field             | Type        | Description                                                               |
| ----------------- | ----------- | ------------------------------------------------------------------------- |
| `MD_`             | flat_object | All of the record's metadata, keys verbatim. Both indexes.                |
| `AB_`             | flat_object | All of the file's attributes, keys verbatim. File index only.             |
| `geo_MD_location` | geo_shape   | Shape derived from metadata. See [Geospatial Search](#geospatial-search). |

Three separate things are worth keeping apart when reading the rest of this page:

-   **What the index stores** — the `MD_` and `AB_` objects above.
-   **What a query addresses internally** — one key as `MD_.{key}` or `AB_.{key}`, and a value-only search as the object itself, `MD_` (plus `AB_` on the file index), which matches any of its values. A value pattern that is not a prefix (a leading `*`, a `?` or an inner `*`) is sent to the `flat_object` value subfield `MD_._value` / `AB_._value` instead, and a key pattern of that kind to `MD_._valueAndPath` / `AB_._valueAndPath`, because OpenSearch answers such patterns on the object itself with key names and on a key with nothing. An exact value or a prefix (`PRJ-325`, `PRJ*`) matches the whole value. This is the same on Amazon OpenSearch Serverless and on provisioned domains.
-   **What a request may submit** — see below. The submitted spelling is normalized before the query is built, so it need not match either of the above.

#### Values of Several Words

A `metadataQuery` term is one value. In `both` mode a `key:value` term with a value without wildcards matches that key's exact value (`Plant:Line 3`), and a value with `*` or `?` is one pattern for the key's whole value (`Plant:Line 3*` matches `Line 3` and `Line 30`); a bare term without wildcards matches an exact value. In `value` mode a term without wildcards matches a record whose values contain every word, each anywhere inside a value, and a term with wildcards is one pattern for a whole value. Unlike the general `query`, no word of a value is matched on its own.

A value wrapped in one pair of double quotes is matched exactly, in `both` and `value` mode, as a bare term or as the value of a `key:value` term: `"SBXC-325"` and `ProjectCode:"SBXC-325"` match a value that is exactly `SBXC-325`, and `"Line 3"` matches the whole value `Line 3`. Inside the quotes `*` and `?` are literal characters, and a `:`, `AND` or `OR` belongs to the value. A quote that is not part of such a pair is a character of the value.

#### Metadata Key Spellings a Request May Use

`metadataKey` and `metadataQuery` accept the metadata key in three spellings, all of which resolve to the same field:

| Submitted        | Resolves to   | Notes                                                                  |
| ---------------- | ------------- | ---------------------------------------------------------------------- |
| `product`        | `MD_.product` | Canonical. A key with no prefix is read as metadata.                   |
| `MD_product`     | `MD_.product` | Entity prefix. Use `AB_{key}` to address a file attribute instead.     |
| `MD_str_product` | `MD_.product` | Type prefix (`str_`, `num_`, `bool_`, `date_`, `list_`, `gp_`, `gs_`). |

Do not carry the dot of the internal query path into a request. `MD_.product` is not one of the accepted spellings — it resolves to `MD_..product`, which no document holds, so the search succeeds and returns nothing.

---

## Search Response Structure

All search endpoints return the same response structure.

| Field                     | Type    | Description                                                                                                                                                                                                                                                                                                                                                  |
| ------------------------- | ------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `took`                    | integer | Time in milliseconds for the search to execute.                                                                                                                                                                                                                                                                                                              |
| `timed_out`               | boolean | Whether the search timed out.                                                                                                                                                                                                                                                                                                                                |
| `_shards`                 | object  | Shard execution statistics.                                                                                                                                                                                                                                                                                                                                  |
| `hits.total.value`        | integer | Number of matching records the caller can open.                                                                                                                                                                                                                                                                                                              |
| `hits.total.relation`     | string  | `"eq"` (exact count) or `"gte"` (lower bound; see [Counts and permissions](#counts-and-permissions)).                                                                                                                                                                                                                                                        |
| `hits.max_score`          | float   | Highest relevance score in results.                                                                                                                                                                                                                                                                                                                          |
| `hits.hits`               | array   | Array of matching documents.                                                                                                                                                                                                                                                                                                                                 |
| `hits.hits[]._index`      | string  | OpenSearch index name.                                                                                                                                                                                                                                                                                                                                       |
| `hits.hits[]._id`         | string  | Document identifier.                                                                                                                                                                                                                                                                                                                                         |
| `hits.hits[]._score`      | float   | Relevance score for this document.                                                                                                                                                                                                                                                                                                                           |
| `hits.hits[]._source`     | object  | The indexed document fields.                                                                                                                                                                                                                                                                                                                                 |
| `hits.hits[].highlight`   | object  | Highlighted matching text (if enabled).                                                                                                                                                                                                                                                                                                                      |
| `hits.hits[].explanation` | object  | Match explanation (if requested).                                                                                                                                                                                                                                                                                                                            |
| `aggregations`            | object  | Faceted aggregation buckets (if requested). Bucket keys and counts cover only records the caller can open; see [Counts and permissions](#counts-and-permissions).                                                                                                                                                                                            |
| `aggregationTotal`        | integer | Sum of the `str_databaseid` aggregation buckets (or `str_assetid` when that aggregation is absent), counted the same way as `aggregations`; `null` when no aggregation buckets are returned.                                                                                                                                                                 |
| `warnings`                | array   | Advisories of an otherwise successful answer, each `{code, message}`; empty for a complete one. `truncated:time`: the search's time bound stopped the per-hit permission checks before the requested page was full, so the page lists fewer records than match and `hits.total.relation` is `"gte"` (see [Counts and permissions](#counts-and-permissions)). |

Each aggregation returns at most 1,000 buckets per index, the values with the most records first, and `sum_other_doc_count`: the number of records whose value is not among the returned buckets, counted the same way as the buckets. It is `0` when every value is listed, so a value above `0` means the bucket list is cut. `aggregationTotal` also counts the records whose database is not among the returned buckets, so a search whose results span more than 1,000 databases is counted whole.

### Counts and permissions

Totals and aggregations honour the caller's asset permission constraints (`databaseId`, `assetName`, `assetType` and `tags` rules, allow and deny), in addition to the database-level access that limits which databases are searched. Each returned hit is still checked against the caller's permissions one by one.

-   **Exact counts.** When every rule that applies to the caller can be expressed as a search filter, `hits.total.value` is the number of matching records the caller can open and `hits.total.relation` is `"eq"`. Rule values made of plain text, `\`-escaped characters and `.` (any character except a line break), optionally ending in `.*`, can be expressed this way, for example `.obj`, `\.obj`, `proj.a` or `proj-.*`. A rule value is a regular expression, so `assetType equals .obj` also matches a type such as `xobj`; write `\.obj` to match only `.obj`.
-   **Lower bounds.** A rule value that uses other regular-expression syntax (for example `[pP]roj`, `a|b` or `a.*b`) cannot be counted in advance. The response then still lists every record the caller can open, but `hits.total.value` counts only the records known to be readable and `hits.total.relation` is `"gte"`. Each aggregation bucket is the larger of the known-readable count and the number of returned hits with that value, so bucket counts can be low but never include a record the caller cannot open. When OpenSearch returned every candidate record, the total and the buckets are exact and `relation` is `"eq"`.
-   **Files.** A file hit is checked against its parent asset's current record, which the file index does not hold. Rules that allow any database id (`.*`) or a database prefix give exact file counts. A rule that refuses an asset once it is archived, such as `databaseId equals <id>` in the shipped `database-readonly`, `database-user` and `database-admin` templates, gives file totals as a minimum, as do rules on `assetName`, `assetType` or `tags`.
-   **No counts.** When the caller's permissions cannot be read as search filters, or the OpenSearch domain refuses the filter (for example when `search.allow_expensive_queries` is disabled), the response carries no aggregations, `aggregationTotal` is `null`, and `hits.total.value` is the number of hits on the current fetch that passed the permission check.
-   **Paging under lower bounds.** When some hits are refused by the one-by-one check, the search fetches larger sets of candidates until the requested page is full or no candidates remain, so following `from`/`size` pages reaches every record the caller can open. The fetches end when no candidates remain, at 10,000 candidates per index, or after about 10 seconds for the fetches and the checks together, whichever comes first; a first fetch that answers late (the first search after idle time can take 10 to 30 seconds) still gets 5 seconds to check the records of the requested page, and no check runs later than 26.5 seconds after Amazon API Gateway received the request, which keeps the answer inside the API's 29-second limit. A first fetch that answers after that returns no records, with a minimum total and the `truncated:time` warning. A search stopped by the 10,000 or the time limit returns the readable records it reached, in order, and reports `hits.total.relation` `"gte"`; when the time limit stopped the checks before the requested page was full, the response also carries the `truncated:time` warning, which the web search page shows in its Search notice and the CLI prints under the results. Pages of a search over assets and files together list each record once, in the same order as one larger page. Searches for callers whose rules are all exact are answered by one fetch.
-   Pagination is limited to the first 10,000 records. A total above that reports how many records match, but pages past 10,000 cannot be requested.
