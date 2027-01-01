# Generate VAMS Permission Template

Generate a VAMS permission constraint JSON template file based on user requirements. This skill understands the full VAMS authorization system and creates properly structured JSON templates compatible with `tools/permissionsSetup/apply_template.py` and the `POST /auth/constraintsTemplateImport` API.

## Instructions

You are generating a VAMS permission template JSON file. The VAMS system uses a two-tier Casbin-based ABAC/RBAC authorization system:

-   **Tier 1**: API route authorization (`api` and `web` objectTypes)
-   **Tier 2**: Data entity authorization (`database`, `asset`, `pipeline`, `workflow`, `metadataSchema`, `tag`, `tagType`, `role`, `userRole`, `complianceSchema`, `complianceEvaluation`, `complianceCascade`, `complianceBinding`, `auditLog`, `bucket`, `job`)

A deployment can register more Tier 2 object types for its own entities (fork or add-on constants files: `backend/backend/custom/customConstants.py`, `common/addonConstants.py`). `GET /auth/constraints/permissionObjects` (or `vamscli role constraint permission-objects`) lists the types and fields a deployment accepts; generate constraints for an extension type only from that list. A fork's type gets no seeded constraint, so even the `admin` role has no access to it until a template like the one you generate grants it, and its template is kept with the fork, not under `documentation/permissionsTemplates/`, because a deployment without the fork rejects the unknown type at import. An add-on's types are registered in every upstream deployment; while the add-on is enabled, the admin and read-only roles get the default constraints `infra/lib/nestedStacks/addon/addonDefaultConstraints.ts` seeds for them, and the add-on's own templates ship in `documentation/permissionsTemplates/` (see Existing Templates). See the "Permission object types" section of `documentation/docusaurus-site/docs/developer/customizing-vams.md`.

Both tiers must allow an action for it to succeed. This creates a defense-in-depth model where Tier 1 controls which API endpoints are reachable and Tier 2 controls which data entities can be acted upon.

### Critical Rules

1. **A `database` constraint only controls the database entity itself.** To restrict assets within a database, you MUST also create an `asset` constraint with `databaseId` criteria. Same for `pipeline`, `workflow`, and `metadataSchema`. Each entity type requires its own constraint.

2. **Every role needs web, API, AND data constraints.** Without all three, users either can't see pages (no web), can't call APIs (no api), or can't access data (no entity constraints). All three layers must be present.

3. **Read-only roles still need POST on non-mutating APIs**: `/auth/routes`, `/search`, `/check-subscription`, the file download `POST /database/{databaseId}/assets/{assetId}/download`, which the file viewers use, and the asset export `POST /database/{databaseId}/assets/{assetId}/export`. These use POST for request bodies but don't mutate data. Grant each as its own constraint with one `equals` criterion on the route pattern, `/database/[^/]+/assets/[^/]+/download` (or `.../export`). A `/database` prefix on the general POST list would open every write route under it, and a suffix match (`ends_with /download`) would also reach `revertAssetVersion/{assetVersionId}` and `revertFileVersion/{versionId}` with the version ID set to `download`.

4. **Deny always wins.** Casbin policy effect: `e = some(where (p.eft == allow)) && !some(where (p.eft == deny))`. If any deny constraint matches, access is denied regardless of allow rules.

5. **Tags and TagTypes are global** (not database-scoped). The recommended approach for database-scoped roles is to grant GET-only access on both the `tag`/`tagType` entities AND the `/tags` and `/tag-types` API routes. Tag management (PUT/POST/DELETE) should be excluded from database-scoped templates since tags are shared across all databases. Customers can adjust this based on their needs, but this is the recommended default.

6. **Use `equals GLOBAL` for global resources, never wildcards.** Pipelines, workflows, and metadata schemas shared across all databases use the literal `databaseId` value `GLOBAL`. Always use `equals GLOBAL`, never `contains .*` wildcards, to match these resources.

7. **Tier 1 and Tier 2 together decide each action.** For example, `database-user.json` grants POST, PUT, and DELETE on its `database` object because the database metadata routes (`/database/{id}/metadata`) authorize those actions on the database, and its Tier 1 route constraints leave out `POST /database` (create), `PUT /database/{id}` (edit details), and `DELETE /database/{id}` (delete). The role therefore manages its database's metadata without managing the database itself.

8. **Database creation is a Tier-2 POST on the new database id.** `POST /database` checks POST on a `database` object carrying the `databaseId` from the request body, so POST on `databaseId equals {{DATABASE_ID}}` lets the role create only that id (`database-admin.json`; creating it again restores a deleted database). To prevent creation, leave POST out of the `database` constraint, or leave `POST /database` out of the Tier 1 routes by matching `starts_with /database/` (with the trailing slash) instead of `/database`.

9. **Archived records must match on both ids.** Archived assets and deleted databases are stored under `<databaseId>#deleted`, and an archived record is allowed only when it passes on that stored id and on `<databaseId>`. A scoped `databaseId equals {{DATABASE_ID}}` therefore excludes archived records. To include them, use `criteriaOr` with `equals {{DATABASE_ID}}` and `equals {{DATABASE_ID}}#deleted` (as `database-admin.json` does). A deny on the database id covers its archived records without naming the suffix.

10. **Scope a route deny to the database it is for.** A deny wins across all of a user's roles, so an unscoped Tier 1 deny in a database-scoped template also blocks that route in every other database where the user holds a broader role. Name the database in the deny's `criteriaAnd`, for example `starts_with /database/{{DATABASE_ID}}/` AND `ends_with /unarchiveAsset` (`database-user.json`).

11. **Subscription routes act only for the caller.** Every subscription route acts only for the calling user, administrators included, and no role or constraint lets a caller subscribe, list, check or remove another user. Subscribing yourself needs `POST /subscriptions` plus `GET` on the asset; unsubscribing yourself needs `DELETE /unsubscribe` plus `GET` on the asset. `PUT` and `DELETE /subscriptions` return `403` for every caller, so granting them adds nothing. Read-only templates grant `DELETE /unsubscribe` as its own DELETE-only constraint with one `equals /unsubscribe` criterion (`{{ROLE_NAME}}-api-routes-unsubscribe`) and no `POST /subscriptions`, so their users unsubscribe themselves but cannot subscribe. Because both routes check `GET` rather than a write on the asset, a deny-by-tag overlay leaves its users able to subscribe and unsubscribe themselves on tagged assets they can read.

12. **Grant a route only the methods its object constraint lets the role complete.** The web app offers an action from the API route listing (`GET /auth/routes/api/allowed`, Tier 1), so a Tier 1 grant of a method that Tier 2 always refuses shows the role a control that ends in a `403`. `database-admin.json` holds `bucket` `GET` only, so it grants the `/buckets` API routes in their own GET-only constraint (`{{ROLE_NAME}}-api-routes-buckets-get`, kept out of the all-methods constraint) with the `/buckets` web route: the role opens Bucket Management read-only, with **Register bucket** greyed. A role that registers or changes buckets needs the write methods on both tiers (`concepts/permissions-model.md`, the table under "`/buckets` is gated twice").

### Object Types and Their Key Fields

| ObjectType             | Key Fields                                                              | Notes                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| ---------------------- | ----------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `web`                  | `route__path`                                                           | UI page visibility, only needs GET                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| `api`                  | `route__path`                                                           | API endpoint access, needs relevant HTTP methods                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| `database`             | `databaseId`                                                            | Database entity only (not assets within it)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| `asset`                | `databaseId`, `assetName`, `assetType`, `tags`                          | **Must be constrained separately from database**                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| `pipeline`             | `databaseId`, `pipelineId`, `pipelineExecutionType`, `category`, `name` | Needs scoped + GLOBAL constraints; covers pipeline templates + tag schemas (enforced on the owning pipeline)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| `workflow`             | `databaseId`, `workflowId`, `category`, `name`                          | Needs scoped + GLOBAL constraints; covers workflow triggers + executions                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| `metadataSchema`       | `databaseId`, `metadataSchemaEntityType`, `metadataSchemaName`          | Needs scoped + GLOBAL constraints                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| `complianceSchema`     | `databaseId`, `complianceSchemaName`                                    | Compliance schema CRUD and the schema named in a binding (bind needs GET); `databaseId` is the schema's scope, a database id or `GLOBAL` (follow the `metadataSchema` pattern: own database full, `GLOBAL` GET)                                                                                                                                                                                                                                                                                                                                                                                                  |
| `complianceBinding`    | `databaseId`                                                            | Binding (`PUT`) and unbinding (`DELETE`) a compliance schema in one database, on the database or one of its assets. A binding also needs `GET` (only) on the target `database` / `asset` object, so never grant `PUT`/`DELETE` on `database`/`asset` for binding                                                                                                                                                                                                                                                                                                                                                 |
| `complianceEvaluation` | `databaseId`, `complianceState`                                         | Evaluate, sweep, evaluation history, state, quarantine release/exception, cascade trigger/approval — scoped to the asset's database                                                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| `auditLog`             | `auditLogGroup`                                                         | Audit log search and management by audit log group key (regex via `equals`). Seeded for `admin` only; shipped template: `audit-reader.json` (`ALLOWED_GROUPS`).                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| `bucket`               | `bucketId`, `bucketName`, `bucketRegion`, `source`                      | Asset bucket registrations: each `GET /buckets` row and the bucket a database is created on or moved to (`GET`), and with run-time registration on the registration routes (`POST` to register, `GET` to read, `PUT` to change, validate or read the access policy, `DELETE` to delete); registering also needs `database` `POST` on any new database. Every shipped role template carries `GET` with `bucketId contains .*` (the `deny-tagged-assets.json` overlay does not: it is applied on top of a role that has its own); a custom role without it lists no bucket. Never needed for asset or file access. |
| `job`                  | `databaseId`, `jobId`, `jobKind`, `jobAssetId`, `jobOwnerUserId`        | The shared view of the core Jobs framework (`GET /jobs/all-users`) only; own jobs need the `/jobs` route. Seeded for `admin` (allow all); shipped in `database-admin`, `database-user`, `database-readonly` and `global-readonly`.                                                                                                                                                                                                                                                                                                                                                                               |
| `complianceCascade`    | `databaseId`, `cascadeId`                                               | Cascade read/approve/reject; `databaseId` is the parent asset's database (also enforced through `complianceEvaluation`)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| `tag`                  | `tagName`, `databaseId`                                                 | `tagName contains .*` matches every tag; `databaseId equals {{DATABASE_ID}}` scopes writes to one database's tags. Global tags have no database scope or `databaseId` `GLOBAL`                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| `tagType`              | `tagTypeName`, `databaseId`                                             | Same pattern as `tag`, for tag types                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| `role`                 | `roleName`                                                              | Role management (super admin only)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| `userRole`             | `roleName`, `userId`                                                    | User-role assignment (super admin only)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |

### Constraint Operators

| Operator           | Regex Generated | Use Case                                      |
| ------------------ | --------------- | --------------------------------------------- |
| `equals`           | `^value$`       | Exact match (single database, GLOBAL keyword) |
| `contains`         | `.*value.*`     | Substring match, use `.*` for wildcard-all    |
| `starts_with`      | `^value.*`      | Prefix match (database naming conventions)    |
| `ends_with`        | `.*value$`      | Suffix match                                  |
| `does_not_contain` | `!.*value.*`    | Exclusion                                     |

The `tags` field holds a list of values, so it takes only `is_one_of` / `is_not_one_of` (a membership test, no regex); the five pattern-matching operators above are rejected when a `tags` criterion is saved.

### HTTP Method Permissions

| Permission | Operations                                                                                                                                      |
| ---------- | ----------------------------------------------------------------------------------------------------------------------------------------------- |
| `GET`      | Read, list, view, download, stream                                                                                                              |
| `PUT`      | Update, modify existing items. **Also used for creating pipelines and workflows** (PUT is the creation method on `/pipelines` and `/workflows`) |
| `POST`     | Create assets, upload files, create metadata schemas. On a `pipeline`/`workflow` object it means **create** — not execute                       |
| `DELETE`   | Archive (soft delete), permanent delete, remove                                                                                                 |

### Executing a workflow requires only GET at Tier 2

Permission to run a workflow comes from **Tier 1** on the execute route (`POST /workflows/{workflowDatabaseId}/{workflowId}/execute`). At **Tier 2** the run authorizes what it touches: `GET` on the workflow, `GET` on each referenced pipeline, `GET` on each input asset, and `POST` on the output asset (the one object written).

Never add `POST` to a `pipeline` or `workflow` Tier-2 constraint to enable execution — that grants entity **creation**. A role that should run workflows without creating them gets `GET` only. The same holds for the other execution routes (list, details, abort, re-run): the Tier-1 route grants the operation, and Tier-2 `GET` scopes which executions are reachable.

### Archive vs Permanent Delete (Two-Tier Enforcement)

Both archive (soft delete) and permanent delete use the DELETE method on the `asset` entity at Tier 2. Differentiation is enforced at Tier 1 API routes:

-   **Archive paths**: `/database/{id}/assets/{id}/archiveAsset`, `/database/{id}/assets/{id}/archiveFile`
-   **Permanent delete paths**: `/database/{id}/assets/{id}/deleteAsset`, `/database/{id}/assets/{id}/deleteFile`

To allow archive but block permanent delete:

-   **Tier 1 (API routes)**: Give archive its own DELETE constraint that matches the two archive routes by their last segment: `starts_with /database/` AND `contains /assets/` AND (`ends_with /archiveAsset` OR `ends_with /archiveFile`). The `deleteAsset`/`deleteFile` paths do not match.
-   **Tier 2 (asset entity)**: Grant DELETE on the asset entity (needed for archive operations to succeed).

Example JSON for archive-only DELETE at Tier 1:

```json
{
    "name": "{{ROLE_NAME}}-api-routes-delete-archive",
    "objectType": "api",
    "criteriaAnd": [
        { "field": "route__path", "operator": "starts_with", "value": "/database/" },
        { "field": "route__path", "operator": "contains", "value": "/assets/" }
    ],
    "criteriaOr": [
        { "field": "route__path", "operator": "ends_with", "value": "/archiveAsset" },
        { "field": "route__path", "operator": "ends_with", "value": "/archiveFile" }
    ],
    "groupPermissions": [{ "action": "DELETE", "type": "allow" }]
}
```

The role's other DELETE routes go in their own constraint, each matched by its prefix:

```json
{
    "name": "{{ROLE_NAME}}-api-routes-delete",
    "objectType": "api",
    "criteriaAnd": [],
    "criteriaOr": [
        { "field": "route__path", "operator": "starts_with", "value": "/unsubscribe" },
        { "field": "route__path", "operator": "starts_with", "value": "/subscriptions" },
        { "field": "route__path", "operator": "starts_with", "value": "/asset-links" },
        { "field": "route__path", "operator": "starts_with", "value": "/comments" }
    ],
    "groupPermissions": [{ "action": "DELETE", "type": "allow" }]
}
```

### GLOBAL Keyword: Scoped vs GLOBAL Constraints

Pipelines, workflows, and metadata schemas shared across all databases use the literal `databaseId` value `GLOBAL`. **Never use `contains .*` wildcards for GLOBAL resources** -- always use `equals GLOBAL`.

For pipelines, workflows, and metadata schemas, create **two separate constraints per entity type**:

1. **Scoped constraint** (databaseId `equals {{DATABASE_ID}}`): Access to entities within the user's specific database.

    - Admins: full CRUD (GET/PUT/POST/DELETE)
    - Users: GET only (GET is sufficient to view **and execute** — see the note below)
    - Read-only: GET only

2. **GLOBAL constraint** (databaseId `equals GLOBAL`): Access to shared global entities.
    - Admins and Users: GET only (view + execute global resources)
    - Read-only: GET only
    - Note: GLOBAL entities are shared by every database, so managing them is reserved for the global administrator role — do not grant POST/PUT/DELETE on a GLOBAL pipeline or workflow.

Example JSON pattern for scoped + GLOBAL pipelines:

```json
{
  "name": "{{ROLE_NAME}}-pipelines-scoped",
  "description": "Access to pipelines within the specific database",
  "objectType": "pipeline",
  "criteriaAnd": [
    {"field": "databaseId", "operator": "equals", "value": "{{DATABASE_ID}}"}
  ],
  "criteriaOr": [],
  "groupPermissions": [
    {"action": "GET", "type": "allow"}
  ]
},
{
  "name": "{{ROLE_NAME}}-pipelines-global",
  "description": "View GLOBAL pipelines (running them needs the Tier 1 execute route)",
  "objectType": "pipeline",
  "criteriaAnd": [
    {"field": "databaseId", "operator": "equals", "value": "GLOBAL"}
  ],
  "criteriaOr": [],
  "groupPermissions": [
    {"action": "GET", "type": "allow"}
  ]
}
```

Repeat this scoped + GLOBAL pattern for `workflow` and `metadataSchema` entity types. This means each non-readonly database-scoped template typically has 6 constraints just for these 3 entity types (3 scoped + 3 GLOBAL).

### API Route Constraint Strategy

Choose between two strategies based on the access level:

**Single constraint with all methods** (used by `database-admin.json`): When a role needs the same set of API routes for all HTTP methods, use one constraint with GET/PUT/POST/DELETE. Simpler and fewer constraints. Exclude specific routes (like `/tags`, `/tag-types`, `/buckets`) that need different method restrictions, and create separate GET-only constraints for those.

**Separate constraints per HTTP method** (used by `database-user.json`): When different HTTP methods need different API route subsets, split into separate constraints per method (api-routes-get, api-routes-post, api-routes-put, api-routes-delete). More constraints but enables fine-grained control. For example:

-   GET: broad read access to most routes
-   POST: only asset creation, database metadata, the workflow execute/re-run routes, and non-mutating queries (`/database/` with a trailing slash, so not `POST /database`)
-   PUT: only asset/comment/link and database metadata updates under `/database/{{DATABASE_ID}}/` (excludes pipelines, workflows, schemas, and `PUT /database/{{DATABASE_ID}}`)
-   DELETE: only archive paths and `/database/{{DATABASE_ID}}/metadata` (excludes permanent delete paths)

### Workflow Execution Routes: Everyday vs. Administrative

The workflow-execution API surface splits into everyday operations and two administrative-only routes:

-   **Everyday (grant to standard users):** execute (`POST /workflows/\{workflowDatabaseId\}/\{workflowId\}/execute`), list (`GET /workflows/executions`), the asset's own execution lists (`GET /database/\{databaseId\}/assets/\{assetId\}/workflows/executions` and `.../executions/\{workflowId\}`), details (`GET /workflows/executions/\{executionId\}/details`) with its paged metadata and files and the full results (`.../details/metadata`, `.../details/files`, `.../details/results`), abort (`DELETE /workflows/executions/\{executionId\}`), and re-run (`POST /workflows/executions/\{executionId\}/rerun`).
-   **Administrative-only:** detailed execution **logs** (`GET /workflows/executions/\{executionId\}/logs`, full CloudWatch logs) and execution **permanent delete** (`DELETE /workflows/executions/\{executionId\}/permanent`).

Because the everyday routes are granted via broad `/workflows` prefixes, withhold the two administrative routes with an explicit **`deny`** API constraint on paths ending in `/logs` (GET) and `/permanent` (DELETE) — a `deny` overrides the broad `allow`. Read-only roles that grant `/workflows` GET should likewise layer a GET `deny` on `/logs`. Only `database-admin.json` grants these two routes (via its single all-methods `/workflows` constraint).

### Tags and Tag Types: Recommended Approach

Tags and tag types are shared across all databases, so the recommended approach for database-scoped roles is:

-   **API routes**: Grant GET-only on `/tags` and `/tag-types` API routes. Exclude them from any constraint that grants PUT/POST/DELETE.
-   **Entity constraints**: Grant GET-only on `tag` (field: `tagName`, `contains .*`) and `tagType` (field: `tagTypeName`, `contains .*`) entities.
-   Tag management (create/modify/delete) can be granted through a separate broader role if the customer needs it. This is a recommendation, not a hard rule -- customers can configure constraints however they want.

For the admin template, this means:

1. Exclude `/tags` and `/tag-types` from the main api-routes constraint (which grants all methods)
2. Add a separate `api-routes-tags-get` constraint with GET-only for `/tags` and `/tag-types`
3. Tag and tagType entity constraints grant GET only

`database-admin.json` treats `/buckets` the same way (rule 12): it is left out of the all-methods api-routes constraint and granted GET-only in `api-routes-buckets-get`, because the role's `bucket` constraint is GET-only, and the `/buckets` web route opens the Bucket Management page read-only.

### Deny Overlay Templates

Overlay templates add DENY constraints to an existing role. They do NOT create web/API route constraints or other data constraints -- they assume the role already exists with base permissions.

Key pattern for deny overlays:

-   Use `type="deny"` on permissions (instead of `type="allow"`)
-   Typically target a specific entity type (e.g., `asset`) with criteria to match the items to deny
-   The `TAG_VALUE` variable pattern allows reuse: apply the same template multiple times with different tag values
-   Deny overlays can use the `tags` field on assets with the `is_one_of` operator to match tagged items

Example: deny editing of assets tagged "locked":

```json
{
    "name": "{{ROLE_NAME}}-deny-tagged-{{TAG_VALUE}}",
    "description": "Deny editing of assets tagged with {{TAG_VALUE}}",
    "objectType": "asset",
    "criteriaAnd": [{ "field": "tags", "operator": "is_one_of", "value": "{{TAG_VALUE}}" }],
    "criteriaOr": [],
    "groupPermissions": [
        { "action": "PUT", "type": "deny" },
        { "action": "POST", "type": "deny" },
        { "action": "DELETE", "type": "deny" }
    ]
}
```

### Common Web Routes

Standard user pages: `/assets`, `/databases`, `/pipelines`, `/search`, `/workflows`, `/upload`, `/metadataschema`

Admin-only pages: `/assetIngestion` (restrict from non-admin users)

Auth admin pages (restrict from non-admin): `/auth/constraints`, `/auth/roles`, `/auth/userroles`, `/auth/tags`, `/auth/tags/:databaseId`, `/auth/cognitousers`

### Common API Route Prefixes

Read paths (GET): `/secure-config`, `/auth/routes`, `/asset-links`, `/assets`, `/comments`, `/database`, `/metadataschema`, `/pipelines`, `/search`, `/subscriptions`, `/tags`, `/tag-types`, `/workflows`, `/buckets`. `GET /api/amplify-config` needs no grant (it is unauthenticated), and `/check-subscription` is POST only (see the non-mutating POST paths below)

Write paths (POST/PUT for editors/admins): `/uploads`, `/ingest-asset` (admin only), `/subscriptions` (POST subscribes the caller; PUT and DELETE return `403` for every caller)

Self-unsubscribe path (DELETE, needed by every role including read-only): `/unsubscribe`, which removes only the caller's own entry (an `equals /unsubscribe` constraint of its own in the read-only templates; see Critical Rule 11)

Non-mutating POST paths (needed by all roles including read-only): `/auth/routes`, `/search`, `/check-subscription`, the file download (`equals /database/[^/]+/assets/[^/]+/download`, one constraint), and the asset export (`equals /database/[^/]+/assets/[^/]+/export`, its own constraint)

Download as Zip paths (every template whose role downloads files): GET, POST and DELETE on `starts_with /database/` + `contains /download/zip` (one constraint's `criteriaAnd`; the admin template's broad `/database` grant already covers it), GET on `starts_with /download/zip` (the caller's jobs across assets), and the `/zipdownloads` web route. A user reaches only their own jobs, and each call also requires asset GET

Add-on paths (GET; each is deployed only when its add-on is enabled, and a criterion for an undeployed route matches nothing): `/addon/physna/viewer` (the Physna viewer plugin; granted by every shipped template whose role views files)

Admin paths: `/roles`, `/user-roles`, `/auth/constraints`, `/user/cognito`, the tenant-wide API key routes `/auth/api-keys` and `/auth/api-keys/{apiKeyId}` (the self-service `/auth/user/api-keys*` routes are not admin paths), and the audit log search routes under `/audit/` (`/audit/log-groups`, `/audit/queries*`), which also need an `auditLog` constraint per log group (see `audit-reader.json`)

### JSON Template Formatting Rules

1. **Use `{{VARIABLE_NAME}}` placeholders** for values substituted server-side. Standard variables are `DATABASE_ID` and `ROLE_NAME`. Additional custom variables can be passed with `--var KEY=VALUE`.

2. **Unique constraint names.** Each constraint `name` should be prefixed with `{{ROLE_NAME}}-` and use descriptive suffixes like `-scoped`, `-global`, `-get`, `-post`, etc. to ensure uniqueness across roles.

3. **Template format uses `action`/`type` for permissions** (not `permission`/`permissionType`). The API converts these to the internal format with auto-generated UUIDs, groupId mapping, etc.

4. **Include both `criteriaAnd` and `criteriaOr` arrays** in each constraint (use empty arrays where not needed).

### Existing Templates (Reference)

Pre-built JSON templates are in `documentation/permissionsTemplates/`:

| Template                           | Constraints | Variables                     | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| ---------------------------------- | ----------- | ----------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `database-admin.json`              | 24          | `DATABASE_ID`, `ROLE_NAME`    | Admin: full CRUD + compliance administration for the database + permanent delete + pipeline/workflow/schema management + ingestion. Database create limited to its own id (also restores a deleted database). `database` and `asset` constraints name `{{DATABASE_ID}}` and `{{DATABASE_ID}}#deleted`, so the role reaches archived assets (view, unarchive, permanent delete) and the archived database record; its `complianceEvaluation`, `complianceCascade` and `complianceBinding` constraints name both ids too, for the compliance records of archived assets. Tags/tag-types GET-only. Bucket Management page read-only (`/buckets` web route, `/buckets` API routes GET-only). Separate scoped + GLOBAL constraints. |
| `database-user.json`               | 28          | `DATABASE_ID`, `ROLE_NAME`    | User: create/update/archive assets, manage the database's metadata, read-only compliance, execute workflows. No permanent delete, no archived records, no unarchive (scoped route deny), no database create/edit/delete (Tier 1), no management, no ingestion. Archive-only DELETE enforced at Tier 1. Tags/tag-types GET-only. Separate API constraints per HTTP method. Separate scoped + GLOBAL constraints.                                                                                                                                                                                                                                                                                                                |
| `database-readonly.json`           | 20          | `DATABASE_ID`, `ROLE_NAME`    | Read-only scoped to a specific database. GET-only on all entities, plus POST on the file download route, the asset export route and the Download as Zip routes, and DELETE on `/unsubscribe` so users unsubscribe themselves.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| `database-tag-admin.json`          | 7           | `DATABASE_ID`, `ROLE_NAME`    | Tag admin: create/update/delete tags and tag types scoped to one database, GET on all tags and tag types (GLOBAL ones stay read-only). Web access to the `/auth/tags` pages only. No database, asset, pipeline, workflow or metadataSchema constraints.                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| `global-readonly.json`             | 20          | `ROLE_NAME`                   | Read-only across all databases (uses `contains .*` wildcards), plus POST on the file download route, the asset export route and the Download as Zip routes, and DELETE on `/unsubscribe` so users unsubscribe themselves. No `DATABASE_ID` variable.                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| `deny-tagged-assets.json`          | 1           | `ROLE_NAME`, `TAG_VALUE`      | Overlay: denies PUT/POST/DELETE on assets with a specific tag. Applied on top of existing roles.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| `compliance-admin.json`            | 17          | `DATABASE_ID`, `ROLE_NAME`    | Compliance admin for one database: the database's schemas (GLOBAL ones GET), schema binding (`complianceBinding`), evaluate/sweep, quarantine release and exceptions, cascade approve/reject. GET-only on the `database` + `asset` objects, which the bind routes read, and GET on the database list route by exact path (`route__path equals /database`). Runs the database's and GLOBAL workflows so it can save pipeline rules: POST on the execute route only (`ends_with /execute` AND `starts_with /workflows/{{DATABASE_ID}}/` or `/workflows/GLOBAL/`) and GET on `workflow` + `pipeline` for both ids; no workflow or pipeline write.                                                                                 |
| `compliance-readonly.json`         | 12          | `DATABASE_ID`, `ROLE_NAME`    | Compliance read-only for one database: schemas, state, evaluation history, audit trail, cascade status. GET-only on the compliance objects, plus POST on the non-mutating `/auth/routes` and `/auth/loginProfile`.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| `compliance-global-admin.json`     | 15          | `ROLE_NAME`                   | Central compliance team: GLOBAL schema CRUD, GET on every database's schemas, evaluations, cascades and databases. Runs GLOBAL workflows so it can save pipeline rules (POST on the execute route `ends_with /execute` AND `starts_with /workflows/GLOBAL/`, GET on GLOBAL `workflow` + `pipeline`). No binding, evaluation, quarantine action, cascade approval, or asset/database/workflow/pipeline write.                                                                                                                                                                                                                                                                                                                   |
| `audit-reader.json`                | 6           | `ROLE_NAME`, `ALLOWED_GROUPS` | Audit log reader: Audit Log Search page, audit routes, sign-in probes, `auditLog` constraint limited by `ALLOWED_GROUPS` (default `.*`)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| `edh-user.json`                    | 7           | `ROLE_NAME`                   | EDH Workstations add-on, applies only where the add-on is enabled: launch and manage your own workstations, no capacity reservation.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| `asset-data-catalog-readonly.json` | 3           | `ROLE_NAME`                   | Asset Data Catalog add-on, applies only where the add-on is enabled: GET on `/addon/data-catalog/` and POST on the three query-read routes; no reprocess, no cancel.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| `asset-data-catalog-user.json`     | 4           | `ROLE_NAME`                   | Asset Data Catalog add-on, applies only where the add-on is enabled: queries, resolve, reprocess and cancel.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| `edh-admin.json`                   | 9           | `ROLE_NAME`                   | EDH Workstations add-on, applies only where the add-on is enabled: everything in `edh-user.json` plus images, session oversight, capacity and the capacity reservation registry.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |

The folder also holds add-on templates, named `<addon>-*.json` (the EDH Workstations ones are in the table above). They apply only where that add-on is enabled, since its routes and pages are deployed nowhere else: read each one's `metadata.description`, and the add-on's own `CLAUDE.md` for its object types and what its templates leave out.

### Constraint Count Reference by Role Type

When building a new template, use these as a guide for expected constraint counts:

-   **Admin (database-scoped)**: ~22 constraints (1 web + 5 api + 1 database + 1 asset + 2 pipeline + 2 workflow + 2 metadataSchema + 1 tag + 1 tagType + 5 compliance + 1 bucket)
-   **User (database-scoped)**: ~21 constraints (1 web + 10 api + 1 database + 1 asset + 2 pipeline + 2 workflow + 2 metadataSchema + 1 tag + 1 tagType)
-   **Read-only (database-scoped)**: ~17 constraints (1 web + 9 api + 1 database + 1 asset + 1 pipeline + 1 workflow + 1 metadataSchema + 1 tag + 1 tagType)
-   **Read-only (global)**: ~17 constraints (same structure but uses `contains .*` wildcards instead of `equals {{DATABASE_ID}}`)
-   **Tag admin (database-scoped)**: ~6 constraints (1 web + 1 api + 2 tag + 2 tagType)
-   **Compliance admin (database-scoped)**: ~16 constraints (2 web: the compliance pages plus the exact `/databases` page, and the database compliance overview + 3 api, one of them the exact `/database` list route and one the workflow execute route + 2 complianceSchema (own database CRUD, GLOBAL GET) + 1 complianceEvaluation + 1 complianceCascade + 1 complianceBinding + 1 asset + 1 database + 2 workflow GET + 2 pipeline GET)
-   **Compliance read-only (database-scoped)**: ~11 constraints (2 web, as for the compliance admin + 2 api + 1 `/database` list route + 2 complianceSchema (own database, GLOBAL) + 1 complianceEvaluation + 1 complianceCascade + 1 asset + 1 database)
-   **Deny overlay**: 1 constraint per deny rule
-   **Every role template** (all but the deny overlay): + 1 `bucket` constraint (`GET`, `bucketId contains .*`), so a role keeps its bucket listing; the counts above do not include it

The api counts include the `{{ROLE_NAME}}-user-api-keys` constraint on `/auth/user/api-keys` (the caller's own API keys) that the admin, user and read-only templates each carry: the admin and user templates grant all methods on it, the two read-only templates grant GET only, so a read-only user can view their own keys but cannot create, extend, or delete them. The remaining api constraints are the route grants, the admin template's GET-only `/tags` and `/tag-types` constraint, the execution-route denies described under Workflow Execution Routes (`executions-admin-deny` in the user template and `execution-logs-deny` in the two read-only templates), the user template's database-scoped `archive-admin-deny` on `unarchiveAsset`, the read-only templates' POST-only `api-routes-download` and `api-routes-export` constraints, and their DELETE-only `api-routes-unsubscribe` constraint.

## Workflow

When the user describes their permission requirements:

1. **Check if an existing template matches.** If so, point them to it and show the apply command. Read existing templates from `documentation/permissionsTemplates/` to verify current state.

2. **Ask clarifying questions** if needed:

    - Which specific database(s)? Or should it be global?
    - Admin, user, read-only, or custom access level?
    - Should they be able to permanently delete assets or only archive (soft delete)?
    - Should they see and act on archived assets (view, unarchive, permanent delete) and the database's archived record? (Requires naming `{{DATABASE_ID}}#deleted` in the `asset` and `database` constraints.)
    - Should they manage (create/update/delete) pipelines/workflows/schemas, or just view/execute?
    - Should they view/execute GLOBAL pipelines/workflows, or only database-scoped ones?
    - Should they have tag/tag-type management (PUT/POST/DELETE), or just read access? (Recommend GET-only for database-scoped roles)
    - Any deny/exclusion rules needed (e.g., tag-based deny overlays)?
    - Should asset ingestion (`/ingest-asset`, `/assetIngestion` page) be accessible?
    - Should auth admin pages (`/auth/constraints`, `/auth/roles`, etc.) be accessible?
    - Should the role reach an add-on's pages, routes or object types? Only in a deployment that enables that add-on; start from its `<addon>-*.json` templates and its own `CLAUDE.md`.

3. **Generate the JSON template** following these structural guidelines:

    - Use `database-admin.json` as reference for admin-level templates (single API constraint with all methods)
    - Use `database-user.json` as reference for user-level templates (separate API constraints per HTTP method)
    - Use `database-readonly.json` as reference for read-only templates
    - Use `deny-tagged-assets.json` as reference for deny overlay templates
    - Always use `{{ROLE_NAME}}` placeholder. Use `{{DATABASE_ID}}` for database-scoped templates. Define any custom variables in the `variables` array.
    - For pipelines, workflows, and metadataSchema: always create separate scoped + GLOBAL constraints (unless it's a global template using `contains .*`)
    - For tags/tag-types: default to GET-only on both API routes and entity constraints
    - For archive-only roles: match the archive routes at Tier 1 for DELETE with `starts_with /database/` AND `contains /assets/` AND (`ends_with /archiveAsset` OR `ends_with /archiveFile`), and grant DELETE at Tier 2 on asset entity
    - Match every route by whole path segments (`equals`, `starts_with` on a prefix, `ends_with` on the last segment with its leading `/`). `backend/tests/handlers/auth/test_permission_templates_route_criteria.py` checks this for every shipped template
    - The `groupPermissions` elements in templates only need `action` and `type` fields. The API automatically generates UUIDs for `id` fields and sets `groupId` to the role name.

4. **Write the file** to `documentation/permissionsTemplates/<descriptive-name>.json`

5. **Validate with dry-run** after writing:

    ```
    python tools/permissionsSetup/apply_template.py \
        --template documentation/permissionsTemplates/<name>.json \
        --role-name test-role \
        --variables '{"DATABASE_ID": "test-db"}' --dry-run
    ```

    Verify the constraint count matches expectations and no JSON parsing errors occur.
    The dry-run output shows permission summary and criteria counts per constraint.

6. **Show the apply command** to the user:
    ```
    python tools/permissionsSetup/apply_template.py \
        --template documentation/permissionsTemplates/<name>.json \
        --role-name <role-name> \
        --variables '{"DATABASE_ID": "<db-id>"}' --dry-run
    ```
    For templates with custom variables, include them in the JSON:
    ```
    --variables '{"DATABASE_ID": "<db-id>", "CUSTOM_VAR": "value"}'
    ```
    Or use `--var` for individual variables: `--var TAG_VALUE=locked`
    Or use `--variables-file vars.json` to load from a JSON file.

## User Request

$ARGUMENTS
