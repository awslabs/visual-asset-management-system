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
            "bucketLayout": "{databaseId}/{assetId}",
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

`bucketName`, `baseAssetsPrefix` and `bucketLayout` describe the database's bucket registration (its `defaultBucketId`): the Amazon S3 bucket, the prefix in it (ending in `/`; `/` for the bucket root) and the folder layout of new assets under that prefix, `{assetId}` or `{databaseId}/{assetId}`, as `GET /buckets` answers it (`assetLayout`; a configuration registered before 2.7.0 is `{assetId}`). All three are `null` when the database has no bucket or the registration could not be read. `bucketStatus` is `disconnected` when that registration was removed from the deployment's configuration.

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

A database is created against a **bucket configuration** — a registered pairing of an Amazon S3 bucket and a base prefix. Bucket configurations come from two places:

-   **The deployment configuration** (`source` `static`): `app.assetBuckets`, covering both the bucket the deployment creates and any external buckets it is given. These are read-only to the API.
-   **Registered at run time** (`source` `runtime`), when `app.assetBuckets.runtimeRegistration.enabled` is `true`: buckets of the deployment account that an administrator registers, changes and removes through the [bucket registration routes](#register-a-bucket-at-run-time) below.

`GET /buckets` lists them so you can obtain the `defaultBucketId` a database requires. A registration whose entry was removed from `app.assetBuckets`, or a run-time registration that was deleted after it was active, is kept and reported as `disconnected`; it is not listed unless you pass `showDisconnected=true` or `showInactive=true`. A run-time registration that is `pending` or `disabled` is listed only with `showInactive=true`. Only the configurations your role may read through a `bucket` permission constraint are listed.

From the command line, [`vamscli bucket`](../cli/commands/bucket.md) lists the registrations and drives the run-time registration routes; the [MCP server](../mcp/mcp-server.md#tools) offers `list_buckets`, `get_bucket`, `get_bucket_access_policy` and, in its destructive tier, `register_bucket`, `update_bucket`, `validate_bucket` and `delete_bucket`.

### List bucket configurations

```
GET /buckets
```

#### Query parameters

| Parameter          | Type    | Required | Default | Description                                                                                                                                                                                             |
| ------------------ | ------- | -------- | ------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `maxItems`         | number  | No       | `3000`  | Maximum number of items to return (up to `30000`)                                                                                                                                                       |
| `pageSize`         | number  | No       | `3000`  | Number of items per page (up to `10000`)                                                                                                                                                                |
| `startingToken`    | string  | No       | `null`  | Pagination token from a previous response's `NextToken`                                                                                                                                                 |
| `showDisconnected` | boolean | No       | `false` | Also list the configurations that left the deployment's configuration, with `status` `disconnected`. Each row is still listed only when your role may read it.                                          |
| `showInactive`     | boolean | No       | `false` | List every configuration your role may read, whatever its `status`: `active`, `disconnected`, and run-time registrations that are `pending` or `disabled`. Includes everything `showDisconnected` adds. |

#### Response

| Field                                                                | Type    | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| -------------------------------------------------------------------- | ------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `bucketId`                                                           | string  | Identifier of the bucket configuration. This is the value to supply as `defaultBucketId` when creating or updating a database.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| `bucketName`                                                         | string  | Name of the Amazon S3 bucket used for asset storage.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| `baseAssetsPrefix`                                                   | string  | Base prefix within the bucket under which assets are stored, ending in `/`. `"/"` when assets are stored at the bucket root.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| `isDefault`                                                          | boolean | Whether this is the VAMS default asset bucket, which holds pipeline template data and execution-time run input and output under the `pipelines/` prefix. Exactly one bucket is default.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| `bucketRegion`                                                       | string  | The AWS Region the bucket is in; presigned URLs and Amazon S3 requests for the bucket are signed for it. `null` on a row written without a Region, which is the deployment Region.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| `bucketAccountId`                                                    | string  | The 12-digit AWS account that owns the bucket when it is not the deployment account; `null` otherwise (always `null` for a registration added at run time, which is of the deployment account).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| `isAccelerated`                                                      | boolean | Whether S3 Transfer Acceleration is on for the bucket. Uploads and downloads for an accelerated bucket use its accelerate endpoint. `false` when the registration does not say.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| `source`                                                             | string  | Where the configuration comes from: `static` (the deployment configuration) or `runtime` (registered at run time).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| `status`                                                             | string  | The state of the configuration: `active`, `disconnected` (left the configuration, or a run-time registration deleted after it was active), `pending` (registered at run time, not enabled yet) or `disabled`. Without `showDisconnected` or `showInactive` only `active` configurations are listed.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| `duplicateOfBucketId`                                                | string  | Set on a second row of the same bucket and prefix (an earlier release stored one when only the prefix's spelling changed): the `bucketId` of the row it duplicates. Both ids are one location; a change through either applies to every row of it. `null` otherwise.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| `assetLayout`                                                        | string  | The folder layout of new assets under `baseAssetsPrefix`: `{assetId}` or `{databaseId}/{assetId}`. A configuration registered before 2.7.0 is `{assetId}`. See [Asset layouts](../deployment/configuration-reference.md#asset-layouts).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| `autoCreateAssets`                                                   | boolean | Create assets for new folders. `true`: a file written straight to the bucket into a folder no asset owns creates an asset named after the folder (`survey/site-17/scan.e57` under the prefix creates `site-17`). `false`: such a file is not added to VAMS (bucket sync counts it as not attributed); a file in an existing asset's folder is synced either way.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| `autoCreateDatabases`                                                | boolean | Create a database when a folder names one that does not exist; only with the `{databaseId}/{assetId}` layout, always `false` with `{assetId}`. `true`: a new asset whose first folder names a database that does not exist creates that database on the registration first (`survey/site-17/scan.e57` creates `survey`, then `site-17` in it); the new database has no permission constraint of its own. `false`: the new asset goes in the fallback database (`defaultSyncDatabaseId`) and keeps its folder as its location. Either way, a folder that names a database on another bucket, an archived database, or an ID that is not valid or is reserved is rejected.                                                                                                                                                                                      |
| `defaultSyncDatabaseId`                                              | string  | The registration's fallback database: bucket sync puts a direct write whose folder names no database it can use in this database when it is on the registration, otherwise in the database `<defaultSyncDatabaseId>-<8 hex characters>` that bucket sync creates on the registration. Answered only when your role may `GET` that database; `null` otherwise, and when the row does not record it.                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| `tagSyncedObjects`                                                   | boolean | Tag each synced file version with its database and asset. `true`: bucket sync writes the object tags `VAMS:databaseId` and `VAMS:assetId` on each file version it adds to an asset, for Amazon S3 Lifecycle and Replication rules; the file's other tags are kept, and a version that already has 10 tags gets none. `false`: no tags are written, and files are synced the same way. VAMS never reads these tags to decide access.                                                                                                                                                                                                                                                                                                                                                                                                                           |
| `bucketKmsKeyArn`                                                    | string  | The customer managed KMS key the bucket encrypts with, as the registration records it; a validation run checks the bucket's default encryption against it. `null` when the registration records none (SSE-S3).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| `description`                                                        | string  | The text given when the bucket was registered at run time; `null` otherwise.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| `createdAt`, `registeredAt`, `activatedAt`, `adoptedAt`, `retiredAt` | string  | When the bucket was first registered at run time (kept when it is brought back; `null` for a bucket the deployment configuration added), last registered at run time, first enabled, taken over by the deployment configuration, and disconnected (ISO 8601); `null` when it never was.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| `transitions`                                                        | array   | The latest changes of the registration's kind or state, newest first, at most 10: `at` (UTC, to the second, for example `2026-12-24T19:45:20Z`), `from` and `to` (`<source>:<status>`, for example `static:disconnected`, or `none` for a new registration) and `by` (`deployment` for the creation of a configuration row, an adoption, a removal from the deployment configuration and a return to it, else a user id). A registration brought back at run time keeps the entry that disconnected it. Past 10 changes, the disables, re-enables and enables after a key change go first, then the oldest change after the first registration or creation. A configuration row an earlier version created has no creation entry.                                                                                                                             |
| `deleteAction`                                                       | string  | What [Delete a registration](#delete-a-registration) does to a run-time registration: `remove` (never active, so its row is deleted) or `disconnect` (active before, or a configuration registration brought back, so its row stays). `null` for a configuration row and a disconnected one, which the route refuses. The `DELETE` response's `action` says what was done.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| `permissions`                                                        | object  | Your role's allowed actions on the registration, `update`, `validate`, `accessPolicy` and `delete`, decided on the server by the run-time routes' own `bucket` checks (`PUT`, `PUT`, `PUT`, `DELETE`). All `false` on a configuration row, when run-time registration is off, and for a method your role's `api` grant refuses on `/buckets/{bucketId}` (asked once per answer; no row is then decided for it). Advisory: it lets a client show only the controls the API would accept, and each route still decides its own call (on every row of the location and on the registration's state). The refused checks of a page or answer are written to the authorization audit log as at most one probe summary record of the answering endpoint ([Permission Probe Records](../developer/audit-logging.md#permission-probe-records)), not as refused calls. |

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
            "duplicateOfBucketId": null,
            "assetLayout": "{assetId}",
            "autoCreateAssets": true,
            "autoCreateDatabases": false,
            "defaultSyncDatabaseId": "default",
            "tagSyncedObjects": true,
            "bucketKmsKeyArn": null,
            "description": null,
            "createdAt": null,
            "registeredAt": null,
            "activatedAt": null,
            "adoptedAt": null,
            "retiredAt": null,
            "transitions": [],
            "deleteAction": null,
            "permissions": {
                "update": false,
                "validate": false,
                "accessPolicy": false,
                "delete": false
            }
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
            "duplicateOfBucketId": null,
            "assetLayout": "{databaseId}/{assetId}",
            "autoCreateAssets": true,
            "autoCreateDatabases": false,
            "defaultSyncDatabaseId": "scans",
            "tagSyncedObjects": true,
            "bucketKmsKeyArn": null,
            "description": null,
            "createdAt": null,
            "registeredAt": null,
            "activatedAt": null,
            "adoptedAt": null,
            "retiredAt": null,
            "transitions": [],
            "deleteAction": null,
            "permissions": {
                "update": false,
                "validate": false,
                "accessPolicy": false,
                "delete": false
            }
        }
    ],
    "NextToken": null
}
```

`NextToken` is `null` on the last page.

:::note[Authorization]
The route itself is granted by an `api` constraint on `/buckets`, which the shipped permission templates grant to administrator roles alone (the `database-admin.json` template grants `GET` on `route__path starts_with "/buckets"`, so it reads the run-time registrations below with `GET /buckets/{bucketId}` and is refused registering, changing, validating and deleting them at Tier 1; its `bucket` constraint allows `GET` only). Each configuration is then listed only when the role may `GET` it through a `bucket` constraint (fields `bucketId`, `bucketName`, `bucketRegion`, `source`). A role without a `bucket` constraint gets an empty list. The seeded `admin` role and every shipped role template read every configuration (the `deny-tagged-assets.json` overlay adds no `bucket` constraint). When the rows a role may not read leave a page short, the route reads on within the same request, up to 10 reads of the table and while at least 10 seconds of the function's time are left, so a role that may read a few of many registrations gets them on the first page. Each read asks the table for at least 100 rows, whatever the page size. A page never holds more than `pageSize` items: it stops at the item that fills it, and `NextToken` continues right after that item, so no registration is skipped or listed twice. A page can still hold fewer items than its size; follow `NextToken` until it is `null`.
:::

#### Error responses

| Status | Description              |
| ------ | ------------------------ |
| `400`  | Invalid pagination token |
| `403`  | Not authorized           |
| `500`  | Internal server error    |

### Register a bucket at run time

```
POST /buckets/register
```

Available when `app.assetBuckets.runtimeRegistration.enabled` is `true` (see the [configuration reference](../deployment/configuration-reference.md)); otherwise the route is not deployed and is not listed by `GET /auth/routes/api`. Registers a bucket and prefix of the deployment account. A new registration is `pending`: it answers no lookups and no database can be put on it until it passes [validation](#request-a-validation-run) and is [enabled](#change-enable-or-disable-a-registration).

#### Request body

| Field                   | Type    | Required | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| ----------------------- | ------- | -------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `bucketName`            | string  | Yes      | 3-63 lower-case letters, digits and hyphens, starting and ending with a letter or digit, no dots. Names with a prefix or suffix S3 reserves, and buckets VAMS keeps other data in, are refused.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| `baseAssetsPrefix`      | string  | No       | The prefix VAMS uses in the bucket, default `/` (the bucket root). Letters, digits and `/ ! - _ . ' ( )` only, at most 256 characters, no empty, `.` or `..` folder, and not a folder name VAMS reserves. Stored with no leading `/` and one trailing `/`.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| `bucketRegion`          | string  | Yes      | The deployment Region, or one listed in `app.assetBuckets.runtimeRegistration.regions`.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| `defaultSyncDatabaseId` | string  | Yes      | The fallback database, for a direct write whose folder names no database bucket sync can use. Bucket sync uses the named database only when it is on this registration, and a new registration has none, so this is the name of a new database: bucket sync creates `<defaultSyncDatabaseId>-<8 hex characters>` on the registration (from the bucket name and prefix) and uses it from then on, so a new name is at most 54 characters. Your role needs `POST` on a `database` object that stands for any new database (a create grant no database constraint narrows). A database your role may read that is on another bucket is refused (`A fallback database must use this bucket registration. ...`, naming the database bucket sync would create). When bringing a registration back, a database on that registration may be named: your role needs `GET` on it and may create assets in it. |
| `bucketKmsKeyArn`       | string  | No       | The customer managed key the bucket encrypts with: a key of the deployment account in the bucket's Region.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| `assetLayout`           | string  | No       | `{assetId}` or `{databaseId}/{assetId}` (the default for a new registration).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| `autoCreateAssets`      | boolean | No       | Default `true`. Create assets for new folders (see the field above).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| `autoCreateDatabases`   | boolean | No       | Default `false`; only with the `{databaseId}/{assetId}` layout. Create a database when a folder names one that does not exist (see the field above). `true` lets bucket sync create a database for each new first-level folder, so it needs `POST` on a `database` object that stands for any new database (`autoCreateDatabases needs permission to create databases` otherwise).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| `tagSyncedObjects`      | boolean | No       | Default `true`. Tag each synced file version with its database and asset (see the field above).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| `description`           | string  | No       | At most 256 characters, with no control character (`description cannot contain control characters`).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |

#### Response

`201` with `message`, `revived` (`false`), `bucket` (the registration, as [Get a bucket registration](#get-a-bucket-registration) returns it), `nextSteps` and `accessPolicy` (the bucket policy, key-policy statements, Amazon EventBridge step and CORS rule to apply, as [Get the access policy of a registration](#get-the-access-policy-of-a-registration) returns them). When the exact bucket and prefix were registered before and left (an entry removed from `app.assetBuckets`, or a run-time registration deleted after it was active), the registration comes back instead: `200` with `revived` `true`, the same `bucketId`, its stored layout, and its databases and assets, as `pending`. Every stored row of the location comes back together or none does. A different `assetLayout` or `bucketRegion` than the stored one is refused.

Bringing a registration back rewrites its stored rows, so it also needs `GET` and `PUT` on the `bucket` object of every stored row of the location, as the row is stored (its own `bucketId` and `source`, `static` for a configuration entry that was removed): a row your role may not read answers `400` `This bucket and prefix cannot be registered`, one it may read but not change answers `403`.

A prefix that equals, contains or sits inside another registration of the same bucket is refused, and the bucket root overlaps every prefix. A run-time registration names the deployment account as the bucket's owner, so a bucket whose stored rows name another `bucketAccountId` (a configured cross-account bucket) is refused; the answer names no account. A bucket of another account that is not in the configuration registers as `pending` but fails `ownerAndRegion` and cannot be enabled; such a bucket goes in the deployment configuration (see [Before you register a bucket at run time](../deployment/external-s3-setup.md#before-you-register-a-bucket-at-run-time)). The most run-time registrations is `app.assetBuckets.runtimeRegistration.maxBuckets`, counted by location: deleted ones are not counted, and a location stored as two rows counts once. After its write the route reads the table again with a strongly consistent read; when another registration of an overlapping prefix, or one that takes the count past the limit, was stored at the same time, it undoes its own write and answers `409` (or the limit message), so two requests at once never both register one location.

#### Error responses

| Status | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| ------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `400`  | Invalid request; a Region, KMS key, layout or fallback database the deployment or your role does not allow (`defaultSyncDatabaseId not found or not available`; `A fallback database must use this bucket registration. ...` for a database on another bucket; `defaultSyncDatabaseId names a new database, which bucket sync creates as <defaultSyncDatabaseId>-<8 hex characters>; use at most 54 characters`; `autoCreateDatabases needs permission to create databases`); a `description` with a control character; a location of the deployment configuration; a prefix that overlaps another registration; a bucket the deployment configuration names as owned by another account (`This bucket is configured as owned by another account; only buckets of this deployment's account can be registered at run time`); an overlap, or a row of another owner, your role may not read (`This bucket and prefix cannot be registered`); the most registrations reached |
| `403`  | Not authorized: the route, `POST` on the requested location's `bucket` object (`bucketName`, `bucketRegion`, `source` `runtime`), or, to bring a registration back, `PUT` on a stored row's `bucket` object                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| `409`  | The location is already registered at run time, or another registration of it (or of an overlapping prefix) was made, or one of its stored rows changed, at the same time                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| `500`  | Internal server error                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |

### Get a bucket registration

```
GET /buckets/{bucketId}
```

Available when run-time registration is on. Returns the registration with the fields of the listing above and `validation`, its latest validation run (`runId`, `state` `running`, `passed` or `failed`, `startedAt`, `finishedAt`, `checks`, and `current`, which is `false` once the registration's settings changed after the run), or `null`. Works for configurations of both sources.

| Status | Description                                                                              |
| ------ | ---------------------------------------------------------------------------------------- |
| `200`  | The registration                                                                         |
| `403`  | Not authorized for the route                                                             |
| `404`  | `Bucket not found`: no such registration, or your role may not read it (the same answer) |
| `500`  | Internal server error                                                                    |

### Change, enable or disable a registration

```
PUT /buckets/{bucketId}
```

Changes a run-time registration. Needs `GET` and `PUT` on its `bucket` object. Send at least one of:

| Field                   | Type    | Description                                                                                                                                                                                                                                                                                                                                                                                        |
| ----------------------- | ------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `status`                | string  | `active` or `disabled`. `pending` moves only to `active`; `active` and `disabled` switch both ways. `active` needs a validation that passed for the current settings in the last 24 hours and is still the latest run: while a requested run has not finished, `active` answers `409` `A validation of this registration is running; wait for it to finish, then enable it if every check passed`. |
| `defaultSyncDatabaseId` | string  | A new fallback database: a database on this registration (your role needs `GET` on it and may create assets in it), or the name of a new database, as on register. A database your role may read that is on another bucket is refused.                                                                                                                                                             |
| `autoCreateAssets`      | boolean | Create assets for new folders.                                                                                                                                                                                                                                                                                                                                                                     |
| `autoCreateDatabases`   | boolean | Create a database when a folder names one that does not exist. Only with the `{databaseId}/{assetId}` layout; turning it on needs `POST` on any new `database`, as on register.                                                                                                                                                                                                                    |
| `tagSyncedObjects`      | boolean | Tag each synced file version with its database and asset.                                                                                                                                                                                                                                                                                                                                          |
| `description`           | string  | At most 256 characters, with no control character, as on register.                                                                                                                                                                                                                                                                                                                                 |
| `bucketKmsKeyArn`       | string  | A new key sets the registration back to `pending` until it is validated again; an empty string removes the key.                                                                                                                                                                                                                                                                                    |

A `disabled` registration is not used by VAMS. Files written to its bucket meanwhile are not added to VAMS and stay in the bucket: bucket sync receives their events and drops them, counted in its `RecordsDropped` metric under the reason `disabled`, and enabling the registration again does not add them. A file written into an existing asset's folder shows in that asset's file list once the registration is enabled again, because the file list reads the bucket, but it has no metadata and no search entry and starts no workflow.

`bucketName`, `baseAssetsPrefix`, `bucketRegion` and `assetLayout` never change; sending one with another value than the stored one is refused. A registration of the deployment configuration answers `400` (`This bucket and prefix are defined in the deployment configuration and cannot be changed here`). The response is `200` with `message` and `bucket`.

| Status | Description                                                                                                                                                                    |
| ------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `400`  | Invalid request, an unchangeable field, a KMS key or fallback database that is not allowed, or a registration of the configuration                                             |
| `403`  | Not authorized                                                                                                                                                                 |
| `404`  | `Bucket not found`                                                                                                                                                             |
| `409`  | Not validated for its current settings, a validation that is still running, a state change that is not allowed, a disconnected registration, or a change made at the same time |
| `500`  | Internal server error                                                                                                                                                          |

### Request a validation run

```
POST /buckets/{bucketId}/validate
```

Needs `GET` and `PUT` on the registration's `bucket` object. Starts a validation run of the registration's current settings and answers `202` with `message`, `bucketId` and `runId`. The run takes up to about two minutes; `GET /buckets/{bucketId}` shows its `state` (`running`, then `passed` or `failed`), `startedAt`, `finishedAt` and `checks`, each `{check, result, reason}` with `result` `pass`, `fail`, `warn` or `notRun` and a fixed reason. A second request while a run started in the last 15 minutes is `running` answers `409`; a newer run replaces an older one, whose result is then not written. A run that could not be started is `failed` at once with the one check `start`, and a new run can be requested straight away; a run that stopped on an unexpected error is `failed` with the one check `run` (`The validation stopped on an unexpected error; try again`). Enabling the registration needs a `passed` run of its current settings that finished in the last 24 hours.

The checks, in the order they run (what each failed check means and how to fix it: [External Amazon S3 bucket setup](../deployment/external-s3-setup.md#validating-a-bucket-registered-at-run-time)):

| Check (as the web and CLI name it)     | Passes when                                                                                                                                                                                                                                                                         |
| -------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `ownerAndRegion` (Owner and Region)    | The bucket belongs to the deployment account and is in the registration's `bucketRegion`                                                                                                                                                                                            |
| `versioning` (Versioning)              | Versioning is `Enabled`                                                                                                                                                                                                                                                             |
| `encryption` (Encryption)              | Default encryption is set; with `bucketKmsKeyArn`, it is SSE-KMS with that key; without it, it is SSE-S3 or the AWS managed key `aws/s3` (a customer managed key the registration does not name fails, and the reason names the key id)                                             |
| `notPublic` (Not public)               | The bucket policy does not make the bucket public                                                                                                                                                                                                                                   |
| `layout` (Layout)                      | The registration was given an `assetLayout`, was brought back with its stored layout, was enabled before (its stored layout applies to the files under the prefix), or its prefix holds no object version and no delete marker                                                      |
| `probeReadWrite` (Read and write test) | A test object `<prefix>.vams-validation/<runId>` is written, read back and listed, and every version and delete marker of it is removed. A bucket whose Object Lock configuration sets a default retention, or whose configuration cannot be read, fails before anything is written |
| `prefixScope` (Prefix scope)           | A list under a prefix outside the registration is refused (a whole-bucket registration passes)                                                                                                                                                                                      |
| `canaryDenied` (Untagged role refused) | A role of the account with no permissions and none of the deployment's access tags is refused when it reads the test object and when it writes `<test object>-canary` beside it (removed with the test object)                                                                      |
| `events` (Events)                      | The bucket sends events to Amazon EventBridge and the test object's event reaches VAMS within 90 seconds                                                                                                                                                                            |
| `cors` (CORS)                          | A CORS rule allows the web app's origin for `GET`, `PUT` and `HEAD` and exposes `ETag` (a deployment with no web app passes). A rule that allows every origin (`*`) is `warn`, which does not fail the run                                                                          |
| `location` (Location)                  | No other registration overlaps the bucket and prefix, it is not in the deployment configuration, and it is not a bucket VAMS keeps other data in                                                                                                                                    |
| `accessLogging` (Access logging)       | Server access logging is on. Advisory: `warn` when it is off, which does not fail the run                                                                                                                                                                                           |
| `bucketPolicy` (Bucket policy)         | The bucket policy holds every statement of [Get the access policy of a registration](#get-the-access-policy-of-a-registration) (a statement equal to one counts whatever its `Sid`). Advisory: `warn` when one is missing, there is no policy or it cannot be read                  |

Each check answers `result` `pass`, `fail`, `warn` (advisory, does not fail the run) or `notRun` (not run because an earlier check failed, reason `Not run because an earlier check failed`); only `fail` fails the run or counts as a failed check. When `ownerAndRegion` fails, every other check but `location` answers `notRun` and the run makes no other call to the bucket; the checks that need the test object answer `notRun` when it could not be written. A check whose call the bucket policy refused fails (`warn` for the two advisory checks) with a reason that says what was refused and names the statements of the registration's [access policy](#get-the-access-policy-of-a-registration) that allow it, `VamsValidationInspect` for the bucket settings and `VamsList` for the `layout` listing; a call that failed for another reason answers `The check could not run; try again`. The run writes a test object only after `ownerAndRegion`, `layout` and `location` passed, and removes it whatever a later check does. Every Amazon S3 call names the deployment account as the expected bucket owner. The run is audited as `bucketValidationRun`, on behalf of the user who requested it.

### Get the access policy of a registration

```
GET /buckets/{bucketId}/accessPolicy
```

Available when run-time registration is on. Needs `GET` and `PUT` on the registration's `bucket` object, like the other setup routes, so a role that may only read registrations does not get the policy text. Answers what the bucket's administrator applies so the deployment's roles reach the registration (how to apply and merge it: [The generated access policy](../deployment/external-s3-setup.md#the-generated-access-policy)). The answer of [Register a bucket at run time](#register-a-bucket-at-run-time) carries the same object as `accessPolicy` (`null` when it cannot be generated; `nextSteps` then names this route).

| Field                        | Type    | Description                                                                                                                                                                  |
| ---------------------------- | ------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `bucketId`                   | string  | The registration                                                                                                                                                             |
| `bucketName`                 | string  |                                                                                                                                                                              |
| `baseAssetsPrefix`           | string  | The canonical prefix (`/` for the bucket root)                                                                                                                               |
| `bucketRegion`               | string  |                                                                                                                                                                              |
| `statementIdPrefix`          | string  | `Vams`: every generated statement id starts with it                                                                                                                          |
| `bucketPolicy`               | object  | A bucket policy document of the generated statements                                                                                                                         |
| `bucketPolicyStatementIds`   | array   | Their `Sid`s, in order                                                                                                                                                       |
| `bucketPolicySizeBytes`      | integer | The compact size of `bucketPolicy`                                                                                                                                           |
| `bucketPolicySizeLimitBytes` | integer | `20480`, the Amazon S3 bucket policy limit                                                                                                                                   |
| `bucketPolicyFits`           | boolean | Whether `bucketPolicy` fits the limit on its own; the bucket's other statements count too                                                                                    |
| `bucketPolicySteps`          | array   | The commands that read, merge and write the bucket policy                                                                                                                    |
| `keyPolicyStatements`        | array   | With `bucketKmsKeyArn`: `kms:Decrypt` for the read tag and `kms:GenerateDataKey*` for the write tag, the same two (`Sid`s too) for every registration on the key; else `[]`  |
| `keyPolicySteps`             | array   | The commands that add them to the key policy (in place already when another registration on the key added them); `[]` without a key                                          |
| `eventBridge`                | object  | `notificationConfigurationEntry` (`{"EventBridgeConfiguration": {}}`) and `steps`, which keep the bucket's existing notification entries                                     |
| `cors`                       | object  | `corsRule`, the rule for the deployment's web origin (`GET`, `PUT`, `HEAD`; `ETag` and the range headers exposed), or `null` for a deployment with no web app; and `steps`   |
| `notes`                      | array   | What the generated statements leave open (in-progress upload names bucket-wide, no `HeadBucket`, access that stays after a delete) and what the deployment's settings change |

The read is audited as `bucketAccessPolicyGet`.

| Status | Description                                                                              |
| ------ | ---------------------------------------------------------------------------------------- |
| `200`  | The generated access                                                                     |
| `400`  | A registration of the deployment configuration: its access comes from the deployment     |
| `403`  | Not authorized: the route, or `PUT` on the registration's `bucket` object                |
| `404`  | `Bucket not found`: no such registration, or your role may not read it (the same answer) |
| `500`  | Internal server error, also when a deployment value cannot go into a policy              |

### Delete a registration

```
DELETE /buckets/{bucketId}
```

Needs `GET` and `DELETE` on the registration's `bucket` object, and `status` `pending` or `disabled` (an `active` registration answers `409`: disable it first). The response carries `action`:

-   `removed`: the registration was never active, so nothing names it and its row is deleted.
-   `disconnected`: the registration was active, so its row stays with `status` `disconnected`. Its databases and assets still resolve and answer `409` for file actions until the registration comes back, and a database can move to another bucket. Registering the same bucket and prefix again, or adding it to `app.assetBuckets`, brings it back with its `bucketId`.

Nothing in Amazon S3 changes.

:::note[Authorization]
Each route needs its `api` route grant and the registration's `bucket` object (`bucketId`, `bucketName`, `bucketRegion`, `source`): `GET` to see it, then `PUT` to change or validate it or read its access policy, and `DELETE` to delete it. A location stored as more than one row (a row with `duplicateOfBucketId`, written by an earlier release when only the prefix's spelling changed) is one registration: `PUT`, `DELETE` and the validation run act on every row of it, whichever of its `bucketId`s names it, in one transaction. Every row must be in one state (otherwise `409`), your role needs the method on every row's `bucket` object (otherwise `403`), enabling needs a passed validation on every row, and a location of more than 100 rows answers `409`. A registration your role may not read answers `404`, the same as one that does not exist; one it may read but not change answers `403`. The seeded `admin` role holds every method on every `bucket`. The bucket permission type is checked only on these routes, `GET /buckets` and the bucket a database is put on, never on asset or file actions.
:::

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
