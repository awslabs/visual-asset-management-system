"""Local state of a resumable upload: an append-only journal per session (#1528, R32).

One JSON-lines file per upload session lives in ``<profile dir>/upload-sessions/<session id>.jsonl``.
The directory is mode 0700 and each file 0600. A file is created exclusively and appended to with
``O_APPEND`` and ``O_NOFOLLOW``, one record per ``os.write``, so a crash leaves at most a torn last
line, which the reader ignores. Nothing is ever rewritten.

The journal holds what a resume needs that the server cannot tell it: where the local files are, what
they looked like (size and modified time), and which profile, user and API the session belongs to.
It holds no URL, token or credential: every record is built from a fixed set of fields, and a part
URL never reaches this module. The server's part list is authoritative, so the journal does not list
uploaded parts.

Paths in the journal are relative to the recorded root. They are checked against the root (the one the
journal names, or the one the user supplies) before any file is read (``resolve_local_path``).
"""

import json
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from ..constants import (
    UPLOAD_SESSION_ID_PATTERN, UPLOAD_SESSION_JOURNAL_DIR_NAME, UPLOAD_SESSION_JOURNAL_VERSION,
)
from .exceptions import UploadJournalError
from .logging import OWNER_ONLY_DIR_MODE, OWNER_ONLY_FILE_MODE, restrict_path

_SESSION_ID_RE = re.compile(UPLOAD_SESSION_ID_PATTERN)

RECORD_SESSION = "session"
RECORD_FILE = "file"
RECORD_FILE_STATE = "file_state"
RECORD_INTERRUPTED = "interrupted"
RECORD_FINAL = "final"

# The fields of each record kind. A record carries no other key, which is how the journal stays free of
# URLs and tokens whatever a caller passes in.
_FIELDS = {
    RECORD_SESSION: ("v", "session_id", "profile", "user", "api_base", "database_id", "asset_id", "root",
                     "created_at", "part_size_bytes", "checksum", "completion_mode", "client_request_id",
                     "source", "directory_asset_location"),
    RECORD_FILE: ("relative_key", "local", "size", "mtime_ns", "file_id", "part_size_bytes", "part_count"),
    RECORD_FILE_STATE: ("file_id", "relative_key", "state", "error"),
    RECORD_INTERRUPTED: ("failure_class", "message"),
    RECORD_FINAL: ("status",),
}


def _masked(text: Optional[str]) -> Optional[str]:
    """Failure text for a record: URL query strings and ``X-Amz-`` values masked (the function every
    printed failure reason goes through) and cut to 300 characters. None when there is nothing to keep."""
    if not text:
        return None
    from .upload_manager import _failure_reason  # lazy: upload_manager is the heavier module
    return _failure_reason(text)[:300] or None


def valid_session_id(session_id: Any) -> bool:
    """True for a lowercase UUID, the only shape a session id has and the only one used in a path."""
    return isinstance(session_id, str) and bool(_SESSION_ID_RE.match(session_id))


def journal_directory(profile_dir: Path) -> Path:
    return Path(profile_dir) / UPLOAD_SESSION_JOURNAL_DIR_NAME


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        view = view[written:]


def resolve_local_path(root: Path, relative: str) -> Path:
    """The local file a journal entry names, confined to ``root``.

    The entry must be relative with no ``..`` segment, and the real path of the result (symlinks
    resolved) must stay inside the real path of the root. Raises ``UploadJournalError`` otherwise, so a
    journal that was edited, or a link that now points elsewhere, never makes the CLI read a file
    outside the directory the user chose.
    """
    if not isinstance(relative, str) or not relative or os.path.isabs(relative) or "\x00" in relative:
        raise UploadJournalError("The saved upload state names a local path that is not relative to its root.")
    parts = Path(relative).parts
    if any(part == ".." for part in parts):
        raise UploadJournalError("The saved upload state names a local path outside its root.")
    real_root = os.path.realpath(root)
    candidate = os.path.realpath(os.path.join(real_root, relative))
    if candidate != real_root and not candidate.startswith(real_root + os.sep):
        raise UploadJournalError("The saved upload state names a local path outside its root.")
    return Path(candidate)


class JournalState:
    """What a journal says, read from its records."""

    def __init__(self, path: Path):
        self.path = path
        self.session: Dict[str, Any] = {}
        self.files: Dict[str, Dict[str, Any]] = {}  # relative_key -> file record
        self.file_states: Dict[str, Dict[str, Any]] = {}  # file_id -> last state record
        self.interrupted: Optional[Dict[str, Any]] = None
        self.final: Optional[str] = None

    @property
    def session_id(self) -> str:
        return self.session.get("session_id", "")

    @property
    def is_open(self) -> bool:
        return self.final is None


class UploadJournal:
    """The append-only journal of one upload session."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._fd: Optional[int] = None

    # -- creation and appending ------------------------------------------------------------------

    @classmethod
    def create(cls, profile_dir: Path, header: Dict[str, Any]) -> "UploadJournal":
        """Create the journal of a new session (exclusively: an existing file is an error)."""
        session_id = header.get("session_id")
        if not valid_session_id(session_id):
            raise UploadJournalError("The upload session id is not a valid identifier.")
        directory = journal_directory(profile_dir)
        directory.mkdir(parents=True, exist_ok=True, mode=OWNER_ONLY_DIR_MODE)
        restrict_path(directory, OWNER_ONLY_DIR_MODE)
        path = directory / f"{session_id}.jsonl"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        try:
            fd = os.open(path, flags, OWNER_ONLY_FILE_MODE)
        except FileExistsError:
            raise UploadJournalError("The saved state of this upload session already exists.")
        journal = cls(path)
        journal._fd = fd
        restrict_path(path, OWNER_ONLY_FILE_MODE)
        record = dict(header)
        record["v"] = UPLOAD_SESSION_JOURNAL_VERSION
        journal.append(RECORD_SESSION, record)
        return journal

    @classmethod
    def open_existing(cls, profile_dir: Path, session_id: str) -> "UploadJournal":
        """Open an existing journal for appending (never following a symlink)."""
        if not valid_session_id(session_id):
            raise UploadJournalError("The upload session id is not a valid identifier.")
        path = journal_directory(profile_dir) / f"{session_id}.jsonl"
        try:
            flags = os.O_WRONLY | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
            fd = os.open(path, flags)
        except FileNotFoundError:
            raise UploadJournalError(
                f"There is no saved local state for upload session {session_id} on this machine.")
        except OSError as e:
            raise UploadJournalError(f"The saved upload state cannot be opened: {e.strerror or e}")
        journal = cls(path)
        journal._fd = fd
        return journal

    @staticmethod
    def _line(kind: str, fields: Dict[str, Any]) -> bytes:
        record: Dict[str, Any] = {"t": kind}
        for key in _FIELDS[kind]:
            if key in fields and fields[key] is not None:
                record[key] = fields[key]
        if kind != RECORD_SESSION:
            record["at"] = int(time.time())
        return (json.dumps(record, separators=(",", ":"), sort_keys=True) + "\n").encode("utf-8")

    def append(self, kind: str, fields: Dict[str, Any]) -> None:
        """Append one record. Only the fields of its kind are written."""
        if self._fd is None:
            raise UploadJournalError("The upload state is closed.")
        _write_all(self._fd, self._line(kind, fields))

    def append_many(self, kind: str, rows: List[Dict[str, Any]]) -> None:
        """Append several records of one kind with as few writes as possible (a few hundred per write)."""
        if self._fd is None:
            raise UploadJournalError("The upload state is closed.")
        for start in range(0, len(rows), 200):
            _write_all(self._fd, b"".join(self._line(kind, row) for row in rows[start:start + 200]))

    def close(self) -> None:
        if self._fd is not None:
            try:
                os.close(self._fd)
            finally:
                self._fd = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # -- convenience records ---------------------------------------------------------------------

    def record_file(self, relative_key: str, local: str, size: int, mtime_ns: int,
                    file_id: Optional[str] = None, part_size_bytes: Optional[int] = None,
                    part_count: Optional[int] = None) -> None:
        self.append(RECORD_FILE, {"relative_key": relative_key, "local": local, "size": size,
                                  "mtime_ns": mtime_ns, "file_id": file_id,
                                  "part_size_bytes": part_size_bytes, "part_count": part_count})

    def record_file_state(self, file_id: str, relative_key: str, state: str, error: Optional[str] = None) -> None:
        self.append(RECORD_FILE_STATE, {"file_id": file_id, "relative_key": relative_key, "state": state,
                                        "error": _masked(error)})

    def record_interrupted(self, failure_class: Optional[str], message: str = "") -> None:
        self.append(RECORD_INTERRUPTED, {"failure_class": failure_class, "message": _masked(message)})

    def record_final(self, status: str) -> None:
        self.append(RECORD_FINAL, {"status": status})

    # -- reading ---------------------------------------------------------------------------------

    @staticmethod
    def _records(path: Path) -> Iterator[Dict[str, Any]]:
        try:
            with open(path, "rb") as handle:
                lines = handle.read().split(b"\n")
        except OSError as e:
            raise UploadJournalError(f"The saved upload state cannot be read: {e.strerror or e}")
        for index, raw in enumerate(lines):
            if not raw.strip():
                continue
            try:
                record = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                if index >= len(lines) - 2:
                    continue  # a torn last line
                raise UploadJournalError("The saved upload state is damaged.")
            if isinstance(record, dict) and isinstance(record.get("t"), str):
                yield record

    @classmethod
    def load(cls, profile_dir: Path, session_id: str) -> JournalState:
        if not valid_session_id(session_id):
            raise UploadJournalError("The upload session id is not a valid identifier.")
        path = journal_directory(profile_dir) / f"{session_id}.jsonl"
        if path.is_symlink() or not path.is_file():
            raise UploadJournalError(
                f"There is no saved local state for upload session {session_id} on this machine.")
        return cls.read(path)

    @classmethod
    def read(cls, path: Path) -> JournalState:
        state = JournalState(Path(path))
        for record in cls._records(Path(path)):
            kind = record["t"]
            if kind == RECORD_SESSION:
                state.session = record
            elif kind == RECORD_FILE and isinstance(record.get("relative_key"), str):
                previous = state.files.get(record["relative_key"], {})
                state.files[record["relative_key"]] = {**previous, **record}
            elif kind == RECORD_FILE_STATE and isinstance(record.get("file_id"), str):
                state.file_states[record["file_id"]] = record
            elif kind == RECORD_INTERRUPTED:
                state.interrupted = record
            elif kind == RECORD_FINAL:
                state.final = record.get("status")
        if not valid_session_id(state.session.get("session_id")):
            raise UploadJournalError("The saved upload state has no valid session record.")
        return state

    @classmethod
    def list_states(cls, profile_dir: Path) -> List[JournalState]:
        """Every readable journal of the profile, newest first. A damaged one is skipped."""
        directory = journal_directory(profile_dir)
        if not directory.is_dir():
            return []
        states: List[JournalState] = []
        for entry in directory.glob("*.jsonl"):
            if entry.is_symlink() or not valid_session_id(entry.stem):
                continue
            try:
                states.append(cls.read(entry))
            except UploadJournalError:
                continue
        states.sort(key=lambda s: s.session.get("created_at", ""), reverse=True)
        return states

    @classmethod
    def delete(cls, profile_dir: Path, session_id: str) -> None:
        """Remove the journal of a session that finished or was cancelled."""
        if not valid_session_id(session_id):
            return
        path = journal_directory(profile_dir) / f"{session_id}.jsonl"
        try:
            path.unlink()
        except OSError:
            pass


LOCK_STALE_SECONDS = 24 * 3600


def _process_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        return True  # cannot tell cheaply: the age limit frees a lock left by a dead process
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


class SessionLock:
    """An advisory lock so two vamscli processes do not drive one session at once (``<id>.lock`` beside
    the journal, holding the process id). A lock whose process is gone, or that is older than a day, is
    taken over. The server's part list stays authoritative, so the lock only avoids duplicate transfers."""

    def __init__(self, profile_dir: Path, session_id: str):
        if not valid_session_id(session_id):
            raise UploadJournalError("The upload session id is not a valid identifier.")
        directory = journal_directory(profile_dir)
        directory.mkdir(parents=True, exist_ok=True, mode=OWNER_ONLY_DIR_MODE)
        self.path = directory / f"{session_id}.lock"
        self._held = False

    def acquire(self) -> "SessionLock":
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        for _attempt in range(2):
            try:
                fd = os.open(self.path, flags, OWNER_ONLY_FILE_MODE)
            except FileExistsError:
                if self._stale():
                    try:
                        self.path.unlink()
                    except OSError:
                        pass
                    continue
                raise UploadJournalError(
                    "Another vamscli process is already working on this upload session. Wait for it to "
                    "finish, or stop it and run the command again.")
            try:
                os.write(fd, str(os.getpid()).encode("ascii"))
            finally:
                os.close(fd)
            self._held = True
            return self
        raise UploadJournalError("The upload session is locked by another vamscli process.")

    def _stale(self) -> bool:
        try:
            age = time.time() - self.path.stat().st_mtime
            pid = int(self.path.read_text().strip() or "0")
        except (OSError, ValueError):
            return True
        return age > LOCK_STALE_SECONDS or not _process_alive(pid)

    def release(self) -> None:
        if self._held:
            self._held = False
            try:
                self.path.unlink()
            except OSError:
                pass

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *exc):
        self.release()


def check_binding(state: JournalState, profile: str, user: Optional[str], api_base: str) -> None:
    """Refuse a journal that belongs to another profile, user or API.

    A journal names the session of one profile on one API for one user. Resuming it under another
    profile would send the session id to a different API, or to the same API as a different user, and
    the answer would be a confusing "not found".
    """
    session = state.session
    if session.get("profile") != profile:
        raise UploadJournalError(
            f"This upload session was started with profile '{session.get('profile')}'. "
            f"Resume it with --profile {session.get('profile')}.")
    if (session.get("api_base") or "").rstrip("/") != (api_base or "").rstrip("/"):
        raise UploadJournalError("This upload session belongs to a different VAMS API than the one this profile uses.")
    if session.get("user") and user and session.get("user") != user:
        raise UploadJournalError("This upload session was started by a different user.")
