# Upload Sessions

The Upload Sessions API uploads files to an asset in a way that survives interruption. A **session** is one resumable upload request for one asset. The server keeps a record of the session and of each file in it, issues part upload URLs on demand, and lets the same user continue from another device until the session expires. The routes sit under `/uploads/sessions`. The older [`POST /uploads`](assets.md) flow is unchanged and remains the default for existing clients.

Upload sessions are enabled per deployment with `app.uploadSessions.enabled` (default `true`; see [Configuration Reference](../deployment/configuration-reference.md)). While it is on, `GET /secure-config` lists `UPLOADSESSIONS` in `featuresEnabled` and returns the limits clients follow in `uploadSessionLimits`. While it is off, the routes do not exist and no session resource is deployed.

## Concepts

-   **Requester binding** -- A session belongs to the user who created it, taken from the verified identity and never from the request. Every route compares it with the caller, then checks the caller's permission on the asset **stored in the session**, not on any value in the request. A session that does not exist, one that belongs to another user, a malformed id, and one whose asset the caller can no longer reach all answer one `404` body.
-   **Authorization** -- Every route needs API access to the route (Tier 1) and permission on the session's asset (Tier 2: `POST` for registering, URLs, completing and skipping; `GET` for reads). Cancel needs Tier 1 and being the requester only, so a user whose asset access was revoked can still free their storage. The `canResume` and `canAbort` flags are advisory results the API computes for the caller; each call is still enforced. A move that starts after the session is completed proceeds even if the caller's permission is later revoked: authorization is decided at the complete call.
-   **Roles** -- Every route is a `GET` or `POST` under `/uploads`, so the Database User and Database Admin templates' `starts_with /uploads` grants cover all of them. Cancel and skip-file are `POST` actions on the session (`POST .../cancel`, `POST .../files/{fileId}/skip`), not `DELETE` routes, so any role that can create a session can end its own and skip its files, with no change to roles built from an older template. A `DELETE` on those paths is not a route: API Gateway answers `403`. The read-only templates grant nothing under `/uploads`, so a read-only role can not create a session; they allow the `/transfers` web page, which lists the caller's own transfers and is empty for such a role. This is intended.
-   **Expiry** -- A session expires 7 days after creation by default (`app.uploadSessions.expiryDays`, 1 to 30). The expiry is absolute and is not extended by activity. An expired session answers `410` with `code: SESSION_EXPIRED` on every session route except cancel: get, list files, register files, the two part-URL routes, complete file, complete files, complete session and skip file. Cancel on an expired session answers `202` with `status: EXPIRED` and changes nothing, so a client can repeat it safely. The call that notices it aborts its multipart uploads, deletes its staged objects and marks it `EXPIRED`; creating or listing sessions does the same for the caller's own expired sessions (at most five a call). A stream function backs this up for sessions nobody touches again (see the developer guide).
-   **Completion modes** -- `autoMove` (default) moves each file into the asset once it is complete. `holdUntilComplete` keeps every file staged until the session is completed, then moves them; it has no rollback (a file refused at move time fails and the session ends `COMPLETED_WITH_ERRORS`, see [Moving files and the end of a session](#moving-files-and-the-end-of-a-session)), and staged bytes are billed until they move or expire.
-   **Limits** -- The server returns its limits when a session is created and in `/secure-config`: 100 files per register call (cap 200), 500 part URLs per call (cap 1,000), 100 files per batch complete (cap 200), file list pages of 200 (cap 500), 10,000 files and 10 TiB per session (hard cap 100,000 files), 50 TiB declared across a user's open sessions, 25 open sessions per user, and a client request rate of 5 requests per second. Every route stops starting work after about 20 of the 29 API seconds and answers with what it has, and every response stays under 5 MiB.
-   **Rate limits** -- Each user has a per-minute call budget, a lower one for creating sessions and a bound on `ListParts`-bearing calls per user (120 a minute) and per session (an hour budget of 3,000 plus twice `maxFilesPerSession` divided by `maxFilesPerBatchComplete`, rounded up: 3,200 at the defaults). A batch file-complete call counts as one such call however many files it holds; a single-file complete and each `missing` part request count as one each. 1,000 small files complete in 10 batch calls and 10,000 in 100, about two minutes at the advertised client rate. Over a limit the API answers `429` with `Retry-After`. If a limit cannot be evaluated the request is refused with `503`, never allowed.
-   **Parts** -- A part is `(fileId, partNumber)`, computed the same way by client and server from the file size and the part size. The part size is the requested or default size (32 MiB by default, at least 5 MiB), raised in whole MiB so a file needs at most 9,000 parts. Each part URL signs the part's `Content-Length`: send exactly `contentLength` bytes.
-   **File ids** -- The file id is derived by the server from the file's final key. A client-sent `clientFileId` is kept for correlation only.

## States

| Session state                                  | Meaning                                                           |
| ---------------------------------------------- | ----------------------------------------------------------------- |
| `OPEN`                                         | Files can be registered, uploaded and completed.                  |
| `COMPLETING`                                   | The session was completed; the finaliser is moving files.         |
| `COMPLETED`, `COMPLETED_WITH_ERRORS`, `FAILED` | Final results of the move.                                        |
| `CANCELLED`                                    | The requester cancelled it, or its asset was archived or deleted. |
| `EXPIRING`, `EXPIRED`                          | Past its expiry; cleanup is running or done.                      |

A session the requester cancelled carries `cancelledReason: userCancelled` in its `GET /uploads/sessions/{uploadId}` view. The field is absent on every other state, and on a session cancelled before the reason was recorded. When the session's asset is archived or permanently deleted, the session is cancelled and its `GET` answers `404` like a missing session, and VamsCLI reports the session as not found.

A completed session whose files an `uploadSession` workflow trigger did not all launch carries `filesNotLaunchedByTriggers` in its `GET /uploads/sessions/{uploadId}` view (not in the session list). One trigger starts at most 100 runs for one session (see [Upload session triggers](workflows.md#upload-session-triggers)), so a workflow that takes one file per run leaves the files beyond that unlaunched. The field appears a few seconds after the session completes, once the trigger has run, and only when such files exist:

```json
"filesNotLaunchedByTriggers": {
    "totalFiles": 1500,
    "workflows": [{ "databaseId": "db1", "workflowId": "convert-each", "filesNotLaunched": 1500 }],
    "otherWorkflows": 0
}
```

`workflows` names only the workflows you may read (their `GET` route and `GET` on the workflow); `otherWorkflows` counts the workflows whose files are in `totalFiles` but that you may not read, without naming them.

File states are `PENDING`, `UPLOADED` (staged and verified), `MOVING`, `DONE`, `FAILED`, `SKIPPED`, `CANCELLED` and `EXPIRED`. `GET /uploads/{uploadId}` still works for a session record and shows its state under the older strings (`processing_async`, `completed`, `completed_with_errors`), for the requester only. The older `POST /uploads/{uploadId}/complete` refuses a session with the generic not-found answer.

## Endpoints

| Method and path                                               | Purpose                                                                                                                                                                                                                                                                                                                                               |
| ------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `POST /uploads/sessions`                                      | Create a session. Answers `201` with `sessionId` (also returned as `uploadId`, the name list and get use), `status`, `expiresAt`, `partSizeBytes` and `limits`. `409 SESSION_LIMIT_REACHED` at the per-user cap; the message names the cap.                                                                                                           |
| `GET /uploads/sessions`                                       | The caller's sessions, newest first, with `canResume` and `canAbort`. Filters `status`, `databaseId`, `assetId`; `pageSize`, `nextToken`.                                                                                                                                                                                                             |
| `GET /uploads/sessions/{uploadId}`                            | One session.                                                                                                                                                                                                                                                                                                                                          |
| `POST /uploads/sessions/{uploadId}/cancel`                    | Cancel: aborts multipart uploads, deletes staged objects, answers `202`. A delayed second pass re-verifies. Repeating it is a no-op, and on an expired session it answers `202` with `EXPIRED`. While the session is `COMPLETING` (its files are moving into the asset) it answers `409 SESSION_COMPLETING`: try again when the session has finished. |
| `POST /uploads/sessions/{uploadId}/complete`                  | Complete the session. `skipFailed: true` skips files that are pending or failed. Answers `202`; `409` with counts while files are pending or failed. Repeating it on a session that is completing or completed answers the same state; on a cancelled session it answers `409 SESSION_NOT_OPEN` with the `status`.                                    |
| `GET /uploads/sessions/{uploadId}/files`                      | The session's files, paged by `nextToken`, filter `state`.                                                                                                                                                                                                                                                                                            |
| `POST /uploads/sessions/{uploadId}/files`                     | Register files (see below).                                                                                                                                                                                                                                                                                                                           |
| `POST /uploads/sessions/{uploadId}/files/complete`            | Complete up to 100 files in one call.                                                                                                                                                                                                                                                                                                                 |
| `POST /uploads/sessions/{uploadId}/files/{fileId}/skip`       | Skip a file and abort its upload.                                                                                                                                                                                                                                                                                                                     |
| `POST /uploads/sessions/{uploadId}/files/{fileId}/complete`   | Complete one file from `ListParts`.                                                                                                                                                                                                                                                                                                                   |
| `POST /uploads/sessions/{uploadId}/files/{fileId}/parts/urls` | Part URLs for one file: `partNumbers`, or `fromPart` with `count`, or `missing`.                                                                                                                                                                                                                                                                      |
| `POST /uploads/sessions/{uploadId}/parts/urls`                | Part URLs for several small files, each by `partNumbers` or `missing`.                                                                                                                                                                                                                                                                                |

### Retrying a create

`clientRequestId` (1 to 64 letters, digits, `_` or `-`) makes a retried create safe. The session id is derived from the requester, the asset and the `clientRequestId`, so a repeat of a create that already succeeded finds that session.

| The repeated call finds                                                  | Answer                                                                                                                                                                    |
| ------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| An open session of the same requester, same options                      | `200` with the session (`status` is `OPEN`).                                                                                                                              |
| An open session created with other options                               | `409 CLIENT_REQUEST_ID_CONFLICT`; `option` names the first option that differs (`completionMode`, `checksumAlgorithm`, `partSizeBytes` or `groupId`). Nothing is changed. |
| A session that is no longer open (cancelled, expired, completed, failed) | `409 CLIENT_REQUEST_ID_USED` with its `uploadId` and `status`. Use a new `clientRequestId` to start another session.                                                      |

A `partSizeBytes` that is left out is not compared. The open-session cap is checked just before the session is written, not in one atomic step, so two creates that arrive at the same moment at the cap can both succeed; the 20 creates a minute limit keeps the overshoot small.

### Register files

Each file is checked for a blocked type, the database's extension rule, reserved path segments (`preview`, `temp-uploads` and the other VAMS folders), the asset path and the key length, then written with one conditional put. A retried batch changes nothing; a file already registered answers `exists`, and the same path with a different size answers `conflict`. The response lists one result per file with `status` `registered`, `exists`, `conflict`, `rejected` (with a `reason` code), `limit` (a cap was reached), `notAttempted` (the time budget ran out; send it again) or `error`.

### Part URLs

`missing: true` reads `ListParts` and returns URLs for the parts S3 does not hold, or holds at the wrong size. A large file is read in pages of 1,000 parts; the response carries `nextToken` when more remain. The first call for a file creates its multipart upload; if S3 reports the upload gone (`NoSuchUpload`), the next call creates a new one and the file is uploaded again. A `FAILED` file is reopened by a part request, up to five attempts.

In a session created with a `checksumAlgorithm` (`SHA-256` or `CRC32C`), each part request also carries `partChecksums`: the part number as a string key and the base64 checksum of that part's bytes as the value (32 bytes for SHA-256, 4 bytes for CRC32C, at most 1,000 entries). Each URL signs the `x-amz-checksum-sha256` (or `x-amz-checksum-crc32c`) header with that value. The client sends that header with the same value on the part `PUT`, and S3 refuses a part whose bytes do not match. A request without a valid checksum for a requested part answers `400` with `PART_CHECKSUM_REQUIRED` or `PART_CHECKSUM_INVALID`. In `missing` mode the server picks the parts, so the response lists the parts it has no checksum for in `checksumNeeded`; ask for those with `partNumbers`. The several-files route takes `partChecksums` inside each file entry. Sessions without a checksum algorithm ignore `partChecksums` and are unchanged.

The several-files route also takes `missing: true` for a file (instead of `partNumbers`) and lists the first 25 parts S3 lacks for it (the entry carries `partsPresent`, `checksumNeeded` in a checksum session, and a `nextToken` to send back as the entry's `nextToken` when more are missing; a bad token fails that entry with `invalidToken`), so a client resuming a session of small files asks for up to 200 files in one call. The call counts as one `ListParts`-bearing call for the user and for the session however many files it names; the one-file route counts one per call. Each `missing` file costs one `ListParts` request, run on a pool inside the call within the 20 second time budget (about 1-2 seconds for 200 one-part files); a file the budget did not reach is listed in `pending` with the reason `timeBudget` or `retry`.

### Complete a file

The server lists the parts and checks that every part is present, each part has its planned size and the total equals the registered size. Missing parts answer `409` and nothing is aborted. A part of the wrong size, an extra part or a wrong total aborts the upload and marks the file `FAILED` (`422`). Files up to 1 GiB and 1,000 parts complete in the call; larger files answer `202` and are queued. A repeat is idempotent.

### Moving files and the end of a session

Once a file is staged and verified, the finaliser moves it into the asset. Every check made at registration is made again at move time against the asset and database as they are then, because a file in `holdUntilComplete` mode can wait for days: the file type, the database's extension rule, reserved paths, the key length, the staged size and the file's content (executable files are refused).

-   **A refused file fails for good.** If a check fails at move time (for example the database now accepts only other file types), that file is not tried again. The files that pass still move. If you completed the session with `skipFailed: true`, the refused file is marked `SKIPPED` with its generic reason and the session ends `COMPLETED`. Without `skipFailed` the file is marked `FAILED` and the session ends `COMPLETED_WITH_ERRORS`, or `FAILED` when no file landed. A `holdUntilComplete` session has no rollback: files that landed stay in the asset, and the failed files stay staged until the session's cleanup. To add a failed file, upload it again in a new session.
-   **Temporary problems are retried.** A throttled or unavailable S3 request, or a file that cannot be read for the moment, is retried automatically (up to five attempts) and does not fail the file. Only when the attempts run out does the file fail.
-   **Files over 5 GiB** are copied by the large object copy engine; smaller files are copied in one request. 5 GiB is the largest object a single S3 copy request can copy, and the same threshold the existing API upload uses, so a session adds no new limit. (The 1 GiB limit is another one: a file over 1 GiB, or over 1,000 parts, is completed in the background after you ask to complete it, and the call answers `202`.)
-   **Notifications.** When the session ends with at least one file in the asset, the asset's subscribers get one email for the whole session, as they do after an upload, and a `uploadSession.completed` event is published once. An [`uploadSession` workflow trigger](workflows.md#upload-session-triggers) fires on that event.

## Asset archive and delete

Archiving or permanently deleting an asset cancels its open sessions first, before any file or record is touched, and without waiting for S3: the call marks each session `CANCELLED`, after which its `GET` answers `404`, and sends it a cleanup message. The upload session finaliser aborts the multipart uploads and deletes the staged objects, retrying until clean, and the session head and its file items expire by time to live a few hours later. If the message cannot be sent the session stays `CANCELLED` and the time to live of its file items and the bucket's lifecycle rules clean it. The cancel is the first step and stays when a later step fails: a failed archive or delete leaves the asset as it was, but the answer says that its open upload sessions were cancelled (generic text, no ids), and a client starts a new session to continue.

## Sessions that finished with errors

A session completed in `holdUntilComplete` mode ends `COMPLETED_WITH_ERRORS` when a file is refused at move time. `GET /uploads/sessions/{uploadId}` then carries `failedFiles` (up to 20 entries, each with `relativeKey` and a generic `reason` code) and `failedFilesMore` (true when more failed; page them with `GET .../files?state=FAILED`). The files that failed stay staged under `temp-uploads/` for the bucket's lifecycle period (30 days at the defaults). Cancelling the session or skipping the file removes them at once; the files that did land stay in the asset, because a hold-mode session has no rollback.

## Why a session can disappear

An asset archive or permanent delete cancels the asset's open sessions first, so a call that follows answers `404` and the session no longer appears in the list. The answer is the same as for a session that never existed, on purpose: a caller whose access to the asset has ended learns nothing about it. A soft archive can be undone, but the cancelled session cannot; upload the files again after the asset is restored.

An expired session answers `410 SESSION_EXPIRED`. The body carries `cleanup`: `complete` when the staged parts are already removed, `continuing` while they are still being removed. A client must say only what the body says.

## Permissions are checked on every call

Every session call is checked again when it is made, with a short authorizer cache (the cache time of the API's authorizer). A user whose role is removed can finish calls that arrive inside that window, and files registered while the role was valid are still moved by the finaliser, which does not ask again at move time. Cancelling a session needs only that the caller is its requester.

## Audit trail

A session upload writes the audit actions `uploadSessionCreate`, `uploadSessionFilesRegister`, `uploadSessionPartUrls`, `uploadSessionFileComplete`, `uploadSessionFileSkip`, `uploadSessionComplete`, `uploadSessionCancel` and, from the finaliser, `uploadSessionMove` (carries the file path) and `uploadSessionSettle` (carries the file count). It writes no `fileUpload` entry, which the one-shot upload writes per file. To find every upload to an asset, search both `fileUpload` and `uploadSessionMove`.

## Paths

Registered paths follow the same rules as the one-shot upload, with one stricter rule: a path under `temp-uploads/` (the staging folder) is refused with `reservedPath`. The one-shot upload route accepts such a path. No session route changes how a one-shot upload behaves.

## Compatibility

`POST /uploads`, `POST /uploads/{uploadId}/complete` and `GET /uploads/{uploadId}` behave as before for every record that is not a session. A client that does not find `UPLOADSESSIONS` in `featuresEnabled`, or that receives `404` or `403` on session create, uses the older flow.
