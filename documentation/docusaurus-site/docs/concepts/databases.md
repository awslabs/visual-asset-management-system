# Databases

A **database** is the top-level organizational boundary in VAMS. It groups related assets together, maps them to an Amazon S3 bucket, and establishes governance rules for metadata and file uploads. Every asset in VAMS belongs to exactly one database.

## What a database represents

A database in VAMS is not a traditional relational database. It is a logical container that:

-   Associates a set of assets with a specific Amazon S3 bucket and prefix.
-   Defines governance settings such as metadata schema restrictions and allowed file upload extensions.
-   Provides a security boundary for permission controls -- roles can be scoped to specific databases.
-   Tracks an asset count that is updated as assets are created, archived, or deleted.

:::info[Database vs. Amazon S3 bucket]
A database does not create an Amazon S3 bucket on its own. Buckets are provisioned during CDK deployment (either created automatically or configured as external buckets). When creating a database, you select an existing bucket and prefix combination from the available bucket configurations.
:::

## Creating a database

To create a database, you provide the following fields:

| Field                             | Required | Description                                                                                                                                                                                                                                           |
| --------------------------------- | -------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `databaseId`                      | Yes      | Unique identifier. 4-63 characters, alphanumeric plus `-` and `_`. Cannot be `GLOBAL` or a reserved Amazon S3 keyword (`pipeline`, `pipelines`, `preview`, `previews`, `temp-upload`, `temp-uploads`, `workspace`, `workspaces`), case-insensitively. |
| `description`                     | Yes      | Human-readable description. 4-256 characters.                                                                                                                                                                                                         |
| `defaultBucketId`                 | Yes      | References a pre-configured Amazon S3 bucket and prefix combination.                                                                                                                                                                                  |
| `restrictMetadataOutsideSchemas`  | No       | When `true`, metadata for assets and files in this database must conform to an applied metadata schema. Defaults to `false`.                                                                                                                          |
| `restrictFileUploadsToExtensions` | No       | Comma-separated list of allowed file extensions (e.g., `.jpg,.png,.pdf`). Use `.all` or leave blank to allow all extensions (subject to system-wide restrictions). Defaults to empty (no restrictions).                                               |

:::warning[Database name restrictions]
The `databaseId` cannot be changed after creation. Choose a meaningful, permanent identifier. The value `GLOBAL` is reserved for cross-database operations such as schemas and pipelines. The `databaseId` also cannot match (case-insensitively) a reserved Amazon S3 keyword — `pipeline`, `pipelines`, `preview`, `previews`, `temp-upload`, `temp-uploads`, `workspace`, or `workspaces` — because the identifier becomes a path segment inside the asset bucket and would collide with folders VAMS reserves for system use.
:::

### Example: creating a database

```json
{
    "databaseId": "building-scans-2025",
    "description": "3D scans of commercial buildings collected in 2025",
    "defaultBucketId": "a1b2c3d4-e5f6-7890-abcd-ef1234567890",
    "restrictMetadataOutsideSchemas": true,
    "restrictFileUploadsToExtensions": ".e57,.las,.laz,.ply"
}
```

## How databases map to Amazon S3 buckets

Each database is associated with a bucket and prefix combination from the Amazon S3 asset buckets table. This mapping is established at database creation time through the `defaultBucketId` field.

```mermaid
graph LR
    DB1[Database: building-scans] --> B1["Amazon S3 Bucket\ns3://vams-assets-abc123/"]
    DB2[Database: cad-models] --> B1
    DB3[Database: external-data] --> B2["Amazon S3 Bucket\ns3://customer-bucket/vams/"]

    B1 --> P1["Prefix: assets/"]
    B2 --> P2["Prefix: imported/"]

    style DB1 fill:#e8eaf6,stroke:#3f51b5,color:#1a237e
    style DB2 fill:#e8eaf6,stroke:#3f51b5,color:#1a237e
    style DB3 fill:#e8eaf6,stroke:#3f51b5,color:#1a237e
    style B1 fill:#e8f5e9,stroke:#388e3c,color:#1b5e20
    style B2 fill:#e8f5e9,stroke:#388e3c,color:#1b5e20
    style P1 fill:#e3f2fd,stroke:#1976d2,color:#0d47a1
    style P2 fill:#e3f2fd,stroke:#1976d2,color:#0d47a1
```

Key points about bucket mapping:

-   **Multiple databases can share the same Amazon S3 bucket** if they use different prefixes. This is configured during CDK deployment through the `externalAssetBuckets` configuration.
-   **Each database has a base assets prefix** (e.g., `assets/`) under which all asset data for that database is stored.
-   **Assets are stored at** `{baseAssetsPrefix}{assetId}/` or `{baseAssetsPrefix}{databaseId}/{assetId}/` within the bucket, per the registration's `assetLayout` ([Asset layouts](../deployment/configuration-reference.md#asset-layouts)).
-   **The bucket must exist** in the Amazon S3 asset buckets configuration table before a database can reference it.

## Database-level settings

### Metadata schema restrictions

When `restrictMetadataOutsideSchemas` is set to `true`, user and API metadata writes for assets and files within the database are validated against applied metadata schemas. Asset link metadata is validated when the database of either linked asset sets it, on create and update alike. If no schema is applied to a given entity, the restriction has no effect for that entity.

This setting is useful for enforcing data quality standards across a team or project. Users and API callers cannot add ad-hoc metadata fields, and the values they set must match the schema definition.

The restriction applies to user and API metadata writes. It refuses a key that is new to the record and not defined by an applied schema. A key already stored on the record passes, including when its value changes. Pipeline write-backs are not restricted: a pipeline can add keys outside the schema, and those keys then pass on later edits of the record. Value types and controlled lists are likewise checked only for the values a user or API write sets, so a stored value the schema would refuse does not block edits of other fields.

### File upload extension restrictions

The `restrictFileUploadsToExtensions` field allows administrators to limit which file types can be uploaded through the VAMS API. This restriction:

-   Applies to every upload through the VAMS API (the web application, VamsCLI, other API clients, ingest-asset and workflow outputs).
-   Does **not** apply to files placed directly into the Amazon S3 bucket.
-   Uses a comma-separated format: `.jpg,.png,.pdf`.
-   Accepts entries that start with a dot and contain letters, digits, `_` and further dots, such as `.x_t` or `.tar.gz`. A file matches an entry when its name ends with the entry, compared case-insensitively, and the part of the name before the entry holds a character other than a dot. See [File type restrictions](files-and-versions.md#file-type-restrictions).
-   Supports the special value `.all`: when `.all` is in the list, all extensions are allowed and the rest of the list is ignored.
-   Operates in addition to the system-wide blocked file extensions list (e.g., `.exe`, `.dll`, `.bat` are always blocked).

:::tip[Combining restrictions]
Use extension restrictions alongside metadata schema restrictions for comprehensive data governance. For example, a point cloud database might restrict uploads to `.e57,.las,.laz,.ply` and enforce a schema requiring scan date and coordinate system metadata.
:::

### Asset capabilities of a database

A database decides which [asset capabilities](assets.md#asset-capabilities) its assets may carry. Two lists on the database hold the decision:

-   `allowedAssetCapabilities` -- the capabilities an asset in the database may have. A database without the list, or with an empty one, allows none.
-   `defaultAssetCapabilities` -- the allowed capabilities that a new asset gets when its create request does not name any. It is a subset of the allowed list. A default applies to every new asset in the database, whatever the creator's rights on the route that governs the capability: the route is checked once, when an editor adds the capability to the defaults, and not again for each creator.

How the lists start:

-   A database created through the API, the web application, VamsCLI or by bucket sync (a folder named after a database that does not exist yet) allows the capabilities that are available in the deployment, are set to be allowed on new databases and suit the database's default bucket. A capability that does not suit the bucket (for example a bucket in another Region, or without S3 versioning, depending on the capability) is left out without an error. A request can name its own lists instead, and a named list is checked as written.
-   The default list starts empty, so a new asset gets no capability on its own until an administrator chooses one. Once the default list holds a capability, every new asset in the database that does not name its own list gets it, including an asset that bucket sync creates for a new folder written straight to the bucket; with an empty default list those assets get none.
-   A database that exists when a deployment is upgraded, and a database created while a capability was not available, keep two empty lists. Turning a capability on later never rewrites a database; an administrator edits it.

Changing the lists:

-   Allowing a capability checks that it is available and that the database's default bucket suits it. Moving the database to another bucket checks every allowed capability against the new bucket.
-   Removing a capability from the allowed list never removes it from assets that already have it; those assets keep it and can remove it. If the capability is also a default, send the default list in the same request.
-   Defaults apply when an asset is created through the API, the ingest routes or bucket sync without a capability list. Changing them never changes an existing asset.
-   Allowing a capability uses the permissions of the rest of the database record (create and update on the database). Making a capability a default also needs the route that capability names, as turning it on for one asset does, because a default switches it on for every new asset; a caller without that route is refused and nothing changes. Removing a default or leaving the list as it is needs no extra permission.

## The GLOBAL database concept

VAMS reserves the keyword `GLOBAL` for cross-database operations. You cannot create a database named `GLOBAL`. The GLOBAL scope is used in contexts where an entity applies across all databases rather than being scoped to a single one:

-   **Metadata schemas** can be created with a `GLOBAL` database scope, making them available for application to assets in any database.
-   **Pipelines and workflows** can be associated with the `GLOBAL` database, allowing them to process assets from any database.

## Database metadata

Databases themselves can carry metadata. Database-level metadata is stored separately from asset and file metadata, and is useful for recording information about the database as a whole (e.g., project name, data source, collection date range).

## Listing and filtering databases

The list databases API supports pagination and filtering:

| Parameter       | Description                                                                    |
| --------------- | ------------------------------------------------------------------------------ |
| `maxItems`      | Maximum number of databases to return. Default: 30,000.                        |
| `pageSize`      | Number of databases per page. Default: 3,000.                                  |
| `startingToken` | Pagination token from a previous response.                                     |
| `showDeleted`   | When `true`, returns only archived (soft-deleted) databases. Default: `false`. |

Each database in the response includes its current `assetCount`, reflecting the number of active (non-archived) assets. The count is not filtered by permissions, so it can exceed the assets the caller can list or open.

## Updating a database

After creation, the following fields can be updated:

-   `description` -- Update the human-readable description.
-   `defaultBucketId` -- Change the associated Amazon S3 bucket (the new bucket must exist in the configuration).
-   `restrictMetadataOutsideSchemas` -- Toggle metadata schema enforcement.
-   `restrictFileUploadsToExtensions` -- Update the allowed file extension list.
-   `allowedAssetCapabilities` and `defaultAssetCapabilities` -- Choose which capabilities the database's assets may carry and which of them new assets get. See [Asset capabilities of a database](#asset-capabilities-of-a-database).

:::note[Changing the bucket]
Changing a database's `defaultBucketId` affects where **new** assets are stored. Existing assets remain in their original bucket location.

After a database moves to another bucket, a new asset cannot take a location that overlaps an asset the database still holds in its old bucket: the same folder, a folder above or inside it, or a file next to a folder of its own name. VAMS keeps the previews and viewer data of all of a database's assets in one place keyed by the file's path, so two such assets would read and delete each other's previews. The create answers `400` (and so does unarchiving an asset whose location overlaps a live asset in another bucket). For a create, an archived asset in the old bucket counts as well, because it keeps its previews and can be unarchived: pick another folder, or permanently delete the old asset first. A create is also refused when the check cannot settle the location because another storage bucket of this deployment holds more assets inside the location than the check reads, or the location is nested more than 32 folder levels deep, counting the bucket's base prefix; pick a narrower folder, or a shallower one when it is nested too deeply. `auxBaseCollisionsReport`, a read-only step of the [v2.6 to v2.7 migration](../deployment/update-the-solution.md), lists the pairs created before this rule existed.

One case stays open and is accepted: two assets in different buckets that each hold a file at the same preview-shaped name (`*.previewFile.*`) share that one file's previews only if a workflow is run on that file by picking it explicitly, because folder runs skip such files.
:::

## Database deletion

Database deletion in VAMS is a **soft delete** operation. When a database is deleted:

1. The system checks for active workflows, pipelines, and assets. If any exist, deletion is blocked.
2. The `databaseId` is modified by appending `#deleted` (e.g., `building-scans` becomes `building-scans#deleted`).
3. The original record is removed from the active database table.
4. The archived record is preserved for audit purposes.

:::warning[Prerequisites for deletion]
Before a database can be deleted, all assets within it must be removed or archived, and all associated workflows and pipelines must be deleted. The system enforces these checks automatically. Assets archived before the deletion stay archived and cannot be unarchived until a database with the same ID is created again.
:::

## What's next

-   Learn how assets are organized within databases: [Assets](assets.md)
-   Understand file operations and versioning: [Files and Versions](files-and-versions.md)
-   Configure metadata schemas for data governance: [Metadata and Schemas](metadata-and-schemas.md)
