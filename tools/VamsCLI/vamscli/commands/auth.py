"""Authentication commands for VamsCLI."""

import click
import datetime
import sys

from ..auth.cognito import CognitoAuthenticator
from ..utils.decorators import requires_api_access, requires_setup_and_auth, get_profile_manager_from_context
from ..utils.api_client import APIClient
from ..utils.logging import log_warning
from ..utils.json_output import output_status, output_result, output_error, output_warning, output_info, mask_url_key
from ..utils.exceptions import (
    AuthenticationError, ConfigurationError, OverrideTokenError, AuthRoutesError,
    PermissionDeniedError, TokenExpiredError,
)

# The errors call_login_profile lets through when the API refuses the token (#817).
LOGIN_REFUSED_ERRORS = (AuthenticationError, OverrideTokenError, TokenExpiredError, PermissionDeniedError)

NO_PROFILE_EMAIL_WARNING = (
    "No email address is recorded for user '{user_id}': this sign-in carries none. Asset "
    "subscriptions for this user are refused unless the user ID is itself an email address. Add an "
    "email to the user's account, or have the identity provider issue an email claim, then sign in again."
)


def warn_on_login_profile(login_profile_result, user_id: str, json_output: bool) -> None:
    """Warn when the sign-in could not record the user's login profile, or recorded it without an email."""
    if not isinstance(login_profile_result, dict):
        return
    if login_profile_result.get('profile_record_error'):
        output_warning(
            f"Could not record the user profile: {login_profile_result['profile_record_error']}", json_output)
    elif login_profile_result.get('email_recorded') is False:
        output_warning(NO_PROFILE_EMAIL_WARNING.format(user_id=user_id), json_output)


def get_authenticator(config: dict) -> CognitoAuthenticator:
    """Create authenticator from configuration."""
    amplify_config = config.get('amplify_config', {})
    
    region = amplify_config.get('region')
    user_pool_id = amplify_config.get('cognitoUserPoolId')
    client_id = amplify_config.get('cognitoAppClientId')
    
    if not all([region, user_pool_id, client_id]):
        raise ConfigurationError(
            "Missing Cognito configuration. Please run 'vamscli setup' first."
        )
    
    return CognitoAuthenticator(region, user_pool_id, client_id)


def read_secret_from_stdin() -> str:
    """Read a credential from stdin, without the trailing newline a pipe or heredoc adds.

    Only CR and LF are stripped, so a credential ending in a space survives intact. The bytes are
    read directly and decoded as UTF-8 where possible: the writer is often another process (the
    Isaac Sim and ArcGIS Pro connectors both pipe the credential in) and the console code page a
    text-mode read would use is not the same on both ends.
    """
    buffer = getattr(sys.stdin, 'buffer', None)
    if buffer is None:
        return sys.stdin.read().rstrip('\r\n')

    raw = buffer.read()
    try:
        secret = raw.decode('utf-8')
    except UnicodeDecodeError:
        secret = raw.decode(sys.stdin.encoding or 'utf-8', errors='replace')
    return secret.rstrip('\r\n')


def read_secrets_from_stdin(count: int, names) -> list:
    """Read `count` newline-separated credentials from stdin, in the order `names` lists them.

    A process has one stdin, so a command that needs two secrets off argv reads them as consecutive
    lines rather than growing a second stream it cannot have. Decoding matches
    `read_secret_from_stdin` (UTF-8 from the raw buffer, because the writer is usually another
    process); only the line terminators are removed, so a credential ending in a space survives.
    """
    buffer = getattr(sys.stdin, 'buffer', None)
    if buffer is None:
        text = sys.stdin.read()
    else:
        raw = buffer.read()
        try:
            text = raw.decode('utf-8')
        except UnicodeDecodeError:
            text = raw.decode(sys.stdin.encoding or 'utf-8', errors='replace')

    lines = [line.rstrip('\r') for line in text.split('\n')]
    # A heredoc or `printf '%s\n'` leaves one empty trailing element; an empty secret is rejected
    # below either way, so dropping it cannot swallow a real value.
    while lines and lines[-1] == '':
        lines.pop()

    if len(lines) < count:
        raise click.BadParameter(
            f"Expected {count} newline-separated value(s) on stdin, in the order "
            f"{', '.join(names)}; received {len(lines)}."
        )
    for name, value in zip(names, lines):
        if not value:
            raise click.BadParameter(f"No {name} was received on stdin")
    return lines[:count]


@click.group()
def auth():
    """Authentication commands."""
    pass


@auth.command()
@click.option('-u', '--username', help='Username for Cognito authentication')
@click.option('-p', '--password',
              help='Password, passed on the command line. Not recommended: every argument of a '
                   'running process is readable from the OS process table. Prefer '
                   '--password-stdin, or omit both to be prompted.')
@click.option('--password-stdin', is_flag=True,
              help='Read the password from stdin instead of the command line')
@click.option('--new-password',
              help='New password to set when a forced password change is required (Cognito only), '
                   'passed on the command line. Not recommended: every argument of a running process '
                   'is readable from the OS process table. Prefer --new-password-stdin.')
@click.option('--new-password-stdin', is_flag=True,
              help='Read the new password from stdin instead of the command line. Combined with '
                   '--password-stdin, stdin carries two lines: current password, then new.')
@click.option('--save-credentials', is_flag=True, help='Save credentials for automatic re-authentication')
@click.option('--user-id',
              help='User ID for token override authentication. With an external IDP it must be the user '
                   'ID the API resolves from the token: the claim set as lambdaAuthorizorJWTUserIdClaim, '
                   'else the first of cognito:username, username and sub.')
@click.option('--token-override',
              help='Pre-generated token to use directly, for external IDP or SAML/OIDC-federated '
                   'logins (requires --user-id). Not recommended: the token is readable from the OS '
                   'process table. Prefer --token-override-stdin.')
@click.option('--token-override-stdin', is_flag=True,
              help='Read the pre-generated token from stdin instead of the command line '
                   '(requires --user-id)')
@click.option('--expires-at', help='Token expiration time (Unix timestamp, ISO 8601, or +seconds)')
@click.option('--skip-version-check', is_flag=True, help='Skip version mismatch confirmation prompts')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_api_access
def login(ctx: click.Context, username: str, password: str, password_stdin: bool, new_password: str,
          new_password_stdin: bool, save_credentials: bool, user_id: str, token_override: str,
          token_override_stdin: bool, expires_at: str, skip_version_check: bool, json_output: bool):
    """
    Authenticate with VAMS using Cognito or a token override.

    This command authenticates you with the VAMS system using AWS Cognito or a
    token override. It will handle MFA challenges and password reset
    requirements automatically for Cognito authentication.

    Token override is for supplying a pre-generated token directly instead of
    having the CLI sign you in. Use it for any identity that has no password in
    the Cognito user pool: an external OAuth identity provider, or a user pool
    federated to SAML or to OIDC. Any other valid pre-generated token works too
    (including a Cognito token obtained outside VAMS). To use it, provide
    --user-id and --token-override-stdin (or --token-override); the token is saved
    and validated against the VAMS API, not against a particular issuer. A federated
    user pool still accepts username/password for its native users, such as the
    initial administrator.

    A credential passed as an option value (-p, --new-password, --token-override) is
    readable from the OS process table for the lifetime of the command by any other
    local account. Every option keeps working, but --password-stdin,
    --new-password-stdin and --token-override-stdin are the recommended
    non-interactive forms: the credential is read from stdin and never becomes a
    process argument. One stdin carries the password pair as two lines when both of
    those flags are set; the token-override form cannot share stdin with a password.

    If Cognito requires a password change on login (for example, on a new
    account's first sign-in), provide the new password with --new-password-stdin
    (or --new-password). In interactive mode you will be prompted for it if
    omitted; with --json-output, it is required when a change is forced.

    Examples:
        # Cognito authentication
        vamscli auth login -u john.doe@example.com
        vamscli auth login -u john.doe@example.com --save-credentials
        cat password.txt | vamscli auth login -u john.doe@example.com --password-stdin

        # Discouraged: the password is visible in the OS process table
        vamscli auth login -u john.doe@example.com -p mypassword

        # First login when a password change is forced by Cognito: two lines on stdin,
        # temporary password first, then the new one
        printf '%s\\n%s\\n' "$TEMP" "$NEW" | vamscli auth login -u john.doe@example.com \\
            --password-stdin --new-password-stdin --json-output

        # Discouraged: both passwords are visible in the OS process table
        vamscli auth login -u john.doe@example.com -p temp-password --new-password new-password

        # Token override authentication
        echo "$VAMS_TOKEN" | vamscli auth login --user-id john.doe@example.com --token-override-stdin
        echo "$VAMS_TOKEN" | vamscli auth login --user-id john.doe@example.com --token-override-stdin --expires-at "+3600"

        # Discouraged: the token is visible in the OS process table
        vamscli auth login --user-id john.doe@example.com --token-override "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9..."

        # JSON output
        vamscli auth login -u john.doe@example.com --password-stdin --json-output
    """
    # Get profile manager from context
    profile_manager = get_profile_manager_from_context(ctx)
    
    # Check if setup has been completed
    if not profile_manager.has_config():
        profile_name = profile_manager.profile_name
        error_msg = (
            f"Configuration not found for profile '{profile_name}'. "
            f"Please run 'vamscli --profile {profile_name} setup <api-gateway-url>' first."
        )
        output_error(ConfigurationError(error_msg), json_output, error_type="Configuration Error")
        raise click.ClickException(error_msg)
    
    # Load configuration
    try:
        config = profile_manager.load_config()
    except Exception as e:
        output_error(e, json_output, error_type="Configuration Error")
        raise click.ClickException(f"Failed to load configuration: {e}")
    
    # Check API version compatibility
    try:
        api_client = APIClient(config['api_gateway_url'], profile_manager)
        output_status("Checking API version...", json_output)
        version_info = api_client.check_version()
        try:
            profile_manager.record_api_version(version_info['api_version'])
        except Exception as e:
            # The stored version only feeds the minimum-version check, so login goes on; the failed
            # profile write is logged rather than dropped.
            log_warning(f"Could not store the API version in profile '{profile_manager.profile_name}': {e}",
                        show_console=False)
        
        if not version_info['match']:
            warning_msg = (
                f"Version mismatch detected:\n"
                f"   CLI version: {version_info['cli_version']}\n"
                f"   API version: {version_info['api_version']}\n"
                f"   This may cause compatibility issues."
            )
            output_warning(warning_msg, json_output)
            
            # A stdin credential flag means a secret is piped; the prompt would consume it as input.
            stdin_credentials = password_stdin or new_password_stdin or token_override_stdin
            if not skip_version_check and not json_output and not stdin_credentials \
                    and not click.confirm("Continue with authentication?"):
                output_info("Authentication cancelled.", json_output)
                return
            elif skip_version_check:
                output_info("Skipping version check confirmation (--skip-version-check enabled)", json_output)
        else:
            output_status(f"✓ Version match: {version_info['cli_version']}", json_output)
    except click.Abort:
        # Ctrl+C or end of input at the prompt is a "no". click.Abort is a RuntimeError, so the
        # handler below would otherwise report it as a failed version check and sign the user in.
        output_info("Authentication cancelled.", json_output)
        return
    except Exception as e:
        # Version check failure shouldn't block authentication
        output_warning(f"Could not check API version: {e}", json_output)
    
    # Read the credentials supplied on stdin. There is one stdin, so the token-override form cannot
    # share it with a password, and no flag combines with its own option form. The password pair CAN
    # share it: with both flags set, stdin carries two lines in the documented order.
    if token_override_stdin and (password_stdin or new_password_stdin):
        error_msg = "--token-override-stdin cannot be combined with a password stdin flag"
        output_error(click.BadParameter(error_msg), json_output, error_type="Invalid Parameters")
        raise click.ClickException(error_msg)

    # Check the token-override form before stdin is read, so a refused command leaves the piped
    # token unread, and name the flag that was passed.
    if token_override or token_override_stdin:
        token_flag = '--token-override-stdin' if token_override_stdin else '--token-override'
        if not user_id:
            error_msg = f"--user-id is required when using {token_flag}"
            if username:
                error_msg += (
                    f". On 'auth login', -u is --username, the Amazon Cognito sign-in name, which "
                    f"{token_flag} does not use: pass the user ID as --user-id"
                )
            output_error(click.BadParameter(error_msg), json_output, error_type="Invalid Parameters")
            raise click.ClickException(error_msg)
        if save_credentials:
            error_msg = (
                f"--save-credentials cannot be used with {token_flag} "
                "(override tokens don't use traditional credentials)"
            )
            output_error(click.BadParameter(error_msg), json_output, error_type="Invalid Parameters")
            raise click.ClickException(error_msg)
        if username:
            output_warning(
                f"-u/--username is ignored with {token_flag}; the token is saved for --user-id "
                f"'{user_id}'",
                json_output,
            )

    try:
        if password_stdin and password:
            raise click.BadParameter("--password cannot be used with --password-stdin")
        if new_password_stdin and new_password:
            raise click.BadParameter("--new-password cannot be used with --new-password-stdin")
        if token_override_stdin and token_override:
            raise click.BadParameter("--token-override cannot be used with --token-override-stdin")

        if password_stdin and new_password_stdin:
            password, new_password = read_secrets_from_stdin(2, ("password", "new password"))
        elif password_stdin:
            password = read_secret_from_stdin()
            if not password:
                raise click.BadParameter("No password was received on stdin")
        elif new_password_stdin:
            (new_password,) = read_secrets_from_stdin(1, ("new password",))
        elif token_override_stdin:
            token_override = read_secret_from_stdin()
            if not token_override:
                raise click.BadParameter("No token was received on stdin")
    except click.BadParameter as e:
        output_error(e, json_output, error_type="Invalid Parameters")
        raise click.ClickException(e.format_message())

    if token_override:
        # Token override authentication path
        try:
            output_status("Using token override authentication...", json_output)
            
            # Save the override token
            profile_manager.save_override_token(token_override, user_id, expires_at)
            
            # Call login profile API to validate the token and refresh user profile
            api_client = APIClient(config['api_gateway_url'], profile_manager)
            try:
                login_profile_result = api_client.call_login_profile(user_id)
                output_status("User profile refreshed successfully.", json_output)
                warn_on_login_profile(login_profile_result, user_id, json_output)
            except LOGIN_REFUSED_ERRORS as e:
                # The API refused the token: clear it and fail the login (#817)
                profile_manager.delete_auth_profile()
                output_error(e, json_output, error_type="Authentication Error")
                raise click.ClickException(str(e))
            except Exception as e:
                # If login profile API fails for other reasons, warn but keep the token
                # and continue with the rest of the auth process below.
                output_warning(f"Could not validate token with user profile: {e}", json_output)

            # Fetch feature switches independently of the login-profile result
            try:
                secure_config_result = api_client.get_secure_config()
                profile_manager.save_feature_switches(secure_config_result)
                output_status("Feature switches updated successfully.", json_output)
            except Exception as fs_e:
                # Feature switches fetch failure is non-blocking
                output_warning(f"Could not fetch feature switches: {fs_e}", json_output)

            # Prepare result
            result = {
                'success': True,
                'authentication_type': 'token_override',
                'user_id': user_id,
                'message': 'Token override authentication successful'
            }
            
            # Show expiration info if provided
            if expires_at:
                expiration_info = profile_manager.get_token_expiration_info()
                if expiration_info.get('expires_in_human'):
                    result['expires_in'] = expiration_info['expires_in_human']
            else:
                result['expiration_note'] = 'No expiration time set - token will be used until it fails'
            
            result['refresh_note'] = 'Override tokens do not support automatic refresh'
            
            def format_override_result(data):
                """Format override authentication result for CLI display."""
                lines = []
                lines.append(f"  User ID: {data['user_id']}")
                if 'expires_in' in data:
                    lines.append(f"  Token expires in: {data['expires_in']}")
                else:
                    lines.append(f"  Expiration: {data['expiration_note']}")
                lines.append(f"  Note: {data['refresh_note']}")
                return '\n'.join(lines)
            
            output_result(
                result,
                json_output,
                success_message="✓ Token override authentication successful!",
                cli_formatter=format_override_result
            )
            
        except Exception as e:
            output_error(e, json_output, error_type="Token Override Authentication Error")
            raise click.ClickException(str(e))
    
    else:
        # Cognito authentication path
        # NEW: Check if Cognito is configured
        amplify_config = config.get('amplify_config', {})
        cognito_user_pool_id = amplify_config.get('cognitoUserPoolId')
        
        if not cognito_user_pool_id or cognito_user_pool_id in ['undefined', 'null', '']:
            error_msg = (
                "Cognito authentication is not configured for this environment. "
                "This deployment uses external authentication. "
                "Please use token override authentication with: "
                "'vamscli auth login --user-id <user-id> --token-override <token>'"
            )
            output_error(ConfigurationError(error_msg), json_output, error_type="Configuration Error")
            raise click.ClickException(error_msg)
        
        if not username:
            error_msg = "--username is required for Cognito authentication"
            output_error(click.BadParameter(error_msg), json_output, error_type="Invalid Parameters")
            raise click.ClickException(error_msg)
        
        # Prompt for password if not provided (only in CLI mode)
        if not password:
            if json_output:
                error_msg = "--password-stdin or --password is required when using --json-output"
                output_error(click.BadParameter(error_msg), json_output, error_type="Invalid Parameters")
                raise click.ClickException(error_msg)
            password = click.prompt("Password", hide_input=True)
        
        try:
            # Create authenticator
            authenticator = get_authenticator(config)
            
            output_status("Authenticating with Cognito...", json_output)

            # Authenticate user. In JSON mode we must not block on interactive
            # prompts, so unmet challenges (e.g. a forced password change with no
            # --new-password) surface as a clean error instead.
            auth_result = authenticator.authenticate(
                username, password, new_password=new_password, interactive=not json_output
            )
            
            # Add user_id to the auth result
            auth_result['user_id'] = username
            
            # Save authentication profile
            profile_manager.save_auth_profile(auth_result)
            
            # Call login profile API to refresh user profile and validate authentication
            api_client = APIClient(config['api_gateway_url'], profile_manager)
            try:
                login_profile_result = api_client.call_login_profile(username)
                output_status("User profile refreshed successfully.", json_output)
                warn_on_login_profile(login_profile_result, username, json_output)
            except LOGIN_REFUSED_ERRORS as e:
                # The API refused the token: clear it and fail the login (#817)
                profile_manager.delete_auth_profile()
                output_error(e, json_output, error_type="Authentication Error")
                raise click.ClickException(str(e))
            except Exception as e:
                # If login profile API fails for other reasons, warn but don't fail
                # authentication or block the rest of the auth process below.
                output_warning(f"Could not refresh user profile: {e}", json_output)

            # Fetch feature switches independently of the login-profile result
            try:
                secure_config_result = api_client.get_secure_config()
                profile_manager.save_feature_switches(secure_config_result)
                output_status("Feature switches updated successfully.", json_output)
            except Exception as fs_e:
                # Feature switches fetch failure is non-blocking
                output_warning(f"Could not fetch feature switches: {fs_e}", json_output)

            # Save credentials if requested
            if save_credentials:
                profile_manager.save_credentials({
                    'username': username,
                    'password': password
                })
                output_status("Credentials saved for automatic re-authentication.", json_output)
            
            # Prepare result
            result = {
                'success': True,
                'authentication_type': 'cognito',
                'user_id': username,
                'expires_in_seconds': auth_result['expires_in'],
                'message': 'Cognito authentication successful'
            }
            
            if save_credentials:
                result['credentials_saved'] = True
            
            def format_cognito_result(data):
                """Format Cognito authentication result for CLI display."""
                lines = []
                lines.append(f"  User ID: {data['user_id']}")
                lines.append(f"  Access token expires in: {data['expires_in_seconds']} seconds")
                if data.get('credentials_saved'):
                    lines.append("  Credentials saved for automatic re-authentication")
                return '\n'.join(lines)
            
            output_result(
                result,
                json_output,
                success_message="✓ Cognito authentication successful!",
                cli_formatter=format_cognito_result
            )
            
        except AuthenticationError as e:
            output_error(e, json_output, error_type="Cognito Authentication Error")
            raise click.ClickException(str(e))
        except Exception as e:
            output_error(e, json_output, error_type="Unexpected Error")
            raise click.ClickException(str(e))


@auth.command('change-password')
@click.option('-u', '--username', required=True, help='Username for Cognito authentication')
@click.option('--old-password',
              help='Current password, passed on the command line. Not recommended: every argument '
                   'of a running process is readable from the OS process table. Prefer '
                   '--old-password-stdin, or omit both to be prompted.')
@click.option('--old-password-stdin', is_flag=True,
              help='Read the current password from stdin instead of the command line')
@click.option('--new-password',
              help='New password, passed on the command line. Not recommended: every argument of a '
                   'running process is readable from the OS process table. Prefer '
                   '--new-password-stdin, or omit both to be prompted.')
@click.option('--new-password-stdin', is_flag=True,
              help='Read the new password from stdin instead of the command line. Combined with '
                   '--old-password-stdin, stdin carries two lines: current password, then new.')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_api_access
def change_password(ctx: click.Context, username: str, old_password: str, old_password_stdin: bool,
                    new_password: str, new_password_stdin: bool, json_output: bool):
    """
    Change your Cognito password when you know your current password.

    Use this command when you know your current password and want to set a new
    one. It signs in with the current password and sets the new one. It also
    satisfies a forced password change when Cognito requires one (for example,
    on a new account's first sign-in).

    If you have forgotten your current password, use 'vamscli auth
    forgot-password' instead, which resets it using a code emailed by Cognito.

    This command is only available for deployments that use AWS Cognito
    authentication. In interactive mode you are prompted for any password not
    provided on the command line; with --json-output, both passwords must be
    supplied up front, by option or on stdin.

    A password passed as an option value is readable from the OS process table by any other local
    account, and is recorded in shell history and CI logs. --old-password / --new-password keep
    working, but the stdin forms are the recommended non-interactive path. With both stdin flags set,
    stdin carries two newline-separated values in this order: the current password, then the new one.

    Examples:
        vamscli auth change-password -u john.doe@example.com

        # Recommended: neither password reaches the process table
        printf '%s\\n%s\\n' "$OLD" "$NEW" | vamscli auth change-password -u john.doe@example.com \\
            --old-password-stdin --new-password-stdin --json-output
        echo "$NEW" | vamscli auth change-password -u john.doe@example.com --new-password-stdin

        # Discouraged: the passwords are visible in the OS process table
        vamscli auth change-password -u john.doe@example.com --old-password old --new-password new
        vamscli auth change-password -u john.doe@example.com --old-password old --new-password new --json-output
    """
    # Get profile manager from context
    profile_manager = get_profile_manager_from_context(ctx)

    # Check if setup has been completed
    if not profile_manager.has_config():
        profile_name = profile_manager.profile_name
        error_msg = (
            f"Configuration not found for profile '{profile_name}'. "
            f"Please run 'vamscli --profile {profile_name} setup <api-gateway-url>' first."
        )
        output_error(ConfigurationError(error_msg), json_output, error_type="Configuration Error")
        raise click.ClickException(error_msg)

    # Load configuration
    try:
        config = profile_manager.load_config()
    except Exception as e:
        output_error(e, json_output, error_type="Configuration Error")
        raise click.ClickException(f"Failed to load configuration: {e}")

    # Verify Cognito is configured for this environment
    amplify_config = config.get('amplify_config', {})
    cognito_user_pool_id = amplify_config.get('cognitoUserPoolId')

    if not cognito_user_pool_id or cognito_user_pool_id in ['undefined', 'null', '']:
        error_msg = (
            "Password changes are only supported for Cognito authentication. "
            "This deployment uses external authentication."
        )
        output_error(ConfigurationError(error_msg), json_output, error_type="Configuration Error")
        raise click.ClickException(error_msg)

    # Read whichever passwords were piped in. One stdin carries both when both flags are set, as
    # two lines in the documented order.
    try:
        if old_password_stdin and old_password:
            raise click.BadParameter("--old-password cannot be used with --old-password-stdin")
        if new_password_stdin and new_password:
            raise click.BadParameter("--new-password cannot be used with --new-password-stdin")
        if old_password_stdin and new_password_stdin:
            old_password, new_password = read_secrets_from_stdin(
                2, ("current password", "new password"))
        elif old_password_stdin:
            (old_password,) = read_secrets_from_stdin(1, ("current password",))
        elif new_password_stdin:
            (new_password,) = read_secrets_from_stdin(1, ("new password",))
    except click.BadParameter as e:
        output_error(e, json_output, error_type="Invalid Parameters")
        raise click.ClickException(e.format_message())

    # Collect passwords. In JSON mode we must not block on prompts, so both
    # passwords are required up front.
    if json_output:
        if not old_password or not new_password:
            error_msg = ("Both passwords are required when using --json-output: supply "
                         "--old-password-stdin / --new-password-stdin (recommended) or "
                         "--old-password / --new-password")
            output_error(click.BadParameter(error_msg), json_output, error_type="Invalid Parameters")
            raise click.ClickException(error_msg)
    else:
        if not old_password:
            old_password = click.prompt("Current password", hide_input=True)
        if not new_password:
            new_password = click.prompt("New password", hide_input=True, confirmation_prompt=True)

    try:
        authenticator = get_authenticator(config)

        output_status("Authenticating with Cognito...", json_output)

        # Sign in with the current password. If the account is in a forced
        # password-change state, the new password is applied while answering the
        # challenge, so a separate change call is unnecessary.
        auth_result = authenticator.authenticate(
            username, old_password, new_password=new_password, interactive=False
        )

        if not auth_result.get('password_changed_via_challenge'):
            output_status("Changing password...", json_output)
            authenticator.change_password(
                auth_result['access_token'], old_password, new_password
            )

        result = {
            'success': True,
            'user_id': username,
            'message': 'Password changed successfully'
        }

        def format_change_password_result(data):
            """Format change-password result for CLI display."""
            return f"  User ID: {data['user_id']}"

        output_result(
            result,
            json_output,
            success_message="✓ Password changed successfully!",
            cli_formatter=format_change_password_result
        )

    except AuthenticationError as e:
        output_error(e, json_output, error_type="Password Change Error")
        raise click.ClickException(str(e))
    except Exception as e:
        output_error(e, json_output, error_type="Unexpected Error")
        raise click.ClickException(str(e))


@auth.command('forgot-password')
@click.option('-u', '--username', required=True, help='Username for Cognito authentication')
@click.option('--code', help='Verification code emailed by Cognito (confirm step)')
@click.option('--new-password',
              help='New password to set (confirm step), passed on the command line. Not '
                   'recommended: every argument of a running process is readable from the OS '
                   'process table. Prefer --new-password-stdin.')
@click.option('--new-password-stdin', is_flag=True,
              help='Read the new password from stdin instead of the command line (confirm step)')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_api_access
def forgot_password(ctx: click.Context, username: str, code: str, new_password: str,
                    new_password_stdin: bool, json_output: bool):
    """
    Reset a forgotten Cognito password using an emailed verification code.

    Use this command when you do not know your current password. If you do know
    your current password and simply want to change it, use 'vamscli auth
    change-password' instead.

    This is a two-step, self-service flow that does not require knowing the
    current password:

    1. Request a code: run with --username only. Cognito emails a verification
       code to the user's verified email or phone.
    2. Confirm the reset: run again with --code and --new-password to set the
       new password.

    In interactive mode, after the code is requested you are prompted for the
    code and new password to complete both steps in one invocation. With
    --json-output, prompts are not possible: provide --code and --new-password
    together to confirm, or neither to only request a code.

    This command is only available for deployments that use AWS Cognito
    authentication. After a successful reset, sign in with 'vamscli auth login'.

    A password passed as an option value is readable from the OS process table by any other local
    account, and is recorded in shell history and CI logs. --new-password keeps working, but
    --new-password-stdin is the recommended non-interactive form.

    Examples:
        # Step 1: request a verification code
        vamscli auth forgot-password -u john.doe@example.com

        # Step 2 (recommended): the password never reaches the process table
        echo "$NEW" | vamscli auth forgot-password -u john.doe@example.com --code 123456 --new-password-stdin

        # Step 2, discouraged: the password is visible in the OS process table
        vamscli auth forgot-password -u john.doe@example.com --code 123456 --new-password new-password

        # JSON output (request only)
        vamscli auth forgot-password -u john.doe@example.com --json-output
    """
    # Get profile manager from context
    profile_manager = get_profile_manager_from_context(ctx)

    # Read a piped new password before the phase decision below, which branches on its presence.
    try:
        if new_password_stdin:
            if new_password:
                raise click.BadParameter("--new-password cannot be used with --new-password-stdin")
            (new_password,) = read_secrets_from_stdin(1, ("new password",))
    except click.BadParameter as e:
        output_error(e, json_output, error_type="Invalid Parameters")
        raise click.ClickException(e.format_message())

    # Check if setup has been completed
    if not profile_manager.has_config():
        profile_name = profile_manager.profile_name
        error_msg = (
            f"Configuration not found for profile '{profile_name}'. "
            f"Please run 'vamscli --profile {profile_name} setup <api-gateway-url>' first."
        )
        output_error(ConfigurationError(error_msg), json_output, error_type="Configuration Error")
        raise click.ClickException(error_msg)

    # Load configuration
    try:
        config = profile_manager.load_config()
    except Exception as e:
        output_error(e, json_output, error_type="Configuration Error")
        raise click.ClickException(f"Failed to load configuration: {e}")

    # Verify Cognito is configured for this environment
    amplify_config = config.get('amplify_config', {})
    cognito_user_pool_id = amplify_config.get('cognitoUserPoolId')

    if not cognito_user_pool_id or cognito_user_pool_id in ['undefined', 'null', '']:
        error_msg = (
            "Password resets are only supported for Cognito authentication. "
            "This deployment uses external authentication."
        )
        output_error(ConfigurationError(error_msg), json_output, error_type="Configuration Error")
        raise click.ClickException(error_msg)

    try:
        authenticator = get_authenticator(config)

        # Confirm phase: a code and new password complete the reset directly.
        if code or new_password:
            if not code or not new_password:
                error_msg = "--code and --new-password must be provided together to confirm a reset"
                output_error(click.BadParameter(error_msg), json_output, error_type="Invalid Parameters")
                raise click.ClickException(error_msg)
            _confirm_forgot_password(authenticator, username, code, new_password, json_output)
            return

        # Request phase: send a verification code.
        output_status(f"Requesting password reset code for '{username}'...", json_output)
        request_result = authenticator.forgot_password(username)
        destination = request_result.get('code_delivery', {}).get('Destination')

        # In JSON mode we cannot prompt, so stop after requesting the code.
        if json_output:
            result = {
                'code_sent': True,
                'user_id': username,
                'code_delivery': request_result.get('code_delivery', {}),
                'message': 'Verification code sent. Re-run with --code and --new-password to confirm.'
            }
            output_result(result, json_output)
            return

        # Interactive mode: prompt for the code and new password to finish.
        if destination:
            output_status(f"Verification code sent to {destination}.", json_output)
        else:
            output_status("Verification code sent.", json_output)

        code = click.prompt("Enter verification code")
        new_password = click.prompt("New password", hide_input=True, confirmation_prompt=True)
        _confirm_forgot_password(authenticator, username, code, new_password, json_output)

    except AuthenticationError as e:
        output_error(e, json_output, error_type="Password Reset Error")
        raise click.ClickException(str(e))
    except click.ClickException:
        raise
    except Exception as e:
        output_error(e, json_output, error_type="Unexpected Error")
        raise click.ClickException(str(e))


def _confirm_forgot_password(authenticator, username: str, code: str, new_password: str,
                             json_output: bool):
    """Confirm a forgot-password reset and report the result."""
    output_status("Resetting password...", json_output)
    authenticator.confirm_forgot_password(username, code, new_password)

    result = {
        'success': True,
        'user_id': username,
        'message': 'Password reset successfully'
    }

    def format_forgot_password_result(data):
        """Format forgot-password result for CLI display."""
        lines = [f"  User ID: {data['user_id']}"]
        lines.append("  Sign in with 'vamscli auth login' using your new password.")
        return '\n'.join(lines)

    output_result(
        result,
        json_output,
        success_message="✓ Password reset successfully!",
        cli_formatter=format_forgot_password_result
    )


@auth.command()
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
def logout(ctx: click.Context, json_output: bool):
    """
    Remove authentication profile and saved credentials.
    
    This command will log you out by removing your stored authentication
    tokens and any saved credentials.
    
    Examples:
        vamscli auth logout
        vamscli auth logout --json-output
    """
    # Get profile manager from context
    profile_manager = get_profile_manager_from_context(ctx)
    
    if not profile_manager.has_auth_profile() and not profile_manager.has_credentials():
        result = {
            'success': False,
            'message': 'No authentication profile found'
        }
        output_result(result, json_output)
        return
    
    # Delete authentication profile and credentials
    profile_manager.delete_auth_profile()
    
    result = {
        'success': True,
        'message': 'Logged out successfully',
        'details': 'Authentication profile and saved credentials removed'
    }
    
    def format_logout_result(data):
        """Format logout result for CLI display."""
        return f"  {data['details']}"
    
    output_result(
        result,
        json_output,
        success_message="✓ Logged out successfully!",
        cli_formatter=format_logout_result
    )


@auth.command()
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
def status(ctx: click.Context, json_output: bool):
    """
    Show authentication status.
    
    This command displays information about your current authentication
    status, including token expiration times and feature switches.
    
    Examples:
        vamscli auth status
        vamscli auth status --json-output
    """
    # Get profile manager from context
    profile_manager = get_profile_manager_from_context(ctx)
    
    if not profile_manager.has_config():
        result = {
            'success': False,
            'message': 'Configuration not found',
            'help': 'Please run "vamscli setup" first'
        }
        output_result(result, json_output)
        return
    
    if not profile_manager.has_auth_profile():
        result = {
            'success': False,
            'authenticated': False,
            'message': 'Not authenticated',
            'help': 'Run "vamscli auth login" to authenticate'
        }
        output_result(result, json_output)
        return
    
    try:
        expiration_info = profile_manager.get_token_expiration_info()
        
        if not expiration_info['has_token']:
            result = {
                'success': False,
                'authenticated': False,
                'message': 'No authentication profile found'
            }
            output_result(result, json_output)
            return
        
        token_type = expiration_info['token_type']
        is_override = token_type == 'override'
        
        # Get user ID from auth profile
        auth_profile = profile_manager.load_auth_profile()
        user_id = auth_profile.get('user_id', 'Unknown') if auth_profile else 'Unknown'
        
        # Build result
        result = {
            'success': True,
            'authenticated': True,
            'authentication_type': 'override_token' if is_override else 'cognito_token',
            'user_id': user_id
        }
        
        if expiration_info['has_expiration']:
            result['has_expiration'] = True
            result['is_expired'] = expiration_info['is_expired']
            result['expires_at_timestamp'] = expiration_info['expires_at']
            
            expires_at = datetime.datetime.fromtimestamp(expiration_info['expires_at'])
            result['expires_at'] = expires_at.isoformat() + 'Z'
            
            if not expiration_info['is_expired'] and expiration_info['expires_in_human']:
                result['expires_in'] = expiration_info['expires_in_human']
        else:
            result['has_expiration'] = False
            if is_override:
                result['expiration_note'] = 'No expiration set'
            else:
                # For Cognito tokens, check validity using authenticator
                try:
                    config = profile_manager.load_config()
                    auth_profile = profile_manager.load_auth_profile()
                    authenticator = get_authenticator(config)
                    is_valid = authenticator.is_token_valid(auth_profile)
                    result['is_valid'] = is_valid
                except Exception:
                    result['is_valid'] = None
        
        if is_override:
            result['source'] = 'external'
            result['refresh_supported'] = False
        else:
            result['saved_credentials'] = profile_manager.has_credentials()
            result['refresh_supported'] = True
        
        # Add webDeployedUrl and locationServiceApiUrl (backward compatible)
        if auth_profile:
            web_url = auth_profile.get('web_deployed_url')
            if web_url:
                result['web_deployed_url'] = web_url
            
            location_url = auth_profile.get('location_service_api_url')
            if location_url:
                result['location_service_api_url'] = location_url
        
        # Show feature switches information
        feature_switches_info = profile_manager.get_feature_switches_info()
        if feature_switches_info['has_feature_switches']:
            result['feature_switches'] = {
                'count': feature_switches_info['count'],
                'enabled': sorted(feature_switches_info['enabled']) if feature_switches_info['enabled'] else [],
                'fetched_at': feature_switches_info['fetched_at']
            }
        else:
            result['feature_switches'] = None
        
        def format_status_result(data):
            """Format status result for CLI display."""
            lines = []
            lines.append(f"  Type: {data['authentication_type'].replace('_', ' ').title()}")
            lines.append(f"  User ID: {data['user_id']}")
            
            if data.get('has_expiration'):
                if data['is_expired']:
                    lines.append("  Status: ✗ Expired")
                else:
                    lines.append("  Status: ✓ Valid")
                    if data.get('expires_in'):
                        lines.append(f"  Expires in: {data['expires_in']}")
                lines.append(f"  Expires at: {data['expires_at']}")
            else:
                if data.get('is_valid') is not None:
                    lines.append(f"  Status: {'✓ Valid' if data['is_valid'] else '✗ Expired'}")
                elif data.get('expiration_note'):
                    lines.append(f"  Status: ✓ Valid ({data['expiration_note']})")
                else:
                    lines.append("  Status: Unknown")
            
            if data.get('source'):
                lines.append(f"  Source: {data['source'].title()}")
            
            if data.get('saved_credentials') is not None:
                lines.append(f"  Saved credentials: {'Yes' if data['saved_credentials'] else 'No'}")
            
            lines.append(f"  Refresh: {'Supported' if data['refresh_supported'] else 'Not supported'}")
            
            # Show webDeployedUrl (backward compatible - only if present)
            if data.get('web_deployed_url'):
                lines.append(f"  Web Deployed URL: {data['web_deployed_url']}")
            
            # Show locationServiceApiUrl (backward compatible - only if present)
            if data.get('location_service_api_url'):
                lines.append(f"  Location Service URL: {mask_url_key(data['location_service_api_url'])}")
            
            # Feature switches
            if data.get('feature_switches'):
                fs = data['feature_switches']
                lines.append("")
                lines.append("Feature Switches:")
                lines.append(f"  Count: {fs['count']}")
                if fs['enabled']:
                    lines.append("  Enabled features:")
                    for feature in fs['enabled']:
                        lines.append(f"    - {feature}")
                else:
                    lines.append("  No features enabled")
                if fs['fetched_at']:
                    lines.append(f"  Last updated: {fs['fetched_at']}")
            else:
                lines.append("")
                lines.append("Feature Switches: Not available")
            
            return '\n'.join(lines)
        
        output_result(result, json_output, cli_formatter=format_status_result)
            
    except Exception as e:
        error_result = {
            'success': False,
            'error': str(e),
            'message': 'Error checking status'
        }
        output_error(e, json_output, error_type="Status Check Error")
        if json_output:
            click.secho(str(error_result), fg='red', err=True)


@auth.command()
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
def refresh(ctx: click.Context, json_output: bool):
    """
    Refresh authentication tokens.
    
    This command attempts to refresh your authentication tokens using
    the stored refresh token. If refresh fails, you'll need to login again.
    It also reads the deployment's feature switches again.
    
    Examples:
        vamscli auth refresh
        vamscli auth refresh --json-output
    """
    # Get profile manager from context
    profile_manager = get_profile_manager_from_context(ctx)
    
    if not profile_manager.has_config():
        error_msg = "Configuration not found. Please run 'vamscli setup' first."
        output_error(ConfigurationError(error_msg), json_output, error_type="Configuration Error")
        raise click.ClickException(error_msg)
    
    if not profile_manager.has_auth_profile():
        error_msg = "Not authenticated. Run 'vamscli auth login' to authenticate."
        output_error(AuthenticationError(error_msg), json_output, error_type="Authentication Error")
        raise click.ClickException(error_msg)
    
    try:
        config = profile_manager.load_config()
        auth_profile = profile_manager.load_auth_profile()
        
        if not auth_profile or 'refresh_token' not in auth_profile:
            error_msg = "No refresh token found. Please login again."
            output_error(AuthenticationError(error_msg), json_output, error_type="Refresh Token Error")
            raise click.ClickException(error_msg)
        
        # Create authenticator
        authenticator = get_authenticator(config)
        
        output_status("Refreshing tokens...", json_output)
        
        # Refresh tokens
        new_tokens = authenticator.refresh_token(auth_profile['refresh_token'])
        
        # Update auth profile with new tokens, keeping the refresh token
        auth_profile.update(new_tokens)
        if 'refresh_token' not in new_tokens:
            # Keep the original refresh token if not returned
            pass  # refresh_token is already in auth_profile
        
        profile_manager.save_auth_profile(auth_profile)

        # Read the feature switches again, as at sign-in, so a feature turned on since then is seen
        try:
            api_client = APIClient(config['api_gateway_url'], profile_manager)
            profile_manager.save_feature_switches(api_client.get_secure_config())
            output_status("Feature switches updated successfully.", json_output)
        except Exception as fs_e:
            # The tokens are refreshed either way; the saved switches stay as they were
            output_warning(f"Could not fetch feature switches, keeping the saved ones: {fs_e}", json_output)
        
        result = {
            'success': True,
            'message': 'Tokens refreshed successfully',
            'expires_in_seconds': new_tokens.get('expires_in', 'Unknown')
        }
        
        def format_refresh_result(data):
            """Format refresh result for CLI display."""
            lines = []
            if data.get('expires_in_seconds') != 'Unknown':
                lines.append(f"  New token expires in: {data['expires_in_seconds']} seconds")
            return '\n'.join(lines)
        
        output_result(
            result,
            json_output,
            success_message="✓ Tokens refreshed successfully!",
            cli_formatter=format_refresh_result
        )
        
    except AuthenticationError as e:
        output_error(e, json_output, error_type="Token Refresh Error", 
                    helpful_message='Please run "vamscli auth login" to re-authenticate.')
        raise click.ClickException(str(e))
    except Exception as e:
        output_error(e, json_output, error_type="Unexpected Error")
        raise click.ClickException(str(e))


@auth.command('set-override')
@click.option('-u', '--user-id', required=True, help='User ID associated with the override token')
@click.option('--token',
              help='Override token, passed on the command line. Not recommended: every argument of '
                   'a running process is readable from the OS process table. Prefer --token-stdin.')
@click.option('--token-stdin', is_flag=True,
              help='Read the override token from stdin instead of the command line')
@click.option('--expires-at', help='Token expiration time (Unix timestamp, ISO 8601, or +seconds)')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
def set_override(ctx: click.Context, user_id: str, token: str, token_stdin: bool, expires_at: str,
                 json_output: bool):
    """
    Set an override token for external authentication.

    This command allows you to use tokens from external authentication systems
    that are not natively supported by the CLI. The token will be used directly
    in API requests without any refresh capability.

    A token passed as an option value is readable from the OS process table by any other local
    account, and is recorded in shell history and CI logs. --token keeps working, but
    --token-stdin is the recommended form: the token is read from stdin and never reaches argv.

    Expiration formats supported:
    - Unix timestamp: 1735689599
    - ISO 8601: 2024-12-31T23:59:59Z
    - Relative: +3600 (3600 seconds from now)

    Examples:
        # Recommended: the token never reaches the process table
        echo "$VAMS_TOKEN" | vamscli auth set-override -u john.doe@example.com --token-stdin
        echo "$VAMS_TOKEN" | vamscli auth set-override -u john.doe@example.com --token-stdin --expires-at "+3600"

        # Discouraged: the token is visible in the OS process table
        vamscli auth set-override -u john.doe@example.com --token "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9..."
        vamscli auth set-override -u john.doe@example.com --token "token123" --expires-at "2024-12-31T23:59:59Z"
        vamscli auth set-override -u john.doe@example.com --token "token123" --expires-at "+3600" --json-output
    """
    # Get profile manager from context
    profile_manager = get_profile_manager_from_context(ctx)

    # --token is no longer Click-`required`, so exactly one of the two forms is enforced here.
    if token_stdin:
        if token:
            error_msg = "--token cannot be used with --token-stdin"
            output_error(click.BadParameter(error_msg), json_output, error_type="Invalid Parameters")
            raise click.ClickException(error_msg)
        token = read_secret_from_stdin()
        if not token:
            error_msg = "No token was received on stdin"
            output_error(click.BadParameter(error_msg), json_output, error_type="Invalid Parameters")
            raise click.ClickException(error_msg)
    elif not token:
        error_msg = "Provide the override token with --token-stdin (recommended) or --token"
        output_error(click.BadParameter(error_msg), json_output, error_type="Invalid Parameters")
        raise click.ClickException(error_msg)

    # Check if setup has been completed
    if not profile_manager.has_config():
        error_msg = "Configuration not found. Please run 'vamscli setup <api-gateway-url>' first."
        output_error(ConfigurationError(error_msg), json_output, error_type="Configuration Error")
        raise click.ClickException(error_msg)
    
    try:
        # Save the override token with user_id
        profile_manager.save_override_token(token, user_id, expires_at)
        
        # Load configuration for API client
        config = profile_manager.load_config()
        
        # Call login profile API to validate the token and refresh user profile
        validation_successful = False
        api_client = APIClient(config['api_gateway_url'], profile_manager)
        try:
            login_profile_result = api_client.call_login_profile(user_id)
            output_status("User profile refreshed successfully.", json_output)
            warn_on_login_profile(login_profile_result, user_id, json_output)
            validation_successful = True
        except LOGIN_REFUSED_ERRORS as e:
            # The API refused the token: clear it and fail the login (#817)
            profile_manager.delete_auth_profile()
            output_error(e, json_output, error_type="Authentication Error")
            raise click.ClickException(str(e))
        except Exception as e:
            # If login profile API fails for other reasons, warn but keep the token
            # and continue with the rest of the auth process below.
            output_warning(f"Could not validate token with user profile: {e}", json_output)

        # Fetch feature switches independently of the login-profile result
        try:
            secure_config_result = api_client.get_secure_config()
            profile_manager.save_feature_switches(secure_config_result)
            output_status("Feature switches updated successfully.", json_output)
        except Exception as fs_e:
            # Feature switches fetch failure is non-blocking
            output_warning(f"Could not fetch feature switches: {fs_e}", json_output)

        # Prepare result
        result = {
            'success': True,
            'user_id': user_id,
            'validated': validation_successful,
            'message': 'Override token saved successfully'
        }
        
        # Show expiration info if provided
        if expires_at:
            expiration_info = profile_manager.get_token_expiration_info()
            if expiration_info.get('expires_in_human'):
                result['expires_in'] = expiration_info['expires_in_human']
        else:
            result['expiration_note'] = 'No expiration time set - token will be used until it fails'
        
        result['refresh_note'] = 'Override tokens do not support automatic refresh'
        
        def format_set_override_result(data):
            """Format set-override result for CLI display."""
            lines = []
            lines.append(f"  User ID: {data['user_id']}")
            lines.append(f"  Validated: {'Yes' if data['validated'] else 'No'}")
            if 'expires_in' in data:
                lines.append(f"  Token expires in: {data['expires_in']}")
            elif 'expiration_note' in data:
                lines.append(f"  Expiration: {data['expiration_note']}")
            lines.append(f"  Note: {data['refresh_note']}")
            return '\n'.join(lines)
        
        output_result(
            result,
            json_output,
            success_message="✓ Override token saved successfully!",
            cli_formatter=format_set_override_result
        )
        
    except Exception as e:
        output_error(e, json_output, error_type="Set Override Token Error")
        raise click.ClickException(str(e))


@auth.command('clear-override')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
def clear_override(ctx: click.Context, json_output: bool):
    """
    Clear the current override token.
    
    This command removes any stored override token and returns to normal
    Cognito authentication mode.
    
    Examples:
        vamscli auth clear-override
        vamscli auth clear-override --json-output
    """
    # Get profile manager from context
    profile_manager = get_profile_manager_from_context(ctx)
    
    if not profile_manager.has_auth_profile():
        result = {
            'success': False,
            'message': 'No authentication profile found'
        }
        output_result(result, json_output)
        return
    
    if not profile_manager.is_override_token():
        result = {
            'success': False,
            'message': 'No override token is currently set'
        }
        output_result(result, json_output)
        return
    
    # Delete the override token
    profile_manager.delete_auth_profile()
    
    result = {
        'success': True,
        'message': 'Override token cleared successfully',
        'help': 'You can now use "vamscli auth login" for Cognito authentication'
    }
    
    def format_clear_override_result(data):
        """Format clear-override result for CLI display."""
        return f"  {data['help']}"
    
    output_result(
        result,
        json_output,
        success_message="✓ Override token cleared successfully!",
        cli_formatter=format_clear_override_result
    )


@auth.group()
def routes():
    """API route listing commands."""
    pass


@routes.command(name='list')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
def list_routes(ctx: click.Context, json_output: bool):
    """
    List all available VAMS API routes.

    Returns the full list of API endpoint routes with their HTTP methods and
    categories from the deployment's master route definitions. Useful when
    authoring API authorization constraints (route__path values).

    Examples:
        vamscli auth routes list
        vamscli auth routes list --json-output
    """
    # Setup/auth already validated by decorator
    profile_manager = get_profile_manager_from_context(ctx)
    config = profile_manager.load_config()
    api_client = APIClient(config['api_gateway_url'], profile_manager)

    output_status("Retrieving API routes...", json_output)

    try:
        result = api_client.list_api_routes()
        route_list = result.get('routes', [])
        output_result(
            result,
            json_output,
            success_message=f"Found {len(route_list)} API route(s)",
            cli_formatter=format_api_routes_output
        )
    except AuthRoutesError as e:
        output_error(e, json_output, error_type="Auth Routes Error")
        raise click.ClickException(str(e))


@routes.command(name='allowed')
@click.option('-d', '--database-id',
              help='Decide each route with a {databaseId} segment, and POST /assets, for this '
                   'database (may be GLOBAL)')
@click.option('-a', '--asset-id',
              help='Also decide {assetId} segments for this asset in the database (requires --database-id)')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
def allowed_routes(ctx: click.Context, database_id: str, asset_id: str, json_output: bool):
    """
    List the VAMS API routes the current user is authorized to call.

    Returns the API routes (and the HTTP methods on each) permitted by the
    current user's authorization constraints. Without options each {param}
    path segment is checked as a placeholder; with --database-id (and
    --asset-id) routes that name a database, and POST /assets, are decided
    for those ids.

    Examples:
        vamscli auth routes allowed
        vamscli auth routes allowed --json-output
        vamscli auth routes allowed -d my-database
        vamscli auth routes allowed -d my-database -a my-asset --json-output
    """
    if asset_id and not database_id:
        raise click.UsageError("--asset-id requires --database-id")
    # Setup/auth already validated by decorator
    profile_manager = get_profile_manager_from_context(ctx)
    config = profile_manager.load_config()
    api_client = APIClient(config['api_gateway_url'], profile_manager)

    output_status("Retrieving allowed API routes...", json_output)

    try:
        result = api_client.list_allowed_api_routes(database_id=database_id, asset_id=asset_id)
        route_list = result.get('routes', [])
        output_result(
            result,
            json_output,
            success_message=f"Found {len(route_list)} allowed API route(s)",
            cli_formatter=format_api_routes_output
        )
    except AuthRoutesError as e:
        output_error(e, json_output, error_type="Auth Routes Error")
        raise click.ClickException(str(e))


def format_api_routes_output(result):
    """Format API routes list for CLI output, grouped by category."""
    route_list = result.get('routes', [])
    if not route_list:
        return "No API routes found."

    by_category = {}
    for route in route_list:
        by_category.setdefault(route.get('category', 'other'), []).append(route)

    lines = []
    scope = result.get('scope')
    if isinstance(scope, dict) and scope.get('databaseId'):
        scoped_to = f"database {scope['databaseId']}"
        if scope.get('assetId'):
            scoped_to += f", asset {scope['assetId']}"
        lines.append(f"  Decided for {scoped_to}")
    for category in sorted(by_category):
        lines.append(f"  {category}:")
        for route in sorted(by_category[category], key=lambda r: r.get('path', '')):
            methods = ','.join(route.get('methods', []))
            lines.append(f"    {methods:25s} {route.get('path', '')}")
    return '\n'.join(lines)
