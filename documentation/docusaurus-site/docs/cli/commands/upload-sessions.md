---
sidebar_label: Upload Sessions
title: Upload Session Commands
---

# Upload Session Commands

A resumable upload is tracked by an upload session on the server. The session holds the files you registered, and Amazon S3 holds the parts already uploaded. If an upload stops (a lost connection, an expired sign-in, a closed laptop), `vamscli upload-session resume` asks the server which parts are missing and sends only those.

Deployments with upload sessions enabled (`app.uploadSessions.enabled`, feature switch `UPLOADSESSIONS`) use a session for every `file upload` and `sync file push` of asset files. A deployment without them keeps the one-shot upload, which cannot be resumed; `--resume`, `--session-id`, `--part-size`, `--slow-network`, `--restart-changed` and `--verify` then fail with a message that says so. Asset previews (`--asset-preview`) never use a session.

Before the first fresh session of a command, the CLI reads the deployment's feature list once (`GET /secure-config`) and stores it in the profile. A deployment that has turned `UPLOADSESSIONS` off since you signed in therefore costs no refused `POST /uploads/sessions`: the upload goes the one-shot way at once. If the list cannot be read, the CLI still tries the session.

If the API refuses to create a session for a fresh upload (HTTP 403, for a role without the upload session routes, or 404), the command says so once and uploads in one shot, which cannot be resumed; with `--json-output` the result carries `upload_session_fallback` (`one-shot`) and `upload_session_fallback_reason`. The fallback does not apply with `--resume` or `--session-id`, or when `--part-size`, `--slow-network`, `--restart-changed` or `--verify` was given, because those need a session.

A fresh upload is the default and never asks a question. In text mode, when this asset has an unfinished session on your machine, the command prints a hint that names it. Resuming is always your choice: `upload-session resume`, or `file upload --resume`.

---

## Local state

The CLI keeps one small journal per session in the profile directory (`upload-sessions/<session id>.jsonl`). It records where the local files are and what they looked like (size and modified time) when the session started. It holds no URL, token or credential. The directory is readable by you only, and the journal is bound to the profile, the user and the API: another profile or user cannot resume it. The server's list of uploaded parts is the authority, so the journal does not list parts.

The journal of a session that finished or was cancelled is removed. One that stopped stays until you resume or cancel it.

---

## upload-session list

List your upload sessions, newest first.

```bash
vamscli upload-session list
vamscli upload-session list -d my-db -a my-asset --status OPEN
vamscli upload-session list --auto-paginate --json-output
```

| Option             | Description                                                                                                |
| ------------------ | ---------------------------------------------------------------------------------------------------------- |
| `-d, --database`   | Only sessions of this database                                                                             |
| `-a, --asset`      | Only sessions of this asset                                                                                |
| `--status`         | `OPEN`, `COMPLETING`, `COMPLETED`, `COMPLETED_WITH_ERRORS`, `FAILED`, `CANCELLED`, `EXPIRING` or `EXPIRED` |
| `--page-size`      | Sessions per page (default 50, at most 200)                                                                |
| `--starting-token` | Pagination token from a previous page                                                                      |
| `--auto-paginate`  | Fetch every page                                                                                           |
| `--json-output`    | Output the API response as JSON                                                                            |

Each row carries `canResume` and `canAbort`, the API's decisions for you, and `localState`, which is true when this machine holds the saved state for the session.

---

## upload-session get

Show one session with its counters. With `--files` it also lists the session's files and their states.

`upload-session get` prints `continue from this machine with: vamscli upload-session resume <id> --root <dir>` when this machine has no saved state:

```bash
vamscli upload-session get <SESSION_ID>
vamscli upload-session get <SESSION_ID> --files --state FAILED
```

| Option             | Description                                                                     |
| ------------------ | ------------------------------------------------------------------------------- |
| `--files`          | Also list the files of the session                                              |
| `--state`          | With `--files`: only files in this state (`PENDING`, `UPLOADED`, `FAILED`, ...) |
| `--page-size`      | With `--files`: files per page (at most 500)                                    |
| `--starting-token` | With `--files`: pagination token from a previous page                           |
| `--json-output`    | Output the API response as JSON                                                 |

When a workflow trigger did not launch some files of the session (one `uploadSession` trigger starts at most 100 runs for one session), the text view adds a line with the number of files, one line per workflow you may read with its count, and the number of other workflows, which are not named. `--json-output` carries the API's `filesNotLaunchedByTriggers` field unchanged.

---

## upload-session resume

Resume a session that stopped. The saved local state names the files, so you do not repeat the paths. A session this machine has no saved state for is continued with `--root` (see [Continue an upload started elsewhere](#continue-an-upload-started-elsewhere)).

```bash
vamscli upload-session resume <SESSION_ID>
vamscli upload-session resume <SESSION_ID> --root /new/location/of/the/data
vamscli upload-session resume <SESSION_ID> --restart-changed
```

| Option               | Description                                                                                                                                       |
| -------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--root`             | Local directory the files are under: when it moved, or, for a session without saved state, the directory that holds each file at its relative key |
| `--skip-missing`     | Without saved state: skip the files that are not under `--root` instead of leaving them pending                                                   |
| `--parallel-uploads` | Maximum parallel part uploads (default: 10)                                                                                                       |
| `--retry-attempts`   | Retry attempts per part (default: 3)                                                                                                              |
| `--slow-network`     | Use fewer parallel parts, more retries and longer timeouts                                                                                        |
| `--restart-changed`  | Upload files that changed since the session started in a new session, instead of failing them                                                     |
| `--verify`           | Refuse to resume unless the session was started with checksums (`file upload --verify`)                                                           |
| `--force-skip`       | Complete the session over files that cannot be uploaded, skipping them                                                                            |
| `--async-timeout`    | Seconds to wait for the session to finish (default: 3600)                                                                                         |
| `--hide-progress`    | Hide the progress display                                                                                                                         |
| `--json-output`      | Output the result as JSON                                                                                                                         |

Resume refuses when the API says you cannot resume the session (`canResume` is false: it is not open, or your role lacks the upload session grants). A local file that is missing, or whose size or modified time differs from when the session started, is reported as a `changed_file` failure and the session stays open; fix the file, or use `--restart-changed`. A path in the saved state that would leave the root is refused. Two `vamscli` processes cannot drive one session at once: a lock file (`upload-sessions/<session id>.lock`, holding the process id) makes the second one stop with a message. `file upload` takes the lock as soon as its session exists, and `upload-session resume` and `file upload --resume` take it before they start, so a resume while the first run is still alive (for example, a run you stopped with Ctrl+Z, or one still running in another terminal) is refused. A lock left by a process that is gone, or older than a day, is taken over. The lock is advisory and only avoids duplicate transfers, because the server's part list stays authoritative.

### How resume finds the missing parts

A resume does not trust the journal for parts. For each file the server lists the parts Amazon S3 holds (S3 `ListParts`, every page) and returns upload URLs only for the parts S3 lacks. A part counts only once S3 has stored it; a part whose upload was cut off is not listed and is sent again. When every part is there, the CLI asks the server to complete the file, and the server lists the parts again before it completes the upload. If parts are still missing then, the server answers HTTP 409 with `status` `incomplete`, `missingParts` (the count) and a message, and the CLI sends the missing parts and completes again, up to four rounds.

If another upload of the same file is still sending parts while it is completed (another machine, or the web app, on the same session), S3 can refuse the completion. On a bucket encrypted with an AWS KMS key this is likely, because each copy of a part gets a new ETag. The server then keeps the file pending and answers HTTP 409 `partsChanged`; nothing already uploaded is removed. The CLI waits a few seconds and completes the file again. For a large file (over 1 GiB or 1,000 parts) the server retries the completion itself every 30 seconds for about five minutes. If the parts keep changing, the file fails with a message that another upload may still be running: stop it, then resume.

### Continue an upload started elsewhere

A session survives a client restart, expired links and a changed device. When the session was started in the web app, on another computer, or by a CLI whose saved state is gone, `upload-session get` and `upload-session list` show `canResume` without saved state here, and the command to continue it needs the folder that holds the files:

```bash
vamscli upload-session get <SESSION_ID>
vamscli upload-session resume <SESSION_ID> --root /data/shoot-42
vamscli file upload -d <DATABASE> -a <ASSET> --resume --session-id <SESSION_ID> --root /data/shoot-42
```

The CLI reads the session and its files from the API and looks for each file at `<root>/<relative key>`. It sends only the parts the server lacks and then saves a local state, so a later `--resume` needs no `--root`.

-   A file that is not under `--root` stays pending and is listed; the session stays open. `--skip-missing` marks it skipped so the rest can complete.
-   A local file whose size differs from the one registered is reported as changed (`failure_class` `changed_file`) and is not sent; add `--restart-changed` to upload it in a new session.
-   The API keeps no content fingerprint, so only the size is compared. A session started with `--verify` has S3 check every part; for a session without checksums the command says that only sizes were compared.
-   With `--json-output` the result gains `adopted_session: true`.

---

## upload-session cancel

Cancel a session. Its uploaded parts are discarded and it cannot be resumed. Files the session already moved into the asset stay there.

```bash
vamscli upload-session cancel <SESSION_ID>
```

Cancel is a `POST` to `/uploads/sessions/{uploadId}/cancel`. It needs the `canAbort` decision from the API; a role without the grant for that route gets a message that says so (HTTP 403). The saved local state is removed. A session that has already expired is cleared too: the command calls the cancel route (the API answers `EXPIRED`), removes the local state and says the session had expired. While the finaliser is moving the files of a completed session the API answers HTTP 409 `SESSION_COMPLETING`; the command then exits 1 with `error_type` `UploadSessionBusyError` and the text `The upload is being finalised; try again in a minute.`. When the API answers `cleanup: continuing`, the text says that some uploaded parts are still being removed instead of saying they are gone; `--json-output` returns the API's field as it is.

---

## Failures, classes and exit codes

An upload that stops exits 1. With `--json-output` the result (or the error document) carries these additive fields:

| Field               | Meaning                                                                                                                                                                                                      |
| ------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `upload_session_id` | The session                                                                                                                                                                                                  |
| `resumable`         | `true` when the session is still open and can be resumed                                                                                                                                                     |
| `resume_command`    | The command that resumes it                                                                                                                                                                                  |
| `failure_class`     | `auth` (the sign-in expired), `network` (the API or S3 could not be reached), `expired` (the session expired on the server; not resumable), or `changed_file` (a local file differs from the registered one) |

The summary also carries `session_status`. When files are left over, or an upload call answered that the session is no longer open (HTTP 409 `SESSION_NOT_OPEN`, 404 or 410), the CLI reads the session once before it prints the summary, so a cancelled session reads `CANCELLED` (with `session_status_reason` `userCancelled` when the user cancelled it), an expired one `EXPIRED`, and one the server no longer returns `NOT_FOUND` (reason `sessionNotFound`). `NOT_FOUND` also covers a session whose asset was archived or deleted during the upload, or that you can no longer read. `session_status_reason` holds the server's `cancelledReason` when the session carries one; it is left out for `OPEN`, `COMPLETING` and `COMPLETED`. A session that is no longer open has `resumable` `false`, no `resume_command`, and its local journal is closed. The text summary says `The upload session <id> is CANCELLED (reason: userCancelled). It cannot be resumed.`; for `NOT_FOUND` it says the session was not found, for example because its asset was archived or deleted or you can no longer read it.

An expired sign-in saves the state, prints the sign-in command, the session id and the resume command in text mode (also with `--hide-progress`), and exits 1 with `failure_class` `auth`. After `vamscli auth login`, run the resume command.

When two clients resume one session, the one that finishes second does not print Amazon S3's `NoSuchUpload`: it reads the session, counts the files the other client stored as uploaded, and says `Another client finished this upload session.` in `session_note`.

Failure text in the local state and on the console has URL query strings and `X-Amz-` values masked.

---

### Notices

A file in a folder named like VAMS system data (`pipeline`, `pipelines`, `preview`, `previews`, `temp-upload`, `temp-uploads`, `workspace`, `workspaces`) is uploaded like any other file and counts as successful. The result then carries `notices`, one entry per such file: `{"relative_key": "/src/pipeline/run.py", "code": "reservedFolderNotIndexed", "segment": "pipeline"}`. The text summary prints a **Notices** block: how many files are in folders with those names, that they are stored but are not indexed, searchable or started by workflow triggers automatically, and up to 20 of their paths. Without such files the result has no `notices` field. `notices` is additive and does not change the exit code.

## Limits, retries and rates

The server's limits come from the profile (`uploadSessionLimits`, read at sign-in) and from the create-session response, so the CLI follows a deployment's settings without a new release: files per register call, part URLs per call, and the client request rate (5 calls a second by default). A `409` answer with `code` `RETRY`, a `429` and a `503` are tried again after the time the API asks for.

`--part-size` (a value such as `64MiB`) must be between 5 MiB and 5 GiB; the server raises it for a file that would need more than 10,000 parts. `--slow-network` uses 16 MiB parts, at most 3 parallel parts, 3 more retries and longer timeouts. `--verify` creates the session with checksums, so S3 checks every part; it cannot be added to a session later. The CLI hashes each part from the local file before it asks for the part's URL (a batch of parts at a time, so memory stays bounded), sends the checksums with the URL request, and sends the matching `x-amz-checksum-sha256` header on the part upload. A resume hashes the missing parts again from the local file. The default is SHA-256. `--verify-algorithm crc32c` uses CRC32C and needs the optional `crc32c` Python package (`pip install crc32c`); without it the command stops before creating a session and says so.

Part uploads to Amazon S3 honour `HTTPS_PROXY`, `HTTP_PROXY` and `NO_PROXY`, and a CA bundle named by `REQUESTS_CA_BUNDLE` or `SSL_CERT_FILE`, as the API calls do.

## Connectors

The Isaac Sim connector runs `vamscli file upload --json-output --hide-progress` and reads `total_files`, `successful_files` and, for each entry of `sequence_results`, `failed_files` and `failed_file_errors`. The upload session result keeps all of them with the same meaning and only adds fields. The connector gives each command 600 seconds. An upload cut off by that timeout leaves its session open: run `vamscli upload-session resume <SESSION_ID>` to finish it (`vamscli upload-session list` shows the id). The ArcGIS Pro connector does not upload; the commands it runs are unchanged.

---

## Related Pages

-   [File Commands](files.md)
-   [Sync Commands](sync.md)
-   [Automation and Scripting](../automation.md)
