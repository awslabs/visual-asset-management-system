---
sidebar_label: Upload Sessions
title: Upload Session Commands
---

# Upload Session Commands

A resumable upload is tracked by an upload session on the server. The session holds the files you registered, and Amazon S3 holds the parts already uploaded. If an upload stops (a lost connection, an expired sign-in, a closed laptop), `vamscli upload-session resume` asks the server which parts are missing and sends only those.

Deployments with upload sessions enabled (`app.uploadSessions.enabled`, feature switch `UPLOADSESSIONS`) use a session for every `file upload` and `sync file push` of asset files. A deployment without them keeps the one-shot upload, which cannot be resumed; `--resume`, `--session-id`, `--part-size`, `--slow-network`, `--restart-changed` and `--verify` then fail with a message that says so. Asset previews (`--asset-preview`) never use a session.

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

Resume a session that stopped. The saved local state names the files, so you do not repeat the paths.

```bash
vamscli upload-session resume <SESSION_ID>
vamscli upload-session resume <SESSION_ID> --root /new/location/of/the/data
vamscli upload-session resume <SESSION_ID> --restart-changed
```

| Option               | Description                                                                                   |
| -------------------- | --------------------------------------------------------------------------------------------- |
| `--root`             | Local directory the files are under, when it moved since the upload started                   |
| `--parallel-uploads` | Maximum parallel part uploads (default: 10)                                                   |
| `--retry-attempts`   | Retry attempts per part (default: 3)                                                          |
| `--slow-network`     | Use fewer parallel parts, more retries and longer timeouts                                    |
| `--restart-changed`  | Upload files that changed since the session started in a new session, instead of failing them |
| `--verify`           | Refuse to resume unless the session was started with checksums (`file upload --verify`)       |
| `--force-skip`       | Complete the session over files that cannot be uploaded, skipping them                        |
| `--async-timeout`    | Seconds to wait for the session to finish (default: 3600)                                     |
| `--hide-progress`    | Hide the progress display                                                                     |
| `--json-output`      | Output the result as JSON                                                                     |

Resume refuses when the API says you cannot resume the session (`canResume` is false: it is not open, or your role lacks the upload session grants). A local file that is missing, or whose size or modified time differs from when the session started, is reported as a `changed_file` failure and the session stays open; fix the file, or use `--restart-changed`. A path in the saved state that would leave the root is refused.

---

## upload-session cancel

Cancel a session. Its uploaded parts are discarded and it cannot be resumed. Files the session already moved into the asset stay there.

```bash
vamscli upload-session cancel <SESSION_ID>
```

Cancel is a `POST` to `/uploads/sessions/{uploadId}/cancel`. It needs the `canAbort` decision from the API; a role without the grant for that route gets a message that says so (HTTP 403). The saved local state is removed.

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

An expired sign-in saves the state, prints the sign-in and resume commands in text mode, and exits 1 with `failure_class` `auth`. After `vamscli auth login`, run the resume command.

---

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
