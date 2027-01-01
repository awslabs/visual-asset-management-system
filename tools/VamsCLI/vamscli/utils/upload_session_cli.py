"""Helpers the upload commands share for resumable upload sessions (#1528): options, the progress
callback, finding the session a ``--resume`` means, and the text lines about a session."""

import os
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import click

from ..constants import DEFAULT_ASYNC_INGESTION_TIMEOUT_SECONDS
from .exceptions import UploadJournalError, UploadSessionError
from .upload_journal import JournalState, UploadJournal, check_binding, valid_session_id
from .upload_session_manager import (
    SessionUploader, UploadSessionOptions, parse_size, resume_command_for, session_uploads_available,
)


def parse_part_size(value: Optional[str]) -> Optional[int]:
    """The bytes of a ``--part-size`` value, or None. A bad value is a usage error."""
    if value in (None, ""):
        return None
    try:
        return parse_size(value)
    except ValueError as error:
        raise click.UsageError(f"--part-size: {error}")


def status_callback(json_output: bool, hide_progress: bool) -> Optional[Callable[[str], None]]:
    """Progress lines for text mode, on stderr so they never mix with a result; none for JSON."""
    if json_output or hide_progress:
        return None

    def show(text: str) -> None:
        click.echo(text, err=True)

    return show


def build_options(parallel_uploads: int, retry_attempts: int, part_size: Optional[str], slow_network: bool,
                  verify: bool, restart_changed: bool, force_skip: bool, async_timeout: Optional[int],
                  json_output: bool, hide_progress: bool, verify_algorithm: Optional[str] = None
                  ) -> UploadSessionOptions:
    return UploadSessionOptions(
        parallel_uploads=parallel_uploads, retry_attempts=retry_attempts,
        part_size_bytes=parse_part_size(part_size), slow_network=slow_network, verify=verify,
        restart_changed=restart_changed, force_skip=force_skip,
        verify_algorithm={"sha256": "SHA-256", "crc32c": "CRC32C"}.get(verify_algorithm or ""),
        completion_timeout=async_timeout or DEFAULT_ASYNC_INGESTION_TIMEOUT_SECONDS,
        status_callback=status_callback(json_output, hide_progress))


def user_of(profile_manager) -> Optional[str]:
    try:
        user = (profile_manager.load_auth_profile() or {}).get("user_id")
        return user if isinstance(user, str) else None
    except Exception:
        return None


def api_base_of(profile_manager) -> str:
    try:
        return str((profile_manager.load_config() or {}).get("api_gateway_url", ""))
    except Exception:
        return ""


def open_journals(profile_manager, database_id: Optional[str] = None, asset_id: Optional[str] = None
                  ) -> List[JournalState]:
    """The unfinished journals of this profile, API and user (newest first), optionally for one asset."""
    states = []
    for state in UploadJournal.list_states(Path(profile_manager.profile_dir)):
        if not state.is_open:
            continue
        try:
            check_binding(state, profile_manager.profile_name, user_of(profile_manager),
                          api_base_of(profile_manager))
        except UploadJournalError:
            continue
        if database_id and state.session.get("database_id") != database_id:
            continue
        if asset_id and state.session.get("asset_id") != asset_id:
            continue
        states.append(state)
    return states


def find_journal(profile_manager, database_id: str, asset_id: str, session_id: Optional[str] = None,
                 root: Optional[str] = None) -> JournalState:
    """The journal ``--resume`` or ``--session-id`` names. Raises UploadJournalError when there is none, or
    when several match and nothing says which."""
    if session_id:
        if not valid_session_id(session_id):
            raise UploadJournalError("--session-id is not a valid upload session id.")
        state = UploadJournal.load(Path(profile_manager.profile_dir), session_id)
        check_binding(state, profile_manager.profile_name, user_of(profile_manager), api_base_of(profile_manager))
        if state.session.get("database_id") != database_id or state.session.get("asset_id") != asset_id:
            raise UploadJournalError("That upload session belongs to a different asset.")
        return state
    candidates = open_journals(profile_manager, database_id, asset_id)
    if root:
        real = str(Path(root).resolve())
        narrowed = [s for s in candidates if s.session.get("root") == real]
        candidates = narrowed or candidates
    if not candidates:
        raise UploadJournalError(
            f"No unfinished upload session of this asset was found on this machine. "
            f"List them with `vamscli upload-session list -d {database_id} -a {asset_id}`.")
    if len(candidates) > 1:
        ids = ", ".join(s.session_id for s in candidates[:5])
        raise UploadJournalError(
            f"{len(candidates)} unfinished upload sessions match this asset ({ids}). Choose one with --session-id.")
    return candidates[0]


def resume_hint(profile_manager, database_id: str, asset_id: str) -> Optional[str]:
    """A text-mode hint when this asset has an unfinished upload session on this machine."""
    try:
        states = open_journals(profile_manager, database_id, asset_id)
    except Exception:
        return None
    if not states:
        return None
    session_id = states[0].session_id
    return (f"An unfinished upload session ({session_id}) exists for this asset. "
            f"Continue it with `{resume_command_for(profile_manager.profile_name, session_id)}` "
            f"or add --resume to this command. This command starts a new upload.")


def format_resume_lines(result: Dict[str, Any]) -> List[str]:
    """Text lines that tell the person how to continue an upload that stopped."""
    lines: List[str] = []
    if result.get("resumable") and result.get("upload_session_id"):
        lines.append("")
        lines.append(f"The upload session {result['upload_session_id']} is still open.")
        if result.get("failure_class"):
            lines.append(f"  Reason class: {result['failure_class']}")
        if result.get("resume_command"):
            lines.append(f"  Continue with: {result['resume_command']}")
    status = result.get("session_status")
    if result.get("upload_session_id") and status and status not in ("OPEN", "COMPLETED", "COMPLETING"):
        reason = result.get("session_status_reason")
        lines.append("")
        if status == "NOT_FOUND":
            lines.append(f"The upload session {result['upload_session_id']} was not found. Its asset may have been "
                         "archived or deleted, or you can no longer read it. It cannot be resumed.")
        else:
            lines.append(f"The upload session {result['upload_session_id']} is {status}"
                         + (f" (reason: {reason})." if reason else ".") + " It cannot be resumed.")
    if result.get("session_note"):
        lines.append(result["session_note"])
    return lines


def require_session_feature(profile_manager) -> None:
    if not session_uploads_available(profile_manager):
        raise UploadSessionError(
            "Resumable upload sessions are not available for this deployment, so --resume and --session-id "
            "cannot be used. If it was enabled after you signed in, run 'vamscli auth login'.")


def common_local_root(files) -> Path:
    """The directory a list of files shares (the parent of one file, or the deepest common parent)."""
    parents = [os.path.dirname(os.path.realpath(str(f.local_path))) for f in files]
    try:
        return Path(os.path.commonpath(parents))
    except ValueError:  # different drives
        return Path(parents[0])


def run_session_new(api_client, profile_manager, files, database_id: str, asset_id: str,
                    options: UploadSessionOptions, root: Path, source: str = "file upload") -> Dict[str, Any]:
    return SessionUploader(api_client, profile_manager, options).upload_new(files, database_id, asset_id, root, source)


def run_session_resume(api_client, profile_manager, state: JournalState, options: UploadSessionOptions,
                       root: Optional[str] = None, skip_missing: bool = False) -> Dict[str, Any]:
    return SessionUploader(api_client, profile_manager, options).resume(state, Path(root) if root else None,
                                                                        skip_missing)


def run_session_adopt(api_client, profile_manager, session_id: str, options: UploadSessionOptions,
                      root: str, skip_missing: bool = False,
                      expected=None) -> Dict[str, Any]:
    """Continue a session this machine has no saved state for, from the API and ``root``."""
    return SessionUploader(api_client, profile_manager, options).adopt(session_id, Path(root), skip_missing, expected)
