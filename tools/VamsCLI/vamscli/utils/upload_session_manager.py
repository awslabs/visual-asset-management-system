"""Resumable, session-based uploads for the CLI (#1528, R31-R37).

``SessionUploader`` drives the ``/uploads/sessions`` API: it creates a session, registers the files in
batches, asks for part URLs, sends each part with exactly the bytes the server signed, completes each
file, completes the session and waits for its outcome. State that the server cannot give back (where the
local files are, and what they looked like) is kept in an append-only journal (``upload_journal``). The
server's part list is the authority on what is uploaded, so a resume asks the server which parts are
missing and sends only those.

Failures that stop an upload are classed, and the journal keeps the session open so it can be resumed:

* ``auth``: the sign-in expired. The run stops, saves its state, and re-raises the error with the
  `failure_class`, `resumable`, `upload_session_id` and `resume_command` fields.
* ``network``: the API or S3 could not be reached.
* ``expired``: the session expired on the server (its parts were removed). Not resumable.
* ``changed_file``: a local file differs from the one that was registered.

A part URL is a credential. It lives only in memory, is never passed to a logger, and error text built
from an S3 answer carries the status and error code only.
"""

import asyncio
import base64
import functools
import hashlib
import os
import random
import time
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

import aiofiles
import aiohttp

from ..constants import (
    DEFAULT_ASYNC_INGESTION_TIMEOUT_SECONDS, DEFAULT_PARALLEL_UPLOADS, DEFAULT_PROFILE_NAME,
    DEFAULT_RETRY_ATTEMPTS, FAILURE_CLASS_AUTH, FAILURE_CLASS_CHANGED_FILE, FAILURE_CLASS_EXPIRED,
    FAILURE_CLASS_NETWORK, FEATURE_UPLOADSESSIONS, UPLOAD_SESSION_API_RETRIES,
    UPLOAD_SESSION_CHECKSUM_VERIFY, UPLOAD_SESSION_DEFAULT_LIMITS, UPLOAD_SESSION_DEFAULT_RETRY_AFTER_SECONDS,
    UPLOAD_SESSION_FINAL_STATES, UPLOAD_SESSION_MAX_PART_SIZE_BYTES, UPLOAD_SESSION_PART_TIMEOUT_SECONDS,
    UPLOAD_SESSION_SLOW_NETWORK_EXTRA_RETRIES, UPLOAD_SESSION_SLOW_NETWORK_PARALLEL,
    UPLOAD_SESSION_SLOW_NETWORK_PART_SIZE_BYTES, UPLOAD_SESSION_SLOW_PART_TIMEOUT_SECONDS,
)
from .exceptions import (
    APIUnavailableError, AuthenticationError, GlobalInfrastructureError, OverrideTokenError,
    RateLimitExceededError, RetryExhaustedError, TokenExpiredError,
    PermissionDeniedError, UploadJournalError, UploadSessionConflictError, UploadSessionError,
    UploadSessionExpiredError, UploadSessionNetworkError, UploadSessionNotFoundError,
    UploadSessionsRefusedError, UploadSessionsUnavailableError,
)
from .file_processor import FileInfo, format_file_size
from .logging import log_debug, log_warning
from .upload_journal import (
    SessionLock, UploadJournal, JournalState, check_binding, resolve_local_path,
)
from .upload_manager import _failed_file_errors, _failure_reason, _s3_error_field

# Reasons of a register result that never succeed on retry, in words a person can act on.
_REGISTER_REASONS = {
    "differentFileAtSameKey": "another file with a different size is already registered at this path in the session",
    "sessionLimit": "the session cannot hold more files or bytes (a limit of this deployment)",
    "keyTooLong": "the file path is too long",
    "sessionNotOpen": "the session is no longer open",
}

# How many times one file is completed again after the server reports missing parts.
MAX_COMPLETE_ROUNDS = 4
# Seconds to wait before completing a file again when the server answered partsChanged (another upload of
# the file was still sending parts), times the round number.
PARTS_CHANGED_WAIT_SECONDS = 5.0
# Attempts to register files the server answered `notAttempted` or `error` for.
MAX_REGISTER_ROUNDS = 6
# Refreshes of an expired part URL for one part.
MAX_URL_REFRESHES = 3
_SMALL_FILE_GROUP = 100
# Files per call of the several-files part-URL route in missing mode (the server's cap).
_MULTI_MISSING_GROUP = 200
_FILE_STATES_UPLOADED = ("UPLOADED", "MOVING", "DONE")
_FILE_STATES_TERMINAL_OTHER = ("SKIPPED", "CANCELLED", "EXPIRED")
_AUTH_ERRORS = (AuthenticationError, TokenExpiredError, OverrideTokenError)
_NETWORK_GLOBAL_ERRORS = (APIUnavailableError, RetryExhaustedError, RateLimitExceededError)


# Profiles whose feature list was already re-read in this process (see SessionUploader._refresh_session_switch).
_SWITCH_REFRESHED: set = set()

def tls_context():
    """The TLS context for part uploads: the default, or one that trusts the CA bundle the environment
    names (REQUESTS_CA_BUNDLE, then SSL_CERT_FILE), as the API calls do. None means the default."""
    bundle = os.environ.get("REQUESTS_CA_BUNDLE") or os.environ.get("SSL_CERT_FILE")
    if not bundle:
        return None
    import ssl
    return ssl.create_default_context(cafile=bundle)


def parse_size(text: str) -> int:
    """Bytes in a size such as ``64MiB``, ``64M``, ``1.5GiB`` or ``5242880`` (binary multiples)."""
    value = str(text).strip().lower().replace(" ", "")
    units = {"k": 1024, "m": 1024 ** 2, "g": 1024 ** 3}
    for suffix in ("ib", "b"):
        if value.endswith(suffix) and len(value) > len(suffix) and value[-len(suffix) - 1:-len(suffix)] in units:
            value = value[:-len(suffix)]
            break
    multiplier = 1
    if value and value[-1] in units:
        multiplier = units[value[-1]]
        value = value[:-1]
    try:
        number = float(value)
    except ValueError:
        raise ValueError(f"'{text}' is not a size. Use bytes or a value such as 64MiB.")
    if number <= 0:
        raise ValueError("A part size must be greater than zero.")
    return int(number * multiplier)


def plan_part_count(size: int, part_size: int) -> int:
    return 0 if size <= 0 else -(-size // part_size)


def validate_part_size(part_size: Optional[int], limits: Dict[str, Any]) -> None:
    """Check a requested part size against the limits (S3's minimum and maximum part size)."""
    if part_size is None:
        return
    minimum = int(limits.get("minPartSizeBytes") or UPLOAD_SESSION_DEFAULT_LIMITS["minPartSizeBytes"])
    if part_size < minimum:
        raise UploadSessionError(f"--part-size must be at least {format_file_size(minimum)}.")
    if part_size > UPLOAD_SESSION_MAX_PART_SIZE_BYTES:
        raise UploadSessionError(f"--part-size must be at most {format_file_size(UPLOAD_SESSION_MAX_PART_SIZE_BYTES)}.")


def effective_limits(*sources: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The limits to use: the defaults, then each source in order (later ones win)."""
    limits = dict(UPLOAD_SESSION_DEFAULT_LIMITS)
    for source in sources:
        if isinstance(source, dict):
            for key, value in source.items():
                if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
                    limits[key] = value
    return limits


def session_uploads_available(profile_manager) -> bool:
    """True when the profile's stored feature list says this deployment has upload sessions."""
    try:
        switches = profile_manager.get_feature_switches()
    except Exception:
        return False
    return isinstance(switches, (list, tuple, set)) and FEATURE_UPLOADSESSIONS in switches


def resume_command_for(profile_name: Optional[str], session_id: str) -> str:
    prefix = "vamscli"
    if profile_name and profile_name != DEFAULT_PROFILE_NAME:
        prefix += f" --profile {profile_name}"
    return f"{prefix} upload-session resume {session_id}"


def login_command_for(profile_name: Optional[str]) -> str:
    prefix = "vamscli"
    if profile_name and profile_name != DEFAULT_PROFILE_NAME:
        prefix += f" --profile {profile_name}"
    return f"{prefix} auth login"


class UploadSessionOptions:
    """What the command line asked for."""

    def __init__(self, parallel_uploads: int = DEFAULT_PARALLEL_UPLOADS, retry_attempts: int = DEFAULT_RETRY_ATTEMPTS,
                 part_size_bytes: Optional[int] = None, slow_network: bool = False, verify: bool = False,
                 restart_changed: bool = False, force_skip: bool = False, verify_algorithm: Optional[str] = None,
                 completion_timeout: int = DEFAULT_ASYNC_INGESTION_TIMEOUT_SECONDS,
                 status_callback: Optional[Callable[[str], None]] = None):
        self.parallel_uploads = max(1, int(parallel_uploads))
        self.retry_attempts = max(0, int(retry_attempts))
        self.part_size_bytes = part_size_bytes
        self.slow_network = slow_network
        self.verify = bool(verify or verify_algorithm)
        self.verify_algorithm = verify_algorithm or UPLOAD_SESSION_CHECKSUM_VERIFY
        self.restart_changed = restart_changed
        self.force_skip = force_skip
        self.completion_timeout = max(1, int(completion_timeout))
        self.status_callback = status_callback
        if slow_network:
            self.parallel_uploads = min(self.parallel_uploads, UPLOAD_SESSION_SLOW_NETWORK_PARALLEL)
            self.retry_attempts += UPLOAD_SESSION_SLOW_NETWORK_EXTRA_RETRIES
            if self.part_size_bytes is None:
                self.part_size_bytes = UPLOAD_SESSION_SLOW_NETWORK_PART_SIZE_BYTES

    @property
    def part_timeout(self) -> int:
        return UPLOAD_SESSION_SLOW_PART_TIMEOUT_SECONDS if self.slow_network else UPLOAD_SESSION_PART_TIMEOUT_SECONDS


class _SessionFile:
    """One local file of a session and what is known of it."""

    def __init__(self, info: FileInfo, local: str, mtime_ns: int):
        self.info = info
        self.local = local
        self.size = info.size
        self.mtime_ns = mtime_ns
        self.file_id: Optional[str] = None
        self.part_size: int = 0
        self.part_count: int = 0
        self.state = "new"  # new, registered, uploaded, queued, failed
        self.resuming = False
        self.error: Optional[str] = None
        self.failure_class: Optional[str] = None
        self.changed = False
        # The server holds the file in a final state (skipped, cancelled): it no longer blocks the session.
        self.server_terminal = False
        self.restarted = False

    @property
    def key(self) -> str:
        return self.info.relative_key

    @property
    def blocks_completion(self) -> bool:
        """A failed file the server still holds as pending or failed: the session cannot complete over it
        unless it is skipped, so it stays open for a resume."""
        return self.state != "uploaded" and bool(self.file_id) and not self.server_terminal

    def fail(self, reason: str, failure_class: Optional[str] = None) -> None:
        self.state = "failed"
        self.error = reason
        if failure_class:
            self.failure_class = failure_class


class _FileFailed(Exception):
    """One file cannot be uploaded; the run goes on with the others."""

    def __init__(self, reason: str, failure_class: Optional[str] = None):
        super().__init__(reason)
        self.reason = reason
        self.failure_class = failure_class


class _RunStopped(Exception):
    """A failure that ends the whole run but not through a global error (an expired session, a network
    outage). Carries the class."""

    def __init__(self, error: Exception, failure_class: Optional[str]):
        super().__init__(str(error))
        self.error = error
        self.failure_class = failure_class


# The header a part PUT carries for each checksum algorithm. The value is the one sent for that part in
# `partChecksums`; the API signs the header, so S3 refuses a part whose bytes do not hash to it. No
# `x-amz-sdk-checksum-algorithm` header is sent.
CHECKSUM_HEADERS = {"SHA-256": "x-amz-checksum-sha256", "CRC32C": "x-amz-checksum-crc32c"}
_HASH_CHUNK_BYTES = 1024 * 1024


def require_crc32c():
    """The optional ``crc32c`` module, or a clear error that names how to get it."""
    try:
        import crc32c as module  # optional
    except ImportError:
        raise UploadSessionError(
            "The CRC32C checksum needs the 'crc32c' Python package (pip install crc32c). "
            "Without it use SHA-256, which --verify uses by default.")
    return module


def hash_part_sync(path, start: int, length: int, algorithm: str) -> str:
    """The base64 checksum of ``length`` bytes of a file from ``start``, read in 1 MiB chunks so a part
    of any size is hashed in bounded memory. Raises ValueError when the file is shorter than that."""
    if algorithm == "SHA-256":
        digest = hashlib.sha256()
    elif algorithm == "CRC32C":
        module = require_crc32c()
        crc = 0
    else:
        raise UploadSessionError(f"Unknown checksum algorithm {algorithm}.")
    remaining = length
    with open(path, "rb") as handle:
        handle.seek(start)
        while remaining > 0:
            chunk = handle.read(min(_HASH_CHUNK_BYTES, remaining))
            if not chunk:
                raise ValueError("the local file is shorter than when the upload started")
            remaining -= len(chunk)
            if algorithm == "SHA-256":
                digest.update(chunk)
            else:
                crc = module.crc32c(chunk, crc)
    if algorithm == "SHA-256":
        return base64.b64encode(digest.digest()).decode("ascii")
    return base64.b64encode((crc & 0xFFFFFFFF).to_bytes(4, "big")).decode("ascii")


class SessionUploader:
    """Uploads files through an upload session, or resumes one."""

    def __init__(self, api_client, profile_manager, options: Optional[UploadSessionOptions] = None):
        self.api = api_client
        self.profile_manager = profile_manager
        self.options = options or UploadSessionOptions()
        self.profile_name = getattr(profile_manager, "profile_name", None) or DEFAULT_PROFILE_NAME
        self.profile_dir = Path(getattr(profile_manager, "profile_dir"))
        self._limits: Dict[str, Any] = {}
        self._session: Optional[aiohttp.ClientSession] = None
        self._api_semaphore: Optional[asyncio.Semaphore] = None
        self._part_semaphore: Optional[asyncio.Semaphore] = None
        self._rate_lock: Optional[asyncio.Lock] = None
        self._next_call_at = 0.0
        self._stop: Optional[_RunStopped] = None
        # Set when an upload call answered that the session is no longer open (409 SESSION_NOT_OPEN, 404, 410)
        self._session_closed_hint = False
        self._status_reason: Optional[str] = None
        self._status_read: Optional[tuple] = None
        # Run state
        self.session_id = ""
        self.database_id = ""
        self.asset_id = ""
        self.checksum_algorithm = ""
        self.journal: Optional[UploadJournal] = None
        # Held by a new upload from the moment its session exists, as resume and adopt hold it, so a resume
        # started while this run is still alive is refused instead of sending the same parts at once.
        self._lock: Optional[SessionLock] = None
        self.files: Dict[str, _SessionFile] = {}
        self._bytes_done = 0
        self._queued: Dict[str, _SessionFile] = {}
        self._started = 0.0
        self._last_status = 0.0
        self._total_bytes = 0
        self._root: Optional[Path] = None
        self._network_failures = 0
        self._part_checksums: Dict[Tuple[str, int], str] = {}
        self.restarted_session_id: Optional[str] = None
        self._note: Optional[str] = None
        self._adopted = False

    # ------------------------------------------------------------------ public entry points

    def upload_new(self, files: List[FileInfo], database_id: str, asset_id: str, root: Path,
                   source: str = "file upload") -> Dict[str, Any]:
        """Upload ``files`` through a new session. ``root`` is the directory their local paths are
        relative to in the journal."""
        self._refresh_session_switch()
        return asyncio.run(self._guarded(self._new(files, database_id, asset_id, Path(root), source)))

    def _refresh_session_switch(self) -> None:
        """Read the deployment's feature list once per process before the first fresh session, so a switch turned
        off after sign-in costs no denied ``POST /uploads/sessions``. A deployment that no longer lists
        UPLOADSESSIONS raises UploadSessionsRefusedError (a fresh upload then uses the one-shot flow). On any
        doubt (the config cannot be read, or lists no switches at all) the session create is tried as before."""
        key = str(self.profile_dir)
        if key in _SWITCH_REFRESHED:
            return
        _SWITCH_REFRESHED.add(key)
        try:
            data = self.api.get_secure_config()
            raw = data.get("featuresEnabled") if isinstance(data, dict) else None
            enabled = [f.strip() for f in str(raw or "").split(",") if f.strip()]
            if not enabled:
                return
            try:
                self.profile_manager.save_feature_switches(data)
            except Exception:
                pass
        except Exception:
            return
        if FEATURE_UPLOADSESSIONS not in enabled:
            raise UploadSessionsRefusedError(
                "the deployment no longer has upload sessions (UPLOADSESSIONS is not in its feature list)")

    def resume(self, state: JournalState, root: Optional[Path] = None, skip_missing: bool = False) -> Dict[str, Any]:
        """Resume the session a journal describes. ``skip_missing`` skips, on the server, each file that is
        no longer on this machine, as the first resume of a session without saved state does."""
        with SessionLock(self.profile_dir, state.session_id):
            return asyncio.run(self._guarded(self._resume(state, Path(root) if root else None, skip_missing)))

    def adopt(self, session_id: str, root: Path, skip_missing: bool = False,
              expected: Optional[Tuple[str, str]] = None) -> Dict[str, Any]:
        """Continue a session this machine has no saved state for (started in the web app, by another
        device, or by a CLI whose state is gone). The session and its files come from the API, each file
        is looked for at ``<root>/<relative key>``, and a new local journal is written so a later resume
        needs no ``--root``."""
        with SessionLock(self.profile_dir, session_id):
            return asyncio.run(self._guarded(self._adopt(session_id, Path(root), skip_missing, expected)))

    # ------------------------------------------------------------------ plumbing

    async def _guarded(self, coroutine: Awaitable[Dict[str, Any]]) -> Dict[str, Any]:
        connector = aiohttp.TCPConnector(limit=self.options.parallel_uploads * 2, ssl=tls_context())
        timeout = aiohttp.ClientTimeout(total=self.options.part_timeout)
        # trust_env: HTTPS_PROXY, HTTP_PROXY and NO_PROXY apply to the part uploads, as they do to the
        # API calls (requests). A CA bundle named by REQUESTS_CA_BUNDLE or SSL_CERT_FILE is used for TLS.
        self._session = aiohttp.ClientSession(connector=connector, timeout=timeout, trust_env=True)
        self._api_semaphore = asyncio.Semaphore(4)
        self._part_semaphore = asyncio.Semaphore(self.options.parallel_uploads)
        self._rate_lock = asyncio.Lock()
        self._started = time.time()
        try:
            return await coroutine
        except (KeyboardInterrupt, asyncio.CancelledError):
            self._note_interrupted(None, "interrupted")
            self._tell_how_to_resume(None)
            raise
        except GlobalInfrastructureError as error:
            failure_class = (FAILURE_CLASS_AUTH if isinstance(error, _AUTH_ERRORS)
                             else FAILURE_CLASS_NETWORK if isinstance(error, _NETWORK_GLOBAL_ERRORS) else None)
            self._annotate(error, failure_class, resumable=True)
            self._note_interrupted(failure_class, str(error))
            # The error handler prints the session id and the resume command from the error's fields,
            # also under --hide-progress.
            raise
        except UploadSessionExpiredError as error:
            self._annotate(error, FAILURE_CLASS_EXPIRED, resumable=False)
            self._finish_journal("EXPIRED", delete=True)
            raise
        except UploadSessionError as error:
            self._annotate(error, getattr(error, "failure_class", None),
                           resumable=bool(self.session_id) and getattr(error, "failure_class", None) == FAILURE_CLASS_NETWORK)
            if getattr(error, "failure_class", None) == FAILURE_CLASS_NETWORK:
                self._note_interrupted(FAILURE_CLASS_NETWORK, str(error))
                self._tell_how_to_resume(FAILURE_CLASS_NETWORK)
            raise
        finally:
            await self._session.close()
            if self.journal:
                self.journal.close()
            self._release_lock()

    def _release_lock(self) -> None:
        if self._lock is not None:
            self._lock.release()
            self._lock = None

    def _annotate(self, error: Exception, failure_class: Optional[str], resumable: bool) -> None:
        """Add the additive JSON fields to an error: it keeps its class, heading and message."""
        existing = getattr(error, "json_fields", None)
        fields = dict(existing) if isinstance(existing, dict) else {}
        if failure_class:
            fields["failure_class"] = failure_class
        if self.session_id:
            fields["upload_session_id"] = self.session_id
            fields["resumable"] = bool(resumable)
            if resumable:
                fields["resume_command"] = resume_command_for(self.profile_name, self.session_id)
        error.json_fields = fields

    def _note_interrupted(self, failure_class: Optional[str], message: str) -> None:
        if self.journal:
            try:
                self.journal.record_interrupted(failure_class, _failure_reason(message))
            except Exception:
                pass

    def _tell_how_to_resume(self, failure_class: Optional[str]) -> None:
        """In text mode, say how to continue. (A JSON consumer reads the error's fields instead.)"""
        if not self.session_id or not self.options.status_callback:
            return
        if failure_class == FAILURE_CLASS_AUTH:
            self.options.status_callback(
                f"Your sign-in expired. The upload was saved. Sign in with: {login_command_for(self.profile_name)}")
        self.options.status_callback(
            f"To continue this upload, run: {resume_command_for(self.profile_name, self.session_id)}")

    def _status(self, text: str) -> None:
        if self.options.status_callback:
            self.options.status_callback(text)

    def _finish_journal(self, status: str, delete: bool) -> None:
        if not self.journal:
            return
        try:
            self.journal.record_final(status)
            self.journal.close()
            if delete:
                UploadJournal.delete(self.profile_dir, self.session_id)
        except Exception:
            pass

    async def _throttle(self) -> None:
        """Keep the client's API call rate under the deployment's `clientRequestsPerSecond`."""
        rate = float(self._limits.get("clientRequestsPerSecond") or 5)
        interval = 1.0 / max(rate, 0.5)
        async with self._rate_lock:
            now = time.monotonic()
            wait = self._next_call_at - now
            self._next_call_at = max(now, self._next_call_at) + interval
        if wait > 0:
            await asyncio.sleep(wait)

    async def _call(self, method: Callable, *args, **kwargs):
        """One API call off the event loop, rate limited. A 409 RETRY, a 503 and a dropped connection are
        tried again (bounded); every other error reaches the caller."""
        loop = asyncio.get_running_loop()
        attempt = 0
        while True:
            attempt += 1
            await self._throttle()
            try:
                async with self._api_semaphore:
                    return await loop.run_in_executor(None, functools.partial(method, *args, **kwargs))
            except UploadSessionConflictError as error:
                if error.code != "RETRY" or attempt >= UPLOAD_SESSION_API_RETRIES:
                    raise
                await asyncio.sleep(max(error.retry_after or 0, UPLOAD_SESSION_DEFAULT_RETRY_AFTER_SECONDS))
            except UploadSessionNetworkError:
                if attempt >= 3:
                    raise
                await asyncio.sleep(min(2 ** attempt, 15) * (0.5 + random.random() / 2))
            except UploadSessionError as error:
                if (error.status_code in (404, 410) or (error.status_code == 409 and error.code == "SESSION_NOT_OPEN")) \
                        and getattr(method, "__name__", "") != "get_upload_session":
                    self._session_closed_hint = True
                if error.status_code not in (429, 500, 502, 503, 504) or attempt >= UPLOAD_SESSION_API_RETRIES:
                    raise
                if error.status_code in (500, 502, 504) and not error.retry_after:
                    # A transient server error: exponential backoff with jitter, capped.
                    await asyncio.sleep(min(2 ** attempt, 30) * (0.5 + random.random() / 2))
                else:
                    await asyncio.sleep(max(error.retry_after or 0, UPLOAD_SESSION_DEFAULT_RETRY_AFTER_SECONDS))

    # ------------------------------------------------------------------ a new session

    def _build_files(self, files: List[FileInfo], root: Path) -> List[_SessionFile]:
        built = []
        real_root = os.path.realpath(root)
        for info in files:
            stat = os.stat(info.local_path)
            local = os.path.relpath(os.path.realpath(info.local_path), real_root).replace(os.sep, "/")
            built.append(_SessionFile(info, local, stat.st_mtime_ns))
        return built

    async def _new(self, files: List[FileInfo], database_id: str, asset_id: str, root: Path,
                   source: str) -> Dict[str, Any]:
        self.database_id, self.asset_id = database_id, asset_id
        self._root = root
        self._limits = effective_limits(self._stored_limits())
        validate_part_size(self.options.part_size_bytes, self._limits)
        if self.options.verify and self.options.verify_algorithm == "CRC32C":
            require_crc32c()
        built = self._build_files(files, root)
        self.files = {f.key: f for f in built}
        client_request_id = uuid.uuid4().hex
        try:
            created = await self._create_session(database_id, asset_id, client_request_id)
        except (PermissionDeniedError, UploadSessionsUnavailableError, UploadSessionNotFoundError) as error:
            # No session exists yet, so nothing needs saving. The caller may use the one-shot upload.
            raise UploadSessionsRefusedError(
                "the API refused to create an upload session (HTTP 403 or 404): the role may lack the "
                "upload session routes, or the deployment has none") from error
        client_request_id = created.pop("_clientRequestId", client_request_id)
        self.session_id = created["sessionId"]
        self._lock = SessionLock(self.profile_dir, self.session_id).acquire()
        self._limits = effective_limits(self._stored_limits(), created.get("limits"))
        self.checksum_algorithm = created.get("checksumAlgorithm") or ""
        if self.checksum_algorithm in ("none", None):
            self.checksum_algorithm = ""
        self.journal = UploadJournal.create(self.profile_dir, {
            "session_id": self.session_id, "profile": self.profile_name, "user": self._user_id(),
            "api_base": self._api_base(), "database_id": database_id, "asset_id": asset_id,
            "root": str(os.path.realpath(root)), "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "part_size_bytes": created.get("partSizeBytes"), "checksum": self.checksum_algorithm or None,
            "completion_mode": created.get("completionMode"), "client_request_id": client_request_id,
            "source": source,
        })
        self.journal.append_many("file", [
            {"relative_key": f.key, "local": f.local, "size": f.size, "mtime_ns": f.mtime_ns} for f in built])
        self._status(f"Upload session {self.session_id} created for {len(built)} file(s).")
        await self._register(built)
        return await self._run(built, {})

    async def _create_session(self, database_id: str, asset_id: str, client_request_id: str) -> Dict[str, Any]:
        """Create the session. This run's request id is new, so an answer that the id belongs to an older,
        finished session is safe to retry once with another id; an id used with different options is a
        clear error."""
        for attempt in (1, 2):
            try:
                created = await self._call(
                    self.api.create_upload_session, database_id, asset_id,
                    part_size_bytes=self.options.part_size_bytes,
                    checksum_algorithm=self.options.verify_algorithm if self.options.verify else None,
                    client_request_id=client_request_id)
            except UploadSessionConflictError as error:
                if error.code == "CLIENT_REQUEST_ID_USED" and attempt == 1:
                    client_request_id = uuid.uuid4().hex
                    continue
                if error.code in ("CLIENT_REQUEST_ID_USED", "CLIENT_REQUEST_ID_CONFLICT"):
                    raise UploadSessionError(
                        "The server refused the request id of this upload (it belongs to another upload "
                        "session). Run the command again.", status_code=409, code=error.code)
                raise
            created = dict(created)
            created["_clientRequestId"] = client_request_id
            return created
        raise UploadSessionError("The upload session could not be created.")  # unreachable

    # ------------------------------------------------------------------ resume

    async def _adopt(self, session_id: str, root: Path, skip_missing: bool,
                     expected: Optional[Tuple[str, str]] = None) -> Dict[str, Any]:
        """Build the journal of a session from the API and the local root, then resume it."""
        self.session_id = session_id
        self._adopted = True
        self._limits = effective_limits(self._stored_limits())
        validate_part_size(self.options.part_size_bytes, self._limits)
        head = await self._call(self.api.get_upload_session, session_id)
        status = head.get("status")
        if status in ("EXPIRED", "EXPIRING"):
            raise UploadSessionExpiredError("The upload session has expired and its uploaded parts were removed. "
                                            "Upload the files again.", status_code=410, code="SESSION_EXPIRED")
        if status in UPLOAD_SESSION_FINAL_STATES:
            raise UploadSessionError(
                f"The upload session is {status} and cannot be resumed.", status_code=409, code="SESSION_NOT_OPEN")
        if status == "COMPLETING":
            return await self._await_session()
        if not head.get("canResume"):
            raise UploadSessionError(
                "This upload session cannot be resumed with your permissions. Ask an administrator for the "
                "upload session grants, or cancel the session.", status_code=403)
        self.database_id, self.asset_id = head.get("databaseId", ""), head.get("assetId", "")
        if expected and expected != (self.database_id, self.asset_id):
            raise UploadJournalError("That upload session belongs to a different asset.")
        checksum = head.get("checksumAlgorithm")
        checksum = None if checksum in (None, "", "none") else checksum
        server_files = await self._server_files()
        real_root = os.path.realpath(root)
        records: List[Dict[str, Any]] = []
        missing: List[Dict[str, Any]] = []
        for key, row in server_files.items():
            local = str(key).lstrip("/")
            size = int(row.get("sizeBytes") or 0)
            mtime = 0
            if row.get("state") not in _FILE_STATES_UPLOADED + _FILE_STATES_TERMINAL_OTHER:
                try:
                    stat = os.stat(resolve_local_path(root, local))
                except (UploadJournalError, OSError):
                    missing.append(row)
                else:
                    # Only the size can be compared with what the server holds. A file of another size is
                    # reported as changed; the modified time is fixed here so a change during this run is seen.
                    mtime = stat.st_mtime_ns if stat.st_size == size else 0
            records.append({"relative_key": key, "local": local, "size": size, "mtime_ns": mtime,
                            "file_id": row.get("fileId"), "part_size_bytes": row.get("partSizeBytes"),
                            "part_count": row.get("partCount")})
        if not checksum:
            self._status("This session has no checksums, so only the size of each local file is compared "
                         "with what the session holds.")
        journal = UploadJournal.create(self.profile_dir, {
            "session_id": session_id, "profile": self.profile_name, "user": self._user_id(),
            "api_base": self._api_base(), "database_id": self.database_id, "asset_id": self.asset_id,
            "root": real_root, "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "part_size_bytes": head.get("partSizeBytes"), "checksum": checksum,
            "completion_mode": head.get("completionMode"), "source": "upload-session resume (adopted)",
        })
        try:
            journal.append_many("file", records)
        finally:
            journal.close()
        if skip_missing:
            for row in missing:
                try:
                    await self._call(self.api.skip_upload_session_file, session_id, row["fileId"])
                    self._status(f"Skipped {row.get('relativeKey')}: it is not under {real_root}.")
                except UploadSessionError as error:
                    log_debug(f"Skipping a missing file failed: {error}")
        elif missing:
            for row in missing[:20]:
                self._status(f"Not found under {real_root}: {row.get('relativeKey')} (it stays pending).")
        state = UploadJournal.load(self.profile_dir, session_id)
        return await self._resume(state, root)

    async def _resume(self, state: JournalState, root_override: Optional[Path],
                      skip_missing: bool = False) -> Dict[str, Any]:
        session = state.session
        self.session_id = session["session_id"]
        self.database_id = session.get("database_id", "")
        self.asset_id = session.get("asset_id", "")
        check_binding(state, self.profile_name, self._user_id(), self._api_base())
        self._limits = effective_limits(self._stored_limits())
        validate_part_size(self.options.part_size_bytes, self._limits)
        head = await self._call(self.api.get_upload_session, self.session_id)
        status = head.get("status")
        if status in UPLOAD_SESSION_FINAL_STATES or status == "EXPIRING":
            if status in ("EXPIRED", "EXPIRING"):
                self.journal = UploadJournal.open_existing(self.profile_dir, self.session_id)
                raise UploadSessionExpiredError("The upload session has expired and its uploaded parts were removed. "
                                                "Upload the files again.", status_code=410, code="SESSION_EXPIRED")
            self.journal = UploadJournal.open_existing(self.profile_dir, self.session_id)
            self._finish_journal(status, delete=True)
            raise UploadSessionError(
                f"The upload session is {status} and cannot be resumed.", status_code=409, code="SESSION_NOT_OPEN")
        if status == "COMPLETING":
            self.journal = UploadJournal.open_existing(self.profile_dir, self.session_id)
            return await self._await_session()
        if not head.get("canResume"):
            raise UploadSessionError(
                "This upload session cannot be resumed with your permissions. Ask an administrator for the "
                "upload session grants, or cancel the session.", status_code=403)
        self.checksum_algorithm = head.get("checksumAlgorithm") or ""
        if self.checksum_algorithm in ("none", None):
            self.checksum_algorithm = ""
        if self.checksum_algorithm == "CRC32C":
            require_crc32c()
        if self.options.verify and not self.checksum_algorithm:
            raise UploadSessionError(
                "--verify needs a session that was started with --verify. This session has no checksum; "
                "resume it without --verify.")
        self.journal = UploadJournal.open_existing(self.profile_dir, self.session_id)
        built, root = self._files_from_state(state, root_override)
        self._root = root
        self.files = {f.key: f for f in built}
        server_files = await self._server_files()
        pending: List[_SessionFile] = []
        extra: Dict[str, Any] = {"resumed": True, "restart_candidates": []}
        for f in built:
            remote = server_files.get(f.key)
            f.resuming = True
            if remote:
                f.file_id = remote["fileId"]
                f.part_size = int(remote.get("partSizeBytes") or 0)
                f.part_count = int(remote.get("partCount") or 0)
                remote_state = remote.get("state")
                if remote_state in _FILE_STATES_UPLOADED:
                    f.state = "uploaded"
                    self._bytes_done += f.size
                    continue
                if remote_state in _FILE_STATES_TERMINAL_OTHER:
                    f.fail(f"the file was {remote_state.lower()} in the upload session")
                    f.server_terminal = True
                    continue
                f.state = "registered"
            else:
                f.state = "new"
            problem = self._local_problem(f)
            if problem and skip_missing and f.state == "registered" and self._local_missing(f):
                await self._skip_missing_file(f)
                continue
            if problem:
                f.changed = True
                if self.options.restart_changed and f.file_id:
                    extra["restart_candidates"].append(f)
                f.fail(problem, FAILURE_CLASS_CHANGED_FILE)
                continue
            pending.append(f)
        unregistered = [f for f in pending if f.state == "new"]
        if unregistered:
            await self._register(unregistered)
        self._status(f"Resuming upload session {self.session_id}: "
                     f"{sum(1 for f in built if f.state == 'uploaded')} of {len(built)} file(s) already uploaded.")
        result = await self._run(built, extra)
        return result

    def _files_from_state(self, state: JournalState, root_override: Optional[Path]) -> Tuple[List[_SessionFile], Path]:
        root = root_override or Path(state.session.get("root", ""))
        if not str(root):
            raise UploadJournalError("The saved upload state has no local root. Pass --root.")
        built: List[_SessionFile] = []
        for key, record in state.files.items():
            local = record.get("local", "")
            size = int(record.get("size", 0))
            f = _SessionFile(FileInfo(os.path.join(os.path.realpath(root), local), key, size=size), local,
                             int(record.get("mtime_ns", 0)))
            f.file_id = record.get("file_id")
            built.append(f)
        return built, root

    def _local_problem(self, f: _SessionFile) -> Optional[str]:
        """Why the local file cannot be sent as registered, or None. The path is confined to the root."""
        try:
            path = resolve_local_path(self._root, f.local)
            stat = os.stat(path)
        except UploadJournalError as error:
            return str(error)
        except OSError:
            return "the local file is missing or cannot be read"
        f.info.local_path = path
        if stat.st_size != f.size or stat.st_mtime_ns != f.mtime_ns:
            return "the local file changed after the upload started (size or modified time differs)"
        return None

    def _local_missing(self, f: _SessionFile) -> bool:
        """The local file is not there at all (as opposed to there but changed)."""
        try:
            return not os.path.exists(resolve_local_path(self._root, f.local))
        except UploadJournalError:
            return False

    async def _skip_missing_file(self, f: _SessionFile) -> None:
        """Skip on the server a file that is no longer on this machine (``--skip-missing``)."""
        try:
            await self._call(self.api.skip_upload_session_file, self.session_id, f.file_id)
        except UploadSessionError as error:
            log_debug(f"Skipping a missing file failed: {error}")
            f.fail("the local file is missing and could not be skipped in the upload session")
            return
        self._status(f"Skipped {f.key}: it is not under {self._root}.")
        f.fail("the file was skipped in the upload session")
        f.server_terminal = True

    async def _server_files(self) -> Dict[str, Dict[str, Any]]:
        """Every file of the session as the server has it, by relative key (paged)."""
        files: Dict[str, Dict[str, Any]] = {}
        token = None
        page_size = int(self._limits.get("fileListMaxPageSize") or 500)
        while True:
            page = await self._call(self.api.list_upload_session_files, self.session_id,
                                    page_size=page_size, next_token=token)
            for row in page.get("files") or []:
                files[row.get("relativeKey")] = row
            token = page.get("nextToken")
            if not token:
                return files

    # ------------------------------------------------------------------ registration

    async def _register(self, files: List[_SessionFile]) -> None:
        """Register files in batches until each has an id, or is refused for a reason that will not change."""
        batch_size = int(self._limits.get("maxFilesPerRegisterCall") or 100)
        todo = [f for f in files if f.state == "new"]
        rounds = 0
        while todo and rounds < MAX_REGISTER_ROUNDS:
            rounds += 1
            retry: List[_SessionFile] = []
            for start in range(0, len(todo), batch_size):
                batch = todo[start:start + batch_size]
                payload = [{"relativeKey": f.key, "sizeBytes": f.size} for f in batch]
                response = await self._call(self.api.register_upload_session_files, self.session_id, payload)
                by_key = {row.get("relativeKey"): row for row in response.get("files") or []}
                for f in batch:
                    row = by_key.get(f.key)
                    status = (row or {}).get("status")
                    if status in ("registered", "exists"):
                        f.file_id = row["fileId"]
                        f.part_size = int(row.get("partSizeBytes") or 0)
                        f.part_count = int(row.get("partCount") or 0)
                        if status == "exists" and row.get("state") in _FILE_STATES_UPLOADED:
                            f.state = "uploaded"
                            self._bytes_done += f.size
                        else:
                            f.state = "registered"
                        self._check_part_plan(f)
                    elif status in ("notAttempted", "error", None):
                        retry.append(f)
                    else:
                        reason = row.get("reason") or status
                        f.fail(_REGISTER_REASONS.get(reason, f"the session refused the file ({reason})"))
                        if self.journal and f.file_id:
                            self.journal.record_file_state(f.file_id, f.key, "failed", f.error)
            todo = retry
        for f in todo:
            f.fail("the session could not register the file in time; try again")
        # A file the server holds but this run refuses (a plan it cannot send) is skipped there, so it does
        # not keep the session from completing.
        for f in files:
            if f.state == "failed" and f.file_id and not f.server_terminal and f.failure_class is None:
                try:
                    await self._call(self.api.skip_upload_session_file, self.session_id, f.file_id)
                    f.server_terminal = True
                except UploadSessionError as error:
                    log_debug(f"Skipping a refused file failed: {error}")
        registered = [f for f in files if f.file_id]
        if self.journal and registered:
            self.journal.append_many("file", [
                {"relative_key": f.key, "local": f.local, "size": f.size, "mtime_ns": f.mtime_ns,
                 "file_id": f.file_id, "part_size_bytes": f.part_size, "part_count": f.part_count}
                for f in registered])

    def _check_part_plan(self, f: _SessionFile) -> None:
        """The server plans each file's parts; the plan must be what the limits allow (10,000 parts)."""
        maximum = int(self._limits.get("maxPartsPerFile") or 10000)
        if f.part_count > maximum:
            f.fail(f"the file needs {f.part_count} parts, more than the {maximum} an upload allows")
        elif f.size and f.part_size and plan_part_count(f.size, f.part_size) != f.part_count:
            f.fail("the session planned a different number of parts than the file needs")

    # ------------------------------------------------------------------ running

    async def _run(self, files: List[_SessionFile], extra: Dict[str, Any]) -> Dict[str, Any]:
        todo = [f for f in files if f.state == "registered"]
        self._total_bytes = sum(f.size for f in files)
        # A resumed one-part file over the server's synchronous completion size is completed by the server's
        # queue, which answers 202 before it lists the parts and never tells the client a part is missing: the
        # file would stay PENDING on every resume. It first asks which part is missing, like a multi-part file.
        sync_max = int(self._limits.get("syncFileCompleteMaxBytes") or 0)
        queued_one_part = [f for f in todo if f.resuming and f.part_count == 1 and sync_max and f.size > sync_max]
        small = [f for f in todo if f.part_count <= 1 and f not in queued_one_part]
        large = [f for f in todo if f not in small]
        resumed_multi = [f for f in large if f.resuming and (f.part_count > 1 or f in queued_one_part)]
        large = [f for f in large if f not in resumed_multi]
        tasks: List[asyncio.Future] = []
        for start in range(0, len(small), _SMALL_FILE_GROUP):
            tasks.append(asyncio.ensure_future(self._upload_small_group(small[start:start + _SMALL_FILE_GROUP])))
        file_slots = asyncio.Semaphore(max(2, min(8, self.options.parallel_uploads)))

        async def one(f: _SessionFile):
            async with file_slots:
                await self._upload_large(f)

        tasks.extend(asyncio.ensure_future(one(f)) for f in large)
        for start in range(0, len(resumed_multi), _MULTI_MISSING_GROUP):
            tasks.append(asyncio.ensure_future(
                self._resume_multipart_group(resumed_multi[start:start + _MULTI_MISSING_GROUP], file_slots)))
        try:
            if tasks:
                done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
                for task in done:
                    task.result()  # a global error or a stop reaches the handlers above
        except BaseException:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if self._stop is not None and not isinstance(self._stop.error, GlobalInfrastructureError):
                return await self._stopped_result(files, extra)
            raise
        if self._stop is not None:
            return await self._stopped_result(files, extra)
        if self._queued:
            await self._await_queued()
        return await self._finish(files, extra)

    async def _real_status(self, session_status: str) -> str:
        """Before the summary: when the run believes the session is OPEN, read it once and report what the
        server says (CANCELLED, EXPIRED, ...) and why. A session that cannot be found reads NOT_FOUND. A read that
        fails keeps the status the run had. The reason is kept for the result."""
        if session_status != "OPEN" or not self.session_id:
            return session_status
        if self._status_read is None:
            try:
                head = await self._call(self.api.get_upload_session, self.session_id)
            except UploadSessionNotFoundError:
                self._status_read = ("NOT_FOUND", "sessionNotFound")
            except UploadSessionExpiredError:
                self._status_read = ("EXPIRED", "sessionExpired")
            except Exception as error:
                log_debug(f"Reading the session before the summary failed: {type(error).__name__}")
                self._status_read = ("OPEN", None)
            else:
                status = head.get("status") or "OPEN"
                if status == "EXPIRING":
                    status = "EXPIRED"
                reason = head.get("cancelledReason") or head.get("statusReason") or head.get("reason")
                if not reason and status == "EXPIRED":
                    reason = "sessionExpired"
                self._status_read = (status, reason if isinstance(reason, str) else None)
        status, reason = self._status_read
        if status != "OPEN":
            self._status_reason = reason
            if self.journal:
                self._finish_journal(status, delete=True)
        return status

    async def _stopped_result(self, files: List[_SessionFile], extra: Dict[str, Any]) -> Dict[str, Any]:
        stop = self._stop
        if stop.failure_class == FAILURE_CLASS_EXPIRED:
            raise stop.error
        for f in files:
            if f.state in ("new", "registered", "queued"):
                f.fail("the upload stopped before this file was sent", stop.failure_class)
        status = await self._real_status("OPEN")
        if status != "OPEN":
            return self._result(files, extra, session_status=status, resumable=False,
                                failure_class=stop.failure_class)
        self._note_interrupted(stop.failure_class, str(stop.error))
        self._tell_how_to_resume(stop.failure_class)
        return self._result(files, extra, session_status="OPEN", resumable=True, failure_class=stop.failure_class)

    # -- one large (or resumed) file -------------------------------------------------------------

    async def _upload_large(self, f: _SessionFile, parts_sent: bool = False) -> None:
        if self._stop is not None:
            return
        try:
            mode = "missing" if f.resuming else "fresh"
            action = ""
            for round_number in range(1, MAX_COMPLETE_ROUNDS + 1):
                problem = self._current_local_problem(f)
                if problem:
                    raise _FileFailed(problem, FAILURE_CLASS_CHANGED_FILE)
                if f.part_count > 0 and not parts_sent:
                    try:
                        await self._send_parts(f, mode)
                    except UploadSessionConflictError as error:
                        # A killed run's completion can land on the server after it died: the file is already
                        # stored (UPLOADED, MOVING or DONE) and the part route refuses it with 409. That is a
                        # finished file, not a failed one.
                        if (error.body or {}).get("state") in _FILE_STATES_UPLOADED:
                            self._mark_uploaded(f)
                            return
                        raise
                parts_sent = False
                outcome = await self._complete_one(f)
                action = self._interpret(f, outcome)
                if action in ("done", "wait", "failed"):
                    return
                if action == "retry_changed":
                    # Another upload of this file is still sending parts: give it time, then check and complete
                    # again (missing mode sends any part S3 lacks; it sends nothing when all are there).
                    log_debug(f"The parts of {f.key} changed while it was completed; trying again")
                    await asyncio.sleep(PARTS_CHANGED_WAIT_SECONDS * round_number)
                mode = "missing"
            if action == "retry_changed":
                raise _FileFailed("the file's parts kept changing while it was completed: another upload of this "
                                  "session may still be running. Stop it, then resume this session")
            raise _FileFailed("the server still reported missing parts after several attempts")
        except _FileFailed as failure:
            self._file_failed(f, failure)
        except UploadSessionExpiredError as error:
            self._stop = _RunStopped(error, FAILURE_CLASS_EXPIRED)
            raise
        except UploadSessionNetworkError as error:
            self._file_failed(f, _FileFailed(str(error), FAILURE_CLASS_NETWORK))
            self._stop = self._stop or _RunStopped(error, FAILURE_CLASS_NETWORK)
        except UploadSessionError as error:
            self._file_failed(f, _FileFailed(_failure_reason(error)))

    def _current_local_problem(self, f: _SessionFile) -> Optional[str]:
        try:
            stat = os.stat(f.info.local_path)
        except OSError:
            return "the local file is missing or cannot be read"
        if stat.st_size != f.size or stat.st_mtime_ns != f.mtime_ns:
            return "the local file changed after the upload started (size or modified time differs)"
        return None

    def _file_failed(self, f: _SessionFile, failure: _FileFailed) -> None:
        f.fail(failure.reason, failure.failure_class)
        if self.journal and f.file_id:
            self.journal.record_file_state(f.file_id, f.key, "failed", failure.reason)
        log_warning(f"Upload of {f.key} failed: {_failure_reason(failure.reason)}")
        if failure.failure_class == FAILURE_CLASS_NETWORK and self._stop is None:
            # Three part uploads in a row that ran out of retries: the connection is gone. Stop starting
            # new work; the session stays open for a resume.
            self._network_failures += 1
            if self._network_failures >= 3:
                self._stop = _RunStopped(UploadSessionNetworkError(failure.reason), FAILURE_CLASS_NETWORK)

    def _part_length(self, f: _SessionFile, number: int) -> int:
        return min(f.part_size, f.size - (number - 1) * f.part_size)

    async def _hash_parts(self, f: _SessionFile, numbers: List[int]) -> Dict[str, str]:
        """The checksums of some parts of a file, hashed from the local file (in threads, one bounded
        read at a time) and kept until each part is sent. Returns ``{"<part number>": base64}``."""
        loop = asyncio.get_running_loop()
        algorithm = self.checksum_algorithm
        slots = asyncio.Semaphore(max(1, self.options.parallel_uploads))

        async def one(number: int) -> None:
            if (f.file_id, number) in self._part_checksums:
                return
            async with slots:
                try:
                    value = await loop.run_in_executor(
                        None, hash_part_sync, f.info.local_path, (number - 1) * f.part_size,
                        self._part_length(f, number), algorithm)
                except ValueError as error:
                    raise _FileFailed(str(error), FAILURE_CLASS_CHANGED_FILE)
                except OSError:
                    raise _FileFailed("the local file is missing or cannot be read", FAILURE_CLASS_CHANGED_FILE)
            self._part_checksums[(f.file_id, number)] = value

        await asyncio.gather(*(one(n) for n in numbers))
        return {str(n): self._part_checksums[(f.file_id, n)] for n in numbers}

    async def _send_parts(self, f: _SessionFile, mode: str) -> None:
        """Ask for the part URLs of a file and send its parts: all of them (``fresh``) or the ones the
        server lacks (``missing``). In a checksum session each part is hashed before its URL is asked
        for, a batch at a time."""
        per_call = int(self._limits.get("maxUrlsPerCall") or 500)
        checksummed = bool(self.checksum_algorithm)
        if mode == "fresh":
            next_part = 1
            while next_part <= f.part_count:
                count = min(per_call, f.part_count - next_part + 1)
                selection: Dict[str, Any] = {"fromPart": next_part, "count": count}
                if checksummed:
                    selection["partChecksums"] = await self._hash_parts(
                        f, list(range(next_part, next_part + count)))
                response = await self._call(self.api.get_upload_session_part_urls, self.session_id, f.file_id,
                                            selection)
                rows = response.get("urls") or []
                if not rows:
                    raise _FileFailed("the server returned no part upload URLs")
                await self._send_rows(f, rows, response)
                sent = max(r["partNumber"] for r in rows)
                if response.get("truncated"):
                    next_part = sent + 1
                else:
                    next_part += count
            return
        token = None
        while True:
            selection = {"missing": True, "count": per_call}
            if token:
                selection["nextToken"] = token
            response = await self._call(self.api.get_upload_session_part_urls, self.session_id, f.file_id, selection)
            rows = response.get("urls") or []
            if rows:
                await self._send_rows(f, rows, response)
            # Parts that need a URL but came without a checksum get none: ask again for exactly those.
            needed = [int(n) for n in response.get("checksumNeeded") or []]
            for start in range(0, len(needed), per_call):
                chunk = needed[start:start + per_call]
                again = await self._call(
                    self.api.get_upload_session_part_urls, self.session_id, f.file_id,
                    {"partNumbers": chunk, "partChecksums": await self._hash_parts(f, chunk)})
                rows = again.get("urls") or []
                if not rows:
                    raise _FileFailed("the server returned no part upload URLs")
                await self._send_rows(f, rows, again)
            token = response.get("nextToken")
            if not token:
                return

    async def _send_rows(self, f: _SessionFile, rows: List[Dict[str, Any]], response: Dict[str, Any]) -> None:
        algorithm = response.get("checksumAlgorithm") or self.checksum_algorithm
        tasks = [asyncio.ensure_future(self._send_part(f, row, algorithm)) for row in rows]
        try:
            await asyncio.gather(*tasks)
        except BaseException:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise

    async def _resume_multipart_group(self, group: List[_SessionFile], file_slots: asyncio.Semaphore) -> None:
        """Resumed multi-part files: the missing parts of up to 200 files per call from the several-files
        route (``missing`` mode), then each file is completed on its own."""
        if self._stop is not None:
            return
        try:
            sent = await self._send_missing_group(group)
        except UploadSessionExpiredError as error:
            self._stop = _RunStopped(error, FAILURE_CLASS_EXPIRED)
            raise
        except UploadSessionNetworkError as error:
            for f in group:
                if f.state == "registered":
                    self._file_failed(f, _FileFailed(str(error), FAILURE_CLASS_NETWORK))
            self._stop = self._stop or _RunStopped(error, FAILURE_CLASS_NETWORK)
            return
        except UploadSessionError:
            # The group route failed as a whole: each file takes the single-file path.
            sent = set()

        async def finish(f: _SessionFile):
            async with file_slots:
                await self._upload_large(f, parts_sent=f.file_id in sent)

        await asyncio.gather(*(finish(f) for f in group if f.state == "registered"))

    async def _send_missing_group(self, group: List[_SessionFile]) -> set:
        """Ask for and send the missing parts of the files. Returns the ids of the files whose parts were
        all sent here; any other file is left for the single-file path."""
        by_id = {f.file_id: f for f in group}
        tokens: Dict[str, Optional[str]] = {}
        active = [f.file_id for f in group]
        needed: Dict[str, List[int]] = {}
        sent: set = set()
        rounds = 0
        while active and self._stop is None:
            rounds += 1
            if rounds > 200:
                break
            entries = []
            for file_id in active:
                entry: Dict[str, Any] = {"fileId": file_id, "missing": True}
                if tokens.get(file_id):
                    entry["nextToken"] = tokens[file_id]
                entries.append(entry)
            response = await self._call(self.api.get_upload_session_files_part_urls, self.session_id, entries)
            rows_by_id = {row.get("fileId"): row for row in response.get("files") or []}
            pending_ids = {row.get("fileId") for row in response.get("pending") or []}
            next_active: List[str] = []
            senders = []
            for file_id in active:
                f = by_id[file_id]
                row = rows_by_id.get(file_id)
                if row is None:
                    # Not reached in this call (time budget or retry): ask again, or give up to the single path.
                    if file_id in pending_ids:
                        next_active.append(file_id)
                    continue
                if row.get("error"):
                    if row["error"] == "invalidToken":
                        tokens.pop(file_id, None)
                        next_active.append(file_id)
                    continue
                urls = row.get("urls") or []
                if urls:
                    senders.append(self._send_rows_quietly(f, urls, row))
                if row.get("checksumNeeded"):
                    needed.setdefault(file_id, []).extend(int(n) for n in row["checksumNeeded"])
                token = row.get("nextToken")
                if token:
                    tokens[file_id] = token
                    next_active.append(file_id)
                else:
                    tokens.pop(file_id, None)
                    sent.add(file_id)
            await asyncio.gather(*senders)
            active = next_active
        if active:
            sent.difference_update(active)
        await self._send_checksum_needed(by_id, needed)
        return {file_id for file_id in sent if by_id[file_id].state == "registered"}

    async def _send_rows_quietly(self, f: _SessionFile, rows: List[Dict[str, Any]], response: Dict[str, Any]) -> None:
        try:
            await self._send_rows(f, rows, response)
        except _FileFailed as failure:
            self._file_failed(f, failure)

    async def _send_checksum_needed(self, by_id: Dict[str, _SessionFile], needed: Dict[str, List[int]]) -> None:
        """Parts the missing-mode answer gave no URL for (checksum sessions): ask for exactly those, with their
        checksums, in calls of at most maxUrlsPerCall part numbers."""
        per_call = int(self._limits.get("maxUrlsPerCall") or 500)
        per_files = int(self._limits.get("maxFilesPerRegisterCall") or 100)
        queue = [(file_id, n) for file_id, numbers in needed.items() for n in sorted(set(numbers))]
        position = 0
        while position < len(queue):
            batch: Dict[str, List[int]] = {}
            count = 0
            while position < len(queue) and count < per_call and len(batch) < per_files:
                file_id, number = queue[position]
                batch.setdefault(file_id, []).append(number)
                count += 1
                position += 1
            entries = []
            for file_id, numbers in batch.items():
                f = by_id[file_id]
                try:
                    checksums = await self._hash_parts(f, numbers)
                except _FileFailed as failure:
                    self._file_failed(f, failure)
                    continue
                entries.append({"fileId": file_id, "partNumbers": numbers, "partChecksums": checksums})
            if not entries:
                continue
            response = await self._call(self.api.get_upload_session_files_part_urls, self.session_id, entries)
            rows_by_id = {row.get("fileId"): row for row in response.get("files") or []}
            await asyncio.gather(*(
                self._send_rows_quietly(by_id[e["fileId"]], (rows_by_id.get(e["fileId"]) or {}).get("urls") or [],
                                        rows_by_id.get(e["fileId"]) or {})
                for e in entries if (rows_by_id.get(e["fileId"]) or {}).get("urls")))

    async def _send_part(self, f: _SessionFile, row: Dict[str, Any], algorithm: str) -> None:
        """Send one part with exactly its signed length, with retries and URL refreshes."""
        number = int(row["partNumber"])
        length = int(row["contentLength"])
        url = row["url"]
        start = (number - 1) * f.part_size
        refreshes = 0
        async with self._part_semaphore:
            if self._stop is not None:
                raise _FileFailed("the upload stopped before this part was sent", self._stop.failure_class)
            async with aiofiles.open(f.info.local_path, "rb") as handle:
                await handle.seek(start)
                data = await handle.read(length)
            if len(data) != length:
                raise _FileFailed("the local file is shorter than when the upload started",
                                  FAILURE_CLASS_CHANGED_FILE)
            headers: Dict[str, str] = {}
            checksum_value = None
            if algorithm:
                # The value asked for with the URL; the API signed the header with it.
                checksum_value = self._part_checksums.get((f.file_id, number))
                if checksum_value is None:
                    checksum_value = await self._hash_parts(f, [number])
                    checksum_value = checksum_value[str(number)]
                headers[CHECKSUM_HEADERS[algorithm]] = checksum_value
            last_error = "no reason given"
            network = False
            attempt = 0
            while True:
                try:
                    async with self._session.put(url, data=data, headers=headers) as response:
                        if response.status == 200:
                            self._network_failures = 0
                            self._part_checksums.pop((f.file_id, number), None)
                            self._bytes_done += length
                            self._maybe_report()
                            return
                        body = await response.text()
                        code = _s3_error_field(body, "Code")
                        network = response.status >= 500 or code == "SlowDown"
                        last_error = f"Amazon S3 answered HTTP {response.status}" + (f" ({code})" if code else "")
                        log_debug(f"Part {number} of {f.key} answered HTTP {response.status}"
                                  + (f" ({code})" if code else ""))
                        if response.status == 403 and refreshes < MAX_URL_REFRESHES and \
                                (code in ("ExpiredToken", "AccessDenied", "RequestExpired") or "expired" in body.lower()):
                            refreshes += 1
                            selection = {"partNumbers": [number]}
                            if checksum_value is not None:
                                selection["partChecksums"] = {str(number): checksum_value}
                            fresh = await self._call(self.api.get_upload_session_part_urls, self.session_id,
                                                     f.file_id, selection)
                            rows = fresh.get("urls") or []
                            if not rows:
                                raise _FileFailed("the server returned no new part upload URL")
                            url = rows[0]["url"]
                            continue
                        if code == "NoSuchUpload":
                            # The staged upload is gone: another client completed or cancelled the session.
                            self._session_closed_hint = True
                            raise _FileFailed("the upload of this file is no longer open; another client may "
                                              "have finished or cancelled this upload session")
                        if response.status in (400, 404):
                            # A refused part.
                            raise _FileFailed(last_error)
                except (aiohttp.ClientError, asyncio.TimeoutError) as error:
                    network = True
                    last_error = f"the connection to Amazon S3 failed ({type(error).__name__})"
                if attempt >= self.options.retry_attempts:
                    break
                await asyncio.sleep(min(2 ** attempt, 30))
                attempt += 1
            raise _FileFailed(f"part {number} did not upload: {last_error}",
                              FAILURE_CLASS_NETWORK if network else None)

    def _maybe_report(self) -> None:
        now = time.time()
        if now - self._last_status < 2.0 or not self._total_bytes:
            return
        self._last_status = now
        done = sum(1 for f in self.files.values() if f.state in ("uploaded", "queued"))
        self._status(f"Uploaded {format_file_size(self._bytes_done)} of {format_file_size(self._total_bytes)} "
                     f"({done}/{len(self.files)} files complete)")

    # -- many small files ------------------------------------------------------------------------

    async def _upload_small_group(self, group: List[_SessionFile]) -> None:
        """Files of at most one part, registered in this run: their URLs come in one call and their
        completion in one call."""
        if self._stop is not None:
            return
        live = []
        for f in group:
            problem = self._current_local_problem(f)
            if problem:
                self._file_failed(f, _FileFailed(problem, FAILURE_CLASS_CHANGED_FILE))
            else:
                live.append(f)
        try:
            # A resumed file may already hold its part: ask the batch-complete route first (one call for up to
            # maxFilesPerBatchComplete files) and send a part only for the files it reports as incomplete.
            need_parts = [f for f in live if not f.resuming]
            resumed = [f for f in live if f.resuming and f.state == "registered"]
            if resumed:
                need_parts.extend(await self._complete_batch(resumed, retry_missing_as_upload=True))
            await self._send_small_parts([f for f in need_parts if f.part_count == 1 and f.state == "registered"])
            await self._complete_batch([f for f in need_parts if f.state == "registered"])
        except UploadSessionExpiredError as error:
            self._stop = _RunStopped(error, FAILURE_CLASS_EXPIRED)
            raise
        except UploadSessionNetworkError as error:
            for f in live:
                if f.state == "registered":
                    self._file_failed(f, _FileFailed(str(error), FAILURE_CLASS_NETWORK))
            self._stop = self._stop or _RunStopped(error, FAILURE_CLASS_NETWORK)
        except UploadSessionError as error:
            for f in live:
                if f.state == "registered":
                    self._file_failed(f, _FileFailed(_failure_reason(error)))

    async def _send_small_parts(self, with_parts: List[_SessionFile]) -> None:
        """Part URLs of one-part files from the several-files route, then the parts."""
        if not with_parts:
            return
        per_call = max(1, int(self._limits.get("maxFilesPerRegisterCall") or 100))
        for start in range(0, len(with_parts), per_call):
            chunk = with_parts[start:start + per_call]
            entries = []
            for f in chunk:
                entry: Dict[str, Any] = {"fileId": f.file_id, "partNumbers": [1]}
                if self.checksum_algorithm:
                    entry["partChecksums"] = await self._hash_parts(f, [1])
                entries.append(entry)
            response = await self._call(self.api.get_upload_session_files_part_urls, self.session_id, entries)
            by_id = {row.get("fileId"): row for row in response.get("files") or []}
            algorithm = self.checksum_algorithm
            senders = []
            for f in chunk:
                urls = (by_id.get(f.file_id) or {}).get("urls") or []
                if not urls:
                    # Not given a URL in this call (pending, time budget, or an error): the single-file path
                    # asks again.
                    senders.append(self._upload_large(f))
                    continue
                senders.append(self._send_small(f, urls[0], algorithm))
            await asyncio.gather(*senders)

    async def _complete_batch(self, group: List[_SessionFile], retry_missing_as_upload: bool = False) -> List[_SessionFile]:
        """Complete files in batches. Returns the files that still need their part sent when
        `retry_missing_as_upload` is set; otherwise a file the server reports as incomplete goes through the
        single-file path."""
        needing: List[_SessionFile] = []
        size = max(1, int(self._limits.get("maxFilesPerBatchComplete") or 100))
        by_file = {f.file_id: f for f in group}
        ids_all = [f.file_id for f in group if f.state == "registered"]
        for start in range(0, len(ids_all), size):
            ids = ids_all[start:start + size]
            response = await self._call(self.api.complete_upload_session_files, self.session_id, ids)
            results = {row.get("fileId"): row for row in response.get("files") or []}
            for file_id in ids:
                f = by_file[file_id]
                action = self._interpret(f, results.get(file_id) or {"status": "retry"})
                if action in ("retry", "retry_missing", "retry_changed"):
                    f.resuming = True
                    if retry_missing_as_upload and f.part_count == 1 and action != "retry_changed":
                        needing.append(f)
                    else:
                        await self._upload_large(f)
        return needing

    async def _send_small(self, f: _SessionFile, row: Dict[str, Any], algorithm: str) -> None:
        try:
            await self._send_part(f, row, algorithm)
        except _FileFailed as failure:
            self._file_failed(f, failure)

    # -- completing a file -----------------------------------------------------------------------

    async def _complete_one(self, f: _SessionFile) -> Dict[str, Any]:
        """The result of completing one file, as a dict with a `status`, whatever the HTTP status was."""
        try:
            return await self._call(self.api.complete_upload_session_file, self.session_id, f.file_id)
        except UploadSessionConflictError as error:
            status = (error.body or {}).get("status")
            if status in ("incomplete", "reupload", "notCompletable", "partsChanged"):
                return dict(error.body)
            raise
        except UploadSessionError as error:
            if error.status_code == 422:
                return {"status": "mismatch"}
            raise

    def _interpret(self, f: _SessionFile, result: Dict[str, Any]) -> str:
        """Apply a completion result to the file. Returns done, wait, retry_missing, retry_changed, retry or
        failed."""
        status = result.get("status")
        if status == "completed":
            self._mark_uploaded(f)
            return "done"
        if status in ("queued", "pending"):
            f.state = "queued"
            self._queued[f.file_id] = f
            return "wait"
        if status in ("incomplete", "reupload"):
            return "retry_missing"
        if status == "partsChanged":
            return "retry_changed"
        if status in ("retry", "error", None):
            return "retry"
        if status == "mismatch":
            self._file_failed(f, _FileFailed(
                "the stored parts did not match the file; upload again to retry it"))
            return "failed"
        self._file_failed(f, _FileFailed(f"the file could not be completed ({status})"))
        return "failed"

    def _mark_uploaded(self, f: _SessionFile) -> None:
        f.state = "uploaded"
        if self.journal and f.file_id:
            self.journal.record_file_state(f.file_id, f.key, "uploaded")
        self._maybe_report()

    async def _await_queued(self) -> None:
        """Files over 1 GiB are completed by the server's queue: wait for each one's state."""
        deadline = time.monotonic() + self.options.completion_timeout
        delay = 2.0
        while self._queued and time.monotonic() < deadline:
            await asyncio.sleep(delay)
            delay = min(delay * 1.5, 15.0)
            remote = await self._server_files()
            for file_id, f in list(self._queued.items()):
                row = remote.get(f.key) or {}
                state = row.get("state")
                if state in _FILE_STATES_UPLOADED:
                    f.state = "uploaded"
                    self._queued.pop(file_id)
                    if self.journal:
                        self.journal.record_file_state(file_id, f.key, "uploaded")
                elif state in ("FAILED",) or state in _FILE_STATES_TERMINAL_OTHER:
                    self._queued.pop(file_id)
                    message = (row.get("error") or {}).get("message") or f"the file is {str(state).lower()}"
                    self._file_failed(f, _FileFailed(message))
        for f in self._queued.values():
            self._file_failed(f, _FileFailed("the server did not finish storing the file in time; "
                                             "resume the upload to check it"))
        self._queued = {}

    # ------------------------------------------------------------------ finishing

    async def _finish(self, files: List[_SessionFile], extra: Dict[str, Any]) -> Dict[str, Any]:
        if extra.get("restart_candidates"):
            await self._restart_changed(extra["restart_candidates"])
        if self._session_closed_hint:
            await self._reconcile_closed(files)
        blocking = [f for f in files if f.blocks_completion]
        session_status = "OPEN"
        resumable = False
        if self._session_closed_hint or (blocking and not self.options.force_skip):
            # An upload call said the session is no longer open: report the server's status, not OPEN.
            session_status = await self._real_status("OPEN")
            if session_status != "OPEN":
                return self._result(files, extra, session_status=session_status, resumable=False)
        if blocking and not self.options.force_skip:
            # Files that can still be sent (a network failure, a changed file, a refused part): the session
            # stays open so the upload can be resumed.
            resumable = True
            failure_class = next((f.failure_class for f in blocking if f.failure_class), None)
            self._note_interrupted(failure_class, f"{len(blocking)} file(s) not uploaded")
            self._tell_how_to_resume(failure_class)
        elif not any(f.file_id for f in files):
            # Nothing was registered (every file was refused): there is nothing to complete.
            await self._cancel_quietly()
            session_status = "CANCELLED"
            self._finish_journal(session_status, delete=True)
        else:
            session_status = await self._complete_session(skip_failed=bool(blocking), files=files)
            if session_status in UPLOAD_SESSION_FINAL_STATES:
                self._finish_journal(session_status, delete=True)
            elif session_status == "OPEN":
                resumable = True
        if session_status == "OPEN":
            real = await self._real_status("OPEN")
            if real != "OPEN":
                session_status, resumable = real, False
        return self._result(files, extra, session_status=session_status, resumable=resumable)

    async def _reconcile_closed(self, files: List[_SessionFile]) -> None:
        """An upload call said the session or a file's staged upload is gone. When the server says the
        session is final, count the files it holds as stored (another client finished them) instead of
        reporting S3's answer."""
        self._status_read = None
        status = await self._real_status("OPEN")
        if status not in UPLOAD_SESSION_FINAL_STATES:
            return
        try:
            remote = await self._server_files()
        except UploadSessionError:
            remote = {}
        adopted = 0
        for f in files:
            row = remote.get(f.key)
            if f.state != "uploaded" and row and row.get("state") in _FILE_STATES_UPLOADED:
                f.state, f.error, f.failure_class, f.changed = "uploaded", None, None, False
                adopted += 1
        if status == "COMPLETED":
            self._note = "Another client finished this upload session."

    async def _complete_session(self, skip_failed: bool, files: List[_SessionFile]) -> str:
        """Complete the session and wait for it to settle. Returns the final status, COMPLETING when the
        wait ran out, or OPEN when the server says files are not ready (the session stays resumable)."""
        try:
            await self._call(self.api.complete_upload_session, self.session_id, skip_failed)
        except UploadSessionConflictError as error:
            if error.code == "FILES_NOT_READY":
                self._note_interrupted(None, "some files are not uploaded")
                self._status("Some files are not uploaded yet, so the session was left open.")
                self._tell_how_to_resume(None)
                return "OPEN"
            if error.code == "NO_FILES":
                await self._cancel_quietly()
                return "CANCELLED"
            if error.code == "SESSION_NOT_OPEN":
                # Another client already completed or cancelled it: report what the server says.
                head = await self._call(self.api.get_upload_session, self.session_id)
                status = head.get("status") or "OPEN"
                if status == "COMPLETED":
                    self._note = "Another client finished this upload session."
                return status
            raise
        status = await self._wait_for_session()
        if status in ("COMPLETED_WITH_ERRORS", "FAILED"):
            await self._apply_server_failures(files)
        return status

    async def _wait_for_session(self) -> str:
        """Poll the session until it is final, or the completion timeout passes (then COMPLETING)."""
        deadline = time.monotonic() + self.options.completion_timeout
        delay = 1.5
        status = "COMPLETING"
        while True:
            head = await self._call(self.api.get_upload_session, self.session_id)
            status = head.get("status") or status
            if status in UPLOAD_SESSION_FINAL_STATES or time.monotonic() >= deadline:
                return status
            await asyncio.sleep(delay)
            delay = min(delay * 1.5, 10.0)

    async def _apply_server_failures(self, files: List[_SessionFile]) -> None:
        """After a session settled with errors, name each file the server failed to store."""
        remote = await self._server_files()
        for f in files:
            row = remote.get(f.key)
            if f.state == "uploaded" and row and row.get("state") == "FAILED":
                f.fail((row.get("error") or {}).get("message") or "the server could not store the file")
                f.server_terminal = True

    async def _cancel_quietly(self) -> None:
        try:
            await self._call(self.api.cancel_upload_session, self.session_id)
        except Exception as error:
            log_debug(f"Cancelling the empty session failed: {type(error).__name__}")

    async def _restart_changed(self, candidates: List[_SessionFile]) -> None:
        """--restart-changed: skip each changed file in this session and upload its current content in a
        new session of its own. A file that arrives there counts as uploaded."""
        infos: List[FileInfo] = []
        by_key: Dict[str, _SessionFile] = {}
        for f in candidates:
            try:
                await self._call(self.api.skip_upload_session_file, self.session_id, f.file_id)
                f.server_terminal = True
            except UploadSessionError as error:
                log_debug(f"Skipping the changed file failed: {error}")
                continue
            try:
                infos.append(FileInfo(str(resolve_local_path(self._root, f.local)), f.key))
                by_key[f.key] = f
            except (UploadJournalError, OSError):
                continue
        if not infos:
            return
        again = SessionUploader(self.api, self.profile_manager, self.options)
        again._share_loop_state(self)
        try:
            result = await again._new(infos, self.database_id, self.asset_id, self._root,
                                      "upload-session resume --restart-changed")
        finally:
            if again.journal:
                again.journal.close()
            again._release_lock()
        stored = {k for seq in result.get("sequence_results", []) for k in seq.get("successful_files", [])}
        for key, f in by_key.items():
            if key in stored:
                f.state, f.error, f.failure_class, f.changed = "uploaded", None, None, False
                f.restarted = True
            else:
                reasons = {e["relative_key"]: e["error"] for seq in result.get("sequence_results", [])
                           for e in seq.get("failed_file_errors", [])}
                f.error = reasons.get(key) or f.error
        self.restarted_session_id = again.session_id

    def _share_loop_state(self, other: "SessionUploader") -> None:
        self._session = other._session
        self._api_semaphore = other._api_semaphore
        self._part_semaphore = other._part_semaphore
        self._rate_lock = other._rate_lock
        self._started = other._started

    async def _await_session(self) -> Dict[str, Any]:
        """A session that is already COMPLETING (an earlier run finished its uploads): wait for its outcome."""
        status = await self._wait_for_session()
        if status in UPLOAD_SESSION_FINAL_STATES:
            self._finish_journal(status, delete=True)
        result = self._result([], {}, session_status=status, resumable=False)
        result["overall_success"] = status == "COMPLETED"
        return result

    # ------------------------------------------------------------------ result

    def _result(self, files: List[_SessionFile], extra: Dict[str, Any], session_status: str,
                resumable: bool, failure_class: Optional[str] = None) -> Dict[str, Any]:
        """The result in the shape of the one-shot upload's, plus additive session fields."""
        successful = [f.key for f in files if f.state == "uploaded"]
        failed = [f for f in files if f.state != "uploaded"]
        # Reconcile: a file is uploaded or failed, never neither.
        reasons = {f.key: f.error or "the file was not uploaded" for f in failed}
        failed_keys = [f.key for f in failed]
        total_size = sum(f.size for f in files)
        elapsed = max(time.time() - self._started, 0.001)
        sent = sum(f.size for f in files if f.state == "uploaded")
        if failure_class is None:
            failure_class = next((f.failure_class for f in failed if f.failure_class), None)
        sequence = {
            "sequence_id": 1,
            "successful_files": successful,
            "failed_files": failed_keys,
            "failed_file_errors": _failed_file_errors(failed_keys, reasons),
        }
        result: Dict[str, Any] = {
            "overall_success": not failed_keys and session_status in ("COMPLETED", "COMPLETING"),
            "total_files": len(files),
            "successful_files": len(successful),
            "failed_files": len(failed_keys),
            "total_size": total_size,
            "total_size_formatted": format_file_size(total_size),
            "upload_duration": elapsed,
            "average_speed": sent / elapsed,
            "average_speed_formatted": format_file_size(int(sent / elapsed)) + "/s",
            "sequence_results": [sequence],
            "upload_session_id": self.session_id,
            "session_status": session_status,
            "resumable": bool(resumable),
        }
        if resumable:
            result["resume_command"] = resume_command_for(self.profile_name, self.session_id)
        if failure_class and failed_keys:
            result["failure_class"] = failure_class
        if self._status_reason and session_status not in ("OPEN", "COMPLETED", "COMPLETING"):
            result["session_status_reason"] = self._status_reason
        if self._note and session_status in ("COMPLETED", "COMPLETED_WITH_ERRORS"):
            result["session_note"] = self._note
        elif session_status == "COMPLETING":
            result["session_note"] = ("The session is still being finalised. Check it with "
                                      f"`vamscli upload-session get {self.session_id}`.")
        if self._adopted:
            result["adopted_session"] = True
        if self.restarted_session_id:
            result["restarted_upload_session_id"] = self.restarted_session_id
        return result

    # ------------------------------------------------------------------ identity

    def _stored_limits(self) -> Optional[Dict[str, Any]]:
        getter = getattr(self.profile_manager, "get_upload_session_limits", None)
        try:
            limits = getter() if getter else None
        except Exception:
            return None
        return limits if isinstance(limits, dict) else None

    def _user_id(self) -> Optional[str]:
        try:
            auth = self.profile_manager.load_auth_profile() or {}
            user = auth.get("user_id")
            return user if isinstance(user, str) else None
        except Exception:
            return None

    def _api_base(self) -> str:
        try:
            return str((self.profile_manager.load_config() or {}).get("api_gateway_url", ""))
        except Exception:
            return ""
