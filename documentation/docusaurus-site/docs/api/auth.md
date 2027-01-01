# Authorization API

The Authorization API provides endpoints for managing permission constraints, roles, user-role assignments, Cognito user management, and API keys. These resources control access to all VAMS functionality through a two-tier Casbin ABAC/RBAC authorization model.

:::info[Two-tier authorization]
VAMS enforces authorization at two levels:

-   **Tier 1 (API-level)**: Controls which API routes a role can access.
-   **Tier 2 (Object-level)**: Controls which data entities (databases, assets, pipelines, etc.) a role can access.

Both tiers must allow access for a request to succeed.
:::

:::note[Free-text whitespace]
Surrounding whitespace is removed from a submitted `description` before the length constraint is applied and before the value is stored, so a subsequent read returns the trimmed value. A padded value whose trimmed length falls below the documented minimum is rejected with `400`. Interior whitespace is preserved.
:::

---

## Constraints

Constraints define the authorization policies that determine what actions users and groups can perform on specific resource types.

### List constraints

Retrieves all permission constraints.

```
GET /auth/constraints
```

#### Query parameters

| Parameter       | Type   | Required | Default | Description                                                                      |
| --------------- | ------ | -------- | ------- | -------------------------------------------------------------------------------- |
| `maxItems`      | number | No       | `30000` | Ceiling on the constraints returned in one response (1-30000).                   |
| `pageSize`      | number | No       | `3000`  | Constraints per page (1-10000). A value above 3000 is served in 3000-item pages. |
| `startingToken` | string | No       | `null`  | Pagination token from a previous response's `NextToken`.                         |

The page served is the smallest of `pageSize`, `maxItems`, and 3,000 — the bound that keeps a page of whole constraints, each carrying its criteria and permission lists, within the AWS Lambda response limit.

#### Response

`NextToken` is present only when more constraints remain; page until it is absent. It is an opaque string: pass it back on `startingToken` unmodified.

```json
{
    "message": {
        "Items": [
            {
                "constraintId": "admin-full-access",
                "name": "Admin Full Access",
                "description": "Full access to all resources",
                "objectType": "asset",
                "criteriaAnd": [{ "field": "databaseId", "value": ".*", "operator": "contains" }],
                "criteriaOr": [],
                "groupPermissions": [
                    { "groupId": "admin-role", "permission": "GET", "permissionType": "allow" }
                ],
                "userPermissions": []
            }
        ],
        "NextToken": "eyJ..."
    }
}
```

#### Error responses

| Status | Description                                         |
| ------ | --------------------------------------------------- |
| `400`  | `startingToken` is not a token this listing emitted |
| `403`  | Not authorized                                      |
| `500`  | Internal server error                               |

---

### Get a constraint

Retrieves a specific constraint by ID.

```
GET /auth/constraints/{constraintId}
```

#### Path parameters

| Parameter      | Type   | Required | Description           |
| -------------- | ------ | -------- | --------------------- |
| `constraintId` | string | Yes      | Constraint identifier |

---

### Create a constraint

Creates a new permission constraint.

```
POST /auth/constraints/{constraintId}
```

#### Path parameters

| Parameter      | Type   | Required | Description                  |
| -------------- | ------ | -------- | ---------------------------- |
| `constraintId` | string | Yes      | Unique constraint identifier |

#### Request body

| Field              | Type   | Required | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| ------------------ | ------ | -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `name`             | string | Yes      | Human-readable name for the constraint                                                                                                                                                                                                                                                                                                                                                                                                                              |
| `description`      | string | Yes      | Description of the constraint's purpose                                                                                                                                                                                                                                                                                                                                                                                                                             |
| `objectType`       | string | Yes      | Resource type this constraint applies to: a core type (`database`, `asset`, `api`, `web`, `tag`, `tagType`, `role`, `userRole`, `pipeline`, `workflow`, `metadataSchema`, `complianceSchema`, `complianceEvaluation`, `complianceCascade`, `complianceBinding`, `auditLog`, `bucket`, `job`) or a permission object type the deployment registers. [List constraint permission objects](#list-constraint-permission-objects) returns the types a deployment accepts |
| `criteriaAnd`      | array  | No       | AND criteria for matching resources (all must match)                                                                                                                                                                                                                                                                                                                                                                                                                |
| `criteriaOr`       | array  | No       | OR criteria for matching resources (at least one must match)                                                                                                                                                                                                                                                                                                                                                                                                        |
| `groupPermissions` | array  | Yes      | Permissions granted to roles/groups                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| `userPermissions`  | array  | No       | Permissions granted to specific users                                                                                                                                                                                                                                                                                                                                                                                                                               |

At least one of `criteriaAnd` or `criteriaOr` must contain an entry.

Each entry in `groupPermissions`:

| Field            | Type   | Required | Description                                  |
| ---------------- | ------ | -------- | -------------------------------------------- |
| `groupId`        | string | Yes      | Role/group name                              |
| `permission`     | string | Yes      | HTTP action (`GET`, `PUT`, `POST`, `DELETE`) |
| `permissionType` | string | Yes      | `allow` or `deny`                            |

Each entry in `criteriaAnd` or `criteriaOr`:

| Field      | Type   | Required | Description                                      |
| ---------- | ------ | -------- | ------------------------------------------------ |
| `field`    | string | Yes      | Field to match (e.g., `databaseId`, `assetType`) |
| `value`    | string | Yes      | Value to match against (supports `*` wildcard)   |
| `operator` | string | Yes      | Comparison operator (`equals`, `contains`, etc.) |

:::note[Combining AND and OR criteria]
A constraint may define both `criteriaAnd` and `criteriaOr`. When both are present, access is granted only if **all** `criteriaAnd` entries match **and at least one** `criteriaOr` entry matches.
:::

#### Request body example

```json
{
    "name": "Database Reader",
    "description": "Read-only access to assets in the production database",
    "objectType": "asset",
    "criteriaAnd": [
        {
            "field": "databaseId",
            "value": "production-db",
            "operator": "equals"
        }
    ],
    "criteriaOr": [],
    "groupPermissions": [
        {
            "groupId": "viewer-role",
            "permission": "GET",
            "permissionType": "allow"
        }
    ],
    "userPermissions": []
}
```

#### Response

`operation` is `create` for a new constraint, and `update` when a constraint with this ID already exists.

```json
{
    "success": true,
    "message": "Constraint database-reader created/updated successfully",
    "constraintId": "database-reader",
    "operation": "create",
    "timestamp": "2026-03-15T10:30:00.000000",
    "constraint": "{\"identifier\": \"database-reader\", \"name\": \"Database Reader\", \"description\": \"Read-only access to assets in the production database\", \"objectType\": \"asset\", \"criteriaAnd\": [{\"field\": \"databaseId\", \"value\": \"production-db\", \"operator\": \"equals\"}], \"groupPermissions\": [{\"groupId\": \"viewer-role\", \"permission\": \"GET\", \"permissionType\": \"allow\"}]}"
}
```

#### Error responses

| Status | Description                                                                                                                                                                                                                                                                                                                                                                                                       |
| ------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `400`  | Invalid parameters, missing required criteria, an object type the deployment does not offer (such as one of an add-on it has not enabled, which the message says), or a role that does not exist; or the constraint's existing stored items could not be read or removed. In the last case the submitted definition is not stored and the constraint may still grant its earlier permissions; repeat the request. |
| `403`  | Not authorized                                                                                                                                                                                                                                                                                                                                                                                                    |
| `500`  | Internal server error                                                                                                                                                                                                                                                                                                                                                                                             |

---

### Update a constraint

Updates an existing constraint.

```
PUT /auth/constraints/{constraintId}
```

#### Path parameters

| Parameter      | Type   | Required | Description           |
| -------------- | ------ | -------- | --------------------- |
| `constraintId` | string | Yes      | Constraint identifier |

#### Request body

Same structure as [Create a constraint](#create-a-constraint).

#### Response

Same structure as [Create a constraint](#create-a-constraint), with `operation` set to `update` when the constraint already exists; a `PUT` to an identifier that is not in use creates the constraint and returns `create`. The error responses are also the same; an update whose existing stored items cannot be removed returns `400` without storing the submitted definition.

---

### Delete a constraint

Deletes a permission constraint.

```
DELETE /auth/constraints/{constraintId}
```

#### Path parameters

| Parameter      | Type   | Required | Description           |
| -------------- | ------ | -------- | --------------------- |
| `constraintId` | string | Yes      | Constraint identifier |

#### Response

```json
{
    "success": true,
    "message": "Constraint database-reader deleted successfully",
    "constraintId": "database-reader",
    "operation": "delete",
    "timestamp": "2026-03-15T10:30:00.000000"
}
```

#### Error responses

| Status | Description                                                                                                                                                                       |
| ------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `400`  | Invalid constraint ID, or the delete could not confirm that all of the constraint's stored items were removed. The constraint may still grant its permissions; repeat the delete. |
| `403`  | Not authorized                                                                                                                                                                    |
| `500`  | Internal server error                                                                                                                                                             |

---

### Import constraint template

Imports a constraint configuration from a JSON template file. This is useful for bulk-provisioning permissions.

```
POST /auth/constraintsTemplateImport
```

#### Request body

The request body is a permission template with a `variableValues` object added. A shipped template from `documentation/permissionsTemplates/` can be posted unmodified apart from that addition.

| Field            | Type   | Required | Description                                                                                                                                                                                    |
| ---------------- | ------ | -------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `metadata`       | object | No       | Template header: `name` (required), `description`, `version`. The name appears in the response message and the audit record. `template` is accepted as an alternative key for the same object. |
| `variables`      | array  | No       | Variable definitions: `name`, `required`, `description`, `default`. A required variable without a value in `variableValues` and without a `default` rejects the request.                       |
| `variableValues` | object | Yes      | Values substituted for the `{{VARIABLE}}` placeholders in the constraints. `ROLE_NAME` is required and is used as the `groupId` of every created constraint.                                   |
| `constraints`    | array  | Yes      | Constraint definitions: `name`, `description`, `objectType`, `criteriaAnd`, `criteriaOr`, `groupPermissions`. At least one constraint is required.                                             |

```json
{
    "metadata": { "name": "Database Read-Only", "version": "1.0" },
    "variables": [
        {
            "name": "DATABASE_ID",
            "required": true,
            "description": "The databaseId to scope permissions to"
        },
        {
            "name": "ROLE_NAME",
            "required": true,
            "description": "The existing role to attach these constraints to"
        }
    ],
    "variableValues": { "DATABASE_ID": "my-db", "ROLE_NAME": "my-db-reader" },
    "constraints": [
        {
            "name": "{{ROLE_NAME}}-database-read",
            "description": "Read access to {{DATABASE_ID}}",
            "objectType": "database",
            "criteriaAnd": [],
            "criteriaOr": [
                { "field": "databaseId", "operator": "equals", "value": "{{DATABASE_ID}}" }
            ],
            "groupPermissions": [{ "action": "GET", "type": "allow" }]
        }
    ]
}
```

#### Response

```json
{
    "success": true,
    "message": "Successfully imported 1 constraints from template 'Database Read-Only' for role 'my-db-reader'",
    "constraintsCreated": 1,
    "constraintIds": ["8d6c2b1e-6f8a-4a0e-9d2a-3f1b7c5e9a10"],
    "timestamp": "2026-03-15T10:30:00.000000"
}
```

#### Error responses

| Status | Description                                                                                                                                                                                                                                                                                                                      |
| ------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `400`  | Invalid template: missing `ROLE_NAME`, a `ROLE_NAME` that is not an existing role (the message names the value sent and nothing is written; create the role first), a required variable without a value, an unknown object type or criteria field, an object type of an add-on the deployment has not enabled, or no constraints |
| `403`  | Not authorized                                                                                                                                                                                                                                                                                                                   |
| `500`  | Internal server error, including a roles lookup that could not be completed (nothing is written)                                                                                                                                                                                                                                 |

---

### List constraint permission objects

Retrieves the master mapping used when authoring constraints: the object types (with the fields valid on each), the criteria operators, the permissions (HTTP actions), and the permission types. The constraints editor and CLI use this as the authoritative source for `objectType`, criteria `field`, `operator`, `permission`, and `permissionType` values.

`objectTypes` lists the core types first, then any permission object types the deployment registers in its add-on or fork constants files (see [Extending VAMS in a Fork](../developer/customizing-vams.md#permission-object-types)). A registered type is listed even though no constraint grants access to it yet; no role, admin included, has access to it until one does. An add-on's types are listed only while the deployment enables the add-on (or, for a type of an optional add-on feature, that feature); a constraint stored earlier with such a type is still returned by the constraint list and get operations, and can be deleted.

```
GET /auth/constraints/permissionObjects
```

#### Response

```json
{
    "message": {
        "objectTypes": [
            {
                "label": "Asset",
                "value": "asset",
                "fields": [
                    { "label": "Database ID", "value": "databaseId" },
                    { "label": "Asset Name", "value": "assetName" },
                    { "label": "Asset Type", "value": "assetType" },
                    { "label": "Tags", "value": "tags" }
                ]
            }
        ],
        "operators": [{ "label": "Equals", "value": "equals" }],
        "permissions": [{ "label": "View/GET", "value": "GET" }],
        "permissionTypes": [{ "label": "Allow", "value": "allow" }]
    }
}
```

:::note[Authoritative field matrix]
A constraint criterion whose `field` is not valid for its `objectType` is rejected at create/update and template import, and out-of-matrix or deprecated fields are ignored during authorization evaluation.
:::

#### Error responses

| Status | Description           |
| ------ | --------------------- |
| `403`  | Not authorized        |
| `500`  | Internal server error |

---

## API route listing

These endpoints expose the deployment's API route surface from the master route definitions. They are useful when authoring API authorization constraints (`route__path` values) and for discovering which endpoints a user can call.

### List all API routes

Retrieves the full list of VAMS API endpoint routes with their HTTP methods and categories. An add-on route is listed only when the deployment enables the add-on, or the optional add-on feature that registers the route. The same holds for the routes of the core features a deployment can turn off: the `/audit` routes only while audit log search is on (`app.auditLogging.search.enabled`), and `POST /search/nlp` only while natural-language search is on (`app.vectorSearch.enabled`).

```
GET /auth/routes/api
```

#### Response

```json
{
    "routes": [
        {
            "path": "/database/{databaseId}/assets",
            "methods": ["GET"],
            "category": "assets",
            "unauthenticated": false
        }
    ]
}
```

#### Error responses

| Status | Description           |
| ------ | --------------------- |
| `403`  | Not authorized        |
| `500`  | Internal server error |

---

### List allowed API routes

Retrieves the API routes (and the HTTP methods on each) that the requesting user is authorized to call, evaluated against the user's authorization constraints. Routes with no allowed methods are omitted. The routes of an add-on the deployment has not enabled, and of a core feature it has turned off (audit log search, natural-language search), are not evaluated, so they are neither listed nor recorded as denials.

The route is itself authorized at the API tier. The web interface calls it to decide which actions to enable on pages such as Pipelines, Workflows, and Executions, and on the pages an add-on contributes, and treats a refused call as no allowed routes. A web-interface user therefore needs `GET` on it through one of their roles, for example through a `starts_with /auth/routes` criterion as in the `database-user.json` template.

```
GET /auth/routes/api/allowed
GET /auth/routes/api/allowed?databaseId=<databaseId>
GET /auth/routes/api/allowed?databaseId=<databaseId>&assetId=<assetId>
```

#### Query parameters

| Parameter    | Required | Description                                                                                                                                                               |
| ------------ | -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `databaseId` | No       | Decide each route with a `{databaseId}` segment, and `POST /assets`, for this database. A database id (`^[-_a-zA-Z0-9]{3,63}$`), or `GLOBAL` when `assetId` is not given. |
| `assetId`    | No       | Also decide `{assetId}` segments for this asset of the database. An asset id as the asset routes accept it. Requires `databaseId`.                                        |

Without a parameter the listing is the unscoped one described below, unchanged. The web interface asks with the database or asset its page acts on (the asset page and its tabs, a database's assets list, the database compliance page, the pipeline, template, workflow and trigger pages), and once per database for the rows of the Databases, Pipelines, Workflows and quarantine lists.

:::note[Templated path segments]
Each `{param}` segment of a route is evaluated with the placeholder value `vams:any`. A `route__path` criterion whose value names a concrete value in a parameter position, for example `starts_with` `/database/projA/`, therefore never matches a templated route on this check. The same holds for a pattern in that position that cannot match `vams:any`, such as `[a-z0-9-]+`. On the check, such a criterion is false for `equals`, `contains`, `starts_with`, `ends_with` and `is_one_of`, and true for `does_not_contain` and `is_not_one_of`. Assuming no other constraint decides the route:

-   The route is left out of the listing, although calls on the matching concrete paths are allowed, when the constraint is an allow with a positive operator, or a deny with `does_not_contain` or `is_not_one_of`.
-   The route stays in the listing, although calls on those concrete paths are refused with 403, when the constraint is a deny with a positive operator, or an allow with `does_not_contain` or `is_not_one_of`.

Constraints whose values name only literal segments, such as `starts_with` `/database/` or `contains` `/workflows`, are reflected exactly.
:::

:::note[Scoped listing]
With `databaseId`, every route whose path has a `{databaseId}` segment is decided for that database, and with `assetId` also for that asset. `POST /assets`, whose request body names the database, is decided for that database too. Every other route is decided as without the parameters.

-   The route's path is checked with `{databaseId}` (and `{assetId}`) filled in; other segments stay `vams:any`. An asset id is filled in as the web interface sends it: on the comment routes and the download stream, auxiliary preview stream and zip download routes as `encodeURIComponent` encodes it, and on every other route as a browser encodes a path, which leaves `! $ & ' ( ) * + , ; = @ [ ]` as they are and encodes a space, `^`, `#` or `%`. The CLI sends the asset id in the browser's path form on every route, so on the comment, stream and zip routes an asset id with a character such as `,` reaches the API in a different form from the CLI than from the web interface.
-   The route is listed only when the authorization checks its handler runs on that database or asset also allow it, built from the ids alone: no database or asset record is read, so the answer is the same for an id that does not exist. For example, the `database-user` template allows `POST /database/{databaseId}/pipelines` at the API level but not creating pipeline objects, so the scoped listing leaves that route out.
-   When such a check depends on more than the database id (a rule on an asset's name, type or tags, or a check on a record the request does not name, such as the schema bound to a database), the route keeps its unscoped answer unless the path check for the scope refuses it.
-   `POST /assets` is listed for the scope's database only when the API allows the route and the check the create makes on the new asset (`PUT` on an asset of that database) allows it, built from the database id alone. It is never listed for `GLOBAL`, which holds no assets, or for a database id shorter than four characters, which the create refuses. A rule on any other field of the new asset, such as its name, type or tags, keeps the unscoped answer, as for the other asset routes.
-   `{workflowDatabaseId}` and `{pipelineDatabaseId}` are not filled in. They name the workflow's or pipeline's own database, which is not the page's database: an asset in one database can run a `GLOBAL` workflow. The execute route therefore keeps its unscoped answer.
-   An archived asset is decided on its archived record form (`<databaseId>#deleted`), as the API decides it: unarchiving needs a grant that covers that form, and permanent deletion one that covers both forms.
-   A check that the request body chooses is decided when the request is made. A metadata `PUT` is listed on the `UPDATE` form's check (`PUT` on the asset or database); a save with `updateType` `REPLACE_ALL`, which the web interface's bulk edit sends, also needs `POST` and `DELETE` on it and can be refused for a role that holds `PUT` alone.

The listing is advisory: every call is still authorized when it is made.
:::

#### Response

```json
{
    "routes": [
        {
            "path": "/database/{databaseId}/assets",
            "methods": ["GET"],
            "category": "assets"
        }
    ],
    "userId": "user@example.com"
}
```

A scoped request also returns the scope it was decided for, for example `"scope": {"databaseId": "projA", "assetId": "asset1"}`.

#### Error responses

| Status | Description                                                          |
| ------ | -------------------------------------------------------------------- |
| `400`  | Invalid `databaseId` or `assetId`, or `assetId` without `databaseId` |
| `403`  | Not authorized                                                       |
| `500`  | Internal server error                                                |

---

## Roles

Roles are named groups that can be assigned to users. Constraints reference roles via `groupPermissions` to grant or deny access.

### List roles

Retrieves all roles.

```
GET /roles
```

#### Response

```json
{
    "message": {
        "Items": [
            {
                "id": "a1b2c3d4-e5f6-7890-abcd-ef1234567890",
                "roleName": "admin",
                "description": "Full administrative access",
                "createdOn": "2026-03-15T10:30:00",
                "source": null,
                "sourceIdentifier": null,
                "mfaRequired": false
            }
        ]
    }
}
```

---

### Create a role

Creates a new role.

```
POST /roles
```

#### Request body

| Field              | Type    | Required | Description                                                                                                                                                   |
| ------------------ | ------- | -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `roleName`         | string  | Yes      | Unique role name: 1-256 characters of letters, digits, spaces, `-`, `.`, and `_` (`^[a-zA-Z0-9\-._\s]{1,256}$`, checked after surrounding spaces are removed) |
| `description`      | string  | Yes      | Role description                                                                                                                                              |
| `source`           | string  | No       | Role source (e.g. `INTERNAL_SYSTEM`)                                                                                                                          |
| `sourceIdentifier` | string  | No       | Identifier associated with the source                                                                                                                         |
| `mfaRequired`      | boolean | No       | When `true`, the role's constraints apply only to MFA sessions                                                                                                |

#### Request body example

```json
{
    "roleName": "viewer",
    "description": "Read-only access to assets and databases"
}
```

#### Response

```json
{
    "success": true,
    "message": "Role viewer created successfully",
    "roleName": "viewer",
    "operation": "create",
    "timestamp": "2026-03-15T10:30:00.000000"
}
```

---

### Update a role

Updates an existing role.

```
PUT /roles
```

#### Request body

Same fields as [Create a role](#create-a-role), with `roleName` the only required one. It identifies the role and cannot be changed.

Only the fields present in the body are written. A field the body omits keeps its stored value, so clearing one requires sending it explicitly — `"mfaRequired": false` to remove an MFA requirement, or `"source": null` to remove the source linkage. `description` is the exception: it is always present on a role, so `null` is rejected and omitting the field is how it is left alone.

A body naming only `roleName` is rejected with `400`, since it asks for no change.

---

### Delete a role

Deletes a role.

```
DELETE /roles/{roleId}
```

#### Path parameters

| Parameter | Type   | Required | Description         |
| --------- | ------ | -------- | ------------------- |
| `roleId`  | string | Yes      | Role name to delete |

:::warning
Deleting a role does not automatically remove user-role assignments referencing this role. Clean up user-role assignments before or after deleting the role.
:::

#### Response

```json
{
    "message": "success"
}
```

---

## User-role assignments

User-role assignments link users to roles. A user can have multiple roles, and each role's constraints combine to determine the user's effective permissions.

### List user-role assignments

Retrieves all user-role assignments, grouped by user, ordered by `createdOn` and then `userId`.

```
GET /user-roles
```

#### Query parameters

| Parameter       | Type   | Required | Default | Description                                                                 |
| --------------- | ------ | -------- | ------- | --------------------------------------------------------------------------- |
| `maxItems`      | number | No       | `30000` | Users returned in one response (1-30000).                                   |
| `pageSize`      | number | No       | `3000`  | Accepted for consistency with the other listings; it has no effect here.    |
| `startingToken` | string | No       | `null`  | The previous response's `NextToken`, unmodified, to get the users after it. |

#### Response

`NextToken` is present only when more users follow; page until it is absent. Each user appears once across the pages. A page is read from an index, so its cost follows `maxItems` and not the number of users; a page can hold fewer than `maxItems` users, or none, while `NextToken` is present when the caller may not read many of the rows that were checked, so keep following `NextToken`. Users come back in a fixed order, and a user's `createdOn` is that of the first role in its `roleName`. Right after an upgrade from a release without the index, a large table answers `503` (try again shortly) for a few requests while rows are prepared, and no page is returned with users missing. A role assignment written to the table outside VAMS (for example by a table copy during a migration) is listed within an hour. The token is opaque, works only for the user it was issued to, and expires 24 hours after it was issued.

```json
{
    "message": {
        "Items": [
            {
                "userId": "user@example.com",
                "roleName": ["admin", "viewer"],
                "createdOn": "2026-03-15T10:30:00"
            }
        ],
        "NextToken": "v1...."
    }
}
```

#### Error responses

| Status | Description                                                                                                                                                                                   |
| ------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `400`  | An invalid `maxItems`, `pageSize` or `startingToken` value, or `Invalid pagination token`: a token from before the upgrade, from another user or listing, edited, or older than 24 hours      |
| `403`  | Not authorized                                                                                                                                                                                |
| `500`  | Internal server error                                                                                                                                                                         |
| `503`  | The listing is still being prepared after an upgrade. The answer carries `Retry-After: 10`; ask again, each request prepares more of it. The web application and VamsCLI ask again themselves |

---

### Assign a role to a user

Creates a new user-role assignment.

```
POST /user-roles
```

#### Request body

| Field      | Type   | Required | Description                      |
| ---------- | ------ | -------- | -------------------------------- |
| `userId`   | string | Yes      | User identifier                  |
| `roleName` | array  | Yes      | One or more role names to assign |

#### Request body example

```json
{
    "userId": "user@example.com",
    "roleName": ["viewer"]
}
```

#### Response

```json
{
    "success": true,
    "message": "User roles created successfully",
    "userId": "user@example.com",
    "operation": "create",
    "timestamp": "2026-03-15T10:30:00.000000"
}
```

---

### Update a user-role assignment

Updates an existing user-role assignment.

```
PUT /user-roles
```

#### Request body

Same structure as [Assign a role to a user](#assign-a-role-to-a-user).

---

### Remove all roles from a user

Removes every role assignment for a user.

```
DELETE /user-roles
```

#### Request body

| Field    | Type   | Required | Description     |
| -------- | ------ | -------- | --------------- |
| `userId` | string | Yes      | User identifier |

:::warning[Removes all roles]
This endpoint deletes **all** role assignments for the given `userId`. It does not accept a `roleName`, so there is no way to remove a single role through it. To leave the user with a subset of their roles, use `PUT /user-roles` with the desired role list instead.
:::

#### Request body example

```json
{
    "userId": "user@example.com"
}
```

#### Response

```json
{
    "success": true,
    "message": "User roles deleted successfully",
    "userId": "user@example.com",
    "operation": "delete",
    "timestamp": "2026-03-15T10:30:00.000000"
}
```

---

## Cognito user management

These endpoints manage users in the Amazon Cognito user pool. They are only available when Cognito authentication is enabled in the deployment.

:::note[Cognito required]
These endpoints return `400` with the message `Cognito user management is not available` when Cognito is not enabled in the deployment configuration (`app.authProvider.useCognito.enabled`).
:::

### List Cognito users

```
GET /user/cognito
```

#### Query parameters

| Parameter       | Type   | Required | Default | Description                                                        |
| --------------- | ------ | -------- | ------- | ------------------------------------------------------------------ |
| `maxItems`      | number | No       | `60`    | Maximum number of users to return (1-60).                          |
| `pageSize`      | number | No       | `60`    | Number of users per page (1-60). Takes precedence over `maxItems`. |
| `startingToken` | string | No       | `null`  | Pagination token from a previous response's `NextToken`.           |

#### Response

`NextToken` is present only when more users remain; page until it is absent. `mfaEnabled` is `true` when the user has an MFA method set up in Cognito. It is read with one Cognito `AdminGetUser` call per listed user, so a page costs up to 60 extra lookups, and a failed lookup fails the request.

```json
{
    "users": [
        {
            "userId": "user@example.com",
            "email": "user@example.com",
            "phone": "+12345678900",
            "userStatus": "CONFIRMED",
            "enabled": true,
            "userCreateDate": "2026-03-15T10:30:00",
            "userLastModifiedDate": "2026-03-15T10:30:00",
            "mfaEnabled": false
        }
    ],
    "NextToken": "eyJ..."
}
```

---

### Create a Cognito user

```
POST /user/cognito
```

#### Request body

| Field    | Type   | Required | Description                                        |
| -------- | ------ | -------- | -------------------------------------------------- |
| `userId` | string | Yes      | Username for the new user                          |
| `email`  | string | Yes      | Email address                                      |
| `phone`  | string | No       | Phone number in E.164 format (e.g. `+12345678900`) |

A `userId` that is, or reads as, the reserved system identity (`SYSTEM_USER`, ignoring case, spacing and look-alike characters) is refused with `400`.

#### Request body example

```json
{
    "userId": "newuser@example.com",
    "email": "newuser@example.com",
    "phone": "+12345678900"
}
```

---

### Update a Cognito user

```
PUT /user/cognito/{userId}
```

#### Path parameters

| Parameter | Type   | Required | Description     |
| --------- | ------ | -------- | --------------- |
| `userId`  | string | Yes      | User identifier |

#### Request body

| Field        | Type    | Required | Description                                        |
| ------------ | ------- | -------- | -------------------------------------------------- |
| `email`      | string  | No       | Updated email address                              |
| `phone`      | string  | No       | Phone number in E.164 format (e.g. `+12345678900`) |
| `clearPhone` | boolean | No       | Set to `true` to remove the stored phone number    |

At least one of `email`, `phone`, or `clearPhone` must be provided.

The update is partial: an attribute the request does not mention keeps its stored value, so an email-only request leaves the phone number as it is. Removing the number takes `clearPhone` set to `true`, which is accepted on its own or alongside an email change. A request that sends both `phone` and `clearPhone` is rejected with `400`.

A `userId` that is, or reads as, the reserved system identity (`SYSTEM_USER`, ignoring case, spacing and look-alike characters) is refused with `400`.

---

### Delete a Cognito user

```
DELETE /user/cognito/{userId}
```

#### Path parameters

| Parameter | Type   | Required | Description               |
| --------- | ------ | -------- | ------------------------- |
| `userId`  | string | Yes      | User identifier to delete |

A `userId` that is, or reads as, the reserved system identity (`SYSTEM_USER`, ignoring case, spacing and look-alike characters) is refused with `400`, and no user is deleted.

---

### Reset a user's password

Replaces the specified Cognito user's password with a new temporary password, which Amazon Cognito emails to the user in the registration (invitation) message. The user must set a new password at the next sign-in. The account and its attributes are kept.

```
POST /user/cognito/{userId}/resetPassword
```

#### Path parameters

| Parameter | Type   | Required | Description     |
| --------- | ------ | -------- | --------------- |
| `userId`  | string | Yes      | User identifier |

A `userId` that is, or reads as, the reserved system identity (`SYSTEM_USER`, ignoring case, spacing and look-alike characters) is refused with `400` and does not reach Amazon Cognito.

#### Request body

The request body is required and must set `confirmReset` to `true`. A request that omits the body, sends an empty one, or sends the field as `false` or `null` is rejected with `400` and does not reach Amazon Cognito.

| Field          | Type    | Required | Description    |
| -------------- | ------- | -------- | -------------- |
| `confirmReset` | boolean | Yes      | Must be `true` |

#### Response

```json
{
    "success": true,
    "message": "Password reset successfully for user user@example.com. A new temporary password has been sent to their email.",
    "userId": "user@example.com",
    "operation": "resetPassword",
    "timestamp": "2026-03-15T10:30:00.000000"
}
```

---

## API keys

API keys provide programmatic access to VAMS without requiring interactive authentication. A request that presents an API key acts as the VAMS user the key is bound to and carries the roles assigned to that user.

The `/auth/api-keys` routes are the administrative variant of these endpoints. They operate across every user's keys, and `POST /auth/api-keys` binds the new key to the `userId` supplied in the request body. Of the default roles, only `admin` reaches them; `basicReadOnly` is granted the self-service [`/auth/user/api-keys`](#user-self-service-api-keys) routes instead.

:::warning[Administrative routes]
Because `POST /auth/api-keys` accepts any `userId`, including an administrator's, a role that can call it can issue a credential that acts as any user in the deployment. Access to the `/auth/api-keys` routes is therefore equivalent to full administrative access. Grant them only to administrator roles, and give other users the self-service `/auth/user/api-keys` routes for managing their own keys.
:::

A caller that authenticates with an API key cannot create an API key or change a key's expiration, in either scope and whatever its roles grant, so a leaked key cannot mint its successor or extend itself. `POST` answers `403` `API keys cannot be created with an API key. Sign in through your identity provider to create one.`, and a `PUT` whose body carries `expiresAt` (a clear with `""` on the administrative route included) answers `403` `An API key's expiration cannot be changed with an API key. Sign in through your identity provider to change it.` before the key is read, whether or not it exists. Nothing is written. Listing, reading and deleting keys, and a `PUT` that changes only `description` or `isActive`, follow the route's own authorization: reads, description changes, deactivation and reactivation stay allowed, so a key can still list and revoke itself, and a reactivated key still stops working at its stored `expiresAt`. A user signed in through the deployment's identity provider (Amazon Cognito, or the external OAuth identity provider) is unaffected: automation that rotates or extends keys signs in that way.

API-key create and update — `POST` and `PUT` in both the administrative and the self-service scope — refuse a caller that authenticates with a temporary session key (an API key whose name starts with the reserved prefix `temporary-session-`, minted on a user's behalf by a VAMS component) with `403` `API keys cannot be created or updated with a temporary session key`, so a session credential cannot mint or extend a key. The refusal runs after the route's own authorization; a caller whose own key record cannot be read is answered the generic `500 Internal Server Error`, not that refusal. Because the prefix is reserved, a create request whose `apiKeyName` starts with `temporary-session-` is refused with `400` `API key names starting with the temporary session key prefix are reserved. Please choose a different name.`

### List API keys

```
GET /auth/api-keys
```

#### Query parameters

| Parameter       | Type   | Required | Default | Description                                                                     |
| --------------- | ------ | -------- | ------- | ------------------------------------------------------------------------------- |
| `maxItems`      | number | No       | `3000`  | Maximum number of keys in one response (1-3000). Values above 3000 are clamped. |
| `pageSize`      | number | No       | `1000`  | Number of keys read per page. Clamped to `maxItems`.                            |
| `startingToken` | string | No       | `null`  | Pagination token from a previous response's `NextToken`.                        |

#### Response

`NextToken` and `truncated` are present only when more keys remain; page until they are absent. A malformed or foreign `startingToken` returns `400` with `Invalid pagination token`.

```json
{
    "Items": [
        {
            "apiKeyId": "a1b2c3d4-e5f6-7890-abcd-ef1234567890",
            "apiKeyName": "CI/CD Pipeline Key",
            "description": "Automation key for the deployment pipeline",
            "userId": "service-account@example.com",
            "createdBy": "admin@example.com",
            "createdAt": "2026-03-15T10:30:00+00:00",
            "updatedAt": "2026-03-15T10:30:00+00:00",
            "expiresAt": "2027-03-15T10:30:00Z",
            "isActive": "true"
        }
    ],
    "NextToken": "eyJ...",
    "truncated": true
}
```

:::note
The API key secret value is only returned once during creation and cannot be retrieved afterwards.
:::

:::note[A bounded page can be empty]
DynamoDB reports a continuation key whenever a read stops at its limit, so a listing whose size is an exact multiple of the page bound ends with a `NextToken` and an empty `Items` array. Treat an absent `NextToken`, not an empty page, as the end of the listing.
:::

---

### Get a specific API key

```
GET /auth/api-keys/{apiKeyId}
```

#### Path parameters

| Parameter  | Type   | Required | Description        |
| ---------- | ------ | -------- | ------------------ |
| `apiKeyId` | string | Yes      | API key identifier |

---

### Create an API key

Creates an API key bound to the `userId` in the request body. The key acts as that user and carries that user's roles, which makes this an administrative route.

```
POST /auth/api-keys
```

#### Request body

| Field         | Type   | Required | Description                                           |
| ------------- | ------ | -------- | ----------------------------------------------------- |
| `apiKeyName`  | string | Yes      | Display name for the API key                          |
| `userId`      | string | Yes      | User the key acts as; any user with a role assignment |
| `description` | string | Yes      | Description of the API key                            |
| `expiresAt`   | string | No       | Expiration date (ISO 8601)                            |

#### Request body example

```json
{
    "apiKeyName": "CI/CD Pipeline Key",
    "userId": "service-account@example.com",
    "description": "Automation key for the deployment pipeline",
    "expiresAt": "2027-03-15T10:30:00Z"
}
```

#### Response

```json
{
    "apiKeyId": "a1b2c3d4-e5f6-7890-abcd-ef1234567890",
    "apiKeyName": "CI/CD Pipeline Key",
    "description": "Automation key for the deployment pipeline",
    "userId": "service-account@example.com",
    "createdBy": "admin@example.com",
    "createdAt": "2026-03-15T10:30:00+00:00",
    "updatedAt": "2026-03-15T10:30:00+00:00",
    "expiresAt": "2027-03-15T10:30:00Z",
    "isActive": "true",
    "apiKey": "vams_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"
}
```

:::warning[Store the secret securely]
The plaintext `apiKey` value is only returned during creation. Store it securely -- it cannot be retrieved again.
:::

---

### Update an API key

```
PUT /auth/api-keys/{apiKeyId}
```

#### Path parameters

| Parameter  | Type   | Required | Description        |
| ---------- | ------ | -------- | ------------------ |
| `apiKeyId` | string | Yes      | API key identifier |

#### Request body

| Field         | Type   | Required | Description                             |
| ------------- | ------ | -------- | --------------------------------------- |
| `description` | string | No       | Updated description                     |
| `expiresAt`   | string | No       | Updated expiration date (ISO 8601)      |
| `isActive`    | string | No       | `"true"` or `"false"` to enable/disable |

At least one of `description`, `expiresAt`, or `isActive` must be provided. The API key name is immutable after creation.

---

### Delete an API key

```
DELETE /auth/api-keys/{apiKeyId}
```

#### Path parameters

| Parameter  | Type   | Required | Description        |
| ---------- | ------ | -------- | ------------------ |
| `apiKeyId` | string | Yes      | API key identifier |

#### Response

```json
{
    "message": "API key deleted successfully"
}
```

---

## User (self-service) API keys

The `/auth/user/api-keys` routes are the self-service variant of the API key endpoints. They allow users to manage their own keys without administrative access:

-   All operations are scoped to keys owned by the requesting user. Other users' keys are never listed, and direct access to them returns not-found.
-   Created keys are always tied to the authenticated caller -- there is no `userId` field.
-   An **expiration date is required** on creation and may be at most **365 days** from creation.
-   Updates cannot clear the expiration and cannot set it beyond 365 days from the key's **original creation date**. After the window elapses, the user must create a new key (rotation).
-   Creating a key and changing an expiration need a sign-in through the identity provider: a caller that authenticates with an API key is refused both with `403` (see [API keys](#api-keys)).

The administrative routes ([`/auth/api-keys`](#api-keys)) cover every user's keys, accept a `userId` on creation, and treat the expiration date as optional. They are reserved for administrator roles.

### List your API keys

```
GET /auth/user/api-keys
```

Returns the same response shape as the admin list, filtered to the requesting user's keys.

#### Query parameters

| Parameter       | Type   | Required | Default | Description                                                                     |
| --------------- | ------ | -------- | ------- | ------------------------------------------------------------------------------- |
| `maxItems`      | number | No       | `3000`  | Maximum number of keys in one response (1-3000). Values above 3000 are clamped. |
| `pageSize`      | number | No       | `1000`  | Number of keys read per page. Clamped to `maxItems`.                            |
| `startingToken` | string | No       | `null`  | Pagination token from a previous response's `NextToken`.                        |

`NextToken` and `truncated` behave exactly as they do on [`GET /auth/api-keys`](#list-api-keys), including the empty-final-page case.

---

### Get one of your API keys

```
GET /auth/user/api-keys/{apiKeyId}
```

#### Path parameters

| Parameter  | Type   | Required | Description        |
| ---------- | ------ | -------- | ------------------ |
| `apiKeyId` | string | Yes      | API key identifier |

---

### Create a self-service API key

```
POST /auth/user/api-keys
```

#### Request body

| Field         | Type   | Required | Description                                                |
| ------------- | ------ | -------- | ---------------------------------------------------------- |
| `apiKeyName`  | string | Yes      | Display name for the API key (immutable after creation)    |
| `description` | string | Yes      | Description of the API key                                 |
| `expiresAt`   | string | Yes      | Expiration date (ISO 8601), at most 365 days from creation |

#### Request body example

```json
{
    "apiKeyName": "My Automation Key",
    "description": "Personal automation scripts",
    "expiresAt": "2027-03-15T10:30:00Z"
}
```

The response matches the admin create response; the plaintext key is returned exactly once.

---

### Update one of your API keys

```
PUT /auth/user/api-keys/{apiKeyId}
```

#### Request body

| Field         | Type   | Required | Description                                                             |
| ------------- | ------ | -------- | ----------------------------------------------------------------------- |
| `description` | string | No       | Updated description                                                     |
| `expiresAt`   | string | No       | Updated expiration (within 365 days of key creation; cannot be cleared) |
| `isActive`    | string | No       | `true` or `false` to enable/disable the key                             |

---

### Delete one of your API keys

```
DELETE /auth/user/api-keys/{apiKeyId}
```

Deletes the key when it is owned by the requesting user; other users' keys return not-found.

---

## Related resources

-   [Assets API](assets.md) -- Resources protected by these authorization policies
-   [Pipelines API](pipelines.md) -- Pipeline access controlled by constraints
-   [Workflows API](workflows.md) -- Workflow access controlled by constraints
