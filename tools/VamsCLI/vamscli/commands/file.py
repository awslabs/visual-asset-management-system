"""File management commands for VamsCLI."""

import asyncio
import json
import sys
import time
from pathlib import Path
from typing import List, Optional

import click

from ..utils.decorators import (
    requires_setup_and_auth, get_profile_manager_from_context, invoked_from_another_command
)
from ..utils.json_output import output_status, output_result, output_error
from ..utils.logging import log_debug
from ..utils.exceptions import (
    VamsCLIError, InvalidFileError, FileTooLargeError, PreviewFileError,
    UploadSequenceError, FileUploadError, FileNotFoundError, FileOperationError,
    InvalidPathError, FilePermissionError, FileAlreadyExistsError, 
    FileArchivedError, InvalidVersionError, AssetNotFoundError, InvalidAssetDataError,
    DatabaseNotFoundError, APIError, UploadStatusNotFoundError, GlobalInfrastructureError,
    UploadSessionError, UploadSessionsRefusedError
)
from ..utils.upload_session_cli import (
    build_options as build_session_options, common_local_root, find_journal, format_resume_lines,
    resume_hint, run_session_adopt, run_session_new, run_session_resume,
)
from ..utils.upload_session_manager import session_uploads_available
from ..utils.file_processor import (
    FileInfo, collect_files_from_directory, collect_files_from_list,
    create_upload_sequences, validate_file_for_upload, 
    validate_preview_files_have_base_files, get_upload_summary, format_file_size
)
from ..utils.upload_manager import UploadManager, UploadProgress, failed_file_reasons, format_duration
from ..utils.api_client import APIClient
from ..utils.profile import ProfileManager
from ..constants import (
    DEFAULT_PARALLEL_UPLOADS, DEFAULT_RETRY_ATTEMPTS, DEFAULT_ASYNC_INGESTION_TIMEOUT_SECONDS,
    UPLOAD_SESSION_JOURNAL_DIR_NAME,
)
from ..utils.upload_journal import valid_session_id


NOTICE_PATHS_SHOWN = 20


def format_notice_lines(notices):
    """Text lines for the server's per-file notices: one summary per folder name, then the paths."""
    reserved = [n for n in notices if n.get("code") == "reservedFolderNotIndexed"]
    if not reserved:
        return []
    names = sorted({n.get("segment", "") for n in reserved if n.get("segment")})
    count = len(reserved)
    lines = ["\nNotices:",
             f"  {count} {'file is' if count == 1 else 'files are'} in folders named {' / '.join(names)} "
             "(reserved for system data). They are stored but are not indexed, searchable or started by "
             "workflow triggers automatically."]
    for notice in reserved[:NOTICE_PATHS_SHOWN]:
        lines.append(f"  - {notice.get('relative_key', '')}")
    if count > NOTICE_PATHS_SHOWN:
        lines.append(f"  ... and {count - NOTICE_PATHS_SHOWN} more (use --json-output for the full list)")
    return lines


class ProgressDisplay:
    """Display upload progress in the terminal."""

    def __init__(self, hide_progress: bool = False, json_output: bool = False, total_sequences: int = 1):
        self.hide_progress = hide_progress or json_output  # Suppress progress in JSON mode
        self.json_output = json_output
        self.total_sequences = total_sequences
        self.last_update = 0
        self.update_interval = 0.5  # Update every 500ms
        self._lines_printed = 0

    def update(self, progress: UploadProgress):
        """Update the progress display."""
        if self.hide_progress:
            return

        current_time = time.time()
        if current_time - self.last_update < self.update_interval:
            return

        self.last_update = current_time

        # Clear only the lines we actually printed last time
        if self._lines_printed > 0:
            click.echo('\033[2K\033[1A' * self._lines_printed, nl=False)
            click.echo('\033[2K', nl=False)

        lines_count = 0

        # Sequence status (if multiple sequences)
        if self.total_sequences > 1:
            initialized = progress.initialized_sequences
            uploaded = progress.uploaded_sequences
            completed = progress.completed_sequences
            click.echo(f"Sequences: {initialized} initialized, {uploaded} uploaded, {completed} completed, {self.total_sequences} total")
            lines_count += 1

        # Overall progress
        overall_pct = progress.overall_progress
        completed_size_str = format_file_size(progress.completed_size)
        total_size_str = format_file_size(progress.total_size)

        # Progress bar
        bar_width = 40
        filled = int(bar_width * overall_pct / 100)
        bar = '█' * filled + '░' * (bar_width - filled)

        click.echo(f"Overall Progress: [{bar}] {overall_pct:.1f}% ({completed_size_str}/{total_size_str})")
        lines_count += 1

        # Speed and ETA
        speed_str = format_file_size(int(progress.upload_speed)) + "/s"
        eta = progress.estimated_time_remaining
        eta_str = format_duration(eta) if eta else "calculating..."

        # Show throttling message if detected
        throttle_msg = ""
        if hasattr(progress, 'is_throttled') and progress.is_throttled:
            retry_count = getattr(progress, 'throttle_retry_count', 0)
            throttle_msg = f" | Throttled (retry {retry_count}, 60s backoff)"

        click.echo(f"Speed: {speed_str} | Active: {progress.active_uploads} | ETA: {eta_str}{throttle_msg}")
        lines_count += 1

        # File progress - show actively uploading files first, then pending
        # Sort by status priority: uploading > pending > completed > failed
        status_priority = {"uploading": 0, "pending": 1, "completed": 2, "failed": 3}
        sorted_files = sorted(
            progress.file_progress.items(),
            key=lambda x: (status_priority.get(x[1]["status"], 4), x[0])
        )

        files_shown = 0
        for file_key, file_progress in sorted_files:
            if files_shown >= 5:
                remaining = len(progress.file_progress) - files_shown
                if remaining > 0:
                    click.echo(f"... and {remaining} more files")
                    lines_count += 1
                break

            file_pct = (file_progress["completed_size"] / file_progress["total_size"]) * 100 if file_progress["total_size"] > 0 else 0
            status_icon = {
                "pending": "⏳",
                "uploading": "⬆️",
                "completed": "✅",
                "failed": "❌"
            }.get(file_progress["status"], "❓")

            # Truncate long filenames
            display_name = file_key
            if len(display_name) > 50:
                display_name = "..." + display_name[-47:]

            click.echo(f"  {status_icon} {display_name}: {file_pct:.1f}%")
            files_shown += 1
            lines_count += 1

        self._lines_printed = lines_count


def parse_json_input(json_input: str) -> dict:
    """Parse JSON input from string or file."""
    # Handle None, empty string, or Click Sentinel objects
    if not json_input or (hasattr(json_input, '__class__') and 'Sentinel' in json_input.__class__.__name__):
        return {}
        
    # Check if it's a file path
    if json_input.startswith('@'):
        file_path = Path(json_input[1:])
        if not file_path.exists():
            raise click.ClickException(f"JSON input file not found: {file_path}")
        try:
            with open(file_path, 'r') as f:
                return json.load(f)
        except json.JSONDecodeError as e:
            raise click.ClickException(f"Invalid JSON in file {file_path}: {e}")
    else:
        # Direct JSON string
        try:
            return json.loads(json_input)
        except json.JSONDecodeError as e:
            raise click.ClickException(f"Invalid JSON input: {e}")


def validate_upload_args(database_id: str, asset_id: str, files_or_directory: tuple,
                        directory: str, asset_preview: bool, recursive: bool) -> tuple:
    """Validate and normalize upload arguments."""
    # Validate required arguments
    if not database_id:
        raise click.ClickException("Database ID is required (-d/--database)")
    if not asset_id:
        raise click.ClickException("Asset ID is required (-a/--asset)")
    
    # Determine file source
    if directory:
        if files_or_directory:
            raise click.ClickException("Cannot specify both directory and file arguments")
        file_source = ("directory", directory)
    elif files_or_directory:
        if len(files_or_directory) == 1 and Path(files_or_directory[0]).is_dir():
            file_source = ("directory", files_or_directory[0])
        else:
            file_source = ("files", list(files_or_directory))
    else:
        raise click.ClickException("Must specify files or directory to upload")
    
    # Validate asset preview constraints
    if asset_preview:
        if file_source[0] == "directory":
            raise click.ClickException("Asset preview uploads do not support directory uploads")
        if len(file_source[1]) > 1:
            raise click.ClickException("Asset preview uploads support only a single file")
        if recursive:
            raise click.ClickException("Recursive option not applicable for asset preview uploads")
    
    return file_source


@click.group()
def file():
    """File management commands."""
    pass


# Upload status of an upload whose files over 1 GiB are ingested asynchronously (GET /uploads/{uploadId}).
ASYNC_STATUS_PROCESSING = "processing_async"
ASYNC_TERMINAL_STATUSES = ("completed", "completed_with_errors")
ASYNC_POLL_INTERVAL_SECONDS = 15


def async_ingestion_upload_ids(result) -> List[str]:
    """Upload ids of the completions that handed files to asynchronous ingestion, in order."""
    ids = []
    for seq_result in (result or {}).get("sequence_results", []) or []:
        completion = seq_result.get("completion_result") or {}
        upload_id = completion.get("uploadId")
        if completion.get("largeFileAsynchronousHandling") and upload_id and upload_id not in ids:
            ids.append(upload_id)
    return ids


def async_ingestion_entry(upload_id: str, status_body: dict) -> dict:
    """The CLI view of one upload's status response."""
    return {
        "upload_id": upload_id,
        "status": status_body.get("status", ""),
        "files": [{"relative_key": f.get("relativeKey", ""), "status": f.get("status", ""),
                   "error": f.get("error", "")}
                  for f in status_body.get("asyncFiles", []) or []],
    }


def wait_for_async_ingestion(api_client, database_id: str, asset_id: str, upload_ids: List[str],
                             timeout_seconds: int, sleep=time.sleep, clock=time.monotonic) -> List[dict]:
    """Poll each upload's status until it is completed or completed_with_errors, or the timeout
    passes (an upload still processing is marked timed_out). An upload whose status cannot be read
    (not found, for example a deployment without the status route, or an invalid request) is
    reported with status 'unknown' at once. Any other failure (a 5xx or a network error) is
    transient: the upload is polled again on the next round, until the timeout. A global error
    (throttling past the retries, a sign-in that stopped working, a denial, a web ACL block) ends
    the wait: the files are already uploaded, so each upload not yet settled is reported 'unknown'
    with the error and the command to check it later, and the caller still prints the result."""
    deadline = clock() + max(0, int(timeout_seconds or 0))
    entries = {}
    pending = list(upload_ids)
    while True:
        for upload_id in list(pending):
            try:
                body = api_client.get_upload_status(database_id, asset_id, upload_id)
            except GlobalInfrastructureError as e:
                log_debug(f"Upload status of {upload_id} could not be read, stopping the wait: {e}")
                for unsettled in pending:
                    entries[unsettled] = {
                        "upload_id": unsettled, "status": "unknown", "files": [],
                        "error": f"{type(e).__name__}: {e}",
                        "check_command": f"vamscli file upload-status -d {database_id} -a {asset_id} -u {unsettled}",
                    }
                return [entries[uid] for uid in upload_ids]
            except (UploadStatusNotFoundError, InvalidAssetDataError) as e:
                log_debug(f"Upload status of {upload_id} is not available: {e}")
                entries[upload_id] = {"upload_id": upload_id, "status": "unknown", "files": [],
                                      "error": str(e)}
                pending.remove(upload_id)
                continue
            except APIError as e:
                log_debug(f"Upload status of {upload_id} could not be read, retrying: {e}")
                # Keep the last status read; with none yet, report unknown if the wait times out.
                entries.setdefault(upload_id, {"upload_id": upload_id, "status": "unknown",
                                               "files": [], "error": str(e)})
                continue
            entries[upload_id] = async_ingestion_entry(upload_id, body)
            if body.get("status") in ASYNC_TERMINAL_STATUSES:
                pending.remove(upload_id)
        if not pending or clock() >= deadline:
            break
        sleep(min(ASYNC_POLL_INTERVAL_SECONDS, max(0, deadline - clock())))
    for upload_id in pending:
        entries[upload_id]["timed_out"] = True
    return [entries[upload_id] for upload_id in upload_ids]


def apply_async_outcome(result: dict, waited: bool):
    """Count asynchronously ingested files that failed as failed files (the completion counted them
    as accepted), and with --wait-async treat a timed-out or unreadable wait as not successful."""
    entries = result.get("async_ingestion") or []
    failed = sum(1 for entry in entries for f in entry.get("files", []) if f.get("status") == "FAILED")
    if failed:
        result["failed_files"] = result.get("failed_files", 0) + failed
        result["successful_files"] = max(0, result.get("successful_files", 0) - failed)
        result["overall_success"] = False
    if waited and any(entry.get("timed_out") or entry.get("status") == "unknown" for entry in entries):
        result["overall_success"] = False


def format_async_ingestion_lines(entries: List[dict]) -> List[str]:
    """Human-readable lines for the asynchronously ingested files of an upload."""
    lines = []
    for entry in entries:
        lines.append(f"\nLarge files of upload {entry['upload_id']}: {entry.get('status', '')}"
                     + (" (timed out waiting)" if entry.get("timed_out") else ""))
        for f in entry.get("files", []):
            reason = f" - {f['error']}" if f.get("error") else ""
            lines.append(f"  {f.get('status', '')}: {f.get('relative_key', '')}{reason}")
        if entry.get("check_command"):
            lines.append(f"  Check later: {entry['check_command']}")
        if entry.get("error"):
            lines.append(f"  {entry['error']}")
    return lines


@file.command('upload-status')
@click.option('-d', '--database', 'database_id', required=True, help='Database ID')
@click.option('-a', '--asset', 'asset_id', required=True, help='Asset ID')
@click.option('-u', '--upload-id', 'upload_id', required=True,
              help='Upload ID (reported by file upload under async_ingestion)')
@click.option('--json-input', help='JSON input with all parameters')
@click.option('--json-output', is_flag=True, help='Output API response as JSON')
@click.pass_context
@requires_setup_and_auth
def upload_status(ctx: click.Context, database_id: str, asset_id: str, upload_id: str,
                  json_input: str, json_output: bool):
    """Show the status of an upload whose files over 1 GiB are ingested asynchronously.

    Each such file is PENDING, SUCCEEDED or FAILED (with a reason); the upload is processing_async
    until none is pending, then completed or completed_with_errors. Exits non-zero when a file
    failed. An upload whose files all landed at completion keeps no status (not found).

    Examples:
        vamscli file upload-status -d my-db -a my-asset -u y1234abcd-...
        vamscli file upload-status -d my-db -a my-asset -u y1234abcd-... --json-output
    """
    try:
        json_data = parse_json_input(json_input) if json_input else {}
        database_id = json_data.get('database_id', database_id)
        asset_id = json_data.get('asset_id', asset_id)
        upload_id = json_data.get('upload_id', upload_id)

        profile_manager = get_profile_manager_from_context(ctx)
        config = profile_manager.load_config()
        api_client = APIClient(config['api_gateway_url'], profile_manager)

        output_status(f"Retrieving the status of upload '{upload_id}'...", json_output)
        result = api_client.get_upload_status(database_id, asset_id, upload_id)

        def format_status(data):
            lines = [f"\nUpload: {data.get('uploadId', upload_id)}", f"Status: {data.get('status', '')}"]
            files = data.get('asyncFiles') or []
            if files:
                lines.append(f"\nLarge files ({len(files)}):")
                for f in files:
                    reason = f" - {f['error']}" if f.get('error') else ""
                    lines.append(f"  {f.get('status', '')}: {f.get('relativeKey', '')}{reason}")
            return '\n'.join(lines)

        output_result(result, json_output, success_message="✓ Upload status retrieved",
                      cli_formatter=format_status)

        if (any(f.get('status') == 'FAILED' for f in result.get('asyncFiles') or [])
                and not invoked_from_another_command(ctx)):
            sys.exit(1)
        return result

    except (APIError, InvalidAssetDataError) as e:
        output_error(e, json_output, error_type="Upload Status Error")
        raise click.ClickException(str(e))


@file.command()
@click.argument('files_or_directory', nargs=-1, type=click.Path(exists=True))
@click.option('-d', '--database', 'database_id', required=True, 
              help='Database ID (required)')
@click.option('-a', '--asset', 'asset_id', required=True,
              help='Asset ID (required)')
@click.option('--directory', type=click.Path(exists=True, file_okay=False, dir_okay=True),
              help='Directory to upload')
@click.option('--asset-preview', is_flag=True,
              help='Upload as asset preview (single file only; .png, .jpg, .jpeg, .svg, .gif, .webp or .bmp, '
                   'at most 5 MiB)')
@click.option('--asset-location', default='/',
              help='Folder path in the asset to upload into, with a leading "/" (default: "/")')
@click.option('--recursive', is_flag=True,
              help='Include subdirectories when uploading directory')
@click.option('--parallel-uploads', type=int, default=DEFAULT_PARALLEL_UPLOADS,
              help=f'Max parallel uploads (default: {DEFAULT_PARALLEL_UPLOADS})')
@click.option('--retry-attempts', type=int, default=DEFAULT_RETRY_ATTEMPTS,
              help=f'Retry attempts per part (default: {DEFAULT_RETRY_ATTEMPTS})')
@click.option('--force-skip', is_flag=True,
              help='Auto-skip failed parts after retries')
@click.option('--json-input', 
              help='JSON input with all parameters (file path with @ prefix or JSON string)')
@click.option('--json-output', is_flag=True,
              help='Output API response as JSON')
@click.option('--hide-progress', is_flag=True,
              help='Hide upload progress display')
@click.option('--wait-async', is_flag=True,
              help='Wait until files over 1 GiB, which are ingested asynchronously, have landed or failed')
@click.option('--async-timeout', type=int, default=DEFAULT_ASYNC_INGESTION_TIMEOUT_SECONDS,
              help=f'Seconds --wait-async waits (default: {DEFAULT_ASYNC_INGESTION_TIMEOUT_SECONDS}). With upload '
                   f'sessions it bounds the wait for the session to finish.')
@click.option('--resume', is_flag=True,
              help='Resume the unfinished upload session of this asset instead of starting a new upload. '
                   'Only the parts the server lacks are sent. Files and --directory are optional: the saved '
                   'local state names them.')
@click.option('--session-id', 'session_id', help='Upload session to resume (implies --resume)')
@click.option('--root', 'root_dir', type=click.Path(exists=True, file_okay=False, dir_okay=True),
              help='With --session-id: the local directory that holds the session\'s files at their relative keys. '
                   'Use it to continue a session this machine has no saved state for (started in the web app or '
                   'on another device)')
@click.option('--skip-missing', is_flag=True,
              help='With --session-id and --root: skip session files that are not under --root')
@click.option('--part-size', 'part_size',
              help='Part size for a new upload session, for example 64MiB (5 MiB to 5 GiB; the server raises it '
                   'for very large files)')
@click.option('--slow-network', is_flag=True,
              help='Use smaller parts, fewer parallel parts, more retries and longer timeouts')
@click.option('--restart-changed', is_flag=True,
              help='With --resume: upload files that changed since the session started in a new session, '
                   'instead of failing them')
@click.option('--verify', is_flag=True,
              help='Verify every part with a checksum (SHA-256 unless --verify-algorithm says otherwise); '
                   'a new upload session only')
@click.option('--verify-algorithm', 'verify_algorithm', type=click.Choice(['sha256', 'crc32c']),
              help='Checksum for --verify. crc32c needs the optional crc32c Python package. Implies --verify')
@click.pass_context
@requires_setup_and_auth
def upload(ctx: click.Context, files_or_directory, database_id, asset_id, directory, asset_preview,
           asset_location, recursive, parallel_uploads, retry_attempts, force_skip,
           json_input, json_output, hide_progress, wait_async, async_timeout,
           resume=False, session_id=None, root_dir=None, skip_missing=False, part_size=None, slow_network=False, restart_changed=False,
           verify=False, verify_algorithm=None):
    """Upload files to an asset.

    Exits non-zero when any file failed to upload, so a partial transfer is distinguishable from a
    complete one. The response still reports `overall_success`, `successful_files` and `failed_files`.

    Files over 1 GiB are ingested into the asset asynchronously after the upload completes. The
    result lists them under `async_ingestion` with each upload's status. With --wait-async the
    command waits for their outcome (up to --async-timeout seconds) and exits non-zero when one of
    them failed or the wait timed out. Without it, check later with `vamscli file upload-status`.
    """
    try:
        # Parse JSON input if provided
        json_data = parse_json_input(json_input) if json_input else {}
        
        if json_data:
            log_debug(f"Parsed JSON input with keys: {list(json_data.keys())}")
        
        # Override arguments with JSON data
        database_id = json_data.get('database_id', database_id)
        asset_id = json_data.get('asset_id', asset_id)
        asset_preview = json_data.get('asset_preview', asset_preview)
        asset_location = json_data.get('asset_location', asset_location)
        recursive = json_data.get('recursive', recursive)
        parallel_uploads = json_data.get('parallel_uploads', parallel_uploads)
        retry_attempts = json_data.get('retry_attempts', retry_attempts)
        force_skip = json_data.get('force_skip', force_skip)
        hide_progress = json_data.get('hide_progress', hide_progress)
        wait_async = json_data.get('wait_async', wait_async)
        async_timeout = json_data.get('async_timeout', async_timeout)
        resume = json_data.get('resume', resume)
        session_id = json_data.get('session_id', session_id)
        part_size = json_data.get('part_size', part_size)
        slow_network = json_data.get('slow_network', slow_network)
        restart_changed = json_data.get('restart_changed', restart_changed)
        verify = json_data.get('verify', verify)
        verify_algorithm = json_data.get('verify_algorithm', verify_algorithm)
        verify = bool(verify or verify_algorithm)

        # Handle files from JSON
        if 'files' in json_data:
            if files_or_directory or directory:
                raise click.ClickException("Cannot specify both JSON files and command line file arguments")
            files_or_directory = tuple(json_data['files'])
            log_debug(f"Using {len(files_or_directory)} files from JSON input")
        elif 'directory' in json_data:
            if files_or_directory or directory:
                raise click.ClickException("Cannot specify both JSON directory and command line arguments")
            directory = json_data['directory']
            log_debug(f"Using directory from JSON input: {directory}")
        
        # Auto-enable hide_progress when json_output is enabled
        if json_output:
            hide_progress = True
        
        # Setup/auth already validated by decorator
        profile_manager = get_profile_manager_from_context(ctx)
        config = profile_manager.load_config()
        api_gateway_url = config['api_gateway_url']
        log_debug(f"Initializing API client with gateway: {api_gateway_url}")
        api_client = APIClient(api_gateway_url, profile_manager)

        # Resumable upload sessions (#1528). A fresh upload uses a session when the deployment has them and
        # falls back to the one-shot flow otherwise; --resume and --session-id always need a session.
        resuming = bool(resume or session_id)
        session_options_used = bool(resuming or part_size or slow_network or restart_changed or verify)
        if session_options_used and asset_preview:
            raise click.UsageError("Upload sessions do not apply to --asset-preview uploads.")
        if restart_changed and not resuming:
            raise click.UsageError("--restart-changed needs --resume or --session-id.")
        session_result = None
        session_fallback = None
        progress_display = None
        session_options = None
        if session_options_used and not session_uploads_available(profile_manager):
            raise UploadSessionError(
                "Resumable upload sessions are not available for this deployment, so --resume, --session-id, "
                "--part-size, --slow-network, --restart-changed and --verify cannot be used. If it was enabled "
                "after you signed in, run 'vamscli auth login'.")
        if session_options_used or (not asset_preview and session_uploads_available(profile_manager)):
            session_options = build_session_options(
                parallel_uploads, retry_attempts, part_size, slow_network, verify, restart_changed,
                force_skip, async_timeout, json_output, hide_progress, verify_algorithm=verify_algorithm)
        if resuming:
            root_arg = root_dir or directory or (files_or_directory[0] if len(files_or_directory) == 1
                                                 and Path(files_or_directory[0]).is_dir() else None)
            if session_id and root_arg and not (Path(profile_manager.profile_dir) / UPLOAD_SESSION_JOURNAL_DIR_NAME
                                                 / f"{session_id}.jsonl").exists():
                if not valid_session_id(session_id):
                    raise click.UsageError("--session-id is not a valid upload session id.")
                output_status(f"Continuing upload session {session_id} from {root_arg}...", json_output or hide_progress)
                session_result = run_session_adopt(api_client, profile_manager, session_id, session_options,
                                                   root_arg, skip_missing, (database_id, asset_id))
            else:
                journal_state = find_journal(profile_manager, database_id, asset_id, session_id, root_arg)
                output_status(f"Resuming upload session {journal_state.session_id}...", json_output or hide_progress)
                session_result = run_session_resume(api_client, profile_manager, journal_state, session_options,
                                                    root_arg)

        if session_result is None:
            # Validate arguments
            log_debug(f"Validating upload arguments: database_id={database_id}, asset_id={asset_id}, asset_preview={asset_preview}")
            file_source = validate_upload_args(
                database_id, asset_id, files_or_directory, directory, 
                asset_preview, recursive
            )
            log_debug(f"File source validated: type={file_source[0]}, source={file_source[1] if file_source[0] == 'directory' else f'{len(file_source[1])} files'}")
        
            # Collect files
            output_status("Collecting files...", json_output or hide_progress)
            log_debug(f"Collecting files from {file_source[0]}: {file_source[1] if file_source[0] == 'directory' else 'file list'}")
            
            if file_source[0] == "directory":
                files = collect_files_from_directory(
                    Path(file_source[1]), recursive, asset_location
                )
                log_debug(f"Collected {len(files)} files from directory (recursive={recursive})")
            else:
                files = collect_files_from_list(file_source[1], asset_location)
                log_debug(f"Collected {len(files)} files from file list")
        
            # Validate files
            upload_type = "assetPreview" if asset_preview else "assetFile"
            log_debug(f"Validating {len(files)} files for upload type: {upload_type}")
        
            for file_info in files:
                validate_file_for_upload(file_info.local_path, upload_type, file_info.relative_key)
        
            log_debug(f"All {len(files)} files validated successfully")
        
            # NEW: Fetch database configuration for extension restrictions
            output_status("Checking database upload restrictions...", json_output or hide_progress)
            log_debug(f"Fetching database configuration for: {database_id}")
        
            try:
                database_config = api_client.get_database(database_id)
                log_debug(f"Database config retrieved: {database_config.get('databaseId')}")
            
                # Check for file extension restrictions
                restricted_extensions = database_config.get('restrictFileUploadsToExtensions', '')
            
                if restricted_extensions and restricted_extensions.strip():
                    log_debug(f"Database has file extension restrictions: {restricted_extensions}")
                    output_status(f"Validating file extensions against database restrictions...", json_output or hide_progress)
                
                    # Validate file extensions
                    from ..utils.file_processor import validate_file_extensions
                    validate_file_extensions(files, restricted_extensions, upload_type)
                
                    log_debug(f"All {len(files)} files passed extension validation")
                else:
                    log_debug("No file extension restrictions configured for this database")
                
            except DatabaseNotFoundError as e:
                output_error(e, json_output, error_type="Database Not Found")
                raise click.ClickException(str(e))
            except InvalidFileError as e:
                # Extension validation failed
                output_error(
                    e,
                    json_output,
                    error_type="File Extension Validation Error",
                    helpful_message=f"The database '{database_id}' restricts uploads to specific file types. "
                                   f"Please check the allowed extensions and try again."
                )
                raise click.ClickException(str(e))

            # A fresh upload through a session, when this deployment has them (never for a preview)
            if session_options is not None and not asset_preview:
                if not json_output and not hide_progress:
                    hint = resume_hint(profile_manager, database_id, asset_id)
                    if hint:
                        click.echo(hint, err=True)
                upload_root = (Path(file_source[1]) if file_source[0] == "directory"
                               else common_local_root(files))
                output_status("Starting upload session...", json_output or hide_progress)
                try:
                    session_result = run_session_new(api_client, profile_manager, files, database_id, asset_id,
                                                     session_options, upload_root)
                except UploadSessionsRefusedError as refused:
                    if session_options_used:
                        raise
                    # The role lacks the session routes, or there are none: upload in one shot, which
                    # cannot be resumed. A person is told once; JSON gets a field.
                    session_fallback = str(refused)
                    output_status("Upload sessions are not available to you here, so this upload uses the "
                                  "one-shot flow and cannot be resumed.", json_output or hide_progress)

        if session_result is None:
            # Create upload sequences with enhanced validation
            log_debug(f"Creating upload sequences from {len(files)} files")
            try:
                sequences = create_upload_sequences(files)
                summary = get_upload_summary(sequences)
                log_debug(f"Created {len(sequences)} upload sequences with {summary['total_parts']} total parts, {summary['total_size_formatted']} total size")
            except UploadSequenceError as e:
                # Provide helpful guidance for constraint violations
                error_msg = str(e)
                helpful_message = None
            
                # Only individual file part limit errors should occur now
                # (per-sequence limits are handled automatically by creating multiple sequences)
                if "requires" in error_msg and "parts" in error_msg:
                    from ..constants import MAX_PARTS_PER_FILE
                    helpful_message = f"Individual files cannot exceed {MAX_PARTS_PER_FILE} parts. Consider compressing very large files before upload."
            
                output_error(
                    e,
                    json_output,
                    error_type="Upload Validation Error",
                    helpful_message=helpful_message
                )
                raise click.ClickException(str(e))
        
            if not json_output and not hide_progress:
                click.echo(f"\nUpload Summary:")
                click.echo(f"  Files: {summary['total_files']} ({summary['regular_files']} regular, {summary['preview_files']} preview)")
                click.echo(f"  Total Size: {summary['total_size_formatted']}")
                click.echo(f"  Sequences: {summary['total_sequences']}")
                click.echo(f"  Parts: {summary['total_parts']}")
                click.echo(f"  Upload Type: {upload_type}")
            
                # Show helpful info for multi-sequence uploads
                if summary['total_sequences'] > 1:
                    click.echo(f"\n📋 Multi-sequence upload: Your files will be uploaded in {summary['total_sequences']} separate requests")
                    click.echo(f"   This is handled automatically.")
            
                # Show zero-byte file info if any
                zero_byte_files = [f for f in files if f.size == 0]
                if zero_byte_files:
                    click.echo(f"\n📄 Zero-byte files detected: {len(zero_byte_files)} files")
                    click.echo(f"   These will be created during upload completion.")
            
                click.echo()
        
            # Run upload
            log_debug(f"Starting upload manager with {parallel_uploads} parallel uploads, {retry_attempts} retry attempts, force_skip={force_skip}")
            progress_display = ProgressDisplay(hide_progress, json_output, total_sequences=len(sequences))

            async def run_upload():
            
                async with UploadManager(
                    api_client=api_client,
                    max_parallel=parallel_uploads,
                    max_retries=retry_attempts,
                    force_skip=force_skip,
                    progress_callback=progress_display.update
                ) as upload_manager:
                
                    return await upload_manager.upload_all_sequences(
                        sequences, database_id, asset_id, upload_type
                    )
        
            # Execute upload
            output_status("Starting upload...", json_output or hide_progress)
            log_debug("Executing async upload operation")
            
            result = asyncio.run(run_upload())
        
        else:
            result = session_result
        if session_fallback and isinstance(result, dict):
            result['upload_session_fallback'] = 'one-shot'
            result['upload_session_fallback_reason'] = session_fallback

        log_debug(f"Upload completed: {result['successful_files']}/{result['total_files']} files successful, duration={result.get('upload_duration', 0):.2f}s")
        
        # Create a clean, JSON-serializable result when json_output is enabled
        if json_output:
            # Extract only serializable data
            clean_result = {
                'overall_success': result.get('overall_success', False),
                'total_files': result.get('total_files', 0),
                'successful_files': result.get('successful_files', 0),
                'failed_files': result.get('failed_files', 0),
                'total_size': result.get('total_size', 0),
                'total_size_formatted': result.get('total_size_formatted', '0 B'),
                'upload_duration': result.get('upload_duration', 0),
                'average_speed': result.get('average_speed', 0),
                'average_speed_formatted': result.get('average_speed_formatted', '0 B/s')
            }
            
            # Upload session fields (additive)
            for extra_key in ('upload_session_id', 'session_status', 'resumable', 'resume_command',
                              'session_status_reason', 'failure_class', 'restarted_upload_session_id', 'session_note',
                              'upload_session_fallback', 'upload_session_fallback_reason', 'adopted_session',
                              'notices'):
                if extra_key in result:
                    clean_result[extra_key] = result[extra_key]

            # Add sequence results without progress objects
            if 'sequence_results' in result:
                clean_sequence_results = []
                for seq_result in result['sequence_results']:
                    clean_seq = {
                        'sequence_number': seq_result.get('sequence_id'),
                        'successful_files': seq_result.get('successful_files', 0),
                        'failed_files': seq_result.get('failed_files', [])
                    }
                    # Why each failed file was not stored (#1072), and the sequence's own error
                    # when the whole sequence failed (for example a 400 or 403 at initialization).
                    if seq_result.get('error'):
                        clean_seq['error'] = seq_result['error']
                    if seq_result.get('failed_file_errors'):
                        clean_seq['failed_file_errors'] = seq_result['failed_file_errors']
                    if 'completion_result' in seq_result:
                        clean_seq['completion_result'] = seq_result['completion_result']
                    clean_sequence_results.append(clean_seq)
                clean_result['sequence_results'] = clean_sequence_results
            
            result = clean_result
        
        # Files over 1 GiB land after completion: report each such upload's status, and with
        # --wait-async wait for its outcome.
        async_upload_ids = async_ingestion_upload_ids(result)
        if async_upload_ids:
            if wait_async:
                output_status("Waiting for large files to be ingested...", json_output or hide_progress)
                result['async_ingestion'] = wait_for_async_ingestion(
                    api_client, database_id, asset_id, async_upload_ids, async_timeout)
            else:
                result['async_ingestion'] = [
                    {'upload_id': upload_id, 'status': ASYNC_STATUS_PROCESSING, 'files': [],
                     'check_command': f"vamscli file upload-status -d {database_id} -a {asset_id} -u {upload_id}"}
                    for upload_id in async_upload_ids]
            apply_async_outcome(result, wait_async)

        # Clear progress display (only in CLI mode)
        if (progress_display is not None and not json_output and not hide_progress
                and progress_display._lines_printed > 0):
            click.echo('\033[2K\033[1A' * progress_display._lines_printed, nl=False)
            click.echo('\033[2K', nl=False)
        
        # Check for asynchronous processing across all completion results
        has_async_processing = False
        async_processing_note = None
        for seq_result in result.get("sequence_results", []):
            completion_result = seq_result.get("completion_result")
            if completion_result:
                # Check for large file async handling (backend-initiated)
                if completion_result.get("largeFileAsynchronousHandling"):
                    has_async_processing = True
                    log_debug("Large file asynchronous handling detected in upload result")
                    break
                # Check for 503-triggered async processing (throttling-initiated)
                elif completion_result.get("asynchronousProcessing"):
                    has_async_processing = True
                    async_processing_note = completion_result.get("note")
                    log_debug("503 asynchronous processing detected in upload result")
                    break
        
        # Format upload result
        def format_upload_result(data):
            """Format upload result for CLI display."""
            lines = []
            
            # Show asynchronous processing message if detected
            if has_async_processing:
                lines.append("\n📋 Asynchronous Processing:")
                if async_processing_note:
                    # 503-triggered async processing with custom note
                    lines.append(f"   {async_processing_note}")
                else:
                    # Large file async handling
                    lines.append("   Your upload contains large files that will undergo separate asynchronous processing.")
                    lines.append("   This may take some time, so files may take longer to appear in the asset.")
                lines.append(f"   You can check the asset files later using: vamscli file list -d {database_id} -a {asset_id}")
                lines.append("")
            
            lines.append("Results:")
            lines.append(f"  Successful files: {data['successful_files']}/{data['total_files']}")
            if data["failed_files"] > 0:
                lines.append(f"  Failed files: {data['failed_files']}")
            lines.append(f"  Total size: {data['total_size_formatted']}")
            lines.append(f"  Duration: {format_duration(data['upload_duration'])}")
            lines.append(f"  Average speed: {data['average_speed_formatted']}")
            
            # Show each failed file with the reason it was not stored (#1072)
            failed_files = failed_file_reasons(data)
            if failed_files:
                lines.append("\nFailed files:")
                for failed_file in failed_files:
                    lines.append(f"  - {failed_file['relative_key']}: {failed_file['error']}")

            lines.extend(format_notice_lines(data.get("notices") or []))
            lines.extend(format_async_ingestion_lines(data.get("async_ingestion") or []))
            lines.extend(format_resume_lines(data))
            
            return '\n'.join(lines)
        
        # Determine success message
        if result["overall_success"]:
            success_msg = "✅ Upload completed successfully!"
        elif result["successful_files"] > 0:
            success_msg = "⚠️  Upload completed with some failures"
        else:
            success_msg = None  # Will show as error
        
        output_result(
            result,
            json_output,
            success_message=success_msg,
            cli_formatter=format_upload_result
        )

        # A partial or wholly failed transfer must not exit 0. At the shell level an exit code is the
        # only signal a `set -e` script or a connector (which checks the code, not the payload) can
        # act on, and treating an incomplete upload as success leaves downstream steps running
        # against an asset missing files. The payload is emitted first, so `failed_files` and the
        # per-file errors are still on stdout for a JSON consumer. Under another command's
        # `ctx.invoke()` the result is returned instead (Rule 16), because that caller owns the
        # decision.
        if not result["overall_success"] and not invoked_from_another_command(ctx):
            log_debug(f"Upload command completed with failures: {result['failed_files']} file(s)")
            sys.exit(1)

        # Return result for programmatic use (Rule 16)
        log_debug("Upload command completed successfully")
        return result
            
    except UploadSessionError as e:
        log_debug(f"Upload session error caught: {type(e).__name__}: {str(e)}")
        output_error(e, json_output, error_type="Upload Session Error")
        raise click.ClickException(str(e))
    except (InvalidFileError, FileTooLargeError, PreviewFileError, 
            UploadSequenceError, FileUploadError) as e:
        # Only handle file-specific business logic errors
        log_debug(f"File upload error caught: {type(e).__name__}: {str(e)}")
        output_error(e, json_output, error_type="File Upload Error")
        raise click.ClickException(str(e))


@file.command('create-folder')
@click.option('-d', '--database', 'database_id', required=True, help='Database ID')
@click.option('-a', '--asset', 'asset_id', required=True, help='Asset ID')
@click.option('-p', '--path', 'folder_path', required=True, help='Folder path to create (must end with /)')
@click.option('--json-input', help='JSON input with all parameters')
@click.option('--json-output', is_flag=True, help='Output API response as JSON')
@click.pass_context
@requires_setup_and_auth
def create_folder(ctx: click.Context, database_id: str, asset_id: str, folder_path: str, json_input: str, json_output: bool):
    """Create a folder in an asset."""
    try:
        # Parse JSON input if provided
        json_data = parse_json_input(json_input) if json_input else {}
        
        # Override arguments with JSON data
        database_id = json_data.get('database_id', database_id)
        asset_id = json_data.get('asset_id', asset_id)
        folder_path = json_data.get('folder_path', folder_path)
        
        # Validate required arguments
        if not database_id:
            raise click.ClickException("Database ID is required (-d/--database)")
        if not asset_id:
            raise click.ClickException("Asset ID is required (-a/--asset)")
        if not folder_path:
            raise click.ClickException("Folder path is required (-p/--path)")
        
        # Ensure folder path ends with /
        if not folder_path.endswith('/'):
            folder_path += '/'
        
        # Setup/auth already validated by decorator
        profile_manager = get_profile_manager_from_context(ctx)
        config = profile_manager.load_config()
        api_client = APIClient(config['api_gateway_url'], profile_manager)
        
        output_status(f"Creating folder '{folder_path}'...", json_output)
        
        # Call API
        result = api_client.create_folder(database_id, asset_id, {"relativeKey": folder_path})
        
        def format_folder_result(data):
            """Format folder creation result for CLI display."""
            return f"  Path: {folder_path}"
        
        output_result(
            result,
            json_output,
            success_message="✓ Folder created successfully!",
            cli_formatter=format_folder_result
        )
        
        return result
        
    except (AssetNotFoundError, InvalidAssetDataError, InvalidPathError, FileAlreadyExistsError) as e:
        # Only handle command-specific business logic errors
        output_error(e, json_output, error_type="Folder Creation Error")
        raise click.ClickException(str(e))


@file.command('list')
@click.option('-d', '--database', 'database_id', required=True, help='Database ID')
@click.option('-a', '--asset', 'asset_id', required=True, help='Asset ID')
@click.option('--prefix', help='Filter files by prefix')
@click.option('--include-archived', is_flag=True, help='Include archived files')
@click.option('--show-archived', is_flag=True,
              help='Also find an archived asset; its files are all archived and always listed')
@click.option('--basic', is_flag=True, help='Skip expensive lookups for faster listing')
@click.option('--page-size', type=int, help='Number of items per page')
@click.option('--max-items', type=int, help='Maximum total items to fetch (only with --auto-paginate, default: 10000)')
@click.option('--starting-token', help='Token for pagination (manual pagination)')
@click.option('--auto-paginate', is_flag=True, help='Automatically fetch all items')
@click.option('--asset-version-id', help='Filter files by a specific asset version')
@click.option('--json-input', help='JSON input with all parameters')
@click.option('--json-output', is_flag=True, help='Output API response as JSON')
@click.pass_context
@requires_setup_and_auth
def list_files(ctx: click.Context, database_id: str, asset_id: str, prefix: str, include_archived: bool,
               show_archived: bool, basic: bool, page_size: int, max_items: int, starting_token: str,
               auto_paginate: bool, asset_version_id: str, json_input: str, json_output: bool):
    """List files in an asset.

    Examples:
        # Basic listing (uses API defaults)
        vamscli file list -d my-db -a my-asset

        # Fast listing with basic mode
        vamscli file list -d my-db -a my-asset --basic

        # List files from a specific asset version
        vamscli file list -d my-db -a my-asset --asset-version-id ver123

        # Auto-pagination to fetch all items (default: up to 10,000)
        vamscli file list -d my-db -a my-asset --auto-paginate

        # Auto-pagination with custom limit
        vamscli file list -d my-db -a my-asset --auto-paginate --max-items 5000

        # Auto-pagination with custom page size
        vamscli file list -d my-db -a my-asset --auto-paginate --page-size 500

        # Manual pagination with page size
        vamscli file list -d my-db -a my-asset --page-size 200
        vamscli file list -d my-db -a my-asset --starting-token "token123" --page-size 200

        # With filters
        vamscli file list -d my-db -a my-asset --prefix "models/" --include-archived

        # List an archived asset's files
        vamscli file list -d my-db -a my-asset --show-archived
    """
    try:
        # Parse JSON input if provided
        json_data = parse_json_input(json_input) if json_input else {}
        
        # Override arguments with JSON data
        database_id = json_data.get('database_id', database_id)
        asset_id = json_data.get('asset_id', asset_id)
        prefix = json_data.get('prefix', prefix)
        include_archived = json_data.get('include_archived', include_archived)
        show_archived = json_data.get('show_archived', show_archived)
        basic = json_data.get('basic', basic)
        page_size = json_data.get('page_size', page_size)
        max_items = json_data.get('max_items', max_items)
        starting_token = json_data.get('starting_token', starting_token)
        auto_paginate = json_data.get('auto_paginate', auto_paginate)
        asset_version_id = json_data.get('asset_version_id', asset_version_id)

        # Validate required arguments
        if not database_id:
            raise click.ClickException("Database ID is required (-d/--database)")
        if not asset_id:
            raise click.ClickException("Asset ID is required (-a/--asset)")
        
        # Validate pagination options
        if auto_paginate and starting_token:
            raise click.ClickException(
                "Cannot use --auto-paginate with --starting-token. "
                "Use --auto-paginate for automatic pagination, or --starting-token for manual pagination."
            )
        
        # Warn if max-items used without auto-paginate
        if max_items and not auto_paginate:
            output_status("Warning: --max-items only applies with --auto-paginate. Ignoring --max-items.", json_output)
            max_items = None
        
        # Setup/auth already validated by decorator
        profile_manager = get_profile_manager_from_context(ctx)
        config = profile_manager.load_config()
        api_client = APIClient(config['api_gateway_url'], profile_manager)
        
        if auto_paginate:
            # Auto-pagination mode: fetch all items up to max_items (default 10,000)
            max_total_items = max_items or 10000
            output_status(f"Retrieving files (auto-paginating up to {max_total_items} items)...", json_output)
            
            all_items = []
            next_token = None
            total_fetched = 0
            page_count = 0
            
            while True:
                page_count += 1
                
                # Prepare query parameters for this page
                params = {}
                if prefix:
                    params['prefix'] = prefix
                if include_archived:
                    params['includeArchived'] = 'true'
                if show_archived:
                    params['showArchived'] = 'true'
                if basic:
                    params['basic'] = 'true'
                if page_size:
                    params['pageSize'] = page_size  # Pass pageSize to API
                if next_token:
                    params['startingToken'] = next_token
                if asset_version_id:
                    params['assetVersionId'] = asset_version_id

                # Note: maxItems is NOT passed to API - it's CLI-side limit only

                # Make API call
                result = api_client.list_asset_files(database_id, asset_id, params)
                
                # Aggregate items
                items = result.get('items', [])
                remaining_slots = max_total_items - total_fetched
                page_had_more = len(items) > remaining_slots
                if page_had_more:
                    items = items[:remaining_slots]
                all_items.extend(items)
                total_fetched += len(items)
                
                # Show progress in CLI mode
                if not json_output:
                    output_status(f"Fetched {total_fetched} files (page {page_count})...", False)
                
                # Check if we should continue
                next_token = result.get('NextToken')
                has_more_items = page_had_more or bool(next_token)
                if not next_token or total_fetched >= max_total_items:
                    break
            
            # Create final result
            final_result = {
                'items': all_items,
                'totalItems': len(all_items),
                'autoPaginated': True,
                'pageCount': page_count
            }
            
            if total_fetched >= max_total_items and has_more_items:
                final_result['note'] = f"Reached maximum of {max_total_items} items. More items may be available."
            
        else:
            # Manual pagination mode: single API call
            output_status("Retrieving files...", json_output)
            
            # Prepare query parameters
            params = {}
            if prefix:
                params['prefix'] = prefix
            if include_archived:
                params['includeArchived'] = 'true'
            if show_archived:
                params['showArchived'] = 'true'
            if basic:
                params['basic'] = 'true'
            if page_size:
                params['pageSize'] = page_size  # Pass pageSize to API
            if starting_token:
                params['startingToken'] = starting_token
            if asset_version_id:
                params['assetVersionId'] = asset_version_id

            # Note: maxItems is NOT passed to API in manual mode

            # Call API
            final_result = api_client.list_asset_files(database_id, asset_id, params)
        
        # Format output
        def format_files_list(data):
            """Format files list for CLI display."""
            items = data.get('items', [])
            if not items:
                return "No files found."
            
            lines = []
            
            # Show auto-pagination info if present
            if data.get('autoPaginated'):
                lines.append(f"\nAuto-paginated: Retrieved {data.get('totalItems', 0)} items in {data.get('pageCount', 0)} page(s)")
                if data.get('note'):
                    lines.append(f"⚠️  {data['note']}")
                lines.append("")
            
            lines.append(f"Found {len(items)} file(s):")
            lines.append("")
            
            for item in items:
                file_type = "📁" if item.get('isFolder') else "📄"
                archived = " (archived)" if item.get('isArchived') else ""
                size_info = f" ({item.get('size', 0)} bytes)" if not item.get('isFolder') else ""
                primary_type = f" [{item.get('primaryType')}]" if item.get('primaryType') else ""

                change_info = ""
                if item.get('changeSource'):
                    change_info = f" [{item.get('changeSource')}"
                    if item.get('changeUserId'):
                        change_info += f" by {item.get('changeUserId')}"
                    if item.get('relocatedBy') and item.get('relocatedBy') != item.get('changeSource'):
                        change_info += f", relocated by {item.get('relocatedBy')}"
                    change_info += "]"

                lines.append(f"  {file_type} {item.get('relativePath', '')}{size_info}{primary_type}{change_info}{archived}")

                # Indented detail sub-lines for fields returned by the API
                if item.get('dateCreatedCurrentVersion'):
                    lines.append(f"      Created (current version): {item.get('dateCreatedCurrentVersion')}")
                if not item.get('isFolder'):
                    if item.get('versionId'):
                        lines.append(f"      Version ID: {item.get('versionId')}")
                    if item.get('etag'):
                        lines.append(f"      ETag: {item.get('etag')}")
                    if item.get('storageClass'):
                        lines.append(f"      Storage Class: {item.get('storageClass')}")
                    if item.get('previewFile'):
                        lines.append(f"      Preview File: {item.get('previewFile')}")
                    if item.get('changeWorkflowId'):
                        lines.append(f"      Change Workflow: {item.get('changeWorkflowId')}")
                    if item.get('changeWorkflowExecutionId'):
                        lines.append(f"      Change Execution: {item.get('changeWorkflowExecutionId')}")
                    if item.get('currentAssetVersionFileVersionMismatch'):
                        lines.append("      Version Mismatch: file version does not match the current asset version")
                    if item.get('isPermanentlyDeleted'):
                        lines.append("      Permanently Deleted: file no longer exists in storage")
            
            # Show nextToken for manual pagination
            if not data.get('autoPaginated') and data.get('NextToken'):
                lines.append(f"\nNext token: {data['NextToken']}")
                lines.append("Use --starting-token to get the next page")
            
            return '\n'.join(lines)
        
        output_result(final_result, json_output, cli_formatter=format_files_list)
        
        return final_result
        
    except AssetNotFoundError as e:
        # Only handle command-specific business logic errors
        output_error(
            e,
            json_output,
            error_type="Asset Not Found",
            helpful_message="Use 'vamscli assets list' to see available assets."
        )
        raise click.ClickException(str(e))


@file.command('revert')
@click.option('-d', '--database', 'database_id', required=True, help='Database ID')
@click.option('-a', '--asset', 'asset_id', required=True, help='Asset ID')
@click.option('-p', '--path', 'file_path', required=True, help='File path to revert')
@click.option('-v', '--version', 'version_id', required=True, help='Version ID to revert to')
@click.option('--json-input', help='JSON input with all parameters')
@click.option('--json-output', is_flag=True, help='Output API response as JSON')
@click.pass_context
@requires_setup_and_auth
def revert_file(ctx: click.Context, database_id: str, asset_id: str, file_path: str, version_id: str, json_input: str, json_output: bool):
    """Revert a file to a previous version.
    
    Examples:
        # Revert a file to a specific version
        vamscli file revert -d my-db -a my-asset -p "/file.gltf" -v "version-id-123"
        
        # Revert with JSON input
        vamscli file revert --json-input '{"database_id": "my-db", "asset_id": "my-asset", "file_path": "/file.gltf", "version_id": "version-123"}'
    """
    try:
        # Parse JSON input if provided
        json_data = parse_json_input(json_input) if json_input else {}
        
        # Override arguments with JSON data
        database_id = json_data.get('database_id', database_id)
        asset_id = json_data.get('asset_id', asset_id)
        file_path = json_data.get('file_path', file_path)
        version_id = json_data.get('version_id', version_id)
        
        # Validate required arguments
        if not database_id:
            raise click.ClickException("Database ID is required (-d/--database)")
        if not asset_id:
            raise click.ClickException("Asset ID is required (-a/--asset)")
        if not file_path:
            raise click.ClickException("File path is required (-p/--path)")
        if not version_id:
            raise click.ClickException("Version ID is required (-v/--version)")
        
        # Setup/auth already validated by decorator
        profile_manager = get_profile_manager_from_context(ctx)
        config = profile_manager.load_config()
        api_client = APIClient(config['api_gateway_url'], profile_manager)
        
        output_status(f"Reverting file '{file_path}'...", json_output)
        
        # Call API
        result = api_client.revert_file_version(database_id, asset_id, version_id, {
            "filePath": file_path
        })
        
        def format_revert_result(data):
            """Format revert result for CLI display."""
            lines = []
            lines.append(f"  File: {file_path}")
            lines.append(f"  Reverted from version: {data.get('revertedFromVersionId', version_id)}")
            if data.get('newVersionId'):
                lines.append(f"  New version ID: {data.get('newVersionId')}")
            return '\n'.join(lines)
        
        output_result(
            result,
            json_output,
            success_message="✓ File reverted successfully!",
            cli_formatter=format_revert_result
        )
        
        return result
        
    except (AssetNotFoundError, InvalidAssetDataError, InvalidVersionError) as e:
        # Only handle command-specific business logic errors
        output_error(e, json_output, error_type="File Revert Error")
        raise click.ClickException(str(e))


@file.command('set-primary')
@click.option('-d', '--database', 'database_id', required=True, help='Database ID')
@click.option('-a', '--asset', 'asset_id', required=True, help='Asset ID')
@click.option('-p', '--path', 'file_path', required=True, help='File path to set primary type for')
@click.option('--type', 'primary_type', required=True, 
              type=click.Choice(['', 'primary', 'lod1', 'lod2', 'lod3', 'lod4', 'lod5', 'other']),
              help='Primary type (empty string to remove)')
@click.option('--type-other', help='Custom primary type when type is "other"')
@click.option('--json-input', help='JSON input with all parameters')
@click.option('--json-output', is_flag=True, help='Output API response as JSON')
@click.pass_context
@requires_setup_and_auth
def set_primary_file(ctx: click.Context, database_id: str, asset_id: str, file_path: str, primary_type: str, type_other: str, json_input: str, json_output: bool):
    """Set or remove primary type metadata for a file.
    
    Examples:
        # Set primary type
        vamscli file set-primary -d my-db -a my-asset -p "/file.gltf" --type "primary"
        
        # Set custom primary type
        vamscli file set-primary -d my-db -a my-asset -p "/file.gltf" --type "other" --type-other "custom-type"
        
        # Remove primary type
        vamscli file set-primary -d my-db -a my-asset -p "/file.gltf" --type ""
        
        # Set with JSON input
        vamscli file set-primary --json-input '{"database_id": "my-db", "asset_id": "my-asset", "file_path": "/file.gltf", "primary_type": "primary"}'
    """
    try:
        # Parse JSON input if provided
        json_data = parse_json_input(json_input) if json_input else {}
        
        # Override arguments with JSON data
        database_id = json_data.get('database_id', database_id)
        asset_id = json_data.get('asset_id', asset_id)
        file_path = json_data.get('file_path', file_path)
        primary_type = json_data.get('primary_type', primary_type)
        type_other = json_data.get('type_other', type_other)
        
        # Validate required arguments
        if not database_id:
            raise click.ClickException("Database ID is required (-d/--database)")
        if not asset_id:
            raise click.ClickException("Asset ID is required (-a/--asset)")
        if not file_path:
            raise click.ClickException("File path is required (-p/--path)")
        if primary_type is None:
            raise click.ClickException("Primary type is required (--type)")
        
        # Validate type-other requirement
        if primary_type == 'other' and not type_other:
            raise click.ClickException("Custom type is required when using --type other (--type-other)")
        
        # Setup/auth already validated by decorator
        profile_manager = get_profile_manager_from_context(ctx)
        config = profile_manager.load_config()
        api_client = APIClient(config['api_gateway_url'], profile_manager)
        
        # Prepare request data
        primary_data = {
            "filePath": file_path,
            "primaryType": primary_type
        }
        if primary_type == 'other' and type_other:
            primary_data["primaryTypeOther"] = type_other
        
        output_status(f"Setting primary type for '{file_path}'...", json_output)
        
        # Call API
        result = api_client.set_primary_file(database_id, asset_id, primary_data)
        
        def format_primary_result(data):
            """Format primary type result for CLI display."""
            lines = []
            if primary_type == '':
                lines.append(f"  File: {file_path}")
                lines.append("  Primary type removed")
            else:
                final_type = type_other if primary_type == 'other' else primary_type
                lines.append(f"  File: {file_path}")
                lines.append(f"  Type: {final_type}")
            return '\n'.join(lines)
        
        success_msg = "✓ Primary type removed successfully!" if primary_type == '' else "✓ Primary type set successfully!"
        
        output_result(
            result,
            json_output,
            success_message=success_msg,
            cli_formatter=format_primary_result
        )
        
        return result
        
    except (AssetNotFoundError, InvalidAssetDataError) as e:
        # Only handle command-specific business logic errors
        output_error(e, json_output, error_type="Primary Type Error")
        raise click.ClickException(str(e))


@file.command('delete-preview')
@click.option('-d', '--database', 'database_id', required=True, help='Database ID')
@click.option('-a', '--asset', 'asset_id', required=True, help='Asset ID')
@click.option('--json-input', help='JSON input with all parameters')
@click.option('--json-output', is_flag=True, help='Output API response as JSON')
@click.pass_context
@requires_setup_and_auth
def delete_asset_preview(ctx: click.Context, database_id: str, asset_id: str, json_input: str, json_output: bool):
    """Delete the asset preview file.
    
    Examples:
        # Delete asset preview
        vamscli file delete-preview -d my-db -a my-asset
        
        # Delete with JSON input
        vamscli file delete-preview --json-input '{"database_id": "my-db", "asset_id": "my-asset"}'
    """
    try:
        # Parse JSON input if provided
        json_data = parse_json_input(json_input) if json_input else {}
        
        # Override arguments with JSON data
        database_id = json_data.get('database_id', database_id)
        asset_id = json_data.get('asset_id', asset_id)
        
        # Validate required arguments
        if not database_id:
            raise click.ClickException("Database ID is required (-d/--database)")
        if not asset_id:
            raise click.ClickException("Asset ID is required (-a/--asset)")
        
        # Setup/auth already validated by decorator
        profile_manager = get_profile_manager_from_context(ctx)
        config = profile_manager.load_config()
        api_client = APIClient(config['api_gateway_url'], profile_manager)
        
        output_status(f"Deleting asset preview for '{asset_id}'...", json_output)
        
        # Call API
        result = api_client.delete_asset_preview(database_id, asset_id)
        
        def format_preview_result(data):
            """Format preview deletion result for CLI display."""
            return f"  Asset: {asset_id}"
        
        output_result(
            result,
            json_output,
            success_message="✓ Asset preview deleted successfully!",
            cli_formatter=format_preview_result
        )
        
        return result
        
    except AssetNotFoundError as e:
        # Only handle command-specific business logic errors
        output_error(e, json_output, error_type="Asset Preview Deletion Error")
        raise click.ClickException(str(e))


@file.command('delete-auxiliary')
@click.option('-d', '--database', 'database_id', required=True, help='Database ID')
@click.option('-a', '--asset', 'asset_id', required=True, help='Asset ID')
@click.option('-p', '--path', 'file_path', required=True, help='File path prefix for auxiliary files to delete')
@click.option('--json-input', help='JSON input with all parameters')
@click.option('--json-output', is_flag=True, help='Output API response as JSON')
@click.pass_context
@requires_setup_and_auth
def delete_auxiliary_files(ctx: click.Context, database_id: str, asset_id: str, file_path: str, json_input: str, json_output: bool):
    """Delete auxiliary preview asset files.
    
    Examples:
        # Delete auxiliary files for a specific path
        vamscli file delete-auxiliary -d my-db -a my-asset -p "/file.gltf"
        
        # Delete with JSON input
        vamscli file delete-auxiliary --json-input '{"database_id": "my-db", "asset_id": "my-asset", "file_path": "/file.gltf"}'
    """
    try:
        # Parse JSON input if provided
        json_data = parse_json_input(json_input) if json_input else {}
        
        # Override arguments with JSON data
        database_id = json_data.get('database_id', database_id)
        asset_id = json_data.get('asset_id', asset_id)
        file_path = json_data.get('file_path', file_path)
        
        # Validate required arguments
        if not database_id:
            raise click.ClickException("Database ID is required (-d/--database)")
        if not asset_id:
            raise click.ClickException("Asset ID is required (-a/--asset)")
        if not file_path:
            raise click.ClickException("File path is required (-p/--path)")
        
        # Setup/auth already validated by decorator
        profile_manager = get_profile_manager_from_context(ctx)
        config = profile_manager.load_config()
        api_client = APIClient(config['api_gateway_url'], profile_manager)
        
        output_status(f"Deleting auxiliary files for '{file_path}'...", json_output)
        
        # Call API
        result = api_client.delete_auxiliary_preview_files(database_id, asset_id, {
            "filePath": file_path
        })
        
        def format_auxiliary_result(data):
            """Format auxiliary deletion result for CLI display."""
            lines = []
            lines.append(f"  Path prefix: {file_path}")
            if data.get('deletedCount'):
                lines.append(f"  Files deleted: {data.get('deletedCount')}")
            return '\n'.join(lines)
        
        output_result(
            result,
            json_output,
            success_message="✓ Auxiliary preview files deleted successfully!",
            cli_formatter=format_auxiliary_result
        )
        
        return result
        
    except (AssetNotFoundError, InvalidAssetDataError) as e:
        # Only handle command-specific business logic errors
        output_error(e, json_output, error_type="Auxiliary Files Deletion Error")
        raise click.ClickException(str(e))


@file.command('info')
@click.option('-d', '--database', 'database_id', required=True, help='Database ID')
@click.option('-a', '--asset', 'asset_id', required=True, help='Asset ID')
@click.option('-p', '--path', 'file_path', required=True, help='File path to get info for')
@click.option('--include-versions', is_flag=True, help='Include version history')
@click.option('--show-archived', is_flag=True, help='Also find an archived asset')
@click.option('--json-input', help='JSON input with all parameters')
@click.option('--json-output', is_flag=True, help='Output API response as JSON')
@click.pass_context
@requires_setup_and_auth
def file_info(ctx: click.Context, database_id: str, asset_id: str, file_path: str, include_versions: bool,
              show_archived: bool, json_input: str, json_output: bool):
    """Get detailed information about a specific file.
    
    Examples:
        # Get file info
        vamscli file info -d my-db -a my-asset -p "/model.gltf"
        
        # Get file info with version history
        vamscli file info -d my-db -a my-asset -p "/model.gltf" --include-versions

        # Get info about a file of an archived asset
        vamscli file info -d my-db -a my-asset -p "/model.gltf" --show-archived
        
        # Get info with JSON input
        vamscli file info --json-input '{"database_id": "my-db", "asset_id": "my-asset", "file_path": "/model.gltf"}'
    """
    try:
        # Parse JSON input if provided
        json_data = parse_json_input(json_input) if json_input else {}
        
        # Override arguments with JSON data
        database_id = json_data.get('database_id', database_id)
        asset_id = json_data.get('asset_id', asset_id)
        file_path = json_data.get('file_path', file_path)
        include_versions = json_data.get('include_versions', include_versions)
        show_archived = json_data.get('show_archived', show_archived)
        
        # Validate required arguments
        if not database_id:
            raise click.ClickException("Database ID is required (-d/--database)")
        if not asset_id:
            raise click.ClickException("Asset ID is required (-a/--asset)")
        if not file_path:
            raise click.ClickException("File path is required (-p/--path)")
        
        # Setup/auth already validated by decorator
        profile_manager = get_profile_manager_from_context(ctx)
        config = profile_manager.load_config()
        api_client = APIClient(config['api_gateway_url'], profile_manager)
        
        # Prepare query parameters
        params = {
            'filePath': file_path,
            'includeVersions': 'true' if include_versions else 'false'
        }
        if show_archived:
            params['showArchived'] = 'true'
        
        output_status(f"Retrieving file information for '{file_path}'...", json_output)
        
        # Call API
        result = api_client.get_file_info(database_id, asset_id, params)
        
        def format_file_info(data):
            """Format file info for CLI display."""
            lines = []
            lines.append(f"\nFile: {data.get('fileName', 'N/A')}")
            lines.append(f"Path: {data.get('relativePath', 'N/A')}")
            lines.append(f"Type: {'Folder' if data.get('isFolder') else 'File'}")
            
            if not data.get('isFolder'):
                lines.append(f"Size: {data.get('size', 0)} bytes")
                lines.append(f"Content Type: {data.get('contentType', 'N/A')}")
                if data.get('primaryType'):
                    lines.append(f"Primary Type: {data.get('primaryType')}")
            
            lines.append(f"Last Modified: {data.get('lastModified', 'N/A')}")
            if not data.get('isFolder'):
                lines.append(f"ETag: {data.get('etag', 'N/A')}")
            lines.append(f"Storage Class: {data.get('storageClass', 'N/A')}")
            lines.append(f"Archived: {'Yes' if data.get('isArchived') else 'No'}")
            
            if data.get('previewFile'):
                lines.append(f"Preview File: {data.get('previewFile')}")

            if data.get('changeSource'):
                lines.append(f"Change Source: {data.get('changeSource')}")
            if data.get('relocatedBy'):
                lines.append(f"Relocated By: {data.get('relocatedBy')}")
            if data.get('changeUserId'):
                lines.append(f"Changed By: {data.get('changeUserId')}")
            if data.get('changeWorkflowId'):
                lines.append(f"Change Workflow: {data.get('changeWorkflowId')}")
            if data.get('changeWorkflowExecutionId'):
                lines.append(f"Change Execution: {data.get('changeWorkflowExecutionId')}")

            if include_versions and data.get('versions'):
                lines.append(f"\nVersions ({len(data['versions'])}):")
                for version in data['versions']:
                    status = "Current" if version.get('isLatest') else "Previous"
                    archived = " (archived)" if version.get('isArchived') else ""
                    lines.append(f"  {version.get('versionId', 'N/A')} - {status}{archived}")
                    lines.append(f"    Modified: {version.get('lastModified', 'N/A')}")
                    if not data.get('isFolder'):
                        lines.append(f"    Size: {version.get('size', 0)} bytes")
                    if version.get('assetVersionIds'):
                        labels = [av.get('label', av.get('id', '')) if isinstance(av, dict) else f"v{av}" for av in version['assetVersionIds']]
                        lines.append(f"    Asset Versions: {', '.join(labels)}")
                    if version.get('changeSource'):
                        lines.append(f"    Change Source: {version.get('changeSource')}")
                    if version.get('relocatedBy'):
                        lines.append(f"    Relocated By: {version.get('relocatedBy')}")
                    if version.get('changeUserId'):
                        lines.append(f"    Changed By: {version.get('changeUserId')}")
                    if version.get('changeWorkflowId'):
                        lines.append(f"    Change Workflow: {version.get('changeWorkflowId')}")
                    if version.get('changeWorkflowExecutionId'):
                        lines.append(f"    Change Execution: {version.get('changeWorkflowExecutionId')}")
                    if version.get('changeAssetFilePathFrom'):
                        src_db = version.get('changeDatabaseIdFrom', '')
                        src_asset = version.get('changeAssetIdFrom', '')
                        # The path already starts with "/", so the join adds no second separator.
                        # Only that one leading character is removed: a path that really starts with
                        # an empty segment ("//x") keeps it.
                        src_path = version.get('changeAssetFilePathFrom', '')
                        if src_path.startswith('/'):
                            src_path = src_path[1:]
                        lines.append(f"    Changed From: {src_db}/{src_asset}/{src_path}")
                    if version.get('changeAssetFileVersionFrom'):
                        lines.append(f"    Changed From Version: {version.get('changeAssetFileVersionFrom')}")

            return '\n'.join(lines)
        
        output_result(
            result,
            json_output,
            success_message="✓ File information retrieved",
            cli_formatter=format_file_info
        )
        
        return result
        
    except AssetNotFoundError as e:
        # Only handle command-specific business logic errors
        output_error(e, json_output, error_type="File Info Error")
        raise click.ClickException(str(e))


@file.command('move')
@click.option('-d', '--database', 'database_id', required=True, help='Database ID')
@click.option('-a', '--asset', 'asset_id', required=True, help='Asset ID')
@click.option('--source', required=True, help='Source file path')
@click.option('--dest', required=True, help='Destination file path')
@click.option('--json-input', help='JSON input with all parameters')
@click.option('--json-output', is_flag=True, help='Output API response as JSON')
@click.pass_context
@requires_setup_and_auth
def move_file(ctx: click.Context, database_id: str, asset_id: str, source: str, dest: str, json_input: str, json_output: bool):
    """Move a file within an asset.
    
    Examples:
        # Move a file
        vamscli file move -d my-db -a my-asset --source "/old/path.gltf" --dest "/new/path.gltf"
        
        # Move with JSON input
        vamscli file move --json-input '{"database_id": "my-db", "asset_id": "my-asset", "source": "/old.gltf", "dest": "/new.gltf"}'
    """
    try:
        # Parse JSON input if provided
        json_data = parse_json_input(json_input) if json_input else {}
        
        # Override arguments with JSON data
        database_id = json_data.get('database_id', database_id)
        asset_id = json_data.get('asset_id', asset_id)
        source = json_data.get('source', source)
        dest = json_data.get('dest', dest)
        
        # Validate required arguments
        if not database_id:
            raise click.ClickException("Database ID is required (-d/--database)")
        if not asset_id:
            raise click.ClickException("Asset ID is required (-a/--asset)")
        if not source:
            raise click.ClickException("Source path is required (--source)")
        if not dest:
            raise click.ClickException("Destination path is required (--dest)")
        
        # Setup/auth already validated by decorator
        profile_manager = get_profile_manager_from_context(ctx)
        config = profile_manager.load_config()
        api_client = APIClient(config['api_gateway_url'], profile_manager)
        
        output_status(f"Moving file from '{source}' to '{dest}'...", json_output)
        
        # Call API
        result = api_client.move_file(database_id, asset_id, {
            "sourcePath": source,
            "destinationPath": dest
        })
        
        def format_move_result(data):
            """Format move result for CLI display."""
            lines = []
            lines.append(f"  From: {source}")
            lines.append(f"  To: {dest}")
            
            if data.get('affectedFiles'):
                affected_count = len(data['affectedFiles'])
                if affected_count > 2:  # More than just source and dest
                    lines.append(f"  Additional files affected: {affected_count - 2}")
            
            return '\n'.join(lines)
        
        output_result(
            result,
            json_output,
            success_message="✓ File moved successfully!",
            cli_formatter=format_move_result
        )
        
        return result
        
    except (AssetNotFoundError, InvalidAssetDataError, InvalidPathError, FileAlreadyExistsError) as e:
        # Only handle command-specific business logic errors
        output_error(e, json_output, error_type="File Move Error")
        raise click.ClickException(str(e))


@file.command('copy')
@click.option('-d', '--database', 'database_id', required=True, help='Database ID')
@click.option('-a', '--asset', 'asset_id', required=True, help='Asset ID')
@click.option('--source', required=True, help='Source file path')
@click.option('--dest', required=True, help='Destination file path')
@click.option('--dest-asset', help='Destination asset ID (for cross-asset copy)')
@click.option('--dest-database', help='Destination database ID (for cross-database copy). Defaults to source database.')
@click.option('--json-input', help='JSON input with all parameters')
@click.option('--json-output', is_flag=True, help='Output API response as JSON')
@click.pass_context
@requires_setup_and_auth
def copy_file(ctx: click.Context, database_id: str, asset_id: str, source: str, dest: str, dest_asset: str, dest_database: str, json_input: str, json_output: bool):
    """Copy a file within an asset, to another asset, or across databases.

    Examples:
        # Copy within same asset
        vamscli file copy -d my-db -a my-asset --source "/file.gltf" --dest "/copy.gltf"

        # Copy to another asset in the same database
        vamscli file copy -d my-db -a my-asset --source "/file.gltf" --dest "/file.gltf" --dest-asset other-asset

        # Copy to another asset in a different database
        vamscli file copy -d my-db -a my-asset --source "/file.gltf" --dest "/file.gltf" --dest-asset other-asset --dest-database other-db

        # Copy with JSON input
        vamscli file copy --json-input '{"database_id": "my-db", "asset_id": "my-asset", "source": "/file.gltf", "dest": "/copy.gltf"}'
    """
    try:
        # Parse JSON input if provided
        json_data = parse_json_input(json_input) if json_input else {}
        
        # Override arguments with JSON data
        database_id = json_data.get('database_id', database_id)
        asset_id = json_data.get('asset_id', asset_id)
        source = json_data.get('source', source)
        dest = json_data.get('dest', dest)
        dest_asset = json_data.get('dest_asset', dest_asset)
        dest_database = json_data.get('dest_database', dest_database)

        # Validate required arguments
        if not database_id:
            raise click.ClickException("Database ID is required (-d/--database)")
        if not asset_id:
            raise click.ClickException("Asset ID is required (-a/--asset)")
        if not source:
            raise click.ClickException("Source path is required (--source)")
        if not dest:
            raise click.ClickException("Destination path is required (--dest)")
        
        # Setup/auth already validated by decorator
        profile_manager = get_profile_manager_from_context(ctx)
        config = profile_manager.load_config()
        api_client = APIClient(config['api_gateway_url'], profile_manager)
        
        # Prepare request data
        copy_data = {
            "sourcePath": source,
            "destinationPath": dest
        }
        if dest_asset:
            copy_data["destinationAssetId"] = dest_asset
        if dest_database:
            copy_data["destinationDatabaseId"] = dest_database

        output_status(f"Copying file from '{source}' to '{dest}'...", json_output)
        
        # Call API
        result = api_client.copy_file(database_id, asset_id, copy_data)
        
        def format_copy_result(data):
            """Format copy result for CLI display."""
            lines = []
            lines.append(f"  From: {source}")
            lines.append(f"  To: {dest}")
            if dest_asset:
                lines.append(f"  Destination Asset: {dest_asset}")
            if dest_database:
                lines.append(f"  Destination Database: {dest_database}")

            if data.get('affectedFiles'):
                affected_count = len(data['affectedFiles'])
                if affected_count > 1:  # More than just the main file
                    lines.append(f"  Additional files copied: {affected_count - 1}")
            
            return '\n'.join(lines)
        
        output_result(
            result,
            json_output,
            success_message="✓ File copied successfully!",
            cli_formatter=format_copy_result
        )
        
        return result
        
    except (AssetNotFoundError, InvalidAssetDataError, InvalidPathError, FileAlreadyExistsError) as e:
        # Only handle command-specific business logic errors
        output_error(e, json_output, error_type="File Copy Error")
        raise click.ClickException(str(e))


@file.command('archive')
@click.option('-d', '--database', 'database_id', required=True, help='Database ID')
@click.option('-a', '--asset', 'asset_id', required=True, help='Asset ID')
@click.option('-p', '--path', 'file_path', required=True, help='File path to archive')
@click.option('--prefix', is_flag=True, help='Treat the path as a folder and archive every file in it')
@click.option('--json-input', help='JSON input with all parameters')
@click.option('--json-output', is_flag=True, help='Output API response as JSON')
@click.pass_context
@requires_setup_and_auth
def archive_file(ctx: click.Context, database_id: str, asset_id: str, file_path: str, prefix: bool, json_input: str, json_output: bool):
    """Archive a file or every file in a folder (soft delete).
    
    Examples:
        # Archive a single file
        vamscli file archive -d my-db -a my-asset -p "/file.gltf"
        
        # Archive every file in a folder
        vamscli file archive -d my-db -a my-asset -p "/folder/" --prefix
        
        # Archive with JSON input
        vamscli file archive --json-input '{"database_id": "my-db", "asset_id": "my-asset", "file_path": "/file.gltf"}'
    """
    try:
        # Parse JSON input if provided
        json_data = parse_json_input(json_input) if json_input else {}
        
        # Override arguments with JSON data
        database_id = json_data.get('database_id', database_id)
        asset_id = json_data.get('asset_id', asset_id)
        file_path = json_data.get('file_path', file_path)
        prefix = json_data.get('prefix', prefix)
        
        # Validate required arguments
        if not database_id:
            raise click.ClickException("Database ID is required (-d/--database)")
        if not asset_id:
            raise click.ClickException("Asset ID is required (-a/--asset)")
        if not file_path:
            raise click.ClickException("File path is required (-p/--path)")
        
        # Setup/auth already validated by decorator
        profile_manager = get_profile_manager_from_context(ctx)
        config = profile_manager.load_config()
        api_client = APIClient(config['api_gateway_url'], profile_manager)
        
        output_status(f"Archiving file(s) at '{file_path}'...", json_output)
        
        # Call API
        result = api_client.archive_file(database_id, asset_id, {
            "filePath": file_path,
            "isPrefix": prefix
        })
        
        def format_archive_result(data):
            """Format archive result for CLI display."""
            lines = []
            lines.append(f"  Path: {file_path}")
            if prefix:
                lines.append("  Operation: Archive all files under prefix")
            
            if data.get('affectedFiles'):
                affected_count = len(data['affectedFiles'])
                lines.append(f"  Files archived: {affected_count}")
            
            return '\n'.join(lines)
        
        output_result(
            result,
            json_output,
            success_message="✓ File(s) archived successfully!",
            cli_formatter=format_archive_result
        )
        
        return result
        
    except (AssetNotFoundError, InvalidAssetDataError) as e:
        # Only handle command-specific business logic errors
        output_error(e, json_output, error_type="File Archive Error")
        raise click.ClickException(str(e))


@file.command('unarchive')
@click.option('-d', '--database', 'database_id', required=True, help='Database ID')
@click.option('-a', '--asset', 'asset_id', required=True, help='Asset ID')
@click.option('-p', '--path', 'file_path', required=True, help='File path to unarchive')
@click.option('--json-input', help='JSON input with all parameters')
@click.option('--json-output', is_flag=True, help='Output API response as JSON')
@click.pass_context
@requires_setup_and_auth
def unarchive_file(ctx: click.Context, database_id: str, asset_id: str, file_path: str, json_input: str, json_output: bool):
    """Unarchive a previously archived file.
    
    Examples:
        # Unarchive a file
        vamscli file unarchive -d my-db -a my-asset -p "/file.gltf"
        
        # Unarchive with JSON input
        vamscli file unarchive --json-input '{"database_id": "my-db", "asset_id": "my-asset", "file_path": "/file.gltf"}'
    """
    try:
        # Parse JSON input if provided
        json_data = parse_json_input(json_input) if json_input else {}
        
        # Override arguments with JSON data
        database_id = json_data.get('database_id', database_id)
        asset_id = json_data.get('asset_id', asset_id)
        file_path = json_data.get('file_path', file_path)
        
        # Validate required arguments
        if not database_id:
            raise click.ClickException("Database ID is required (-d/--database)")
        if not asset_id:
            raise click.ClickException("Asset ID is required (-a/--asset)")
        if not file_path:
            raise click.ClickException("File path is required (-p/--path)")
        
        # Setup/auth already validated by decorator
        profile_manager = get_profile_manager_from_context(ctx)
        config = profile_manager.load_config()
        api_client = APIClient(config['api_gateway_url'], profile_manager)
        
        output_status(f"Unarchiving file '{file_path}'...", json_output)
        
        # Call API
        result = api_client.unarchive_file(database_id, asset_id, {
            "filePath": file_path
        })
        
        def format_unarchive_result(data):
            """Format unarchive result for CLI display."""
            lines = []
            lines.append(f"  Path: {file_path}")
            
            if data.get('affectedFiles'):
                affected_count = len(data['affectedFiles'])
                if affected_count > 1:
                    lines.append(f"  Additional files unarchived: {affected_count - 1}")
            
            return '\n'.join(lines)
        
        output_result(
            result,
            json_output,
            success_message="✓ File unarchived successfully!",
            cli_formatter=format_unarchive_result
        )
        
        return result
        
    except (AssetNotFoundError, InvalidAssetDataError) as e:
        # Only handle command-specific business logic errors
        output_error(e, json_output, error_type="File Unarchive Error")
        raise click.ClickException(str(e))


@file.command('delete')
@click.option('-d', '--database', 'database_id', required=True, help='Database ID')
@click.option('-a', '--asset', 'asset_id', required=True, help='Asset ID')
@click.option('-p', '--path', 'file_path', required=True, help='File path to delete')
@click.option('--prefix', is_flag=True, help='Treat the path as a folder and delete every file in it')
@click.option('--confirm', is_flag=True, help='Confirm permanent deletion (required)')
@click.option('--json-input', help='JSON input with all parameters')
@click.option('--json-output', is_flag=True, help='Output API response as JSON')
@click.pass_context
@requires_setup_and_auth
def delete_file(ctx: click.Context, database_id: str, asset_id: str, file_path: str, prefix: bool, confirm: bool, json_input: str, json_output: bool):
    """Permanently delete a file or every file in a folder.
    
    Examples:
        # Delete a single file (requires confirmation)
        vamscli file delete -d my-db -a my-asset -p "/file.gltf" --confirm
        
        # Delete every file in a folder
        vamscli file delete -d my-db -a my-asset -p "/folder/" --prefix --confirm
        
        # Delete with JSON input
        vamscli file delete --json-input '{"database_id": "my-db", "asset_id": "my-asset", "file_path": "/file.gltf", "confirm": true}'
    """
    try:
        # Parse JSON input if provided
        json_data = parse_json_input(json_input) if json_input else {}
        
        # Override arguments with JSON data
        database_id = json_data.get('database_id', database_id)
        asset_id = json_data.get('asset_id', asset_id)
        file_path = json_data.get('file_path', file_path)
        prefix = json_data.get('prefix', prefix)
        confirm = json_data.get('confirm', confirm)
        
        # Validate required arguments
        if not database_id:
            raise click.ClickException("Database ID is required (-d/--database)")
        if not asset_id:
            raise click.ClickException("Asset ID is required (-a/--asset)")
        if not file_path:
            raise click.ClickException("File path is required (-p/--path)")
        
        # Require confirmation for deletion
        if not confirm:
            if json_output:
                # For JSON output, return error in JSON format
                import sys
                error_result = {
                    "error": "Confirmation required",
                    "message": "Permanent deletion requires the --confirm flag",
                    "databaseId": database_id,
                    "assetId": asset_id,
                    "filePath": file_path
                }
                output_result(error_result, json_output=True)
                sys.exit(1)
            else:
                # For CLI output, show helpful message
                raise click.ClickException("Permanent deletion requires confirmation (--confirm)")
        
        # Setup/auth already validated by decorator
        profile_manager = get_profile_manager_from_context(ctx)
        config = profile_manager.load_config()
        api_client = APIClient(config['api_gateway_url'], profile_manager)
        
        output_status(f"Deleting file(s) at '{file_path}'...", json_output)
        
        # Call API
        result = api_client.delete_file(database_id, asset_id, {
            "filePath": file_path,
            "isPrefix": prefix,
            "confirmPermanentDelete": True
        })
        
        def format_delete_result(data):
            """Format delete result for CLI display."""
            lines = []
            lines.append(f"  Path: {file_path}")
            if prefix:
                lines.append("  Operation: Delete all files under prefix")
            
            if data.get('affectedFiles'):
                affected_count = len(data['affectedFiles'])
                lines.append(f"  Files deleted: {affected_count}")
            
            return '\n'.join(lines)
        
        output_result(
            result,
            json_output,
            success_message="✓ File(s) deleted permanently!",
            cli_formatter=format_delete_result
        )
        
        return result
        
    except (AssetNotFoundError, InvalidAssetDataError) as e:
        # Only handle command-specific business logic errors
        output_error(e, json_output, error_type="File Deletion Error")
        raise click.ClickException(str(e))