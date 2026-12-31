---
sidebar_label: Bucket
title: Bucket Commands
---

# Bucket Commands

List the Amazon S3 bucket registrations of a deployment, and register, change, set up, validate, enable, disable and delete the buckets an administrator adds at run time. A database stores its assets in one registration (its `defaultBucketId`).

A registration comes from one of two places: the deployment configuration (`source` `static`, `app.assetBuckets`), which these commands only read, or a registration made at run time (`source` `runtime`). Registering at run time needs `app.assetBuckets.runtimeRegistration.enabled` set to `true` (see the [configuration reference](../../deployment/configuration-reference.md)). The CLI reads the deployment's feature switch `RUNTIMEBUCKETS` at sign-in (`vamscli auth login`): when it is missing, every `bucket` command except `bucket list` says why and sends no request:

-   `Run-time bucket registration is not enabled on this deployment (app.assetBuckets.runtimeRegistration.enabled is false)`: the deployment runs VAMS 2.8.0 or later with the setting off.
-   `Run-time bucket registration is not available on this deployment: its VAMS version does not support it (run-time registration needs VAMS 2.8.0 or later)`: the deployment runs an earlier version (its `/secure-config` answer has no `runtimeBucketRegions`).
-   `Run-time bucket registration is not enabled on this deployment: app.assetBuckets.runtimeRegistration.enabled is false, or its VAMS version is earlier than 2.8.0. Sign in again so the CLI can tell which.`: the profile was signed in by a CLI that did not record which.

Run `vamscli auth refresh` or sign in again after an administrator turns the setting on. When the setting is turned off after you signed in, a command reaches a route the deployment no longer has and answers `Run-time bucket registration is not available on this deployment. Sign in again to refresh the feature list.`

The API decides every permission. Each command needs its route grant and the registration's `bucket` permission (`GET` to see it, `PUT` to change or validate it or read its access policy, `DELETE` to delete it). A registration your role may not read answers `Bucket not found`, the same as one that does not exist; one it may read but not change answers `Permission Denied` with the API's reason. See [Bucket configurations](../../api/databases.md#bucket-configurations) in the API reference.

A run-time registration moves through these states:

1. `bucket register` adds it as `pending`: no database can use it yet.
2. Set up the bucket with what `bucket access-policy` prints (bucket policy, key policy for a customer managed key, Amazon EventBridge notifications, CORS), then run `bucket validate --wait` until every check passes. See [External Amazon S3 bucket setup](../../deployment/external-s3-setup.md#validating-a-bucket-registered-at-run-time).
3. `bucket enable` turns it `active`. Databases can now be put on it.
4. `bucket disable` turns it `disabled`, and `bucket enable` turns it back on.
5. `bucket delete` deletes a `pending` or `disabled` registration: one that was never active is **removed**; one that was active is **disconnected** (kept, so its databases and assets still resolve).

A location stored as two rows (an earlier release wrote a second row when only the prefix's spelling changed; `Duplicate Of:` names the first) is one registration: `bucket update`, `enable`, `disable`, `validate` and `delete` act on every row of it, whichever of its `bucketId`s you give, and need your role's permission on every row (otherwise `Not Authorized`, 403).

Every command below takes `--json-output`; the JSON is the API response unchanged (`bucket validate --wait` adds the run's `validation`).

---

## bucket list

List the bucket registrations your role may read.

```bash
vamscli bucket list [OPTIONS]
```

| Option             | Type    | Required | Description                                                                                                         |
| ------------------ | ------- | -------- | ------------------------------------------------------------------------------------------------------------------- |
| `--page-size`      | INTEGER | No       | Number of items per page                                                                                            |
| `--max-items`      | INTEGER | No       | Maximum total items to fetch (only with `--auto-paginate`, default: 10000)                                          |
| `--starting-token` | TEXT    | No       | Token for manual pagination                                                                                         |
| `--auto-paginate`  | Flag    | No       | Automatically fetch all items                                                                                       |
| `--show-inactive`  | Flag    | No       | List every registration your role may read, whatever its status: also `pending`, `disabled` and `disconnected` ones |
| `--json-output`    | Flag    | No       | Output raw JSON response                                                                                            |

Without `--show-inactive` only `active` registrations are listed. `--show-inactive` sends both `showInactive` and `showDisconnected`, so a deployment of an earlier version, which reads only `showDisconnected`, still lists the disconnected registrations. The paging works as for [`database list-buckets`](database.md#database-list-buckets), which lists the same rows; `bucket list` prints the source and status as the Bucket Management page names them (`Source: Added at run time` or `Deployment configuration`, `Status: Pending`), and adds the fallback database (`defaultSyncDatabaseId`), whether synced objects are tagged, the description and the page's history line (`History: Registered on 2026-12-25, enabled on 2026-12-25`, from `transitions` and the registration's times). Each row also shows its KMS key (`KMS Key:`, `bucketKmsKeyArn`) and, on a second row of a location, the row it duplicates (`Duplicate Of:`, `duplicateOfBucketId`). A field the deployment does not answer (an earlier version answers neither) reads `KMS Key: not reported`, and `Tag Synced Objects: Yes` unless the answer says `false`. `--json-output` also carries what a delete would do (`deleteAction`: `remove` or `disconnect`) and your role's allowed actions on the row (`permissions`: `update`, `validate`, `accessPolicy`, `delete`), which the API decides and still checks on each request. This command works whether or not run-time registration is on.

```bash
vamscli bucket list
vamscli bucket list --show-inactive
vamscli bucket list --auto-paginate --max-items 500
vamscli bucket list --show-inactive --json-output
```

---

## bucket get

Show one registration and its latest validation run.

```bash
vamscli bucket get [OPTIONS]
```

| Option              | Type | Required | Description                                                        |
| ------------------- | ---- | -------- | ------------------------------------------------------------------ |
| `-b`, `--bucket-id` | TEXT | Yes      | The registration's `bucketId` (from `bucket list --show-inactive`) |
| `--json-output`     | Flag | No       | Output raw JSON response                                           |

The validation part shows the run ID, its state (`Running`, `Passed` or `Failed`), when it started and finished (as `2026-12-25 04:17:24 UTC`), a summary line that names the failed checks and counts the checks that did not run because of them (`Summary: 1 check failed: Layout. 3 checks did not run because of it.`), and each check by its name and id, as in `✓ Owner and Region (ownerAndRegion): Passed`, with its result (`✓` Passed, `✗` Failed, `!` Warning, `–` Not run) and reason. A check that did not run because an earlier check failed (`notRun`, or, from a deployment of an earlier version, `fail` with the reason `Not run because an earlier check failed`) is not a failure. A run that stopped on an unexpected error shows the one check `Validation run (run)`. `Current: No` means the registration's settings changed after the run, so the run no longer enables it. The output also shows `KMS Key:` and, on a second row of a location, `Duplicate Of:`; `--json-output` carries `deleteAction` and `permissions` as in `bucket list`. Works for registrations of both sources.

```bash
vamscli bucket get -b a1b2c3d4-e5f6-7890-abcd-ef1234567890
vamscli bucket get -b a1b2c3d4-e5f6-7890-abcd-ef1234567890 --json-output
```

---

## bucket register

Register a bucket and prefix of the deployment account at run time. A bucket of another AWS account cannot be registered at run time; add it to the deployment configuration (see [Before you register a bucket at run time](../../deployment/external-s3-setup.md#before-you-register-a-bucket-at-run-time)).

```bash
vamscli bucket register [OPTIONS]
```

| Option                                                   | Type   | Required | Description                                                                                                                       |
| -------------------------------------------------------- | ------ | -------- | --------------------------------------------------------------------------------------------------------------------------------- |
| `--bucket-name`                                          | TEXT   | Yes      | The bucket: 3-63 lower-case letters, digits and hyphens, no dots                                                                  |
| `--bucket-region`                                        | TEXT   | Yes      | The bucket's AWS Region: the deployment Region or one in `app.assetBuckets.runtimeRegistration.regions`                           |
| `--default-sync-database-id`                             | TEXT   | Yes      | The fallback database of direct writes whose folder names none bucket sync can use (see below)                                    |
| `--base-assets-prefix`                                   | TEXT   | No       | The prefix VAMS uses in the bucket (default `/`, the bucket root)                                                                 |
| `--bucket-kms-key-arn`                                   | TEXT   | No       | The customer managed key the bucket encrypts with: a key of the deployment account in the bucket's Region                         |
| `--asset-layout`                                         | CHOICE | No       | `{assetId}` or `{databaseId}/{assetId}` (the default for a new registration)                                                      |
| `--auto-create-assets` / `--no-auto-create-assets`       | Flag   | No       | Whether a direct write into a folder no asset owns creates an asset (default: yes)                                                |
| `--auto-create-databases` / `--no-auto-create-databases` | Flag   | No       | Whether a direct write under a folder named after a missing database creates it (default: no; only with `{databaseId}/{assetId}`) |
| `--tag-synced-objects` / `--no-tag-synced-objects`       | Flag   | No       | Whether bucket sync tags the file versions it syncs (default: yes)                                                                |
| `--description`                                          | TEXT   | No       | At most 256 characters                                                                                                            |
| `--json-output`                                          | Flag   | No       | Output raw JSON response                                                                                                          |

An option you leave out is not sent, so the API's default applies. The new registration is `pending`; the output lists the next steps as the commands to run, in order: `bucket access-policy` (apply what it prints), `bucket validate --wait`, `bucket enable` (`--json-output` carries the API's `nextSteps` and the generated access as `accessPolicy`).

The fallback database (`--default-sync-database-id`) receives a direct write whose folder names no database bucket sync can use. Bucket sync uses the database you name when that database is on this registration (its `defaultBucketId`); any other name is the base of a new database, `<name>-<8 hex characters>`, that bucket sync creates on this registration. A new registration has no database on it yet, so at registration the name is always such a base (the API checks that your role may create databases); naming a database you may read that is on another bucket is refused. When the same bucket and prefix were registered before and left (an entry removed from `app.assetBuckets`, or a run-time registration deleted after it was active), the registration comes back instead, with its `bucketId`, layout, databases and assets: the output says `This location was registered before; it keeps its ID, layout and assets.` (`revived: true` in `--json-output`).

The API refuses a prefix that equals, contains or sits inside another registration of the same bucket, a location of the deployment configuration, a Region, key or fallback database it does not allow, and a bucket VAMS keeps other data in (`Bucket registration refused: <reason>`), and a location already registered at run time (`Bucket registration conflict: This bucket and prefix are already registered`).

```bash
vamscli bucket register --bucket-name site-scans --bucket-region us-east-1 \
  --default-sync-database-id scans

vamscli bucket register --bucket-name site-scans --bucket-region us-east-1 \
  --default-sync-database-id scans --base-assets-prefix projects/ \
  --asset-layout "{assetId}" --description "Site scans" --json-output
```

---

## bucket update

Change the settings of a run-time registration.

```bash
vamscli bucket update [OPTIONS]
```

| Option                                                   | Type | Required | Description                                                                                       |
| -------------------------------------------------------- | ---- | -------- | ------------------------------------------------------------------------------------------------- |
| `-b`, `--bucket-id`                                      | TEXT | Yes      | The registration's `bucketId`                                                                     |
| `--default-sync-database-id`                             | TEXT | No       | A new fallback database: one on this registration, or the base name of a new one (see `register`) |
| `--auto-create-assets` / `--no-auto-create-assets`       | Flag | No       | Whether a direct write into a folder no asset owns creates an asset                               |
| `--auto-create-databases` / `--no-auto-create-databases` | Flag | No       | Whether a direct write under a folder named after a missing database creates it                   |
| `--tag-synced-objects` / `--no-tag-synced-objects`       | Flag | No       | Whether bucket sync tags the file versions it syncs                                               |
| `--description`                                          | TEXT | No       | New text                                                                                          |
| `--bucket-kms-key-arn`                                   | TEXT | No       | A new customer managed key; the registration goes back to `pending` until it is validated again   |
| `--remove-bucket-kms-key`                                | Flag | No       | Remove the registration's key (not with `--bucket-kms-key-arn`)                                   |
| `--json-output`                                          | Flag | No       | Output raw JSON response                                                                          |

Give at least one setting. The bucket name, prefix, Region and layout never change. A registration of the deployment configuration answers `Bucket registration refused: This bucket and prefix are defined in the deployment configuration and cannot be changed here`. To turn a registration on or off, use `bucket enable` and `bucket disable`.

```bash
vamscli bucket update -b a1b2c3d4-e5f6-7890-abcd-ef1234567890 --default-sync-database-id other-db
vamscli bucket update -b a1b2c3d4-e5f6-7890-abcd-ef1234567890 --no-auto-create-assets --json-output
```

---

## bucket access-policy

Show what a run-time registration's bucket needs so the deployment's roles can use it.

```bash
vamscli bucket access-policy [OPTIONS]
```

| Option              | Type | Required | Description                   |
| ------------------- | ---- | -------- | ----------------------------- |
| `-b`, `--bucket-id` | TEXT | Yes      | The registration's `bucketId` |
| `--json-output`     | Flag | No       | Output raw JSON response      |

Prints, each in full so it can be copied, the generated bucket policy (statement ids start with `Vams`, so they merge into the bucket's existing policy), its size against the 20 KB bucket policy limit, the key-policy statements for a registration with a customer managed key, the Amazon EventBridge entry, the CORS rule for the web app's origin, the commands that apply each, and notes on what the policy leaves open. Needs `PUT` on the registration's `bucket` object; a role that may only read registrations answers `Permission Denied`. A registration of the deployment configuration answers `Bucket registration refused` (its access comes from the deployment). How to apply and merge the statements: [The generated access policy](../../deployment/external-s3-setup.md#the-generated-access-policy).

```bash
vamscli bucket access-policy -b a1b2c3d4-e5f6-7890-abcd-ef1234567890
vamscli bucket access-policy -b a1b2c3d4-e5f6-7890-abcd-ef1234567890 --json-output
```

---

## bucket validate

Start a validation run of a registration's current settings.

```bash
vamscli bucket validate [OPTIONS]
```

| Option              | Type    | Required | Description                                                 |
| ------------------- | ------- | -------- | ----------------------------------------------------------- |
| `-b`, `--bucket-id` | TEXT    | Yes      | The registration's `bucketId`                               |
| `--wait`            | Flag    | No       | Wait until the run ends and show its checks                 |
| `--timeout`         | INTEGER | No       | Seconds to wait with `--wait` (default 300, from 1 to 1800) |
| `--json-output`     | Flag    | No       | Output raw JSON response                                    |

The run takes up to about two minutes. Without `--wait` the command prints the run ID and returns; read the result with `bucket get`. With `--wait` it reads the registration every 5 seconds, printing `Still running after <n> seconds...` after each read (not with `--json-output`), until the run ends:

-   **passed**: prints the checks and the `bucket enable` command; exit code 0.
-   **failed**: prints the checks (each failed one with its reason) and `Validation run '<runId>' of bucket '<bucketId>' failed: <checks>`, naming only the checks that failed, by their names (`failed: Layout`); exit code 1. `--json-output` carries `bucketId`, `runId`, `state` and `checks` in the error document.
-   **timeout**: `... is still running after <n> seconds; it keeps running`; exit code 1. The run goes on; check it with `bucket get`.
-   **replaced**: a newer run of the same registration was started meanwhile, and its result is the one recorded; exit code 1.

A second request while a run is running answers `Bucket registration conflict: A validation of this registration is already running`. What each check means and how to fix a failed one: [Validating a bucket registered at run time](../../deployment/external-s3-setup.md#validating-a-bucket-registered-at-run-time).

```bash
vamscli bucket validate -b a1b2c3d4-e5f6-7890-abcd-ef1234567890
vamscli bucket validate -b a1b2c3d4-e5f6-7890-abcd-ef1234567890 --wait
vamscli bucket validate -b a1b2c3d4-e5f6-7890-abcd-ef1234567890 --wait --timeout 600 --json-output
```

---

## bucket enable

Turn a run-time registration on (`status` `active`).

```bash
vamscli bucket enable [OPTIONS]
```

| Option              | Type | Required | Description                   |
| ------------------- | ---- | -------- | ----------------------------- |
| `-b`, `--bucket-id` | TEXT | Yes      | The registration's `bucketId` |
| `--json-output`     | Flag | No       | Output raw JSON response      |

Needs a validation run that passed for the registration's current settings in the last 24 hours; otherwise the API answers `409` and the command shows the API's reason and the `bucket validate --wait` command to run. While a requested validation has not finished, the API answers `409` `A validation of this registration is running; wait for it to finish, then enable it if every check passed`, and the command adds the `bucket get` command that follows the run and the `bucket enable` command to run again once every check passed.

```bash
vamscli bucket enable -b a1b2c3d4-e5f6-7890-abcd-ef1234567890
```

---

## bucket disable

Turn a run-time registration off (`status` `disabled`). VAMS stops using the bucket; its databases and assets answer as disconnected until it is enabled again. Nothing in Amazon S3 changes, and the bucket policy stays until an administrator removes it. Files written to the bucket while the registration is disabled are not added to VAMS and stay in the bucket; enabling it again does not add them. A file written into an existing asset's folder shows in that asset's file list once the registration is enabled again, because the file list reads the bucket, but it has no metadata and no search entry and starts no workflow. The command prints that note after the registration.

```bash
vamscli bucket disable [OPTIONS]
```

| Option              | Type | Required | Description                   |
| ------------------- | ---- | -------- | ----------------------------- |
| `-b`, `--bucket-id` | TEXT | Yes      | The registration's `bucketId` |
| `--json-output`     | Flag | No       | Output raw JSON response      |

```bash
vamscli bucket disable -b a1b2c3d4-e5f6-7890-abcd-ef1234567890
```

---

## bucket delete

Delete a `pending` or `disabled` run-time registration.

```bash
vamscli bucket delete [OPTIONS]
```

| Option              | Type | Required | Description                              |
| ------------------- | ---- | -------- | ---------------------------------------- |
| `-b`, `--bucket-id` | TEXT | Yes      | The registration's `bucketId`            |
| `--confirm`         | Flag | Yes      | Confirm the deletion of the registration |
| `--json-output`     | Flag | No       | Output raw JSON response                 |

The output says which of the two happened (`action` in `--json-output`):

-   `removed`: the registration was never active, so nothing names it and its record is gone.
-   `disconnected`: the registration was active, so it is kept with `status` `disconnected`. Its databases and assets still resolve and refuse file actions until the same bucket and prefix are registered again (or added to `app.assetBuckets`), which brings it back with its `bucketId`.

Nothing in Amazon S3 changes. An `active` registration answers `409`; the command shows the `bucket disable` command to run first.

:::warning[Confirmation]
The `--confirm` flag is required. When the command runs in an interactive terminal without `--json-output`, an additional confirmation prompt must be answered; in a script, pipe or CI job, or with `--json-output`, `--confirm` alone proceeds.
:::

```bash
vamscli bucket delete -b a1b2c3d4-e5f6-7890-abcd-ef1234567890 --confirm
vamscli bucket delete -b a1b2c3d4-e5f6-7890-abcd-ef1234567890 --confirm --json-output
```

---

## Related Pages

-   [Database Commands](database.md)
-   [Databases API: bucket configurations](../../api/databases.md#bucket-configurations)
-   [External Amazon S3 bucket setup](../../deployment/external-s3-setup.md)
-   [MCP server](../../mcp/mcp-server.md)
