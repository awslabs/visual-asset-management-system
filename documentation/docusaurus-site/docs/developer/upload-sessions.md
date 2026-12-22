# Upload Sessions (developer guide)

How resumable upload sessions are built and operated. The client-facing contract is in [Upload Sessions API](../api/upload-sessions.md). Issue #1528; this page covers the backend API core (issue #2926) and the finaliser (issue #2927).

## Records

-   **Head record** -- in the existing asset uploads table (key `uploadId` + `assetId`), marked `resumable: true` with `files: []`. The empty list is a rollback guard: a code version that does not know sessions refuses every key against it. It holds the requester (`UserId`), the asset and database, the completion mode, the part size, `sessionExpiresAt` (the logical expiry, enforced in code on every call) and `expiresAt` (the DynamoDB time-to-live, the logical expiry plus 7 days), and advisory counters. The head is found by a query on the partition `uploadId`; only session heads use a UUID id. The table's indexes are unchanged.
-   **File items** -- in `UploadSessionFilesStorageTable` (partition `uploadId`, sort key `fileId`, TTL `expiresAt`, a stream with the old image, no indexes). The item stores the file's state, part table, S3 upload id, and the staged bucket, key and version, so cleanup needs no asset lookup. File ids are the base32 SHA-256 of the final key, 26 characters.
-   **Staging** -- `<baseAssetsPrefix>temp-uploads/<tag>/<final key>`, the same layout and reserved prefix as the older upload flow.

## Calls and cost

Every route is bounded: 20 seconds of work in the 29 second API limit, 5 MiB of response, at most 16 parallel S3 or DynamoDB calls, `ListParts` pages of 1,000 parts. Registering uses one conditional `PutItem` per file; the file and byte caps are reserved on the head with one conditional update before the puts and the unused room is given back after, so a cap is never exceeded (the counters are advisory and the finaliser recounts). The multipart upload of a file is created at its first URL request: one caller wins a conditional write of `s3Creation = creating`, creates the upload and stores its id; a loser waits briefly (and a claim older than 60 seconds is taken over). Single-part files use the same path, so a resume costs one `ListParts` call.

## Rate counters

Per-user call counters are items of the uploads table (`RATE#UPLOADSESSION#<scope>#<caller>#<period>`), one atomic conditional update each, failing closed. Their sort key is one of 16 values (`VAMS#RATELIMIT#00` to `#15`, a stable hash of the item name), because the table's asset index uses that attribute as its hash key and one shared value would put every counter write on one index partition. The older upload limiter keeps `VAMS#RATELIMIT`. Counters written under the unspread key by an earlier build are not read again and expire with their period, so the first period after an upgrade counts from zero.

## Turning the feature off and on

Setting `app.uploadSessions.enabled` to `false` removes the finaliser queue, both dead-letter queues, the alarms, both Lambda functions and the stream mapping, and orphans the retained file-item table. Setting it back to `true` creates a new table with a new generated name and does not adopt the old one, so in-flight sessions are lost: a session created before the switch-off still lists on `GET /uploads/sessions` with its file count, its file list is empty, and its staged objects stay until the bucket lifecycle rules remove them. While the feature is off, `POST /uploads/sessions` answers `403` from API Gateway and `GET /uploads/sessions` falls to `GET /uploads/{uploadId}` and answers `400`. See the configuration reference for the operator steps.

## Expiry and cleanup

1.  Every session call compares `sessionExpiresAt` with the clock; the call that notices expiry reconciles the session within its time budget (the next call continues). Every session route answers `410` with `code: SESSION_EXPIRED` for an expired session except cancel (`_load_session(..., allow_expired=True)`), which answers `202` with `status: EXPIRED` and changes nothing.
2.  Create and list reconcile the caller's own expired sessions, at most five.
3.  S3 lifecycle rules on VAMS-created asset buckets abort incomplete multipart uploads after `max(7, expiryDays)` days and expire `temp-uploads/` after `max(30, expiryDays + 7)` days. An external bucket needs its own abort rule.
4.  DynamoDB time to live removes head and file records 7 days after the logical expiry.
5.  The stream cleanup function (`uploadSessionCleanup`) receives the old image of every file item DynamoDB removes by time to live, aborts its multipart upload, deletes its staged object versions and finishes. It is idempotent, retries failed batches and dead-letters a record after three attempts into the cleanup dead-letter queue, which has an alarm.

Cancelling also shortens the items' TTL to about an hour and queues a delayed `cleanupCheck`, because an abort can race parts still in flight. A cancel whose own cleanup finished clean (every multipart upload aborted, every staged object removed) frees its slot in the per-user cap of open sessions at once by setting `cleanupVerifiedAt`; the delayed pass still re-checks. A cancel that could not finish keeps the slot until a later pass verifies it, and for at most 30 minutes after the cancel.

An archived or permanently deleted asset cancels its open sessions (`common/uploadSessions.cancel_sessions_for_asset`, called by the asset service): the multipart uploads are aborted, staged objects deleted and file items removed. A database that still holds assets cannot be deleted, so no database hook is needed.

## Finaliser queue messages

The session routes enqueue; the finaliser (`uploadSessionFinaliser`) consumes. Messages are JSON with `"v": 1`:

| `type`         | Fields                                  | Sent by                                                                                   |
| -------------- | --------------------------------------- | ----------------------------------------------------------------------------------------- |
| `moveRange`    | `uploadId`, `afterFileId`, `limit` (50) | complete session (first range), the finaliser (the next range), a read of a stuck session |
| `moveFiles`    | `uploadId`, `fileIds` (at most 50)      | complete file in `autoMove` mode, the finaliser after `completeFile`                      |
| `completeFile` | `uploadId`, `fileId`                    | complete file over 1 GiB or 1,000 parts                                                   |
| `cleanupCheck` | `uploadId` (delay 15 minutes)           | cancel                                                                                    |
| `settle`       | `uploadId`                              | the large object copy engine, after it recorded a session file's outcome                  |

## The finaliser

The consumer takes five messages per invocation, reports a failed message as a failed batch item (so only it returns to the queue and, after five receives, lands in the finaliser dead-letter queue), runs at most `moveMaxConcurrency` at once with the same reserved concurrency, and has a 5 minute timeout against the queue's 30 minute visibility timeout. A message that is not schema 1 or names no session is dropped.

-   **Completion modes** -- `autoMove` moves a file as soon as its file complete enqueues it; files that landed stay in the asset whatever happens to the session later. `holdUntilComplete` moves nothing until the session is completed, then walks the files in ranges of 50: each range enqueues the next, so memory and work per invocation stay bounded however many files the session holds, and the last range settles the session. There is no rollback: a move that is refused fails that file and the session ends `COMPLETED_WITH_ERRORS` (or `FAILED` when no file landed), with the failed files still staged until the session's cleanup.
-   **One file** -- claim (`UPLOADED` to `MOVING`, with a six minute lease that another worker takes over after a crash), repeat every check against the asset and database as they are now (`common/uploadSessionChecks.py`, the same function registration uses) and against the staged **version** (size, executable header), copy to the final key, delete the staged object, mark `DONE`. A move token on the file item is stamped on the copy, so a retry after a copy that landed finds the object and does not write it twice. A zero-byte file is created at move time. A file over the large object copy threshold (5 GiB) is handed to the copy engine, which records its outcome on the file item and sends `settle`.
-   **Why 5 GiB** -- the finaliser copies a staged file with one repeat-safe copy request up to 5 GiB and hands a larger file to the large object copy engine. 5 GiB is the limit of a single S3 `CopyObject` and the threshold the existing API upload already uses for the engine, so no third threshold exists. The 1 GiB in the issue text is the other limit: a file over 1 GiB or 1,000 parts is completed by the finaliser instead of inside the file-complete call (the API answers `202`), because that call must finish within the API's 29 seconds.
-   **Failures** -- a refusal no retry fixes (a blocked type, a changed size, a missing staged object) fails the file with a generic reason code and an `uploadSessionMoveFailed` audit record. A transient failure gives the file back (`UPLOADED`, `lastMoveError` set) and the message is retried; after five attempts the file fails.
-   **Settle** -- when no file is `PENDING`, `UPLOADED` or `MOVING`, one conditional write moves the head out of `COMPLETING`, so the session ends exactly once however many workers run it. The `uploadSession.completed` event is claimed on the head (`eventEmittedAt`) before it is published and the claim is released when the publish fails, so the redelivered message emits it. The expiry event is emitted the same way by the call that moves an expired session to `EXPIRED` (best effort). The event carries identifiers, the requester, the options and the count of files per state, never a file list, a bucket or a key (contract owner: issue #1564).
-   **Subscribers** -- the call that settles a session with at least one landed file asks the subscription email function to notify the asset's subscribers, once per session (not per file), the way the upload completion does once per upload. It is an asynchronous invoke with the database and asset ids, best effort. The finaliser's role may invoke only that function.
-   **Authorization** -- the finaliser makes no Casbin check. The permission was decided when the session was completed; a role that loses access afterwards does not stop the move. The files carry the requester as their change user, and the audit records are system actions with `onBehalfOf` naming the requester.
-   **Stuck sessions** -- there is no scheduler. A `COMPLETING` session that is read more than 15 minutes after its moves were last requested asks the finaliser to move again (one request per window); a `MOVING` file whose lease ran out is taken over by that run.
-   **Delayed cleanup** -- `cleanupCheck` repeats the cancel cleanup (it also aborts an upload id stored on a `CANCELLED` file by a part-URL call that raced the cancel) and sets `cleanupVerifiedAt`.

## Operations

-   **Dead-letter queues** -- a message in the finaliser or cleanup dead-letter queue is signalled by an alarm. A move is safe to repeat, so redrive the finaliser messages once the cause is fixed (start a redrive from the queue's console page, or send the message body again). For a cleanup message, abort the file's multipart upload and delete the staged object named by the stream record, then delete the message.
-   **Orphan multipart uploads** -- list incomplete uploads of a bucket under the staging prefix (`aws s3api list-multipart-uploads --prefix <baseAssetsPrefix>temp-uploads/`) and abort the ones whose session is gone.
-   **Turning the feature off** -- with open sessions on an external bucket their parts stay until the bucket's abort rule applies; let sessions end first.
-   **Logs** -- no handler logs a presigned URL or an S3 upload id; the audit record of a URL request holds the number of URLs.
