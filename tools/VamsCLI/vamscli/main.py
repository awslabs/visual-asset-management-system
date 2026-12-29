"""Main CLI entry point for VamsCLI."""

import json
import sys
from typing import Optional

import click

from .commands.setup import setup
from .commands.auth import auth
from .commands.assets import assets
from .commands.asset_version import asset_version
from .commands.asset_links import asset_links
from .commands.file import file
from .commands.profile import profile
from .commands.database import database
from .commands.bucket import bucket
from .commands.tag import tag
from .commands.tag_type import tag_type
from .commands.metadata import metadata
from .commands.metadata_schema import metadata_schema
from .commands.comment import comment
from .commands.subscription import subscription
from .commands.features import features
from .commands.search import search
from .commands.sync import sync
from .commands.workflow import workflow
from .commands.pipeline import pipeline
from .commands.execution import execution
from .commands.industry import industry
from .commands.user import user
from .commands.roleUserConstraints import role
from .commands.apiKey import api_key
from .commands.zip_download import zip_download
from .commands.favorites import favorites
from .commands.usage_metrics import asset_metrics, file_metrics
from .commands.compliance import compliance
from .commands.audit import audit
from .commands.addon import ADDON_COMMANDS
from .commands.custom import CUSTOM_COMMANDS
from .utils.profile import ProfileManager
from .utils.exceptions import SetupRequiredError
from .utils.global_exceptions import handle_global_exceptions
from .constants import DEFAULT_PROFILE_NAME
from .version import get_version
from .utils.logging import initialize_logging, set_context


# Root-group options that take a value; the value is skipped when reading the command from argv.
_ROOT_OPTIONS_WITH_VALUE = ('--profile',)

# Top-level commands that run without a configured profile: configuring one, inspecting the
# version, and listing or switching profiles (the commands needed to recover from a missing setup).
_SETUP_EXEMPT_COMMANDS = ('setup', 'version', 'profile')


def invoked_command(argv) -> Optional[str]:
    """The top-level command named on the command line, or None for a bare invocation.

    Root options come before the command, so every leading token that starts with '-' is
    skipped, together with the value of an option that takes one (``--profile <name>``).
    """
    tokens = iter(argv[1:])
    for token in tokens:
        if token in _ROOT_OPTIONS_WITH_VALUE:
            next(tokens, None)
            continue
        if token.startswith('-'):
            continue
        return token
    return None


def check_setup_required(ctx: click.Context, param: click.Parameter, value: Optional[str]) -> Optional[str]:
    """Check if setup is required before running commands."""
    # Skip setup check if we're in a test environment
    if 'pytest' in sys.modules:
        return value

    # Skip setup check for the commands that work without a configured profile (`setup` itself,
    # `version`, and the `profile` group). The command is read off argv, so a profile NAMED
    # `setup` does not exempt the command that follows it.
    if invoked_command(sys.argv) in _SETUP_EXEMPT_COMMANDS:
        return value
    
    # Allow help commands and version commands without setup check
    if (ctx.info_name in ['setup', 'version', 'help'] or 
        ctx.get_parameter_source('help') == click.core.ParameterSource.COMMANDLINE or
        '--help' in sys.argv or '-h' in sys.argv or
        any(arg in ['--help', '-h'] for arg in sys.argv)):
        return value
    
    # Skip setup check for help commands on subcommands (more comprehensive check)
    for i, arg in enumerate(sys.argv):
        if arg in ['--help', '-h']:
            return value
    
    # Skip setup check for version commands
    if '--version' in sys.argv or ctx.info_name == 'version':
        return value
    
    # Requested profile, else the active one (never a blind fall back to the default).
    profile_name = DEFAULT_PROFILE_NAME
    if ctx.obj and ctx.obj.get('profile_name'):
        profile_name = ctx.obj['profile_name']
    else:
        from .utils.profile import read_active_profile_name
        profile_name = read_active_profile_name()

    profile_manager = ProfileManager(profile_name)
    if not profile_manager.has_config():
        raise SetupRequiredError(
            f"Setup required for profile '{profile_name}'. Please run 'vamscli --profile {profile_name} setup <api-gateway-url>' first."
        )
    
    return value


def handle_profile_option(ctx: click.Context, param: click.Parameter, value: Optional[str]) -> Optional[str]:
    """Handle global profile option.

    With no --profile, the profile `profile switch` selected is used. Defaulting to the literal
    default profile here made `profile switch` a no-op for every command: the default name was
    written into the context as though the caller had asked for it, so commands ran against
    whichever deployment `default` pointed at while reporting success.
    """
    if value is None:
        from .utils.profile import read_active_profile_name
        value = read_active_profile_name()

    # Validate profile name
    from .constants import validate_profile_name
    if not validate_profile_name(value):
        raise click.BadParameter(
            f"Invalid profile name '{value}'. Profile names must be 3-50 characters, "
            "alphanumeric with hyphens and underscores only."
        )
    
    # Ensure context object exists
    if ctx.obj is None:
        ctx.obj = {}
    ctx.obj['profile_name'] = value
    
    return value


@click.group(invoke_without_command=True)
@click.option('--version', is_flag=True, help='Show version information')
@click.option('--verbose', is_flag=True, help='Enable verbose output with detailed error information, API requests/responses, and timing')
@click.option('--profile',
              # No Click default: the callback resolves an omitted --profile to the ACTIVE profile.
              # Declaring a default here made Click pass 'default' rather than None, so the callback
              # could not tell "not supplied" from "explicitly asked for the default profile" and
              # `profile switch` was ignored by every command.
              default=None,
              callback=handle_profile_option,
              expose_value=False,
              help='Profile name to use (default: the active profile set by `profile switch`)')
@click.option('--setup-check', is_flag=True, hidden=True, callback=check_setup_required, expose_value=False, is_eager=False)
@click.pass_context
@handle_global_exceptions()
def cli(ctx: click.Context, version: bool, verbose: bool):
    """
    VamsCLI - Command Line Interface for Visual Asset Management System (VAMS).
    
    VamsCLI provides a command-line interface to interact with your VAMS deployment
    running on AWS. It supports authentication, configuration management, and API
    operations.
    
    Getting Started:
    1. Run 'vamscli setup <api-gateway-url>' to configure the CLI
    2. Run 'vamscli auth login -u <username>' to authenticate
    3. Use 'vamscli --help' to see available commands
    
    Examples:
        vamscli setup https://api.example.com
        vamscli auth login -u john.doe@example.com
        vamscli auth status
        vamscli --verbose assets list  # Run with verbose output
    """
    # Initialize logging system (wrapped in try/catch to prevent logging failures from breaking CLI)
    try:
        initialize_logging(verbose)
        
        # Set profile context for logging
        profile_name = ctx.obj.get('profile_name', DEFAULT_PROFILE_NAME) if ctx.obj else DEFAULT_PROFILE_NAME
        set_context(profile_name=profile_name)
    except Exception:
        # Don't fail if logging initialization fails
        pass
    
    # Store verbose flag in context for all commands
    if ctx.obj is None:
        ctx.obj = {}
    ctx.obj['verbose'] = verbose
    
    if version:
        click.echo(f"VamsCLI version {get_version()}")
        return
    
    if ctx.invoked_subcommand is None:
        click.echo(ctx.get_help())


# Add commands to the CLI group
cli.add_command(setup)
cli.add_command(auth)
cli.add_command(assets)
cli.add_command(asset_version)
cli.add_command(asset_links)
cli.add_command(file)
cli.add_command(profile)
cli.add_command(database)
cli.add_command(bucket)
cli.add_command(tag)
cli.add_command(tag_type)
cli.add_command(metadata)
cli.add_command(metadata_schema)
cli.add_command(comment)
cli.add_command(subscription)
cli.add_command(features)
cli.add_command(search)
cli.add_command(sync)
cli.add_command(workflow)
cli.add_command(pipeline)
cli.add_command(execution)
cli.add_command(industry)
cli.add_command(user)
cli.add_command(role)
cli.add_command(api_key)
cli.add_command(zip_download)
cli.add_command(compliance)
cli.add_command(audit)
cli.add_command(favorites)
# Usage metrics read commands live in their own module and join the groups they belong to.
assets.add_command(asset_metrics)
file.add_command(file_metrics)


@cli.command()
def version():
    """Show version information."""
    click.echo(f"VamsCLI version {get_version()}")


# Commands the optional add-ons add (commands/addon/__init__.py). Registered after every core
# command and before the custom commands, so a name that is already taken is refused rather than
# replacing the command that holds it.
for addon_command in ADDON_COMMANDS:
    if addon_command.name in cli.commands:
        raise RuntimeError(
            f"vamscli: add-on command '{addon_command.name}' (vamscli/commands/addon) has the "
            "name of a command that is already registered; core commands take precedence, so "
            "rename the add-on command"
        )
    cli.add_command(addon_command)


# Commands a fork adds (commands/custom/__init__.py, shipped empty). Registered after every core
# command so a name that is already taken is refused rather than replacing the core command.
for custom_command in CUSTOM_COMMANDS:
    if custom_command.name in cli.commands:
        raise RuntimeError(
            f"vamscli: custom command '{custom_command.name}' (vamscli/commands/custom) has the "
            "name of a command that is already registered; core commands take precedence, so "
            "rename the custom command"
        )
    cli.add_command(custom_command)


def _use_utf8_output():
    """Emit UTF-8 on stdout/stderr regardless of the ambient locale.

    Python picks the encoding for stdout from the locale whenever stdout is not a console, which on a
    default Windows install is the ANSI code page (cp1252). The CLI's human-readable output uses box
    glyphs, check marks and status dots throughout, none of which exist in cp1252, so redirecting or
    piping a command raised UnicodeEncodeError and printed a codec error instead of the output —
    `vamscli profile list > profiles.txt` produced a single line naming a charmap failure. Scripting,
    logging and CI all redirect, so this affected exactly the non-interactive uses.

    `errors="replace"` is the second layer: a stream that genuinely cannot represent a character
    substitutes it rather than turning a working command into a failed one. Setting the encoding at the
    entry point covers every command at once; the alternative, removing the characters, has to be
    repeated for each of the several hundred occurrences and holds only until the next one is added.

    A stream that has been replaced by something without `reconfigure` (a StringIO under Click's test
    runner, for instance) is left alone.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            # A detached or already-closed stream cannot be reconfigured. Output encoding is not worth
            # failing the invocation over.
            pass


@handle_global_exceptions()
def main():
    """Main entry point for the CLI.

    Click reports a bad or missing option by printing usage text and exiting, which happens before any
    command body runs — so `--json-output` would otherwise be answered with plain text and break a
    caller that parses stdout. Catching UsageError here keeps the contract total: every invocation
    carrying the flag emits JSON and nothing else, whatever the failure.
    """
    _use_utf8_output()
    try:
        cli(standalone_mode=False)
    except click.UsageError as e:
        if '--json-output' in sys.argv:
            payload = {
                'error': e.format_message(),
                'error_type': 'UsageError',
            }
            # The command path helps a caller tell which subcommand rejected the arguments.
            if e.ctx is not None:
                payload['command'] = e.ctx.command_path
            click.echo(json.dumps(payload, indent=2))
            sys.exit(e.exit_code)
        e.show()
        sys.exit(e.exit_code)
    except click.ClickException as e:
        if '--json-output' in sys.argv:
            click.echo(json.dumps({'error': e.format_message(),
                                   'error_type': type(e).__name__}, indent=2))
            sys.exit(e.exit_code)
        e.show()
        sys.exit(e.exit_code)
    except click.exceptions.Abort:
        # Ctrl-C, or a prompt the user declined. Click converts the interrupt into `Abort` and, under
        # standalone_mode=False, re-raises it here having printed nothing but a blank line — so this
        # is the only place the --json-output contract can be honoured. Without it the consumer's
        # json.loads() fails on empty input instead of reading a structured cancellation.
        if '--json-output' in sys.argv:
            click.echo(json.dumps({'error': 'Operation cancelled by user',
                                   'error_type': 'Aborted'}, indent=2))
        else:
            click.echo("Operation cancelled by user.", err=True)
        sys.exit(1)


if __name__ == '__main__':
    main()