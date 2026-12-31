# API Overview

This section describes the VAMS REST API, which provides programmatic access to manage databases, assets, files, metadata, and search operations within the Visual Asset Management System.

---

## Base URL

All API endpoints are served by an Amazon API Gateway REST API under the fixed stage `api`. Every path on these pages is relative to the stage-inclusive invoke URL:

```
https://{api-id}.execute-api.{region}.amazonaws.com/api
```

The domain suffix follows the deployment's partition, for example `amazonaws.eu` in the AWS European Sovereign Cloud. The base URL is the same for an Amazon CloudFront, an Application Load Balancer (ALB) or an API-only deployment. The CloudFront web application URL also reaches every route: the `/api/*` behavior forwards `/api/amplify-config` and `/api/version` to the stage under their own path and every other path without the `/api` prefix, so `https://{web-domain}/api/assets` is the same request as `.../api/assets` on the invoke URL. The ALB web application URL answers `https://{web-domain}/api/{route}` with a temporary (302) redirect to the same stage URL: `/api/amplify-config` and `/api/version` with the stage prepended, every other `/api/*` path unchanged, and `/secure-config*` to the stage's `/secure-config`. A client that follows the redirect sends a `POST` again as a `GET` without its body, and a browser drops the `Authorization` header when it follows a redirect to another origin, so send authenticated and non-`GET` requests to the base URL that `/api/amplify-config` returns. When the deployment enables `app.api.apiGatewayRest.customDomain`, `https://{api-domain}/api` serves the same paths as the invoke URL. The web application, the VamsCLI and the VAMS MCP server send their requests to the base URL that `/api/amplify-config` returns. A `PRIVATE` endpoint is reachable only through an execute-api VPC interface endpoint, either one VAMS created or one supplied through `optionalExternalPrivateApigVPCEId`. See [Stage Path Fronting](../architecture/networking.md#stage-path-fronting).

The two unauthenticated routes carry `/api` in their own path, so on the execute-api host and the API custom domain the stage segment appears twice:

| Route                     | On the execute-api host                                                      | On the API custom domain                      | On the web domain                         |
| ------------------------- | ---------------------------------------------------------------------------- | --------------------------------------------- | ----------------------------------------- |
| `GET /api/version`        | `https://{api-id}.execute-api.{region}.amazonaws.com/api/api/version`        | `https://{api-domain}/api/api/version`        | `https://{web-domain}/api/version`        |
| `GET /api/amplify-config` | `https://{api-id}.execute-api.{region}.amazonaws.com/api/api/amplify-config` | `https://{api-domain}/api/api/amplify-config` | `https://{web-domain}/api/amplify-config` |

:::info[Discovering the Base URL]
After deployment, read the base URL from the core stack's `APIGatewayEndpointOutput` output (or `ApiCustomDomainUrl` when the API custom domain is enabled), or from the `api` field of `GET /api/amplify-config`, which returns it with a trailing slash. Request `/api/amplify-config` on the web application URL, or on the invoke URL as `.../api/api/amplify-config`.
:::

---

## Authentication

All API endpoints require authentication unless explicitly noted. VAMS supports three authentication methods:

| Method             | Header                            | Description                                           |
| ------------------ | --------------------------------- | ----------------------------------------------------- |
| Cognito JWT        | `Authorization: Bearer {idToken}` | ID token from Amazon Cognito user pool authentication |
| External OAuth JWT | `Authorization: Bearer {idToken}` | ID token from an external OAuth identity provider     |
| API Key            | `Authorization: {apiKey}`         | VAMS-issued API key for programmatic access           |

:::note[Unauthenticated Endpoints]
The following endpoints do not require authentication:

-   `GET /api/amplify-config` -- Returns client-side authentication configuration
-   `GET /api/version` -- Returns the current VAMS version
    :::

For detailed authentication information, see the [Authentication](authentication.md) page.

---

## Content Type

All request and response bodies use JSON format:

```
Content-Type: application/json
```

---

## Common Response Format

All API responses follow the API Gateway proxy response format:

```json
{
    "statusCode": 200,
    "headers": {
        "Content-Type": "application/json",
        "Cache-Control": "no-cache, no-store"
    },
    "body": "{...}"
}
```

The `body` field contains a JSON-encoded string. When successful, the body contains the response data. When an error occurs, the body contains an error message.

### Success Response

```json
{
    "message": "Success",
    "data": { ... }
}
```

### Error Response

```json
{
    "message": "Description of the error"
}
```

---

## Error Codes

VAMS uses standard HTTP status codes to indicate the result of an API request.

| Status Code | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| ----------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `200`       | The request succeeded.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| `400`       | Bad request. The request contains invalid parameters, fails validation, or targets a feature that is disabled (for example, Cognito user management when Cognito is not enabled).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| `401`       | Unauthorized. The credential was not accepted: it is missing or malformed, the token is expired or invalid, or the API key is unknown, disabled or expired, or its stored record has an unreadable expiration date or no user ID. Sign in again or use a new credential. API Gateway returns this code with the body `{"message": "Unauthorized"}`; no VAMS handler returns it.                                                                                                                                                                                                                                                                                                    |
| `403`       | Forbidden. The credential was accepted but the request is refused: the user's roles do not allow the action, the deployment restricts API access by source IP address, an API key's user has no roles, the API key store cannot be read, or the deployment's AWS WAF web ACL blocked the request (see [Requests Blocked by AWS WAF](#requests-blocked-by-aws-waf)), or Amazon S3 refused the asset's bucket on the registered owner (see [Storage Location Denied](#storage-location-denied)), or the role lacks a permission on the asset's bucket or its AWS KMS key (see [Storage Permission Denied](#storage-permission-denied)). Signing in again does not change the result. |
| `404`       | Not found. The requested resource does not exist, or a feature-gated resource is unavailable (for example, search when the OpenSearch feature is not enabled).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| `500`       | Internal server error. An unexpected error occurred on the server.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |

### Storage Location Denied

When an asset's bucket registration carries a `bucketAccountId` that is not the account that owns the bucket, Amazon S3 refuses every request VAMS sends for that bucket. Each API route that reads or writes the asset's bucket (create asset, get asset files and file information, download, upload, copy, move, archive, export and the version routes) answers `403` with this body in place of its own `400` or `404`:

```json
{
    "message": "Access to the asset's storage location was denied. Contact an administrator."
}
```

The message names no bucket and no account; the bucket and the cause are in the server log. The answer is given only when the bucket is reachable without the expected owner, so a missing permission on the bucket keeps its route's own answer. Signing in again does not change the result: an administrator corrects the registration's `bucketAccountId` (see [External Amazon S3 Buckets](../deployment/external-s3-setup.md#bucket-owner-check)). Listing assets reads only the asset records and stays `200`.

### Storage Permission Denied

When Amazon S3 refuses a request with `AccessDenied` because the VAMS role lacks a permission on the asset's bucket or on the AWS KMS key that encrypts it (and the registered bucket owner is correct), the routes that start an upload, copy or move a file, or check a file before issuing a download URL answer `403` with this body. No download URL is issued for a file whose check is refused.

```json
{
    "message": "The storage encryption key or bucket permission is not available. Contact an administrator."
}
```

The message names no role, key, bucket or account; the S3 error text is in the server log. An administrator corrects the bucket policy or the key policy (see [External Amazon S3 Buckets](../deployment/external-s3-setup.md)). Signing in again does not change the result.

### Requests Blocked by AWS WAF

When the deployment enables AWS WAF (`app.useWaf`), a request that a web ACL rule blocks at the API Gateway stage never reaches VAMS. API Gateway answers it with HTTP `403` and this body, which names AWS WAF as the source and carries API Gateway's extended request ID:

```json
{
    "message": "Request blocked by the deployment's AWS WAF web ACL",
    "blockedBy": "waf",
    "requestId": "E7BBKGcCvHcEXAMPLE="
}
```

A `403` from an authorization denial carries no `blockedBy` field. Signing in again does not change a blocked request's result: a managed rule matched something in the request, most often a value in its body. An administrator looks the request ID up in the web ACL's `aws-waf-logs-vams-*` log group, where the request's record carries it as `httpRequest.requestId` and names the rule that matched; the response carries the same ID in its `x-amz-apigw-id` header. The web ACL's sampled requests carry no request ID; a request is matched there by its time, URI and client IP. A rate-based rule answers `429` with a `Retry-After` header instead (see [AWS WAF and Rate Limiting](../architecture/security.md#aws-waf-and-rate-limiting)).

---

## Pagination

Many list endpoints support pagination using a token-based pattern. The following query parameters control pagination:

| Parameter       | Type    | Description                                                             |
| --------------- | ------- | ----------------------------------------------------------------------- |
| `maxItems`      | integer | Maximum number of items to return in a single response.                 |
| `pageSize`      | integer | Number of items per page (equivalent to `maxItems` for most endpoints). |
| `startingToken` | string  | Opaque continuation token from a previous response's `NextToken`.       |

Default and maximum values for `maxItems` and `pageSize` vary by listing:

| Listing                                      | `maxItems` default         | `pageSize` default            | Maximum                                                                                                                                                                                |
| -------------------------------------------- | -------------------------- | ----------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Assets (all, or within a database)           | 30,000                     | 3,000                         | `maxItems` 30,000; `pageSize` 10,000                                                                                                                                                   |
| Asset files                                  | 10,000                     | 100 (1,500 with `basic=true`) | `maxItems` 30,000; `pageSize` 10,000                                                                                                                                                   |
| Asset versions                               | 1,000                      | 1,000                         | 1,000 for each                                                                                                                                                                         |
| Databases                                    | 10,000                     | 10,000                        | `maxItems` 30,000; `pageSize` 10,000                                                                                                                                                   |
| Bucket configurations                        | 3,000                      | 3,000                         | `maxItems` 30,000; `pageSize` 10,000                                                                                                                                                   |
| Metadata (asset, file, database, asset link) | 1,000                      | 100                           | 1,000 for each                                                                                                                                                                         |
| Metadata schemas                             | 30,000                     | 3,000                         | `maxItems` 30,000; `pageSize` 10,000                                                                                                                                                   |
| Constraints                                  | 30,000                     | 3,000                         | `maxItems` 30,000; `pageSize` 10,000                                                                                                                                                   |
| Roles, tags, tag types, and user roles       | 30,000                     | 3,000                         | `maxItems` 30,000; `pageSize` 10,000; roles, tags and tag types reduce a larger value rather than rejecting it; `pageSize` has no effect on user roles, which page on `maxItems` alone |
| Pipelines and workflows                      | 100                        | 100                           | 500 for each; a larger value is reduced to 500 rather than rejected                                                                                                                    |
| Comments                                     | 10,000                     | 10,000                        | `maxItems` 30,000; `pageSize` 10,000; a larger value is reduced, not rejected; returns no `NextToken` and refuses any `startingToken`                                                  |
| Subscriptions                                | 10,000                     | 10,000                        | None                                                                                                                                                                                   |
| Compliance evaluations of an asset           | 50                         | —                             | 200; a larger value is reduced, not rejected                                                                                                                                           |
| Compliance audit entries                     | 50 (`maxItems` or `limit`) | —                             | 500; a larger value is reduced, not rejected                                                                                                                                           |

Unless the table says otherwise, a listing with a maximum rejects a larger value with `400` rather than reducing it to the maximum, so a caller asking for more than one response can hold learns that from the answer instead of reading a shortened page as the complete set. A listing with no maximum accepts the value as given. Amazon Cognito user listings are capped at 60 items per page. Rely on the `NextToken` in each response rather than assuming a fixed page size — the whole set is reachable by following it whatever the page size.

On the listings of assets (`GET /assets`, `GET /database/{databaseId}/assets`), databases (`GET /database`), buckets (`GET /buckets`), metadata schemas (`GET /metadataschema`), pipelines (`GET /pipelines`, `GET /database/{databaseId}/pipelines`), workflows (`GET /workflows`, `GET /database/{databaseId}/workflows`), workflow triggers (`GET /database/{databaseId}/workflows/{workflowId}/triggers`), workflow executions (`GET /workflows/executions`, `GET /database/{databaseId}/assets/{assetId}/workflows/executions`, `GET /database/{databaseId}/assets/{assetId}/workflows/executions/{workflowId}`), roles (`GET /roles`), user roles (`GET /user-roles`), subscriptions (`GET /subscriptions`), tags (`GET /tags`), tag types (`GET /tag-types`) and compliance (`GET /compliance/quarantine`, `/compliance/state/{databaseId}`, `/compliance/audit`, `/compliance/audit/{databaseId}/{assetId}`, `/compliance/cascades`, `/compliance/schemas`, `/compliance/evaluations/{databaseId}/{assetId}`), `NextToken` is opaque: pass it back unmodified as `startingToken`, by the same user, on the same path, with the same filter parameters (`pageSize` and `maxItems` may change between pages). A token expires 24 hours after it was issued. Any other token (one from another user or another listing, an edited one, an expired one, or one issued before an upgrade to v2.7.0) is refused with `400` and `Invalid pagination token`. Nothing restarts the listing on its own: request the first page again (in the web app, reload the page). The asset comment listing (`GET /comments/database/{databaseId}/assets/{assetId}`) returns no `NextToken` and refuses any `startingToken` with `400` and `Invalid pagination token`. The other listings, such as asset files, asset versions, asset history, pipeline templates, execution details, Download as Zip jobs, API keys, constraints, metadata, compliance schema bindings, audit log search and Amazon Cognito users, keep their own token formats.

The OpenAPI specification (`VAMS_API.yaml`) gives each array the API bounds a `maxItems`. On a request array it is the most entries the API accepts, and a request with more is refused with `400`. On a response array it is the most entries one response carries, which for a listing is the page it serves, so it can be lower than the `maxItems` query parameter's maximum. An array with no `maxItems` has no fixed bound.

### Paginated Response

When more results are available, the response includes a `NextToken` field:

```json
{
    "Items": [ ... ],
    "NextToken": "v1.8KqzN0pW..."
}
```

To retrieve the next page, pass the `NextToken` value as the `startingToken` query parameter in the subsequent request.

:::tip[Pagination Best Practice]
Always check for the presence of `NextToken` in the response. If it is absent, you have retrieved all available results.
:::

---

## Rate Limiting

The API Gateway enforces rate limits to protect the system from excessive traffic.

| Setting            | Default            | Description                                      |
| ------------------ | ------------------ | ------------------------------------------------ |
| `globalRateLimit`  | 50 requests/second | Steady-state request rate across all clients.    |
| `globalBurstLimit` | 100 requests       | Maximum burst capacity for short traffic spikes. |

These values are configurable at deployment time through the `app.api.apiGatewayRest.globalRateLimit` and `app.api.apiGatewayRest.globalBurstLimit` configuration settings.

When rate limits are exceeded, the API returns an HTTP `429 Too Many Requests` response.

---

## CORS Configuration

The API Gateway is configured with permissive CORS settings to support browser-based clients:

| Setting         | Value                                                 |
| --------------- | ----------------------------------------------------- |
| Allowed Origins | `*` (all origins)                                     |
| Allowed Methods | `GET`, `POST`, `PUT`, `DELETE`, `HEAD`, `OPTIONS`     |
| Allowed Headers | `Authorization`, `Content-Type`, and standard headers |
| Credentials     | Not included (`false`)                                |

---

## Presigned URLs

Several operations return presigned S3 URLs for direct file access. These include:

-   **Asset downloads** (`POST /database/{databaseId}/assets/{assetId}/download`) -- Returns a time-limited presigned URL for downloading a file.
-   **File uploads** (`POST /uploads`) -- Returns presigned URLs for uploading files directly to S3.
-   **Asset streaming** (`GET /database/{databaseId}/assets/{assetId}/download/stream/{proxy+}`) -- Answers with a `307` redirect to a short-lived presigned URL; the client fetches the bytes directly from Amazon S3, with byte-range support. Do not forward the `Authorization` header to the redirect target.

:::warning[Presigned URL Expiration]
Presigned URLs remain valid for at most the deployment's `app.authProvider.presignedUrlTimeoutSeconds` (24 hours by default), and stop working earlier if the Lambda role credentials that signed them expire first. Plan to use generated URLs promptly after receiving them.
:::

---

## API Versioning

The current VAMS API does not use explicit version prefixes in the URL path. All endpoints are accessed at their base paths (e.g., `/database/{databaseId}/assets`).

Version information can be retrieved from the `GET /api/version` endpoint:

```json
{
    "version": "<current-version>"
}
```

---

## API Endpoint Categories

The VAMS API is organized into the following functional groups:

| Category             | Description                                                                                           | Documentation                         |
| -------------------- | ----------------------------------------------------------------------------------------------------- | ------------------------------------- |
| **Authentication**   | Authentication providers, runtime configuration, web route authorization, login profiles              | [Authentication](authentication.md)   |
| **Databases**        | Database CRUD and the bucket configurations a database is created against                             | [Databases](databases.md)             |
| **Assets**           | Asset CRUD, archive/unarchive, download, export, history, single-call ingest                          | [Assets](assets.md)                   |
| **Asset Versions**   | Asset version creation, retrieval, revert, archive/unarchive                                          | [Asset Versions](asset-versions.md)   |
| **Files**            | File listing, operations, upload, streaming, preview management                                       | [Files](files.md)                     |
| **Zip Downloads**    | Background zip, tar, and tar.gz archives of files, folders, or a whole asset, and their URLs          | [Zip Downloads](zip-downloads.md)     |
| **Upload Sessions**  | Resumable, session-tracked file uploads with part URLs issued on demand                               | [Upload Sessions](upload-sessions.md) |
| **Metadata**         | Metadata CRUD for assets, files, databases, and asset links, plus metadata schemas                    | [Metadata](metadata.md)               |
| **Search**           | Full-text and structured search across assets and files                                               | [Search](search.md)                   |
| **Pipelines**        | Pipeline CRUD, configuration templates, and template tag schemas                                      | [Pipelines](pipelines.md)             |
| **Workflows**        | Workflow CRUD, triggers, and execution launch, listing, detail, logs, re-run, and abort               | [Workflows](workflows.md)             |
| **Asset Links**      | Relationships between assets, with optional tags and tree views                                       | [Asset Links](asset-links.md)         |
| **Comments**         | Review comments attached to an asset version                                                          | [Comments](comments.md)               |
| **Tags**             | Tags and tag types, global or scoped to a database                                                    | [Tags](tags.md)                       |
| **Subscriptions**    | Event subscriptions and notification opt-in                                                           | [Subscriptions](subscriptions.md)     |
| **Compliance**       | Compliance schemas, schema bindings, evaluation, quarantine, cascades, and the compliance audit trail | [Compliance](compliance.md)           |
| **Audit Log Search** | Search, page and export the audit log groups a role is allowed to read                                | [Audit](audit.md)                     |
| **Authorization**    | Permission constraints, API route listings, roles, user-role assignments, Cognito users, API keys     | [Authorization](auth.md)              |
| **Add-ons**          | Endpoints contributed by optional add-ons                                                             | [Add-ons](addon.md)                   |
