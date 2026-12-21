> ⚠️ **Deprecated — this documentation has moved.** The VamsCLI documentation is now maintained in the official VAMS documentation site. This file is retained temporarily for migration validation and will be removed. See the live docs: **https://awslabs.github.io/visual-asset-management-system/cli/commands/setup-and-auth**

# VamsCLI Authentication Guide

This guide provides detailed information about VamsCLI's authentication system, including AWS Cognito integration and override token support.

## Authentication Overview

VamsCLI supports two authentication methods with full multi-profile support:

1. **AWS Cognito Authentication** - Primary authentication method using AWS Cognito User Pools
2. **Override Token Authentication** - Use a pre-generated token directly instead of signing in with the CLI; used mostly for external identity provider authentication, though any valid pre-generated token works (including an AWS Cognito token obtained outside VAMS)

**Profile Support**: Each profile maintains completely separate authentication state, allowing you to authenticate to different VAMS environments or as different users on the same machine.

## AWS Cognito Authentication

### How It Works

VamsCLI uses AWS Cognito User Pools for secure authentication with the following flow:

1. **Initial Authentication**: User provides username and password
2. **SRP Authentication**: Secure Remote Password protocol for secure login
3. **Challenge Handling**: Automatic handling of MFA and password challenges
4. **Token Management**: Secure storage and automatic refresh of tokens
5. **Profile Integration**: Calls `GET /auth/loginProfile/{userId}` to validate the sign-in; when the stored profile has no email, sends the web application's `POST` (no body, with the ID token) so the API records the email the token carries

### Supported Features

-   **Multi-Factor Authentication (MFA)**: Automatic handling of SMS and TOTP challenges
-   **Password Challenges**: New password requirements and password resets
-   **Token Refresh**: Automatic token refresh using refresh tokens
-   **Secure Storage**: Tokens stored securely in OS-appropriate locations
-   **Session Management**: Maintains authentication state across CLI sessions

### Authentication Commands

#### Login

```bash
vamscli auth login -u john.doe@example.com
printf '%s\n' "$VAMS_PASSWORD" | vamscli auth login -u john.doe@example.com --password-stdin
vamscli auth login -u john.doe@example.com --save-credentials
```

**Options:**

-   `-u, --username`: Username (email address) - required
-   `--password-stdin`: Read the password from standard input (recommended for scripts)
-   `-p, --password`: Password on the command line. Not recommended: every argument of a running process is readable from the OS process table. Omit both to be prompted
-   `--save-credentials`: Save username/password for automatic re-authentication

**Authentication Flow:**

1. Validates username format
2. Prompts for password if not provided
3. Initiates SRP authentication with Cognito
4. Handles any authentication challenges (MFA, new password, etc.)
5. Stores authentication tokens securely
6. Calls login profile API to refresh user profile
7. Optionally saves credentials for future use

#### Change Password

```bash
vamscli auth change-password -u john.doe@example.com
printf '%s\n%s\n' "$OLD_PASSWORD" "$NEW_PASSWORD" | vamscli auth change-password -u john.doe@example.com --old-password-stdin --new-password-stdin
```

**Options:**

-   `-u, --username`: Username (email address) - required
-   `--old-password-stdin`: Read the current password from standard input (prompts securely if neither form is given)
-   `--new-password-stdin`: Read the new password from standard input (prompts securely if neither form is given). With both stdin flags, standard input carries two lines: the current password, then the new one
-   `--old-password`, `--new-password`: The same passwords on the command line. Not recommended: every argument of a running process is readable from the OS process table
-   `--json-output`: Output raw JSON response

**Behavior:**

-   **Use when you know your current password.** If you have forgotten it, use [Forgot Password](#forgot-password) instead.
-   Signs in with the current password and sets the new one in Cognito.
-   Available only for Cognito authentication; deployments using external authentication return a configuration error.
-   In interactive mode, prompts for any password not provided (the new password is confirmed). With `--json-output`, both passwords are required, from standard input or the command line.
-   Also satisfies a forced password change when the account requires one.

#### Forgot Password

```bash
vamscli auth forgot-password -u john.doe@example.com
printf '%s\n' "$NEW_PASSWORD" | vamscli auth forgot-password -u john.doe@example.com --code 123456 --new-password-stdin
```

**Options:**

-   `-u, --username`: Username (email address) - required
-   `--code`: Verification code emailed by Cognito (confirm step)
-   `--new-password-stdin`: Read the new password from standard input (confirm step; `--new-password <password>` is accepted but exposes the password in the process table)
-   `--json-output`: Output raw JSON response

**Behavior:**

-   **Use when you have forgotten your current password.** If you know it and simply want to change it, use [Change Password](#change-password) instead.
-   Self-service reset that does not require the current password; available only for Cognito authentication.
-   Run with `--username` only to email a verification code, then run again with `--code` and `--new-password-stdin` to set the new password.
-   In interactive mode, prompts for the code and new password after the code is requested, completing both steps in one invocation. With `--json-output`, provide `--code` and a new password together to confirm, or neither to only request a code.
-   A successful reset does not sign you in; authenticate afterward with `vamscli auth login`.

#### Status Check

```bash
vamscli auth status
```

**Shows:**

-   Authentication type (Cognito or Override)
-   User ID
-   Token validity and expiration
-   Saved credentials status
-   Refresh token availability

#### Token Refresh

```bash
vamscli auth refresh
```

**Requirements:**

-   Valid refresh token must be stored
-   Only works with Cognito authentication
-   Automatically called when tokens expire during API calls

#### Logout

```bash
vamscli auth logout
```

**Actions:**

-   Removes stored authentication tokens
-   Deletes saved credentials
-   Clears all session data

### MFA Support

VamsCLI automatically handles MFA challenges:

#### SMS MFA

When SMS MFA is required, VamsCLI will:

1. Display the phone number where the code was sent
2. Prompt for the MFA code
3. Submit the code to complete authentication

#### TOTP MFA

For Time-based One-Time Password (TOTP) MFA:

1. VamsCLI prompts for the TOTP code from your authenticator app
2. Submits the code to complete authentication

### Password Challenges

VamsCLI handles various password challenges:

#### New Password Required

Cognito can require a password change before the first successful sign-in (for example, for a newly created account or after an administrator resets the password). VamsCLI handles this during `vamscli auth login`:

1. Provide the new password with `--new-password-stdin`, or let VamsCLI prompt for it in interactive mode (`--new-password <password>` is accepted but exposes the password in the process table)
2. The new password is set in Cognito while satisfying the sign-in challenge
3. Authentication continues and tokens are stored

With `--json-output`, prompts are not possible: supply `--new-password-stdin`. If a change is required and no new password is provided, the command returns a JSON error. With both `--password-stdin` and `--new-password-stdin`, standard input carries two lines: the current password, then the new one.

```bash
printf '%s\n%s\n' "$TEMP_PASSWORD" "$NEW_PASSWORD" | vamscli auth login -u john.doe@example.com --password-stdin --new-password-stdin
```

#### Changing a Password

Use `vamscli auth change-password` to change a Cognito user's password by signing in with the current password and setting a new one (see [Change Password](#change-password)). This command also satisfies a forced password change.

#### Forgot Password

When the current password is unknown, use `vamscli auth forgot-password` for a self-service reset using a verification code emailed by Cognito (see [Forgot Password](#forgot-password)).

1. Run with `--username` only to email a verification code
2. Run again with `--code` and `--new-password-stdin` to set the new password

In interactive mode, VamsCLI prompts for the code and new password after the code is requested. With `--json-output`, provide `--code` and a new password together to confirm, or neither to only request a code.

## Override Token Authentication

### Overview

Override tokens allow integration with external authentication systems that are not natively supported by VamsCLI. This is useful for:

-   Custom authentication providers
-   External identity systems
-   Temporary access tokens
-   Service-to-service authentication

### Setting Override Tokens

#### Persistent Override Token

```bash
echo "$VAMS_TOKEN" | vamscli auth set-override -u user@example.com --token-stdin
echo "$VAMS_TOKEN" | vamscli auth set-override -u user@example.com --token-stdin --expires-at "2024-12-31T23:59:59Z"
```

**Options:**

-   `-u, --user-id`: User ID associated with the token (required)
-   `--token-stdin`: Read the override token from standard input (recommended; `--token <token>` is accepted but exposes the token in the process table). One of the two is required
-   `--expires-at`: Token expiration time (optional)

#### Override Token via `auth login`

`auth login` accepts the same token so a single command both stores and validates it:

```bash
echo "$VAMS_TOKEN" | vamscli auth login --user-id user@example.com --token-override-stdin
echo "$VAMS_TOKEN" | vamscli auth login --user-id user@example.com --token-override-stdin --expires-at "+3600"
```

**Options:**

-   `--user-id`: User ID associated with the token (required with a token override)
-   `--token-override-stdin`: Read the override token from standard input (preferred; `--token-override <token>` is accepted but exposes the token in the process table)
-   `--expires-at`: Token expiration time (optional)

With an external OAuth identity provider (`app.authProvider.useExternalOAuthIdp`), the API identifies the caller from the token, so `--user-id` must be the user ID the API resolves from it: the claim named by `lambdaAuthorizorJWTUserIdClaim`, or, when that is not set, the first of `cognito:username`, `username` and `sub`.

There is no global `--token-override` option: the root `vamscli` group accepts only `--version`, `--verbose` and `--profile`, and each goes before the command.

### Override Token Features

-   **Direct Usage**: Tokens are used directly in API requests without modification
-   **Expiration Tracking**: Optional expiration time tracking with warnings
-   **Profile Integration**: Calls `GET /auth/loginProfile/{userId}` to validate the token; when the stored profile has no email, sends `POST /auth/loginProfile/{userId}` (no body) with the token so the API records the email it carries. A VAMS API key only reads the profile
-   **No Refresh**: Override tokens cannot be automatically refreshed
-   **Secure Storage**: Tokens stored securely when using persistent mode

### Expiration Time Formats

Override tokens support flexible expiration time formats:

#### Unix Timestamp

```bash
echo "$VAMS_TOKEN" | vamscli auth set-override -u user@example.com --token-stdin --expires-at "1735689599"
```

#### ISO 8601 Format

```bash
echo "$VAMS_TOKEN" | vamscli auth set-override -u user@example.com --token-stdin --expires-at "2024-12-31T23:59:59Z"
```

#### Relative Time

```bash
echo "$VAMS_TOKEN" | vamscli auth set-override -u user@example.com --token-stdin --expires-at "+3600"
```

### Clearing Override Tokens

```bash
vamscli auth clear-override
```

This removes the override token and returns to Cognito authentication mode.

## Token Storage and Security

### Storage Locations

Each profile keeps its sign-in in `auth_profile.json` in its own directory, `<config>/profiles/<profile>/`, where `<config>` is:

-   **Windows**: `%APPDATA%\vamscli`
-   **macOS**: `~/Library/Application Support/vamscli`
-   **Linux**: `~/.config/vamscli`

`--save-credentials` writes the username and password to `credentials.json` in the same directory.

### How the Files Are Protected

-   **Owner-only plain JSON**: Both files are plain JSON written with mode `0600`. The CLI uses no OS keychain and does not encrypt them. On Windows the mode has no effect, so the permissions of the folder apply
-   **Passwords**: A password is stored only with `--save-credentials`, and then in plain text
-   **Transport**: `vamscli setup` accepts an `https` deployment URL, or plain `http` only for `localhost` or a loopback address
-   **Expired tokens**: Nothing removes an expired token from the file. `vamscli auth logout` deletes both files

### Token Types Stored

#### Cognito Tokens

-   **Access Token**: Used for API authentication
-   **Refresh Token**: Used for automatic token renewal
-   **ID Token**: Contains user identity information
-   **Token Metadata**: Expiration times and token type information

#### Override Tokens

-   **Override Token**: The external token provided
-   **User ID**: Associated user identifier
-   **Expiration Time**: Optional expiration tracking
-   **Token Metadata**: Source and type information

## Authentication Validation

### Automatic Validation

VamsCLI automatically validates authentication:

1. **Pre-flight Checks**: Validates tokens before API calls
2. **Expiration Checking**: Checks token expiration before use
3. **Automatic Refresh**: Refreshes Cognito tokens when needed
4. **Profile Validation**: Calls login profile API to validate tokens

### Manual Validation

Check authentication status manually:

```bash
vamscli auth status
```

This shows:

-   Current authentication method
-   Token validity
-   Expiration information
-   User profile status

## Error Handling

### Common Authentication Errors

#### Setup Required

```
✗ Setup Required: Configuration not found. Please run 'vamscli setup <api-gateway-url>' first.
```

**Solution**: Run the setup command with your API Gateway URL.

#### Authentication Failed

```
✗ Authentication failed: Invalid username or password
```

**Solutions:**

-   Verify username and password are correct
-   Check if account is confirmed and active
-   Try password reset if needed

#### Token Expired

```
✗ Authentication failed: Token has expired
```

**Solutions:**

-   Run `vamscli auth refresh` to refresh tokens
-   Run `vamscli auth login` to re-authenticate
-   For override tokens, provide a new token

#### Override Token Issues

```
✗ Override Token Error: Override token has expired
```

**Solutions:**

-   Provide a new override token with `vamscli auth set-override`
-   Sign in with a new token: `echo "$VAMS_TOKEN" | vamscli auth login --user-id <user-id> --token-override-stdin` (this saves the token; there is no one-time override)
-   Clear override and use Cognito: `vamscli auth clear-override`

### MFA Errors

#### Invalid MFA Code

```
✗ Authentication failed: Invalid MFA code
```

**Solutions:**

-   Ensure you're entering the correct code
-   Wait for a new code if using TOTP
-   Check SMS messages for SMS MFA

#### MFA Setup Required

```
✗ Authentication failed: MFA setup required
```

**Solution**: Complete MFA setup in the VAMS web interface before using the CLI.

## Best Practices

### For Cognito Authentication

1. **Use Strong Passwords**: Follow your organization's password policy
2. **Enable MFA**: Use MFA for enhanced security
3. **Save Credentials Carefully**: Only use `--save-credentials` on trusted systems
4. **Regular Status Checks**: Use `vamscli auth status` to monitor token status
5. **Logout When Done**: Use `vamscli auth logout` on shared systems

### For Override Tokens

1. **Set Expiration Times**: Always set expiration times when possible
2. **Use Minimal Scope**: Ensure tokens have minimal required permissions
3. **Rotate Regularly**: Replace tokens regularly for security
4. **Clear When Done**: Use `vamscli auth clear-override` when finished
5. **Monitor Expiration**: Check status regularly to avoid expired token issues

### For Automation

1. **Use Override Tokens**: Better for automated systems than Cognito
2. **Handle Expiration**: Implement token renewal in automation scripts
3. **Use JSON Output**: Parse JSON responses for status information
4. **Error Handling**: Check exit codes and handle authentication failures
5. **Secure Storage**: Store tokens securely in automation environments

## Integration Examples

### CI/CD Pipeline

```bash
#!/bin/bash
# Set override token from environment variable
echo "$VAMS_TOKEN" | vamscli auth set-override -u "$VAMS_USER_ID" --token-stdin --expires-at "+3600"

# Use CLI commands
vamscli assets create -d "$DATABASE_ID" --json-input @asset-config.json --json-output

# Clear token when done
vamscli auth clear-override
```

### Automated Scripts

```python
import subprocess
import json
import os

# Set override token, passed on stdin so it is not in the process's arguments
subprocess.run([
    'vamscli', 'auth', 'set-override',
    '-u', os.environ['VAMS_USER_ID'],
    '--token-stdin',
    '--expires-at', '+7200'
], input=os.environ['VAMS_TOKEN'], text=True, check=True)

# Use CLI with JSON output
result = subprocess.run([
    'vamscli', 'assets', 'list', '--json-output'
], capture_output=True, text=True)

if result.returncode == 0:
    assets = json.loads(result.stdout)
    print(f"Found {len(assets)} assets")
else:
    print(f"Error: {result.stderr}")
```

## Multi-Profile Authentication

### Profile-Based Authentication

Each profile maintains completely separate authentication state:

```bash
# Authenticate to different environments
vamscli --profile production auth login -u user@example.com
vamscli --profile staging auth login -u user@example.com

# Check status for specific profiles
vamscli --profile production auth status
vamscli --profile staging auth status

# Set override tokens for different profiles
echo "$PROD_TOKEN" | vamscli --profile production auth set-override -u user@example.com --token-stdin
echo "$STAGING_TOKEN" | vamscli --profile staging auth set-override -u user@example.com --token-stdin
```

### Profile Authentication Features

-   **Complete Isolation**: Each profile has separate tokens and credentials
-   **Independent Expiration**: Tokens expire independently per profile
-   **Profile-Specific Validation**: Login profile API called per profile
-   **Separate Credential Storage**: Saved credentials are profile-specific

### Profile Authentication Examples

#### Multi-Environment Authentication

```bash
# Setup and authenticate to production
vamscli --profile production setup https://prod-api.example.com
vamscli --profile production auth login -u user@example.com

# Setup and authenticate to staging
vamscli --profile staging setup https://staging-api.example.com
vamscli --profile staging auth login -u user@example.com

# Use different profiles
vamscli --profile production assets list  # Uses production auth
vamscli --profile staging assets list     # Uses staging auth
```

#### Multi-User Authentication

```bash
# Setup profiles for different users
vamscli --profile alice setup https://api.example.com
vamscli --profile bob setup https://api.example.com

# Each user authenticates with their profile
vamscli --profile alice auth login -u alice@example.com
vamscli --profile bob auth login -u bob@example.com

# Users work with their own profiles
vamscli --profile alice assets create -d my-db --name "Alice Asset"
vamscli --profile bob assets create -d my-db --name "Bob Asset"
```

## Troubleshooting

For authentication troubleshooting, see [CLI setup and authentication troubleshooting](https://awslabs.github.io/visual-asset-management-system/cli/troubleshooting/setup-auth).

For general command usage, see [Command Reference](https://awslabs.github.io/visual-asset-management-system/cli/command-reference).
