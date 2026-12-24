"""JSON output utilities for VamsCLI commands.

This module provides utilities to ensure pure JSON output when --json-output flag is used.
All commands with --json-output parameter should use these utilities to prevent
status messages and CLI formatting from polluting JSON output.
"""

import contextlib
import io
import json
import re
import sys
from typing import Any, Dict, Optional, Callable
import click

# Import logging for file-only logging (not console)
from .exceptions import error_type_name
from .logging import log_debug, log_info, log_warning, log_error, redact_to_text

# How many characters of a masked query value stay visible: enough to tell two keys apart.
_MASKED_KEY_VISIBLE_CHARS = 8


def mask_url_key(url: str, visible: int = _MASKED_KEY_VISIBLE_CHARS) -> str:
    """Return ``url`` with the value of its ``key`` query parameter shortened to a prefix.

    For human-readable output of URLs that carry an API key in the query string (the Amazon
    Location Service style URL). ``--json-output`` prints the stored value unchanged.
    """
    if not isinstance(url, str) or not url:
        return url
    return re.sub(
        r'([?&]key=)([^&#]*)',
        lambda match: match.group(1) + (
            match.group(2)[:visible] + '…' if len(match.group(2)) > visible else match.group(2)),
        url,
    )


def output_result(result: Any, json_output: bool, success_message: Optional[str] = None,
                 cli_formatter: Optional[Callable[[Any], str]] = None) -> None:
    """
    Output command result in JSON or CLI format.
    
    When json_output is True, outputs ONLY valid JSON to stdout.
    When json_output is False, outputs CLI-friendly formatted text.
    
    Args:
        result: The result data to output
        json_output: Whether to output as JSON (True) or CLI format (False)
        success_message: Success message for CLI output (ignored in JSON mode)
        cli_formatter: Optional function to format CLI output (ignored in JSON mode)
    
    Examples:
        # Simple JSON/CLI output
        output_result(result, json_output)
        
        # With success message for CLI
        output_result(result, json_output, success_message="✓ Operation successful!")
        
        # With custom CLI formatter
        output_result(
            result, 
            json_output,
            success_message="✓ Asset created!",
            cli_formatter=lambda r: f"Asset ID: {r.get('assetId')}"
        )
    """
    # Log to file (not console - console output handled below).
    # The result is redacted first: this helper receives every command's response, including the
    # one-time plaintext API key from `api-key create` and the token set from `auth login`. The log
    # file is a rotating on-disk artifact, so an unredacted result would persist a live credential
    # long after the command that printed it once.
    try:
        result_str = redact_to_text(result)
        if len(result_str) > 1000:
            log_info(f"output_result: json_output={json_output}, result (truncated): {result_str[:1000]}...", False)
        else:
            log_info(f"output_result: json_output={json_output}, result: {result_str}", False)
        if success_message:
            log_info(f"output_result: success_message='{success_message}'", False)
    except Exception:
        # Don't fail if logging fails
        pass
    
    if json_output:
        # Pure JSON output only
        click.echo(json.dumps(result, indent=2))
    else:
        # CLI-friendly output
        if success_message:
            click.secho(success_message, fg='green', bold=True)
        
        if cli_formatter:
            formatted_output = cli_formatter(result)
            if formatted_output:
                click.echo(formatted_output)
        elif isinstance(result, dict):
            # Default formatting for dict results
            for key, value in result.items():
                if isinstance(value, (dict, list)):
                    click.echo(f"{key}: {json.dumps(value, indent=2)}")
                else:
                    click.echo(f"{key}: {value}")
        elif isinstance(result, list):
            # Default formatting for list results
            for item in result:
                click.echo(f"  - {item}")
        else:
            # Default formatting for other types
            click.echo(str(result))


def output_error(error: Exception, json_output: bool, 
                error_type: str = "Error", helpful_message: Optional[str] = None) -> None:
    """
    Output error in JSON or CLI format.
    
    When json_output is True, outputs error as JSON object to stdout and exits with code 1.
    This prevents duplicate error messages from Click's exception handling.
    When json_output is False, outputs styled error message to stderr.
    
    Args:
        error: The exception that occurred
        json_output: Whether to output as JSON (True) or CLI format (False)
        error_type: Type of error for CLI display (ignored in JSON mode)
        helpful_message: Additional helpful message for CLI output (ignored in JSON mode)
    
    Examples:
        # Simple error output
        output_error(e, json_output)
        
        # With error type and helpful message for CLI
        output_error(
            e,
            json_output,
            error_type="Asset Not Found",
            helpful_message="Use 'vamscli assets list' to see available assets."
        )
    
    Note:
        In JSON mode, this function calls sys.exit(1) after outputting the error JSON.
        This ensures pure JSON output without any trailing text from Click's exception handling.
        Commands should still include 'raise click.ClickException(str(e))' after calling
        this function, but it will only execute in CLI mode (not JSON mode).
    """
    # Log to file (not console - console output handled below)
    try:
        log_error(f"output_error: json_output={json_output}, error_type='{error_type}', error='{error}', helpful_message='{helpful_message}'")
    except Exception:
        # Don't fail if logging fails
        pass
    
    if json_output:
        # Pure JSON error output
        error_data = {
            "error": str(error),
            "error_type": error_type_name(error)
        }
        # Machine-readable fields an exception names of its own; they never replace the two above.
        fields = getattr(error, "json_fields", None)
        if isinstance(fields, dict):
            for key, value in fields.items():
                error_data.setdefault(key, value)
        click.echo(json.dumps(error_data, indent=2))
        
        # Exit immediately in JSON mode to prevent Click from adding duplicate text
        # This ensures pure JSON output as required by Rule 17
        sys.exit(1)
    else:
        # CLI-friendly error output to stderr
        click.secho(f"✗ {error_type}: {error}", fg='red', bold=True, err=True)
        if helpful_message:
            click.echo(helpful_message, err=True)


class NestedCommandError(Exception):
    """A nested command failure that the caller requested to handle locally."""

    def __init__(self, error_data: Dict[str, Any]):
        super().__init__(error_data['error'])
        self.error_type = error_data.get('error_type', 'CommandError')


def invoke_nested_command(ctx: click.Context, json_output: bool, command: click.Command,
                          *, error_fields: Optional[Dict[str, Any]] = None,
                          raise_on_error: bool = False, **params) -> Any:
    """
    Run another command from inside a command and return its result.

    The nested command runs with json_output=True and its stdout captured, so nothing it prints
    reaches this command's output, and stdout is restored on every path. When it fails through
    output_error() (its error document, then sys.exit(1)), that failure is passed on: the error
    document is written to stdout in JSON mode, or its message to stderr in CLI mode, and the exit
    is re-raised, so the command ends with the nested command's error and exit code. Any other
    exception propagates unchanged.

    Args:
        ctx: Click context of the running command
        json_output: Whether the running command is in JSON mode
        command: The Click command to run
        error_fields: Fields added to a passed-on error document (existing keys are kept)
        raise_on_error: Raise NestedCommandError instead of printing and exiting on failure
        **params: The nested command's parameters, without json_output
    """
    captured = io.StringIO()
    try:
        with contextlib.redirect_stdout(captured):
            return ctx.invoke(command, **params, json_output=True)
    except SystemExit as exit_signal:
        if exit_signal.code:
            try:
                error_data = json.loads(captured.getvalue())
            except ValueError:
                error_data = None
            if not isinstance(error_data, dict) or 'error' not in error_data:
                error_data = {"error": f"'{command.name}' failed", "error_type": "CommandError"}
            if raise_on_error:
                raise NestedCommandError(error_data) from exit_signal
            for key, value in (error_fields or {}).items():
                error_data.setdefault(key, value)
            if json_output:
                click.echo(json.dumps(error_data, indent=2))
            else:
                click.secho(f"✗ {error_data.get('error_type', 'Error')}: {error_data['error']}",
                            fg='red', bold=True, err=True)
        raise


def output_status(message: str, json_output: bool) -> None:
    """
    Output status message only in CLI mode.
    
    When json_output is True, this function does nothing (no output).
    When json_output is False, outputs the status message.
    
    This ensures status messages don't pollute JSON output.
    
    Args:
        message: Status message to display
        json_output: Whether JSON output is enabled (suppresses message if True)
    
    Examples:
        # Status message that only appears in CLI mode
        output_status("Processing request...", json_output)
        output_status("Retrieving databases...", json_output)
        output_status(f"Creating asset '{asset_id}'...", json_output)
    """
    # Log to file (not console - console output handled below)
    try:
        log_info(f"output_status: json_output={json_output}, message='{message}'", False)
    except Exception:
        # Don't fail if logging fails
        pass
    
    if not json_output:
        click.echo(message)


def output_warning(message: str, json_output: bool) -> None:
    """
    Output warning message only in CLI mode.
    
    When json_output is True, this function does nothing (no output).
    When json_output is False, outputs the warning message in yellow.
    
    Args:
        message: Warning message to display
        json_output: Whether JSON output is enabled (suppresses message if True)
    
    Examples:
        output_warning("⚠️  This action cannot be undone!", json_output)
        output_warning("Database must not contain active assets.", json_output)
    """
    # Log to file (not console - console output handled below)
    try:
        log_warning(f"output_warning: json_output={json_output}, message='{message}'", False)
    except Exception:
        # Don't fail if logging fails
        pass
    
    if not json_output:
        click.secho(message, fg='yellow', bold=True)


def output_info(message: str, json_output: bool) -> None:
    """
    Output informational message only in CLI mode.
    
    When json_output is True, this function does nothing (no output).
    When json_output is False, outputs the informational message in cyan.
    
    Args:
        message: Informational message to display
        json_output: Whether JSON output is enabled (suppresses message if True)
    
    Examples:
        output_info("Use --help for more information.", json_output)
        output_info("Pagination available with --starting-token.", json_output)
    """
    # Log to file (not console - console output handled below)
    try:
        log_debug(f"output_info: json_output={json_output}, message='{message}'")
    except Exception:
        # Don't fail if logging fails
        pass
    
    if not json_output:
        click.secho(message, fg='cyan')
