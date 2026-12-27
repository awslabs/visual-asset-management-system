# Permissions

VAMS uses a two-tier authorization system to control access to both the user interface and the underlying data. Every request must pass both tiers before access is granted. This defense-in-depth approach ensures that even if a user can reach an API endpoint, they can only interact with the specific resources they are authorized to access.

## How authorization works

### Tier 1: API and web route authorization

Tier 1 controls which API endpoints a user can call and which pages they can see in the web interface. This is configured through constraints on the `api` and `web` object types.

-   **API constraints** determine which backend API routes (for example, `/assets`, `/database`, `/search`) a role can access, and which HTTP methods (GET, PUT, POST, DELETE) are allowed.
-   **Web constraints** determine which frontend pages (for example, `/assets`, `/databases`, `/upload`) are visible in the navigation and accessible by URL.

### Tier 2: Data entity authorization

Tier 2 controls which specific data entities a user can access. Even if Tier 1 allows a user to call the assets API, Tier 2 determines which databases and assets they can actually see or modify.

Entity-level constraints use criteria fields such as `databaseId`, `assetName`, `assetType`, and `tags` to filter access to specific resources.

:::warning
Both tiers must allow access for a request to succeed. A user with Tier 1 API access to `/assets` but no Tier 2 asset constraints will receive empty results or 403 Forbidden responses.
:::

For the complete technical reference of all object types, constraint fields, operators, web routes, and API routes, see [Permissions Model](../concepts/permissions-model.md).

:::note[Extension object types]
A deployment that adds its own features can register object types of its own, which then appear in the constraint editor's **Object Type** list. No role has access to such a type until a constraint on it allows that access, the `admin` role included, because the default constraints cover only the built-in types and the types an enabled add-on seeds constraints for. An add-on's object types appear only while the deployment enables the add-on, and a type of an optional add-on feature only while that feature is enabled too. A constraint stored earlier with a type the deployment no longer offers opens with the notice **This object type is not offered on this deployment**: it is kept as stored, applies again once the add-on or feature is enabled, and can be deleted, but saving changes to it is refused. See [Extension object types](../concepts/permissions-model.md#extension-object-types).
:::

## Roles

A role is a named collection of constraints that can be assigned to users. Roles themselves do not grant any permissions -- they act as containers for constraints.

### Default roles

VAMS is deployed with two default roles:

| Role            | Description                                                                                                                                                                                                      |
| --------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `admin`         | Full access to all features, all databases, and all administrative functions including user management, role management, and constraint management.                                                              |
| `basicReadOnly` | Read-only access to view assets, databases, pipelines, and workflows across all databases. Cannot create, modify, or delete any data, except that its users can unsubscribe themselves from asset notifications. |

The deployment assigns the administrator account named by `app.adminUserId` to `admin`. The reserved
`SYSTEM_USER` identity is also assigned to `admin` so system processes pass both authorization tiers.

`basicReadOnly` reads assets, files, metadata, databases, pipelines, workflows, executions, tags,
comments, subscriptions, and metadata schemas, opens files in the viewers and downloads them, exports
assets (`vamscli assets export`), and it may manage its own API keys. Its users can unsubscribe
themselves from an asset they can read (`DELETE /unsubscribe`), but they cannot subscribe, because the
role holds no `POST /subscriptions`. It cannot reach the
administrative routes that `admin` holds: detailed execution logs
(`GET /workflows/executions/{executionId}/logs`) and execution permanent delete
(`DELETE /workflows/executions/{executionId}/permanent`). Because read access is granted through
broad path prefixes such as `/workflows`, those two routes are withheld by explicit `deny` constraints,
which override a matching `allow`. It holds no compliance constraint, so its users see no Compliance
section in the navigation; grant compliance access with the `compliance-readonly`,
`compliance-admin` or `compliance-global-admin` template. The Database Admin and Database User templates include compliance
for their database (administration and read-only respectively).

In the web interface a user without execution-log access still sees the **Logs** tab on an execution,
and the tab reports that the logs are not viewable.

:::warning[Default roles are rewritten when the seed content changes]
When a release or a configuration change (for example enabling or disabling an add-on, an add-on that
changes route criteria, or changing `app.adminUserId` or `app.adminEmailAddress`) changes the seed
content, the deployment rewrites only the affected records among `admin`, `basicReadOnly`, and their
`initial_*` constraints. Edits to these records, including removed grants and
added attributes, can be replaced, and deleted ones, including deletions made from the **Roles** and
**Constraints** lists, are re-created. The editors show a notice when you open one of them. Put
customizations on a separate role with its own constraints, and after an upgrade or such a configuration change re-check any edits made
to the seeded roles and default constraints.
:::

:::note[Reading metadata also returns schema definitions]
Reading an entity's metadata also returns the definitions of the metadata schemas that apply to it (each schema's name and the database it comes from, field names and types, required flags, defaults, controlled lists, dependencies, and fields that have no value yet), regardless of whether the reader holds read permission on the `metadataSchema` objects, so a name-scoped deny on `metadataSchema` does not hide a schema's name from metadata readers. The schema list API remains permission-controlled. Grant the metadata-read permission with this in mind. See [Metadata and schemas](../concepts/metadata-and-schemas.md#reading-metadata-returns-the-applicable-schema-definitions).
:::

### Creating a custom role

1. Navigate to **Roles** from the left navigation menu.
2. Choose **Create Role**.
3. Enter a **Role Name** of 3-64 characters (the form's limit; the API and the CLI accept 1-256). The name can contain letters, numbers, spaces, hyphens (`-`), periods (`.`), and underscores (`_`). Spaces before and after the name are removed when it is saved.
4. Enter a **Description** (4-256 characters).
5. Optionally enable **MFA Required** -- when checked, this role is only active for users who have authenticated with multi-factor authentication.
6. Choose **Create**.

:::note
A newly created role has no constraints and grants no permissions. You must add constraints to the role before it provides any access.
:::

![Roles page showing role definitions and management](/img/roles_page_20261109_v2.7.png)

## Constraints

Constraints are the rules within a role that define what a user can or cannot do. Each constraint targets a specific **object type** and specifies **actions** (HTTP methods) and **criteria** (filtering conditions).

### Constraint components

| Component             | Description                                                                                                                                                       |
| --------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Name**              | Unique identifier for the constraint (3-64 characters).                                                                                                           |
| **Description**       | Human-readable description of what this constraint allows or denies.                                                                                              |
| **Object Type**       | The type of resource this constraint applies to. For the full list, see [Permissions Model](../concepts/permissions-model.md#object-types-and-constraint-fields). |
| **Group Permissions** | One or more action/effect pairs that define what HTTP methods are allowed or denied.                                                                              |
| **Criteria (AND)**    | Conditions that must ALL be true for the constraint to match.                                                                                                     |
| **Criteria (OR)**     | Conditions where ANY one must be true for the constraint to match.                                                                                                |

:::note[Combining AND and OR criteria]
When a constraint includes both AND and OR criteria, they combine within the same rule: the constraint matches only when **all** AND conditions are true **and at least one** OR condition is true.
:::

:::tip[API route values]
When creating a constraint with the `api` object type, the **Criteria Values** field for `Route Path` offers an autosuggest of the deployment's available API routes (with their HTTP methods), so you can pick valid `route__path` values instead of typing them by hand. You can still enter free text for prefix or regex patterns.
:::

### The GLOBAL keyword

Use `GLOBAL` as a criteria value for `databaseId` to match resources that are not scoped to any specific database. For example, GLOBAL pipelines and GLOBAL workflows use `databaseId equals GLOBAL`.

### Allow vs. deny effects

Each group permission in a constraint specifies an **effect**:

-   **Allow** -- Grants access for the specified action.
-   **Deny** -- Explicitly blocks access for the specified action, overriding any allow rules.

The authorization engine evaluates all constraints for a user. If any constraint produces a **deny** result, access is blocked regardless of any allow results. This means deny always wins.

### Creating a constraint

1. Navigate to **Access Control Constraints** from the left navigation menu.
2. Choose **Create Constraint**.
3. Fill in the constraint details:
    - **Name** and **Description**.
    - **Object Type** -- Select the resource type this constraint targets.
    - **Group Permissions** -- Add one or more action/effect pairs (for example, GET/allow, PUT/allow).
    - **Criteria (AND)** -- Add conditions that must all be true.
    - **Criteria (OR)** -- Add conditions where any one must be true.
4. Assign the constraint to one or more roles in the **Role Group Permissions** section.
5. Optionally assign to specific users in the **User Permissions** section.
6. Choose **Create**.

![Access control constraints page showing constraint definitions](/img/access_constraints_page_20261109_v2.7.png)

![Constraint editor with the Object Type list, including Bucket and Audit Log](/img/access_constraints_20261207_v2.7.png)

:::warning[Limit who can manage constraints]
The ability to create and edit constraints lets a role define the authorization policy itself, so it can grant access to any resource. Only assign constraint management (the Access Control Constraints page and its `api` route `/auth/constraints`) to fully trusted administrators. By default, only the **Admin** role can manage constraints. Avoid adding this access to roles meant for general users. See [Permissions Model](../concepts/permissions-model.md#constraints) for details.
:::

## Assigning roles to users

1. Navigate to **Users in Roles** from the left navigation menu.
2. Choose **Create Users in Role**.
3. Enter the **User ID**.
4. Select one or more roles under **Role Name**.
5. Choose **Create User in Role**.

**Create Users in Role** is disabled, with the reason, for a role that is not allowed `POST` on `/user-roles`. **Edit** is shown only to a role allowed `PUT` on that route, and **Delete Selected** only to one allowed `DELETE`.

A user can have multiple roles assigned. The effective permissions are the union of all constraints from all assigned roles, with deny effects taking precedence.

![Users in Roles page showing user-role assignments](/img/users_in_role_page_20261109_v2.7.png)

## MFA-required roles

Roles can be configured to require multi-factor authentication (MFA). When a role has MFA required:

-   The role's constraints are only active when the user has authenticated with MFA in their current session.
-   If the user has not completed MFA, the role is effectively ignored during authorization.
-   This is useful for elevating privileges that should only be available during high-assurance sessions.
-   The requirement is evaluated only for sessions signed in through Amazon Cognito. It has no effect — the role is ignored — for a deployment that uses an external OAuth identity provider, for a deployment with `useGlobalVpc.useForAllLambdas` enabled, for a user who signs in through Amazon Cognito SAML or OIDC federation (Amazon Cognito does not manage a federated user's MFA), and for any request authenticated with a VAMS API key, such as a CLI or MCP session that uses an API key through `vamscli auth set-override` or `--token-override`. A CLI or MCP session signed in with `vamscli auth login` sends the user's Amazon Cognito token and carries the same MFA state as the web interface. See [MFA-Aware Roles](../architecture/security.md#mfa-aware-roles) for how the check works.
-   The Amazon Cognito user pool offers MFA as optional, and VAMS has no page or command that registers a factor, so a factor is registered for the user in the user pool (see [TOTP software token MFA](https://docs.aws.amazon.com/cognito/latest/developerguide/user-pool-settings-mfa-totp.html) in the Amazon Cognito Developer Guide). From the user's next sign-in, the VAMS sign-in page and `vamscli auth login` ask for the code. A user whose only role requires MFA has no access until they sign in with it.

## Web route permissions

Web route constraints control which pages appear in the navigation menu and are accessible by URL. If a user does not have a `web` constraint that allows GET access to a specific route path, that page is hidden from the navigation, and opening it directly shows **You do not have access to this page** with a **Go to Home** button. An address that matches no page shows **Page not found**.

The landing page route (`/`) is always allowed regardless of constraints, ensuring all users can reach the landing information page.

For the complete list of web routes, see [Permissions Model: Web Route Reference](../concepts/permissions-model.md#web-route-reference).

## Permission templates

VAMS includes pre-built permission templates for common access patterns such as Database Admin, Database User, Database Read-Only, Database Tag Admin, Global Read-Only, Deny Tagged Asset Editing, Compliance Admin, Compliance Readonly, and Compliance Global Admin. Add-ons can ship templates of their own; see each add-on's page. Templates automate the creation of the full constraint matrix and support variable substitution for database-scoped roles.

### Compliance permission templates

Three templates set up compliance roles:

| Template                    | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| --------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Compliance Admin**        | Full compliance management scoped to a database: create, update and delete schemas, bind and unbind schemas on the database and its assets, trigger evaluations, release quarantines, approve cascades, plus read access to the database and its assets (no direct asset write; an evaluation of a schema with pipeline rules runs their workflows as the system user, which can write the workflows' outputs into the evaluated assets) and the database list on the **Databases** page. |
| **Compliance Readonly**     | View-only compliance access scoped to a database: view schemas, evaluation results, quarantine list, and audit logs. Cannot modify compliance state.                                                                                                                                                                                                                                                                                                                                      |
| **Compliance Global Admin** | For a central compliance team: create, update and delete `GLOBAL` schemas, and view every database's schemas, evaluation results, compliance state, cascades and audit trail. Cannot bind schemas, trigger evaluations, release quarantines, approve cascades, or write any asset or database directly; a pipeline rule in a `GLOBAL` schema runs its workflow on each evaluation in a database that binds the schema, and that workflow can write its outputs into the evaluated assets. |

Compliance Admin and Compliance Readonly require the `DATABASE_ID` and `ROLE_NAME` variables; Compliance Global Admin takes `ROLE_NAME` only. For details on compliance permissions including the four compliance object types (`complianceSchema`, `complianceBinding`, `complianceEvaluation`, `complianceCascade`), see [User Guide: Compliance > Permissions](compliance.md#permissions).

### Audit log permissions

Access to audit log records is set per audit log group through the `auditLog` object type, whose one field, `auditLogGroup`, is the group key. The seeded `admin` role holds it for every group. No other role does, including custom roles that mirror `admin` by listing each object type, until an administrator adds a constraint on `auditLog` or imports the **Audit Reader** template (`ROLE_NAME` and `ALLOWED_GROUPS`, a pattern matched against the whole group key, for example `auditActions` or `(auditActions|auditErrors)`; the keys are those `GET /audit/log-groups` lists: `auditAuthentication`, `auditAuthorization`, `auditFileUpload`, `auditFileDownload`, `auditFileDownloadStreamed`, `auditAuthOther`, `auditAuthChanges`, `auditActions` and `auditErrors`; the default `.*` allows every group). Audit records can name users and request details, so give the role to few people and prefer an MFA-required role.

### Bucket permissions

Which asset buckets a role sees and can put a database on is set through the `bucket` object type (fields `bucketId`, `bucketName`, `bucketRegion` and `source`). It is checked only on the bucket list (`GET /buckets`) and on the bucket chosen when a database is created or moved to another bucket; access to assets and files is still decided by the `database` and `asset` constraints. The seeded `admin` and read-only roles and every shipped role template read every bucket; the Deny Tagged Asset Editing overlay adds no `bucket` constraint, so a role it is applied to keeps its own. A custom role needs its own `bucket` constraint, for example `bucketName` `starts_with` `team-a-` with `GET`, or it lists no bucket and cannot choose one.

For template details, JSON format, and instructions on applying templates via the CLI or API, see [Developer Guide: Permissions](../developer/permissions.md#permission-templates).

## Troubleshooting: why can't I access a resource?

If you receive a 403 Forbidden error or cannot see expected data, check both authorization tiers:

1. **Check Tier 1 (API/web routes):**

    - Does the user's role have a `web` constraint allowing GET access to the page route?
    - Does the user's role have an `api` constraint allowing the appropriate HTTP method on the API route?

2. **Check Tier 2 (entity access):**

    - Does the user's role have a constraint on the correct object type (for example, `asset`, `database`)? For an object type the deployment registered itself, even an administrator needs a constraint on that type.
    - Does the criteria match the specific resource? Check `databaseId`, `assetName`, or other filter fields.
    - For an archived asset or a deleted database's record, does the criteria also match its stored id `<databaseId>#deleted`? An archived record must pass on both its stored id and its database id (see [Permissions Model: Archived records](../concepts/permissions-model.md#archived-records)).
    - For an asset rename or tag change, does the criteria also match the asset under its new name or tags? The update needs `GET` on the asset as stored and `GET` and `PUT` on the asset as it will be stored, so a role with asset `PUT` but no asset `GET` cannot rename or retag an asset (see [Permissions Model](../concepts/permissions-model.md)).
    - Is there a **deny** constraint that overrides the allow?

3. **Check role assignment:**
    - Is the role assigned to the user on the **Users in Roles** page?
    - If the role requires MFA, has the user authenticated with MFA?

:::tip
Administrators can view a user's effective permissions by examining all roles assigned to the user and the constraints within each role. The **Access Control Constraints** page lists all constraints organized by role.
:::

:::tip[CLI alternative]
Roles, constraints, and user-role assignments can also be managed via the command line. See [CLI Permissions Commands](../cli/commands/permissions.md).
:::

## Related topics

-   [Permissions Model](../concepts/permissions-model.md) -- Complete reference for object types, constraint fields, operators, web routes, and API routes
-   [Developer Guide: Permissions](../developer/permissions.md) -- Permission patterns, JSON constraint examples, and template details
