# Permissions: Developer Reference

This page provides technical details on VAMS permission patterns, constraint templates, and JSON examples for developers, integrators, and advanced administrators who configure access control programmatically.

For an introduction to how the authorization system works, see [Permissions Model](../concepts/permissions-model.md). For web UI instructions on managing roles, constraints, and user assignments, see the [User Guide: Permissions](../user-guide/permissions.md).

---

## Common permission patterns

The following patterns cover the most common access configurations. VAMS provides pre-built permission templates for each of these patterns.

The valid fields per object type, the criteria operators, the permissions, and the permission types can be retrieved from `GET /auth/constraints/permissionObjects` or `vamscli role constraint permission-objects`. This is the same mapping the backend validates constraints against. The object types it returns include any the deployment registers in its add-on or fork constants files; the templates on this page cover the core types only, so a template for such a type is listed on the page of the add-on that registers it, or stays with the fork that registers it ([Extending VAMS in a Fork](customizing-vams.md#4-permissions) has one).

### Database administrator

Full access to a single database including asset CRUD, the database's archived assets (view, unarchive, permanent delete), pipeline and workflow management, metadata schema management, and the ability to create, update, or delete the database itself. It can create only its own database id, which is also how a deleted database is restored.

**Constraint summary (22 constraints):**

| #   | Constraint                  | Object Type            | Permissions            | Scope                                                                                                    |
| --- | --------------------------- | ---------------------- | ---------------------- | -------------------------------------------------------------------------------------------------------- |
| 1   | Self-service API keys       | `api`                  | GET, PUT, POST, DELETE | `/auth/user/api-keys` (own keys only)                                                                    |
| 2   | Web routes                  | `web`                  | GET                    | Standard pages + `/assetIngestion`, `/compliance` and `/buckets` (Bucket Management, read-only)          |
| 3   | API routes                  | `api`                  | GET, PUT, POST, DELETE | All non-admin routes (excludes `/tags`, `/tag-types` and `/buckets`)                                     |
| 4   | API routes (tags GET)       | `api`                  | GET                    | Read-only on `/tags`, `/tag-types`                                                                       |
| 5   | API routes (buckets GET)    | `api`                  | GET                    | Read-only on `/buckets` (the bucket list and each registration; no register, change, validate or delete) |
| 6   | Database entity             | `database`             | GET, PUT, POST, DELETE | The database and its archived record (create: its own id only)                                           |
| 7   | Assets                      | `asset`                | GET, PUT, POST, DELETE | The database's live and archived assets (includes permanent delete)                                      |
| 8   | Pipelines (scoped)          | `pipeline`             | GET, PUT, POST, DELETE | Scoped to specific database (full management)                                                            |
| 9   | Pipelines (GLOBAL)          | `pipeline`             | GET                    | `databaseId equals GLOBAL` (view + execute)                                                              |
| 10  | Workflows (scoped)          | `workflow`             | GET, PUT, POST, DELETE | Scoped to specific database (full management)                                                            |
| 11  | Workflows (GLOBAL)          | `workflow`             | GET                    | `databaseId equals GLOBAL` (view + execute)                                                              |
| 12  | Metadata schemas (scoped)   | `metadataSchema`       | GET, PUT, POST, DELETE | Scoped to specific database (full management)                                                            |
| 13  | Metadata schemas (GLOBAL)   | `metadataSchema`       | GET                    | `databaseId equals GLOBAL` (view only)                                                                   |
| 14  | Tags                        | `tag`                  | GET                    | Global (read-only)                                                                                       |
| 15  | Tag types                   | `tagType`              | GET                    | Global (read-only)                                                                                       |
| 16  | Zip downloads (list)        | `api`                  | GET                    | `/download/zip`: the caller's own zip downloads across assets                                            |
| 17  | Compliance schemas (scoped) | `complianceSchema`     | GET, PUT, POST, DELETE | The database's compliance schemas                                                                        |
| 18  | Compliance schemas (GLOBAL) | `complianceSchema`     | GET                    | `databaseId equals GLOBAL` (bindable, not editable)                                                      |
| 19  | Compliance evaluations      | `complianceEvaluation` | GET, POST, DELETE      | Evaluation, quarantine and exceptions for the database and its archived assets                           |
| 20  | Compliance cascades         | `complianceCascade`    | GET, POST              | Read, approve and reject the database's cascades                                                         |
| 21  | Compliance bindings         | `complianceBinding`    | GET, PUT, DELETE       | Bind and unbind schemas in the database                                                                  |
| 22  | Bucket registrations        | `bucket`               | GET                    | Every registration (`bucketId contains .*`); read only                                                   |

**Key design decisions:**

-   **Archived records named explicitly** -- An archived asset or deleted database's record is stored under `<databaseId>#deleted` and must pass on that id and on its database id (see [Permissions Model: Archived records](../concepts/permissions-model.md#archived-records)). The `database` and `asset` constraints therefore use `criteriaOr` with `databaseId equals {DATABASE_ID}` and `databaseId equals {DATABASE_ID}#deleted`, which grants the database's archived assets (view, unarchive, permanent delete) and its archived database record (view). Its compliance constraints (`complianceEvaluation`, `complianceCascade` and `complianceBinding`) name both ids the same way, so the role also reads and acts on the compliance records of the database's archived assets (see [Compliance: Archived assets](../concepts/compliance.md#archived-assets)).
-   **Database creation limited to its own id** -- The database entity constraint grants POST, and `POST /database` is checked at Tier 2 against the `databaseId` in the request body, so the role can create only `{DATABASE_ID}`. Creating that id again is how a deleted database is restored.
-   **Scoped + GLOBAL pattern** -- Two separate constraints per entity type: one scoped with full CRUD for management, one GLOBAL with GET for viewing and executing shared resources. On a `pipeline` or `workflow` object, POST authorizes **creating** the entity, not executing it; the right to execute comes from Tier 1 on the execute route, and Tier 2 confirms it with `GET` on the workflow and on each pipeline the workflow references. Adding POST to a GLOBAL constraint therefore grants global pipeline and workflow creation without adding any execution capability.
-   **Metadata schema GLOBAL = GET only** -- Global schema access is read-only to prevent accidentally creating schemas in the GLOBAL scope.
-   **Tags read-only** -- Since tags and tag types are shared across all databases, the recommended approach is to limit database-scoped roles to GET-only access.
-   **Bucket Management read-only** -- The `/buckets` web route opens the Bucket Management page, and the `/buckets` API routes are granted for `GET` only, matching the `bucket` constraint (`GET` on every registration). Registering, changing, validating or deleting a bucket needs `bucket` writes the template does not grant, so the API route listing refuses those routes too and the page greys **Register bucket** instead of offering a wizard the API would refuse. A role built from this template before 2.8.0 holds every method on `/buckets` in its `<role>-api-routes` constraint and no `/buckets` web route. To give it the page, add a `route__path` `starts_with` `/buckets` criterion to its `<role>-web-routes` constraint; to have the page grey **Register bucket** for it too, replace the `/buckets` criterion of its `<role>-api-routes` constraint with the current template's `<role>-api-routes-buckets-get` constraint. Importing the template again creates the current constraints and leaves the role's existing ones as they are, so the role keeps every method on `/buckets` until that criterion is removed.

**Example constraint: Database entity (the database and its archived record)**

```json
{
    "name": "my-project-admin-database",
    "description": "Allow read, create, update, and delete of my-project-db and read of its archived record",
    "objectType": "database",
    "criteriaOr": [
        { "field": "databaseId", "id": "db1", "operator": "equals", "value": "my-project-db" },
        {
            "field": "databaseId",
            "id": "db2",
            "operator": "equals",
            "value": "my-project-db#deleted"
        }
    ],
    "groupPermissions": [
        {
            "groupId": "my-project-admin",
            "id": "db-get",
            "permission": "GET",
            "permissionType": "allow"
        },
        {
            "groupId": "my-project-admin",
            "id": "db-post",
            "permission": "POST",
            "permissionType": "allow"
        },
        {
            "groupId": "my-project-admin",
            "id": "db-put",
            "permission": "PUT",
            "permissionType": "allow"
        },
        {
            "groupId": "my-project-admin",
            "id": "db-delete",
            "permission": "DELETE",
            "permissionType": "allow"
        }
    ]
}
```

To keep a role from creating its database, leave POST out of this constraint, or, when the role needs POST for database metadata as the Database User does, leave `POST /database` out of its API route constraints. To keep a role away from archived records, name only `my-project-db`.

**Example constraint: GLOBAL pipeline view + execute**

Uses the `GLOBAL` keyword (not a wildcard) to match only shared global pipelines. `GET` is the only permission needed — executing a workflow that references a GLOBAL pipeline authorizes that pipeline with `GET`:

```json
{
    "name": "my-project-admin-pipelines-global",
    "description": "Allow viewing and executing GLOBAL pipelines",
    "objectType": "pipeline",
    "criteriaAnd": [
        { "field": "databaseId", "id": "pipe-global1", "operator": "equals", "value": "GLOBAL" }
    ],
    "groupPermissions": [
        {
            "groupId": "my-project-admin",
            "id": "pipe-global-get",
            "permission": "GET",
            "permissionType": "allow"
        }
    ]
}
```

:::warning[POST on a pipeline or workflow object means create]
GLOBAL pipelines and workflows are shared by every database, so managing them is reserved for the global administrator role. Granting POST on a GLOBAL `pipeline` or `workflow` constraint lets the role create global pipelines and workflows; it does not add any execution capability.
:::

### Database user

Standard working access within a specific database. Can view all data, create and update assets, upload files, archive (soft delete) assets, add, edit, and remove the database's metadata, and execute workflows. Cannot view, unarchive, or permanently delete archived assets, permanently delete assets, create or delete pipelines/workflows/metadata schemas, create the database, edit its details or delete it, or use asset ingestion.

**Constraint summary (21 constraints):**

| #   | Constraint                   | Object Type      | Permissions            | Scope                                                                                                                                                                                         |
| --- | ---------------------------- | ---------------- | ---------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 1   | Self-service API keys        | `api`            | GET, PUT, POST, DELETE | `/auth/user/api-keys` (own keys only)                                                                                                                                                         |
| 2   | Web routes                   | `web`            | GET                    | Standard pages (excludes `/assetIngestion`)                                                                                                                                                   |
| 3   | API routes (GET)             | `api`            | GET                    | Broad read access                                                                                                                                                                             |
| 4   | API routes (POST)            | `api`            | POST                   | Asset operations + database metadata + workflow execution; `/database/` with a trailing slash leaves out `POST /database` (excludes `/ingest-asset`, `/metadataschema`, `/tags`)              |
| 5   | API routes (PUT)             | `api`            | PUT                    | Asset and database metadata updates under `/database/{DATABASE_ID}/`, which leaves out `PUT /database/{DATABASE_ID}` (excludes `/pipelines`, `/workflows`, `/metadataschema`, `/tags`)        |
| 6   | API routes (DELETE)          | `api`            | DELETE                 | `/database/{DATABASE_ID}/metadata` + `/workflows/executions` (abort) + standard non-asset deletes                                                                                             |
| 6b  | API routes (DELETE archive)  | `api`            | DELETE                 | Paths under `/database/` containing `/assets/` and ending in `/archiveAsset` or `/archiveFile` (archive an asset or a file)                                                                   |
| 7   | API routes (executions deny) | `api`            | GET, DELETE (deny)     | Paths ending in `/logs` and `/permanent` (admin-only execution routes)                                                                                                                        |
| 8   | API routes (unarchive deny)  | `api`            | PUT (deny)             | Paths under `/database/{DATABASE_ID}/` ending in `/unarchiveAsset` (admin-only)                                                                                                               |
| 9   | Database entity              | `database`       | GET, PUT, POST, DELETE | Scoped to specific database; PUT, POST and DELETE reach only the database metadata routes (Tier 1 leaves out create, edit details and delete)                                                 |
| 10  | Assets                       | `asset`          | GET, PUT, POST, DELETE | Live assets in the database (DELETE needed for archive; permanent delete blocked at Tier 1)                                                                                                   |
| 11  | Pipelines (scoped)           | `pipeline`       | GET                    | Scoped to specific database (view + execute)                                                                                                                                                  |
| 12  | Pipelines (GLOBAL)           | `pipeline`       | GET                    | `databaseId equals GLOBAL` (view + execute)                                                                                                                                                   |
| 13  | Workflows (scoped)           | `workflow`       | GET                    | Scoped to specific database (view + execute)                                                                                                                                                  |
| 14  | Workflows (GLOBAL)           | `workflow`       | GET                    | `databaseId equals GLOBAL` (view + execute)                                                                                                                                                   |
| 15  | Metadata schemas (scoped)    | `metadataSchema` | GET                    | Scoped to specific database (view only)                                                                                                                                                       |
| 16  | Metadata schemas (GLOBAL)    | `metadataSchema` | GET                    | `databaseId equals GLOBAL` (view only)                                                                                                                                                        |
| 17  | Tags                         | `tag`            | GET                    | Global (read-only)                                                                                                                                                                            |
| 18  | Tag types                    | `tagType`        | GET                    | Global (read-only)                                                                                                                                                                            |
| 19  | Zip downloads                | `api`            | GET, POST, DELETE      | Paths under `/database/` containing `/download/zip`: create, list, get, URL, cancel and delete the caller's own zip downloads, and every user's jobs for an asset (`/download/zip-all-users`) |
| 20  | Zip downloads (list)         | `api`            | GET                    | `/download/zip`: the caller's own zip downloads across assets                                                                                                                                 |

**Key design decisions:**

-   **Archive vs. permanent delete (two-tier enforcement)** -- The asset entity constraint grants DELETE at Tier 2 because both archive and permanent delete require DELETE on the asset entity. The differentiation happens at Tier 1 API routes: the `delete-archive` API constraint matches only the two archive routes, by their own last segment (`ends_with` `/archiveAsset` or `/archiveFile`, with `starts_with` `/database/` and `contains` `/assets/`), so the permanent delete paths are refused.
-   **No archived records** -- The `database` and `asset` constraints name only `{DATABASE_ID}`, so the role does not reach the database's archived assets or its archived database record (see [Permissions Model: Archived records](../concepts/permissions-model.md#archived-records)). Its compliance constraints name only `{DATABASE_ID}` as well, so the compliance records of archived assets are withheld from it in the same way. The `unarchive deny` constraint also withholds `PUT .../unarchiveAsset` at Tier 1. It names the database because a deny applies across all of a user's roles: an unscoped deny would also block unarchiving in a database where the same user holds an admin role. Archiving and unarchiving files (`archiveFile`, `unarchiveFile`) and asset versions (`assetversions/{id}/archive`, `.../unarchive`) stay available.
-   **Everyday execution vs. administrative execution routes** -- The Database User can execute workflows, list executions, view execution details, page an execution's detail metadata and files (`/workflows/executions/{executionId}/details/metadata`, `.../details/files`), read its full results (`.../details/results`), abort executions, and re-run executions. Two execution routes are withheld and reserved for administrators: the detailed execution **logs** route (`/workflows/executions/{executionId}/logs`, which exposes full CloudWatch logs) and the execution **permanent delete** route (`/workflows/executions/{executionId}/permanent`). The template grants the broad `/workflows` prefix on POST (execute + re-run) and on DELETE `/workflows/executions` (abort), then layers an explicit `deny` API constraint on paths ending in `/logs` (GET) and `/permanent` (DELETE) — a `deny` overrides the broad `allow`, so those two routes remain admin-only.
-   **API route method separation** -- Unlike the admin (which uses a single API constraint with all methods), the user has four separate `allow` API constraints, one per HTTP method, each allowing a different route subset, plus the two `deny` constraints above.
-   **Execute is a Tier-2 `GET`** -- The pipeline and workflow entity constraints grant `GET` only. Executing a workflow authorizes the workflow object with `GET` and each pipeline the workflow references with `GET`; the right to execute is granted at Tier 1 by POST on `/workflows`. Granting POST on a `pipeline` or `workflow` object would instead let the role create pipelines and workflows, which the Tier 1 route constraint already permits — so the entity constraint is what withholds creation.
-   **Database metadata without database management** -- Creating, updating, deleting, and replacing database metadata authorize POST, PUT, and DELETE on the `database` object, so the database entity constraint grants all four actions. The API route constraints keep those actions on the metadata routes: POST matches `/database/` (not `POST /database`, which creates a database), PUT matches `/database/{DATABASE_ID}/` (not `PUT /database/{DATABASE_ID}`, which edits its details), and DELETE matches `/database/{DATABASE_ID}/metadata` exactly (not `DELETE /database/{DATABASE_ID}`, which deletes it).

**Example constraint: API routes DELETE (archive only)**

This constraint allows archive operations and nothing else under an asset, so it prevents permanent asset deletion:

```json
{
    "name": "my-project-user-api-routes-delete-archive",
    "description": "Allow DELETE for archive operations only",
    "objectType": "api",
    "criteriaAnd": [
        {
            "field": "route__path",
            "id": "api-arc1",
            "operator": "starts_with",
            "value": "/database/"
        },
        {
            "field": "route__path",
            "id": "api-arc2",
            "operator": "contains",
            "value": "/assets/"
        }
    ],
    "criteriaOr": [
        {
            "field": "route__path",
            "id": "api-arc3",
            "operator": "ends_with",
            "value": "/archiveAsset"
        },
        {
            "field": "route__path",
            "id": "api-arc4",
            "operator": "ends_with",
            "value": "/archiveFile"
        }
    ],
    "groupPermissions": [
        {
            "groupId": "my-project-user",
            "id": "api-delete-archive",
            "permission": "DELETE",
            "permissionType": "allow"
        }
    ]
}
```

The other DELETE routes of the role sit in their own constraint, each matched by its prefix:

```json
{
    "name": "my-project-user-api-routes-delete",
    "description": "Allow DELETE for subscriptions, asset links and comments",
    "objectType": "api",
    "criteriaOr": [
        {
            "field": "route__path",
            "id": "api-del3",
            "operator": "starts_with",
            "value": "/unsubscribe"
        },
        {
            "field": "route__path",
            "id": "api-del4",
            "operator": "starts_with",
            "value": "/subscriptions"
        },
        {
            "field": "route__path",
            "id": "api-del5",
            "operator": "starts_with",
            "value": "/asset-links"
        },
        {
            "field": "route__path",
            "id": "api-del6",
            "operator": "starts_with",
            "value": "/comments"
        }
    ],
    "groupPermissions": [
        {
            "groupId": "my-project-user",
            "id": "api-delete",
            "permission": "DELETE",
            "permissionType": "allow"
        }
    ]
}
```

`ends_with` `/archiveAsset` matches `/database/{id}/assets/{id}/archiveAsset` and does **not** match `/database/{id}/assets/{id}/deleteAsset`: the last segment of an archive route is always the route's own name. This is the Tier 1 enforcement that distinguishes archive from permanent delete.

**Example constraint: Asset entity (DELETE for archive, protected by Tier 1)**

```json
{
    "name": "my-project-user-assets",
    "description": "Allow create, update, and archive access to assets in my-project-db",
    "objectType": "asset",
    "criteriaAnd": [
        { "field": "databaseId", "id": "asset-db1", "operator": "equals", "value": "my-project-db" }
    ],
    "groupPermissions": [
        {
            "groupId": "my-project-user",
            "id": "asset-get",
            "permission": "GET",
            "permissionType": "allow"
        },
        {
            "groupId": "my-project-user",
            "id": "asset-put",
            "permission": "PUT",
            "permissionType": "allow"
        },
        {
            "groupId": "my-project-user",
            "id": "asset-post",
            "permission": "POST",
            "permissionType": "allow"
        },
        {
            "groupId": "my-project-user",
            "id": "asset-delete",
            "permission": "DELETE",
            "permissionType": "allow"
        }
    ]
}
```

:::note
DELETE is granted at Tier 2 because archive operations require it. Permanent delete is blocked at Tier 1 (see the API routes DELETE constraint above).
:::

### Database Admin vs. Database User comparison

| Capability                                             | Admin                        | User                         |
| ------------------------------------------------------ | ---------------------------- | ---------------------------- |
| View database, assets, pipelines, workflows, schemas   | Yes                          | Yes                          |
| Create and update assets                               | Yes                          | Yes                          |
| Upload files                                           | Yes                          | Yes                          |
| Archive (soft delete) assets                           | Yes                          | Yes                          |
| **Permanent delete** assets                            | **Yes**                      | **No** (Tier 1 blocks)       |
| View, unarchive, or permanently delete archived assets | **Yes**                      | **No**                       |
| View the database's archived record                    | **Yes**                      | **No**                       |
| Add, edit, and remove the database's metadata          | Yes                          | Yes                          |
| Edit the database's details or delete the database     | **Yes**                      | **No** (Tier 1 blocks)       |
| Create a database                                      | **Its own database id only** | **No** (Tier 1 blocks)       |
| Create or delete pipelines (scoped)                    | **Yes**                      | **No**                       |
| Create or delete workflows (scoped)                    | **Yes**                      | **No**                       |
| Create or delete metadata schemas (scoped)             | **Yes**                      | **No**                       |
| View and execute GLOBAL pipelines and workflows        | Yes                          | Yes                          |
| View GLOBAL metadata schemas                           | Yes                          | Yes                          |
| Asset ingestion                                        | **Yes**                      | **No**                       |
| Tag management (create, modify, delete)                | No (manage via broader role) | No (manage via broader role) |
| Tag viewing                                            | Yes                          | Yes                          |
| Bucket Management page (read-only)                     | **Yes**                      | **No**                       |

### Database read-only

View-only access scoped to a single database. Can browse assets, view files, and read metadata but cannot modify anything, except that its users can unsubscribe themselves from asset notifications and mark assets as favorite for themselves.

**Key constraints (20 constraints):**

-   `web` -- Allow GET on viewing pages only (no `/upload`, no `/metadataschema`)
-   `api` -- Allow GET on all read routes; allow POST only on `/auth/routes`, `/auth/loginProfile`, `/search`, `/check-subscription`; allow GET only on `/auth/user/api-keys` (the user can view their own API keys but cannot create, extend, or delete them)
-   `api` (download) -- Allow POST where `route__path` equals the pattern `/database/[^/]+/assets/[^/]+/download`: the file download request the file viewers and the download action make, a read whose body names the file and version. The pattern matches that one route, whatever its path parameters are, so no write route under `/database` matches the grant; a suffix match such as `ends_with /download` would also reach `revertAssetVersion` and `revertFileVersion` with a version ID of `download`
-   `api` (export) -- Allow POST where `route__path` equals the pattern `/database/[^/]+/assets/[^/]+/export`: the asset export request (`vamscli assets export`), a read whose body carries the export options. It lists the asset tree, its metadata and its files, and signs download links under the controls the file download applies (a distributable asset, a file type outside the executable blocklist, an audit record per link). The pattern keeps it off every write route, as for the download
-   `api` (zip downloads) -- Allow GET, POST and DELETE on paths that start with `/database/` and contain `/download/zip`, and GET on `/download/zip`: Download as Zip jobs, which are a download. Each user creates, gets, cancels and deletes only their own jobs; the criterion also reaches `/download/zip-all-users`, every user's jobs for an asset, and the URL route signs another user's archive only when the role also reaches the file download route. Every zip download call also requires asset GET permission
-   `api` (unsubscribe) -- Allow DELETE where `route__path` equals `/unsubscribe`, so users unsubscribe themselves from notifications on assets they can read. The role holds no `POST /subscriptions`, so its users cannot subscribe
-   `api` (favorites) -- Allow GET where `route__path` equals `/favorites` (the caller's own favorite assets), and PUT and DELETE where it equals `/database/[^/]+/assets/[^/]+/favorite` (marking and unmarking, a personal preference that needs read access to the asset only). The metrics routes are reached through the `GET /database` constraint.
-   `api` (deny) -- Deny GET on paths ending in `/logs`, withholding the detailed execution-logs route that the broad `/workflows` GET allow would otherwise reach
-   `database` -- Allow GET where `databaseId equals {DATABASE_ID}`
-   `asset` -- Allow GET where `databaseId equals {DATABASE_ID}`
-   `pipeline`, `workflow`, `metadataSchema` -- Allow GET where `databaseId equals {DATABASE_ID}`
-   `tag`, `tagType` -- Allow GET globally
-   `api` -- Allow POST where `route__path ends_with /execute` and `route__path starts_with /workflows/GLOBAL/` (the workflow execute route only)
-   `workflow`, `pipeline` -- Allow GET where `databaseId equals GLOBAL`, so the role may run `GLOBAL` workflows and save pipeline rules in `GLOBAL` schemas. A `GLOBAL` schema may name only `GLOBAL` workflows; a `GLOBAL` workflow that uses a database's pipeline needs `GET` on that pipeline from another role

Key differences from the admin and user roles: web routes are a narrower set of pages, and the UI respects the lack of write permissions. API routes only allow `GET` method, plus `POST` on non-mutating operations and `DELETE` on `/unsubscribe`. Data constraints have only `GET` permission on all object types. They name only `{DATABASE_ID}`, so archived assets and the archived database record are not matched.

:::note[A role keeps the grants it was imported with]
Importing a template creates constraints; it does not modify the constraints of an existing role, and each import creates new constraint identifiers, so re-importing the template adds a second constraint alongside the first. A read-only role whose `<role>-user-api-keys` constraint allows `POST`, `PUT` or `DELETE` on `/auth/user/api-keys` lets its users create, extend and delete their own API keys; to make it view-only, edit that constraint to `GET` only (`vamscli role constraint update`) or delete it (`vamscli role constraint delete`). A role without the `<role>-api-routes-download` constraint cannot request a file download, so most file viewers report that the file failed to download; add that one constraint to the role. Likewise, a role without the `<role>-api-routes-export` constraint receives `403` from `vamscli assets export`, and a role without the `<role>-api-routes-unsubscribe` constraint cannot unsubscribe its users from asset notifications. A role without `<role>-api-routes-favorites` cannot list its favorites, and one without `<role>-api-routes-favorite` cannot mark or unmark one (the favorite routes ship with the usage metrics and favorites feature); add each constraint the same way. The API takes the permission as `groupId`, `permission` and `permissionType`, not the template's `action` and `type`, so pass the constraint in the API's format, with `<role>` replaced by the role name:

```bash
vamscli role constraint create -c <role>-api-routes-download --json-input '{"name":"<role>-api-routes-download","description":"Allow requesting a file download","objectType":"api","criteriaAnd":[{"field":"route__path","operator":"equals","value":"/database/[^/]+/assets/[^/]+/download"}],"criteriaOr":[],"groupPermissions":[{"groupId":"<role>","permission":"POST","permissionType":"allow"}]}'
vamscli role constraint create -c <role>-api-routes-export --json-input '{"name":"<role>-api-routes-export","description":"Allow requesting an asset export","objectType":"api","criteriaAnd":[{"field":"route__path","operator":"equals","value":"/database/[^/]+/assets/[^/]+/export"}],"criteriaOr":[],"groupPermissions":[{"groupId":"<role>","permission":"POST","permissionType":"allow"}]}'
vamscli role constraint create -c <role>-api-routes-unsubscribe --json-input '{"name":"<role>-api-routes-unsubscribe","description":"Allow users to unsubscribe themselves from asset notifications","objectType":"api","criteriaAnd":[{"field":"route__path","operator":"equals","value":"/unsubscribe"}],"criteriaOr":[],"groupPermissions":[{"groupId":"<role>","permission":"DELETE","permissionType":"allow"}]}'
vamscli role constraint create -c <role>-api-routes-favorites --json-input '{"name":"<role>-api-routes-favorites","description":"Allow listing the own favorite assets of the user","objectType":"api","criteriaAnd":[{"field":"route__path","operator":"equals","value":"/favorites"}],"criteriaOr":[],"groupPermissions":[{"groupId":"<role>","permission":"GET","permissionType":"allow"}]}'
vamscli role constraint create -c <role>-api-routes-favorite --json-input '{"name":"<role>-api-routes-favorite","description":"Allow marking an asset as favorite and removing the mark","objectType":"api","criteriaAnd":[{"field":"route__path","operator":"equals","value":"/database/[^/]+/assets/[^/]+/favorite"}],"criteriaOr":[],"groupPermissions":[{"groupId":"<role>","permission":"PUT","permissionType":"allow"},{"groupId":"<role>","permission":"DELETE","permissionType":"allow"}]}'
```

Each grant takes effect within about a minute, when the role's cached policy expires. The same applies to the Global read-only template below.
:::

### Global read-only

View-only access across all databases, plus unsubscribing yourself from asset notifications and marking assets as favorite for yourself (20 constraints). Same as database read-only, except the entity constraints match every database with `databaseId contains .*` instead of scoping to one `databaseId`. That criterion matches both forms of an archived record's id, so this role also views archived assets and archived database records.

### Database tag admin

Tag and tag type management scoped to a single database, combined with unconstrained read access so the role sees every tag and tag type in the deployment.

**Key constraints (7 constraints):**

-   `web` -- Allow GET on paths starting with `/auth/tags`, the web route for the Tags Management page
-   `api` -- Allow GET, PUT, POST, and DELETE on paths starting with `/secure-config`, `/auth/routes`, `/auth/loginProfile`, `/tags`, or `/tag-types` (one `criteriaOr` constraint)
-   `tag` -- Allow GET where `tagName contains .*`
-   `tagType` -- Allow GET where `tagTypeName contains .*`
-   `tag` -- Allow GET, PUT, POST, DELETE where `databaseId equals {DATABASE_ID}`
-   `tagType` -- Allow GET, PUT, POST, DELETE where `databaseId equals {DATABASE_ID}`

The split between the two constraint pairs is what makes the pattern work. Read is granted with a wildcard on the name field so it matches every tag and tag type, including global ones. Write is granted only on entities whose `databaseId` equals the scoped database, so global tags and tag types (those with no database scope, or `databaseId` equal to `GLOBAL`) stay read-only for the role. To let a role manage global tags as well, add an unconstrained `tag`/`tagType` write constraint.

### Compliance administrator

Compliance management for one database: the database's schemas, read access to `GLOBAL` schemas (bindable, not editable), schema binding on the database and its assets, evaluation and sweeps, quarantine release and exceptions, and approval of the database's cascades.

**Key constraints (17 constraints):**

-   `web` -- Allow GET on paths starting with `/compliance`, on the path that `equals` `/databases` (the Databases page), and, in a second constraint, on paths that start with `/databases/` and end with `/compliance` (the database compliance overview). No other page under `/databases/` (asset, upload, pipeline and workflow pages) is granted
-   `api` -- Allow GET, PUT, POST, and DELETE on paths starting with `/compliance`, `/secure-config`, `/auth/routes`, or `/auth/loginProfile` (one `criteriaOr` constraint)
-   `api` -- Allow GET on the path that `equals` `/database`: the database list, from which the Databases page links to the database's compliance overview. The exact match leaves every route below it (`/database/{databaseId}/...`) and `/buckets` ungranted
-   `complianceSchema` -- Allow GET, PUT, POST, DELETE where `databaseId equals {DATABASE_ID}`
-   `complianceSchema` -- Allow GET where `databaseId equals GLOBAL`
-   `complianceEvaluation` -- Allow GET, POST, DELETE where `databaseId equals {DATABASE_ID}`
-   `complianceCascade` -- Allow GET, POST where `databaseId equals {DATABASE_ID}`
-   `complianceBinding` -- Allow GET, PUT, DELETE where `databaseId equals {DATABASE_ID}`
-   `asset` -- Allow GET where `databaseId equals {DATABASE_ID}`
-   `database` -- Allow GET where `databaseId equals {DATABASE_ID}`
-   `api` -- Allow POST where `route__path ends_with /execute` and `route__path starts_with /workflows/{DATABASE_ID}/` or `/workflows/GLOBAL/`: the workflow execute route only (no workflow create, update, archive or re-run route)
-   `workflow`, `pipeline` -- Allow GET where `databaseId equals {DATABASE_ID}`, and where `databaseId equals GLOBAL`, so the role may run those workflows and save pipeline rules that name them; no workflow or pipeline write

Binding a schema is authorized on the database's `complianceBinding` object (`PUT` binds and `DELETE` unbinds, on the database and on each of its assets), on a `GET` of the schema in its scope, and on a `GET` of the database or asset the binding targets. The Database Admin template carries the same compliance constraints for its database. The bind itself changes compliance records only, so the `asset` and `database` constraints are read-only and the role adds no direct write on the database or its assets to any other role a user holds. With automatic evaluation on (the default), a database bind queues an evaluation of each asset it reaches, and a change to an asset's binding queues one of that asset. An evaluation of a schema with pipeline rules runs their workflows as the system user, and a workflow that writes its outputs into its input asset (the built-in 3D conversion workflow that `3d-model-quality` names does) writes them into each evaluated asset; see [Compliance: Authorization model](../concepts/compliance.md#authorization-model). The database list returns only the databases the caller may `GET`, which for this role is `{DATABASE_ID}`. A user who holds only this role binds, changes and removes the database's schema on the database compliance overview, with the API or with `vamscli compliance bind`; the Databases page shows the role **Create** disabled and no **Edit** or **Delete Selected** action, and links the database name to the compliance overview, because the role cannot search the database's assets. For the same reason the Databases page shows the role no **Metadata** link, and the compliance pages show the database name in the breadcrumb and each asset name as plain text rather than as links to pages the role cannot open. The role reads an asset's evaluation history and revokes an exception from the asset's row on the database compliance overview (**History**, **Revoke exception**), since it cannot open the asset's Compliance tab.

### Compliance read-only

Read-only compliance access: the database's and `GLOBAL` schemas, and the evaluation history, compliance state, quarantine list, cascades and audit trail of one database. The Database User template carries the same compliance constraints for its database.

**Key constraints (12 constraints):**

-   `web` -- As for the Compliance Admin: `/compliance`, the `/databases` page and the database compliance overview
-   `api` -- Allow GET on paths starting with `/compliance`, `/secure-config`, `/auth/routes`, or `/auth/loginProfile`
-   `api` -- Allow POST on paths starting with `/auth/routes` or `/auth/loginProfile` (non-mutating)
-   `api` -- Allow GET on the path that `equals` `/database`: the database list, from which the Databases page links to the database's compliance overview. As for the Compliance Admin, the exact match leaves every route below it and `/buckets` ungranted
-   `complianceSchema` -- Allow GET where `databaseId equals {DATABASE_ID}`
-   `complianceSchema` -- Allow GET where `databaseId equals GLOBAL`
-   `complianceEvaluation` -- Allow GET where `databaseId equals {DATABASE_ID}`
-   `complianceCascade` -- Allow GET where `databaseId equals {DATABASE_ID}`
-   `asset` -- Allow GET where `databaseId equals {DATABASE_ID}`
-   `database` -- Allow GET where `databaseId equals {DATABASE_ID}`

The role reads each asset's evaluation history from **History** on the database compliance overview. Neither compliance template grants the `/assets` or `/search` API routes or any route below `/database/`; both grant only the database list (`GET /database`). To browse the database's assets and files, a user also needs a role that grants those routes, such as Database Read-Only.

### Compliance global administrator

Management of `GLOBAL` compliance schemas and read access to every database's compliance, for a central compliance team (`compliance-global-admin.json`, `ROLE_NAME` only).

**Key constraints (15 constraints):**

-   `web` -- As for the Compliance Admin: `/compliance`, the `/databases` page and the database compliance overview
-   `api` -- Allow GET on paths starting with `/compliance`, `/secure-config`, `/auth/routes`, or `/auth/loginProfile`, and POST on `/auth/routes` and `/auth/loginProfile`
-   `api` -- Allow POST, PUT, DELETE on paths starting with `/compliance/schemas`
-   `api` -- Allow GET on the path that `equals` `/database`
-   `complianceSchema` -- Allow GET, PUT, POST, DELETE where `databaseId equals GLOBAL`, and GET where `databaseId contains .*`
-   `complianceEvaluation`, `complianceCascade`, `database` -- Allow GET where `databaseId contains .*`
-   `api` -- Allow POST where `route__path ends_with /execute` and `route__path starts_with /workflows/GLOBAL/`: the execute route of `GLOBAL` workflows only
-   `workflow`, `pipeline` -- Allow GET where `databaseId equals GLOBAL`, so the role may run `GLOBAL` workflows and save pipeline rules in `GLOBAL` schemas that name them; no workflow or pipeline write

The role binds no schema, evaluates nothing, releases nothing and approves no cascade: outside `/compliance/schemas` its `api` constraints grant `GET` only, so the binding, evaluation, sweep, quarantine and cascade routes refuse it at Tier 1.

### Multi-database access

To give a user access to multiple databases, use `criteriaOr` instead of `criteriaAnd` for the `databaseId` field:

```json
{
    "name": "multi-db-editor-assets",
    "description": "Access to assets across finance and operations databases",
    "objectType": "asset",
    "criteriaOr": [
        { "field": "databaseId", "id": "db1", "operator": "equals", "value": "finance-db" },
        { "field": "databaseId", "id": "db2", "operator": "equals", "value": "operations-db" }
    ],
    "groupPermissions": [
        {
            "groupId": "multi-db-editor",
            "id": "asset-get",
            "permission": "GET",
            "permissionType": "allow"
        },
        {
            "groupId": "multi-db-editor",
            "id": "asset-put",
            "permission": "PUT",
            "permissionType": "allow"
        },
        {
            "groupId": "multi-db-editor",
            "id": "asset-post",
            "permission": "POST",
            "permissionType": "allow"
        }
    ]
}
```

Alternatively, use the `starts_with` operator with a naming convention:

```json
{
    "criteriaAnd": [
        { "field": "databaseId", "id": "db1", "operator": "starts_with", "value": "team-alpha-" }
    ]
}
```

This matches any database whose ID starts with `team-alpha-` (for example, `team-alpha-prod`, `team-alpha-staging`).

:::warning
Do not use `criteriaAnd` with multiple `databaseId equals` conditions. A single entity can only have one `databaseId` value, so multiple equals conditions in `criteriaAnd` will never match simultaneously. Use `criteriaOr` instead.
:::

Give the role a `database` constraint with `GET` on the same databases as well. Listing a database's assets, metadata schemas, pipelines or workflows needs `GET` on that database, and without it those listings answer `403` (see [Listings scoped to one database](../concepts/permissions-model.md#listings-scoped-to-one-database)):

```json
{
    "name": "multi-db-editor-databases",
    "description": "Read the finance and operations databases",
    "objectType": "database",
    "criteriaOr": [
        { "field": "databaseId", "id": "db1", "operator": "equals", "value": "finance-db" },
        { "field": "databaseId", "id": "db2", "operator": "equals", "value": "operations-db" }
    ],
    "groupPermissions": [
        {
            "groupId": "multi-db-editor",
            "id": "database-get",
            "permission": "GET",
            "permissionType": "allow"
        }
    ]
}
```

### Deny by tag

Block modification of assets with specific tags. This pattern uses a deny constraint to override any allow rules. The Casbin policy effect ensures deny always wins.

**Example: Deny editing of tagged assets**

```json
{
    "name": "my-project-admin-deny-tagged-locked",
    "description": "Deny editing of assets tagged with 'locked'",
    "objectType": "asset",
    "criteriaAnd": [
        { "field": "tags", "id": "tag-match", "operator": "is_one_of", "value": "locked" }
    ],
    "groupPermissions": [
        {
            "groupId": "my-project-admin",
            "id": "deny-put",
            "permission": "PUT",
            "permissionType": "deny"
        },
        {
            "groupId": "my-project-admin",
            "id": "deny-post",
            "permission": "POST",
            "permissionType": "deny"
        },
        {
            "groupId": "my-project-admin",
            "id": "deny-delete",
            "permission": "DELETE",
            "permissionType": "deny"
        }
    ]
}
```

Even though the admin role has full CRUD on assets, this deny constraint matches any asset whose `tags` list includes "locked". When a user attempts to PUT, POST, or DELETE a locked asset, Casbin finds the deny rule and blocks the operation. GET (viewing) is still permitted.

**Important notes:**

-   The `tags` field holds a **list** of values, so it takes the list operators `is_one_of` and `is_not_one_of`. If an asset has tags `["locked", "reviewed"]`, `is_one_of` with value `locked` matches. Supply a JSON array as the `value` to match any of several tags in one criterion.
-   You can stack multiple deny constraints for different tag values (for example, one for "locked" and another for "approved").
-   Deny constraints can be applied to any role.
-   The deny applies to the data entity operation (Tier 2). The user can still call the API endpoint (Tier 1), but the operation is denied when Casbin evaluates the asset entity.
-   Subscribing and unsubscribing yourself check `GET` on the asset, so users of a role with a deny-by-tag constraint can subscribe and unsubscribe themselves on tagged assets they can read.

**Example: Deny archived asset deletion**

```json
{
    "name": "deny-archived-asset-delete",
    "description": "Prevent users from deleting assets tagged as archived",
    "objectType": "asset",
    "criteriaAnd": [
        { "field": "tags", "id": "tag1", "operator": "is_one_of", "value": "archived" }
    ],
    "groupPermissions": [
        {
            "groupId": "my-project-user",
            "id": "deny-del",
            "permission": "DELETE",
            "permissionType": "deny"
        }
    ]
}
```

:::warning[List-valued fields take list operators]
A constraint that pairs a pattern-matching operator (`equals`, `contains`, `does_not_contain`, `starts_with`, `ends_with`) with a list-valued field such as `tags` is rejected with a `400` when it is saved. Those operators compile to a regular-expression match, which cannot compare a list, so the rule would deny every asset for the role rather than only the tagged ones. Use `is_one_of` or `is_not_one_of`.
:::

:::tip
Deny-by-tag is useful for restricting access to sensitive assets across roles. Because deny always overrides allow, you can add this constraint to any role to block tagged assets regardless of other permissions.
:::

### Notification subscriptions

Every subscription route acts only for the caller, administrators included, and no role or constraint lets a caller subscribe, list, check, or remove another user. A role grants self-service through the routes and an `asset` constraint:

| Action                      | Tier 1 route                      | Tier 2                    | Shipped roles that hold it                                                                    |
| --------------------------- | --------------------------------- | ------------------------- | --------------------------------------------------------------------------------------------- |
| Subscribe yourself          | `POST /subscriptions`             | `GET` on the asset        | `admin`, Database Admin, Database User                                                        |
| Unsubscribe yourself        | `DELETE /unsubscribe`             | `GET` on the asset        | `admin`, `basicReadOnly`, Database Admin, Database User, Database Read-Only, Global Read-Only |
| Check your own status       | `POST /check-subscription`        | `GET` on the asset        | `admin`, `basicReadOnly`, Database Admin, Database User, Database Read-Only, Global Read-Only |
| List your own entries       | `GET /subscriptions`              | `GET` on each row's asset | `admin`, `basicReadOnly`, Database Admin, Database User, Database Read-Only, Global Read-Only |
| Edit or delete a whole list | `PUT` and `DELETE /subscriptions` | --                        | None: `403` for every caller                                                                  |

The read-only roles hold `DELETE /unsubscribe` but no `POST /subscriptions`, so their users can unsubscribe themselves but cannot subscribe. Because every action checks `GET` rather than a write on the asset, a deny-by-tag constraint on writes leaves subscribing and unsubscribing on tagged assets the user can read in place.

### Favorites and usage metrics

| Action                       | Tier 1 route                                               | Tier 2              | Shipped roles that hold it                                                                                                         |
| ---------------------------- | ---------------------------------------------------------- | ------------------- | ---------------------------------------------------------------------------------------------------------------------------------- |
| List your favorites          | `GET /favorites`                                           | `GET` on each asset | `admin`, `basicReadOnly`, Database Admin, Database User, Database Read-Only, Global Read-Only                                      |
| Mark or unmark a favorite    | `PUT`, `DELETE .../assets/{assetId}/favorite`              | `GET` on the asset  | `admin`, `basicReadOnly`, Database User (own database), Database Read-Only, Global Read-Only, Database Admin (through `/database`) |
| Read an asset's usage counts | `GET .../assets/{assetId}/metrics` and `.../metrics/files` | `GET` on the asset  | Every role with `GET /database`                                                                                                    |
| See who acted last           | The same two metrics routes                                | `PUT` on the asset  | `admin`, Database Admin, Database User (own database). The read-only roles see the counters without the names.                     |

Every shipped template and seeded role is checked against these routes by `backend/tests/handlers/auth/test_permission_templates_usage_metrics_routes.py`, so a template edit that drops a grant fails the tests. The templates that cannot read assets through the API (Audit Reader, Compliance Admin, Compliance Readonly, Compliance Global Admin, Database Tag Admin, Deny Tagged Assets, EDH Admin and EDH User) grant none of these routes and need no change: Compliance Admin and Compliance Readonly hold `GET` on their database's assets for compliance checks but reach no asset route.

A favorite is a personal preference of the caller, so the read-only templates grant it without any write on the asset. Roles imported from earlier templates keep their current access: they read the metrics routes through `GET /database`, but `GET /favorites` and (except for Database User's `PUT`) the favorite mark need the new constraints.

---

## Permission templates

VAMS includes pre-built permission templates that you can import to quickly set up common access patterns. Templates are JSON files with variable placeholders (such as `{{DATABASE_ID}}` and `{{ROLE_NAME}}`) that are replaced with actual values during import.

### Available templates

| Template                  | File                           | Variables                     | Description                                                                                                                                                                                                                           |
| ------------------------- | ------------------------------ | ----------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Database Admin            | `database-admin.json`          | `DATABASE_ID`, `ROLE_NAME`    | Full management of a specific database, including its compliance, and the Bucket Management page read-only (23 constraints)                                                                                                           |
| Database User             | `database-user.json`           | `DATABASE_ID`, `ROLE_NAME`    | Standard user access with archive-only delete, read-only compliance (28 constraints)                                                                                                                                                  |
| Database Read-Only        | `database-readonly.json`       | `DATABASE_ID`, `ROLE_NAME`    | View-only access to a specific database, plus unsubscribing yourself from asset notifications (20 constraints)                                                                                                                        |
| Database Tag Admin        | `database-tag-admin.json`      | `DATABASE_ID`, `ROLE_NAME`    | Database-scoped tag and tag type management with global read (7 constraints)                                                                                                                                                          |
| Global Read-Only          | `global-readonly.json`         | `ROLE_NAME`                   | Read-only access across all databases, plus unsubscribing yourself from asset notifications (20 constraints)                                                                                                                          |
| Deny Tagged Asset Editing | `deny-tagged-assets.json`      | `ROLE_NAME`, `TAG_VALUE`      | Overlay: deny editing of assets with a specific tag (1 constraint)                                                                                                                                                                    |
| Compliance Admin          | `compliance-admin.json`        | `DATABASE_ID`, `ROLE_NAME`    | Compliance schema management, schema binding, evaluation, quarantine actions and cascade approval for one database; runs the database's and `GLOBAL` workflows so it can save pipeline rules (17 constraints)                         |
| Compliance Readonly       | `compliance-readonly.json`     | `DATABASE_ID`, `ROLE_NAME`    | Read-only compliance access for one database (12 constraints)                                                                                                                                                                         |
| Compliance Global Admin   | `compliance-global-admin.json` | `ROLE_NAME`                   | `GLOBAL` schema management and read-only compliance across every database; runs `GLOBAL` workflows so it can save pipeline rules (15 constraints)                                                                                     |
| Audit Reader              | `audit-reader.json`            | `ROLE_NAME`, `ALLOWED_GROUPS` | Search and read the audit log groups matching `ALLOWED_GROUPS` (default `.*`, every group): the Audit Log Search page, the audit routes, the sign-in probes and one `auditLog` constraint (6 constraints). Use an `mfaRequired` role. |

Templates are located in the `documentation/permissionsTemplates/` directory.

Every role template, the add-on ones included, carries one `bucket` constraint that allows `GET` on every asset bucket registration (`bucketId` `contains` `.*`), so a role built from it keeps its bucket listing and can put a database on any bucket where it holds the routes. Narrow it, for example to `bucketName` `starts_with` `team-a-`, to limit a team to its own buckets. The Deny Tagged Asset Editing overlay carries none: it is applied on top of an existing role, which keeps that role's own `bucket` constraint. A role built from an older template has no `bucket` constraint: the migration's `bucketReadConstraints` step adds this one to every role allowed `GET /buckets`, `POST /database` or `PUT /database/{databaseId}` that has none; without it, re-import the template.

The Database Admin, Database User, Database Read-Only, and Global Read-Only templates grant `GET` on `/addon/physna/viewer`, the route the Physna viewer plugin calls, with a `starts_with` criterion in their GET API route constraint (the all-methods API route constraint in Database Admin). On a deployment without the Physna add-on the criterion matches no route. The viewer token that route returns is tenant-scoped (see [Physna Viewer](./addon/physna-integration.md#physna-viewer)); to withhold the viewer from a template-built role, remove the `/addon/physna/viewer` criterion from its imported constraint.

The same four templates grant the two routes the Miris Spatial Streaming viewer calls, with `equals` criteria: `GET` on `/addon/miris/asset-status` in their GET API route constraint and `POST` on `/addon/miris/viewer-key` in their POST API route constraint (both in the all-methods API route constraint in Database Admin). The viewer key route authorizes the asset as a `GET`, so a read-only role can stream the assets it can view. On a deployment without the Miris add-on the criteria match no route. The seeded `basicReadOnly` role gains both routes when the add-on is enabled. See [Miris Spatial Streaming](./addon/miris-spatial-streaming/security-and-networking.md#permissions).

#### Writing your own templates and route constraints

The shipped templates are starting points, and you can write your own or edit an imported role. VAMS checks each constraint as written and does not review it against the shipped templates, so the rules below are yours to apply. They add to the route matching rule in [Common role patterns](../concepts/permissions-model.md#common-role-patterns).

-   **`route__path` is the full request path, including every ID in it.** An asset or database ID is chosen by whoever creates the asset or database, and a file stream route's path ends in the file's own path, so a criterion that matches a part of the path can be satisfied by an ID or a file path. `contains` `report` matches the path of any asset whose ID contains that word, and `contains` `/report` matches an ID that starts with it.
-   **Name the whole route.** For an `allow` on `DELETE`, `PUT` or `POST`, prefer `equals` with a pattern of the whole route, such as `/database/[^/]+/assets/[^/]+/download`. `starts_with` and `ends_with` each fix one end of the path only, and `contains` fixes neither.
-   **Check what a rule reaches.** For each `allow`, list the routes in `GET /auth/routes/api` whose path the criteria match, and test with an asset whose ID holds the criterion's word.
-   **Import adds constraints and never replaces or removes them.** Each import creates new constraints beside the role's existing ones, so importing an older copy of a template onto a role that already has the current one adds the older rules back. Keep your template files up to date with the release you run. After an import, list the constraints (`vamscli role constraint list --auto-paginate`) and check those granted to the role.

#### Zip download routes on roles built from earlier templates

API route constraints match a route by its path, and the asset zip download routes sit under `/database/`. A role imported from a template of a release before Download as Zip therefore already reaches some of them through its broad `/database` GET and `/database/` POST criteria; it does not reach `GET /download/zip` (the caller's jobs across assets) or the `/zipdownloads` web page. Every zip download call still requires asset `GET` permission on the asset (Tier 2). Each user creates, gets, cancels and deletes only their own jobs. `GET /database/{databaseId}/assets/{assetId}/download/zip-all-users` (every user's jobs for an asset, the Download Queue's **Show all users**) sits under `/database/` too, and the URL route signs another user's archive only for a role that also reaches the file download route `POST /database/{databaseId}/assets/{assetId}/download`.

| Earlier template                       | Already reached                                                                                                 | Not reached                                                            |
| -------------------------------------- | --------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------- |
| Database Admin                         | Create, list on the asset, every user's list, get, download URL (another user's archive too), cancel and delete | `GET /download/zip`, the `/zipdownloads` page                          |
| Database User                          | Create, list on the asset, every user's list, get, download URL (another user's archive too)                    | Cancel and delete (`DELETE`), `GET /download/zip`, the page            |
| Database Read-Only, Global Read-Only   | List on the asset, every user's list, get                                                                       | Create, download URL, cancel and delete, `GET /download/zip`, the page |
| Database Tag Admin, Deny Tagged Assets | None                                                                                                            | All                                                                    |

A Database User role from an earlier template can create a zip download that it cannot cancel or delete. To give such a role the full feature, add the `api-routes-zip-downloads` and `api-routes-zip-downloads-list` constraints and the `/zipdownloads` web route criterion from the current template, or import the current template again. To keep a role from creating zip downloads, add an `api` `deny` constraint on `POST` for paths that end with `/download/zip` (the create route only). To keep a role from seeing every user's jobs, add an `api` `deny` constraint on `GET` for paths that end with `/download/zip-all-users`; to keep it from downloading other users' archives while it keeps its own, withhold the file download route (`POST` on paths that end with `/download`), which also withholds single-file downloads.

### Applying templates

You can apply templates using the CLI tool or the `POST /auth/constraintsTemplateImport` API endpoint.

**Using the CLI tool:**

```bash
# Apply the database-admin template with variable substitution
python tools/permissionsSetup/apply_template.py \
    --template documentation/permissionsTemplates/database-admin.json \
    --role-name my-project-admin \
    --variables '{"DATABASE_ID": "my-project-db"}' --dry-run

# Apply the database-user template
python tools/permissionsSetup/apply_template.py \
    --template documentation/permissionsTemplates/database-user.json \
    --role-name my-project-user \
    --variables '{"DATABASE_ID": "my-project-db"}' --dry-run

# Stack multiple deny constraints
python tools/permissionsSetup/apply_template.py \
    --template documentation/permissionsTemplates/deny-tagged-assets.json \
    --role-name my-project-admin --var TAG_VALUE=locked

python tools/permissionsSetup/apply_template.py \
    --template documentation/permissionsTemplates/deny-tagged-assets.json \
    --role-name my-project-admin --var TAG_VALUE=approved
```

**Using the API directly:**

The request body is the template JSON with a `variableValues` object added. The template header is read from `metadata` (the key the shipped template files use); `template` is accepted as an alternative key.

```bash
curl -X POST https://your-api/auth/constraintsTemplateImport \
  -H "Authorization: Bearer <token>" \
  -H "Content-Type: application/json" \
  -d '{
    "metadata": {
      "name": "Database Admin",
      "description": "Administrative access for my-project-db",
      "version": "1.0"
    },
    "variables": [
      {"name": "DATABASE_ID", "required": true, "description": "The databaseId to scope permissions to"},
      {"name": "ROLE_NAME", "required": true, "description": "The existing role to attach these constraints to"}
    ],
    "variableValues": {
      "DATABASE_ID": "my-project-db",
      "ROLE_NAME": "my-project-admin"
    },
    "constraints": [ ... ]
  }'
```

The response includes the count and IDs of all created constraints:

```json
{
    "success": true,
    "message": "Successfully imported 15 constraints from template 'Database Admin' for role 'my-project-admin'",
    "constraintsCreated": 14,
    "constraintIds": ["uuid-1", "uuid-2", "..."],
    "timestamp": "2024-01-01T00:00:00.000000"
}
```

:::tip
You can post the entire contents of a JSON template file as the request body. Just add the `variableValues` field with your specific values.
:::

### Template JSON format

Templates are self-describing JSON files containing metadata, variable definitions, and constraint definitions:

```json
{
    "metadata": {
        "name": "Database Admin",
        "description": "Administrative access for a specific database",
        "version": "1.0"
    },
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
    "constraints": [
        {
            "name": "{{ROLE_NAME}}-web-routes",
            "description": "Allow navigation to all standard pages for {{ROLE_NAME}}",
            "objectType": "web",
            "criteriaAnd": [],
            "criteriaOr": [
                { "field": "route__path", "operator": "starts_with", "value": "/assets" }
            ],
            "groupPermissions": [{ "action": "GET", "type": "allow" }]
        }
    ]
}
```

Key differences between the template format and the constraint creation API format:

-   `groupPermissions` use `action` and `type` (template format) instead of `permission` and `permissionType` (API format).
-   No `identifier`, `groupId`, or permission `id` fields are needed -- the API generates these automatically.
-   Variable placeholders (`{{VARIABLE}}`) are replaced with values from `variableValues`.

:::note[Templates create constraints only]
The template import API creates constraints but does not create roles or assign users to roles. Create the role first, then import the template: an import whose `ROLE_NAME` does not exist is refused with a `400` that names the role, and no constraint is written. Assign users separately using the `/user-roles` API endpoint.
:::

---

## Related topics

-   [Permissions Model](../concepts/permissions-model.md) -- Core authorization concepts, object types, constraint fields, operators, and route references
-   [User Guide: Permissions](../user-guide/permissions.md) -- Web UI instructions for managing roles, constraints, and user assignments
-   [CLI Permissions Commands](../cli/commands/permissions.md) -- Command-line interface for managing roles, constraints, and user-role assignments
-   [Auth API Reference](../api/auth.md) -- API endpoints for authentication, constraints, and template import
