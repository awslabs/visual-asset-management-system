---
sidebar_label: Jobs
title: Jobs Commands
---

# Jobs Commands

List the job kinds a deployment offers, start a job, follow it and cancel it. The commands use the core [Jobs API](../../api/jobs.md), the same routes the web app uses. Jobs are part of core VAMS and need no feature switch.

A job belongs to the user who created it. Another user's job cannot be read by its ID: the answer is the same `Job not found` as for an unknown ID. A job is removed after its kind's retention period (1 to 90 days after it ends).

The API decides what you may see, create and cancel. The commands never work out a permission on their own, and a job's `capabilities.canCancel` value is the API's advice for you, which the cancel route checks again.

Every command below takes `--json-output`; the JSON is the API response unchanged. The full set of job states is `QUEUED`, `RUNNING`, `SUCCEEDED`, `FAILED`, `CANCELLED` and `EXPIRED`.

---

## job kinds

List the job kinds you may use, each with the JSON schema of its `params`.

```bash
vamscli job kinds [OPTIONS]
```

| Option          | Type | Required | Description              |
| --------------- | ---- | -------- | ------------------------ |
| `--json-output` | FLAG | No       | Output raw JSON response |

```bash
vamscli job kinds
vamscli job kinds --json-output
```

The list is empty until a kind registers. A kind of a disabled add-on is not listed.

---

## job list

List jobs, newest first: your own jobs, your own jobs of one database or asset, or (`--all-users`) every user's jobs of one database or asset.

```bash
vamscli job list [OPTIONS]
```

| Option              | Type   | Required | Description                                                                                                                                           |
| ------------------- | ------ | -------- | ----------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--kind`            | TEXT   | No       | Only jobs of this kind                                                                                                                                |
| `--state`           | CHOICE | No       | Only jobs in this state: `QUEUED`, `RUNNING`, `SUCCEEDED`, `FAILED`, `CANCELLED` or `EXPIRED`                                                         |
| `-d, --database-id` | TEXT   | No       | Database ID. Alone it lists that database's jobs; with `-a`, one asset's                                                                              |
| `-a, --asset-id`    | TEXT   | No       | Asset ID. Needs `-d`                                                                                                                                  |
| `--all-users`       | FLAG   | No       | List every user's jobs of the database or asset. Needs `-d`. The API allows it only for a role with that permission, and lists only jobs you may read |
| `--page-size`       | INT    | No       | Jobs per page, 1 to 100 (default 25)                                                                                                                  |
| `--starting-token`  | TEXT   | No       | The `NextToken` of the previous page                                                                                                                  |
| `--json-output`     | FLAG   | No       | Output raw JSON response                                                                                                                              |

```bash
vamscli job list
vamscli job list --kind core.Example --state RUNNING
vamscli job list -d my-db -a my-asset
vamscli job list -d my-db -a my-asset --all-users
vamscli job list --page-size 50 --starting-token <token>
```

A page can hold fewer jobs than the page size and still carry a `NextToken`. The token belongs to you, the route and the filters, and expires after 24 hours. With `--all-users`, each job also carries `ownerUserId`, and another user's job shows empty `params` and `canCancel: false`.

---

## job get

Show one of your jobs, with its state, progress and outputs. Text output lists each output's ID, which `job output-url` takes. The API brings an open job up to date with its backend when it was not touched for 30 seconds.

```bash
vamscli job get -j <jobId> [OPTIONS]
```

| Option          | Type | Required | Description              |
| --------------- | ---- | -------- | ------------------------ |
| `-j, --job-id`  | TEXT | Yes      | Job ID                   |
| `--json-output` | FLAG | No       | Output raw JSON response |

```bash
vamscli job get -j 01KDA1B2C3D4E5F6G7H8J9K0MN
vamscli job get -j 01KDA1B2C3D4E5F6G7H8J9K0MN --json-output
```

---

## job create

Create a job of a registered kind. The job is owned by you.

```bash
vamscli job create --kind <kind> [OPTIONS]
```

| Option          | Type | Required | Description                                                                                                                                                                |
| --------------- | ---- | -------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--kind`        | TEXT | Yes      | Kind ID, for example `core.Example` (see `job kinds`)                                                                                                                      |
| `--params-file` | PATH | No       | JSON file holding the params object                                                                                                                                        |
| `--param`       | TEXT | No       | One param as `KEY=VALUE`. Repeatable. The value is read as JSON when it is valid JSON (`5`, `true`, `["a"]`), otherwise as text. Overrides the same key in `--params-file` |
| `--json-output` | FLAG | No       | Output raw JSON response                                                                                                                                                   |

```bash
vamscli job create --kind core.Example --param databaseId=my-db --param assetId=my-asset
vamscli job create --kind core.Example --params-file params.json
vamscli job create --kind core.Example --params-file params.json --param limit=10
```

The kind checks the params object and names its size limit when a request is too large. A refused request lists up to five `field: reason` pairs. A kind that is unknown, belongs to an add-on that is off, or is not offered to your role answers `Job kind not found`. A `429` or `503` means you hold the most open jobs of the kind, or the kind refused the launch for now; no job was created. A `409` or a kind's own `404` on create is a refusal of the request, not a missing or finished job. When the API sends a machine-readable `code` and `retryAfterSeconds`, the error message carries them and `--json-output` returns them as `code` and `retryAfterSeconds`. A refused create is never re-sent by the CLI: a `429` that carries a `code` is a refusal, not throttling, so rerun the command yourself after the wait.

---

## job cancel

Stop one of your jobs.

```bash
vamscli job cancel -j <jobId> --confirm [OPTIONS]
```

| Option          | Type | Required | Description                |
| --------------- | ---- | -------- | -------------------------- |
| `-j, --job-id`  | TEXT | Yes      | Job ID                     |
| `--confirm`     | FLAG | Yes      | Confirm cancelling the job |
| `--json-output` | FLAG | No       | Output raw JSON response   |

```bash
vamscli job cancel -j 01KDA1B2C3D4E5F6G7H8J9K0MN --confirm
```

A kind that cancels at once ends `CANCELLED`. For the others the job stays open with `cancelRequestedAt` set until its backend confirms the end; follow it with `job get`. A job that already ended, or whose kind cannot be cancelled, is refused.

---

## job output-url

Get a short-lived download link for one output of a job.

```bash
vamscli job output-url <jobId> <outputId> [OPTIONS]
```

| Argument / option | Type | Required | Description                              |
| ----------------- | ---- | -------- | ---------------------------------------- |
| `JOB_ID`          | TEXT | Yes      | Job ID                                   |
| `OUTPUT_ID`       | TEXT | Yes      | Output ID, from the job's `outputs` list |
| `--json-output`   | FLAG | No       | Output raw JSON response                 |

```bash
vamscli job output-url 01KDA1B2C3D4E5F6G7H8J9K0MN archive
```

The answer holds `jobId`, `outputId`, `url` and `expiresInSeconds`. The link is a bearer credential: anyone who holds it can download the output until it expires, so keep it out of tickets and logs. The API decides who may ask (the job's owner, or a role with the shared view), and the job's kind checks the output again when the link is requested. An unknown job, an unreadable job, a kind without outputs and an unknown output all answer `Job output not found`.
