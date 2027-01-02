# Permissions Model

VAMS implements a defense-in-depth authorization system using a two-tier model powered by Casbin, an open-source Attribute-Based Access Control (ABAC) and Role-Based Access Control (RBAC) policy engine. Both tiers must independently allow an operation for it to succeed -- if either tier denies access, the request is rejected.

## Two-tier authorization

Every API request passes through two authorization checks before the underlying operation executes.

```mermaid
flowchart LR
    U[User] --> R[Role]
    R --> C[Constraints]
    C --> T1{Tier 1<br/>API Route Check}
    T1 -->|Allowed| T2{Tier 2<br/>Object Check}
    T1 -->|Denied| D1[403 Forbidden]
    T2 -->|Allowed| S[Operation Succeeds]
    T2 -->|Denied| D2[403 Forbidden]

    style U fill:#e8eaf6,stroke:#3f51b5,color:#1a237e
    style R fill:#e3f2fd,stroke:#1976d2,color:#0d47a1
    style C fill:#e3f2fd,stroke:#1976d2,color:#0d47a1
    style T1 fill:#e8f5e9,stroke:#388e3c,color:#1b5e20
    style T2 fill:#e8f5e9,stroke:#388e3c,color:#1b5e20
    style S fill:#1b660f,stroke:#1b660f,color:#fff
    style D1 fill:#d13212,stroke:#d13212,color:#fff
    style D2 fill:#d13212,stroke:#d13212,color:#fff
```

### Tier 1 -- API route authorization

Tier 1 determines whether the user's role is allowed to call the specific API endpoint. It checks the HTTP method (`GET`, `PUT`, `POST`, `DELETE`) against the route path. This tier uses two object types:

| Object Type | Purpose                                                       | Constraint Field |
| ----------- | ------------------------------------------------------------- | ---------------- |
| `api`       | Controls access to backend API routes (data operations).      | `route__path`    |
| `web`       | Controls access to frontend UI pages (navigation visibility). | `route__path`    |

:::info[Web routes control visibility only]
Web route constraints control which pages appear in the navigation menu. They do not enforce data access -- a user who knows the API endpoint could still call it if the `api` constraint allows. Always pair `web` constraints with matching `api` constraints.

The orchestration UI (Pipelines, Workflows, Executions pages), the database list, the asset page, the asset search list and the add-on pages that use the same check additionally implement **Tier-1 action graying** — actions the user is not allowed to perform (based on `GET /auth/routes/api/allowed`) are hidden or disabled, and a disabled button states why on hover or focus. Pages that act on one database or asset (the asset page and its tabs, a database's assets list and compliance page, the pipeline, template, workflow and trigger pages) ask for the listing of that database or asset, and the Databases, Pipelines, Workflows and quarantine lists ask once per database among their rows (at most 25 per page view), so a role whose `api` constraints name a concrete database or asset (for example `/database/projA/`) sees the actions it is allowed there. Elsewhere the listing checks each `{param}` path segment as a placeholder, so for such a role an allowed action can be hidden and a refused action can be shown. The check fails closed, so a role that is not allowed `GET` on `/auth/routes/api/allowed` has every such action hidden or disabled. For example, the admin-only **Logs** and **Permanent Delete** actions in an execution's action menu are hidden unless the user's role allows the corresponding API routes. An execution's **Logs** tab is the exception: it remains present so the capability stays discoverable, and reports that the logs are not viewable.
:::

### Tier 2 -- Object-level authorization

Tier 2 determines whether the user's role is allowed to perform the specific operation on the specific data entity. It checks the HTTP method against the entity's attributes (such as `databaseId`, `assetName`, `tags`). This tier uses the data object types listed in the [Object types and constraint fields](#object-types-and-constraint-fields) section.

An asset update that changes the asset's `assetName` or `tags` is checked on the asset as stored and as it will be stored: `GET` on the stored asset, and `GET` and `PUT` on the changed asset. A user therefore cannot leave a constraint written on the asset name or tags by renaming or retagging the asset, or rename or retag it into a form they cannot read.

## Core concepts

### Users

A user is identified by their username from the authentication provider (Amazon Cognito or an external OAuth provider). Users are authenticated before any authorization logic runs.

VAMS also defines a built-in system user with the reserved user ID `SYSTEM_USER`. This identity represents internal system processes — such as pipeline workflow executions, bucket-sync ingestion, and authorized Lambda cross-calls — that act without an interactive user context. `SYSTEM_USER` is created at deployment and assigned to the `admin` role so that system processes pass authorization checks, and it appears as the acting user (for example, in `createdBy` and `changeUserId` fields) on records created by those processes. It is not a login account, and the API refuses it (and spellings that read as it) as the user id of a sign-in token, an API key, a new user or a role assignment; access to the internal invocation paths that assume this identity is controlled through AWS IAM permissions on direct Lambda invocation.

Workflow triggers use this identity by design. A trigger-launched execution (for example, a `fileUpload` trigger that fires when a matching file is uploaded) runs as `SYSTEM_USER`, not as the user whose action fired the trigger. A user may be permitted to perform the triggering action — such as uploading a file — without holding permission to run the workflow, so attributing the execution to the acting user would cause the trigger to fail. Running it as `SYSTEM_USER` decouples the trigger from the acting user's permissions and ensures it functions consistently on the data regardless of who performed the triggering action. Executions started directly through the workflow execute endpoint run as the calling user.

### Roles

A role is a named permission group. Users are assigned to roles, and roles have constraints associated with them. A user can belong to multiple roles, and a role can have multiple constraints.

| Role                      | Description                                                                                                          |
| ------------------------- | -------------------------------------------------------------------------------------------------------------------- |
| `admin` (default)         | Full CRUD access across all object types and databases, including the administrative routes. Deployed automatically. |
| `basicReadOnly` (default) | Read-only access across all databases, excluding the administrative routes. Deployed automatically.                  |
| Custom roles              | Created by administrators to implement organization-specific access patterns.                                        |

Both default roles are seeded at deployment time. `admin` receives the administrator account named by
`app.adminUserId`, plus the reserved `SYSTEM_USER` identity so system processes satisfy both
authorization tiers. `basicReadOnly` grants GET on the read paths (assets, files, metadata, databases,
pipelines, workflows, executions, tags, comments, subscriptions, metadata schemas), the non-mutating
POST paths (`/auth/routes`, `/search`, `/check-subscription`), the file download request
(`POST /database/{databaseId}/assets/{assetId}/download`, which the file viewers use), the asset export
request (`POST /database/{databaseId}/assets/{assetId}/export`), `DELETE /unsubscribe`, so its users can
unsubscribe themselves from asset notifications, and management of the caller's own API keys. It holds
no `POST /subscriptions`, so its users cannot subscribe, and no compliance constraint.

Two routes are administrative and belong to `admin` alone: detailed execution logs
(`GET /workflows/executions/{executionId}/logs`) and execution permanent delete
(`DELETE /workflows/executions/{executionId}/permanent`). A read-only role reaches its everyday
routes through broad prefixes such as `/workflows`, which also match those two paths, so each is
withheld by an explicit `deny` constraint on the path suffix. A `deny` overrides any matching `allow`,
which makes it the reliable way to carve an exception out of a prefix grant.

:::warning[The default roles and their constraints are rewritten when the seed content changes]
The seeded authorization defaults are written to Amazon DynamoDB by the AWS CDK deployment. When a release
or a configuration change changes the seed content, such as enabling an add-on that adds constraints or
changing `app.adminUserId`, the deployment replaces the affected stored records in full and re-creates any that were deleted. This is deliberate: read-only role constraints are added and
adjusted between releases, and rewriting is how an existing deployment receives those changes.

The records rewritten are the `admin` and `basicReadOnly` role definitions (ids
`initial_admin_role_creation` and `initial_basicro_role_creation`, including their `mfaRequired`
setting), the `admin` assignments for `app.adminUserId` and `SYSTEM_USER`, and every constraint whose id
begins with `initial_admin_` or `initial_basicro_`.

**A hand-edit to any of those records, including a removed grant or an added attribute, can be replaced
when a release or a configuration change changes the seed.** To customize permissions, create a separate role carrying its own
constraints and assign users to it, rather than modifying a default role or one of its `initial_*`
constraints. Roles, user-role assignments, and constraints created through the web interface, the API, or
the CLI use their own identifiers and are not touched by a deployment. After an upgrade, re-check any edits
made to the seeded `admin` and `basicReadOnly` roles and to the default constraints.
:::

:::note[MFA-aware roles]
Roles can be configured with `mfaRequired: true`. When MFA is required, the role's constraints are only active when the user's session includes a valid MFA claim. If MFA is not present, the role is treated as if it does not exist for that session.

Whether a session carries that claim depends on the deployment. The API Gateway authorizer resolves it through a customizable hook that by default reads the user's Amazon Cognito MFA preference, and the hook resolves to false — leaving every `mfaRequired` role inactive for every user — on a deployment that authenticates with an external OAuth IDP (`app.authProvider.useExternalOAuthIdp`), on a deployment that runs Lambda functions in the VPC (`app.useGlobalVpc.useForAllLambdas`), and on requests authenticated with an API key.

Because the role is treated as absent rather than rejected, this is not visible as a failure: an `allow` constraint in the role never grants access, and a `deny` constraint written there to restrict a grant the user holds through another role does not apply. Using MFA-required roles on such a deployment requires supplying the MFA verification logic in the hook, since identity providers differ in how they assert an MFA factor and VAMS ships no default implementation for a provider other than Amazon Cognito. See [MFA-Aware Roles](../architecture/security.md#mfa-aware-roles) for the full set of conditions, the hook's location, and its contract.

Both seeded default roles are created with `mfaRequired: false`, and the Amazon Cognito user pool offers MFA as an optional second factor rather than requiring it, so the bootstrap administrator named by `app.adminUserId` reaches every administrative route with a password alone. Registering an MFA factor for that account, and moving the administrative permissions to a separate role that sets `mfaRequired` — the seeded roles are rewritten when a release or a configuration change changes them, as described above — are post-deployment steps. A deployment that authenticates with Amazon Cognito reports this posture as a warning while the stack is synthesized. Optional MFA is deliberate, so that each deployment chooses its own MFA policy; the CDK Nag rule that reports a user pool without required MFA (`AwsSolutions-COG2`) is suppressed on the user pool with that reason.
:::

### Constraints

A constraint is a policy rule that defines what a role can do. Each constraint specifies:

-   **Object type** -- The kind of resource the constraint applies to (for example, `asset`, `pipeline`, `database`).
-   **Criteria** -- Conditions that must be met for the constraint to match (for example, `databaseId equals my-project-db`).
-   **Permissions** -- The HTTP methods allowed or denied (`GET`, `PUT`, `POST`, `DELETE`).
-   **Permission type** -- Whether the constraint is an `allow` or `deny` rule.

Constraints use `criteriaAnd` (all conditions must match) and `criteriaOr` (at least one condition must match) to build complex matching rules. When a constraint defines both, they combine within the same rule: access matches only if **all** `criteriaAnd` conditions are true **and at least one** `criteriaOr` condition is true.

:::warning[Constraint management is an administrative operation]
The ability to create, modify, or delete constraints is itself a privileged capability. Constraint management routes (`/auth/constraints`, `/auth/constraints/{constraintId}`, and `/auth/constraintsTemplateImport`) are gated at Tier 1 by the `api` object type and, in the default deployment, are granted only to the `admin` role.

A role that can manage constraints can grant itself or others access to any resource in VAMS — for example, by creating an `allow` constraint with a broad `databaseId contains .*` rule. This is equivalent to granting AWS Identity and Access Management (IAM) policy-editing permissions: the holder effectively controls all authorization decisions. Constraints are configuration objects and do not have their own per-object (Tier 2) restrictions.

Only grant access to the constraint management routes to fully trusted administrators. Do not delegate `api` access to `/auth/constraints` (or the constraint web route `/auth/constraints`) to roles intended for general or untrusted users. Treat any change to who can manage constraints as a privileged administrative change and review it accordingly.
:::

## Casbin policy model

VAMS stores its authorization policy in Amazon DynamoDB and uses the Casbin engine to make enforcement decisions at runtime. The policy model defines four components:

-   **Request definition** -- Each authorization request contains a subject (user), an object (the resource being accessed), and an action (the HTTP method).
-   **Policy definition** -- Each policy rule contains a subject pattern, an object matching rule, an action, and an effect (`allow` or `deny`).
-   **Role definition** -- Users are grouped into roles using a role inheritance model.
-   **Policy effect** -- The critical evaluation rule: **at least one allow must match, AND no deny can match.** This means deny rules always take precedence over allow rules, similar to AWS Identity and Access Management (IAM) policy evaluation.

The matchers component evaluates whether the requesting user belongs to the policy's role, whether the object matches the policy's rule expression, and whether the action matches.

Every rule VAMS generates from a constraint first requires the object to be of the constraint's object type, so a check evaluates only the rules for the requested object's type; rules for other types cannot match it and are not evaluated. A deployment's constraints on one object type therefore do not add to the cost of checks on another.

### How a query across a database is authorized

When a request covers every asset in one database, VAMS classifies the database for the caller from their asset read rules. If every asset is allowed, archived assets included, one database-level filter is enough. If none is allowed, the database is excluded. If only some are allowed, or VAMS cannot tell, each asset is checked individually, and that check is the authoritative one. This applies to the `asset` object type.

## Object types and constraint fields

Each object type supports specific constraint fields that can be used in criteria conditions.

| Object Type            | Constraint Fields                                                       | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| ---------------------- | ----------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `api`                  | `route__path`                                                           | Backend API route paths.                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| `web`                  | `route__path`                                                           | Frontend UI page routes.                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| `database`             | `databaseId`                                                            | Database entity operations.                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| `asset`                | `databaseId`, `assetName`, `assetType`, `tags`                          | Asset entity operations (includes file operations).                                                                                                                                                                                                                                                                                                                                                                                                                               |
| `pipeline`             | `databaseId`, `pipelineId`, `pipelineExecutionType`, `category`, `name` | Pipeline management and execution (includes pipeline templates and tag schemas).                                                                                                                                                                                                                                                                                                                                                                                                  |
| `workflow`             | `databaseId`, `workflowId`, `category`, `name`                          | Workflow management, triggers, and execution.                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| `metadataSchema`       | `databaseId`, `metadataSchemaName`, `metadataSchemaEntityType`          | Metadata schema management.                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| `tag`                  | `tagName`, `databaseId`                                                 | Tag CRUD operations.                                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| `tagType`              | `tagTypeName`, `databaseId`                                             | Tag type CRUD operations.                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| `role`                 | `roleName`                                                              | Role management.                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| `userRole`             | `roleName`, `userId`                                                    | User-to-role assignment management.                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| `complianceSchema`     | `databaseId`, `complianceSchemaName`                                    | Compliance schema management and the schema named in a binding. `databaseId` is the schema's scope: a database ID, or `GLOBAL`.                                                                                                                                                                                                                                                                                                                                                   |
| `complianceBinding`    | `databaseId`                                                            | Binding (`PUT`) and unbinding (`DELETE`) compliance schemas in a database.                                                                                                                                                                                                                                                                                                                                                                                                        |
| `complianceEvaluation` | `databaseId`, `complianceState`                                         | Compliance evaluation, quarantine, and audit operations. `complianceState` is set only on the quarantine listing and actions and on one asset's state read (`GET /compliance/state/{databaseId}/{assetId}`); the other compliance routes decide with it empty.                                                                                                                                                                                                                    |
| `complianceCascade`    | `databaseId`, `cascadeId`                                               | Cascade approval and execution operations. `databaseId` is the database of the cascade's parent asset.                                                                                                                                                                                                                                                                                                                                                                            |
| `auditLog`             | `auditLogGroup`                                                         | Reading, searching and managing records of one audit log group. `auditLogGroup` is the group key, matched with the usual operators, so a group added later needs no change. Held by the seeded `admin` role only; every other role is denied until a constraint names it.                                                                                                                                                                                                         |
| `bucket`               | `bucketId`, `bucketName`, `bucketRegion`, `source`                      | An asset bucket registration (one bucket and prefix). Checked on `GET /buckets` (each listed row), on the bucket a database is created on or moved to (`GET`), and on the run-time registration routes (`POST` to register, `GET` to read, `PUT` to change, validate or read the access policy, `DELETE` to delete). Never checked on asset or file operations. `source` is `static` for a bucket from the deployment configuration and `runtime` for one registered at run time. |
| `job`                  | `databaseId`, `jobId`, `jobKind`, `jobAssetId`, `jobOwnerUserId`        | A job of the core Jobs framework. Checked on the shared view (`GET /jobs/all-users`) only; a user's own jobs are decided by the `/jobs` route and the owner binding. Seeded for the `admin` role (GET) and shipped in the Download as Zip templates.                                                                                                                                                                                                                              |

:::info[Compliance object types]
The default admin role includes constraints for all four compliance object types with `contains .*` (match all) criteria. A constraint with no `databaseId` criterion matches every scope, so a compliance role stored before `complianceSchema` and `complianceCascade` gained `databaseId` keeps its earlier reach until it is re-imported from the current templates. For non-admin roles, use the `compliance-admin`, `compliance-readonly` or `compliance-global-admin` permission templates for quick setup (the `database-admin` and `database-user` templates also include compliance for their database); see [Compliance](compliance.md#authorization-model).
:::

This object-type and field matrix — along with the criteria operators, the permissions, and the permission types — is served by the `GET /auth/constraints/permissionObjects` API and is the authoritative source the constraint editor and CLI use. Constraints are validated against it: a criterion whose field is not valid for its object type is rejected at create/update time and ignored during authorization evaluation.

### Extension object types

A deployment can register more object types for the entities its own extensions add, with their constraint fields, in the add-on or fork constants files (see [Extending VAMS in a Fork](../developer/customizing-vams.md#permission-object-types)). A registered type appears in the matrix above, in the constraint editor and in the `permissionObjects` response, and its constraints are validated and evaluated like those of a core type. An add-on's types appear only while the deployment enables the add-on, and a type of an optional add-on feature only while that feature is on as well: otherwise the editor does not offer them and a new constraint naming one is refused, while a constraint stored earlier is kept, shown with its type as not offered on this deployment, and evaluated again once the add-on or feature is enabled. **A registered type grants nothing by default.** The seeded constraints cover only the core types and the offered types of an enabled add-on that seeds its own, so no role, the `admin` role included, can act on an entity of any other registered type until a constraint on that type allows it.

## Constraint criteria operators

Criteria conditions use operators to match field values. The pattern-matching operators compare one string using a regular expression; the membership operators test a list. Criteria values are auto-escaped before being passed to the Casbin policy engine.

| Operator           | Behavior                                                                     | Internal Pattern                   | Example                              |
| ------------------ | ---------------------------------------------------------------------------- | ---------------------------------- | ------------------------------------ |
| `equals`           | Exact match.                                                                 | `regexMatch(^value\Z)`             | `databaseId equals my-project-db`    |
| `contains`         | Value appears anywhere in the field.                                         | `regexMatch((?s:.*)value(?s:.*))`  | `assetName contains draft`           |
| `does_not_contain` | Value does not appear in the field.                                          | `!regexMatch((?s:.*)value(?s:.*))` | `assetName does_not_contain scratch` |
| `starts_with`      | Field begins with the value.                                                 | `regexMatch(^value.*)`             | `databaseId starts_with team-alpha-` |
| `ends_with`        | Field ends with the value.                                                   | `regexMatch((?s:.*)value\Z)`       | `assetName ends_with .e57`           |
| `is_one_of`        | List contains the value (a substring test on a single-string field).         | `value in r.obj.field`             | `tags is_one_of locked`              |
| `is_not_one_of`    | List does not contain the value (a substring test on a single-string field). | `!(value in r.obj.field)`          | `tags is_not_one_of published`       |

:::note[Match the operator to the field]
Every field holds a single string except `tags`, which holds a list. Use the membership operators for `tags` and the pattern-matching operators for everything else — a constraint that pairs a pattern-matching operator with `tags` is rejected when it is saved.

The reverse pairing is accepted when it is saved, but a membership operator on a single-string field evaluates as a substring test: `databaseId is_one_of prod` also matches `preprod` and `prod-archive`. Narrow a single-string field with `equals` or `starts_with`, and list several allowed values as separate `criteriaOr` conditions.

The terminal anchor is `\Z` rather than `$`, and the generated wildcards span newlines, so a value's leading or trailing whitespace cannot satisfy a constraint written without it. The wildcards are scoped groups, which keeps a `.` inside your own value matching a single character rather than crossing lines.
:::

:::tip[Wildcard matching]
Since operators use regex internally, you can use patterns like `.*` for broad matching. For example, `databaseId contains .*` matches any database. However, prefer specific values over wildcards to follow the principle of least privilege.
:::

## The GLOBAL keyword

Pipelines, workflows, and metadata schemas support a special `GLOBAL` keyword for their `databaseId` field. GLOBAL entities are not tied to any specific database and are available across all databases.

When granting access to GLOBAL resources, always use the `equals` operator with the value `GLOBAL`. Do not use a wildcard pattern, as this could inadvertently grant access to resources in other databases.

```json
{
    "criteriaAnd": [{ "field": "databaseId", "operator": "equals", "value": "GLOBAL" }]
}
```

For roles scoped to a specific database, you typically need two constraints per entity type (pipeline, workflow, metadataSchema) -- one for the specific database and one for `GLOBAL` -- to ensure users can access both database-specific and shared resources.

### Scoping tag management to a database

Tags and tag types can be global (available in every database) or scoped to a single database, and the `tag` and `tagType` object types support a `databaseId` constraint field. A role granted `tag`/`tagType` write actions (`PUT`, `POST`, `DELETE`) constrained to a `databaseId` can create, update, and delete tags and tag types scoped to that database, while read access can stay unconstrained so the role sees every tag.

Global tags and tag types (those with no database scope, or `databaseId` equal to `GLOBAL`) require an unconstrained tag or tag type write permission to manage. The `database-tag-admin` permission template combines unconstrained read access with database-scoped write access for this pattern. For the constraint-by-constraint breakdown, see [Developer Guide: Permissions](../developer/permissions.md#database-tag-admin).

:::note[Constraint JSON comes in two shapes]
Permission templates express each `groupPermissions` entry with `action` and `type`. The constraint creation API takes the same criteria but expects `permission`, `permissionType`, and a `groupId` on each entry, plus a top-level `identifier`. See [Developer Guide: Permissions](../developer/permissions.md#template-json-format) for both shapes side by side.
:::

## Allow and deny effects

### Allow rules

Allow rules grant access to specific operations. At least one allow rule must match for the operation to proceed. If no allow rules match, the operation is denied by default (implicit deny).

### Deny rules

Deny rules explicitly block specific operations. A single matching deny rule overrides all allow rules for that operation. Deny rules are typically used to create exceptions within broad allow policies.

A common example denies `PUT`, `POST`, and `DELETE` on the `asset` object type wherever the asset's tag list includes `locked`. Write operations on such an asset are then blocked regardless of any other allow rule, while users can still view (`GET`) it. `tags` holds a list, so the criterion uses the membership operator `is_one_of` — the shipped `deny-tagged-assets` permission template applies the same rule with a variable tag value. For the constraint JSON, see [Developer Guide: Permissions](../developer/permissions.md#deny-by-tag).

## Archived records

Archiving an asset and deleting a database keep the record, stored under the id `<databaseId>#deleted` (for example `building-scans#deleted`). An archived asset or archived database record is allowed only when it passes on both forms of that id: the stored `<databaseId>#deleted` and the database id `<databaseId>`.

-   A deny on a database (for example `databaseId equals building-scans`) also applies to that database's archived assets and to its archived database record.
-   An allow written only as `databaseId equals building-scans` does not reach archived records. To grant them, the constraint must also name the stored id, for example with `criteriaOr`: `databaseId equals building-scans` OR `databaseId equals building-scans#deleted`. The `database-admin` template does this; the `database-user` and `database-readonly` templates do not, so their roles neither see nor act on archived records.
-   A rule written against the stored id matches archived records. For example, a deny with `databaseId contains #deleted` hides every archived record from the role.
-   A `starts_with` or `contains` criterion that matches both forms (such as `databaseId contains .*` in the `global-readonly` template) reaches archived records without naming the suffix.
-   The compliance records of an archived asset (its state, evaluations, quarantine, cascades and audit entries) are decided on the asset's stored id as well, on the compliance object types, and, for a user with asset rules, only where the user may also read the archived asset itself, so a rule that hides archived assets hides their compliance records too. The `database-admin` template names both ids on its compliance constraints too; see [Compliance: Archived assets](compliance.md#archived-assets).

Search results follow the same rule: an archived asset, and a file of an archived asset, are checked on the archived record, and a file of a live asset, archived or not, is checked on the live asset, as in the asset's file listing.

## Common role patterns

For detailed constraint tables, JSON examples, and design rationale for common roles (Database Admin, Database User, Database Read-Only, Global Read-Only, Database Tag Admin, Compliance Administrator, Compliance Read-Only, Compliance Global Administrator, Multi-Database Access, and Deny by Tag), see [Developer Guide: Permissions](../developer/permissions.md).

:::warning[Archive versus permanent delete]
The Database User role demonstrates a key pattern: the `asset` entity constraint grants DELETE (needed for archive operations), and an `api` route constraint allows DELETE only on the two archive routes. It matches a path that starts with `/database/`, contains `/assets/` and ends with `/archiveAsset` or `/archiveFile`, so permanent delete paths (`deleteAsset`, `deleteFile`) are refused at Tier 1 while soft delete is allowed at Tier 2.

A route path carries ids and names that callers and administrators choose (asset ids, database, role and user names). Match each route by whole path segments: `equals`, `starts_with` on a prefix, and `ends_with` on the route's last segment with its leading `/`. Never match a route with `contains` on a word that a caller-chosen id or name can carry.
:::

## Common pitfalls

:::warning[Incomplete constraint matrix]
A common mistake is creating a `database` constraint and assuming it automatically restricts all resources within that database. The `database` object type only controls the database entity itself. You must create separate constraints for `asset`, `pipeline`, `workflow`, and `metadataSchema` to restrict resources within the database. See the [Developer Guide: Permissions](../developer/permissions.md) for complete constraint matrices.
:::

**Additional pitfalls to avoid:**

-   **Missing API route constraints** -- Without Tier 1 `api` constraints, the user cannot call any endpoints, even if Tier 2 data constraints exist.
-   **Missing database read for a database's listings** -- Listing a database's assets, metadata schemas, pipelines or workflows also needs `GET` on that `database`, so a role with `asset`, `metadataSchema`, `pipeline` or `workflow` rights and no `database` constraint is refused with `403` on those listings. See [Listings scoped to one database](#listings-scoped-to-one-database).
-   **Missing the database route for a database's assets page** -- The web application's assets page of a database (the Search view and the Asset list view) reads `GET /database/{databaseId}` and shows "This database does not exist or your role cannot read it." in place of the assets when that read answers `403` or `404`. The page lists from `GET /database/{databaseId}/assets` (the Asset list view) or `POST /search` (the Search view, when OpenSearch is enabled). A role that holds the listing route but not `GET /database/{databaseId}` (for example a Tier 1 rule `route__path starts_with /database/<databaseId>/`, with the trailing slash) therefore sees that message. Grant `GET /database/{databaseId}` with the listing route, as the shipped Database Admin, Database User, Database Read-Only and Global Read-Only templates do with `route__path starts_with /database`.
-   **Missing web route constraints** -- Without `web` constraints, the UI hides pages from the user (though API access still works if configured).
-   **Using `criteriaAnd` for multiple databases** -- If you need access to multiple databases, use `criteriaOr` (not `criteriaAnd`). A single entity can only have one `databaseId`, so multiple `equals` conditions in `criteriaAnd` will never match simultaneously.
-   **Forgetting non-mutating POST routes for read-only roles** -- Routes like `/search` and `/auth/routes` use POST but do not modify data. Read-only roles must allow POST on these specific paths for the UI to function.
-   **Using wildcards for GLOBAL access** -- When granting access to GLOBAL resources, use `databaseId equals GLOBAL` (not `databaseId contains .*`). A wildcard inadvertently matches all databases.
-   **Missing compliance object types** -- Granting `/compliance` API routes alone is insufficient. Users also need `complianceSchema`, `complianceBinding`, `complianceEvaluation`, or `complianceCascade` object type constraints at Tier 2 to access specific resources. Use the `compliance-admin`, `compliance-readonly` or `compliance-global-admin` templates for correct setup.
-   **Granting a route prefix where one route is meant** -- `route__path starts_with /database` grants Tier 1 access to the database list and to every route below it, such as the asset and file routes (`/database/{databaseId}/assets`, ...). To grant one route, use `equals` with its exact path, as the Compliance Admin template does for the database list (`route__path equals /database`).

## Permission templates

VAMS provides pre-built JSON templates for common permission profiles (Database Admin, Database User, Database Read-Only, Database Tag Admin, Global Read-Only, Deny Tagged Asset Editing, Compliance Admin, Compliance Readonly, Compliance Global Admin, and Audit Reader); an add-on can ship templates of its own, listed on its page. Templates automate the creation of the full constraint matrix and support variable substitution for database-scoped roles.

For the complete list of templates, JSON format details, and instructions on applying templates via the CLI or API, see [Developer Guide: Permissions](../developer/permissions.md#permission-templates).

## Web route reference

The following web routes can be checked via the `web` object type with the `route__path` field. Requests for these routes are made through the `POST /auth/routes` API. These control front-end navigation visibility only and do not impact API data access.

| Route Path                                                           | Page                                  |
| -------------------------------------------------------------------- | ------------------------------------- |
| `*`                                                                  | Page not found (always allowed)       |
| `/`                                                                  | Default landing page (always allowed) |
| `/assetIngestion`                                                    | Asset ingestion                       |
| `/assets`                                                            | Assets listing                        |
| `/auth/api-keys`                                                     | API key management                    |
| `/auth/cognitousers`                                                 | Amazon Cognito user management        |
| `/auth/constraints`                                                  | Constraint management                 |
| `/auth/roles`                                                        | Role management                       |
| `/auth/tags`                                                         | Tag management                        |
| `/auth/tags/:databaseId`                                             | Tag management (database-scoped)      |
| `/auth/userroles`                                                    | User-role assignment                  |
| `/buckets`                                                           | Bucket Management                     |
| `/databases`                                                         | Database listing                      |
| `/databases/:databaseId/assets`                                      | Database assets listing               |
| `/databases/:databaseId/assets/:assetId`                             | Asset detail (database-scoped)        |
| `/databases/:databaseId/assets/:assetId/download`                    | Asset download                        |
| `/databases/:databaseId/assets/:assetId/file`                        | File viewer                           |
| `/databases/:databaseId/assets/:assetId/file/*`                      | File viewer (nested path)             |
| `/databases/:databaseId/assets/:assetId/uploads`                     | Modify asset uploads                  |
| `/databases/:databaseId/pipelines`                                   | Database pipelines                    |
| `/databases/:databaseId/pipelines/:pipelineId`                       | Pipeline detail                       |
| `/databases/:databaseId/pipelines/:pipelineId/templates`             | Pipeline templates listing            |
| `/databases/:databaseId/pipelines/:pipelineId/templates/:templateId` | Template detail                       |
| `/databases/:databaseId/pipelines/:pipelineId/templates/create`      | Create pipeline template              |
| `/databases/:databaseId/pipelines/create`                            | Create pipeline                       |
| `/databases/:databaseId/workflows`                                   | Database workflows                    |
| `/databases/:databaseId/workflows/:workflowId`                       | Workflow detail                       |
| `/databases/:databaseId/workflows/:workflowId/triggers`              | Workflow triggers                     |
| `/databases/:databaseId/workflows/create`                            | Create workflow                       |
| `/executions`                                                        | Executions listing                    |
| `/executions/:executionId`                                           | Execution detail                      |
| `/metadataschema`                                                    | Metadata schema listing               |
| `/metadataschema/:databaseId`                                        | Database metadata schemas             |
| `/pipelines`                                                         | Pipeline listing                      |
| `/search`                                                            | Search page                           |
| `/search/:databaseId/assets`                                         | Database-scoped search                |
| `/upload`                                                            | Upload page                           |
| `/upload/:databaseId`                                                | Database-scoped upload                |
| `/workflows`                                                         | Workflow listing                      |
| `/workflows/create`                                                  | Create workflow                       |
| `/compliance/schemas`                                                | Compliance schema listing             |
| `/compliance/quarantine`                                             | Quarantined assets listing            |
| `/compliance/cascades`                                               | Cascade approval queue                |
| `/compliance/audit`                                                  | Compliance audit log                  |
| `/databases/:databaseId/compliance`                                  | Database compliance overview          |

## API route reference

The following API routes are registered in the API Gateway. Each route uses the `api` object type with the `route__path` field for Tier 1 authorization. The table also shows which data object types are checked at Tier 2 for each route.

:::note
Routes marked "No auth checks" bypass Tier 1 and Tier 2 authorization. Routes marked "API-level only" check Tier 1 but do not perform Tier 2 data entity checks.
:::

### Configuration and authentication routes

| Route                         | Methods   | Tier 2 Object Type                                                |
| ----------------------------- | --------- | ----------------------------------------------------------------- |
| `/api/amplify-config`         | GET       | No auth checks                                                    |
| `/api/version`                | GET       | No auth checks                                                    |
| `/secure-config`              | GET       | No Tier 2 checks (requires authentication header)                 |
| `/auth/routes`                | POST      | No Tier 1 checks (POST is non-mutating, retrieves allowed routes) |
| `/auth/routes/api`            | GET       | API-level only                                                    |
| `/auth/routes/api/allowed`    | GET       | API-level only                                                    |
| `/auth/loginProfile/{userId}` | GET, POST | API-level only                                                    |

### Database routes

| Route                              | Methods                | Tier 2 Object Type                                                                                                                    | Tier 2 Fields                                                  |
| ---------------------------------- | ---------------------- | ------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------- |
| `/database`                        | GET                    | `database`                                                                                                                            | `databaseId`                                                   |
| `/database`                        | POST                   | `database`; `bucket` (`GET`) on `defaultBucketId`                                                                                     | `databaseId`; bucket fields                                    |
| `/database/{databaseId}`           | GET, PUT, DELETE       | `database`; on a PUT that moves the database, `bucket` (`GET`) on the new `defaultBucketId`                                           | `databaseId`; bucket fields                                    |
| `/buckets`                         | GET                    | `bucket` (`GET`, per listed row)                                                                                                      | `bucketId`, `bucketName`, `bucketRegion`, `source`             |
| `/buckets/register`                | POST                   | `bucket` (`POST` on the requested location; to bring a registration back, `GET` and `PUT` on each stored row); `database` (see below) | `bucketName`, `bucketRegion`, `source` `runtime`; `databaseId` |
| `/buckets/{bucketId}`              | GET                    | `bucket` (`GET`)                                                                                                                      | `bucketId`, `bucketName`, `bucketRegion`, `source`             |
| `/buckets/{bucketId}`              | PUT                    | `bucket` (`GET` and `PUT`, on every row of the location); `database` (see below)                                                      | bucket fields; `databaseId`                                    |
| `/buckets/{bucketId}`              | DELETE                 | `bucket` (`GET` and `DELETE`, on every row of the location)                                                                           | bucket fields                                                  |
| `/buckets/{bucketId}/validate`     | POST                   | `bucket` (`GET` and `PUT`)                                                                                                            | bucket fields                                                  |
| `/buckets/{bucketId}/accessPolicy` | GET                    | `bucket` (`GET` and `PUT`)                                                                                                            | bucket fields                                                  |
| `/database/{databaseId}/metadata`  | GET, POST, PUT, DELETE | `database`                                                                                                                            | `databaseId`                                                   |

`/buckets` is gated twice. The route grant is scoped to administrators: the `database-admin`
template and the seeded default administrator role include it, while the `database-user`,
`database-readonly` and `global-readonly` templates and the seeded default read-only role do not.
The `database-admin` template grants the `/buckets` routes for `GET` only, with the `/buckets` web route,
so a role built from it opens the Bucket Management page read-only: it lists the registrations and reads
each one, and with run-time registration on **Register bucket** is greyed with its reason and no row action
is offered. Registering, changing, validating or deleting a bucket is left to the seeded `admin` role or a
role that holds the grants in the table below.
Each registered bucket is then listed only when the role may `GET` it through a `bucket` constraint,
so a role can be limited to its own team's buckets, for example with `bucketName` `starts_with`
`team-a-`. A role without a `bucket` constraint lists no bucket. A listed row names its fallback database
(`defaultSyncDatabaseId`) only when the role may `GET` that `database`, and answers `null` otherwise; the
same holds for the `/buckets/{bucketId}` answers. These are advisory decisions, one per distinct database of a
page, and a refusal is written as a probe-marked denial, as for the row's `permissions`.

Choosing a database's bucket is checked the same way: `POST /database` needs `GET` on the
`defaultBucketId` it names, and `PUT /database/{databaseId}` needs it when the update moves the
database to another bucket (the bucket the database already uses is not checked again, because the
edit form sends it with every save). An unknown, retired or unreadable bucket ID gets the same `400`.
The seeded `admin` role, the seeded read-only role and every shipped permission template read every
bucket, so shipped roles keep what they had. The web application reads the route in one place, the
default-bucket selector on the database create and edit form, and shows only what the API returned.

Registering or changing a bucket at run time (`POST /buckets/register`, `PUT /buckets/{bucketId}`, with
`app.assetBuckets.runtimeRegistration.enabled`) also decides on `database` objects, because bucket sync later
acts on what the registration names. Turning `autoCreateDatabases` on needs `POST` on a `database` object with an
empty `databaseId`, which stands for any new database, so only a create grant that no database constraint narrows
allows it. The fallback database (`defaultSyncDatabaseId`) needs `GET` on it and an asset `PUT` there when it is a
database on the registration, and the same `POST` on any new database when it names no database the role may read
(bucket sync then creates a database from that name; a missing and an unreadable database get the same answer). A
database the role may read that is on another bucket is refused. See
[Databases API](../api/databases.md#register-a-bucket-at-run-time).

The `/buckets/register` and `/buckets/{bucketId}` routes are deployed only with run-time registration on. The
web application's Bucket Management page needs the `/buckets` web route; it shows each control only when the
row's `permissions` answer from the API allows it. A role that administers the buckets of one team, for example
those whose names start with `team-a-`, needs:

| Object type | Criterion                               | Permissions            |
| ----------- | --------------------------------------- | ---------------------- |
| `api`       | `route__path` `starts_with` `/buckets`  | GET, POST, PUT, DELETE |
| `web`       | `route__path` `equals` `/buckets`       | GET                    |
| `bucket`    | `bucketName` `starts_with` `team-a-`    | GET, POST, PUT, DELETE |
| `database`  | `databaseId` `equals` `<team database>` | GET                    |

Every registration names a fallback database, and a new registration can only name the base of a database
bucket sync creates, so registering also needs `POST` on any new `database`: a `database` constraint that
allows `POST` with a criterion that matches every `databaseId`, the empty one included (such as `contains` `.*`,
as the seeded `admin` role has). The `database` `GET` row lets the role see and name the team's database as the
fallback database of a registration it is on. Without the `POST` the role can read, change, validate,
enable, disable and delete the team's registrations, but not register new ones or turn `autoCreateDatabases` on.

### Listings scoped to one database

`GET /database/{databaseId}/assets`, `GET /metadataschema` with a `databaseId` (with or without
`metadataEntityType`), `GET /database/{databaseId}/pipelines` and `GET /database/{databaseId}/workflows`
also need Tier 2 `GET` on the named `database`. It is decided on the `databaseId` before the listing reads
anything, so a caller who may not read the database and an ID that names no database both get the same
`403`. `GLOBAL` names the global metadata schemas, pipelines and workflows rather than a database, and is
not checked. Each item in the page is then checked on its own object type, as the tables below show.
Every shipped permission template grants `GET` on the databases whose listings its roles use. A custom
role needs a `database` constraint with `GET` on each database whose assets, metadata schemas, pipelines
or workflows it lists.

### Asset routes

| Route                                                    | Methods                | Tier 2 Object Type                        | Tier 2 Fields                                                     |
| -------------------------------------------------------- | ---------------------- | ----------------------------------------- | ----------------------------------------------------------------- |
| `/assets`                                                | GET                    | `asset`                                   | `assetName`, `databaseId`, `assetType`, `tags`                    |
| `/assets`                                                | POST                   | `asset`                                   | `assetName`, `databaseId`, `tags`                                 |
| `/database/{databaseId}/assets`                          | GET                    | `database` (`GET`), then `asset` per item | `databaseId`; then `assetName`, `databaseId`, `assetType`, `tags` |
| `/database/{databaseId}/assets/{assetId}`                | GET, PUT               | `asset`                                   | `assetName`, `databaseId`, `assetType`, `tags`                    |
| `/database/{databaseId}/assets/{assetId}/archiveAsset`   | DELETE                 | `asset`                                   | `assetName`, `databaseId`, `assetType`, `tags`                    |
| `/database/{databaseId}/assets/{assetId}/deleteAsset`    | DELETE                 | `asset`                                   | `assetName`, `databaseId`, `assetType`, `tags`                    |
| `/database/{databaseId}/assets/{assetId}/unarchiveAsset` | PUT                    | `asset`                                   | `assetName`, `databaseId`, `assetType`, `tags`                    |
| `/database/{databaseId}/assets/{assetId}/metadata`       | GET, POST, PUT, DELETE | `asset`                                   | `assetName`, `databaseId`, `assetType`, `tags`                    |
| `/database/{databaseId}/assets/{assetId}/metadata/file`  | GET, POST, PUT, DELETE | `asset`                                   | `assetName`, `databaseId`, `assetType`, `tags`                    |
| `/database/{databaseId}/assets/{assetId}/assetHistory`   | GET                    | `asset`                                   | `assetName`, `databaseId`, `assetType`, `tags`                    |

### Asset file routes

| Route                                                                            | Methods   | Tier 2 Object Type | Tier 2 Fields                                  |
| -------------------------------------------------------------------------------- | --------- | ------------------ | ---------------------------------------------- |
| `/database/{databaseId}/assets/{assetId}/listFiles`                              | GET       | `asset`            | `assetName`, `databaseId`, `assetType`, `tags` |
| `/database/{databaseId}/assets/{assetId}/fileInfo`                               | GET       | `asset`            | `assetName`, `databaseId`, `assetType`, `tags` |
| `/database/{databaseId}/assets/{assetId}/moveFile`                               | POST      | `asset`            | `assetName`, `databaseId`, `assetType`, `tags` |
| `/database/{databaseId}/assets/{assetId}/copyFile`                               | POST      | `asset`            | `assetName`, `databaseId`, `assetType`, `tags` |
| `/database/{databaseId}/assets/{assetId}/archiveFile`                            | DELETE    | `asset`            | `assetName`, `databaseId`, `assetType`, `tags` |
| `/database/{databaseId}/assets/{assetId}/unarchiveFile`                          | POST      | `asset`            | `assetName`, `databaseId`, `assetType`, `tags` |
| `/database/{databaseId}/assets/{assetId}/deleteFile`                             | DELETE    | `asset`            | `assetName`, `databaseId`, `assetType`, `tags` |
| `/database/{databaseId}/assets/{assetId}/deleteAssetPreview`                     | DELETE    | `asset`            | `assetName`, `databaseId`, `assetType`, `tags` |
| `/database/{databaseId}/assets/{assetId}/deleteAuxiliaryPreviewAssetFiles`       | DELETE    | `asset`            | `assetName`, `databaseId`, `assetType`, `tags` |
| `/database/{databaseId}/assets/{assetId}/createFolder`                           | POST      | `asset`            | `assetName`, `databaseId`, `assetType`, `tags` |
| `/database/{databaseId}/assets/{assetId}/setPrimaryFile`                         | PUT       | `asset`            | `assetName`, `databaseId`, `assetType`, `tags` |
| `/database/{databaseId}/assets/{assetId}/revertFileVersion/{versionId}`          | POST      | `asset`            | `assetName`, `databaseId`, `assetType`, `tags` |
| `/database/{databaseId}/assets/{assetId}/download/stream/{proxy+}`               | GET, HEAD | `asset`            | `assetName`, `databaseId`, `assetType`, `tags` |
| `/database/{databaseId}/assets/{assetId}/auxiliaryPreviewAssets/stream/{proxy+}` | GET, HEAD | `asset`            | `assetName`, `databaseId`, `assetType`, `tags` |
| `/database/{databaseId}/assets/{assetId}/download`                               | POST      | `asset` (`GET`)    | `assetName`, `databaseId`, `assetType`, `tags` |
| `/database/{databaseId}/assets/{assetId}/export`                                 | POST      | `asset`            | `assetName`, `databaseId`, `assetType`, `tags` |

### Download as Zip routes

| Route                                                                  | Methods     | Tier 2 Object Type              | Tier 2 Fields                                  |
| ---------------------------------------------------------------------- | ----------- | ------------------------------- | ---------------------------------------------- |
| `/database/{databaseId}/assets/{assetId}/download/zip`                 | GET, POST   | `asset` (`GET`)                 | `assetName`, `databaseId`, `assetType`, `tags` |
| `/database/{databaseId}/assets/{assetId}/download/zip/{requestId}`     | GET, DELETE | `asset` (`GET`)                 | `assetName`, `databaseId`, `assetType`, `tags` |
| `/database/{databaseId}/assets/{assetId}/download/zip/{requestId}/url` | POST        | `asset` (`GET`)                 | `assetName`, `databaseId`, `assetType`, `tags` |
| `/database/{databaseId}/assets/{assetId}/download/zip-all-users`       | GET         | `asset` (`GET`)                 | `assetName`, `databaseId`, `assetType`, `tags` |
| `/download/zip`                                                        | GET         | `asset` (`GET`, per listed job) | `assetName`, `databaseId`, `assetType`, `tags` |

The routes are registered in every deployment and answer `404` while `app.pipelines.useZipDownloads.enabled` is off. A job belongs to its requester: only the requester cancels or deletes it (`DELETE`). `GET .../download/zip-all-users` is a separate path so that a role can be granted or denied every user's jobs for an asset on its own. Signing another user's finished archive with `POST .../url` also needs the file download route (`POST /database/{databaseId}/assets/{assetId}/download`), as a file download does. See [Zip Downloads API](../api/zip-downloads.md).

### Asset version routes

| Route                                                                              | Methods | Tier 2 Object Type | Tier 2 Fields                                  |
| ---------------------------------------------------------------------------------- | ------- | ------------------ | ---------------------------------------------- |
| `/database/{databaseId}/assets/{assetId}/createVersion`                            | POST    | `asset`            | `assetName`, `databaseId`, `assetType`, `tags` |
| `/database/{databaseId}/assets/{assetId}/revertAssetVersion/{assetVersionId}`      | POST    | `asset`            | `assetName`, `databaseId`, `assetType`, `tags` |
| `/database/{databaseId}/assets/{assetId}/getVersions`                              | GET     | `asset`            | `assetName`, `databaseId`, `assetType`, `tags` |
| `/database/{databaseId}/assets/{assetId}/getVersion/{assetVersionId}`              | GET     | `asset`            | `assetName`, `databaseId`, `assetType`, `tags` |
| `/database/{databaseId}/assets/{assetId}/assetversions/{assetVersionId}`           | PUT     | `asset`            | `assetName`, `databaseId`, `assetType`, `tags` |
| `/database/{databaseId}/assets/{assetId}/assetversions/{assetVersionId}/archive`   | POST    | `asset`            | `assetName`, `databaseId`, `assetType`, `tags` |
| `/database/{databaseId}/assets/{assetId}/assetversions/{assetVersionId}/unarchive` | POST    | `asset`            | `assetName`, `databaseId`, `assetType`, `tags` |

A revert with `revertMetadata` also needs `DELETE` on `/database/{databaseId}/assets/{assetId}/metadata`, and on `/database/{databaseId}/assets/{assetId}/metadata/file` when the version holds files, and `DELETE` on the `asset` object.

### Upload and ingestion routes

| Route                          | Methods | Tier 2 Object Type | Tier 2 Fields                                  |
| ------------------------------ | ------- | ------------------ | ---------------------------------------------- |
| `/uploads`                     | POST    | `asset`            | `assetName`, `assetType`, `databaseId`, `tags` |
| `/uploads/{uploadId}/complete` | POST    | `asset`            | `assetName`, `assetType`, `databaseId`, `tags` |
| `/uploads/{uploadId}`          | GET     | `asset`            | `assetName`, `assetType`, `databaseId`, `tags` |
| `/ingest-asset`                | POST    | `asset`            | `assetName`, `databaseId`                      |

### Asset link routes

| Route                                                 | Methods                | Tier 2 Object Type                | Tier 2 Fields                                  |
| ----------------------------------------------------- | ---------------------- | --------------------------------- | ---------------------------------------------- |
| `/asset-links`                                        | POST                   | `asset` (both from and to assets) | `databaseId`, `assetName`, `assetType`, `tags` |
| `/asset-links/single/{assetLinkId}`                   | GET                    | `asset` (both from and to assets) | `databaseId`, `assetName`, `assetType`, `tags` |
| `/asset-links/{assetLinkId}`                          | PUT                    | `asset` (both from and to assets) | `databaseId`, `assetName`, `assetType`, `tags` |
| `/asset-links/{assetLinkId}`                          | DELETE                 | `asset` (both from and to assets) | `databaseId`, `assetName`, `assetType`, `tags` |
| `/asset-links/{assetLinkId}/metadata`                 | GET, POST, PUT, DELETE | `asset` (both from and to assets) | `databaseId`, `assetName`, `assetType`, `tags` |
| `/database/{databaseId}/assets/{assetId}/asset-links` | GET                    | `asset`                           | `assetName`, `databaseId`, `assetType`, `tags` |

### Comment routes

| Route                                                          | Methods          | Tier 2 Object Type | Tier 2 Fields                                  |
| -------------------------------------------------------------- | ---------------- | ------------------ | ---------------------------------------------- |
| `/comments/database/{databaseId}/assets/{assetId}`             | GET, POST        | `asset`            | `assetName`, `databaseId`, `assetType`, `tags` |
| `/comments/database/{databaseId}/assets/{assetId}/{commentId}` | GET, PUT, DELETE | `asset`            | `assetName`, `databaseId`, `assetType`, `tags` |

### Pipeline and workflow routes

| Route                                                                                            | Methods          | Tier 2 Object Type                                            | Tier 2 Fields                                                                                                                                                                                                                                                                                                                                                                      |
| ------------------------------------------------------------------------------------------------ | ---------------- | ------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `/pipelines`                                                                                     | GET              | `pipeline`                                                    | `databaseId`, `pipelineId`, `pipelineExecutionType`, `category`, `name`                                                                                                                                                                                                                                                                                                            |
| `/database/{databaseId}/pipelines`                                                               | GET              | `database` (`GET`, not on `GLOBAL`), then `pipeline` per item | `databaseId`; then `databaseId`, `pipelineId`, `pipelineExecutionType`, `category`, `name`                                                                                                                                                                                                                                                                                         |
| `/database/{databaseId}/pipelines`                                                               | POST             | `pipeline`                                                    | `databaseId`, `pipelineId`, `pipelineExecutionType`, `category`, `name`                                                                                                                                                                                                                                                                                                            |
| `/database/{databaseId}/pipelines/{pipelineId}`                                                  | GET, PUT, DELETE | `pipeline`                                                    | `databaseId`, `pipelineId`, `pipelineExecutionType`, `category`, `name`                                                                                                                                                                                                                                                                                                            |
| `/database/{databaseId}/pipelines/{pipelineId}/templates`                                        | GET, POST        | `pipeline`                                                    | Enforced against the **owning pipeline** (templates + tag schemas have no separate object type).                                                                                                                                                                                                                                                                                   |
| `/database/{databaseId}/pipelines/{pipelineId}/templates/{templateId}`                           | GET, PUT, DELETE | `pipeline`                                                    | Enforced against the **owning pipeline**.                                                                                                                                                                                                                                                                                                                                          |
| `/database/{databaseId}/pipelines/{pipelineId}/templates/{templateId}/tagSchema`                 | GET, PUT         | `pipeline`                                                    | Enforced against the **owning pipeline**.                                                                                                                                                                                                                                                                                                                                          |
| `/workflows`                                                                                     | GET              | `workflow`                                                    | `databaseId`, `workflowId`, `category`, `name`                                                                                                                                                                                                                                                                                                                                     |
| `/database/{databaseId}/workflows`                                                               | GET              | `database` (`GET`, not on `GLOBAL`), then `workflow` per item | `databaseId`; then `databaseId`, `workflowId`, `category`, `name`                                                                                                                                                                                                                                                                                                                  |
| `/database/{databaseId}/workflows`                                                               | POST             | `workflow`                                                    | `databaseId`, `workflowId`, `category`, `name`                                                                                                                                                                                                                                                                                                                                     |
| `/database/{databaseId}/workflows/{workflowId}`                                                  | GET, PUT, DELETE | `workflow`                                                    | `databaseId`, `workflowId`, `category`, `name`                                                                                                                                                                                                                                                                                                                                     |
| `/database/{databaseId}/workflows/{workflowId}/triggers`                                         | GET              | `workflow`                                                    | Enforced against the **owning workflow**.                                                                                                                                                                                                                                                                                                                                          |
| `/database/{databaseId}/workflows/{workflowId}/triggers/{triggerType}`                           | GET, PUT, DELETE | `workflow`                                                    | Enforced against the **owning workflow**.                                                                                                                                                                                                                                                                                                                                          |
| `/workflows/{workflowDatabaseId}/{workflowId}/execute`                                           | POST             | `workflow`, `pipeline`, `asset`                               | Workflow GET + each referenced pipeline GET + each input asset GET + the output asset POST.                                                                                                                                                                                                                                                                                        |
| `/workflows/executions`                                                                          | GET              | `workflow`, `asset`, `database`                               | Global list; each execution is visible only when the caller can GET its workflow, **every** asset it read, **and** its output asset whenever the run wrote to one. A results-only run has no asset at all, leaving workflow GET as its whole gate. A permanently deleted asset defers to GET on the database it lived in; an archived asset is still authorized on its own record. |
| `/database/{databaseId}/assets/{assetId}/workflows/executions` and `.../executions/{workflowId}` | GET              | `workflow`, `asset`                                           | The asset's own execution history (the asset detail page's Executions tab), optionally narrowed to one workflow. Same per-execution visibility rule as the global list, and it includes runs where the asset is the OUTPUT target.                                                                                                                                                 |
| `/workflows/executions/{executionId}/details`                                                    | GET              | `workflow`, `asset`                                           | Same per-execution visibility check as the global list.                                                                                                                                                                                                                                                                                                                            |
| `/workflows/executions/{executionId}/details/metadata`                                           | GET              | `workflow`, `asset`                                           | One page of one metadata collection of the detail view. Same per-execution visibility check as `.../details`, so a caller who can open the detail view can page its metadata. Grant it wherever `.../details` is granted — a prefix grant on `/workflows` already covers both.                                                                                                     |
| `/workflows/executions/{executionId}/details/files`                                              | GET              | `workflow`, `asset`                                           | One page of one file collection (input or output) of the detail view. Same per-execution visibility check as `.../details`.                                                                                                                                                                                                                                                        |
| `/workflows/executions/{executionId}/details/results`                                            | GET              | `workflow`, `asset`                                           | The run's full result text. Same per-execution visibility check as `.../details`.                                                                                                                                                                                                                                                                                                  |
| `/workflows/executions/{executionId}/logs`                                                       | GET              | `workflow`, `asset`                                           | Detailed execution logs — scope to administrative / operator roles.                                                                                                                                                                                                                                                                                                                |
| `/workflows/executions/{executionId}`                                                            | DELETE           | `workflow`, `asset`                                           | Abort. Optional `?groupId=` aborts every active execution in the group.                                                                                                                                                                                                                                                                                                            |
| `/workflows/executions/{executionId}/rerun`                                                      | POST             | `workflow`, `asset`                                           | Re-run (re-launches with the caller's own permissions).                                                                                                                                                                                                                                                                                                                            |
| `/workflows/executions/{executionId}/permanent`                                                  | DELETE           | `workflow`, `asset`                                           | Permanent delete of the execution's records — **admin-only**; blocked while in progress.                                                                                                                                                                                                                                                                                           |

:::warning[Scope detailed logs and permanent delete to administrators]
The execution **logs** route (`/workflows/executions/{executionId}/logs`) exposes full Amazon CloudWatch execution logs, and the **permanent delete** route (`/workflows/executions/{executionId}/permanent`) removes execution records irreversibly. Grant these two routes only to administrative or operator roles. The shipped non-admin templates authorize the everyday execution routes (execute, list, details, the paged detail metadata and files, the full results, abort, re-run) but withhold `.../logs` and `.../permanent`; only the Database Admin template grants them.
:::

:::note[Grant the paged detail routes wherever details is granted]
`GET /workflows/executions/{executionId}/details/metadata`, `.../details/files` and `.../details/results` are Tier‑1 routes of their own. The first two page the metadata and file collections that `.../details` returns bounded, and the third returns the run's whole result text. A role that can open an execution's detail view but is not authorized on them sees a collection or result flagged as partial with no way to read the rest, so these routes belong together with `.../details` in a grant.

A prefix grant such as `starts_with /workflows` covers all of them, which is how the shipped templates authorize them. An allow list that enumerates execution paths individually needs the three paths added alongside `.../details`, and a `deny` written as a path suffix stays precise enough not to catch them — the administrative denies match `/logs` and `/permanent`.
:::

:::info[Executing is authorized by the route, not by a workflow POST]
Permission to run a workflow comes from Tier 1 on the execute route (`POST /workflows/{workflowDatabaseId}/{workflowId}/execute`). Tier 2 then confirms the caller can **read** what the run touches: `GET` on the workflow, `GET` on each referenced pipeline, and `GET` on each input asset. The output asset is the one object the run writes, so it is authorized with `POST`.

On a `pipeline` or `workflow` object, `POST` means **create** and `PUT` means **modify** — neither is required to execute. A role therefore runs workflows with read-only object access, and granting `POST` on a workflow grants the ability to create workflows. The other execution routes (list, details, abort, re-run) follow the same shape: the Tier‑1 route grants the operation, and Tier‑2 `GET` on the workflow and its assets scopes which executions are reachable.
:::

### Metadata schema routes

| Route                                                      | Methods     | Tier 2 Object Type                                                                                         | Tier 2 Fields                                                                     |
| ---------------------------------------------------------- | ----------- | ---------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------- |
| `/metadataschema`                                          | GET         | `database` (`GET`, when `databaseId` names a database other than `GLOBAL`), then `metadataSchema` per item | `databaseId`; then `databaseId`, `metadataSchemaEntityType`, `metadataSchemaName` |
| `/metadataschema`                                          | POST, PUT   | `metadataSchema`                                                                                           | `databaseId`, `metadataSchemaEntityType`, `metadataSchemaName`                    |
| `/database/{databaseId}/metadataSchema/{metadataSchemaId}` | GET, DELETE | `metadataSchema`                                                                                           | `databaseId`, `metadataSchemaEntityType`, `metadataSchemaName`                    |

### Search route

| Route            | Methods | Tier 2 Object Type  | Tier 2 Fields                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| ---------------- | ------- | ------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `/search`        | GET     | API-level only      | -- (returns the index field mappings only)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| `/search`        | POST    | `database`, `asset` | `databaseId`, `assetName`, `assetType`, `tags`; the query covers only the databases the caller can `GET` as a `database`, and each hit is then checked as an `asset`; a file hit is checked against its parent asset's current record and withheld when that record is not found (POST is non-mutating); totals, aggregations and `aggregationTotal` count only records the caller can open, and are a lower bound (`hits.total.relation` `gte`) when an `asset` rule cannot be expressed as a search filter                                                                                    |
| `/search/simple` | POST    | `database`, `asset` | `databaseId`, `assetName`, `assetType`, `tags`; the query covers only the databases the caller can `GET` as a `database`, and each hit is then checked as an `asset`; a file hit is checked against its parent asset's current record and withheld when that record is not found (POST is non-mutating); the total counts only records the caller can open, as for `/search`                                                                                                                                                                                                                    |
| `/search/nlp`    | POST    | `database`, `asset` | `databaseId`, `assetName`, `assetType`, `tags`; the query covers only the databases the caller can `GET` as a `database`, and each hit is then checked as an `asset`; the total and aggregations count only hits that pass the check, and the total is a lower bound (`hits.total.relation` `gte`) whenever it is above zero, because the vector search is approximate, and also at zero when a result window filled, not every database was searched, or a searched database holds records the caller may not open (POST is non-mutating; the route exists only when vector search is enabled) |

### Subscription routes

| Route                 | Methods     | Tier 2 Object Type              | Tier 2 Fields                                                                         |
| --------------------- | ----------- | ------------------------------- | ------------------------------------------------------------------------------------- |
| `/subscriptions`      | GET         | `asset` (`GET`, per listed row) | `assetName`, `databaseId`, `assetType`, `tags`; lists only the caller's own entries   |
| `/subscriptions`      | POST        | `asset` (`GET`)                 | `assetName`, `databaseId`, `assetType`, `tags`; subscribes the caller only            |
| `/subscriptions`      | PUT, DELETE | -- (refused for every caller)   | --                                                                                    |
| `/check-subscription` | POST        | `asset` (`GET`)                 | `assetName`, `databaseId`, `assetType`, `tags`; checks the caller only (non-mutating) |
| `/unsubscribe`        | DELETE      | `asset` (`GET`)                 | `assetName`, `databaseId`, `assetType`, `tags`; removes the caller's own entry only   |

Every subscription route acts only for the caller, administrators included, and no role or constraint
lets a caller subscribe, list, check, or remove another user. Subscribing and unsubscribing yourself
need the route and `GET` on the asset. `PUT /subscriptions` and `DELETE /subscriptions` return `403` for
every caller once the route is authorized. The read-only roles (the `database-readonly` and
`global-readonly` templates and the seeded `basicReadOnly` role) hold `DELETE /unsubscribe` but no
`POST /subscriptions`, so their users can unsubscribe themselves but cannot subscribe. Because both
routes check `GET` on the asset, users whose role carries the Deny Tagged Asset Editing overlay can
subscribe and unsubscribe themselves on tagged assets they can read.

### Tag and tag type routes

| Route                    | Methods        | Tier 2 Object Type | Tier 2 Fields               |
| ------------------------ | -------------- | ------------------ | --------------------------- |
| `/tags`                  | GET, PUT, POST | `tag`              | `tagName`, `databaseId`     |
| `/tags/{tagId}`          | DELETE         | `tag`              | `tagName`, `databaseId`     |
| `/tag-types`             | GET, PUT, POST | `tagType`          | `tagTypeName`, `databaseId` |
| `/tag-types/{tagTypeId}` | DELETE         | `tagType`          | `tagTypeName`, `databaseId` |

### Role and user role routes

| Route             | Methods                | Tier 2 Object Type | Tier 2 Fields        |
| ----------------- | ---------------------- | ------------------ | -------------------- |
| `/roles`          | GET, PUT, POST         | `role`             | `roleName`           |
| `/roles/{roleId}` | DELETE                 | `role`             | `roleName`           |
| `/user-roles`     | GET, PUT, POST, DELETE | `userRole`         | `roleName`, `userId` |

### Auth and administration routes

| Route                                  | Methods                | Tier 2 Object Type |
| -------------------------------------- | ---------------------- | ------------------ |
| `/auth/constraints`                    | GET                    | API-level only     |
| `/auth/constraints/{constraintId}`     | GET, PUT, POST, DELETE | API-level only     |
| `/auth/constraints/permissionObjects`  | GET                    | API-level only     |
| `/auth/constraintsTemplateImport`      | POST                   | API-level only     |
| `/auth/api-keys`                       | GET, POST              | API-level only     |
| `/auth/api-keys/{apiKeyId}`            | GET, PUT, DELETE       | API-level only     |
| `/auth/user/api-keys`                  | GET, POST              | API-level only     |
| `/auth/user/api-keys/{apiKeyId}`       | GET, PUT, DELETE       | API-level only     |
| `/user/cognito`                        | GET, POST              | API-level only     |
| `/user/cognito/{userId}`               | PUT, DELETE            | API-level only     |
| `/user/cognito/{userId}/resetPassword` | POST                   | API-level only     |

The API key routes also look at how the caller authenticated, after Tier 1 allows the route and whatever the caller's roles grant. A request authenticated with an API key cannot create an API key (`POST`) or change a key's expiration (a `PUT` that sets `expiresAt`) and is answered `403`, so a key cannot mint its successor or extend itself. A request authenticated with a temporary session key cannot create or update any key. Listing, reading and deleting keys, and changing only a key's description or enabled state (deactivation and reactivation), follow the roles; a reactivated key still stops working at its stored expiration. A user signed in through the deployment's identity provider (Amazon Cognito or the external OAuth identity provider) is unaffected. See [API keys](../api/auth.md#api-keys).

### Audit log search routes

| Route                             | Methods     | Tier 2 Object Type                                                              | Tier 2 Fields   |
| --------------------------------- | ----------- | ------------------------------------------------------------------------------- | --------------- |
| `/audit/log-groups`               | GET         | `auditLog` (`GET`, per group; only the groups the caller may read are listed)   | `auditLogGroup` |
| `/audit/queries`                  | POST        | `auditLog` (`GET`, every log group the search names)                            | `auditLogGroup` |
| `/audit/queries/{queryId}`        | GET, DELETE | `auditLog` (`GET`, every log group of the search); the caller's own search only | `auditLogGroup` |
| `/audit/queries/{queryId}/export` | GET         | `auditLog` (`GET`, every log group of the search); the caller's own search only | `auditLogGroup` |

The routes are deployed unless `app.auditLogging.search.enabled` is `false`, as the AWS European Sovereign Cloud template ships it. A named log group that is unknown, not deployed or not allowed refuses the whole request with `403`, and a search that is not the caller's, or whose groups the caller may no longer read, answers `404`. See [Audit Log Search API](../api/audit.md).

### Add-on routes

| Route                       | Methods | Tier 2 Object Type         | Tier 2 Fields                                  |
| --------------------------- | ------- | -------------------------- | ---------------------------------------------- |
| `/addon/physna/viewer`      | GET     | `asset`                    | `assetName`, `databaseId`, `assetType`, `tags` |
| `/addon/miris/asset-status` | GET     | `asset`                    | `assetName`, `databaseId`, `assetType`, `tags` |
| `/addon/miris/viewer-key`   | POST    | `asset` (checked as `GET`) | `assetName`, `databaseId`, `assetType`, `tags` |

#### EDH Workstations routes

The EDH Workstations add-on registers these routes only when `app.addons.useEdhWorkstations.enabled` is `true`; the `/addon/edh/admin/ami-recipes*` routes also need `amiBuilds.enabled`, and the `/addon/edh/containers/*` routes `containers.enabled`. Its four object types are `edhWorkstation`, `edhImage`, `edhCapacityReservation` and `edhContainer`. An `edhImage` route evaluates `edhRecipeId` empty on the image routes, and `edhImageId` and `edhStackName` empty on the AMI recipe routes; [What the fields hold](../developer/addon/edh-workstations/overview.md#what-the-fields-hold) gives each field's value on each route. Each route's responses are in the [Add-on API](../api/addon.md#edh-workstations-add-on).

| Route                                                               | Methods          | Tier 2 Object Type                                                                                                                                                                                                         | Tier 2 Fields                                                              |
| ------------------------------------------------------------------- | ---------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------- |
| `/addon/edh/workstations`                                           | GET, POST        | `edhWorkstation`: `GET` filters the caller's own records; `POST` is checked against the request's image, instance type and the image's OS family, plus `edhCapacityReservation` (`POST`) when the body names a reservation | `edhImageId`, `edhOsFamily`, `edhInstanceType`; `edhCapacityReservationId` |
| `/addon/edh/workstations/{sessionId}`                               | GET, DELETE      | `edhWorkstation` (the method), from the stored record; the caller's own session only                                                                                                                                       | `edhImageId`, `edhOsFamily`, `edhInstanceType`                             |
| `/addon/edh/workstations/{sessionId}/stop`                          | POST             | `edhWorkstation` (`POST`), from the stored record; owner only                                                                                                                                                              | `edhImageId`, `edhOsFamily`, `edhInstanceType`                             |
| `/addon/edh/workstations/{sessionId}/start`                         | POST             | `edhWorkstation` (`POST`), from the stored record; owner only                                                                                                                                                              | `edhImageId`, `edhOsFamily`, `edhInstanceType`                             |
| `/addon/edh/workstations/{sessionId}/renew`                         | POST             | `edhWorkstation` (`POST`), from the stored record; owner only                                                                                                                                                              | `edhImageId`, `edhOsFamily`, `edhInstanceType`                             |
| `/addon/edh/workstations/{sessionId}/connect`                       | GET              | `edhWorkstation` (`GET`), from the stored record; owner only                                                                                                                                                               | `edhImageId`, `edhOsFamily`, `edhInstanceType`                             |
| `/addon/edh/workstations/{sessionId}/os-sign-in`                    | GET              | `edhWorkstation` (`GET`), from the stored record; owner only                                                                                                                                                               | `edhImageId`, `edhOsFamily`, `edhInstanceType`                             |
| `/addon/edh/catalog/images`                                         | GET              | `edhImage` (`GET`, per item)                                                                                                                                                                                               | `edhImageId`, `edhStackName`, `edhOsFamily`                                |
| `/addon/edh/catalog/instance-types`                                 | GET              | API-level only                                                                                                                                                                                                             | --                                                                         |
| `/addon/edh/catalog/lease`                                          | GET              | API-level only                                                                                                                                                                                                             | --                                                                         |
| `/addon/edh/catalog/capacity-reservations`                          | GET              | `edhCapacityReservation` (`GET`, per reservation; `launchAllowed` reports `POST`)                                                                                                                                          | `edhCapacityReservationId`                                                 |
| `/addon/edh/admin/images`                                           | GET              | `edhImage` (`GET`, per item)                                                                                                                                                                                               | `edhImageId`, `edhStackName`, `edhOsFamily`                                |
| `/addon/edh/admin/images/vdi`                                       | POST             | `edhImage` (`POST`), from the request: `edhStackName` is the requested name, `edhImageId` is empty                                                                                                                         | `edhStackName`, `edhOsFamily`                                              |
| `/addon/edh/admin/images/simulation`                                | POST             | `edhImage` (`POST`), from the request: `edhStackName` is the requested name, `edhImageId` is empty                                                                                                                         | `edhStackName`, `edhOsFamily`                                              |
| `/addon/edh/admin/images/vdi/{imageId}`                             | DELETE           | `edhImage` (`DELETE`), from the EDH record                                                                                                                                                                                 | `edhImageId`, `edhStackName`, `edhOsFamily`                                |
| `/addon/edh/admin/images/simulation/{imageId}`                      | DELETE           | `edhImage` (`DELETE`), from the EDH record                                                                                                                                                                                 | `edhImageId`, `edhStackName`, `edhOsFamily`                                |
| `/addon/edh/admin/instances`                                        | GET              | `edhWorkstation` (`GET`, per item)                                                                                                                                                                                         | `edhImageId`, `edhOsFamily`, `edhInstanceType`                             |
| `/addon/edh/admin/instances/stale`                                  | GET              | `edhWorkstation` (`GET`, per item)                                                                                                                                                                                         | `edhImageId`, `edhOsFamily`, `edhInstanceType`                             |
| `/addon/edh/admin/instances/{sessionId}/stop`                       | POST             | `edhWorkstation` (`POST`), from the VAMS record or the EDH record                                                                                                                                                          | `edhImageId`, `edhOsFamily`, `edhInstanceType`                             |
| `/addon/edh/admin/instances/{sessionId}/deactivate`                 | POST             | `edhWorkstation` (`POST`), from the VAMS record or the EDH record                                                                                                                                                          | `edhImageId`, `edhOsFamily`, `edhInstanceType`                             |
| `/addon/edh/admin/capacity`                                         | GET              | API-level only                                                                                                                                                                                                             | --                                                                         |
| `/addon/edh/admin/health`                                           | GET              | API-level only                                                                                                                                                                                                             | --                                                                         |
| `/addon/edh/admin/settings`                                         | GET, PUT         | API-level only                                                                                                                                                                                                             | --                                                                         |
| `/addon/edh/admin/capacity-reservations`                            | GET, POST        | API-level only                                                                                                                                                                                                             | --                                                                         |
| `/addon/edh/admin/capacity-reservations/{capacityReservationId}`    | PUT, DELETE      | API-level only                                                                                                                                                                                                             | --                                                                         |
| `/addon/edh/admin/ami-recipes`                                      | GET, POST        | `edhImage` (`edhRecipeId` = recipe ID; `edhImageId` and `edhStackName` empty): `GET` per item; `POST` from the request, plus `GET` on the source recipe with `duplicateOf`                                                 | `edhRecipeId`, `edhOsFamily`                                               |
| `/addon/edh/admin/ami-recipes/{recipeId}`                           | GET, PUT, DELETE | `edhImage` (the method), from the recipe                                                                                                                                                                                   | `edhRecipeId`, `edhOsFamily`                                               |
| `/addon/edh/admin/ami-recipes/{recipeId}/builds`                    | GET, POST        | `edhImage` (the method), from the recipe                                                                                                                                                                                   | `edhRecipeId`, `edhOsFamily`                                               |
| `/addon/edh/admin/ami-recipes/{recipeId}/builds/{version}`          | DELETE           | `edhImage` (`DELETE`), from the recipe                                                                                                                                                                                     | `edhRecipeId`, `edhOsFamily`                                               |
| `/addon/edh/admin/ami-recipes/{recipeId}/builds/{version}/register` | POST             | `edhImage` (`POST`), from the recipe                                                                                                                                                                                       | `edhRecipeId`, `edhOsFamily`                                               |
| `/addon/edh/containers/catalog`                                     | GET              | `edhContainer` (`GET`, per job definition; queues and clusters are not filtered)                                                                                                                                           | `edhJobDefinition`                                                         |
| `/addon/edh/containers/jobs`                                        | GET, POST        | `edhContainer`: `GET` per listed job; `POST` against the request's job definition                                                                                                                                          | `edhJobDefinition`                                                         |
| `/addon/edh/containers/jobs/{jobId}`                                | DELETE           | `edhContainer` (`DELETE`), from the listed job's definition                                                                                                                                                                | `edhJobDefinition`                                                         |

#### Asset Data Catalog routes

The Asset Data Catalog add-on registers these routes only when `app.addons.useAssetDataCatalog.enabled` is `true`, and it adds no object type. The two job routes (outputs, promote) are registered only while a ROS 2 compute sub-switch is also on. ROS 2 jobs are started, listed, read and cancelled through the core `/jobs` routes as job kinds `addon.assetDataCatalog.ros2.*`: a start needs asset `POST` at the object tier, so a role that may only read the asset cannot start one, and only the user who started a job cancels it. Like a catalog query, a job's outputs are read and promoted only by the user who started it or by a caller who also holds asset `PUT` (update) at the object tier; anyone else gets the `404` of a job that does not exist. Another user's jobs show in `GET /jobs/all-users` to a role with the `job` permission and asset `GET`. The seeded read-only role (its `GET` criterion starts with `/addon/data-catalog/`) reads the outputs of its own jobs and cannot promote; the seeded administrator role reaches every route. A catalog query is a core job too (kind `addon.assetDataCatalog.query`): the two query routes start it (the core jobs service serves them as the kind's create routes, with asset `GET` on an asset query and database `GET` on a database query, then each asset searched classified by its own asset `GET`); `GET /jobs/{jobId}` and `POST /jobs/{jobId}/cancel` read and stop it for its creator only, and it never shows in `GET /jobs/all-users`; the results and resolve routes stay. A start through `POST /jobs` is checked against the add-on query route of its scope as well, so denying that route denies the query on every path. In the same way the core output link of a ROS 2 job (`/jobs/{jobId}/outputs/{outputId}/url`) also needs `GET` on that job's outputs route.

| Route                                                                             | Methods | Tier 2 Object Type                                                                       | Tier 2 Fields                                  |
| --------------------------------------------------------------------------------- | ------- | ---------------------------------------------------------------------------------------- | ---------------------------------------------- |
| `/addon/data-catalog/database/{databaseId}/assets/{assetId}/status`               | GET     | `asset` (`GET`)                                                                          | `assetName`, `databaseId`, `assetType`, `tags` |
| `/addon/data-catalog/database/{databaseId}/assets/{assetId}/schema`               | GET     | `asset` (`GET`)                                                                          | `assetName`, `databaseId`, `assetType`, `tags` |
| `/addon/data-catalog/database/{databaseId}/assets/{assetId}/reprocess`            | POST    | `asset` (`POST`)                                                                         | `assetName`, `databaseId`, `assetType`, `tags` |
| `/addon/data-catalog/database/{databaseId}/schema`                                | GET     | `database` (`GET`), then `asset` (`GET`) per asset counted                               | `databaseId`; the asset fields                 |
| `/addon/data-catalog/database/{databaseId}/assets/{assetId}/queries`              | POST    | `asset` (`GET`), checked by the jobs service                                             | `assetName`, `databaseId`, `assetType`, `tags` |
| `/addon/data-catalog/database/{databaseId}/queries`                               | POST    | `database` (`GET`), checked by the jobs service, then `asset` (`GET`) per asset searched | `databaseId`; the asset fields                 |
| `/addon/data-catalog/queries/{queryId}/results`                                   | GET     | only the creator; a database query's rows re-checked per asset (`GET`) on every page     | the asset fields                               |
| `/addon/data-catalog/queries/{queryId}/resolve`                                   | POST    | `asset` (`GET`) per resolved file                                                        | the asset fields                               |
| `/addon/data-catalog/database/{databaseId}/assets/{assetId}/jobs/{jobId}/outputs` | GET     | `asset` (`GET`), then the job's creator or `asset` (`PUT`)                               | `assetName`, `databaseId`, `assetType`, `tags` |
| `/addon/data-catalog/database/{databaseId}/assets/{assetId}/jobs/{jobId}/promote` | POST    | `asset` (`POST`), then the job's creator or `asset` (`PUT`)                              | `assetName`, `databaseId`, `assetType`, `tags` |

A database aggregate query computes its answer once, from what the caller could read when it started, and keeps it for `query.resultsRetentionDays` days (7 by default). A permission revoked after the start does not change a stored aggregate; rows results are filtered again on every page. The add-on's user guide describes this and the way to shorten the window.

What a deployment seeds for these routes while the add-on is on: the `admin` role reaches every route and
method through its all-paths constraint, with no catalog row. The `basicReadOnly` role gets `GET` on
`/addon/data-catalog/` and `POST` on the asset query, database query and resolve routes, added to its
existing GET and POST api constraints by the deploy that turns the add-on on and removed by the deploy that
turns it off; it cannot reprocess an asset or cancel a query. Every other role reaches no catalog route
until an operator imports `asset-data-catalog-readonly.json` or `asset-data-catalog-user.json` for it.
Turning the Data Catalog capability on for an asset (`assetCapabilities` on asset create or update) also
needs `POST` on the reprocess route, and adding it to a database's default list needs the same route; the
database's allowed list follows the database update permission alone. With the add-on on, the deploy also seeds one constraint of its own for that role, `GET` on `/jobs` and `/jobs/{jobId}` (a catalog query's job), as a new seed item: it is written once, and no other default role or constraint is rewritten.

Routes of other add-ons are listed on each add-on's page.

### Compliance routes

| Route                                                     | Methods          | Tier 2 Object Type                                                                   | Tier 2 Fields                        |
| --------------------------------------------------------- | ---------------- | ------------------------------------------------------------------------------------ | ------------------------------------ |
| `/compliance/schemas`                                     | GET, POST        | `complianceSchema` (`POST`: in the target scope)                                     | `databaseId`, `complianceSchemaName` |
| `/compliance/schemas/{schemaName}`                        | GET, PUT, DELETE | `complianceSchema` (in the schema's scope; a move needs `PUT` in the new one too)    | `databaseId`, `complianceSchemaName` |
| `/compliance/sweep/{schemaName}`                          | POST             | `complianceSchema` (`GET`) + `complianceEvaluation` (`POST`, per bound database)     | `complianceSchemaName`, `databaseId` |
| `/compliance/bind/{databaseId}`                           | GET, PUT, DELETE | `complianceSchema` + `database` (`GET`); `PUT` and `DELETE` also `complianceBinding` | `complianceSchemaName`, `databaseId` |
| `/compliance/bind/{databaseId}/{assetId}`                 | PUT, DELETE      | `complianceBinding` + `complianceSchema` and `asset` (both `GET`)                    | `complianceSchemaName`, `databaseId` |
| `/compliance/evaluate/{databaseId}/{assetId}`             | POST             | `complianceEvaluation` + `complianceSchema` (`GET`, when the body names a schema)    | `databaseId`, `complianceSchemaName` |
| `/compliance/evaluate/{databaseId}`                       | POST             | `complianceEvaluation`                                                               | `databaseId`                         |
| `/compliance/evaluations/{databaseId}/{assetId}`          | GET              | `complianceEvaluation`                                                               | `databaseId`                         |
| `/compliance/state/{databaseId}/{assetId}`                | GET              | `complianceEvaluation`                                                               | `databaseId`, `complianceState`      |
| `/compliance/state/{databaseId}`                          | GET              | `complianceEvaluation`                                                               | `databaseId`                         |
| `/compliance/quarantine`                                  | GET              | `complianceEvaluation`                                                               | `databaseId`, `complianceState`      |
| `/compliance/quarantine/{databaseId}/{assetId}/release`   | POST             | `complianceEvaluation`                                                               | `databaseId`, `complianceState`      |
| `/compliance/quarantine/{databaseId}/{assetId}/exception` | POST, DELETE     | `complianceEvaluation`                                                               | `databaseId`, `complianceState`      |
| `/compliance/cascades`                                    | GET, POST        | `complianceCascade` + `complianceEvaluation` (both in the parent asset's database)   | `cascadeId`, `databaseId`            |
| `/compliance/cascades/{cascadeId}`                        | GET              | `complianceCascade` + `complianceEvaluation`                                         | `cascadeId`, `databaseId`            |
| `/compliance/cascades/{cascadeId}/approve`                | POST             | `complianceCascade` + `complianceEvaluation`                                         | `cascadeId`, `databaseId`            |
| `/compliance/cascades/{cascadeId}/reject`                 | POST             | `complianceCascade` + `complianceEvaluation`                                         | `cascadeId`, `databaseId`            |
| `/compliance/audit/{databaseId}/{assetId}`                | GET              | `complianceEvaluation`                                                               | `databaseId`                         |
| `/compliance/audit`                                       | GET              | `complianceEvaluation`                                                               | `databaseId`                         |

A compliance route that reads or acts on an asset's compliance data (every route above but the schema routes and the database binding) shows it, or acts on it, only where the asset routes would show the asset. It checks the compliance object type the table names and, when the user's permissions have asset rules (any allow or deny constraint on the `asset` object type, in any of the user's roles), also `asset` `GET` on the asset as stored, the check the asset routes make. A user with no asset rule, such as a user holding only the `compliance-global-admin` template, is not asked the `asset` check. So a deny that hides an asset from the asset routes, such as a `GET` deny on a tag, hides its compliance data too. The rule looks at all the user's roles together: a user who combines a role without asset rules (`compliance-global-admin`) with a role that has asset rules on one database (for example `database-user` on that database) has asset rules, so to see the compliance data of another database's assets the user also needs a role that grants `asset` `GET` on that database. See [Compliance: Who sees an asset's compliance data](compliance.md#who-sees-an-assets-compliance-data).

## Performance considerations

The Casbin enforcer uses a 60-second in-memory policy cache per user per AWS Lambda execution environment. Policy changes (new constraints, role assignments) take effect within 60 seconds as the cache refreshes. For immediate effect, the user can re-authenticate to force a new Lambda cold start.

## Related topics

-   [User Guide: Permissions](../user-guide/permissions.md) -- Web UI instructions for managing roles, constraints, and user assignments
-   [Developer Guide: Permissions](../developer/permissions.md) -- Permission patterns, JSON constraint examples, and template details
