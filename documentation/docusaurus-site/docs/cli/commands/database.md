---
sidebar_label: Database
title: Database Commands
---

# Database Commands

Manage VAMS databases and Amazon S3 bucket configurations. Databases are logical containers for organizing assets.

:::note[Pagination]
List commands (`database list`, `database list-buckets`) share a common pagination model. `--page-size` is passed to the API to control items per request. `--auto-paginate` fetches all pages up to `--max-items` (default: 10000); `--max-items` is a CLI-side limit and is ignored (with a warning) unless `--auto-paginate` is set. For manual paging, use the `NextToken` from a response as the next `--starting-token`. `--auto-paginate` and `--starting-token` cannot be combined.
:::

---

## database list

List all databases in the VAMS system.

```bash
vamscli database list [OPTIONS]
```

| Option             | Type    | Required | Description                                                                |
| ------------------ | ------- | -------- | -------------------------------------------------------------------------- |
| `--show-deleted`   | Flag    | No       | List only deleted databases (active ones are not listed)                   |
| `--page-size`      | INTEGER | No       | Number of items per page                                                   |
| `--max-items`      | INTEGER | No       | Maximum total items to fetch (only with `--auto-paginate`, default: 10000) |
| `--starting-token` | TEXT    | No       | Token for manual pagination                                                |
| `--auto-paginate`  | Flag    | No       | Automatically fetch all items                                              |
| `--json-output`    | Flag    | No       | Output raw JSON response                                                   |

```bash
vamscli database list
vamscli database list --show-deleted
vamscli database list --auto-paginate
vamscli database list --auto-paginate --max-items 5000
vamscli database list --page-size 200 --starting-token "token123"
vamscli database list --json-output
```

---

## database get

Get details for a specific database, including metadata, bucket information, and asset count.

```bash
vamscli database get [OPTIONS]
```

| Option                | Type | Required | Description                         |
| --------------------- | ---- | -------- | ----------------------------------- |
| `-d`, `--database-id` | TEXT | Yes      | Database ID to retrieve             |
| `--show-deleted`      | Flag | No       | Include deleted databases in search |
| `--json-output`       | Flag | No       | Output raw JSON response            |

The output (and the entries of `database list`) prints the database's bucket registration: `Bucket Name`, `Base Assets Prefix` and `Bucket Layout` (`{databaseId}/{assetId}` or `{assetId}`, the folder layout of new assets under the prefix; from VAMS 2.8.0, so no layout line is printed against an earlier server), and a `Bucket Status` line when that registration is not `active`. `--json-output` carries `bucketName`, `baseAssetsPrefix`, `bucketLayout` and `bucketStatus` as the API answers them.

Output includes database ID, description, creation date, asset count, default bucket ID, bucket name and base assets prefix, metadata restriction status, file upload extension restrictions, and the `Allowed Capabilities` and `Default Capabilities` lines (`None` when empty or when the API returns no lists). `database list` prints the same two lines, and `--json-output` carries `allowedAssetCapabilities` and `defaultAssetCapabilities`.

```bash
vamscli database get -d my-database
vamscli database get -d my-database --show-deleted
vamscli database get -d my-database --json-output
```

:::tip[Database not found]
If a database is not found, try `--show-deleted` to include deleted databases in the search.
:::

---

## database create

Create a new database in VAMS.

```bash
vamscli database create [OPTIONS]
```

| Option                                  | Type | Required    | Description                                                               |
| --------------------------------------- | ---- | ----------- | ------------------------------------------------------------------------- |
| `-d`, `--database-id`                   | TEXT | Yes         | Database ID to create                                                     |
| `--description`                         | TEXT | Conditional | Database description (required unless using `--json-input`)               |
| `--default-bucket-id`                   | TEXT | Conditional | Default bucket ID (prompts interactively if omitted)                      |
| `--restrict-metadata-outside-schemas`   | Flag | No          | Restrict metadata to fields defined in the database schema                |
| `--restrict-file-uploads-to-extensions` | TEXT | No          | Comma-separated list of allowed file extensions (e.g., `.pdf,.docx,.jpg`) |
| `--allowed-capability`                  | TEXT | No          | Capability ID assets in this database may turn on (repeatable)            |
| `--default-capability`                  | TEXT | No          | Capability ID turned on for each new asset (repeatable; must be allowed)  |
| `--clear-allowed-capabilities`          | Flag | No          | Allow no capabilities (sends an empty list)                               |
| `--clear-default-capabilities`          | Flag | No          | Turn on no capability by default (sends an empty list)                    |
| `--json-input`                          | TEXT | No          | JSON input file path or JSON string with all database data                |
| `--json-output`                         | Flag | No          | Output raw JSON response                                                  |

:::note
When `--default-bucket-id` is omitted, the CLI lists available buckets and prompts for a selection. In `--json-output` mode this prompt is unavailable, so `--default-bucket-id` is required. Use `vamscli database list-buckets` to find a bucket ID.
:::

### Configuration fields

-   **Metadata restriction** — when `--restrict-metadata-outside-schemas` is set, only metadata fields defined in the database schema can be added to assets.
-   **File extension restriction** — `--restrict-file-uploads-to-extensions` accepts a comma-separated list of extensions with leading dots (e.g., `.pdf,.docx,.jpg`). An extension can contain letters, digits, `_` and further dots (`.x_t`, `.tar.gz`), and a file matches when its name ends with it, case-insensitively. The special value `.all` bypasses the restriction; an empty or omitted value applies no restriction.
-   **Capability lists** — `--allowed-capability` names the capabilities assets in the database may turn on, and `--default-capability` the ones each new asset gets when its creator names none. A default must also be allowed. When you give neither option the server applies the registry's defaults for a new database, and an option you give overrides the same key in `--json-input`. An option and the flag that clears the same list cannot be combined (`Cannot use both --allowed-capability and --clear-allowed-capabilities`, and the same for the default pair; exit status 2). A refusal carries a `code`, shown in brackets after the server's message and as `code` in the `--json-output` error document: `CAPABILITY_NOT_AVAILABLE`, `CAPABILITY_NOT_AVAILABLE_FOR_DATABASE` (the database's default bucket does not meet the capability's rules) or `CAPABILITY_DEFAULT_NOT_ALLOWED` (a default that is not in the allowed list), all HTTP 400.

### JSON input format

```json
{
    "databaseId": "my-database",
    "description": "Database description",
    "defaultBucketId": "550e8400-e29b-41d4-a716-446655440000",
    "restrictMetadataOutsideSchemas": true,
    "restrictFileUploadsToExtensions": ".pdf,.docx,.jpg"
}
```

`--json-input` accepts either a JSON string or a path to a JSON file. The `-d`/`--database-id` option always overrides the `databaseId` in the JSON payload.

### Examples

```bash
vamscli database create -d my-database --description "My Database"
vamscli database create -d my-database --description "My Database" --default-bucket-id "bucket-uuid"
vamscli database create -d my-database --description "My Database" --restrict-metadata-outside-schemas
vamscli database create -d my-database --description "My Database" --restrict-file-uploads-to-extensions ".pdf,.docx,.jpg"
vamscli database create -d my-database --json-input database-config.json --default-bucket-id "bucket-uuid" --json-output
```

---

## database update

Update an existing database in VAMS.

```bash
vamscli database update [OPTIONS]
```

| Option                                   | Type | Required | Description                                                            |
| ---------------------------------------- | ---- | -------- | ---------------------------------------------------------------------- |
| `-d`, `--database-id`                    | TEXT | Yes      | Database ID to update                                                  |
| `--description`                          | TEXT | No       | New database description                                               |
| `--default-bucket-id`                    | TEXT | No       | New default bucket ID                                                  |
| `--restrict-metadata-outside-schemas`    | Flag | No       | Enable metadata restriction                                            |
| `--no-restrict-metadata-outside-schemas` | Flag | No       | Disable metadata restriction                                           |
| `--restrict-file-uploads-to-extensions`  | TEXT | No       | Set allowed file extensions                                            |
| `--clear-file-extensions`                | Flag | No       | Clear file extension restrictions                                      |
| `--allowed-capability`                   | TEXT | No       | Capability ID assets may turn on (repeatable; replaces the list)       |
| `--default-capability`                   | TEXT | No       | Capability ID turned on for new assets (repeatable; replaces the list) |
| `--clear-allowed-capabilities`           | Flag | No       | Allow no capabilities                                                  |
| `--clear-default-capabilities`           | Flag | No       | Turn on no capability by default                                       |
| `--json-input`                           | TEXT | No       | JSON input file path or JSON string                                    |
| `--json-output`                          | Flag | No       | Output raw JSON response                                               |

:::note
At least one updatable field must be provided (otherwise the command errors). The flags `--restrict-metadata-outside-schemas` and `--no-restrict-metadata-outside-schemas` are mutually exclusive, as are `--restrict-file-uploads-to-extensions` and `--clear-file-extensions`, `--allowed-capability` and `--clear-allowed-capabilities`, and `--default-capability` and `--clear-default-capabilities`. A capability option overrides the same key in `--json-input`. The `-d`/`--database-id` option overrides any `databaseId` in a `--json-input` payload.
:::

```bash
vamscli database update -d my-database --description "Updated description"
vamscli database update -d my-database --default-bucket-id "new-bucket-uuid"
vamscli database update -d my-database --restrict-metadata-outside-schemas
vamscli database update -d my-database --no-restrict-metadata-outside-schemas
vamscli database update -d my-database --restrict-file-uploads-to-extensions ".pdf,.png"
vamscli database update -d my-database --clear-file-extensions
vamscli database update -d my-database --allowed-capability capA --allowed-capability capB --default-capability capA
vamscli database update -d my-database --clear-default-capabilities
vamscli database update -d my-database --json-input '{"description":"Updated","restrictMetadataOutsideSchemas":true}'
```

---

## database delete

Delete a database from VAMS.

```bash
vamscli database delete [OPTIONS]
```

| Option                | Type | Required | Description               |
| --------------------- | ---- | -------- | ------------------------- |
| `-d`, `--database-id` | TEXT | Yes      | Database ID to delete     |
| `--confirm`           | Flag | Yes      | Confirm database deletion |
| `--json-output`       | Flag | No       | Output raw JSON response  |

:::warning[Deletion prerequisites]
The database must not contain any active assets, workflows, or pipelines before it can be deleted. The `--confirm` flag is required. When the command runs in an interactive terminal without `--json-output`, an additional confirmation prompt must be answered; in a script, pipe or CI job, or with `--json-output`, `--confirm` alone proceeds.
:::

```bash
vamscli database delete -d my-database --confirm
vamscli database delete -d my-database --confirm --json-output
```

---

## database list-buckets

List available Amazon S3 bucket configurations for use with databases.

```bash
vamscli database list-buckets [OPTIONS]
```

| Option                | Type    | Required | Description                                                                            |
| --------------------- | ------- | -------- | -------------------------------------------------------------------------------------- |
| `--page-size`         | INTEGER | No       | Number of items per page                                                               |
| `--max-items`         | INTEGER | No       | Maximum total items to fetch (only with `--auto-paginate`, default: 10000)             |
| `--starting-token`    | TEXT    | No       | Token for manual pagination                                                            |
| `--auto-paginate`     | Flag    | No       | Automatically fetch all items                                                          |
| `--show-disconnected` | Flag    | No       | Also list registrations that left the deployment configuration (status `disconnected`) |
| `--show-inactive`     | Flag    | No       | List every registration your role may read, whatever its status (see below)            |
| `--json-output`       | Flag    | No       | Output raw JSON response                                                               |

By default only active registrations are listed. A registration that left the configuration is `disconnected`: its databases and assets answer `409` to file and workflow actions until the bucket is registered again. `--show-disconnected` lists those registrations too, each under the same per-bucket permission check, and the `Status` line (`status` in `--json-output`) shows `disconnected`. The web app does not list them.

`--show-inactive` lists every registration your role may read whatever its `status`: `active`, `disconnected`, and the buckets registered at run time that are `pending` (not enabled yet) or `disabled`. It includes everything `--show-disconnected` adds, and sends `showDisconnected` with `showInactive`, so a deployment of an earlier version, which reads only `showDisconnected`, still lists the disconnected ones. The output keeps the same shape; [`vamscli bucket list`](bucket.md#bucket-list) shows the same rows with the run-time registration fields.

`database get` and `assets get` print a `Bucket Status` line when the bucket of the database or asset is not `active`; `--json-output` always carries `bucketStatus` when the API returns it.

Output includes bucket ID, bucket name, base assets prefix, Region, account (for another account's bucket), whether S3 Transfer Acceleration is on (`Accelerated: Yes` or `No`; `--json-output` carries it as `isAccelerated`, and a response without the field reads as `No`), whether the bucket is the VAMS default, its source (`static` for a bucket from the deployment configuration), its status (`active`), its asset layout (`{assetId}` or `{databaseId}/{assetId}`; `assetLayout` in `--json-output`) and whether direct writes to the bucket create assets and databases (`autoCreateAssets`, `autoCreateDatabases`). A response that omits these settings reads as `{assetId}`, creating assets and not databases. Only the buckets your role may read through a `bucket` permission constraint are listed; a role without one gets `No bucket configurations found.` Use a returned bucket ID with `database create --default-bucket-id` or `database update --default-bucket-id`.

:::note[The VAMS default bucket]
Exactly one bucket in a deployment is the VAMS default (`isDefault: true`). It houses all VAMS-managed pipeline data — configuration template offload and execution-time run I/O under the `pipelines/` prefix — independently of which bucket a database stores its assets in.
:::

```text
ID: bucket-uuid-1
Name: my-asset-bucket
Base Assets Prefix: /
Region: us-west-2
Accelerated: Yes
VAMS Default Bucket: Yes
Source: static
Status: active
Asset Layout: {assetId}
Create Assets For Direct Writes: Yes
Create Databases For Direct Writes: No
```

```bash
vamscli database list-buckets
vamscli database list-buckets --auto-paginate
vamscli database list-buckets --page-size 200 --starting-token "token123"
vamscli database list-buckets --json-output
```

---

## Workflow Examples

### Databases with restrictions

```bash
# Enforce metadata schemas (for compliance and data governance)
vamscli database create -d schema-enforced-db \
  --description "Schema-Enforced Database" \
  --default-bucket-id "bucket-uuid" \
  --restrict-metadata-outside-schemas

# Accept only specific file types (e.g., CAD models)
vamscli database create -d cad-models \
  --description "CAD Models Database" \
  --default-bucket-id "bucket-uuid" \
  --restrict-file-uploads-to-extensions ".step,.stp,.iges,.igs"

# Combine both controls, then remove them later
vamscli database update -d existing-db --restrict-metadata-outside-schemas
vamscli database update -d existing-db --no-restrict-metadata-outside-schemas --clear-file-extensions
```

### Automation with JSON

```bash
# Capture current state for migration or backup
vamscli database list --json-output > current-databases.json
vamscli database get -d my-database --json-output > my-database-config.json
vamscli database list-buckets --json-output > bucket-configs.json

# Create from a saved JSON config (bucket ID required in JSON output mode)
vamscli database create -d automated-db --json-input database-config.json --default-bucket-id "bucket-uuid" --json-output
```

## Related Pages

-   [Asset Commands](assets.md)
-   [Bucket Commands](bucket.md)
-   [File Commands](files.md)
-   [Metadata Commands](metadata.md)
-   [Search Commands](search.md)
