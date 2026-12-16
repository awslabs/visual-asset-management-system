# API Keys

API keys enable application-to-application integration with VAMS. They allow external scripts, CI/CD pipelines, and third-party tools to authenticate with the VAMS API without requiring interactive user login.

---

## Overview

An API key is a credential that impersonates a specific VAMS user. When an API call is made with an API key, the request is authorized as if the impersonated user made it directly. This means the API key inherits all roles and permissions assigned to the associated user.

:::warning[Security consideration]
API keys grant the same level of access as the associated user. Treat API keys with the same care as passwords. Store them securely, rotate them regularly, and set expiration dates whenever possible.
:::

### How API keys work

1. An administrator creates an API key and associates it with an existing VAMS user ID, or a user creates a self-service key tied to their own user.
2. The system generates a unique key value prefixed with `vams_`. This value is displayed **only once** at creation time.
3. The API key is stored as a SHA-256 hash in Amazon DynamoDB. The plaintext key cannot be retrieved after creation.
4. When the key is used in an API request, the system hashes the provided key, looks up the matching record, and resolves the associated user ID to determine permissions.

:::note[User must have roles assigned]
The user ID specified during API key creation must already have at least one VAMS role assigned. You cannot create an API key for a user with no roles.
:::

:::note[An API key cannot create or extend keys]
A request authenticated with an API key cannot create an API key or change a key's expiration date, whatever its user's roles grant; VAMS answers `403`. Create, rotate and extend keys while signed in through your identity provider (Amazon Cognito, or the external OAuth identity provider): in the web app, or from a CLI or MCP session signed in as your user rather than with a key. A key can still list keys, change a description, deactivate, reactivate and delete keys, so a script can revoke its own key; a reactivated key still stops working at its stored expiration date.
:::

### Admin and self-service modes

The API Key Management page operates in two modes, depending on which API routes your roles grant access to:

-   **All Keys (Admin)** -- View and manage API keys across all users. Keys may be created for any user, and an expiration date is optional.
-   **My Keys (self-service)** -- View and manage only your own API keys. Created keys are always tied to your user, an **expiration date is required**, and the expiration may be at most **365 days** from the key's creation. Later edits cannot extend the expiration beyond that window -- create a new key to rotate after it elapses. On the last selectable date the expiration time is limited to the end of that window: the time field shows the latest allowed time (UTC), lowers a later time to it when you pick the date, and blocks a later time you type.

Users with access to both modes see a toggle at the top of the page. **Create API Key**, **Edit** and **Delete** are offered only when your roles allow creating, updating or deleting keys in the mode shown, so a read-only role can list its own keys but not change them.

You reach the page from two places:

-   **API Key Management** in the profile menu (the menu with your user name in the top bar) opens **My Keys**, your own keys.
-   **API Keys (all users)** under **Admin - Auth** in the left sidebar opens **All Keys (Admin)**. It appears only when your roles allow the administrative `GET /auth/api-keys` route.

![The profile menu open in the top bar, listing API Key Management under Your pages above Sign out](/img/API_key_managment_page_profile_menu_20261109_v2.7.png)

The mode a link asks for is a preference: the page opens it only when your roles allow it, and otherwise opens the mode they do allow. The API checks every request either way.

---

## Creating an API key

1. Open the profile menu in the top bar and choose **API Key Management**, or, for keys of any user, choose **Admin - Auth** > **API Keys (all users)** in the left sidebar. The page offers an **All Keys (Admin)** mode for administrators and a **My Keys** self-service mode for managing your own keys; users with access to both see a mode toggle.
2. Choose **Create API Key**.
3. Complete the form fields:

| Field           | Description                                                                                                        | Required |
| --------------- | ------------------------------------------------------------------------------------------------------------------ | -------- |
| Name            | A unique, human-readable name for the API key. Used for identification in the management console.                  | Yes      |
| User ID         | The VAMS user ID this key will impersonate. The user must have roles assigned.                                     | Yes      |
| Description     | A description of the key's purpose. Maximum 256 characters.                                                        | Yes      |
| Expiration Date | An optional date when the key will automatically become invalid. Format: `YYYY/MM/DD`.                             | No       |
| Expiration Time | The time of day (UTC) when the key expires. Defaults to `23:59:59`. Only available when an expiration date is set. | No       |

4. Choose **Create API Key**.
5. **Copy the generated key immediately.** The key value is displayed only once in the confirmation dialog.

![API Key Management page in the All Keys (Admin) view, with API Keys (all users) highlighted under Admin - Auth in the side navigation](/img/API_key_managment_page_20261109_v2.7.png)

:::warning[Save the key now]
The API key value is shown only once after creation. If you close the dialog without copying the key, you must delete the API key and create a new one. There is no way to retrieve the key value after creation.
:::

---

## Using API keys

### With direct API calls

Include the API key as a Bearer token in the `Authorization` header of your HTTP requests:

```bash
curl -X GET "https://your-vams-endpoint/api/databases" \
  -H "Authorization: Bearer vams_your-api-key-here" \
  -H "Content-Type: application/json"
```

### With the VAMS CLI

Use the `--token-override` option with the `auth login` command to authenticate the CLI with an API key. Pass the key on standard input rather than on the command line -- every argument of a running process is readable from the operating system's process table, so a key given as `--token-override "vams_..."` is exposed to any other user on that machine:

```bash
# Authenticate the CLI using an API key (key read from stdin)
echo "$VAMS_API_KEY" | vamscli auth login --user-id "ci-bot@example.com" --token-override-stdin

# With expiration (recommended for CI/CD)
echo "$VAMS_API_KEY" | vamscli auth login --user-id "ci-bot@example.com" --token-override-stdin --expires-at "+3600"

# Then use the CLI normally -- all commands authenticate with the API key
vamscli database list
vamscli assets list --database-id my-database
```

:::warning[Avoid passing the key as an argument]
`--token-override "vams_your-key-here"` accepts the key directly, but leaks it to the process table. Prefer `--token-override-stdin` as shown above, and keep the key in a secret variable rather than in the command itself.
:::

:::tip[CI/CD best practices]
For CI/CD pipelines, create a dedicated VAMS user with a role that has only the minimum permissions required by the pipeline. Set an expiration date on the API key and rotate it regularly. The pipeline's key cannot create its replacement or extend itself, so run the rotation as a user signed in through your identity provider.
:::

---

## Managing API keys

### Listing API keys

Select a column header to sort the keys on the page by that column; select it again to reverse the order. The server pages the list, so a sort orders the keys of the page shown.

The **API Key Management** page displays all API keys in a table with the following columns:

| Column      | Description                                                         |
| ----------- | ------------------------------------------------------------------- |
| Name        | The human-readable name assigned to the key.                        |
| Key ID      | The unique identifier for the API key record.                       |
| Description | The description of the key's purpose.                               |
| User ID     | The VAMS user ID the key impersonates.                              |
| Created By  | The user who created the API key.                                   |
| Created At  | The date and time the key was created.                              |
| Expires At  | The expiration date and time, or **Never** if no expiration is set. |
| Active      | **Active**, **Inactive**, or **Expired** (expiration has passed).   |

Use the text filter at the top of the table to search by name, user ID, or description.

The table requests up to 1000 keys at a time. A deployment holding more than that pages through them with the pagination control below the table, and the header then notes that the text filter and column sorting apply to the page shown rather than to every key. To search or export across all keys, use `vamscli api-key list --auto-paginate --json-output`.

<!-- The API Key Management screenshot is shown above in the Creating an API key section -->

### Updating an API key

You can update the description, expiration date, and active status of an existing API key. The key name, key ID, and associated user ID cannot be changed after creation.

1. Select the API key in the table.
2. Choose **Edit**.
3. Modify the available fields:
    - **Description** -- Update the description (maximum 256 characters). Clear the expiration date to remove the expiration.
    - **Expiration Date** -- Set or update the expiration date. Choose **Clear** to remove the expiration entirely.
    - **Expiration Time (UTC)** -- Adjust the expiration time if a date is set.
    - **Active** -- Toggle the key between active and inactive states.
4. Choose **Update API Key**.

The expiration is sent only when you change it, so you can still change the description of an expired key or deactivate it. When a self-service key's 365-day window from creation has ended, its expiration date cannot change; create a new key to keep access.

:::tip[Deactivate instead of delete]
If you need to temporarily revoke access, toggle the key to **Inactive** instead of deleting it. This preserves the key record and allows you to reactivate it later. Access ends within about 45 seconds, because VAMS briefly caches API key authorization.
:::

### Deleting an API key

Deleting an API key is permanent and cannot be undone. Applications or scripts using the key lose access shortly afterward. VAMS briefly caches API key authorization, so a deleted key can keep working for up to about 45 seconds.

1. Select the API key in the table.
2. Choose **Delete**.
3. In the confirmation dialog, choose **Delete** to confirm.

---

## Security best practices

Follow these recommendations to maintain the security of your VAMS API keys:

| Practice                            | Description                                                                                                                                     |
| ----------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------- |
| Set expiration dates                | Always set an expiration date on API keys, especially for CI/CD pipelines and automation.                                                       |
| Use least-privilege users           | Associate API keys with users that have only the minimum permissions required for the use case.                                                 |
| Rotate keys regularly               | Create new keys and decommission old ones on a regular schedule, signed in through your identity provider (a key cannot create or extend keys). |
| Never commit keys to source control | Store API keys in secrets managers (such as AWS Secrets Manager) or CI/CD secret variables.                                                     |
| Monitor key usage                   | Review the API Key Management page periodically to identify unused or expired keys.                                                             |
| Deactivate compromised keys         | Set a compromised key to **Inactive** right away (takes up to about 45 seconds) and replace it.                                                 |

:::warning[Audit logging]
All API key operations (creation, update, deletion) are recorded in the VAMS audit log. Administrators can review these logs in Amazon CloudWatch to track who created, modified, or deleted API keys.
:::

:::tip[CLI alternative]
API key operations can also be performed via the command line. See [CLI Users and Keys Commands](../cli/commands/users-and-keys.md).
:::

## Related topics

-   [Automating VAMS](automating-vams.md) -- Choosing between the web interface, CLI, AI agents, and the REST API
-   [Permissions](permissions.md) -- How roles and constraints determine what a key can reach
-   [User Management](user-management.md) -- Creating the dedicated user an automation key is issued against
