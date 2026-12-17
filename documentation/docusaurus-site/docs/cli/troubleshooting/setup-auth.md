---
sidebar_label: Setup and Authentication
title: Setup and Authentication Troubleshooting
---

# Setup and Authentication Troubleshooting

This page covers issues encountered while configuring VamsCLI, signing in, managing profiles, and connecting to the VAMS API.

---

## Setup Issues

### Invalid Base URL

**Symptoms:**

-   `vamscli setup` fails with `Invalid base URL. Please provide an https URL (plain http is accepted only for localhost or a loopback address).`
-   `vamscli setup` fails with `Invalid API Gateway URL extracted from amplify config: http://...`
-   `vamscli setup` fails with `The deployment redirected the configuration read to plain http (...)`

**Cause:**

The URL passed to `vamscli setup` is missing a scheme or host, uses a scheme other than `https`, or uses plain `http` for a host other than `localhost` or a loopback address. The same rule applies to the API URL the deployment publishes in its Amplify configuration, because every later command sends your sign-in token to that URL, and to a redirect the configuration read follows.

**Resolution:**

Pass a complete HTTPS URL for any VAMS entry point — a CloudFront distribution, Application Load Balancer, custom domain, or Amazon API Gateway endpoint. VamsCLI fetches the Amplify configuration from this URL and extracts the API Gateway URL automatically.

```bash
vamscli setup https://d1234567890.cloudfront.net
vamscli setup https://vams.example.com
vamscli setup https://abc123.execute-api.us-west-2.amazonaws.com
```

When targeting the Amazon API Gateway `execute-api` endpoint directly, pass the bare endpoint URL — VamsCLI appends the REST API stage path (`/api`) for you. A `403 Missing Authentication Token` on the first setup call usually means the endpoint URL is otherwise incorrect (wrong API id or Region) rather than a missing stage. Through a CloudFront/ALB/custom-domain front, use the front's URL unchanged.

A profile already set up with an `http` URL keeps working. To move it to `https`, run `vamscli setup https://<url> --force` (with `--profile <name>` before `setup` for another profile), then sign in again with `vamscli auth login`: `--force` replaces the profile, its sign-in included.

### Failed to Fetch Amplify Configuration

**Symptoms:**

-   Setup fails while fetching the Amplify configuration, or reports `No 'api' field found in amplify configuration response`.

**Cause:**

The base URL does not resolve to a running VAMS deployment, or the `/api/amplify-config` endpoint is unreachable from your network.

**Resolution:**

1. Confirm the base URL is correct and points to a deployed VAMS environment.
2. Verify the deployment is running and the `/api/amplify-config` endpoint is reachable.
3. Check your network connection and any firewall or proxy that may block the request.

### Configuration Already Exists

**Symptoms:**

-   Setup reports `Configuration already exists for profile '<name>'. Use --force to overwrite.`

**Resolution:**

Re-run setup with `--force` (or `-f`) to overwrite the existing configuration for the profile.

```bash
vamscli setup https://vams.example.com --force
```

### Version Mismatch

**Symptoms:**

-   Setup or login warns that the VamsCLI version and the VAMS API version differ.

**Cause:**

The installed VamsCLI version does not match the deployed VAMS API version, which can cause compatibility problems.

**Resolution:**

1. Update VamsCLI or the VAMS deployment so the versions align. See the [installation guide](../installation.md) for upgrade steps.
2. To proceed despite the warning in interactive mode, confirm the prompt.
3. To suppress the confirmation prompt in scripts, pass `--skip-version-check` to `vamscli setup` or `vamscli auth login`. `vamscli auth login` also goes on without the prompt when it reads a credential from stdin (`--password-stdin`, `--new-password-stdin` or `--token-override-stdin`) or runs with `--json-output`.

:::tip
The minimum supported VAMS API version is `2.7`. A data command run against an older deployment stops with `Version Mismatch: VAMS API version X detected. VamsCLI ... requires VAMS version 2.7 or higher`, because v2.7 moved the comment and subscription routes with no alias. The CLI reads the API version that `vamscli setup` and `vamscli auth login` stored in the profile, so the check sends no request. Install the VamsCLI release that matches the deployed VAMS version, or update the deployment; if the deployment was updated after the profile was set up, run `vamscli --profile <name> auth login` to refresh the stored version. `vamscli setup` and `vamscli auth login` still run against an older deployment (with the version-mismatch warning) so you can inspect and fix the profile. A profile set up by an older VamsCLI has no stored version and is not blocked until the next `setup` or `auth login`. Version 2.6 and older VamsCLI releases cannot reach the v2.7 comment and subscription routes; the API Gateway answers them `403`, which an older VamsCLI reports as an authentication error.
:::

---

## Authentication Issues

VamsCLI supports two authentication paths: Amazon Cognito (username and password, including MFA and forced password changes) and override tokens for identities that have no password in the user pool — a deployment with an external identity provider, or an Amazon Cognito user pool federated to SAML or OIDC.

### Cognito Authentication Failed

**Symptoms:**

-   `vamscli auth login` reports a Cognito authentication error such as invalid credentials or an unconfirmed account.

**Cause:**

The username or password is incorrect, or the Amazon Cognito account has not been confirmed or activated.

**Resolution:**

1. Verify the username (typically an email address) and password.
2. Confirm the account is active and confirmed in the VAMS web interface.
3. If the password is forgotten, reset it with `vamscli auth forgot-password` (see below).

### Cognito Not Configured

**Symptoms:**

-   Login fails with a message stating that Cognito authentication is not configured and that the deployment uses external authentication.

**Cause:**

The deployment uses an external identity provider rather than Amazon Cognito, so username and password login is unavailable. A federated Amazon Cognito user pool (SAML or OIDC) produces the same result for a **federated** user: the identity lives in the external provider and has no password in the pool. The pool's **native** users, such as the initial administrator, can still sign in with `--username`.

**Resolution:**

Use an override token instead. Obtain a valid token from your identity provider and pipe it to `--token-override-stdin` with `--user-id`, or store it with `vamscli auth set-override --token-stdin`.

```bash
echo "$VAMS_TOKEN" | vamscli auth login --user-id user@example.com --token-override-stdin
```

### MFA Code Rejected

**Symptoms:**

-   Login fails after entering a multi-factor authentication (MFA) code.

**Cause:**

The MFA code is incorrect or has expired, or the device clock used for time-based one-time passwords (TOTP) is out of sync.

**Resolution:**

1. Enter the current 6-digit code from your authenticator app or the code sent by SMS.
2. For TOTP, ensure your device clock is synchronized so generated codes are valid.

### Forced Password Change on First Login

**Symptoms:**

-   A new account's first login reports that a password change is required.

**Cause:**

Amazon Cognito issues a `NEW_PASSWORD_REQUIRED` challenge for new accounts.

**Resolution:**

Provide the new password with `--new-password-stdin`, which reads it from standard input after the current password (`--new-password <password>` also works but puts the password in the OS process table). In interactive mode you are prompted for it if omitted; with `--json-output`, one of the two is required.

```bash
printf '%s\n%s\n' "$TEMP_PASSWORD" "$NEW_PASSWORD" | vamscli auth login -u user@example.com --password-stdin --new-password-stdin
```

:::note
You can also complete a forced change with `vamscli auth change-password`, which signs in with the current password and sets the new one in a single step.
:::

### Changing or Resetting a Cognito Password

**Symptoms:**

-   You need to rotate a password you already know, or recover an account whose password is lost.

**Resolution:**

-   If you know your current password, use `vamscli auth change-password`. In interactive mode you are prompted for any password not supplied; with `--json-output`, both `--old-password` and `--new-password` are required.

    ```bash
    vamscli auth change-password -u user@example.com
    ```

-   If you have forgotten your current password, use the two-step self-service `vamscli auth forgot-password`. Run it with only `--username` to email a verification code, then run it again with `--code` and `--new-password-stdin` to confirm.

    ```bash
    # Step 1: request a code
    vamscli auth forgot-password -u user@example.com

    # Step 2: confirm with the emailed code; the new password is read from stdin
    printf '%s\n' "$NEW_PASSWORD" | vamscli auth forgot-password -u user@example.com --code 123456 --new-password-stdin
    ```

:::note
Password changes and resets are available only for deployments that use Amazon Cognito. They are not supported when the deployment uses external authentication.
:::

### Token Refresh Failed

**Symptoms:**

-   `vamscli auth refresh` reports that the refresh token is missing or expired.

**Cause:**

The stored refresh token has expired, or no refresh token is present. Override tokens do not support refresh.

**Resolution:**

1. Re-authenticate with `vamscli auth login -u <username>`.
2. To avoid repeated logins in automation, sign in with `--save-credentials` so VamsCLI can re-authenticate automatically.

### Override Token Expired or Rejected

**Symptoms:**

-   API calls fail with an override token error indicating the token has expired, or login with `--token-override` is rejected.

**Cause:**

Override tokens are used directly and are never refreshed. VamsCLI performs a pre-flight expiry check and fails immediately once a token is expired or rejected by the API.

**Resolution:**

1. Set a fresh token: `echo "$VAMS_TOKEN" | vamscli auth set-override -u user@example.com --token-stdin`.
2. Or sign in with it, which also validates it: `echo "$VAMS_TOKEN" | vamscli auth login --user-id user@example.com --token-override-stdin`.
3. To return to Amazon Cognito authentication, clear the override: `vamscli auth clear-override`.

:::tip
Override tokens accept an optional `--expires-at` value as a Unix timestamp, an ISO 8601 timestamp, or a relative `+seconds` value (for example, `+3600`). Setting it lets VamsCLI warn you before the token lapses.
:::

### --user-id Is Required with a Token Override

**Symptoms:**

-   `vamscli auth login -u <user-id> --token-override-stdin` fails with `--user-id is required when using --token-override-stdin`.

**Cause:**

On `auth login`, `-u` is `--username`, the Amazon Cognito sign-in name, and a token override does not use it. The override user goes in `--user-id`. This differs from `vamscli auth set-override`, where `-u` is the user ID. The check runs before stdin is read, so the piped token is left unread.

**Resolution:**

```bash
echo "$VAMS_TOKEN" | vamscli auth login --user-id user@example.com --token-override-stdin
```

When both `-u` and `--user-id` are given with a token override, the token is saved for `--user-id` and VamsCLI warns that `-u` is ignored.

### Not Authenticated

**Symptoms:**

-   A command fails with a message stating you are not authenticated.

**Resolution:**

1. Sign in with `vamscli auth login -u <username>`.
2. Check the current state with `vamscli auth status`, which reports the token type, expiration, and enabled feature switches.

---

## Profile Issues

VamsCLI supports multiple named profiles so you can target several VAMS environments. The active profile is used unless you pass the global `--profile` option before the command.

### Invalid Profile Name

**Symptoms:**

-   A profile command fails with `Invalid profile name ...`.

**Cause:**

Profile names must be 3 to 50 characters using only letters, numbers, hyphens, and underscores. The names `help`, `version`, and `list` are reserved.

**Resolution:**

Choose a name that satisfies these rules.

```bash
vamscli --profile production setup https://prod-vams.example.com
```

### Profile Does Not Exist

**Symptoms:**

-   Switching to or using a profile fails with `Profile '<name>' does not exist or is not configured.`

**Resolution:**

1. List configured profiles: `vamscli profile list`.
2. Create the profile by running setup for it: `vamscli --profile <name> setup <base-url>`.
3. Switch to an existing profile: `vamscli profile switch <name>`.

### Cannot Delete the Default Profile

**Symptoms:**

-   `vamscli profile delete default` fails with `Cannot delete the default profile`.

**Cause:**

The `default` profile is the fallback profile and cannot be removed.

**Resolution:**

Create and switch to another profile if you need a different default target, but leave the `default` profile in place.

---

## Configuration Management

### Configuration File Locations

Each profile stores `config.json`, `auth_profile.json`, and an optional `credentials.json` in a platform-specific directory:

| Platform | Location                                 |
| -------- | ---------------------------------------- |
| Windows  | `%APPDATA%\vamscli\`                     |
| macOS    | `~/Library/Application Support/vamscli/` |
| Linux    | `~/.config/vamscli/`                     |

### Corrupted or Missing Configuration

**Symptoms:**

-   A command reports `Setup Required` or fails to load configuration.

**Resolution:**

1. Re-run setup with `--force` to rewrite the configuration: `vamscli setup <base-url> --force`.
2. For a specific profile, put `--profile` before the command: `vamscli --profile <name> setup <base-url> --force`.

### Resetting VamsCLI Configuration

To start over completely, remove the configuration directory and run setup again.

```bash
# macOS / Linux
rm -rf ~/.config/vamscli

# Then reconfigure and sign in
vamscli setup https://vams.example.com
vamscli auth login -u user@example.com
```

On Windows, delete the `%APPDATA%\vamscli` directory, then run `vamscli setup` again.

:::warning
Removing the configuration directory deletes all profiles, saved tokens, and stored credentials. Note your base URLs before resetting.
:::

---

## API Connectivity Issues

### API Unavailable or Not Responding

**Symptoms:**

-   Commands report that the VAMS API is unavailable or not responding.

**Cause:**

The deployment is unreachable, the base URL is incorrect, or a network device is blocking the connection.

**Resolution:**

1. Confirm the configured API Gateway URL: `vamscli profile info <name>` (or `vamscli profile current`).
2. Verify the deployment is running and reachable from your network.
3. Retry after a short delay; transient throttling and timeouts are retried automatically with exponential backoff.

### Version Check Refused

**Symptoms:**

-   `vamscli auth login` fails with `Permission Denied: Access forbidden. The VAMS API is reachable, but its authorizer refused the version check (HTTP 403).`

**Cause:**

The API answered, so the deployment is running and the base URL is correct. Its authorizer denied a request that carries no sign-in. A deployment that sets `app.authProvider.authorizerOptions.allowedIpRanges` answers this way to a caller whose address is outside those ranges.

**Resolution:**

1. Ask the VAMS administrator whether the deployment restricts API access by source IP address, and whether your address is in the allowed ranges.
2. Run the command from a network inside the allowed ranges, for example through the corporate VPN.

### TLS Certificate Errors

**Symptoms:**

-   API calls fail with a TLS or certificate verification error.

**Cause:**

The system trust store is missing required certificates, or a corporate proxy intercepts TLS traffic.

**Resolution:**

1. Ensure the operating system certificate store is up to date.
2. If you are behind a TLS-inspecting proxy, work with your network administrator to trust the required certificate authority.

:::note
For corporate proxy configuration during installation and at runtime, see [Network and Configuration Troubleshooting](./network-config.md).
:::

---

## Diagnosing Problems

### Verbose Output

For detailed diagnostics, run any command with the global `--verbose` flag. Verbose output includes full error detail, API request and response information, and timing.

```bash
vamscli --verbose auth login -u user@example.com
vamscli --verbose setup https://vams.example.com
```

### Checking Status

Use these commands to inspect the current state before troubleshooting further:

```bash
# Installed VamsCLI version
vamscli --version

# Authentication status, token expiration, and enabled feature switches
vamscli auth status

# Active profile and its configuration
vamscli profile current
```

---

## Related Pages

-   [Setup and Authentication Commands](../commands/setup-and-auth.md) — full reference for `setup`, `auth`, and `profile` commands
-   [General CLI Troubleshooting](./general.md) — installation, encoding, and general command issues
-   [Network and Configuration Troubleshooting](./network-config.md) — proxy, network, and configuration-file issues
