"""Decorators for VamsCLI commands."""

import functools
import time
import click
from typing import Optional

from .profile import ProfileManager, read_active_profile_name
from .api_client import APIClient, api_version_is_too_old, api_version_too_old_message
from .features import feature_switches_hint
from .exceptions import (
    APIUnavailableError, SetupRequiredError, AuthenticationError,
    GlobalInfrastructureError, RequestBlockedError, PermissionDeniedError, VersionMismatchError
)
from ..constants import DEFAULT_PROFILE_NAME


def get_profile_manager_from_context(ctx: Optional[click.Context] = None) -> ProfileManager:
    """Get ProfileManager for the requested profile, else the ACTIVE one, else the default.

    An explicit --profile wins; otherwise the profile `profile switch` selected is used. Falling
    straight back to the literal default made `profile switch` a no-op, so a command ran against
    whichever deployment `default` happened to point at while reporting success.
    """
    if ctx and ctx.obj and ctx.obj.get('profile_name'):
        profile_name = ctx.obj['profile_name']
    else:
        profile_name = read_active_profile_name()

    return ProfileManager(profile_name)


def invoked_from_another_command(ctx: Optional[click.Context] = None) -> bool:
    """True when this command is running under another command's `ctx.invoke()`.

    Transfer commands exit non-zero when a transfer did not fully apply, so a CI step can tell a
    partial copy from a complete one. Several of them are also called programmatically -- the
    `industry` commands invoke `file upload` and `assets export`, read `overall_success` off the
    returned result, and decide for themselves how to proceed -- and setting the process exit code
    is not this command's business on that path (Rule 16).

    Click gives an invoked command a context whose parent is the CALLING command's context, so an
    ancestor that is a plain Command rather than a Group means another command is driving. From the
    command line every ancestor is a Group.
    """
    if ctx is None:
        return False
    parent = ctx.parent
    while parent is not None:
        if not isinstance(parent.command, click.Group):
            return True
        parent = parent.parent
    return False


def requires_setup_and_auth(func):
    """
    Enhanced decorator that handles all common global validations.
    
    This decorator performs:
    1. Setup validation (raises SetupRequiredError if not configured)
    2. Configuration logging in verbose mode
    3. Command start/stop logging with timing

    This replaces the need for individual commands to check setup and handle
    global infrastructure concerns.

    It refuses a command when the API version stored in the profile (written by `setup` and
    `auth login`) is older than MINIMUM_API_VERSION; that costs no request.

    It performs NO per-command API availability pre-flight: that would cost a round trip on every
    invocation. The misconfiguration such a check used to catch — a stored API base URL missing its
    API Gateway stage — is caught where it is created, by `validate_api_gateway_reachable()` in
    `commands/setup.py`. The legacy `requires_api_access` decorator below still performs the check for
    the commands that use it.

    Raises:
        SetupRequiredError: If profile is not configured
    """
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        # Import logging utilities
        from .logging import (
            log_config_info, log_command_start, log_command_end,
            log_debug, redact_to_text, _is_verbose_mode
        )
        
        # Capture start time for duration calculation
        start_time = time.time()
        command_name = func.__name__
        
        # Log command start with sanitized arguments
        try:
            log_command_start(command_name, kwargs)
        except Exception:
            # Don't fail if logging fails
            pass
        
        # Get context from args if available
        ctx = None
        for arg in args:
            if isinstance(arg, click.Context):
                ctx = arg
                break
        
        profile_manager = get_profile_manager_from_context(ctx)
        
        # Setup validation (global infrastructure concern)
        if not profile_manager.has_config():
            profile_name = profile_manager.profile_name
            raise SetupRequiredError(
                f"Setup required for profile '{profile_name}'. "
                f"Please run 'vamscli --profile {profile_name} setup <api-gateway-url>' first."
            )
        
        # Minimum API version, read from the version stored at setup / login (no request). A profile
        # with no stored version (set up by an older CLI) or an unreadable one is never blocked.
        try:
            stored_api_version = profile_manager.load_config().get('api_version')
        except Exception:
            stored_api_version = None
        if stored_api_version and api_version_is_too_old(stored_api_version):
            raise VersionMismatchError(api_version_too_old_message(stored_api_version, profile_manager.profile_name))

        # API availability check (global infrastructure concern)
        try:
            # Load configuration
            config = profile_manager.load_config()
            
            # Log configuration in verbose mode (wrapped in try/catch)
            try:
                if _is_verbose_mode():
                    log_config_info(config)
                    click.echo(f"\n📋 Using profile: {profile_manager.profile_name}", err=True)
                    click.echo(f"📋 API Gateway: {config.get('api_gateway_url', 'Unknown')}", err=True)
                    click.echo(f"📋 CLI Version: {config.get('cli_version', 'Unknown')}\n", err=True)
            except Exception:
                # Don't fail if logging fails
                pass
            
            # No per-command API availability pre-flight. It costs a round trip on every invocation,
            # and the misconfiguration it used to catch — a stored API base URL missing its API Gateway
            # stage — is now caught where it is created, by `validate_api_gateway_reachable()` in
            # `commands/setup.py`. A bare `Forbidden` from any later call also carries a hint naming the
            # stage as the likely cause.
        except Exception:
            # If we can't check availability or load config, continue with the command
            # This prevents the availability check from blocking legitimate operations
            pass
        
        # Suppress retry console output in JSON mode
        if kwargs.get('json_output'):
            try:
                from .retry_config import get_retry_config
                get_retry_config().suppress_console_output = True
            except Exception:
                pass

        # Execute the wrapped function and log completion
        try:
            result = func(*args, **kwargs)
            
            # Log successful completion with result
            duration = time.time() - start_time
            try:
                log_command_end(command_name, True, duration)
                # Log result (truncate if too large). Every decorated command's return value passes
                # through here, and ~45 of them return the API response body verbatim — including
                # download responses whose presigned Amazon S3 URLs are bearer credentials — so the
                # result is redacted before it reaches the rotating log file (Rule 10).
                result_str = redact_to_text(result)
                if len(result_str) > 1000:
                    log_debug(f"Command '{command_name}' returned result (truncated): {result_str[:1000]}...")
                else:
                    log_debug(f"Command '{command_name}' returned result: {result_str}")
            except Exception:
                # Don't fail if logging fails
                pass
            
            return result
            
        except Exception:
            # Log failed completion
            duration = time.time() - start_time
            try:
                log_command_end(command_name, False, duration)
            except Exception:
                # Don't fail if logging fails
                pass
            
            # Re-raise the exception to be handled by global exception handler
            raise
    
    return wrapper


FEATURE_SWITCHES_UNREAD_MESSAGE = (
    "Could not read this environment's feature switches for the signed-in user. "
    "Sign in again with 'vamscli auth login', or ask an administrator to assign you a VAMS role."
)


def requires_feature(feature_name: str, error_message: str = None):
    """
    Decorator to require a specific feature switch to be enabled.
    
    Args:
        feature_name: Name of the feature switch to check
        error_message: Custom error message (optional), or a function of the profile manager that
            returns it
    
    Raises:
        click.ClickException: If the feature is not enabled, or if the profile holds no
            feature switches because the CLI could not read them at sign-in (for example
            `/secure-config` refused a user with no role)
    """
    def decorator(func):
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            # Get context from args if available
            ctx = None
            for arg in args:
                if isinstance(arg, click.Context):
                    ctx = arg
                    break
            
            profile_manager = get_profile_manager_from_context(ctx)
            
            # Check if feature is enabled
            if not profile_manager.has_feature_switch(feature_name):
                # Every deployment publishes at least its web and auth switches, so an empty or
                # missing record means the switches were never read, not that this one is off.
                switches = profile_manager.get_feature_switches_info()
                if not switches.get('has_feature_switches') or not switches.get('enabled'):
                    raise click.ClickException(FEATURE_SWITCHES_UNREAD_MESSAGE)
                if error_message is None:
                    default_message = f"Feature '{feature_name}' is not enabled for this environment."
                elif callable(error_message):
                    # A message that depends on what the sign-in recorded (the run-time bucket commands tell
                    # a deployment of an earlier version from one with the switch off).
                    default_message = error_message(profile_manager)
                else:
                    default_message = error_message
                raise click.ClickException(f"{default_message}\n{feature_switches_hint(profile_manager)}")
            
            return func(*args, **kwargs)
        
        return wrapper
    return decorator


def requires_api_access(func):
    """
    Legacy decorator for backward compatibility.
    
    This decorator maintains the old behavior where setup checks were not enforced
    at the decorator level, allowing commands to handle their own setup validation.
    This is kept for backward compatibility with existing commands and tests.
    
    For new commands, use @requires_setup_and_auth instead.
    """
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        # Get context from args if available
        ctx = None
        for arg in args:
            if isinstance(arg, click.Context):
                ctx = arg
                break
        
        profile_manager = get_profile_manager_from_context(ctx)
        
        # Skip API check if no configuration exists (setup command handles this)
        if not profile_manager.has_config():
            return func(*args, **kwargs)
        
        try:
            config = profile_manager.load_config()
            api_gateway_url = config.get('api_gateway_url')
            
            if api_gateway_url:
                api_client = APIClient(api_gateway_url, profile_manager)
                # Check API availability - this will raise APIUnavailableError if issues,
                # RequestBlockedError when the deployment's web ACL blocked the check, or
                # PermissionDeniedError when the API's authorizer refused it
                api_client.check_api_availability()
        
        except (APIUnavailableError, RequestBlockedError, PermissionDeniedError):
            # Re-raise API unavailable errors, web ACL blocks and authorizer denials
            raise
        except Exception:
            # If we can't check availability, continue with the command
            # This prevents the availability check from blocking legitimate operations
            pass
        
        return func(*args, **kwargs)
    
    return wrapper
