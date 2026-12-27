# User Management

VAMS provides built-in user management for deployments that use Amazon Cognito as the authentication provider. Administrators can create, update, and delete users directly from the VAMS web interface without accessing the Amazon Cognito console.

:::info[Availability]
The User Management page is available only when Amazon Cognito authentication is enabled. If your deployment uses an external OAuth identity provider (IdP), user management is handled externally through your IdP's administration interface, and this page is not displayed in the navigation.
:::

---

## Overview

The User Management feature allows administrators to perform the following operations:

-   List all users in the Amazon Cognito user pool
-   Create new users with email-based credentials
-   Update user attributes (email, phone number)
-   Reset user passwords
-   Delete users from the user pool

### Relationship to VAMS roles

:::warning[Creating a user does not grant VAMS access]
Creating a user in Amazon Cognito establishes authentication credentials only. The user cannot access VAMS resources until they are also assigned one or more VAMS roles through the **Users in Roles** page. Both steps are required:

1. Create the user (this page)
2. Assign roles to the user (see [Permissions](permissions.md))

:::

---

## Navigating to User Management

1. In the left sidebar, expand the **Admin - Auth** section.
2. Choose **User Management**.

![Cognito User Management page showing user listing](/img/cognito_user_management_20261109_v2.7.png)

:::note[Navigation visibility]
The **User Management** link appears only when Amazon Cognito is the configured authentication provider. If you do not see this link, your deployment likely uses an external identity provider.
:::

---

## Listing users

The User Management page displays all users in the Amazon Cognito user pool. The table includes the following columns:

| Column        | Description                                                                                 |
| ------------- | ------------------------------------------------------------------------------------------- |
| User ID       | The unique username for the user in Amazon Cognito.                                         |
| Email         | The user's email address.                                                                   |
| Phone Number  | The user's phone number in E.164 format (optional).                                         |
| Status        | The current Amazon Cognito user status (for example, `CONFIRMED`, `FORCE_CHANGE_PASSWORD`). |
| MFA Enabled   | Whether multi-factor authentication is enabled for the user.                                |
| Created At    | The date and time the user was created.                                                     |
| Last Modified | The date and time the user was last modified.                                               |

Use the filter fields at the top of the table to search by User ID, Email, or Phone Number.

<!-- The Cognito User Management screenshot is shown above -->

---

## Creating a new user

When you create a new user, Amazon Cognito generates a temporary password and sends it to the user's email address. The user must change their password on first login.

1. On the **User Management** page, choose **Create Cognito User**.
2. Complete the form fields:

| Field        | Description                                                                                                                         | Required |
| ------------ | ----------------------------------------------------------------------------------------------------------------------------------- | -------- |
| User ID      | A unique identifier for the user. Must be 3--256 characters. Supports alphanumeric characters and the special characters `. + - @`. | Yes      |
| Email        | The user's email address. Must be a valid email format. Used for delivering the temporary password.                                 | Yes      |
| Phone Number | The user's phone number in E.164 format (for example, `+12345678900`).                                                              | No       |

3. Choose **Create Cognito User**.

<!-- No separate screenshot available for the Create Cognito User modal -->

:::tip[Email delivery]
After creation, the user receives a welcome email from Amazon Cognito containing their User ID and a temporary password. The user must sign in and set a new password before they can access VAMS. Ensure the user's email address is correct and that your Amazon Cognito configuration allows email delivery.
:::

### User statuses

After creation, the user will be in one of the following Amazon Cognito statuses:

| Status                  | Description                                                                               |
| ----------------------- | ----------------------------------------------------------------------------------------- |
| `FORCE_CHANGE_PASSWORD` | The user has been created but has not yet signed in and changed their temporary password. |
| `CONFIRMED`             | The user has signed in and set a permanent password.                                      |

---

## Updating a user

You can update a user's email address and phone number. The User ID cannot be changed after creation.

1. On the **User Management** page, select the user to update.
2. Choose **Edit**.
3. Modify the **Email** or **Phone Number** fields.
4. Choose **Update Cognito User**.

:::note[Attribute verification]
When you update a user's email or phone number through the VAMS interface, the new values are automatically marked as verified in Amazon Cognito.
:::

---

## Resetting a user password

Password reset in VAMS replaces the user's password in Amazon Cognito with a new temporary password and sends it to the user's email in the registration (invitation) message. The user account, its email and phone number attributes, and its VAMS role assignments are kept.

1. On the **User Management** page, select the user whose password you want to reset.
2. Choose **Reset Password**.
3. Review the user details displayed in the confirmation dialog.
4. Choose **Reset Password** to confirm.

:::warning[Password reset effects]
Resetting a password has the following effects:

-   A new temporary password is generated and sent to the user's email address.
-   The user's current password immediately stops working.
-   The user must sign in with the temporary password and set a new permanent password.
-   The user's VAMS role assignments are preserved (roles are stored separately from the Amazon Cognito user record).

:::

<!-- No separate screenshot available for the Reset Password dialog -->

---

## Deleting a user

Deleting a user removes them from the Amazon Cognito user pool. This action is permanent and cannot be undone.

1. On the **User Management** page, select the user to delete.
2. Choose **Delete**.
3. Confirm the deletion.

:::warning[Role assignments persist]
Deleting a user from Amazon Cognito does not automatically remove their VAMS role assignments. To fully remove a user's access, also remove their entries from the **Users in Roles** page. See [Permissions](permissions.md) for details.

When `app.authProvider.authorizerOptions.defaultUserRoleName` is set, a signed-in user with no role assignments receives that role, so removing a user's role assignments does not end their access: it ends when the identity is deleted or disabled in Amazon Cognito or the external identity provider. See [Authorizer options](../deployment/configuration-reference.md#authorizer-options-appauthproviderauthorizeroptions).
:::

---

## External identity provider deployments

When VAMS is configured to use an external OAuth identity provider instead of Amazon Cognito, user management is performed through your IdP's own administration tools. In this configuration:

-   The **User Management** page is not displayed in the VAMS navigation.
-   Users are created and managed in the external IdP (for example, Okta, Azure AD, or a SAML-based provider).
-   VAMS still requires role assignments for each user. After a user authenticates through the external IdP, an administrator must add the user to appropriate roles on the **Users in Roles** page. When `app.authProvider.authorizerOptions.defaultUserRoleName` is set, a user with no role assignments receives that role instead, so every identity the IdP admits has that role's access until it is disabled or removed in the IdP.

For more information on configuring external authentication, see the [Configuration Guide](../deployment/configuration-reference.md).

---

## Common workflows

### Onboarding a new user

The complete workflow for adding a new user to VAMS involves two steps:

1. **Create the user account** -- Use the User Management page (or your external IdP) to create the user's authentication credentials.
2. **Assign VAMS roles** -- Navigate to **Admin - Auth** > **Users in Roles** and assign one or more roles to the new user. The user's access level is determined by the permissions defined in the assigned roles.

### Offboarding a user

To fully revoke a user's access:

1. **Remove role assignments** -- Navigate to **Admin - Auth** > **Users in Roles** and remove the user from all roles.
2. **Delete or disable the user** -- Delete the user from the User Management page (Cognito deployments) or disable the user in your external IdP.
3. **Revoke API keys** -- If the user had any API keys, navigate to **Admin - Auth** > **API Keys (all users)** and deactivate or delete them. See [API Keys](api-keys.md) for details.

:::note[With a default role, the identity is what ends access]
When `app.authProvider.authorizerOptions.defaultUserRoleName` is set, a signed-in user whose role assignments are all removed receives that default role, so step 1 alone leaves them with its access; their access ends at step 2, when the identity is deleted or disabled. API keys of a user with no role assignments are already refused, but revoke them anyway (step 3). See [Authorizer options](../deployment/configuration-reference.md#authorizer-options-appauthproviderauthorizeroptions).

The bootstrap administrator's assignment to the `admin` role (the user named by `app.adminUserId`) is written only where it is missing, so removing it on the **Users in Roles** page lasts until the next deployment whose seed content changes re-creates it; a redeploy that leaves the seed content unchanged does not restore it.
:::

:::tip[CLI alternative]
User and API key operations can also be performed via the command line. See [CLI Users and Keys Commands](../cli/commands/users-and-keys.md).
:::
