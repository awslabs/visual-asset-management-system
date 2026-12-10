# Databases API

The Databases API allows you to create, retrieve, update, and delete databases. Databases are the top-level organizational containers in VAMS that hold assets, pipelines, and workflows. Each database has an associated Amazon S3 bucket for asset storage.

:::info[Authorization]
All endpoints require a valid JWT token in the `Authorization` header. Database endpoints enforce Casbin authorization using the `database` object type.
:::

:::note[Free-text whitespace]
Surrounding whitespace is removed from a submitted `description` before the length constraint is applied and before the value is stored, so a subsequent read returns the trimmed value. A padded value whose trimmed length falls below the documented minimum is rejected with `400`. Interior whitespace is preserved.
:::

---

## List all databases

Retrieves all databases.

```
GET /database
```

### Query parameters

| Parameter       | Type   | Required | Default | Description                                                   |
| --------------- | ------ | -------- | ------- | ------------------------------------------------------------- |
| `maxItems`      | number | No       | `10000` | Maximum number of items to return (up to `30000`)             |
| `pageSize`      | number | No       | `10000` | Number of items per page (up to `10000`)                      |
| `startingToken` | string | No       | `null`  | Pagination token from previous response                       |
| `showDeleted`   | string | No       | `false` | List only soft-deleted databases (active ones are not listed) |

### Response

```json
{
    "Items": [
        {
            "databaseId": "architecture-db",
            "description": "3D architectural models and floor plans",
            "dateCreated": "March 15 2026 - 10:30:00",
            "assetCount": 42,
            "defaultBucketId": "a1b2c3d4-e5f6-7890-abcd-ef1234567890",
            "bucketName": "vams-assets-abc123",
            "baseAssetsPrefix": "assets/",
            "restrictMetadataOutsideSchemas": false,
            "restrictFileUploadsToExtensions": "",
            "complianceSchemaName": "survey-compliance",
            "complianceAutoEval": true,
            "allowedAssetCapabilities": [],
            "defaultAssetCapabilities": []
        }
    ],
    "NextToken": null
}
```

`allowedAssetCapabilities` and `defaultAssetCapabilities` are sorted lists of capability ids. The first is what the database's assets may carry, the second is what a new asset gets when its create request names none. A database from before capabilities existed returns two empty lists and allows none. See [Asset capabilities of a database](../concepts/databases.md#asset-capabilities-of-a-database).

`complianceSchemaName` and `complianceAutoEval` describe the database's compliance schema binding as written by `PUT /compliance/bind/{databaseId}` (see [Compliance API — Bind a schema to a database](compliance.md#bind-a-schema-to-a-database)); both are `null` on a database with no binding, so a client can tell "unbound" from "automatic evaluation off". They are read through the database routes only — the binding is changed through the compliance routes.

`assetCount` counts the database's active (non-archived) assets and can exceed the assets the caller can list or open. Search totals count only records the caller can open (see [Search API — Counts and permissions](search.md#counts-and-permissions)).

### Error responses

| Status | Description                   |
| ------ | ----------------------------- |
| `400`  | Invalid pagination parameters |
| `403`  | Not authorized                |
| `500`  | Internal server error         |

---

## Get a database

Retrieves a single database by its identifier.

```
GET /database/{databaseId}
```

### Path parameters

| Parameter    | Type   | Required | Description         |
| ------------ | ------ | -------- | ------------------- |
| `databaseId` | string | Yes      | Database identifier |

### Response

Returns a single database object in the same format as the items in the list response, including `complianceSchemaName` and `complianceAutoEval` (`null` when the database has no compliance schema binding). `assetCount` counts the database's active (non-archived) assets and can exceed the assets the caller can list or open. Search totals count only records the caller can open (see [Search API — Counts and permissions](search.md#counts-and-permissions)).

### Error responses

| Status | Description                 |
| ------ | --------------------------- |
| `400`  | Invalid `databaseId` format |
| `403`  | Not authorized              |
| `404`  | Database not found          |
| `500`  | Internal server error       |

---

## Bucket configurations

A database is created against a **bucket configuration** — a registered pairing of an Amazon S3 bucket and a base prefix. Bucket configurations are registered at deployment time from the `app.assetBuckets` deployment configuration, covering both the bucket the deployment creates and any external buckets it is given, and cannot be created, changed, or removed through the API. This endpoint lists them so you can obtain the `defaultBucketId` a database requires. A registration whose entry was removed from `app.assetBuckets` is kept and reported as `disconnected`; it is not listed unless you pass `showDisconnected=true`, and neither is a bucket registered at run time that is pending or disabled. Only the configurations your role may read through a `bucket` permission constraint are listed.

### List bucket configurations

```
GET /buckets
```

#### Query parameters

| Parameter          | Type    | Required | Default | Description                                                                                                                                                    |
| ------------------ | ------- | -------- | ------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `maxItems`         | number  | No       | `3000`  | Maximum number of items to return (up to `30000`)                                                                                                              |
| `pageSize`         | number  | No       | `3000`  | Number of items per page (up to `10000`)                                                                                                                       |
| `startingToken`    | string  | No       | `null`  | Pagination token from a previous response's `NextToken`                                                                                                        |
| `showDisconnected` | boolean | No       | `false` | Also list the configurations that left the deployment's configuration, with `status` `disconnected`. Each row is still listed only when your role may read it. |

#### Response

| Field                 | Type    | Description                                                                                                                                                                                                                             |
| --------------------- | ------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `bucketId`            | string  | Identifier of the bucket configuration. This is the value to supply as `defaultBucketId` when creating or updating a database.                                                                                                          |
| `bucketName`          | string  | Name of the Amazon S3 bucket used for asset storage.                                                                                                                                                                                    |
| `baseAssetsPrefix`    | string  | Base prefix within the bucket under which assets are stored, ending in `/`. `"/"` when assets are stored at the bucket root.                                                                                                            |
| `isDefault`           | boolean | Whether this is the VAMS default asset bucket, which holds pipeline template data and execution-time run input and output under the `pipelines/` prefix. Exactly one bucket is default.                                                 |
| `bucketRegion`        | string  | The AWS Region the bucket is in; presigned URLs and Amazon S3 requests for the bucket are signed for it. `null` on a row written without a Region, which is the deployment Region.                                                      |
| `bucketAccountId`     | string  | The 12-digit AWS account that owns the bucket when it is not the deployment account; `null` otherwise.                                                                                                                                  |
| `isAccelerated`       | boolean | Whether S3 Transfer Acceleration is on for the bucket. Uploads and downloads for an accelerated bucket use its accelerate endpoint. `false` when the registration does not say.                                                         |
| `source`              | string  | Where the configuration comes from: `static` (the deployment configuration). `runtime` is reserved for buckets registered at run time.                                                                                                  |
| `status`              | string  | The state of the configuration. Only active configurations are listed, so the value is `active`; a retired one, and a bucket registered at run time that is `pending` or `disabled`, is left out.                                       |
| `assetLayout`         | string  | The folder layout of new assets under `baseAssetsPrefix`: `{assetId}` or `{databaseId}/{assetId}`. A configuration registered before 2.7.0 is `{assetId}`. See [Asset layouts](../deployment/configuration-reference.md#asset-layouts). |
| `autoCreateAssets`    | boolean | Whether a file written directly to the bucket into a folder no asset owns creates an asset.                                                                                                                                             |
| `autoCreateDatabases` | boolean | Whether, with the `{databaseId}/{assetId}` layout, a direct write under a folder named after a database that does not exist creates that database. Always `false` on a registration whose layout is `{assetId}`.                        |

```json
{
    "Items": [
        {
            "bucketId": "a1b2c3d4-e5f6-7890-abcd-ef1234567890",
            "bucketName": "vams-assets-abc123",
            "baseAssetsPrefix": "assets/",
            "isDefault": true,
            "bucketRegion": "us-west-2",
            "bucketAccountId": null,
            "isAccelerated": true,
            "source": "static",
            "status": "active",
            "assetLayout": "{assetId}",
            "autoCreateAssets": true,
            "autoCreateDatabases": false
        },
        {
            "bucketId": "b2c3d4e5-f6a7-8901-bcde-f12345678901",
            "bucketName": "east-coast-scans",
            "baseAssetsPrefix": "/",
            "isDefault": false,
            "bucketRegion": "us-east-1",
            "bucketAccountId": "222222222222",
            "isAccelerated": false,
            "source": "static",
            "status": "active",
            "assetLayout": "{databaseId}/{assetId}",
            "autoCreateAssets": true,
            "autoCreateDatabases": false
        }
    ],
    "NextToken": null
}
```

`NextToken` is `null` on the last page.

:::note[Authorization]
The route itself is granted by an `api` constraint on `/buckets`, which the shipped permission templates grant to administrator roles alone. Each configuration is then listed only when the role may `GET` it through a `bucket` constraint (fields `bucketId`, `bucketName`, `bucketRegion`, `source`). A role without a `bucket` constraint gets an empty list. The seeded `admin` role and every shipped role template read every configuration (the `deny-tagged-assets.json` overlay adds no `bucket` constraint). A page can hold fewer items than its size; follow `NextToken` until it is `null`.
:::

#### Error responses

| Status | Description              |
| ------ | ------------------------ |
| `400`  | Invalid pagination token |
| `403`  | Not authorized           |
| `500`  | Internal server error    |

---

## Create a database

Creates a new database associated with a pre-configured S3 bucket and prefix.

```
POST /database
```

### Request body

| Field                             | Type    | Required | Description                                                                                                                                                                                                                                                                                                                                                       |
| --------------------------------- | ------- | -------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `databaseId`                      | string  | Yes      | Unique database identifier (4-63 chars, alphanumeric plus `-` and `_`). Cannot be `GLOBAL` or a reserved S3 keyword (`pipeline(s)`, `preview(s)`, `temp-upload(s)`, `workspace(s)`), matched case-insensitively.                                                                                                                                                  |
| `description`                     | string  | Yes      | Description of the database (4-256 chars).                                                                                                                                                                                                                                                                                                                        |
| `defaultBucketId`                 | string  | Yes      | UUID of a pre-configured S3 bucket and prefix combination. Obtain it from [List bucket configurations](#list-bucket-configurations). The role must be allowed to `GET` it through a `bucket` constraint; a retired registration is refused.                                                                                                                       |
| `restrictMetadataOutsideSchemas`  | boolean | No       | When `true`, user and API metadata writes may add only keys defined in applied schemas. Keys already stored on a record pass; pipeline write-backs are not restricted. Defaults to `false`.                                                                                                                                                                       |
| `restrictFileUploadsToExtensions` | string  | No       | Comma-separated list of allowed file extensions (e.g., `.jpg,.png,.pdf`). Each starts with a dot and can contain letters, digits, `_` and further dots (`.x_t`, `.tar.gz`); a file is allowed when its name ends with one, case-insensitively. Use `.all` or leave blank to allow all. Defaults to empty.                                                         |
| `allowedAssetCapabilities`        | array   | No       | Capability ids the database's assets may carry (at most 32, each `^[a-z][a-zA-Z0-9]{2,63}$`, no repeats). Omitted: every capability that is available in this deployment, is set to be allowed on new databases and suits the database's bucket (one that does not suit it is left out, never an error). `[]` allows none. A list you name is checked as written. |
| `defaultAssetCapabilities`        | array   | No       | Capability ids a new asset gets when its create request names none; each must also be in the allowed list. Omitted: `[]`, so a new asset gets no capability unless the request says so.                                                                                                                                                                           |

### Request body example

```json
{
    "databaseId": "architecture-db",
    "description": "3D architectural models and floor plans",
    "defaultBucketId": "a1b2c3d4-e5f6-7890-abcd-ef1234567890",
    "restrictMetadataOutsideSchemas": false,
    "restrictFileUploadsToExtensions": ""
}
```

### Response

```json
{
    "databaseId": "architecture-db",
    "message": "Database created successfully",
    "allowedAssetCapabilities": [],
    "defaultAssetCapabilities": []
}
```

The two lists are the ones stored, including the ones applied because the request named none.

A list the database cannot hold answers `400` with a `code` beside the `message`: `CAPABILITY_NOT_AVAILABLE` (an id that is unknown, retired or not available in this deployment; one message for all three, `A requested capability is not available in this deployment.`), `CAPABILITY_NOT_AVAILABLE_FOR_DATABASE` (`Capability {id} is not available for this database because its bucket is in another Region.` or `...because its bucket does not have S3 versioning enabled.`) or `CAPABILITY_DEFAULT_NOT_ALLOWED` (`Default capability {id} must also be allowed.`). The bucket answer above comes first. Nothing is written for a refused request. Databases that bucket sync creates on its own get the same lists as a request that names none.

A capability added to `defaultAssetCapabilities` whose registry entry names a governing route also needs that route allowed to the caller (a `POST` or other method on the capability's route, judged on the caller's own roles, with the database id filled in and the other path parameter left as a placeholder), the same permission an asset's own capability toggle needs. A caller without it receives `403`, the refusal is audited with the route, and nothing is written. The check runs after the capability lists pass validation, so an id the deployment does not offer is answered `400` as before. A role that holds the route only for particular assets is refused, because a default applies to every new asset. Only an id newly added to the default list is checked: allowing a capability without defaulting it, removing one, resending an unchanged default list, moving the bucket and an omitted default list are not.

An unknown bucket id, one that is not active (retired, or a bucket registered at run time that is pending or disabled) and one the role may not read all get the same `400` with the body `{"message": "Bucket ID not found or not available"}`, so the answer does not tell them apart. [Update a database](#update-a-database) answers a move to such a bucket the same way.

### Error responses

| Status | Description                                                                                         |
| ------ | --------------------------------------------------------------------------------------------------- |
| `400`  | Validation error, database already exists, or the bucket is unknown, retired or not readable to you |
| `403`  | Not authorized                                                                                      |
| `500`  | Internal server error                                                                               |

---

## Update a database

Updates database metadata.

```
PUT /database/{databaseId}
```

### Path parameters

| Parameter    | Type   | Required | Description         |
| ------------ | ------ | -------- | ------------------- |
| `databaseId` | string | Yes      | Database identifier |

At least one field must be provided. The `databaseId` cannot be changed after creation.

### Request body

| Field                             | Type    | Required | Description                                                                                                                                                                                                                                                                                                                                              |
| --------------------------------- | ------- | -------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `description`                     | string  | No       | Updated description (4-256 chars).                                                                                                                                                                                                                                                                                                                       |
| `defaultBucketId`                 | string  | No       | UUID of a pre-configured S3 bucket and prefix combination, from [List bucket configurations](#list-bucket-configurations). Must reference an existing bucket configuration. Moving the database to another one needs `GET` on it through a `bucket` constraint, and a retired one is refused; the bucket the database already uses is not checked again. |
| `restrictMetadataOutsideSchemas`  | boolean | No       | When `true`, user and API metadata writes may add only keys defined in applied schemas. Keys already stored on a record pass; pipeline write-backs are not restricted.                                                                                                                                                                                   |
| `restrictFileUploadsToExtensions` | string  | No       | Comma-separated list of allowed file extensions (e.g., `.jpg,.png,.pdf`). Each starts with a dot and can contain letters, digits, `_` and further dots (`.x_t`, `.tar.gz`); a file is allowed when its name ends with one, case-insensitively. Use `.all` or leave blank to allow all.                                                                   |
| `allowedAssetCapabilities`        | array   | No       | Replaces the capability ids the database's assets may carry (at most 32; `[]` allows none). An id you add must be available in this deployment and suit the database's bucket. Moving the database to another bucket checks every allowed id against the new bucket. An id already on an asset stays on it when it is removed here.                      |
| `defaultAssetCapabilities`        | array   | No       | Replaces the capability ids a new asset gets when its create request names none (`[]` gives none). Each must also be in the allowed list that results from the request, so removing an allowed id that is also a default needs this list in the same request.                                                                                            |

### Request body example

```json
{
    "description": "Updated 3D architectural models",
    "restrictFileUploadsToExtensions": ".e57,.las,.laz,.ply"
}
```

### Response

```json
{
    "success": true,
    "message": "Database architecture-db updated successfully",
    "databaseId": "architecture-db",
    "operation": "update",
    "timestamp": "2026-03-16T14:20:00"
}
```

A caller who may call this route but is not permitted to update the database itself receives `403` whether or not the database exists, and nothing is written.

A capability added to `defaultAssetCapabilities` whose registry entry names a governing route also needs that route allowed to the caller (a `POST` or other method on the capability's route, judged on the caller's own roles, with the database id filled in and the other path parameter left as a placeholder), the same permission an asset's own capability toggle needs. A caller without it receives `403`, the refusal is audited with the route, and nothing is written. The check runs after the capability lists pass validation, so an id the deployment does not offer is answered `400` as before. A role that holds the route only for particular assets is refused, because a default applies to every new asset. Only an id newly added to the default list is checked: allowing a capability without defaulting it, removing one, resending an unchanged default list, moving the bucket and an omitted default list are not.

The capability lists use the same authorization as the other fields: there is no separate route. They are checked after that authorization and after the bucket checks, so an unknown or unreadable bucket answers first. A refused list answers `400` with the `code` values listed under [Create a database](#create-a-database). An update that adds an allowed id, or moves the database, while the registration of its bucket is not connected answers `409` with the message of the other bucket-not-connected answers, and nothing is written. An update that changes no capability list and does not move the database does not read the bucket. A move to another bucket checks every allowed id the deployment still knows, a retired one included; if the new bucket does not suit such an id the move is refused with `CAPABILITY_NOT_AVAILABLE_FOR_DATABASE`, and removing that id from `allowedAssetCapabilities` in the same request resolves it. Two edits made at the same time can leave a default that is not in the allowed list, because each is checked against the lists it read; creating an asset checks every default against the allowed list again, so no asset gets a capability the database does not allow.

### Error responses

| Status | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| ------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `400`  | Validation error, no updatable field supplied, database not found for a caller allowed to update it (`VAMS General Error: Database not found`), or the bucket is unknown, not active or not readable to you (`{"message": "Bucket ID not found or not available"}`, as for create), or a capability list the database cannot hold (with a `code`, see [Create a database](#create-a-database)), or the database's id is a reserved folder name (a database from before that rule) and the bucket stores assets under `{databaseId}/{assetId}` (`{"message": "This database ID is a folder name VAMS reserves, so the database cannot be on a bucket that stores assets under {databaseId}/{assetId}"}`) |
| `403`  | Not authorized                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| `409`  | A capability list adds an allowed id, or the database moves, and the database's bucket registration is not connected                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| `500`  | Internal server error                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |

---

## Delete a database

Soft-deletes a database.

```
DELETE /database/{databaseId}
```

### Path parameters

| Parameter    | Type   | Required | Description         |
| ------------ | ------ | -------- | ------------------- |
| `databaseId` | string | Yes      | Database identifier |

:::warning[Dependency check]
A database cannot be deleted if it contains active assets, pipelines, or workflows. Remove all dependent resources before deleting the database.
:::

The caller's permission is decided first, then the database is looked up, then the dependency check runs. A caller who is not authorized receives `403` whether or not the database exists, and a caller who is authorized receives `404` for a database that does not exist, whatever the database contains.

### Response

```json
{
    "message": "Database deleted"
}
```

### Error responses

| Status | Description                                                                                                                                     |
| ------ | ----------------------------------------------------------------------------------------------------------------------------------------------- |
| `400`  | Database has active assets, pipelines, or workflows, or an unexpected error stopped the delete (`VAMS General Error: Error deleting database.`) |
| `403`  | Not authorized                                                                                                                                  |
| `404`  | Database not found (`Record not found`), for a caller allowed to delete it                                                                      |
| `500`  | Internal server error                                                                                                                           |
| `503`  | Compliance is still building an index after an update; try again in a few minutes                                                               |

The `503` occurs only right after an update that adds the compliance evaluation table's `PipelineRuleWaitIndex`, while Amazon DynamoDB still builds that index: the delete changes nothing and works once the index is active (see [v2.6 to v2.7](../deployment/update-the-solution.md#v26-to-v27)).

A delete that fails after it has started leaves the database in place with its compliance data readable and changeable, as before the delete. Compliance cascades awaiting approval and pipeline rules waiting to start that the delete already closed stay closed.

---

## Related resources

-   [Assets API](assets.md) -- Manage assets within databases
-   [Pipelines API](pipelines.md) -- Define pipelines scoped to databases
-   [Workflows API](workflows.md) -- Create workflows within databases
-   [Authorization API](auth.md) -- Configure database-level access permissions
