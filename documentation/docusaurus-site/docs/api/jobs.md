# Jobs API

The Jobs API is the one set of routes for long-running operations that register a job kind with the core Jobs framework. It is part of core VAMS and is deployed in every deployment, with no feature switch. It is inert until a kind registers: with no kind, `GET /jobs` returns an empty list and `POST /jobs` answers `404` for every kind. A job kind comes from core, from an add-on (offered only while the add-on is on) or from a fork. See [Customizing VAMS](../developer/customizing-vams.md).

:::info[Authorization]
The route check allows `/jobs` (GET, POST). A user's own jobs are decided by that route check and the owner binding: the owner is the authenticated user, never a request field. Creating a job runs the checks of its kind on existing permission objects (for example GET on an asset). The shared view, `GET /jobs/all-users`, also needs the `job` permission object type (`GET`, with the fields `databaseId`, `jobId`, `jobKind`, `jobAssetId` and `jobOwnerUserId`), and the checks of the kind. A job has one of three scopes, set by its kind: an asset (`databaseId` and `assetId`), a database (`databaseId` only) or none (a deployment-level job). The framework itself checks `GET` on the asset of an asset job, or `GET` on the database of a database job, on create, on the shared view and on an output link, before any check of the kind. A deployment-level job has only the owner binding and the kind's own checks, and is never in a shared view. The API decides every one of these. A web or CLI control shown from `capabilities` is advisory, and each route checks again.
:::

## Routes

| Method | Path                                   | Purpose                                                        |
| ------ | -------------------------------------- | -------------------------------------------------------------- |
| GET    | `/jobs`                                | The caller's own jobs, newest first, paged                     |
| POST   | `/jobs`                                | Create a job of a registered kind (`202`)                      |
| GET    | `/jobs/kinds`                          | The kinds the caller may use, with the JSON schema of `params` |
| GET    | `/jobs/all-users`                      | One asset's jobs of every user, where the caller may read them |
| GET    | `/jobs/{jobId}`                        | One of the caller's own jobs                                   |
| POST   | `/jobs/{jobId}/cancel`                 | Stop one of the caller's own jobs                              |
| POST   | `/jobs/{jobId}/outputs/{outputId}/url` | A short-lived link to one output of a job                      |

`/jobs/kinds` and `/jobs/all-users` are literal routes: a role can allow or deny each on its own, and neither is ever read as a job id.

## Kinds shipped with VAMS

| Kind               | Deployed                                     | Params                                                                                                                                                                                    | Notes                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| ------------------ | -------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `core.ZipDownload` | With `app.pipelines.useZipDownloads.enabled` | `databaseId`, `assetId` and the body of [Create Zip Download](zip-downloads.md) (`selection`, `archiveFormat`, `compression`, `archiveFileName`, `assetVersionId`, `assetVersionIdAlias`) | Create needs GET on the asset and the role's access to the zip create route of that asset; another user's zip job (shared view and its link) also needs the asset's `download/zip-all-users` route, and the archive link the zip URL route, so a role denied a zip route is denied the same work on `/jobs`. The per-user active limit and the selection checks are the zip feature's (`429` and `400` answers). A SUCCEEDED job lists one output, `archive` (file name and size). `POST /jobs/{jobId}/outputs/archive/url` returns a download link with the checks of [Get Zip Download URL](zip-downloads.md#get-zip-download-url): every file in the archive must still be downloadable, and another user's archive needs the shared-view `job` grant and the asset's file download route. A job that has not finished answers `409`, an archive that is gone `404`. Retention is 7 days. The five `/download/zip` routes are deprecated aliases of this kind. |

## The job

| Field                                            | Meaning                                                                                                                                                                                                                          |
| ------------------------------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `jobId`                                          | 26 characters, time-sortable and opaque.                                                                                                                                                                                         |
| `kind`                                           | `core.*`, `addon.*` or `custom.*`. A stored job whose kind is no longer registered shows `unknown`, with no `params`.                                                                                                            |
| `state`                                          | `QUEUED`, `RUNNING`, `SUCCEEDED`, `FAILED`, `CANCELLED` or `EXPIRED`. A finished job never changes. A capped result is `SUCCEEDED` with a `stateReason`.                                                                         |
| `stateReason`                                    | A generic code, never error text.                                                                                                                                                                                                |
| `createdAt`, `updatedAt`, `endedAt`, `expiresAt` | ISO 8601 UTC. The record is deleted after `expiresAt` (30 days while open, then the kind's retention of 1 to 90 days).                                                                                                           |
| `databaseId`, `assetId`                          | The scope of the job, when it has one.                                                                                                                                                                                           |
| `params`                                         | The kind's redacted copy of the request, shown to the owner only.                                                                                                                                                                |
| `progress`, `outputs`                            | A small object (the owner only), and up to 20 output references (`id` plus what the kind shows, never a payload). A kind that offers downloads lists its outputs for every reader it allows; otherwise only the owner sees them. |
| `cancelRequestedAt`                              | Set when a stop was requested and the backend has not confirmed it yet.                                                                                                                                                          |
| `capabilities.canCancel`                         | Computed by the API for the owner of an open job of a cancellable kind.                                                                                                                                                          |
| `ownerUserId`                                    | Only in `GET /jobs/all-users`.                                                                                                                                                                                                   |

The backend reference of a job is never returned.

## Create a job

`POST /jobs` with `{ "kind": "<kind id>", "params": { ... } }`. `params` is an object the kind validates, of at most 8 KB unless the kind accepts more (up to 64 KB; the `400` message names the kind's limit). The response is `202` with the job.

| Status | Meaning                                                                                                                                                                                                                                                                                                                                                                                                         |
| ------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `400`  | The body or `params` are invalid. The message lists up to five `field: reason` pairs.                                                                                                                                                                                                                                                                                                                           |
| `403`  | `Not Authorized`: a check of the kind denied the call.                                                                                                                                                                                                                                                                                                                                                          |
| `404`  | `Job kind not found`: the kind is unknown, hidden because its add-on is off, or not offered to the caller. These are one answer.                                                                                                                                                                                                                                                                                |
| `429`  | The caller holds the most open jobs of this kind that it may, or the backend refused the launch (a full queue). The cap counts jobs still open after a check with their backend, so finished jobs nobody has read do not count. It is a soft cap: creates sent at the same moment can pass it by at most their number. A refused launch leaves a hidden failed record that expires in a day and does not count. |

## List and read

`GET /jobs` takes `kind`, `state`, `databaseId` with `assetId` (the caller's jobs of one asset), `databaseId` alone (the caller's database-level jobs of that database, not the jobs of its assets), `pageSize` (1 to 100, default 25) and `startingToken`. The response is `{ "Items": [...], "NextToken": "..." }`. A `NextToken` is bound to the caller, the route and the filters, and expires after 24 hours. A page can hold fewer items than `pageSize` and still carry a `NextToken`.

A kind may also refuse the launch with `400`, `404` or `409` (for example a file the kind cannot use, or a state the asset is in). A refusal body can carry a `code` beside the `message`, such as `{"message": "...", "code": "ACTIVE_JOB_LIMIT"}`; a client branches on `code`, never on the message text. A `429` or `503` refusal from a kind can also carry `retryAfterSeconds` (1 to 900) in the body with the same value in a `Retry-After` header; wait at least that long before trying again. The open-job limit of the framework carries no retry hint.

A create writes the job record first and then starts the backend, passing the job id as the backend's idempotency token, so a retried launch starts nothing twice.

`GET /jobs/{jobId}` returns `404 Job not found` for an unknown id, a malformed id and another user's job. An open job idle for 30 seconds is checked against its backend when it is read. A get checks one job, a list at most 3 per request, all inside a 2-second budget, and a kind that fails or times out is not called again on every read.

## Shared view

`GET /jobs/all-users?databaseId=...&assetId=...` lists the jobs of every user for one asset, and `GET /jobs/all-users?databaseId=...` those of one database (database-level jobs). `databaseId` is required; there is no deployment-wide list. A caller whose roles hold no `job` constraint, and a caller who may not read the asset (or the database), get `403`. Each job is listed only when the caller may `GET` it as a `job` and passes the read checks of its kind. A job the caller may not read is left out and never counted. Another user's job shows its state: its `params` and `progress` are never returned, and its `outputs` only when its kind shares them (a kind that offers downloads lists its output references to every reader it allows, who can then ask for a link). Some kinds keep their jobs to their creator; those jobs are never in this view.

The `admin` role is seeded with the `job` constraint. The `database-admin`, `database-user`, `database-readonly` and `global-readonly` templates carry the route constraint and the shared-view constraint. See [Permissions](../concepts/permissions-model.md).

## Roles that existed before

Only the four templates above carry the `/jobs` route constraint and the shared-view constraint. A role created from an older template, and a custom role, has neither: add the `/jobs` route constraint (`GET`, and `POST` to create and cancel) to each non-admin role that should use jobs, and the `job` constraint only where the shared view should open.

## Cancel

`POST /jobs/{jobId}/cancel` is for the owner only. A kind that stops at once ends the job as `CANCELLED`. Otherwise the job stays open with `cancelRequestedAt` set, and it ends when its backend confirms the stop. `409 Job cannot be cancelled` means the job already ended, its kind cannot be cancelled, or the kind refused.

## Output links

`POST /jobs/{jobId}/outputs/{outputId}/url` returns `{ "jobId", "outputId", "url", "expiresInSeconds" }`: an `https` link valid for at most an hour. The owner may ask, and so may a reader who passes the shared view's checks (the `job` constraint). Every check runs again at that moment: GET on the job's asset, the kind's read checks, and the kind's own check that the caller may fetch that output (for an archive, that every file in it may still be downloaded). An unknown job, a job the caller may not read, a kind without downloadable outputs and an unknown output all answer `404`. A kind can refuse with `409` and a `code`, for example while the output is not ready. The record of the request names the job and the output, never the link.

## Audit

Create (`jobCreate`) and cancel (`jobCancel`) are write actions, and an output link (`jobOutputUrl`) is a download action, recorded also when read records are off. List (`jobList`, `jobListAllUsers`), kind list (`jobKindList`) and get (`jobGet`) are read actions that record the request only. The entity type is `job` and the id field is `jobId`. A kind can add fields of its own to the create and cancel records' `details` (for example the search terms of a query); each value is redacted and size-capped like any other audit value. See [Audit logging](../developer/audit-logging.md).
