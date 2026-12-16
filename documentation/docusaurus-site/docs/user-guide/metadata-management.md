# Metadata Management

VAMS supports rich, typed metadata on every entity in the system. Metadata enables you to attach structured information to databases, assets, files, and asset links -- making your content searchable, categorized, and integrated with geospatial and 3D visualization features.

## Entity types

Metadata can be attached to five different entity types. Each entity type has its own storage and API endpoints.

| Entity type             | Description                                                              | Accessed from                     |
| ----------------------- | ------------------------------------------------------------------------ | --------------------------------- |
| **Database metadata**   | Key-value pairs attached to a database itself                            | Database detail page              |
| **Asset metadata**      | Key-value pairs attached to an asset                                     | Asset detail page, Metadata tab   |
| **File metadata**       | Typed key-value pairs attached to a specific file within an asset        | File detail panel, Metadata tab   |
| **File attributes**     | String-only key-value pairs attached to a specific file (separate index) | File detail panel, Attributes tab |
| **Asset link metadata** | Key-value pairs attached to a relationship between two assets            | Asset link detail panel           |

:::info
**File metadata** and **file attributes** are stored in separate indexes. File metadata supports all value types and is indexed in the primary metadata store. File attributes are string-only and are indexed in a separate Amazon OpenSearch Service index, enabling attribute-specific search patterns.
:::

## Metadata value types

Every metadata field has a value type that determines validation rules and the input control displayed in the user interface.

| Value type               | Description                           | Example value                                        |
| ------------------------ | ------------------------------------- | ---------------------------------------------------- |
| `string`                 | Single-line text                      | `Steel beam`                                         |
| `multiline_string`       | Multi-line text                       | `Detailed description\nwith line breaks`             |
| `number`                 | Numeric value (integer or decimal)    | `42.5`                                               |
| `boolean`                | True or false                         | `true`                                               |
| `date`                   | ISO 8601 date string                  | `2025-03-15T10:30:00Z`                               |
| `xyz`                    | 3D coordinate (x, y, z)               | `{"x": 1.0, "y": 2.0, "z": 3.0}`                     |
| `wxyz`                   | Quaternion rotation (w, x, y, z)      | `{"w": 1.0, "x": 0.0, "y": 0.0, "z": 0.0}`           |
| `matrix4x4`              | 4x4 transformation matrix             | `[[1,0,0,0],[0,1,0,0],[0,0,1,0],[0,0,0,1]]`          |
| `geopoint`               | GeoJSON Point geometry                | `{"type": "Point", "coordinates": [-122.4, 37.8]}`   |
| `geojson`                | Any valid GeoJSON geometry            | `{"type": "Polygon", "coordinates": [...]}`          |
| `lla`                    | Latitude, longitude, altitude         | `{"lat": 37.8, "long": -122.4, "alt": 10.0}`         |
| `json`                   | Arbitrary JSON data                   | `{"custom": "data", "count": 5}`                     |
| `inline_controlled_list` | Value selected from a predefined list | `Option A` (from list: Option A, Option B, Option C) |

:::warning
File attributes only support the `string` value type. Attempting to create a file attribute with any other type will result in a validation error.
:::

## Creating metadata

### Single metadata entry

1. Navigate to the entity's metadata view (for example, the **Metadata** tab on an asset detail page).
2. Choose **Add** or the add button in the metadata table header.
3. Enter a **key** (field name), select the **value type**, and provide the **value**.
4. Choose **Save** to persist the metadata.

If a metadata schema is active for this entity type, the form may pre-populate required fields and provide type-specific input controls.

### Bulk metadata creation

To create multiple metadata entries at once:

1. Navigate to the entity's metadata view.
2. Switch to **Bulk Edit** mode using the toggle in the toolbar.
3. Add multiple key-value-type rows.
4. Choose **Save All** to persist all entries in a single operation.

The bulk operation response indicates how many items succeeded and failed, with detailed error messages for any failures.

**Save All** saves in `REPLACE_ALL` mode, and VAMS decides that mode when you save: it needs permission to create, change and delete metadata on the asset, file or database (the `POST`, `PUT` and `DELETE` actions on it). **Save All** is offered to a role that may change metadata there, so for a role that may change it but not create or delete it, the save is refused.

![Asset detail page showing metadata section with key-value pairs](/img/view_asset_page_20261109_v2.7.png)

## Editing metadata

File metadata is read-only (no add, edit, bulk edit or commit) for a role whose permissions do not allow writing file metadata. Switching between the File Metadata and File Attributes tabs while a read is loading shows only the rows of the tab you are on. On a narrow screen the metadata table scrolls sideways inside its panel; it can be reached with the keyboard.

On an asset's, a file's or an asset link's metadata, **Edit** and **Clear** on a stored field and the **Bulk Edit** toggle are offered only to a role that may change metadata there (the `PUT` action on its route), and **Add Row** only to a role that may create it (`POST`). A field you add stays editable until you save it. A role that may not create, change or delete an asset link's metadata sees it read-only; links you add while creating an asset keep every control until the asset is saved.

VAMS supports two update modes for metadata:

| Update mode          | Behavior                                                                                                                                                                                                                                                                                                          |
| -------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **UPDATE** (default) | Updates only the specified metadata keys. Existing keys not included in the request are left unchanged.                                                                                                                                                                                                           |
| **REPLACE_ALL**      | Replaces the entire metadata set for the entity. All existing metadata keys not included in the request are deleted. Removing keys also requires delete permission on the metadata (the `DELETE` method on its route); without it the save is refused and nothing is written. Limited to 500 items per operation. |

To edit a metadata entry:

1. Choose the **Edit** button (pencil icon) on the metadata row.
2. Modify the value using the type-appropriate input control.
3. Choose **Save** to persist the change.

:::warning
The `REPLACE_ALL` mode permanently removes any metadata keys not included in the update request, and needs delete permission on the metadata to do so. Use this mode with caution.
:::

## Deleting metadata

Delete appears only for a role that may delete that metadata, on an asset, a file or an asset link. Another role can still add and change fields, and in Bulk Edit a CSV import keeps every stored field the file leaves out.

### Single deletion

Choose the **Delete** button (trash icon) on the metadata row you want to remove, then confirm the deletion.

### Bulk deletion

1. Select multiple metadata rows using the checkboxes.
2. Choose **Delete Selected** in the toolbar.
3. Confirm the deletion. The operation removes all selected metadata keys.

## Metadata schemas

Metadata schemas define the expected structure for metadata on a given entity type. Schemas enforce field names, value types, required fields, and controlled list options.

### Schema scope

Schemas are scoped to a specific database or to `GLOBAL`:

| Scope                 | Behavior                                               |
| --------------------- | ------------------------------------------------------ |
| **Database-specific** | Applies only to entities within that database          |
| **GLOBAL**            | Applies to entities across all databases in the system |

### Default schemas

A deployment can seed four GLOBAL default schemas (`defaultAssetLinks`, `defaultDatabase`, `defaultAsset` and `defaultAssetFile3dModel`), each controlled by an `app.metadataSchema.autoLoadDefault*` setting. A default is written once, and later deployments refresh it only while no user has edited it, so a default you edit or disable keeps your changes. A seeded default carries no `dateCreated` or `dateModified`; an edit sets `dateModified`, and `dateCreated` stays unset. Turning a setting off leaves its schema in place. A deleted default stays deleted until its seed resource is created again: after a deployment with its setting off and the next with it on, or after a change to an earlier setting, because the seed resources are numbered by position. A replaced metadata schema table starts with no defaults. See [Metadata schema settings](../deployment/configuration-reference.md#metadata-schema-appmetadataschema).

A fifth GLOBAL default, for file metadata, comes from the deployment-time file `infra/config/metadataSchema/defaultFileMetadataSchema.json`. It ships with no fields and seeds nothing until you add fields to it before deploying. See [Default file metadata schema file](../deployment/configuration-reference.md#default-file-metadata-schema-file).

When a release adds a field to a default schema, its release notes name the schema ID and the field. If you edited that schema, add the field yourself on the **Metadata Schema** page or with `vamscli metadata-schema update`, sending the full field list.

### Schema entity types

Each schema targets one entity type:

| Entity type         | Key                 | Description                                      |
| ------------------- | ------------------- | ------------------------------------------------ |
| Database Metadata   | `databaseMetadata`  | Defines metadata fields for databases            |
| Asset Metadata      | `assetMetadata`     | Defines metadata fields for assets               |
| File Metadata       | `fileMetadata`      | Defines metadata fields for files                |
| File Attribute      | `fileAttribute`     | Defines attribute fields for files (string-only) |
| Asset Link Metadata | `assetLinkMetadata` | Defines metadata fields for asset links          |

### Creating a schema

1. Navigate to **Metadata Schema** from the left navigation menu.
2. Select a database (or GLOBAL) from the database selector.
3. Choose **Create Schema**.
4. Fill in the schema details:
    - **Schema Name** -- A descriptive name for the schema.
    - **Entity Type** -- The target entity type (cannot be changed after creation).
    - **Enabled** -- Whether the schema is currently active.
    - **File Type Restriction** (optional, for `fileMetadata` and `fileAttribute` only) -- Comma-delimited file extensions that this schema applies to (for example, `.jpg,.png,.pdf`). If left empty, the schema applies to all file types.
5. Add one or more schema fields.
6. Choose **Create Schema**.

![Metadata schema editor showing field definitions and value types](/img/edit_schema_management_20261109_v2.7.png)

### File type restriction matching

A **File Type Restriction** is compared against the extension of the file's name:

-   Extensions are written with a leading dot (`.glb`). Saving a schema is rejected when an entry has no leading dot, is a bare `.`, has a second dot (`.tar.gz`), or contains `/` or `\`, because no file name can match it. An entry of that form already stored in a restriction matches no file, and the editor sends the stored list with every save, so correct the list when you next edit that schema.
-   The extension is read from the file's name, not from the whole path. A dot in a folder name is not an extension, so `folder.v2/part.glb` matches a schema restricted to `.glb`.
-   Matching is case-insensitive, and the last dot in the name decides the extension. `archive.tar.gz` matches `.gz`.
-   A file whose name carries no extension -- `LICENSE`, `Dockerfile`, `README` -- is validated only against schemas with no file type restriction. This is the same for a file at the root of an asset and for one under a folder whose name contains a dot.
-   `.all` in the list applies the schema to all file types, as does leaving the restriction empty.

### Schema field definitions

Each field in a schema has the following properties:

| Property                   | Required    | Description                                                                                                  |
| -------------------------- | ----------- | ------------------------------------------------------------------------------------------------------------ |
| **Field Name**             | Yes         | The metadata key name (must be unique within the schema)                                                     |
| **Value Type**             | Yes         | The data type for this field (see [Metadata value types](#metadata-value-types))                             |
| **Required**               | No          | When checked, this field must have a value when creating or updating metadata through the API                |
| **Sequence**               | No          | Display order number. Lower numbers appear first. Ordering is applied across all schemas for an entity type. |
| **Dependencies**           | No          | Other fields in the schema that must be filled before this field                                             |
| **Default Value**          | No          | A pre-populated value for this field, validated against the field's value type                               |
| **Controlled List Values** | Conditional | Required when value type is `inline_controlled_list`. Comma-delimited list of allowed values.                |

:::note
File attribute schemas can only contain fields with the `string` value type. Selecting the `fileAttribute` entity type automatically restricts all fields to string.
:::

### Multi-schema overlay behavior

Multiple schemas can apply to the same entity type within a database. When this occurs:

-   Fields from all applicable schemas are merged and displayed together.
-   Fields are ordered by their **sequence** number across all schemas.
-   If the same field name appears in multiple schemas with conflicting definitions, a **conflict indicator** is shown in the metadata interface.
-   Schema names are displayed alongside each field to indicate which schema defines it.

### Schema enforcement rules

Schema enforcement applies under specific conditions:

-   **Enforced on API create/update operations** -- When creating or updating metadata through the API, required fields defined in active schemas must be provided.
-   **Value types and controlled lists are checked on the values a write sets** -- A create or update checks the value type and controlled list of each key it adds or changes. A value already stored on the record that the schema would refuse, such as one a pipeline wrote, does not block an edit of another field and passes when sent back unchanged in a bulk edit. Changing it is checked like any new value, and changing it to the type the schema declares is allowed.
-   **Not enforced on pipeline output** -- Metadata written by processing pipelines is not validated against schemas. This allows pipelines to write arbitrary metadata without schema constraints.
-   **Database setting** -- When a database has the **Restrict Metadata Outside Schemas** option enabled and at least one schema exists for the entity type, users cannot create metadata keys that are not defined in a schema.

## CSV import and export

VAMS supports bulk metadata editing through CSV files:

1. **Export** -- From the metadata table, export current metadata to a CSV file.
2. **Edit** -- Modify the CSV file in a spreadsheet application. Each row represents a metadata key-value pair with its type.
3. **Import** -- Upload the modified CSV to apply changes in bulk.

This workflow is useful for large-scale metadata updates across many fields.

Import keeps schema fields at their current values. When a CSV row sets a schema field to a different value, that row is not applied, and after the import a notice lists each such row by key and CSV line number. Change those values in the bulk edit table before you choose **Save All**.

## Metadata versioning

Metadata is captured as part of asset versioning:

-   When a new asset version is created, the current metadata state is saved as a snapshot.
-   You can view metadata for any previous version by selecting the version from the version selector on the asset detail page.
-   When viewing a historical version's metadata, the interface switches to **read-only mode**.

## Restricting metadata outside schemas

Database administrators can enable the **Restrict Metadata Outside Schemas** setting on a database:

-   When enabled and at least one schema exists for the entity type, users cannot create metadata keys that are not defined in any active schema.
-   This ensures all metadata follows the defined schema structure.
-   The restriction applies only through the API and user interface, not to pipeline-generated metadata.
-   A key already stored on the record, such as one a pipeline added, passes the restriction on later edits, including value changes. Only a new key outside the schema is refused.
-   Asset link metadata is restricted when the database of either linked asset has the setting enabled. The restriction applies to both creating and updating asset link metadata, including **Save All** in bulk edit.

For more information about managing databases and their settings, see [Asset Management](asset-management.md).

:::tip[CLI alternative]
Metadata operations can also be performed via the command line. See [CLI Metadata Commands](../cli/commands/metadata.md).
:::
