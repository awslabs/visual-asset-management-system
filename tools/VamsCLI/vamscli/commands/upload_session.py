"""Upload session commands for VamsCLI (#1528).

A resumable upload is tracked by a session on the server and by a small local journal of where the
files are. These commands list and inspect the caller's sessions, resume one that stopped, and cancel
one. Starting an upload is `vamscli file upload` (or `sync file push`).

Resume and cancel are driven by the `canResume` and `canAbort` decisions the API returns for the
caller; the CLI does not work out a permission itself, and the API enforces every call.
"""

import sys
from pathlib import Path
from typing import Any, Dict, List

import click

from ..constants import DEFAULT_ASYNC_INGESTION_TIMEOUT_SECONDS, DEFAULT_PARALLEL_UPLOADS, DEFAULT_RETRY_ATTEMPTS
from ..utils.api_client import APIClient
from ..utils.confirmation import confirm_destructive_action
from ..utils.decorators import (
    get_profile_manager_from_context, invoked_from_another_command, requires_setup_and_auth,
)
from ..utils.exceptions import (
    PermissionDeniedError, UploadJournalError, UploadSessionBusyError, UploadSessionError,
    UploadSessionExpiredError, UploadSessionNotFoundError,
)
from ..utils.json_output import output_error, output_result, output_status
from ..utils.logging import log_debug
from ..utils.upload_journal import UploadJournal, check_binding, valid_session_id
from ..utils.upload_manager import failed_file_reasons, format_duration
from ..utils.upload_session_cli import (
    api_base_of, build_options, format_resume_lines, run_session_adopt, run_session_resume, user_of,
)
from ..constants import UPLOAD_SESSION_FINAL_STATES, UPLOAD_SESSION_JOURNAL_DIR_NAME, UPLOAD_SESSION_STATES

CANCEL_DENIED_MESSAGE = (
    "Your role does not include the grant to cancel upload sessions (POST /uploads/sessions/{uploadId}/cancel). "
    "Ask an administrator to add it to your role. The session expires on its own at its expiry time."
)

CANCEL_BUSY_MESSAGE = "The upload is being finalised; try again in a minute."


@click.group('upload-session')
def upload_session():
    """List, inspect, resume and cancel resumable upload sessions."""
    pass


def _client(ctx: click.Context):
    profile_manager = get_profile_manager_from_context(ctx)
    config = profile_manager.load_config()
    return profile_manager, APIClient(config['api_gateway_url'], profile_manager)


def _session_id(value: str) -> str:
    if not valid_session_id(value):
        raise click.UsageError("SESSION_ID must be an upload session id (a lowercase UUID).")
    return value


def _line(session: Dict[str, Any]) -> str:
    return (f"{session.get('uploadId')}  {session.get('status'):<22} {session.get('databaseId')}/"
            f"{session.get('assetId')}  files={session.get('fileCount', 0)}  expires={session.get('expiresAt')}")


def _journal_missing(profile_manager, session_id: str) -> bool:
    """True when this machine holds no journal file for the session (as opposed to a damaged one)."""
    return not (Path(profile_manager.profile_dir) / UPLOAD_SESSION_JOURNAL_DIR_NAME / f"{session_id}.jsonl").exists()


def _local_state(profile_manager, session_id: str) -> bool:
    try:
        return UploadJournal.load(Path(profile_manager.profile_dir), session_id).is_open
    except UploadJournalError:
        return False


@upload_session.command('list')
@click.option('-d', '--database', 'database_id', help='Only sessions of this database')
@click.option('-a', '--asset', 'asset_id', help='Only sessions of this asset')
@click.option('--status', type=click.Choice(UPLOAD_SESSION_STATES), help='Only sessions in this state')
@click.option('--page-size', type=click.IntRange(1, 200), help='Sessions per page (default 50, at most 200)')
@click.option('--starting-token', help='Pagination token from a previous page')
@click.option('--auto-paginate', is_flag=True, help='Fetch every page')
@click.option('--json-output', is_flag=True, help='Output API response as JSON')
@click.pass_context
@requires_setup_and_auth
def list_sessions(ctx, database_id, asset_id, status, page_size, starting_token, auto_paginate, json_output):
    """List your upload sessions, newest first.

    Each row carries `canResume` and `canAbort`, the API's decisions for you, and `localState`: true when
    this machine holds the saved state needed to resume it without the original paths.
    """
    try:
        profile_manager, api_client = _client(ctx)
        output_status("Listing upload sessions...", json_output)
        sessions: List[Dict[str, Any]] = []
        token = starting_token
        while True:
            page = api_client.list_upload_sessions(status=status, database_id=database_id, asset_id=asset_id,
                                                   page_size=page_size, next_token=token)
            sessions.extend(page.get('sessions') or [])
            token = page.get('nextToken')
            if not (auto_paginate and token):
                break
        for session in sessions:
            session['localState'] = _local_state(profile_manager, session.get('uploadId', ''))
        result: Dict[str, Any] = {'sessions': sessions}
        if token:
            result['nextToken'] = token

        def fmt(data):
            rows = data['sessions']
            if not rows:
                return "No upload sessions."
            lines = [_line(r) + ("  [saved state]" if r.get('localState')
                                 else "  [no saved state here: resume with --root <dir>]"
                                 if r.get('canResume') else "") for r in rows]
            if data.get('nextToken'):
                lines.append(f"More sessions are available. Next page: --starting-token {data['nextToken']}")
            return "\n".join(lines)

        output_result(result, json_output, cli_formatter=fmt)
        return result
    except UploadSessionError as e:
        output_error(e, json_output, error_type="Upload Session Error")
        raise click.ClickException(str(e))


def _trigger_gap_lines(gaps: Any) -> List[str]:
    """The text view of `filesNotLaunchedByTriggers`: the files workflow triggers did not launch (one trigger starts
    at most 100 runs for one session). The API names only workflows the caller may read and counts the others."""
    if not isinstance(gaps, dict) or not gaps.get('totalFiles'):
        return []
    total = gaps.get('totalFiles')
    lines = [f"  Workflow triggers did not launch {total} {'file' if total == 1 else 'files'} "
             f"(one trigger starts at most 100 runs per session):"]
    for workflow in gaps.get('workflows') or []:
        count = workflow.get('filesNotLaunched')
        lines.append(f"    {workflow.get('databaseId')}/{workflow.get('workflowId')}: "
                     f"{count} {'file' if count == 1 else 'files'}")
    others = gaps.get('otherWorkflows') or 0
    if others:
        lines.append(f"    {others} other {'workflow' if others == 1 else 'workflows'} you cannot read")
    return lines


@upload_session.command('get')
@click.argument('session_id')
@click.option('--files', 'show_files', is_flag=True, help='Also list the files of the session')
@click.option('--state', help='With --files: only files in this state (PENDING, UPLOADED, FAILED, ...)')
@click.option('--page-size', type=click.IntRange(1, 500), help='With --files: files per page')
@click.option('--starting-token', help='With --files: pagination token from a previous page')
@click.option('--json-output', is_flag=True, help='Output API response as JSON')
@click.pass_context
@requires_setup_and_auth
def get_session(ctx, session_id, show_files, state, page_size, starting_token, json_output):
    """Show one upload session: its state, counters, `canResume` and `canAbort`."""
    try:
        _session_id(session_id)
        profile_manager, api_client = _client(ctx)
        output_status("Getting the upload session...", json_output)
        result = api_client.get_upload_session(session_id)
        result['localState'] = _local_state(profile_manager, session_id)
        if show_files:
            page = api_client.list_upload_session_files(session_id, state=state, page_size=page_size,
                                                        next_token=starting_token)
            result['files'] = page.get('files') or []
            if page.get('nextToken'):
                result['filesNextToken'] = page['nextToken']

        def fmt(data):
            lines = [_line(data),
                     f"  mode={data.get('completionMode')}  checksum={data.get('checksumAlgorithm')}  "
                     f"bytes declared={data.get('totalBytesDeclared')}",
                     f"  canResume={data.get('canResume')}  canAbort={data.get('canAbort')}  "
                     f"saved local state={'yes' if data.get('localState') else 'no'}"]
            if data.get('canResume') and not data.get('localState'):
                lines.append(f"  continue from this machine with: vamscli upload-session resume {data.get('uploadId')} "
                             f"--root <dir>")
            counters = data.get('counters')
            if counters:
                lines.append("  " + "  ".join(f"{k}={v}" for k, v in counters.items()))
            lines.extend(_trigger_gap_lines(data.get('filesNotLaunchedByTriggers')))
            for f in data.get('files') or []:
                lines.append(f"    {f.get('state'):<9} {f.get('relativeKey')}"
                             + (f"  ({(f.get('error') or {}).get('message')})" if f.get('error') else ""))
            if data.get('filesNextToken'):
                lines.append(f"  More files: --starting-token {data['filesNextToken']}")
            return "\n".join(lines)

        output_result(result, json_output, cli_formatter=fmt)
        return result
    except UploadSessionNotFoundError as e:
        output_error(e, json_output, error_type="Upload Session Not Found")
        raise click.ClickException(str(e))
    except UploadSessionError as e:
        output_error(e, json_output, error_type="Upload Session Error")
        raise click.ClickException(str(e))
    except click.UsageError:
        raise


@upload_session.command('resume')
@click.argument('session_id')
@click.option('--root', type=click.Path(exists=True, file_okay=False, dir_okay=True),
              help='Local directory the files are under: when it moved since the upload started, or, for a '
                   'session this machine has no saved state for, the directory that holds each file at its '
                   'relative key')
@click.option('--skip-missing', is_flag=True,
              help='For a session without saved state: skip the files that are not under --root instead of '
                   'leaving them pending')
@click.option('--parallel-uploads', type=int, default=DEFAULT_PARALLEL_UPLOADS,
              help=f'Max parallel uploads (default: {DEFAULT_PARALLEL_UPLOADS})')
@click.option('--retry-attempts', type=int, default=DEFAULT_RETRY_ATTEMPTS,
              help=f'Retry attempts per part (default: {DEFAULT_RETRY_ATTEMPTS})')
@click.option('--slow-network', is_flag=True,
              help='Use fewer parallel parts, more retries and longer timeouts')
@click.option('--restart-changed', is_flag=True,
              help='Upload files that changed since the session started in a new session instead of failing them')
@click.option('--verify', is_flag=True,
              help='Check that the session was started with checksums (only such sessions verify parts)')
@click.option('--force-skip', is_flag=True, help='Complete the session over files that cannot be uploaded, skipping them')
@click.option('--async-timeout', type=int, default=DEFAULT_ASYNC_INGESTION_TIMEOUT_SECONDS,
              help=f'Seconds to wait for the session to finish (default: {DEFAULT_ASYNC_INGESTION_TIMEOUT_SECONDS})')
@click.option('--hide-progress', is_flag=True, help='Hide upload progress display')
@click.option('--json-output', is_flag=True, help='Output API response as JSON')
@click.pass_context
@requires_setup_and_auth
def resume(ctx, session_id, root, skip_missing, parallel_uploads, retry_attempts, slow_network, restart_changed, verify,
           force_skip, async_timeout, hide_progress, json_output):
    """Resume an upload session that stopped, sending only the parts the server lacks.

    The saved local state on this machine names the files. Resume is always explicit: `file upload`
    starts a new upload unless it is given --resume.

    A session this machine has no saved state for (started in the web app, on another device, or whose
    state was lost) is continued with --root: each file of the session is looked for at
    <root>/<its relative key>, only the missing parts are sent, and the state is saved here so a later
    resume needs no --root. A file that is not there stays pending (or is skipped with --skip-missing); a
    file of another size counts as changed (see --restart-changed).

    Exits 1 when a file is still not uploaded. An expired sign-in saves the state and exits 1 with
    `failure_class` auth; sign in again and run the same command.
    """
    try:
        _session_id(session_id)
        if json_output:
            hide_progress = True
        profile_manager, api_client = _client(ctx)
        try:
            state = UploadJournal.load(Path(profile_manager.profile_dir), session_id)
        except UploadJournalError:
            if not _journal_missing(profile_manager, session_id):
                raise
            state = None
        if state is not None:
            check_binding(state, profile_manager.profile_name, user_of(profile_manager), api_base_of(profile_manager))
        elif not root:
            raise UploadJournalError(
                f"There is no saved local state for upload session {session_id} on this machine. If it was "
                f"started elsewhere, continue it with: vamscli upload-session resume {session_id} --root <dir> "
                f"(the directory that holds the files at their relative keys).")
        options = build_options(parallel_uploads, retry_attempts, None, slow_network, verify, restart_changed,
                                force_skip, async_timeout, json_output, hide_progress)
        output_status(f"Resuming upload session {session_id}...", json_output or hide_progress)
        if state is None:
            result = run_session_adopt(api_client, profile_manager, session_id, options, root, skip_missing)
        else:
            result = run_session_resume(api_client, profile_manager, state, options, root)

        def fmt(data):
            lines = ["Results:",
                     f"  Successful files: {data['successful_files']}/{data['total_files']}"]
            if data['failed_files']:
                lines.append(f"  Failed files: {data['failed_files']}")
            lines.append(f"  Session state: {data.get('session_status')}")
            lines.append(f"  Duration: {format_duration(data['upload_duration'])}")
            failed = failed_file_reasons(data)
            if failed:
                lines.append("\nFailed files:")
                lines.extend(f"  - {f['relative_key']}: {f['error']}" for f in failed)
            lines.extend(format_resume_lines(data))
            return "\n".join(lines)

        output_result(result, json_output,
                      success_message="✅ Upload completed successfully!" if result.get('overall_success') else None,
                      cli_formatter=fmt)
        if not result.get('overall_success') and not invoked_from_another_command(ctx):
            sys.exit(1)
        return result
    except (UploadSessionError, UploadJournalError) as e:
        log_debug(f"Upload session resume error: {type(e).__name__}: {e}")
        output_error(e, json_output, error_type="Upload Session Error")
        raise click.ClickException(str(e))


def _cleanup_note(result) -> str:
    """What the cancel answer says about the staged parts: empty when they are gone (or the answer says nothing),
    else a sentence that does not claim they are removed. Read from the API's ``cleanup`` field."""
    if isinstance(result, dict) and result.get('cleanup') == 'continuing':
        return ("some uploaded parts are still being removed and the bucket's own rules finish what remains; "
                "nothing more is needed from you")
    return ""


@upload_session.command('cancel')
@click.argument('session_id')
@click.option('--json-output', is_flag=True, help='Output API response as JSON')
@click.pass_context
@requires_setup_and_auth
def cancel(ctx, session_id, json_output):
    """Cancel an upload session: its uploaded parts are discarded and it cannot be resumed.

    Files the session already moved into the asset stay there. The saved local state is removed.
    """
    try:
        _session_id(session_id)
        profile_manager, api_client = _client(ctx)
        try:
            head = api_client.get_upload_session(session_id)
        except UploadSessionExpiredError:
            # The read answers 410 for an expired session. The cancel route answers 202 EXPIRED, which
            # clears the session and lets the saved local state go.
            head = {'status': 'EXPIRED'}
        status = head.get('status')
        if status == 'EXPIRED':
            try:
                result = api_client.cancel_upload_session(session_id)
            except UploadSessionExpiredError:
                result = {'uploadId': session_id, 'status': 'EXPIRED'}
            except PermissionDeniedError:
                raise UploadSessionError(CANCEL_DENIED_MESSAGE, status_code=403)
            result = dict(result)
            result.setdefault('uploadId', session_id)
            # The text follows the API's own cleanup answer: parts still being removed are not reported as removed.
            cleanup_note = _cleanup_note(result)
            result['message'] = (f"The session had expired; {cleanup_note}." if cleanup_note
                                 else "The session had expired and its uploaded parts were removed.")
            UploadJournal.delete(Path(profile_manager.profile_dir), session_id)
            output_result(result, json_output,
                          success_message=f"✅ Upload session {session_id} had expired; its saved state was removed."
                                          + (f" {cleanup_note.capitalize()}" if cleanup_note else ""))
            return result
        if status in UPLOAD_SESSION_FINAL_STATES:
            result = {'uploadId': session_id, 'status': status, 'message': f"The session is already {status}."}
        elif not head.get('canAbort') and status not in ('EXPIRED', 'EXPIRING'):
            raise UploadSessionError(CANCEL_DENIED_MESSAGE, status_code=403)
        else:
            if not confirm_destructive_action(f"Cancel upload session {session_id} and discard its uploaded parts?"):
                raise click.ClickException("Cancel aborted")
            try:
                result = api_client.cancel_upload_session(session_id)
            except PermissionDeniedError:
                raise UploadSessionError(CANCEL_DENIED_MESSAGE, status_code=403)
            except UploadSessionBusyError:
                # The finaliser is moving the files: the cancel is refused until it settles.
                raise UploadSessionBusyError(CANCEL_BUSY_MESSAGE, status_code=409, code='SESSION_COMPLETING')
        UploadJournal.delete(Path(profile_manager.profile_dir), session_id)
        cleanup_note = _cleanup_note(result)
        output_result(result, json_output,
                      success_message=f"✅ Upload session {session_id}: {result.get('status')}"
                                      + (f". {cleanup_note.capitalize()}" if cleanup_note else ""))
        return result
    except UploadSessionNotFoundError as e:
        output_error(e, json_output, error_type="Upload Session Not Found")
        raise click.ClickException(str(e))
    except UploadSessionError as e:
        output_error(e, json_output, error_type="Upload Session Error")
        raise click.ClickException(str(e))
