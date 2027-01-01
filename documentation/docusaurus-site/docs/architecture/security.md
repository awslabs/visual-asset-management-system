# Security Architecture

![Authentication and authorization: the identity provider, the custom Lambda authorizer and the two Casbin tiers](/img/security_authFlow.png)

VAMS implements a defense-in-depth security architecture with multiple layers of protection for authentication, authorization, encryption, network isolation, and audit logging. This page describes each security control and how they work together.

## Shared Responsibility

VAMS operates within the AWS shared responsibility model. AWS manages the security of the underlying cloud infrastructure, while VAMS implements security controls at the application layer. Customers are responsible for configuring deployment options (encryption, VPC, IP restrictions) according to their compliance requirements.

## Authentication

VAMS supports three authentication mechanisms, all validated by a custom Lambda authorizer attached to the REST API.

### Amazon Cognito

The default authentication provider. VAMS deploys an Amazon Cognito User Pool with configurable password policies, an app client for the web application, and an identity pool for federated identity.

| Configuration                                     | Description                                  |
| ------------------------------------------------- | -------------------------------------------- |
| `authProvider.useCognito.enabled`                 | Enable Amazon Cognito as the auth provider   |
| `authProvider.useCognito.useSaml`                 | Enable SAML federation for enterprise SSO    |
| `authProvider.useCognito.useOidc`                 | Enable OIDC federation for enterprise SSO    |
| `authProvider.useCognito.useUserPasswordAuthFlow` | Enable username/password authentication flow |

#### SAML Federation

SAML authentication enables federated access to VAMS through your organization's identity provider (such as Auth0, Active Directory, or Google Workspace). When enabled, Amazon Cognito acts as a SAML service provider.

:::warning[Commercial partition only]
SAML federation uses the Amazon Cognito hosted UI, which is not available in AWS GovCloud (US) or the AWS European Sovereign Cloud. Configuration validation rejects `useSaml` in those partitions. Use the external OAuth identity provider option for federated sign-in there.
:::

**Configuration steps:**

1. Set `authProvider.useCognito.useSaml` to `true` in `infra/config/config.json`.
2. Edit `infra/config/saml-config.ts` with the following required fields:

| Field                 | Description                                                                                                                                                                      |
| --------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `name`                | Identifies the SAML identity provider in the Amazon Cognito User Pool and in the web UI                                                                                          |
| `cognitoDomainPrefix` | DNS-compatible, globally unique string used as a subdomain of the Amazon Cognito sign-on URL (for example, `https://{prefix}.auth.{region}.amazoncognito.com/saml2/idpresponse`) |
| `metadataContent`     | URL of your SAML metadata. Can also point to a local file if `metadataType` is changed to `cognito.UserPoolIdentityProviderSamlMetadataType.FILE`                                |
| `attributeMapping`    | Maps SAML attributes back to VAMS (email, fullname)                                                                                                                              |

3. Deploy or redeploy the CDK stack with `npx cdk deploy --all` from the `infra/` directory.

#### OIDC Federation

OIDC federation enables the same federated access through an OpenID Connect provider instead of SAML. Amazon Cognito acts as the relying party, discovering the provider's endpoints from `{issuerUrl}/.well-known/openid-configuration`.

:::warning[Commercial partition only]
OIDC federation uses the Amazon Cognito hosted UI, which is not available in AWS GovCloud (US) or the AWS European Sovereign Cloud. Configuration validation rejects `useOidc` in those partitions. Use the external OAuth identity provider option for federated sign-in there.
:::

SAML and OIDC federation are mutually exclusive: configuration validation rejects a deployment that enables both. Leaving both disabled is the default and gives native Amazon Cognito sign-in.

**Configuration steps:**

1. Store the OIDC client secret in AWS Secrets Manager and note its ARN:

    ```bash
    aws secretsmanager create-secret --name vams/oidc/client-secret --secret-string "YOUR_CLIENT_SECRET" --region YOUR_REGION
    ```

2. Set `authProvider.useCognito.useOidc` to `true` in `infra/config/config.json`.
3. Edit `infra/config/oidc-config.ts` with the following required fields:

| Field                 | Description                                                                                                                                     |
| --------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------- |
| `name`                | Identifies the OIDC identity provider in the Amazon Cognito User Pool and in the web application                                                |
| `displayName`         | Label rendered on the federated login button ("Login with \{displayName\}")                                                                     |
| `cognitoDomainPrefix` | DNS-compatible, globally unique string used as a subdomain of the Amazon Cognito sign-on URL                                                    |
| `clientId`            | Client identifier issued by the identity provider for this application                                                                          |
| `clientSecretArn`     | ARN (or name) of the AWS Secrets Manager secret holding the client secret. The plaintext secret is never placed in configuration                |
| `issuerUrl`           | HTTPS issuer base URL. Amazon Cognito discovers the authorization, token, and JWKS endpoints from it                                            |
| `scopes`              | Scopes requested at authorization time. Must include `openid`                                                                                   |
| `attributeMapping`    | Maps incoming OIDC claims to Amazon Cognito user attributes (for example, `email`)                                                              |
| `manageDomain`        | Whether the CDK creates the hosted UI domain. Leave `true` unless the domain already exists on the user pool, which CloudFormation cannot adopt |

    Configuration validation rejects the placeholder values the file ships with, so a deployment cannot silently register an identity provider that cannot complete a login.

4. Deploy or redeploy the CDK stack with `npx cdk deploy --all` from the `infra/` directory.

Programmatic access for a federated user goes through a token override rather than username/password, because a federated identity has no password in the user pool. See [Setup and authentication](../cli/commands/setup-and-auth.md#auth-login).

**After deployment**, provide these stack outputs to your identity provider to establish trust:

-   **SAML IdP Response URL** -- the Amazon Cognito SAML endpoint
-   **SP URN / Audience URI / SP entity ID** -- the service provider identifier
-   **CloudFront Distribution URL** (or ALB URL) -- for the callback URL list (include both with and without a trailing slash)

:::tip[SAML Attribute Mapping]
The default attribute mapping uses standard SAML claim URIs. Review `infra/config/saml-config.ts` to customize the mapping for your identity provider's claim format.
:::

### External OAuth Identity Provider

When Amazon Cognito is not available, VAMS supports external OAuth identity providers. The custom Lambda authorizer validates JWT tokens against the configured JWKS endpoint.

| Configuration                                         | Description               |
| ----------------------------------------------------- | ------------------------- |
| `authProvider.useExternalOAuthIdp.enabled`            | Enable external OAuth IDP |
| `authProvider.useExternalOAuthIdp.idpAuthProviderUrl` | OAuth provider URL        |

### API Keys

VAMS supports API key authentication for machine-to-machine access. API keys are stored as SHA-256 hashes in the `ApiKeyStorageTable`. The custom authorizer validates incoming API keys by hashing them and comparing against stored hashes, caching each key's record per key for `API_KEY_CACHE_TTL` (15 seconds). A key that is not found is cached as a negative result for the same lifetime, so repeated requests presenting an invalid key do not re-query the table.

The authorizer marks a request it authenticated with an API key (`vams:authMethod` is `apiKey` in the authorizer context; a token cannot set the `vams:` keys). The API key service refuses such a caller an API key create and any change to a key's expiration with `403`, whatever its roles grant, so a leaked key cannot mint its successor or extend itself. Reads, deletes, description changes, deactivation and reactivation stay open to a key; a reactivated key still stops working at its stored expiration. Users signed in through the deployment's identity provider create and extend keys.

An API key whose name starts with the reserved prefix `temporary-session-` is a temporary session key: a short-lived key that a VAMS backend component mints on a user's behalf, through a Lambda cross-call, for one session. A caller that authenticates with a temporary session key cannot create or update API keys and receives `403`, so a session credential cannot outlive its session through a key of its own making. The API key service refuses a key name that carries the prefix with `400` unless the request is a Lambda cross-call, so no key a user creates passes for a temporary session key.

## Custom Lambda Authorizer

VAMS uses a custom Lambda authorizer for all Amazon API Gateway endpoints, providing unified authentication across Amazon Cognito, external OAuth, and API key mechanisms.

### Authorizer Capabilities

-   **Unified Authentication**: Supports Amazon Cognito, external OAuth, and API key JWT token verification in a single authorizer
-   **Hybrid JWT Libraries**: Uses `joserfc` for Amazon Cognito (RFC-compliant JOSE) and `PyJWT` for external identity providers
-   **IP Range Restrictions**: Optional IP-based access control with configurable IP range pairs (validated before JWT verification for performance)
-   **Payload Format Version 2.0**: Simple boolean responses (`isAuthorized: true/false`)
-   **Comprehensive JWT Claims Context**: All JWT claims are passed to downstream Lambda functions
-   **Public Key Caching**: `CACHE_TTL` (1 hour) for JWKS public keys to reduce external API calls
-   **User Role Caching**: `USER_ROLES_CACHE_TTL` (60 seconds) per user for resolved role names, or `USER_ROLES_EMPTY_CACHE_TTL` (5 seconds) when the lookup resolves to no roles
-   **Authorizer Result Caching**: applied by Amazon API Gateway on top of the caches above — `AUTH_CACHE_TTL_SECONDS` (30 seconds) keyed on the `Authorization` header for authenticated routes, `ANON_AUTH_CACHE_TTL_SECONDS` (900 seconds) keyed on the source IP for anonymous routes. With `authProvider.authorizerOptions.allowedIpRanges` set, both are 0, so API Gateway caches no authorizer decision
-   **API Key Caching**: `API_KEY_CACHE_TTL` (15 seconds) per key, including negative results for unknown keys
-   **Dedicated Lambda Layer**: Isolated dependencies for security and performance

### Authorizer Configuration

The authorizer behavior is controlled through `authProvider.authorizerOptions` in the deployment configuration and the `CUSTOM_AUTHORIZER_IGNORED_PATHS` constant in `infra/config/config.ts`.

**Default API routes:**

| Setting         | Value                                 |
| --------------- | ------------------------------------- |
| Identity source | `$request.header.Authorization`       |
| Cache TTL       | 30 seconds                            |
| Response type   | `SIMPLE` (payload format version 2.0) |

**Ignored paths** (`/api/amplify-config`, `/api/version`):

| Setting         | Value                                              |
| --------------- | -------------------------------------------------- |
| Identity source | `$context.routeKey`                                |
| Cache TTL       | 3600 seconds (1 hour)                              |
| Behavior        | Bypasses JWT verification, allows immediate access |

### Authorizer Lambda Layer

The authorizer uses a dedicated Lambda layer with the following dependencies:

```
joserfc             # RFC-compliant JOSE (JWT/JWS/JWE) for Cognito
PyJWT[crypto]      # External IDP JWT verification
cryptography       # Cryptographic primitives
requests           # HTTP requests for JWKS retrieval
aws-lambda-powertools  # Lambda Powertools for logging
```

### JWT Claims Context Integration

The authorizer passes all JWT claims to downstream Lambda functions through the Amazon API Gateway context. Backend handlers access claims using the following precedence:

```python
# Standard API Gateway authorizer format
if 'jwt' in event['requestContext']['authorizer']:
    claims = event['requestContext']['authorizer']['jwt']['claims']
# Custom Lambda authorizer format
elif 'lambda' in event['requestContext']['authorizer']:
    claims = event['requestContext']['authorizer']['lambda']
# Lambda cross-call format
elif 'lambdaCrossCall' in event:
    claims = event['lambdaCrossCall']
```

**Supported claims:**

| Source             | Claims                                                               |
| ------------------ | -------------------------------------------------------------------- |
| Amazon Cognito     | `sub`, `cognito:username`, `email`, `token_use`, `aud`, `iss`, `exp` |
| External OAuth IDP | `sub`, `preferred_username`, `email`, `upn`, `username`              |
| VAMS custom        | `vams:tokens`, `vams:roles`, `vams:externalAttributes`               |

The authorizer sets the `vams:` values itself and ignores any claim a token carries under that prefix. `vams:tokens` holds the token's username claim, the first of `cognito:username`, `username` and `sub` that is a non-empty string; a verified token with none of them is refused. Only those three claims identify the caller: `preferred_username`, `email` and `upn` still reach handlers in the authorizer context, but VAMS user role assignments, user-level constraints and per-user records are keyed by the username claim, so map VAMS users by that value.

#### Role Resolution

The `vams:roles` context value is resolved by the custom Lambda authorizer, which reads the caller's assigned roles from the user roles table after verifying the presented credential and passes them to handler Lambda functions through the authorizer context. Resolved roles are cached per user for `USER_ROLES_CACHE_TTL` (60 seconds); an empty role list is cached as well, so a user with no roles does not re-query the table on every request, but only for the shorter `USER_ROLES_EMPTY_CACHE_TTL` (5 seconds) — the API key path denies a caller that resolves to no roles, and a full-lifetime empty entry would keep denying a machine identity for a minute after its role was granted. Resolving roles at authorization time applies to every authentication mechanism — Amazon Cognito, an external OAuth identity provider, and API keys — and means a role assignment or revocation takes effect within that cache lifetime rather than persisting for the lifetime of an issued token. Amazon API Gateway caches the authorizer result itself for `AUTH_CACHE_TTL_SECONDS` (30 seconds) on authenticated routes, a Deny included, so that is the floor on how quickly a first grant to a previously roleless identity becomes visible — roughly 30 seconds rather than 5. The Amazon Cognito pre-token-generation trigger therefore populates only `vams:tokens` and `email`, leaving `vams:roles` empty in the token itself.

Authorization decisions do not depend on this context value: `CasbinEnforcer` independently reads the caller's roles from the user roles table when it builds policy. The context value carries the resolved roles for handler-side use and records them in the audit logs.

For the full request path from the identity provider through the authorizer to both Casbin tiers, see [Authentication and Authorization Flow](../developer/security.md#authentication-and-authorization-flow) in the developer guide.

The Lambda cross-call format is used for internal Lambda-to-Lambda invocations that carry no API Gateway request context (for example, workflow execution processing and bucket-sync ingestion). The `lambdaCrossCall` object supplies a `userName` claim identifying the acting user; when no user context applies, the reserved system user ID `SYSTEM_USER` is used. Because cross-call events bypass JWT verification, access to direct Lambda invocation is controlled through AWS IAM permissions. A request that arrives through the API with `SYSTEM_USER` as its user id is refused at the authorizer.

:::note[GovCloud Token Limitation]
AWS GovCloud deployments with the GovCloud configuration enabled only support v1 of the Amazon Cognito Lambda triggers. This means only Access tokens (not ID tokens) can be used for VAMS API authentication in GovCloud.
:::

### JWT Token Requirements

All VAMS API calls require a valid JWT token with the following claims structure:

```json
{
    "claims": {
        "tokens": ["<username>"],
        "roles": ["<role1>", "<role2>"],
        "externalAttributes": []
    }
}
```

The `tokens` array must include the authenticated VAMS username. The `roles` and `externalAttributes` fields are optional as they are resolved at runtime from the VAMS authorization database.

### Authorizer Customization

Organizations can customize the authorizer behavior by modifying:

1. **IP Validation Logic**: Modify `is_ip_authorized()` for custom IP validation
2. **Path Handling**: Update ignored paths in the `CUSTOM_AUTHORIZER_IGNORED_PATHS` constant in `infra/config/config.ts`
3. **JWT Verification**: Modify `verify_cognito_jwt()` (using joserfc) or `verify_external_jwt()` (using PyJWT)
4. **Claims Processing**: Extend context generation to include additional custom claims

### Implementation Files

| Component               | Path                                                        |
| ----------------------- | ----------------------------------------------------------- |
| REST Authorizer         | `backend/backend/handlers/auth/apiGatewayAuthorizerRest.py` |
| Shared Authorizer Core  | `backend/backend/common/auth/authorizerCore.py`             |
| CDK Lambda Builders     | `infra/lib/lambdaBuilder/authFunctions.ts`                  |
| Dedicated Lambda Layer  | `backend/lambdaLayers/authorizer/`                          |
| Configuration Constants | `infra/config/config.ts`                                    |

## Authorization

### Two-Tier Casbin ABAC/RBAC

VAMS uses the Casbin policy engine to enforce fine-grained attribute-based access control (ABAC) combined with role-based access control (RBAC).

```mermaid
flowchart TD
    REQ["Incoming Request"] --> AUTH["Custom Lambda Authorizer"]
    AUTH -->|Valid JWT| HANDLER["Lambda Handler"]
    AUTH -->|Credential not accepted| DENY0["401 Unauthorized"]
    AUTH -->|IP not allowed or user has no roles| DENY1["403 Forbidden"]

    HANDLER --> CLAIMS["Extract User Claims + Roles"]
    CLAIMS --> T1{"Tier 1: API Route Auth"}
    T1 -->|Deny| DENY2["403 Forbidden"]
    T1 -->|Allow| QUERY["Query Data Resource"]
    QUERY --> ANNOTATE["Annotate object__type"]
    ANNOTATE --> T2{"Tier 2: Object Entity Auth"}
    T2 -->|Deny| DENY3["403 Forbidden"]
    T2 -->|Allow| RESPONSE["200 Success"]
```

**Tier 1 -- API Route Authorization** controls which API endpoints a user's role can access. Policies use `api` and `web` object types to gate route-level access.

**Tier 2 -- Object Entity Authorization** controls which specific data entities a user can access. Policies use entity-type constraints (`database`, `asset`, `pipeline`, `workflow`, `tag`, `tagType`, `role`, `userRole`, `metadataSchema`, `complianceSchema`, `complianceEvaluation`, `complianceCascade`, `complianceBinding`, `auditLog`, `bucket`) with attribute-based rules. API keys have no object type: access to them is governed at Tier 1 through `api` constraints on `/auth/api-keys` and `/auth/user/api-keys`.

### Constraint Fields

The following fields can be used in ABAC policy rules:

| Field                                              | Description                                                                                                           |
| -------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------- |
| `databaseId`                                       | Database identifier                                                                                                   |
| `assetName`                                        | Asset name                                                                                                            |
| `assetType`                                        | Asset type classification                                                                                             |
| `tags`                                             | Asset tags -- a **list** of values, so it takes `is_one_of` / `is_not_one_of`                                         |
| `tagName`                                          | Tag name                                                                                                              |
| `tagTypeName`                                      | Tag type name                                                                                                         |
| `roleName`                                         | Role name                                                                                                             |
| `userId`                                           | User identifier                                                                                                       |
| `pipelineId`                                       | Pipeline identifier                                                                                                   |
| `pipelineExecutionType`                            | Pipeline execution type (`Lambda`, `SQS`, `EventBridge`, `DeadlineCloud`)                                             |
| `workflowId`                                       | Workflow identifier                                                                                                   |
| `category`                                         | Pipeline or workflow category, the grouping label assigned when it is created                                         |
| `name`                                             | Pipeline name or workflow name (the display name, not the identifier)                                                 |
| `metadataSchemaName`                               | Metadata schema name                                                                                                  |
| `metadataSchemaEntityType`                         | Metadata entity type                                                                                                  |
| `complianceSchemaName`                             | Compliance schema name                                                                                                |
| `complianceState`                                  | Asset compliance state (for example `quarantined`); set on the quarantine routes and one asset's state read only      |
| `cascadeId`                                        | Compliance cascade identifier                                                                                         |
| `auditLogGroup`                                    | Audit log group key, on the `auditLog` object type; the seeded `admin` role is the only role that holds it by default |
| `jobId`, `jobKind`, `jobAssetId`, `jobOwnerUserId` | Job identifier, kind, scope asset and owner, on the `job` object type; checked on `GET /jobs/all-users` only          |
| `object__type`                                     | Entity type for Tier 2 enforcement                                                                                    |
| `route__path`                                      | API route path for Tier 1 enforcement                                                                                 |

Each object type accepts only the fields that are meaningful for it. `category` and `name` are valid on the
`pipeline` and `workflow` object types, which lets a role be scoped to a family of pipelines or workflows
without listing every identifier — for example allowing GET where `category equals conversion`, or denying
PUT where `name starts_with prod-`. The authoritative per-type field matrix is returned by
`GET /auth/constraints/permissionObjects`, which is the same mapping the backend validates a submitted
constraint against. A deployment can register more object types and fields for its own entities (add-on
and fork constants files); those appear in the same response, are validated and evaluated the same way,
and start with no access for any role, administrators included, until a constraint grants it. Names are
letters and digits only, and an entry that redefines a built-in type or field stops every backend
function from loading rather than changing what the built-in type allows.

:::note
A pipeline's `name` and `pipelineExecutionType` are stored structurally on the pipeline record
(`pipelineName` and `executionConfig.executionType`) and are surfaced as these flat fields on the Tier 2
object before enforcement, so a constraint on either one evaluates against the real value.
:::

### Audit log access

Audit log search authorizes twice: the `/audit` route, then the `auditLog` object with the `auditLogGroup` field once per requested log group. A refused or unknown group returns one generic `403`, and a handle that is not the caller's returns one generic `404`. The search function can read the audit log groups and nothing more: no role holds an action that modifies or deletes audit records.

The free-text terms an auditor types into a search are restricted-charset text (letters, digits and a few punctuation marks, at most 128 characters each). The search must apply them again to every page, so they are stored in the search's handle row in the KMS-encrypted `AuditLogQueriesStorageTable`, readable only by the search function. The row expires `app.auditLogging.search.handleRetentionMinutes` (default 60) after its last use, a row past its expiry is treated as not found before DynamoDB deletes it, and the terms are removed as soon as the search is stopped, fails, times out or its export is complete. Audit records and function logs of the search hold only the term count, total length and a SHA-256 digest. Do not put secrets in search terms; the terms are not redacted in the handle row.

### Job access

Jobs authorize in the API, never in the browser. A user's own jobs are decided by the `/jobs` route and by the owner binding: the owner is the authenticated user, a client-sent owner is ignored, and a job of another user, an unknown job and a malformed id are the same `404`. Creating a job runs the checks of its kind on existing permission objects, and every one must pass; a denial is a generic `403`. The shared view (`GET /jobs/all-users`) is a separate route, needs the `job` object type per job and the kind's own read checks, and is bounded to one asset. The `capabilities` the API returns with a job only show or hide a control; each route checks again. A kind's outputs are checked again when they are fetched. An unknown kind and a kind hidden because its add-on is off answer alike, so a response does not reveal which add-ons are installed. The record holds a redacted copy of the params and never returns the backend reference.

### Workflow state machine logging

Every AWS Step Functions state machine VAMS creates, in a stack or at run time for a saved workflow, writes every state transition to Amazon CloudWatch Logs and never the state input and output (`includeExecutionData` is `false`). The state input carries values such as the workflow's task token, which must not be stored in a log group. There is no setting that turns it back on. The execution view in the web app, `vamscli workflow execution logs` and the MCP execution log tool keep working: the status, error and cause come from Step Functions, the state timeline from the execution history, and the container and Lambda logs are unchanged.

To see the full input and output of one run, read the execution in the Step Functions console or with `aws stepfunctions get-execution-history`. That needs `states:GetExecutionHistory`, a separate permission, and Step Functions keeps the history of a Standard state machine for 90 days.

Log events written by VAMS 2.6.x keep their content until the log group's retention (one year by default) removes them. To remove them earlier, shorten the log group's retention or delete its log streams. A workflow saved by VAMS 2.6.x is updated by the `workflowStateMachineLogging` step of the migration (see [Update the solution](../deployment/update-the-solution.md)).

### MFA-Aware Roles

Roles can require MFA verification. When a role has `mfaRequired=True`, it is only active when the user's authentication claims include `mfaEnabled=True`. This provides an additional security layer for privileged operations.

The API Gateway custom authorizer performs the MFA check: after verifying the caller's JWT, it calls the customizable `customMFATokenScopeCheckOverride` hook (`customConfigCommon/customAuthClaimsCheck.py`) and passes the result to handler Lambda functions as the `vams:mfaEnabled` authorizer context value. The hook selects its behavior from the `COGNITO_AUTH_ENABLED` environment variable, which is set on the authorizer Lambda only. When it is `TRUE`, the default hook reads the user's MFA preference with the Amazon Cognito `AdminGetUser` API (cached per user per sign-in session); otherwise the hook takes a marked slot for organization-specific external OAuth IDP logic, which returns `False` until that logic is supplied. Handler Lambda functions read the resulting context value and need no identity provider access of their own. The check runs against Amazon Cognito over the public service endpoint, so it requires the authorizer to have a network path to Amazon Cognito.

The hook resolves to `false` in each of the following cases, leaving every role with `mfaRequired=True` inactive for the session:

-   **External OAuth IDP authentication.** `COGNITO_AUTH_ENABLED` is `TRUE` only when `app.authProvider.useCognito.enabled` is set, and the two authentication providers are mutually exclusive, so an `app.authProvider.useExternalOAuthIdp` deployment always takes the external branch of the hook.
-   **VAMS Lambda functions running in the VPC.** VAMS does not create Amazon Cognito VPC interface endpoints, so an authorizer running inside the VPC has no in-VPC path to Amazon Cognito. When `app.useGlobalVpc.useForAllLambdas` is enabled the Cognito MFA check is disabled (`COGNITO_AUTH_ENABLED = FALSE`) regardless of the authentication provider, so this applies to an Amazon Cognito deployment as well.
-   **API key authentication.** The authorizer builds an API key request's context from the stored key record and sets no `vams:mfaEnabled` value, which handler Lambda functions read as `false`.
-   **An MFA factor that is not registered in the user pool.** The default hook reports MFA from the MFA methods registered for the user in the Amazon Cognito user pool (`UserMFASettingList`). It does not inspect the presented token, so an `amr` or `acr` claim asserting an MFA factor — including one satisfied at a provider federated into the user pool — is not read.
-   **A hook that cannot resolve a status.** If the hook module is unavailable, raises, or has no user pool identifier to query, the authorizer records `false`.

:::warning[An inactive MFA-required role fails silently]
A role that is inactive for a session is dropped whole: its `deny` constraints go with its `allow` constraints. An `allow` in an MFA-required role therefore never grants access, and a `deny` written there to carve an exception out of a broader grant held by another role is simply absent. The role drops out while the policy is compiled, so the outcome is an ordinary 403 or an ordinary success and not an error that names the role — the one exception is the role named by `app.authProvider.authorizerOptions.defaultUserRoleName`, whose omission is logged. To use MFA-required roles on a deployment whose MFA state the default hook does not resolve, supply the verification logic in the marked external OAuth IDP section of `customConfigCommon/customAuthClaimsCheck.py`. Nothing downstream changes: the value the hook returns reaches Casbin through the authorizer context. Because identity providers differ in how they assert an MFA factor, VAMS ships no default implementation for that branch.
:::

### Policy Caching

The Casbin enforcer caches compiled user policies per user for `CASBIN_REFRESH_POLICY_SECONDS` (60 seconds). This reduces Amazon DynamoDB reads while ensuring policy changes propagate within one minute. Because a user's MFA state changes which of their roles are active, the cache is also keyed on that state and is invalidated when it changes.

### Role passing by the pipeline and workflow services

In core VAMS, two Lambda functions hold `iam:PassRole`, and each may pass exactly one role that the deployment creates:

-   **Pipeline service.** When it creates the AWS Lambda function for an auto-provisioned Lambda pipeline, the pipeline service passes the pipeline Lambda execution role to that function. Its grant names that role's ARN, with an `iam:PassedToService` condition that allows passing it to Lambda only.
-   **Workflow service.** When it creates or updates a workflow's AWS Step Functions state machine, the workflow service passes the workflow role, the role every VAMS workflow state machine runs as. Its grant names that role's ARN, with an `iam:PassedToService` condition that allows passing it to Step Functions only.

Neither grant uses a role-name pattern, so neither service can pass another role in the account, including the roles of another VAMS deployment there. The role each service passes is set at deployment and is not taken from the API request. The Casbin API-tier authorization still gates who may create or update a pipeline (`pipeline` object type) or a workflow (`workflow` object type).

An enabled add-on can hold `iam:PassRole` grants of its own. Each add-on's pages, linked from the [Add-ons Overview](../developer/addons-overview.md), describe its grants.

## Encryption

### Encryption at Rest

All VAMS storage resources support encryption at rest:

| Resource                    | Default Encryption                     | KMS CMK Encryption                 |
| --------------------------- | -------------------------------------- | ---------------------------------- |
| Amazon DynamoDB tables      | AWS managed keys                       | Customer-managed KMS key           |
| Amazon S3 buckets           | Amazon S3 managed keys (SSE-S3)        | Customer-managed KMS key (SSE-KMS) |
| Amazon SNS topics           | N/A                                    | Customer-managed KMS key           |
| Amazon SQS queues           | SQS managed encryption                 | Customer-managed KMS key           |
| Amazon CloudWatch Logs      | N/A                                    | Customer-managed KMS key           |
| Amazon OpenSearch           | Service-managed                        | Customer-managed KMS key           |
| Amazon EventBridge bus      | AWS owned key                          | Customer-managed KMS key           |
| AWS Secrets Manager secrets | AWS managed key (`aws/secretsmanager`) | Customer-managed KMS key           |

The web app bucket uses Amazon S3 managed keys (SSE-S3) whatever the `useKmsCmkEncryption` setting, and so does its access logs bucket when the web application is served through an Application Load Balancer (`app.useAlb.enabled`).

The Application Load Balancer writes its access logs to that bucket through the Elastic Load Balancing log delivery service principal, `logdelivery.elasticloadbalancing.amazonaws.com`, in every partition. The bucket policy allows it only `s3:PutObject` under the load balancer's `AWSLogs/` folder for the deployment's own account, and only for load balancers of that account and Region (`aws:SourceArn`). It names no other AWS account.

:::tip[Enabling KMS CMK Encryption]
Set `useKmsCmkEncryption.enabled = true` in the deployment configuration. An external key can be imported via `useKmsCmkEncryption.optionalExternalCmkArn`. If no external key is provided, VAMS creates a new AWS KMS key with automatic key rotation enabled.
:::

:::note[EventBridge bus encryption in GovCloud / EU Sovereign Cloud]
Amazon EventBridge does not support customer managed keys on event buses in the AWS GovCloud (US) or AWS European Sovereign Cloud partitions. In those partitions, the orchestration bus uses EventBridge's default AWS owned key encryption at rest regardless of the `useKmsCmkEncryption` setting. The other storage resources use the customer-managed key, except the web app bucket and its Application Load Balancer access logs bucket, which use SSE-S3 as described above, and the log groups that [Log Group Encryption](aws-resources.md#log-group-encryption) lists as always using the AWS-managed key.
:::

### KMS Key Policy

The VAMS KMS key policy grants cryptographic operations to the following service principals:

-   Amazon S3
-   Amazon DynamoDB
-   Amazon SQS
-   Amazon SNS
-   Amazon ECS and Amazon ECS Tasks
-   Amazon EKS
-   Amazon CloudWatch Logs
-   AWS Lambda
-   AWS STS
-   AWS CloudFormation
-   Amazon EventBridge
-   Account root principal (for custom resource Lambda roles)
-   Amazon CloudFront (conditional)
-   Amazon OpenSearch Service / Amazon OpenSearch Serverless (conditional)

### Imported KMS Keys

VAMS applies this key policy to keys it creates. When an external key is supplied with `useKmsCmkEncryption.optionalExternalCmkArn`, VAMS references the key by ARN for encryption and leaves the key's policy unchanged. An imported key carries its own policy, which grants the same cryptographic operations to the service principals listed above so the encrypted VAMS resources — including the Amazon EventBridge orchestration bus and the Amazon CloudWatch log groups — can use the key.

### Third-Party Credentials Supplied in Configuration

Two third-party credentials can be supplied as configuration values: the HuggingFace access token used by the NVIDIA pipelines and the Image to 3D pipeline (`useNvidiaCosmos.huggingFaceToken`, `useNvidiaCosmos3.huggingFaceToken`, `useNvidiaGr00t.huggingFaceToken`, `useNvidiaFoundationFlow.huggingFaceToken`, `useImageTo3d.huggingFaceToken`) and the Physna OAuth2 client secret (`usePhysnaSync.clientSecret`). For each, VAMS creates an empty AWS Secrets Manager secret and populates it at deployment time through a custom resource whose Lambda carries the value in its code asset, which keeps the value out of the synthesized CloudFormation template, its resource properties, and every environment variable. The code asset still holds the value in cleartext and the CDK assets bucket keeps it.

The recommended way to give these pipelines the HuggingFace token is `huggingFaceTokenSecretArn`, the complete ARN of a Secrets Manager secret you create and manage: VAMS then creates no secret and no populate resource, the value never enters the config file or an asset, and the pipeline's container execution role is granted read on that one secret only. The token value in `huggingFaceToken` is still accepted, for example for a test deployment, and `cdk synth` prints a warning for each enabled pipeline that uses it. Switching an existing deployment from the token value to the ARN leaves the old value in the CDK assets bucket, so rotate the token on the HuggingFace side when you switch.

The value is still present in that Lambda's deployment package. Two consequences follow, and both are properties of passing a credential through synthesis rather than of the Secrets Manager secret:

-   **`lambda:GetFunction` is sufficient to read it.** That action is part of the AWS managed `ReadOnlyAccess` and `ViewOnlyAccess` policies, and it returns a download URL for the deployment package. A principal holding it does not need `secretsmanager:GetSecretValue` or `kms:Decrypt` on the secret.
-   **A rotated credential remains readable in the CDK assets bucket.** CDK assets are content-addressed and are not garbage collected, so changing the value in configuration uploads a new asset and leaves the previous one in `cdk-hnb659fds-assets-<account>-<region>`.

Where a credential must be reachable only through Secrets Manager, create the secret out of band and have VAMS reference it. The Physna add-on supports this with `app.addons.usePhysnaSync.credentialsSecretArn`; on that path no credential passes through synthesis and the populate custom resource is not created. The NVIDIA Cosmos (Predict, Reason and Transfer), Cosmos 3 and Gr00t pipelines and the Image to 3D pipeline support this with `huggingFaceTokenSecretArn`, described above. A HuggingFace token given as the literal `huggingFaceToken` does pass through synthesis: scope `lambda:GetFunction` and access to the CDK assets bucket accordingly, and rotate the token on the HuggingFace side when a principal's access is revoked.

The temporary directory that carries a credential into a code asset is removed as soon as CDK has staged it, so a build or CI host does not accumulate cleartext copies across synthesis runs.

### Encryption in Transit

All data in transit is encrypted using TLS:

-   **Amazon S3 bucket policies** enforce TLS by denying all `s3:*` actions when `aws:SecureTransport=false`
-   **Amazon SNS topics** enforce SSL with the `enforceSSL` property
-   **Amazon SQS queues** enforce SSL with the `enforceSSL` property
-   **Amazon API Gateway** uses HTTPS endpoints exclusively, with a security policy that sets the minimum TLS version
-   **Amazon CloudFront / Application Load Balancer** terminates TLS at the edge

The following bucket policy statement is applied to every Amazon S3 bucket in VAMS:

```json
{
    "Effect": "Deny",
    "Principal": "*",
    "Action": "s3:*",
    "Resource": ["arn:{partition}:s3:::bucket-name/*", "arn:{partition}:s3:::bucket-name"],
    "Condition": {
        "Bool": { "aws:SecureTransport": "false" }
    }
}
```

#### REST API TLS Security Policy

A security policy is a predefined combination of minimum TLS version and cipher suites that Amazon API Gateway offers during the TLS handshake. VAMS sets one on the REST API resource itself, so it applies to the default `execute-api` endpoint the API serves from rather than only to a custom domain name. It governs connections made to API Gateway; a request that reaches the API through the Amazon CloudFront distribution at `/api/*` negotiates TLS with CloudFront first (see [Amazon CloudFront Viewer TLS](#amazon-cloudfront-viewer-tls)).

| Deployment                                               | Security policy                          | TLS versions accepted |
| -------------------------------------------------------- | ---------------------------------------- | --------------------- |
| Commercial                                               | `SecurityPolicy_TLS13_1_2_2021_06`       | TLS 1.3, TLS 1.2      |
| GovCloud and EU Sovereign Cloud (`app.govCloud.enabled`) | Partition and Region default (unchanged) | TLS 1.3, TLS 1.2      |

In the commercial partition, a Regional REST API would otherwise default to the `TLS_1_0` policy, which accepts TLS 1.0 and TLS 1.1. VAMS raises the floor to `SecurityPolicy_TLS13_1_2_2021_06`, which accepts TLS 1.3 and TLS 1.2 and rejects TLS 1.1 and TLS 1.0. That policy stays compatible with every supported fronting mode: Amazon CloudFront negotiates at most TLS 1.2 to a custom origin, so a TLS 1.3-only policy would fail every `/api/*` origin handshake.

This policy is an enhanced policy, identified by the `SecurityPolicy_` prefix, and requires an endpoint access mode. VAMS sets `BASIC` rather than `STRICT`: the CloudFront `/api/*` origin request, the ALB redirect to `execute-api`, and direct `execute-api` access are cross-host or cross-endpoint-type by design, and `STRICT` rejects requests that do not originate from the same endpoint type with a matching SNI host.

The GovCloud mode, which AWS European Sovereign Cloud deployments also enable for their partition guardrails, leaves the security policy unset so the API keeps the default its partition and Region apply. Those partitions do not offer the `TLS_1_0` policy for Regional APIs, and APIs created there are FIPS-compliant by default, so the minimum version is already TLS 1.2 without VAMS asserting a specific policy.

Changing a security policy takes about 15 minutes to propagate. The API remains invocable while its status is `UPDATING`. To see which TLS version and cipher a client negotiated, use the `$context.tlsVersion` and `$context.cipherSuite` variables in the API access logs.

The optional REST API custom domain (`app.api.apiGatewayRest.customDomain`) is a Regional custom domain name with the same security policy and endpoint access mode in the commercial partition, and the `TLS_1_2` policy in the GovCloud mode, so the minimum version is TLS 1.2 on the custom domain as well. Its certificate is an AWS Certificate Manager certificate in the deployment Region.

#### Amazon CloudFront Viewer TLS

The Amazon CloudFront security policy sets the minimum TLS version and the ciphers CloudFront offers to viewers. Which policy applies depends on the domain the distribution serves:

| Web domain                                                           | Security policy             | TLS versions accepted              |
| -------------------------------------------------------------------- | --------------------------- | ---------------------------------- |
| Default `*.cloudfront.net` domain (`customDomain.enabled: false`)    | `TLSv1`, set by CloudFront  | TLS 1.3, TLS 1.2, TLS 1.1, TLS 1.0 |
| Custom domain with an ACM certificate (`customDomain.enabled: true`) | `TLSv1.2_2021`, set by VAMS | TLS 1.3, TLS 1.2                   |

On the default domain the distribution uses the CloudFront certificate, and CloudFront always applies the `TLSv1` policy there; a distribution cannot raise that floor. VAMS therefore sets the security policy only when `app.useCloudFront.customDomain` supplies a certificate.

The policy covers every path on the distribution, including the API at `/api/*`. On the default domain a client can therefore reach the API through the web URL at TLS 1.0, while the `execute-api` endpoint and the REST API custom domain keep the TLS 1.2 floor described in [REST API TLS Security Policy](#rest-api-tls-security-policy). To refuse TLS 1.1 and TLS 1.0 on the web application and on `/api/*`, configure a custom domain (see [Amazon CloudFront](../deployment/configuration-reference.md#amazon-cloudfront-appusecloudfront) in the configuration reference). The GovCloud mode (AWS GovCloud (US) and the AWS European Sovereign Cloud) refuses `app.useCloudFront.enabled`; those deployments serve the web application from the Application Load Balancer instead.

#### Application Load Balancer Listener TLS

When the web application is served through the Application Load Balancer (`app.useAlb.enabled`), its HTTPS listener on port 443 uses the security policy below. Both policies accept TLS 1.3 and TLS 1.2 and reject TLS 1.1 and TLS 1.0, so a client that supports only TLS 1.1 or TLS 1.0 cannot connect.

| Partition                                              | Security policy                                   | Ciphers                                                                                           |
| ------------------------------------------------------ | ------------------------------------------------- | ------------------------------------------------------------------------------------------------- |
| Commercial and AWS European Sovereign Cloud            | `ELBSecurityPolicy-TLS13-1-2-2021-06`             | TLS 1.3: AES-GCM and ChaCha20-Poly1305. TLS 1.2: ECDHE with AES-GCM or AES-CBC (SHA-256, SHA-384) |
| AWS GovCloud (US), whether or not `app.useFips` is set | `ELBSecurityPolicy-TLS13-1-2-Res-FIPS-PQ-2025-09` | FIPS-approved only. TLS 1.3: AES-GCM. TLS 1.2: ECDHE with AES-GCM                                 |

The GovCloud policy is the FIPS policy Elastic Load Balancing recommends. It also offers hybrid post-quantum key exchange on TLS 1.3 to clients that support it; other clients use classical key exchange. A client that offers no TLS 1.3 AES-GCM cipher or TLS 1.2 ECDHE AES-GCM cipher cannot connect to the web application in GovCloud; the policy accepts no TLS 1.2 cipher with RSA key exchange, such as `AES128-GCM-SHA256`. A client must also offer a FIPS-approved key exchange group (`secp256r1` or `secp384r1`, for example) or one of the policy's hybrid post-quantum groups; a client that offers only X25519 for key exchange cannot connect. In any other partition VAMS sets no policy, and the listener keeps the default security policy Elastic Load Balancing applies there. The port 80 listener only redirects to HTTPS and carries no security policy.

### Data Sent to Amazon Bedrock

Two features send content to Amazon Bedrock in the deployment's own AWS account and Region: the SYSTEM GenAI metadata pipeline sends rendered views or video keyframes, extracted text excerpts, file attributes, and — when the template tag `SEED_WITH_EXISTING_METADATA` is `true` — the existing metadata of the file, its asset, and its database to the configured analysis model (or, for a request without images, the text model when one is set), and — when vector search is enabled — the composed embedding text, which always carries that existing metadata, to the embeddings model; its asset summary sends the titles, descriptions, keywords, and categories the pipeline wrote on an asset's files, with the asset's name, description, tags, and existing metadata, to the text model or the analysis model; natural-language search sends each query string to the embeddings model. The asset summary reads the files' metadata and the metadata schema with the identity of the user who runs it, so a summary carries only what that user may read. Requests use the deployment's Lambda roles over TLS, and Amazon Bedrock does not use customer content to train models or share it with model providers. Renders and keyframes are transient objects under the auxiliary bucket's execution prefix; embedding documents are deleted by the vector indexer once written to the vector table. Review the model provider's terms recorded in [Notices](../additional/notices.md) before enabling either feature.

#### Amazon Bedrock guardrail

File text, user-entered metadata, and asset descriptions are untrusted prompt content, so the deployment creates an Amazon Bedrock guardrail for the SYSTEM GenAI metadata pipeline by default (`app.pipelines.useSystemGenAiMetadata.bedrockGuardrail.create.enabled`) and sends every analysis prompt with it. Configuration validation refuses, in every partition, a pipeline that calls Amazon Bedrock (the GenAI analysis or vector search) while it neither creates a guardrail nor names an operator-owned one. The created guardrail carries a prompt-attack content filter on the prompt (`create.promptAttackInputStrength`, `LOW` by default and never `NONE`) and, because metadata generation does not need personal data, sensitive-information filters that anonymize (or, with `create.piiFilter: block`, block) email addresses, phone numbers, person names, postal addresses, US Social Security numbers, payment card numbers, AWS access and secret keys, and passwords in both the prompt and the model response. The pipeline tags the untrusted blocks of each Converse call as guard content so the filters evaluate them, and — because the embeddings model accepts no guardrail on its own invocation — the embedding step screens the composed text and every content chunk through the guardrail's `ApplyGuardrail` operation first and embeds and stores the text the guardrail returns, so a masked entity is a type token in the vector table's `sourceText` as well. A guardrail attached to a Converse call does not evaluate the tool input a model returns, so when the analysis or the asset summary asks for structured output (with a metadata schema in the run), the pipeline screens the tool answer through `ApplyGuardrail` as model output before it reads it. The analysis function, the asset summary's summarize function and, while vector search is enabled, the video window and embedding functions are the only principals granted `bedrock:ApplyGuardrail`, on that guardrail's ARN only. A blocked prompt or response reports the file skipped (`skipped: content filter`, code `BedrockGuardrailIntervened`) without the matched text and without failing the execution, and so does a blocked embedding text; a masked one completes normally, with the entities replaced by their type tokens and the masked types recorded on the execution's analysis summary and embedding summary, and every successful call logs the filters that acted by side, policy, type, and action.

The guardrail is encrypted with the deployment's KMS key when `app.useKmsCmkEncryption.enabled` is `true` (the AWS-managed Amazon Bedrock key otherwise). Amazon Bedrock authorizes that key through the principals that create and use the guardrail rather than through a service principal: the role that deploys the stack needs `kms:Decrypt`, `kms:GenerateDataKey`, `kms:DescribeKey`, and `kms:CreateGrant` on the key — the key policy delegates to the account, and the default AWS CDK bootstrap role carries them — and the analysis functions hold `kms:Decrypt` through the standard VAMS key grant. No Amazon Bedrock service principal is added to the key policy. The commercial and AWS GovCloud (US) templates ship with `create.enabled` `true`. The AWS European Sovereign Cloud template ships it `false`, with the pipeline off and set to the attributes-only layer, which calls no Amazon Bedrock model; turning on the GenAI analysis there requires a guardrail. An operator-owned guardrail can replace the created one through `guardrailIdentifier` and `guardrailVersion`; see the [pipeline page](../pipelines/system-genai-metadata.md#amazon-bedrock-guardrail).

## Content Security Policy (CSP)

VAMS generates a dynamic Content Security Policy for the web application based on the deployment configuration. The CSP is constructed at AWS CDK synthesis time and applied to the web distribution.

### Base CSP Directives

| Directive         | Sources                                                                      |
| ----------------- | ---------------------------------------------------------------------------- |
| `base-uri`        | `'none'`                                                                     |
| `default-src`     | `'none'`                                                                     |
| `script-src`      | `'self'`, `'unsafe-hashes'`, `'wasm-unsafe-eval'`, per-script SHA-256 hashes |
| `style-src`       | `'self'`, `'unsafe-inline'`                                                  |
| `connect-src`     | `'self'`, `blob:`, `data:`, API Gateway URL, AWS service hosts wildcard      |
| `worker-src`      | `'self'`, `blob:`, `data:`                                                   |
| `img-src`         | `'self'`, `blob:`, `data:`, AWS service hosts wildcard                       |
| `media-src`       | `'self'`, `blob:`, `data:`, AWS service hosts wildcard                       |
| `object-src`      | `'none'`                                                                     |
| `frame-src`       | `'self'`, `blob:`, AWS service hosts wildcard                                |
| `frame-ancestors` | `'self'`                                                                     |
| `font-src`        | `'self'`                                                                     |
| `manifest-src`    | `'self'`                                                                     |

:::note[AWS service hosts wildcard]
`connect-src`, `img-src`, `media-src` and `frame-src` carry one source, `https://*.<suffix>`, where `<suffix>` is the DNS suffix of the deployment's partition (`amazonaws.com` in the commercial and GovCloud partitions, `amazonaws.com.cn`, `amazonaws.eu` and the isolated partitions' own suffixes elsewhere). The browser fetches presigned Amazon S3 URLs directly, and an asset bucket can be in any Region of the partition (see [Cross-Region buckets](../deployment/external-s3-setup.md#cross-region-buckets)). A CSP wildcard matches only the leading label, and the Region is a label inside the S3 host (`s3.us-west-2.amazonaws.com`), so no narrower single source covers every Region. The wildcard also covers virtual-hosted bucket hosts and `s3-accelerate` hosts.

| Partition                 | Wildcard source in the four directives |
| ------------------------- | -------------------------------------- |
| `aws` (commercial)        | `https://*.amazonaws.com`              |
| `aws-us-gov` (GovCloud)   | `https://*.amazonaws.com`              |
| `aws-cn` (China)          | `https://*.amazonaws.com.cn`           |
| `aws-eusc` (EU Sovereign) | `https://*.amazonaws.eu`               |
| `aws-iso`                 | `https://*.c2s.ic.gov`                 |
| `aws-iso-b`               | `https://*.sc2s.sgov.gov`              |
| `aws-iso-e`               | `https://*.cloud.adc-e.uk`             |
| `aws-iso-f`               | `https://*.csp.hci.ic.gov`             |

The suffix comes from the partition's Amazon S3 hostname in the service table. The source admits every service host under that suffix. Synthesis fails, naming the partition, if a table row does not have the shape `s3.{region}.<suffix>` or its suffix has fewer than two labels or is a bare public suffix such as `com`, so a bad row can never emit `https://*.com`. Only the commercial partition has been verified in a live browser; the other partitions are verified by synthesis-time tests of the emitted policy.

Trade-off: in those four directives the policy admits every AWS service host in the partition, including a bucket or API in another account. The earlier rule already admitted any bucket in the deployment Region, including one in another account. `script-src`, `worker-src`, `object-src`, `style-src` and `font-src` do not carry the wildcard, so a page cannot load script from these hosts. Operators who added another Region's S3 host to `cspAdditionalConfig.json` can remove it.

**Accepted behaviour.** The project accepts the partition-wide source in `connect-src`, `img-src`, `media-src` and `frame-src` as documented here ([#1616](https://github.com/awslabs/visual-asset-management-system/issues/1616)). It admits every service host of the partition so that presigned URLs for a bucket in any Region work. These directives limit where a page may send requests and what it may show or frame. They do not decide what script runs in the page: `script-src` is `'self'`, `'unsafe-hashes'`, `'wasm-unsafe-eval'` and the hashes of the build's inline scripts, plus `'unsafe-eval'` only with `allowUnsafeEvalFeatures`, so a script that was not part of the build cannot run to use them.
:::

:::note[Web workers]
`worker-src` permits `'self'`, so a viewer can run a decoder in a same-origin web worker. The TIFF/TGA Image Viewer does: its worker is a content-hashed file served from the web application's own `assets/` path (`rasterWorker-<hash>.js`), not a `blob:` or `data:` script, and it loads no other origin. It needs no CSP change and no `allowUnsafeEvalFeatures`: the decoders (`utif2`, `tga-js`, `pako`) are pure JavaScript. If the worker file is blocked or stale, the viewer decodes on the page instead.
:::

:::note[Framing directives]
`frame-src` controls which documents VAMS may load into an `<iframe>`; `'self'` plus `blob:` covers same-origin iframe viewers (such as the SuperSplat editor served under `/viewers/supersplat/`) and Blob-URL iframes. A viewer that frames a third-party document needs that document's origin added as well, which is what the Physna Sync add-on contributes in the conditional table below. `frame-ancestors 'self'` controls who may embed VAMS pages in a frame — same-origin only, so external sites cannot frame VAMS (clickjacking protection is preserved) while VAMS-hosted iframe viewers still work. The CloudFront distribution sets a matching `X-Frame-Options: SAMEORIGIN` response header as the legacy equivalent of `frame-ancestors`.
:::

:::note[Inline scripts are allowed by hash]
`script-src` permits the inline `<script>` blocks in the web application's `index.html` by SHA-256 hash
rather than by the `'unsafe-inline'` keyword, so an inline script injected into a page is still blocked. A
hash source matches only the exact script bytes it was computed from, and the hash list is generated from
the built HTML rather than maintained by hand.

The hash list is specific to `index.html`. The policy is delivered as a response header for the whole web
distribution, so it also governs the other HTML documents served from the web bucket — including the
SuperSplat editor's own `index.html` under `/viewers/supersplat/`, whose upstream inline script carries
no hash and therefore does not run. That block removes the offline-cache service worker that earlier
SuperSplat releases installed; the editor itself loads from an external script file, which `'self'` matches. A served document that
requires an inline script needs hashes computed from that document.

A Content Security Policy may allow inline script by hash **or** by `'unsafe-inline'`, never both — when a
hash source is present, browsers ignore the keyword. The two are therefore not additive, and `script-src`
carries `'unsafe-inline'` in no deployment configuration: the hashes are the mechanism, and the keyword
alongside them would be ignored. An `'unsafe-inline'` entry added to `scriptSrc` through the extensible CSP
configuration is rejected with a warning at synthesis time for the same reason.

Two other `'unsafe-*'` sources do appear in `script-src`, neither of which permits an arbitrary inline
script. `'unsafe-hashes'` is unconditional and extends hash matching to inline event handlers and
`javascript:` URLs. `'wasm-unsafe-eval'` is also unconditional — it permits WebAssembly compilation for the
WASM-based viewer plugins and is not an inline-script keyword, so it neither relies on nor competes with the
hash sources. The broader `'unsafe-eval'`, which those viewers' JavaScript loaders also require, is added
when `app.webUi.allowUnsafeEvalFeatures` is enabled.
:::

### Conditional CSP Sources

| Condition                        | Added Sources                                                                                                                                    |
| -------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------ |
| Amazon Cognito enabled           | Cognito IDP and Identity endpoints in `connect-src`                                                                                              |
| SAML enabled                     | Cognito auth domain in `connect-src`                                                                                                             |
| External OAuth IDP               | IDP auth provider URL in `connect-src`                                                                                                           |
| `allowUnsafeEvalFeatures = true` | `'unsafe-eval'` in `script-src` (required for certain 3D viewer plugins)                                                                         |
| Amazon Location Service enabled  | Maps endpoint in `connect-src`                                                                                                                   |
| API custom domain enabled        | `https://{domainHost}` of `app.api.apiGatewayRest.customDomain` in `connect-src`, beside the API Gateway URL                                     |
| Physna Sync add-on enabled       | Physna viewer origin in `connect-src` and `frame-src`. The add-on adds no `script-src` source, and in particular no `'unsafe-inline'`            |
| Miris Streaming add-on enabled   | `https://*.miris.com`, `wss://*.miris.com` and `https://*.miris-content.com` in `connect-src`, and `blob:` in `script-src` for the Miris web SDK |

:::note[The Physna add-on does not relax inline-script protection]
The Physna viewer embeds Physna's hosted viewer URL directly as the `src` of an `<iframe>`, so the framed
document is cross-origin and loads under **Physna's** Content Security Policy. Its inline `<script>` blocks
are governed by that policy, not by the VAMS policy, which is why the add-on needs only the Physna origin in
`frame-src` and `connect-src`.

Relaxing `script-src` would not reach the viewer. Only a `blob:` or `srcdoc` document inherits the embedding
page's policy; a cross-origin `src` does not. Adding `'unsafe-inline'` for the add-on would therefore have no
effect inside the iframe, and none on a VAMS page either, since the hash sources make browsers ignore the
keyword. The hash-based protection is identical whether or not the add-on is enabled.
:::

An add-on's own pages describe what each of its sources permits and why it needs them; see the [Add-ons Overview](../developer/addons-overview.md).

### Extensible CSP

Additional CSP sources can be configured via `infra/config/csp/cspAdditionalConfig.json`. This JSON file supports adding entries to `connectSrc`, `scriptSrc`, `workerSrc`, `imgSrc`, `mediaSrc`, `fontSrc`, `styleSrc`, and `frameSrc` arrays.

Entries are screened when the file is read at synthesis time. A non-string or empty entry is skipped with a warning, as is an `'unsafe-inline'` entry in `scriptSrc` — the inline-script hashes make browsers ignore that keyword, so accepting it would lengthen the policy without permitting anything. Inline script in a served document is permitted by adding a hash computed from that document. Every other source, including a script origin and `'unsafe-eval'`, merges into its directive as written.

### Policy size on the Application Load Balancer path

The two web distributions deliver the policy by different mechanisms with different size limits, and the tighter of the two belongs to the Application Load Balancer. The ALB carries the whole policy in a single listener attribute, whose value Elastic Load Balancing limits to 1 KB; a CloudFront response-headers policy allows 1,783 bytes. The shipped policy measures 794 bytes (GovCloud) and 790 bytes (EU Sovereign), leaving roughly 230 bytes on the ALB path — about three further inline-script hashes, or two to three further host sources. With `app.webUi.allowUnsafeEvalFeatures` true the policy carries `'unsafe-eval'` in `script-src` and measures 808 bytes (GovCloud) and 804 bytes (EU Sovereign), still under the 1 KB listener limit, and a unit test keeps both policies under it. In a restricted partition `getConfig()` also warns when the flag is true, so the operator confirms that the partition's accreditation permits `'unsafe-eval'`.

A policy that exceeds the limit is rejected at synthesis time with a message naming its measured size, so the constraint surfaces before deployment rather than as a load balancer error or a truncated header. Because the limit belongs to the delivery mechanism rather than to the policy, the check applies only where an ALB serves the web front. Restricted partitions use the ALB exclusively, so a deployment that adds several CSP sources should confirm the size there.

### Amazon S3 Transfer Acceleration and the CSP

When [Amazon S3 Transfer Acceleration](../deployment/s3-transfer-acceleration.md) is on for an asset bucket, the browser loads files from `<bucket>.s3-accelerate.amazonaws.com`. The `https://*.amazonaws.com` source for the partition that the S3 entries in `connect-src`, `img-src`, `media-src` and `frame-src` use (fix #1616) admits that host, so the feature adds no source and does not change the policy length.

## Web Response Security Headers

Both web distributions set the same security response headers, so neither delivery path is the weaker one.

| Header                      | Value                                 | Purpose                                                                          |
| --------------------------- | ------------------------------------- | -------------------------------------------------------------------------------- |
| `Content-Security-Policy`   | Generated per deployment (see above)  | Restricts the origins each resource type may load from                           |
| `Strict-Transport-Security` | `max-age=63072000; includeSubDomains` | Requires HTTPS for two years, including subdomains                               |
| `X-Content-Type-Options`    | `nosniff`                             | Prevents MIME-type sniffing of served objects                                    |
| `X-Frame-Options`           | `SAMEORIGIN`                          | Legacy equivalent of `frame-ancestors 'self'`; permits VAMS's own iframe viewers |

CloudFront delivers these through a response-headers policy; the ALB delivers them as listener attributes. The ALB path additionally suppresses the load balancer's own `Server` response header, which names the infrastructure without serving the application.

Two headers are available only on the CloudFront path. `Cross-Origin-Embedder-Policy: credentialless` and `Cross-Origin-Opener-Policy: same-origin` establish cross-origin isolation, which a viewer plugin needs in order to use `SharedArrayBuffer`. An Application Load Balancer emits only its documented set of response headers and cannot add arbitrary ones, so a deployment that requires cross-origin isolation for a viewer needs the CloudFront distribution.

## IP Range Restrictions

The custom Lambda authorizer supports optional IP-based access control. When `authProvider.authorizerOptions.allowedIpRanges` is configured with one or more CIDR ranges, the authorizer validates the source IP of each request against the allowlist before proceeding with JWT validation. API Gateway then caches no authorizer decision, so the authorizer runs on every API request.

## Presigned URL Network Restrictions

VAMS supports optional network restrictions on Amazon S3 presigned URL access through bucket policies. When `app.assetBuckets.presignedUrlNetworkRestrictions` is configured with `allowedIpRanges` (CIDR blocks) or `allowedVpceIds` (Amazon S3 interface or gateway VPC endpoint IDs), these restrictions are enforced as bucket policy deny statements on the VAMS-created asset bucket and the auxiliary bucket. The restrictions apply only to presigned (query-string authenticated) requests, leaving backend operations and presigned URL lifetimes unchanged.

-   **Allowed IP ranges** — Array of CIDR blocks (for example, `["192.168.1.0/24"]`). Requests are evaluated against the `aws:SourceIp` condition key. Presigned requests reach Amazon S3 over IPv4, so list IPv4 ranges; see the [presigned URL restriction object](../deployment/configuration-reference.md#presigned-url-restriction-object) for why an IPv6 range never matches.
-   **Allowed VPC endpoint IDs** — Array of Amazon S3 VPC endpoint IDs (for example, `["vpce-1234abcd"]`). Accepts both interface and gateway VPC endpoint IDs. Requests are evaluated against the `aws:SourceVpce` condition key.

The two restriction types are mutually exclusive — configuration validation rejects setting both, because a request arrives either over the public path (`aws:SourceIp`) or through a VPC endpoint (`aws:SourceVpce`). Empty or omitted arrays mean no restrictions; no policy statement is emitted. The deny statement conditions include `StringEquals s3:authType=REST-QUERY-STRING` to scope it to presigned requests only, and `BoolIfExists aws:ViaAWSService=false` to exclude AWS service-to-service calls. All VAMS backend Lambda and pipeline operations use SDK header authentication and are never affected by these restrictions.

Enforcement occurs at URL use time. Restriction changes applied through a redeployment take effect immediately for all URLs, including those that were issued before the restriction change and have not yet expired.

For external (imported) asset buckets, VAMS does not apply resource policies to buckets it does not own. To restrict presigned URLs on an external bucket, the bucket owner applies an equivalent deny statement manually to the bucket policy. See [External Amazon S3 bucket setup](../deployment/external-s3-setup.md) for the complete statement and instructions.

Transfer Acceleration changes how these restrictions apply. A request through the accelerate endpoint reaches S3 from the client's public address, never through a VPC endpoint, so `allowedVpceIds` cannot be combined with an accelerated bucket (configuration validation rejects it). See the restrictions section of the [Transfer Acceleration page](../deployment/s3-transfer-acceleration.md#presigned-url-network-restrictions) for `allowedIpRanges`, and for which buckets the restriction covers.

For custom bucket policy statements beyond network restrictions, `infra/config/policy/s3AdditionalBucketPolicyConfig.json` applies an operator-defined statement to all VAMS-created buckets. See the [configuration reference](../deployment/configuration-reference.md) for details.

## AWS WAF and Rate Limiting

When `app.useWaf` is enabled, AWS WAF protects the Amazon API Gateway API and — when present — the Amazon CloudFront distribution or Application Load Balancer. The rules come from `infra/config/policy/wafPolicyConfig.json` and apply identically to the CloudFront-scoped and regional web ACLs. An enabled add-on can relax individual managed rules on its own routes in both web ACLs, the regional one and, on a CloudFront deployment, the CloudFront one; the add-on's page lists them (see [Add-ons Overview](../developer/addons-overview.md)). The shipped policy enforces the AWS Common Rule Set, Known Bad Inputs, and Amazon IP Reputation List in block mode, plus a rate-based rule.

The rate-based rule limits each client to a fixed number of requests per rolling 5-minute window. It aggregates on the address AWS WAF observes on the connection. An `X-Forwarded-For` aggregation key is not applied: the header is supplied by the caller and can be rotated to evade the limit, and AWS WAF omits a request that omits the header from the rule's evaluation altogether. Requests arriving through an Application Load Balancer, or a shared corporate NAT gateway or VPN egress address therefore share a counter. On a CloudFront deployment, CloudFront adds a per-deployment origin verification header to the API requests it forwards, and the regional web ACL's rate-based rule counts only requests without a valid value, so requests through CloudFront are counted per viewer address by the CloudFront-scoped web ACL rather than per CloudFront edge address. The limit is set well above a single active user's normal request rate — VAMS issues many requests per user action (live execution-status polling, multi-part uploads, and large-file viewer streaming) — so that legitimate use is not throttled while request floods are still stopped.

On a CloudFront deployment the origin verification value is an AWS Secrets Manager secret, generated per deployment and rotated automatically every 45 days. A rotation function sets the regional web ACL to accept the new and the previous value, then points the distribution's origin header at the new value, so requests keep being recognised while the change reaches every CloudFront edge location. The previous value stays accepted until the next rotation, so a value is accepted for at most two rotation intervals (about 90 days). See [Rotation of the API origin verification secret](aws-resources.md#rotation-of-the-api-origin-verification-secret) for how to check rotation and why not to deploy during one. The REST authorizer's client-address resolution uses the same header. The value is referenced in the CloudFormation templates only through `{{resolve:secretsmanager:...}}` dynamic references, and the regional web ACL log and the VAMS logs redact the header.

When the rate-based rule blocks a request, AWS WAF returns HTTP `429 Too Many Requests` with a small JSON body. This is the correct throttle status and is deliberately distinct from the `403 Forbidden` returned for an authorization denial, so a throttled request is never mistaken for a permission failure. On the REST API, Amazon API Gateway renders the block through its `WAF_FILTERED` gateway response, which keeps the rule's `429` and adds `Access-Control-Allow-Origin` and `Access-Control-Allow-Headers`. The web application calls the API Gateway endpoint cross-origin in every topology, because it sends its API requests to the base URL that `/api/amplify-config` returns — the `execute-api` invoke URL, or the API custom domain when one is configured — so those headers are what let a browser read the `429`. The WAF response does not repeat them — a second copy would give `Access-Control-Allow-Origin` two values, which browsers reject. It carries `Retry-After: 1` and `Access-Control-Expose-Headers: Retry-After`, because `Retry-After` is not a CORS-safelisted response header and a cross-origin caller cannot read it without the exposure. A throttled CORS preflight (`OPTIONS`) request still fails, because AWS WAF answers it before the API's MOCK integration and a preflight requires a success status. The VAMS web application and the VAMS CLI both treat `429` as a transient, retryable condition — they honor the `Retry-After` header and retry with backoff rather than forcing re-authentication. Tune the limit and the response code in `wafPolicyConfig.json`; see the [configuration reference](../deployment/configuration-reference.md).

### Requests the web ACL blocks

When a managed rule blocks a request at the API Gateway stage, API Gateway answers HTTP `403` with a JSON body that names AWS WAF as the source and carries API Gateway's extended request ID (the `WAF_FILTERED` gateway response):

```json
{
    "message": "Request blocked by the deployment's AWS WAF web ACL",
    "blockedBy": "waf",
    "requestId": "E7BBKGcCvHcEXAMPLE="
}
```

A rule with its own custom response, such as the rate-based rule's `429`, returns that response instead. The body tells a block apart from an authorization denial, which also answers `403`, and the VAMS clients present it as a block:

-   The VAMS CLI reports `Request Blocked` after sending the request once, with exit code `1` and, under `--json-output`, the `error_type` `RequestBlockedError` with `blockedBy` and `requestId`. It does not refresh the token, retry or clear stored credentials, because signing in again does not change the result. A bare `403 Forbidden` from API Gateway on a signed-in request is reported the same way with `blockedBy` `waf-or-stage`, because both a web ACL block without this body and a base URL that names no deployed stage answer that way. See [Request Blocked (AWS WAF)](../cli/troubleshooting/general.md#request-blocked-aws-waf).
-   The VAMS MCP server returns the tool error with the `error_type` `RequestBlockedError` and the same `blockedBy` and `requestId` fields.
-   The VAMS web application shows the block's message with the request ID, `Request blocked by the deployment's AWS WAF web ACL (request ID ...)`, rather than a permission message. The Potree and Cesium 3D Tileset viewers show it for a blocked preview or tileset request too. A block on a request's URI path also blocks the browser's CORS preflight for it, so the browser reports a network error with no status, and those viewers report that the request failed before VAMS answered it.

An administrator finds the request by its ID in the web ACL's `aws-waf-logs-vams-*` log group, where its record carries the ID as `httpRequest.requestId` and names the rule that matched; the response carries the same ID in its `x-amz-apigw-id` header. The web ACL's sampled requests carry no request ID, so a request is matched there by its time, URI and client IP.

### Rule policy validation

`getConfig()` validates `wafPolicyConfig.json` at synthesis so a policy that would leave the deployment unprotected is rejected rather than deployed. Only an absent file falls back to the built-in count-only rules, and that fallback warns; a file that exists but cannot be read, or that is not valid JSON, fails the synthesis. Validation then rejects the structural mistakes AWS WAF itself rejects mid-deployment — a rule group missing `name`, `vendorName`, or `managedRuleGroupName`, a non-integer or duplicated `priority` (managed rule groups and rate-based rules share one priority space), a rate-based rule without a positive `limit`, an unrecognized `ruleActionOverrides` action, and a policy declaring no rules at all.

A policy that is structurally valid but sets `block: false` on every managed rule group produces a warning rather than an error, because counting a rule group's matches is how its false-positive rate is measured against real traffic before it is enforced.

## IAM Least Privilege

Each Lambda function receives an individually scoped IAM execution role:

-   **Amazon DynamoDB permissions** are granted per-table using `grantReadData()` or `grantReadWriteData()`
-   **Amazon S3 permissions** are granted per-bucket using `grantRead()` or `grantReadWrite()`
-   **AWS KMS permissions** are granted only when CMK encryption is enabled
-   **Amazon CloudWatch Logs** permissions cover only the specific audit log groups

:::warning[No Wildcard Resource ARNs]
Lambda execution roles do not receive `Resource: "*"` for data operations. All permissions are scoped to specific table ARNs, bucket ARNs, or log group ARNs.
:::

### Login Profile Role Synchronization

The execution role of the `authLoginProfile` Lambda function holds write access to the Amazon DynamoDB user roles table that stores role assignments, although the shipped handler writes only the user profile table. The grant is deliberate. `customAuthProfileLoginWriteOverride` in `backend/backend/customConfigCommon/customAuthLoginProfile.py` is the supported extension point for identity-provider-specific login behavior, and organizations commonly override it to synchronize a user's VAMS role assignments from an external identity provider on each sign-in. Because the permission is already in place, such an override needs no infrastructure change. See [Login profile](../developer/security.md#login-profile--customauthprofileloginwriteoverride) in the developer guide for the hook's contract.

:::warning[Role Assignment Trust Boundary]
An override that writes role assignments determines which VAMS roles a user holds, and Casbin evaluates those assignments on every subsequent request. Validate what the override writes: map only the identity provider groups the deployment recognizes onto known VAMS role names, and discard anything else, so an attribute controlled by the identity provider cannot become an unintended VAMS grant.
:::

### IAM Aspects

VAMS applies two AWS CDK aspects to all IAM roles in the stack:

| Aspect                 | Purpose                                                                                                                                                                                                                                     |
| ---------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **IamRoleTransform**   | Applies the role name prefix to core stack roles, and the permissions boundary from `cdk.json` to every IAM role in the app. See [IAM role customization](../deployment/configuration-reference.md#iam-role-customization-environmentsaws). |
| **LogRetentionAspect** | Forces one-year retention on all Amazon CloudWatch Log Groups                                                                                                                                                                               |

## CDK Nag Enforcement

All VAMS stacks are checked against the AWS Solutions security rules (`AwsSolutionsChecks`) provided by the `cdk-nag` library. CDK Nag is always enabled and runs during AWS CDK synthesis.

### Suppression Requirements

Every CDK Nag suppression must include a detailed justification explaining why the suppression is acceptable in the VAMS deployment context. Unjustified suppressions are not permitted.

### Common Suppressed Rules

| Rule ID             | Reason                                                                                                              |
| ------------------- | ------------------------------------------------------------------------------------------------------------------- |
| `AwsSolutions-IAM5` | Amazon S3 `grantReadWrite` generates wildcard actions; scoped to VAMS buckets                                       |
| `AwsSolutions-IAM4` | Managed policies (`AWSLambdaBasicExecutionRole`, `AWSLambdaVPCAccessExecutionRole`) used for Lambda                 |
| `AwsSolutions-L1`   | Lambda runtimes are explicitly managed (Python 3.12, Node.js 22.x)                                                  |
| `AwsSolutions-COG3` | Amazon Cognito AdvancedSecurityMode not available in AWS GovCloud                                                   |
| `AwsSolutions-COG2` | Amazon Cognito MFA is optional so each deployment chooses its own MFA policy                                        |
| `AwsSolutions-CFR1` | CloudFront geo restriction is a deployment policy; VAMS sets none, a deployment adds it with its own web ACL policy |
| `AwsSolutions-S1`   | Access logs bucket cannot log to itself                                                                             |
| `AwsSolutions-SQS3` | A dead-letter queue terminates its source queue's redrive chain, so it takes no redrive policy                      |

## VPC Isolation

When `useGlobalVpc.enabled = true`, all Lambda functions can be deployed into VPC isolated subnets with no direct internet access. VPC endpoints provide connectivity to AWS services. See the [Network Architecture](networking.md) page for full details.

## FIPS Endpoints

When `useFips = true` (the shipped GovCloud template's setting), VAMS creates the AWS KMS FIPS interface VPC endpoint beside the standard AWS KMS endpoint when `useGlobalVpc.enabled`, `useGlobalVpc.addVpcEndpoints` and `useKmsCmkEncryption.enabled` are all `true`. The flag does not move VAMS's own service calls to FIPS endpoints: the Lambda functions call each service's default regional endpoint, and the web Content Security Policy names the standard hostnames. The partition-aware service helper, which builds hostnames, ARNs, and service principals in the CDK stacks, supports the `aws`, `aws-us-gov`, `aws-eusc` (AWS European Sovereign Cloud), `aws-cn`, and `aws-iso*` partitions:

| Partition                    | Identifier   | DNS suffix          |
| ---------------------------- | ------------ | ------------------- |
| Commercial                   | `aws`        | `amazonaws.com`     |
| GovCloud                     | `aws-us-gov` | `amazonaws.com`     |
| AWS European Sovereign Cloud | `aws-eusc`   | `amazonaws.eu`      |
| China                        | `aws-cn`     | `amazonaws.com.cn`  |
| Isolated                     | `aws-iso*`   | Per isolated Region |

Each partition entry carries both a standard and a FIPS hostname, so `useFips` resolves within whichever partition the deployment targets. The shipped configuration templates set `useFips` to `true` for GovCloud and `false` for the commercial and AWS European Sovereign Cloud partitions. The AWS European Sovereign Cloud offers FIPS endpoints for only four services (AWS KMS, Amazon EFS, Amazon ElastiCache and AWS WAF), so configuration validation warns when `useFips` is `true` there.

## Blocked File Types

The blocked type lists, the asset `isDistributable` flag and the quarantine block apply to the VAMS download, stream, export and Download as Zip paths. They do not apply to the Physna add-on's sync or viewer, which are outside these download controls by design (see [Physna Integration](../developer/addon/physna-integration.md#download-controls-do-not-apply-to-the-sync)).

VAMS checks the file name of every upload, and the destination file name of a move, rename or copy, against the blocked extension list. The blocked MIME type list is checked against the content type Amazon S3 reports for a stored object: when an upload completes, when a workflow output is ingested, when the large object copy engine copies a workflow output over 1 GiB or an upload over 5 GiB into its asset, and when a file is downloaded, streamed, exported or added to a zip download. When an upload completes, the object checked is the staged upload, which VAMS creates with the content type `application/octet-stream`. That type is not on the list, so the MIME type check never refuses an upload by itself; the extension list is what refuses one. When an upload completes, VAMS also reads the first 64 bytes of each staged file and refuses it, with the reason `File content is an executable` in the upload result and the audit record, when they are a DOS header (`MZ`) whose offset in bytes 60-63 points inside the file to a `PE\0\0`, `NE`, `LE` or `LX` signature (an offset under 64 is read from those 64 bytes, a larger one with one more 4-byte read, so a text file that merely starts with MZ is accepted) (this includes 16-bit executables and `.fon` fonts), an ELF header, a Mach-O header (32-bit, 64-bit or universal) or a Java class header, whatever the file name. The check reads no other file content, accepts a script that starts with `#!`, and also covers workflow outputs over 1 GiB that the large object copy engine ingests. An object that cannot be read does not count as an executable: the file fails with the message `The uploaded file could not be read to check its content.`, the staged object is kept, and the file is uploaded again (a completed upload cannot be completed a second time); the queue consumer for files over 1 GiB lets the message be redelivered. An asset that already holds a file with such a header can still be read, but a new version of that file cannot be uploaded. A workflow output is checked against the content type its pipeline wrote it with. A fork that adds `application/octet-stream` to the list refuses every upload (see [Upload deny lists](../developer/customizing-vams.md#upload-deny-lists)). A file written to an asset bucket outside VAMS with a blocked content type is not handed out: a download, stream or zip download of it is refused, and an export withholds its download URL. The comparison is case-insensitive on the file extension and on the media-type part of the reported content type (any parameter such as `; charset=binary` is ignored), so `.EXE` and `Application/X-Msdownload` are blocked exactly like their lower-case forms. The extension is everything from the last dot of the file name, read from the key's last non-empty path segment after any trailing dots and whitespace are removed, so `payload.exe.`, `payload.exe `, `.exe`, `..exe` and `payload.exe/` are blocked like `payload.exe`; dotfiles such as `.gitignore` are not affected, and a folder whose own name ends in a blocked extension (`builds.exe/`) cannot be downloaded as a prefix. Every colon-separated piece of the file name is checked against the list, because a Windows client writes whichever piece survives: a `:` opens an NTFS alternate data stream that is not part of the file written to disk, so `payload.exe::$DATA` and `payload.exe:evil` are blocked like `payload.exe`, and a browser that cannot write `:` substitutes it and keeps the rest of the name, so `a:b.exe` is blocked like `b.exe`. A file path that creates a new object (upload, move or copy destination) is also rejected when its final name ends in a dot or whitespace, because Windows drops that character when the file is written to disk, and an upload path is rejected when it ends in a slash, because a file is never a folder. A path that creates a new object (upload, create folder, move or copy destination) is rejected when it contains a `:` anywhere, because Windows forbids that character in a file or folder name.

### Blocked Extensions

`.jar`, `.java`, `.com`, `.php`, `.reg`, `.pif`, `.bak`, `.dll`, `.exe`, `.nat`, `.cmd`, `.lnk`, `.docm`, `.dotm`, `.xlsm`, `.xltm`, `.xlam`, `.pptm`, `.potm`, `.ppsm`, `.ppam`, `.sldm`, `.vbs`, `.bat`

### Blocked MIME Types

`application/java-archive`, `application/x-msdownload`, `application/x-sh`, `application/x-powershell`, `application/vbscript`, the macro-enabled Office types (`application/vnd.ms-word.document.macroEnabled.12`, `application/vnd.ms-excel.sheet.macroEnabled.12`, `application/vnd.ms-powerpoint.presentation.macroEnabled.12` and the matching template, add-in, slide show and slide types), and additional potentially dangerous MIME types.

Word documents (`.docx`, `application/vnd.openxmlformats-officedocument.wordprocessingml.document`) and JavaScript files (`.js`, `application/javascript`) are on neither list, so a stored file of either type is downloaded, streamed, exported, zipped and ingested as a workflow output like any other file. Macro-enabled Office files (Word, Excel and PowerPoint documents, templates, add-ins, slide shows and slides) are blocked by their extension and by their MIME type. Excel binary workbooks (`.xlsb`) are on neither list: the format also holds ordinary workbooks without macros.

A deployment can add entries to both lists in its add-on or fork constants files; it cannot remove one. Added entries are matched the same way as the shipped ones. See [Upload deny lists](../developer/customizing-vams.md#upload-deny-lists). A zip download applies the added entries, but a [Zip Archive pipeline](../pipelines/zip-archive.md#checks-before-writing) run started as a workflow applies only the shipped lists, so an added entry, such as `.js` or `.docx`, does not reach that run.

Upload completion applies the blocked-extension check to every object it creates, including zero-byte files, before the object is written, and accepts only the files that were declared when the upload was initialized; an upload initialized before this check existed is completed without it until it expires, seven days after it was initialized, and an expired upload is refused. A file completed with no parts is cancelled: its multipart upload is aborted and no object is created.

## Audit Logging

VAMS maintains nine dedicated Amazon CloudWatch Log Groups for audit logging, each retained for 1 year:

| Log Group              | Events                                                     |
| ---------------------- | ---------------------------------------------------------- |
| Authentication         | Login attempts, token validation results                   |
| Authorization          | Authorization decisions (allow/deny) with policy context   |
| File Upload            | File upload operations with user, file, and bucket details |
| File Download          | File download operations                                   |
| File Download Streamed | Streamed file download operations                          |
| Auth Other             | Login profile changes and reads of the auth admin routes   |
| Auth Changes           | Role, user-role, constraint, API key and user changes      |
| Actions                | General CRUD operations                                    |
| Errors                 | Application errors and exceptions                          |

:::info[Silent Failure Pattern]
Audit logging uses a silent failure pattern. If writing to an audit log fails, the error is logged locally to the Lambda's standard log group, but Lambda execution continues normally. This prevents audit logging failures from disrupting application operations. The entry that could not be written is kept in the Lambda's own log as an `auditFallback` line and counted in the `AuditWriteFailures` metric (namespace `VAMS/Audit`), or in `AuditWriteUnconfirmed` when its write was still running at its deadline; alarm on those metrics (see [Monitoring Audit Logging Health](../developer/audit-logging.md#monitoring-audit-logging-health)).
:::

Authorization, error, auth change and auth other records carry a short echo of the request (request ID and time, method, path, route, path parameters and connection addresses), with no headers, query string or body. Action and auth change records carry what a write changed, after credential keys and caller-authored template content are redacted, and authentication, file transfer and earlier orchestration records carry the redacted request, including the verified token claims and the submitted body, so audit records can contain personal data a user enters. On a deployment behind Amazon CloudFront, records name the viewer's address only for a request that carries the origin verification value. See [What Is Logged](../developer/audit-logging.md#what-is-logged).

## AWS CloudTrail Integration

When `addStackCloudTrailLogs = true`, VAMS deploys an AWS CloudTrail trail that logs:

-   All AWS Lambda data events
-   All Amazon S3 data events
-   Trail data stored in the Access Logs bucket under `cloudtrail-logs/`
-   Trail data also sent to Amazon CloudWatch Logs for real-time analysis

## S3 Bucket Security

All Amazon S3 buckets in VAMS are configured with:

| Setting                 | Value                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| ----------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Block Public Access     | `BLOCK_ALL`                                                                                                                                                                                                                                                                                                                                                                                                                            |
| Object Ownership        | `OBJECT_WRITER`                                                                                                                                                                                                                                                                                                                                                                                                                        |
| Versioning              | Enabled                                                                                                                                                                                                                                                                                                                                                                                                                                |
| Server Access Logging   | Enabled (to Access Logs bucket)                                                                                                                                                                                                                                                                                                                                                                                                        |
| TLS Enforcement         | Deny policy for non-secure transport                                                                                                                                                                                                                                                                                                                                                                                                   |
| Lifecycle Rules         | Abort incomplete multipart uploads after 7 days on the VAMS-created asset bucket and after 14 days on the auxiliary bucket. The VAMS-created asset bucket also expires staged upload objects under `temp-uploads/` 30 days after creation. VAMS adds no lifecycle rule to an external asset bucket; see [Step 6](../deployment/external-s3-setup.md#step-6-configure-lifecycle-rules-for-upload-staging) of the external bucket setup. |
| Optional KMS Encryption | SSE-KMS with bucket key enabled                                                                                                                                                                                                                                                                                                                                                                                                        |

### Additional Bucket Policies

Custom bucket policies can be applied to all VAMS Amazon S3 buckets via `infra/config/policy/s3AdditionalBucketPolicyConfig.json`. The policy statement's `Resource` field is automatically updated to reference the target bucket ARN.

## GovCloud Security Constraints

`govCloud.enabled = true` is the restricted-partition switch: the AWS GovCloud (US), AWS European Sovereign Cloud, and ISO partitions all set it. When it is `true`:

| Constraint                                | Enforcement                                                                                                                    |
| ----------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------ |
| VPC required                              | `useGlobalVpc.enabled` must be `true`                                                                                          |
| No Amazon CloudFront                      | `useCloudFront.enabled` must be `false`                                                                                        |
| No Amazon Location Service                | `useLocationService.enabled` must be `false`                                                                                   |
| No AWS Deadline Cloud                     | `pipelines.deadlineCloudExecutionTypeEnabled` must be `false`                                                                  |
| No Amazon Cognito SAML or OIDC federation | `useCognito.useSaml` and `useCognito.useOidc` must be `false` (hosted UI unavailable)                                          |
| No next-generation OpenSearch Serverless  | `openSearch.useServerless.nextGen` must be `false`                                                                             |
| FIPS endpoints                            | Not enforced; `useFips` adds only the AWS KMS FIPS interface VPC endpoint                                                      |
| Vector search off by default              | `vectorSearch.enabled` is backfilled to `false`; enabling it is supported after the models are enabled in both linked accounts |

The AWS European Sovereign Cloud (`aws-eusc`) additionally has no Amazon OpenSearch Serverless endpoint, so `openSearch.useServerless.enabled` must be `false` there and search runs on a provisioned domain, and no DynamoDB vector search: configuration validation accepts `vectorSearch.enabled` only in the commercial and AWS GovCloud (US) partitions, so it must be `false` there.

When `govCloud.il6Compliant = true`:

| Constraint           | Enforcement                                  |
| -------------------- | -------------------------------------------- |
| No Amazon Cognito    | `useCognito.enabled` must be `false`         |
| No AWS WAF           | `useWaf` must be `false`                     |
| AWS KMS CMK required | `useKmsCmkEncryption.enabled` must be `true` |

## Security Recommendations

The following recommendations should be reviewed with your organization's security team before deploying VAMS to production:

1. **Audit frontend dependencies** — Run `npm audit` in the `web/` directory prior to deploying the frontend to ensure all packages are up to date. Run `npm audit fix` to mitigate critical vulnerabilities.
2. **Use least-privilege IAM roles** — When deploying to an AWS account, create an AWS IAM role for deployment that limits access to the least privilege necessary based on your internal security policies.
3. **Bootstrap CDK with minimal permissions** — Run AWS CDK bootstrap with the least-privileged AWS IAM role needed to deploy CDK and VAMS environment components.
4. **Review token timeouts** — Amazon Cognito access and ID tokens default to 1 hour (`app.authProvider.useCognito.credTokenTimeoutSeconds`), and Amazon S3 presigned URLs default to 24 hours (`app.authProvider.presignedUrlTimeoutSeconds`). Adjust both as necessary for your organization's requirements.
5. **Configure IP restrictions** — Consider configuring IP range restrictions using `authorizerOptions.allowedIpRanges` in the [deployment configuration](../deployment/configuration-reference.md) to limit API access to known networks.
6. **Configure presigned URL network restrictions** — For production deployments where asset access should be restricted to specific networks, configure `assetBuckets.presignedUrlNetworkRestrictions` with `allowedIpRanges` (IPv4/IPv6 CIDR blocks) or `allowedVpceIds` (Amazon S3 VPC endpoint IDs). These restrictions limit presigned URL access to the specified networks through bucket policy deny statements applied to the VAMS-created asset and auxiliary buckets.
7. **Enable KMS encryption** — For production deployments, enable customer-managed KMS encryption (`useKmsCmkEncryption.enabled: true`) for all storage resources.
8. **Use CloudFront with custom TLS** — When using Amazon CloudFront, consider configuring a custom domain with your own TLS certificate rather than the default CloudFront domain. The default domain accepts TLS 1.0 and later; a custom domain accepts TLS 1.2 and later ([Amazon CloudFront Viewer TLS](#amazon-cloudfront-viewer-tls)).
9. **Review Content Security Policy** — The CSP is dynamically generated based on deployment configuration. Review the generated policy headers for compliance with your organization's standards.
10. **Enable audit logging review** — Regularly review audit logs in Amazon CloudWatch for suspicious activity patterns such as repeated authorization failures or unusual file download volumes.
11. **Restrict constraint management to trusted administrators** — The constraint management routes (`/auth/constraints`, `/auth/constraints/{constraintId}`, `/auth/constraintsTemplateImport`) allow a role to define the authorization policy itself. A role with this access can grant access to any resource, comparable to holding AWS Identity and Access Management (IAM) policy-editing permissions. In the default deployment these routes are granted only to the `admin` role. Do not delegate `api` access to these routes to general or untrusted roles, and treat changes to who can manage constraints as privileged administrative changes. Auth changes are recorded in the Auth Changes audit log group for review.

:::warning[Shared Responsibility]
VAMS is provided under the AWS shared responsibility model. Any customization for customer use must go through a security review to confirm that modifications do not introduce new vulnerabilities. Any team implementing VAMS takes on the responsibility of ensuring their implementation has gone through a proper security review.
:::

## Next Steps

-   [Network Architecture](networking.md) -- VPC endpoints, subnet configuration, and deployment connectivity
-   [AWS Resources](aws-resources.md) -- Complete resource inventory
-   [Architecture Overview](overview.md) -- High-level system design
