---
sidebar_label: Comments and Subscriptions
title: Comment and Subscription Commands
---

# Comment and Subscription Commands

Manage review comments on an asset, and your own event subscriptions, which notify you when an asset changes.

Two databases may hold assets with the same asset ID, so every comment and asset subscription command names the asset's database with `-d`, `--database-id`.

---

## Comment Commands

Comments belong to one asset and are addressed by database ID, asset ID, and comment ID. The API generates the comment ID when the comment is added; each comment also records the asset version it is about. A comment belongs to the user who created it, and only that user can change or delete it.

---

## comment list

List comments on an asset. By default this returns every comment on the asset across all of its versions; adding `-v`, `--asset-version-id` narrows the listing to one version.

```bash
vamscli comment list [OPTIONS]
```

| Option                     | Type    | Required | Description                               |
| -------------------------- | ------- | -------- | ----------------------------------------- |
| `-d`, `--database-id`      | TEXT    | Yes      | Database of the asset                     |
| `-a`, `--asset-id`         | TEXT    | Yes      | Asset to list comments for                |
| `-v`, `--asset-version-id` | TEXT    | No       | Restrict the listing to one asset version |
| `--page-size`              | INTEGER | No       | Number of items read per page             |
| `--max-items`              | INTEGER | No       | Maximum total items to return             |
| `--starting-token`         | TEXT    | No       | Not used by this listing (see below)      |
| `--show-archived`          | FLAG    | No       | Also find an archived asset               |
| `--json-output`            | FLAG    | No       | Output raw JSON response                  |

```bash
vamscli comment list -d my-database -a my-asset
vamscli comment list -d my-database -a my-asset -v 1
vamscli comment list -d my-database -a my-asset --max-items 50 --json-output
vamscli comment list -d my-database -a my-archived-asset --show-archived
```

:::note[The listing returns no continuation token]
`--page-size` and `--max-items` bound how much is read, but the listing returns no token in its response. There is therefore no value to pass to `--starting-token`: any value is refused with `Invalid request (400): VAMS General Error: Invalid pagination token`. A listing that stops at `--max-items` cannot be resumed from where it ended. Raise `--max-items` to read further.

Soft-deleted comments are not listed.
:::

---

## comment get

Get a single comment by database, asset, and comment ID.

```bash
vamscli comment get [OPTIONS]
```

| Option                | Type | Required | Description              |
| --------------------- | ---- | -------- | ------------------------ |
| `-d`, `--database-id` | TEXT | Yes      | Database of the asset    |
| `-a`, `--asset-id`    | TEXT | Yes      | Asset the comment is on  |
| `-c`, `--comment-id`  | TEXT | Yes      | Comment ID               |
| `--json-output`       | FLAG | No       | Output raw JSON response |

```bash
vamscli comment get -d my-database -a my-asset -c 8d65af7c-5412-404b-a494-fbd2cdb62442
```

---

## comment add

Add a comment about an asset version. The API generates the comment ID and the command reports it (`commentId` in the `--json-output` result), so a script can address the comment afterwards.

```bash
vamscli comment add [OPTIONS]
```

| Option                     | Type | Required | Description                        |
| -------------------------- | ---- | -------- | ---------------------------------- |
| `-d`, `--database-id`      | TEXT | Yes      | Database of the asset              |
| `-a`, `--asset-id`         | TEXT | Yes      | Asset to comment on                |
| `-v`, `--asset-version-id` | TEXT | Yes      | Asset version the comment is about |
| `-b`, `--comment-body`     | TEXT | Yes      | Text of the comment                |
| `--json-output`            | FLAG | No       | Output raw JSON response           |

```bash
vamscli comment add -d my-database -a my-asset -v 1 -b "Geometry looks correct at this revision."
vamscli comment add -d my-database -a my-asset -v 1 -b "Approved." --json-output
```

---

## comment update

Replace the body of an existing comment.

```bash
vamscli comment update [OPTIONS]
```

| Option                 | Type | Required | Description              |
| ---------------------- | ---- | -------- | ------------------------ |
| `-d`, `--database-id`  | TEXT | Yes      | Database of the asset    |
| `-a`, `--asset-id`     | TEXT | Yes      | Asset the comment is on  |
| `-c`, `--comment-id`   | TEXT | Yes      | Comment ID               |
| `-b`, `--comment-body` | TEXT | Yes      | Replacement comment text |
| `--json-output`        | FLAG | No       | Output raw JSON response |

```bash
vamscli comment update -d my-database -a my-asset -c 8d65af7c-5412-404b-a494-fbd2cdb62442 -b "Approved with notes."
```

:::note[Only the creator can update a comment]
The API compares the comment's recorded owner against the calling user and answers `403` when they differ. Administrative permission on the asset does not extend to editing another user's comment.
:::

---

## comment delete

Delete a comment.

```bash
vamscli comment delete [OPTIONS]
```

| Option                | Type | Required | Description              |
| --------------------- | ---- | -------- | ------------------------ |
| `-d`, `--database-id` | TEXT | Yes      | Database of the asset    |
| `-a`, `--asset-id`    | TEXT | Yes      | Asset the comment is on  |
| `-c`, `--comment-id`  | TEXT | Yes      | Comment ID               |
| `--confirm`           | FLAG | Yes      | Confirm the deletion     |
| `--json-output`       | FLAG | No       | Output raw JSON response |

```bash
vamscli comment delete -d my-database -a my-asset -c 8d65af7c-5412-404b-a494-fbd2cdb62442 --confirm
```

:::note[Creator-only, and a soft delete]
As with `comment update`, only the user who created the comment can delete it. The delete is a soft delete: the comment is marked deleted and drops out of the listing, and its record is retained.
:::

---

:::note[`--confirm` is required, not a prompt override]
The flag is the whole confirmation: there is no interactive prompt to skip. Without `--confirm` the command refuses and exits non-zero, reporting `Confirmation required`, and nothing is deleted. Supply the flag on every invocation, including interactive ones. This keeps a destructive command a single non-interactive call, which is what `file delete`, `metadata-schema delete`, `tag delete`, and `tag-type delete` also do.
:::

## Subscription Commands

A subscription notifies its subscribers when an event occurs on an entity. Each subscription is identified by the entity's database and ID together with the event name and entity name, which default to `Asset Version Change` and `Asset`.

Every subscription command acts only for you, the signed-in user. `subscription create` and `subscription unsubscribe` take only your own user ID, `subscription list` and `subscription check` show only you, and the API refuses `subscription update` and `subscription delete` for every caller. No role or permission lets a caller subscribe, list, check, or remove another user. Each command needs its route in your role; `create`, `unsubscribe`, and `check` also need read access to the asset, and `list` shows only assets you can read. In the examples, replace `your-username@example.com` with your own user ID.

:::note[What a `403` means]
A subscription command answers `403` when it names another user's ID, when it is `update` or `delete`, or when your role lacks the command's route or read access to the asset. The CLI reports the API's reason after `Permission Denied: Access forbidden.`:

| Cause                                          | Reported as                                                                                                                            |
| ---------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------- |
| Another user's ID on `create` or `unsubscribe` | `Permission Denied: Access forbidden. You can only subscribe or unsubscribe your own user ID.`                                         |
| Another user's ID on `check`                   | `Permission Denied: Access forbidden. You can only check your own subscription.`                                                       |
| `update` or `delete`                           | `Permission Denied: Access forbidden. Subscriber lists cannot be edited or deleted. Each user subscribes and unsubscribes themselves.` |
| No route, or no read access to the asset       | `Permission Denied: Access forbidden. Not Authorized`                                                                                  |

Signing in again does not change these answers.
:::

---

## subscription list

List your subscriptions: the ones that list you, on assets you can read. Each item carries the asset's `databaseId`, and its `subscribers` holds only your own user ID.

```bash
vamscli subscription list [OPTIONS]
```

| Option             | Type    | Required | Description                   |
| ------------------ | ------- | -------- | ----------------------------- |
| `--page-size`      | INTEGER | No       | Number of items read per page |
| `--max-items`      | INTEGER | No       | Maximum total items to return |
| `--starting-token` | TEXT    | No       | Token to resume from          |
| `--json-output`    | FLAG    | No       | Output raw JSON response      |

```bash
vamscli subscription list
vamscli subscription list --max-items 100 --json-output
```

---

## subscription create

Subscribe yourself to one entity. Pass your own user ID with `-s`, `--subscriber`, once.

```bash
vamscli subscription create [OPTIONS]
```

| Option                | Type | Required | Description                                             |
| --------------------- | ---- | -------- | ------------------------------------------------------- |
| `-d`, `--database-id` | TEXT | Yes      | Database of the entity's asset                          |
| `-i`, `--entity-id`   | TEXT | Yes      | ID of the entity to subscribe to                        |
| `-s`, `--subscriber`  | TEXT | Yes      | Your own user ID; the API accepts exactly one           |
| `--event-name`        | TEXT | No       | Event to subscribe to (default: `Asset Version Change`) |
| `--entity-name`       | TEXT | No       | Entity type the ID refers to (default: `Asset`)         |
| `--json-output`       | FLAG | No       | Output raw JSON response                                |

```bash
vamscli subscription create -d my-database -i my-asset -s your-username@example.com
```

Another user's ID is refused with `403`, and more than one `-s` with `400` (`Exactly one subscriber is accepted: your own user ID.`). If you are already subscribed, the call is rejected rather than ignored.

Notifications go to the email address on your user profile, or to your user ID when it is an email address; without either, the call is rejected. Signing in to the web application, or with `vamscli auth login`, records the email address your sign-in carries on the profile (see [User profile at sign-in](setup-and-auth.md#auth-login)). Amazon SNS sends a confirmation request to each new address, and notifications start once the address is confirmed. When your sign-in carries no email claim, as with an API key, set the profile email with `POST /auth/loginProfile/{userId}` (see [Authentication API](../../api/authentication.md)).

---

## subscription update

Refused for every caller. The API answers `403` (`Subscriber lists cannot be edited or deleted. Each user subscribes and unsubscribes themselves.`) and no subscription changes. To subscribe yourself, use [`subscription create`](#subscription-create); to unsubscribe yourself, use [`subscription unsubscribe`](#subscription-unsubscribe).

```bash
vamscli subscription update [OPTIONS]
```

| Option                | Type | Required | Description                                                      |
| --------------------- | ---- | -------- | ---------------------------------------------------------------- |
| `-d`, `--database-id` | TEXT | Yes      | Database of the entity's asset                                   |
| `-i`, `--entity-id`   | TEXT | Yes      | ID of the subscribed entity                                      |
| `-s`, `--subscriber`  | TEXT | Yes      | User ID; repeat the option for several                           |
| `--event-name`        | TEXT | No       | Event name of the subscription (default: `Asset Version Change`) |
| `--entity-name`       | TEXT | No       | Entity type the ID refers to (default: `Asset`)                  |
| `--json-output`       | FLAG | No       | Output raw JSON response                                         |

---

## subscription delete

Refused for every caller. The API answers `403` with the same message as [`subscription update`](#subscription-update), and no subscriber or notification topic is removed. To unsubscribe yourself, use [`subscription unsubscribe`](#subscription-unsubscribe).

```bash
vamscli subscription delete [OPTIONS]
```

| Option                | Type | Required | Description                                                      |
| --------------------- | ---- | -------- | ---------------------------------------------------------------- |
| `-d`, `--database-id` | TEXT | Yes      | Database of the entity's asset                                   |
| `-i`, `--entity-id`   | TEXT | Yes      | ID of the subscribed entity                                      |
| `-s`, `--subscriber`  | TEXT | Yes      | User ID; repeat the option for several                           |
| `--event-name`        | TEXT | No       | Event name of the subscription (default: `Asset Version Change`) |
| `--entity-name`       | TEXT | No       | Entity type the ID refers to (default: `Asset`)                  |
| `--confirm`           | FLAG | Yes      | Confirm the deletion                                             |
| `--json-output`       | FLAG | No       | Output raw JSON response                                         |

---

## subscription unsubscribe

Unsubscribe yourself from one entity. Only your own entry is removed; the subscription and its other entries stay in place.

```bash
vamscli subscription unsubscribe [OPTIONS]
```

| Option                | Type | Required | Description                                                      |
| --------------------- | ---- | -------- | ---------------------------------------------------------------- |
| `-d`, `--database-id` | TEXT | Yes      | Database of the entity's asset                                   |
| `-i`, `--entity-id`   | TEXT | Yes      | ID of the subscribed entity                                      |
| `-s`, `--subscriber`  | TEXT | Yes      | Your own user ID                                                 |
| `--event-name`        | TEXT | No       | Event name of the subscription (default: `Asset Version Change`) |
| `--entity-name`       | TEXT | No       | Entity type the ID refers to (default: `Asset`)                  |
| `--confirm`           | FLAG | Yes      | Confirm the unsubscribe                                          |
| `--json-output`       | FLAG | No       | Output raw JSON response                                         |

```bash
vamscli subscription unsubscribe -d my-database -i my-asset -s your-username@example.com --confirm
```

This command takes a single `-s`, `--subscriber`; the option cannot be repeated. Another user's ID is refused with `403`.

Unsubscribing removes the notification subscriptions for your current profile email and for your user ID, unless another entry on the subscription still resolves to the same address. An address you subscribed under an earlier profile email keeps receiving notifications until you use the unsubscribe link in an email sent to it.

The unsubscribe link in a notification email stops mail to that address but leaves your entry listed, so `subscription list` and `subscription check` still show you as subscribed until you run `subscription unsubscribe`.

---

## subscription check

Report whether you are subscribed to an asset.

```bash
vamscli subscription check [OPTIONS]
```

| Option                | Type | Required | Description              |
| --------------------- | ---- | -------- | ------------------------ |
| `-d`, `--database-id` | TEXT | Yes      | Database of the asset    |
| `-a`, `--asset-id`    | TEXT | Yes      | Asset to check           |
| `-u`, `--user-id`     | TEXT | Yes      | Your own user ID         |
| `--json-output`       | FLAG | No       | Output raw JSON response |

```bash
vamscli subscription check -d my-database -a my-asset -u your-username@example.com
vamscli subscription check -d my-database -a my-asset -u your-username@example.com --json-output
```

Another user's ID is refused with `403`.

:::note[Both answers are a success]
The API answers `200` whether or not the subscription exists, and reports the result in the response message: `success` when you are subscribed, and `Subscription doesn't exists.` when you are not. A script must read the message, because the status code and the exit code are the same either way.
:::

---

## Workflow Examples

### Review a version and record the outcome

```bash
vamscli comment add -d engineering -a turbine-housing -v 4 -b "Wall thickness verified against spec." --json-output
vamscli comment list -d engineering -a turbine-housing -v 4 --json-output
```

### Follow an asset's new versions

```bash
vamscli subscription create -d engineering -i turbine-housing -s your-username@example.com
vamscli subscription check -d engineering -a turbine-housing -u your-username@example.com --json-output
```

### List the assets you follow

```bash
vamscli subscription list --json-output
```

### Stop following an asset

```bash
vamscli subscription unsubscribe -d engineering -i turbine-housing -s your-username@example.com --confirm
```

---

## Related Pages

-   [Asset Commands](assets.md)
-   [Metadata and Schema Commands](metadata.md)
-   [Command Reference](../command-reference.md)
