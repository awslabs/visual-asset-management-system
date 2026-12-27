"""Download manager for handling file downloads with progress monitoring."""

import asyncio
import aiohttp
import aiofiles
import time
import os
import hashlib
import json
import re
import shlex
import click
from datetime import datetime
from typing import List, Dict, Any, Optional, Callable, NamedTuple
from pathlib import Path

from ..constants import (
    DEFAULT_PARALLEL_DOWNLOADS, DEFAULT_DOWNLOAD_RETRY_ATTEMPTS, DEFAULT_DOWNLOAD_TIMEOUT,
    DEFAULT_DOWNLOAD_CONNECT_TIMEOUT, MAX_DOWNLOAD_KEYS_PER_REQUEST
)
from .exceptions import FileDownloadError, DownloadError
from .api_client import APIClient, has_control_character
from .logging import log_debug
from .upload_manager import _failure_reason, _s3_error_field


def _download_failure_reason(error: BaseException) -> str:
    """The `error` of a failed download, as `failed_downloads` carries it: the reason form an upload
    uses (no URL query string, masked, bounded). A timeout's text is empty, so the class names it."""
    return _failure_reason(str(error) or type(error).__name__)


class DownloadFileInfo(NamedTuple):
    """Information about a file to download."""
    relative_key: str
    local_path: Path
    download_url: str
    file_size: Optional[int] = None
    version_id: Optional[str] = None
    last_modified: Optional[float] = None  # Epoch seconds; applied to the local file mtime


# The reason a file is reported failed when its asset-relative path would put it outside the directory
# the download writes to.
DOWNLOAD_PATH_OUTSIDE_TARGET_REASON = "Not downloaded: the file path does not stay inside the download directory"


_WINDOWS_RESERVED_NAMES = frozenset(
    ['CON', 'PRN', 'AUX', 'NUL', 'CONIN$', 'CONOUT$']
    + [f'COM{i}' for i in range(1, 10)] + [f'LPT{i}' for i in range(1, 10)]
)
_DRIVE_SEGMENT = re.compile(r'^[A-Za-z]:')


def _unsafe_on_windows(segments: List[str]) -> bool:
    """True when a path segment is a drive (``C:``, ``C:x``), a reserved device name (``CON``,
    ``nul.txt``, ``COM1``) or an NTFS alternate data stream (``name:stream``). Windows treats each as
    something other than a plain file name, so a download must not write to it."""
    for segment in segments:
        if _DRIVE_SEGMENT.match(segment) or ':' in segment:
            return True
        if segment.split('.')[0].rstrip(' ').upper() in _WINDOWS_RESERVED_NAMES:
            return True
    return False


def confined_local_path(root: Path, relative_path: str, windows: Optional[bool] = None) -> Optional[Path]:
    """``root`` joined with an asset-relative file path, or None when the file would not land under it.

    Leading slashes are removed, as an asset key starts with one. The path is refused when nothing is
    left, when a segment is ``..``, or when the joined path does not resolve to a location inside the
    resolved ``root`` (an absolute or drive path, or a symlink leading out of it), or cannot be
    resolved at all (a NUL character). On Windows (``windows`` defaults to ``os.name == 'nt'``) a
    segment that is a drive, a reserved device name or an alternate data stream is refused too. The
    joined path is returned unresolved, so the location reported is the one the caller named.
    """
    if windows is None:
        windows = os.name == 'nt'
    text = (relative_path or "").lstrip("/")
    segments = text.replace("\\", "/").split("/")
    if not text or ".." in segments:
        return None
    if windows and _unsafe_on_windows([seg for seg in segments if seg]):
        return None
    candidate = Path(root) / text
    try:
        inside = Path(root).resolve() in candidate.resolve().parents
    except (ValueError, OSError):
        return None
    return candidate if inside else None


def asset_relative_key(asset_id: str, relative_path: str) -> str:
    """``<assetId>/<path>`` with exactly one slash between them: the API's relativePath starts with '/'.

    Only that one leading slash is dropped, so a path with an empty first segment ('//x') stays distinct
    from '/x' in a result."""
    path = relative_path or ''
    return f"{asset_id}/{path[1:] if path.startswith('/') else path}"


# The reason a file is reported failed when another file of the same download is saved at its local path,
# followed by that file's path in the asset.
DOWNLOAD_PATH_TAKEN_REASON = "Not downloaded: another file of this download is saved at the same local path"


def _has_empty_segment(relative_path: str) -> bool:
    """Whether an asset-relative path has an empty segment once one leading ``/`` is read as the marker."""
    path = relative_path if relative_path.startswith("/") else "/" + relative_path
    return "//" in path


def confined_local_paths(root: Path, entries: List[tuple]) -> List[tuple]:
    """The local path of each file of one download, or None with the reason it is not written.

    ``entries`` are ``(relative_path, target)`` pairs in listing order: the file's asset-relative path and
    the path under ``root`` it is saved at (the relative path itself, or a flattened or reorganized one).
    Each target goes through ``confined_local_path``; one outside ``root`` gets
    ``DOWNLOAD_PATH_OUTSIDE_TARGET_REASON``. Two files never share a local path, so neither replaces the other
    on disk: a local folder cannot have an empty name, so ``/x`` and ``//x`` (the key with an empty segment
    after the asset's folder, #1977) both map to ``<root>/x``, and a flattened download maps every file of
    one name to one path. Per local path the file is kept whose path has no empty segment, else the first
    listed; every other one gets ``DOWNLOAD_PATH_TAKEN_REASON`` naming the file kept. Paths are compared
    with ``os.path.normcase``, so a case-insensitive file system does not merge two files either.
    Returns ``(local_path, None)`` or ``(None, reason)`` per entry, in order.
    """
    paths = [confined_local_path(root, target) for _, target in entries]
    owners: Dict[str, int] = {}
    for index, ((relative_path, _), path) in enumerate(zip(entries, paths)):
        if path is None:
            continue
        claim = os.path.normcase(os.path.abspath(path))
        owner = owners.get(claim)
        if owner is None or (_has_empty_segment(entries[owner][0]) and not _has_empty_segment(relative_path)):
            owners[claim] = index
    results = []
    for index, ((relative_path, _), path) in enumerate(zip(entries, paths)):
        if path is None:
            results.append((None, DOWNLOAD_PATH_OUTSIDE_TARGET_REASON))
            continue
        owner = owners[os.path.normcase(os.path.abspath(path))]
        if owner == index:
            results.append((path, None))
        else:
            results.append((None, f"{DOWNLOAD_PATH_TAKEN_REASON} ({entries[owner][0]})"))
    return results


def file_folder_collision(relative_paths: List[str]) -> Optional[tuple]:
    """``(file_path, other_path)`` when one file's local path is also a folder of another file's, else None.

    An asset can hold a file ``/a.txt`` and files under ``/a.txt/`` (two ordinary keys in Amazon S3), and a
    converted single-file asset holds ``/model.glb`` and ``/model.glb/...``. No local folder holds a file
    and a folder of one name, so one of the two could not be written. Local paths drop empty segments (as
    ``confined_local_path`` joins them) and are compared with ``os.path.normcase``. The first file listed
    that is such a folder is returned with the first path listed under it (#2070)."""
    def local_segments(path: str) -> List[str]:
        return [segment for segment in (path or '').split('/') if segment and segment != '.']

    files = {}
    for path in relative_paths:
        files.setdefault(os.path.normcase('/'.join(local_segments(path))), path)
    for path in relative_paths:
        segments = local_segments(path)
        for depth in range(1, len(segments)):
            folder = os.path.normcase('/'.join(segments[:depth]))
            if folder in files:
                return files[folder], path
    return None


# The control characters (C0, DEL and C1) that shell_quote prints escaped; the named escapes, else \xHH
_NAMED_ESCAPES = {'\n': '\\n', '\t': '\\t', '\r': '\\r'}


def is_control_character(char: str) -> bool:
    """Whether ``char`` is a C0 control character, DEL or a C1 control character (U+0000-U+001F, U+007F-U+009F)."""
    code = ord(char)
    return code < 0x20 or 0x7f <= code <= 0x9f


def shell_quote(value: str) -> str:
    """``value`` as one shell word that prints on one line.

    A value holding a control character (``is_control_character``: a line break, a tab, an escape, ...) is
    printed in the ANSI-C form ``$'...'`` that bash and zsh read, each such character escaped (``\\n``,
    ``\\t``, ``\\r``, else ``\\xHH``, a C1 character as its two UTF-8 bytes) and a quote or a backslash as
    ``\\'`` or ``\\\\``, so no line break or terminal sequence reaches the output and the shell reads the exact
    value back. Any other value is ``shlex.quote``d."""
    if not any(is_control_character(char) for char in value):
        return shlex.quote(value)
    escaped = []
    for char in value:
        if char in _NAMED_ESCAPES:
            escaped.append(_NAMED_ESCAPES[char])
        elif is_control_character(char):
            escaped.append(''.join(f"\\x{byte:02x}" for byte in char.encode('utf-8')))
        elif char in ("'", '\\'):
            escaped.append('\\' + char)
        else:
            escaped.append(char)
    return "$'" + ''.join(escaped) + "'"


def path_argument(path) -> str:
    """A local path as the positional argument of a printed command: ``shell_quote``d, with ``./`` in front
    when it starts with ``-``, which the command would read as an option."""
    text = str(path)
    if text.startswith('-'):
        text = './' + text
    return shell_quote(text)


def quoted_name(value: str) -> str:
    """A name in a sentence: in single quotes, or in ``shell_quote``'s ``$'...'`` form when it holds a control
    character, so the sentence stays on one line."""
    if any(is_control_character(char) for char in value):
        return shell_quote(value)
    return f"'{value}'"


# What a file-and-folder refusal says instead of the commands that would download the file or the folder of an
# asset on its own, when the asset's id holds a character no request path may carry (cli_cannot_name_asset)
UNREQUESTABLE_ASSET_ID_SENTENCE = ("This asset's id holds a control character and cannot be used in a CLI request, "
                                   "so vamscli cannot download the file or the folder on its own.")


# What a file-and-folder refusal says instead of those commands when the asset's id names no folder inside the
# download folder (confined_local_path), so the download into the folder of its id has nowhere to go
UNPLACEABLE_ASSET_ID_SENTENCE = ("This asset's id does not name a folder inside the download folder, so vamscli "
                                 "cannot download the file or the folder on its own into it.")


def cli_cannot_name_asset(asset_id: str) -> bool:
    """Whether no vamscli command can name the asset: its id holds a character a request path refuses
    (``api_client.has_control_character``), so a hint command with ``-a <id>`` would be refused too."""
    return has_control_character(asset_id or '')


def hint_lines(sentence: str, *commands: str) -> str:
    """A refusal's way out: ``sentence``, then each command on a line of its own, so no sentence punctuation
    touches a command. Every value interpolated into a command must be ``shell_quote``d by the caller, so each
    command stays one line."""
    return sentence + ''.join(f"\n  {command}" for command in commands)


def check_no_file_folder_collision(relative_paths: List[str],
                                   hint: Optional[Callable[[str, str], str]] = None) -> None:
    """Raise ``FileDownloadError`` before anything is written when two files of one download cannot both
    be written locally (``file_folder_collision``): it names both and how to download each on its own.

    ``hint(file_path, folder)`` gives that last part for a command whose options differ from
    ``assets download``'s (``--file-key``), such as ``assets export`` and ``sync file pull``. The commands and
    options a hint names stand one per line (``hint_lines``), with every value they carry shell-quoted
    (``shell_quote``), so a name holding a quote, a space or ``$(...)`` is pasted as one argument and never run,
    and a name holding a line break or another control character prints escaped, on the command's own line. The
    sentence names both paths with ``quoted_name``."""
    collision = file_folder_collision(relative_paths)
    if collision:
        file_path, other_path = collision
        folder = file_path.rstrip('/') + '/'
        how = hint(file_path, folder) if hint else hint_lines(
            "Download the file or the folder on its own, with the same command and one of these options:",
            f"--file-key {shell_quote(file_path)}",
            f"--file-key {shell_quote(folder)} --recursive")
        file_name, other_name = quoted_name(file_path), quoted_name(other_path)
        raise FileDownloadError(
            f"Cannot download both {file_name} and {other_name}: {file_name} is a file and "
            f"{other_name} is in a folder of the same name, and no local folder can hold both. {how}")


def parse_remote_timestamp(timestamp: Optional[str]) -> Optional[float]:
    """Parse an ISO-8601 timestamp from the API into epoch seconds."""
    if not timestamp:
        return None
    try:
        # Handle 'Z' suffix which fromisoformat rejects before Python 3.11
        return datetime.fromisoformat(timestamp.replace('Z', '+00:00')).timestamp()
    except (ValueError, TypeError):
        return None


def generate_presigned_urls(api_client: APIClient, database_id: str, asset_id: str,
                            file_keys: List[Any],
                            asset_version_id: Optional[str] = None,
                            asset_version_alias: Optional[str] = None) -> Dict[str, Dict[str, Any]]:
    """Generate presigned download URLs for a set of file keys.

    Uses the bulk download API, paging locally in chunks of
    MAX_DOWNLOAD_KEYS_PER_REQUEST keys per request.

    Args:
        file_keys: Each entry is a relative-path string (latest version) or a
            {'key': str, 'versionId': str} dict pinning that file to a specific
            S3 version. Per-file versionIds are mutually exclusive with an
            asset_version_id/asset_version_alias pin.

    Returns:
        Dict keyed by file key (the relative path): {'downloadUrl': str,
        'versionId': Optional[str]} on success, or {'error': str} for keys that
        could not be signed.
    """
    results: Dict[str, Dict[str, Any]] = {}
    if not file_keys:
        return results

    def _key_of(entry):
        return entry['key'] if isinstance(entry, dict) else entry

    for start in range(0, len(file_keys), MAX_DOWNLOAD_KEYS_PER_REQUEST):
        chunk = file_keys[start:start + MAX_DOWNLOAD_KEYS_PER_REQUEST]
        try:
            response = api_client.download_asset_files_bulk(
                database_id, asset_id, chunk,
                asset_version_id=asset_version_id,
                asset_version_alias=asset_version_alias
            )
        except Exception as e:
            # Request-level failure marks every key in the chunk failed;
            # callers aggregate and report per-file errors
            for entry in chunk:
                results[_key_of(entry)] = {'error': str(e)}
            continue

        for entry in response.get('files') or []:
            key = entry.get('key')
            if not key:
                continue
            if entry.get('success') and entry.get('downloadUrl'):
                results[key] = {
                    'downloadUrl': entry['downloadUrl'],
                    'versionId': entry.get('versionId')
                }
            else:
                results[key] = {'error': entry.get('error') or 'URL generation failed'}

        # Any chunk key missing from the response is a failure
        for entry in chunk:
            key = _key_of(entry)
            if key not in results:
                results[key] = {'error': 'URL generation failed'}

    return results


TEMP_DOWNLOAD_SUFFIX = '.vamsdownload'
MAX_FILE_NAME_BYTES = 255  # file-name limit of common Linux and macOS file systems


def file_name_length(name: str, windows: Optional[bool] = None) -> int:
    """Length of a file name in the unit its file system limits: bytes, or UTF-16 code units on Windows (NTFS)."""
    if windows is None:
        windows = os.name == 'nt'
    if windows:
        return len(name.encode('utf-16-le', 'surrogatepass')) // 2
    return len(os.fsencode(name))


def temp_download_path(local_path: Path) -> Path:
    """Path of the temporary file a download is written to before it is renamed into place.

    It sits beside the destination as `<name>.vamsdownload`. A name that would pass the
    255-byte file-name limit once the suffix is added (a final name of 243 to 255 bytes,
    which is itself valid) gets a short hashed name in the same folder instead.
    """
    temp_name = local_path.name + TEMP_DOWNLOAD_SUFFIX
    if len(temp_name.encode('utf-8')) <= MAX_FILE_NAME_BYTES:
        return local_path.with_name(temp_name)
    digest = hashlib.sha256(local_path.name.encode('utf-8')).hexdigest()[:16]
    return local_path.with_name(f'.{digest}{TEMP_DOWNLOAD_SUFFIX}')


class DownloadProgress:
    """Track download progress across all files."""
    
    def __init__(self, files: List[DownloadFileInfo]):
        self.files = files
        self.total_files = len(files)
        self.total_size = sum(f.file_size or 0 for f in files)
        
        # Progress tracking
        self.completed_files = 0
        self.completed_size = 0
        self.failed_files = 0
        self.active_downloads = 0
        self.start_time = time.time()
        
        # File-level progress
        self.file_progress = {}  # relative_key -> {"completed_size": int, "total_size": int, "status": str}
        
        # Initialize file progress
        for file_info in files:
            self.file_progress[file_info.relative_key] = {
                "completed_size": 0,
                "total_size": file_info.file_size or 0,
                "status": "pending"  # pending, downloading, completed, failed
            }
    
    def update_file_progress(self, relative_key: str, completed_size: int, status: str):
        """Update progress for a file."""
        if relative_key in self.file_progress:
            old_completed = self.file_progress[relative_key]["completed_size"]
            self.file_progress[relative_key]["completed_size"] = completed_size
            self.file_progress[relative_key]["status"] = status
            
            # Update overall progress
            size_diff = completed_size - old_completed
            self.completed_size += size_diff
            
            if status == "completed":
                self.completed_files += 1
            elif status == "failed":
                self.failed_files += 1
    
    @property
    def overall_progress(self) -> float:
        """Get overall progress as percentage."""
        if self.total_size == 0:
            return 100.0 if self.completed_files == self.total_files else 0.0
        return (self.completed_size / self.total_size) * 100
    
    @property
    def elapsed_time(self) -> float:
        """Get elapsed time in seconds."""
        return time.time() - self.start_time
    
    @property
    def estimated_time_remaining(self) -> Optional[float]:
        """Estimate time remaining in seconds."""
        if self.completed_size == 0:
            return None
        
        elapsed = self.elapsed_time
        rate = self.completed_size / elapsed
        remaining_size = self.total_size - self.completed_size
        
        if rate > 0:
            return remaining_size / rate
        return None
    
    @property
    def download_speed(self) -> float:
        """Get current download speed in bytes per second."""
        elapsed = self.elapsed_time
        if elapsed > 0:
            return self.completed_size / elapsed
        return 0.0


class StreamingDownloadProgress:
    """Track download progress when files are added incrementally via a queue."""

    def __init__(self):
        self.total_files = 0
        self.total_size = 0
        self.completed_files = 0
        self.completed_size = 0
        self.failed_files = 0
        self.active_downloads = 0
        self.start_time = time.time()
        self.file_progress: Dict[str, Dict] = {}
        self._finished_producing = False

    def add_file(self, file_info: DownloadFileInfo):
        self.total_files += 1
        self.total_size += file_info.file_size or 0
        self.file_progress[file_info.relative_key] = {
            "completed_size": 0,
            "total_size": file_info.file_size or 0,
            "status": "pending",
        }

    def mark_producing_done(self):
        self._finished_producing = True

    def update_file_progress(self, relative_key: str, completed_size: int, status: str):
        if relative_key in self.file_progress:
            old_completed = self.file_progress[relative_key]["completed_size"]
            self.file_progress[relative_key]["completed_size"] = completed_size
            self.file_progress[relative_key]["status"] = status
            self.completed_size += completed_size - old_completed
            if status == "completed":
                self.completed_files += 1
            elif status == "failed":
                self.failed_files += 1

    @property
    def overall_progress(self) -> float:
        if self.total_size == 0:
            return 100.0 if self.completed_files == self.total_files else 0.0
        return (self.completed_size / self.total_size) * 100

    @property
    def elapsed_time(self) -> float:
        return time.time() - self.start_time

    @property
    def estimated_time_remaining(self) -> Optional[float]:
        if self.completed_size == 0:
            return None
        rate = self.completed_size / self.elapsed_time
        if rate > 0:
            return (self.total_size - self.completed_size) / rate
        return None

    @property
    def download_speed(self) -> float:
        elapsed = self.elapsed_time
        return self.completed_size / elapsed if elapsed > 0 else 0.0


RESUME_STATE_SUFFIX = '.state'
RESUME_STATE_VERSION = 1


def resume_state_path(local_path: Path) -> Path:
    """Sidecar of a partial download: ``<partial name>.state``, or a short hashed name when that would pass the file-name limit."""
    name = temp_download_path(local_path).name + RESUME_STATE_SUFFIX
    if len(name.encode('utf-8')) <= MAX_FILE_NAME_BYTES:
        return local_path.with_name(name)
    digest = hashlib.sha256(local_path.name.encode('utf-8')).hexdigest()[:16]
    return local_path.with_name(f'.{digest}{TEMP_DOWNLOAD_SUFFIX}{RESUME_STATE_SUFFIX}')


def read_resume_state(state_path: Path) -> Optional[Dict[str, Any]]:
    """The sidecar's state, or None when it is missing, unreadable or not a state this CLI wrote."""
    try:
        data = json.loads(state_path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get('version') != RESUME_STATE_VERSION:
        return None
    if not data.get('etag') or not isinstance(data.get('size'), int) or not isinstance(data.get('bytesWritten'), int):
        return None
    return data


def write_resume_state(state_path: Path, etag: str, size: int, bytes_written: int,
                       version_id: Optional[str]) -> None:
    """Write the sidecar atomically. It holds no URL, token or signature: only the object's identity and progress."""
    payload = {'version': RESUME_STATE_VERSION, 'versionId': version_id, 'etag': etag,
               'size': size, 'bytesWritten': bytes_written}
    tmp = state_path.with_name(state_path.name + '.tmp')
    tmp.write_text(json.dumps(payload), encoding='utf-8')
    os.replace(tmp, state_path)


def _remove_quietly(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _content_range_total(header: Optional[str], offset: int) -> Optional[int]:
    """Total size from ``Content-Range: bytes <offset>-<end>/<total>``, or None when the header does not start at ``offset``."""
    match = re.match(r'^bytes (\d+)-(\d+)/(\d+)$', (header or '').strip())
    if not match or int(match.group(1)) != offset:
        return None
    return int(match.group(3))


# How often a resumable download records its progress in the sidecar.
RESUME_STATE_INTERVAL_BYTES = 8 * 1024 * 1024


class DownloadManager:
    """Manages file downloads with progress monitoring and retry logic."""

    def __init__(self, api_client: APIClient, max_parallel: int = DEFAULT_PARALLEL_DOWNLOADS,
                 max_retries: int = DEFAULT_DOWNLOAD_RETRY_ATTEMPTS, 
                 timeout: int = DEFAULT_DOWNLOAD_TIMEOUT,
                 progress_callback: Optional[Callable[[DownloadProgress], None]] = None,
                 resume: bool = False):
        self.api_client = api_client
        self.max_parallel = max_parallel
        self.max_retries = max_retries
        self.timeout = timeout  # seconds a transfer may go without receiving data; there is no total limit
        self.resume = resume
        self.progress_callback = progress_callback
        self.session = None
        self._hint_given = False
        
    async def __aenter__(self):
        """Async context manager entry."""
        connector = aiohttp.TCPConnector(limit=self.max_parallel * 2)
        # No total limit: a large file takes as long as it takes. A connection that cannot be made
        # or that sends nothing for `timeout` seconds still fails (and is retried).
        timeout = aiohttp.ClientTimeout(
            total=None, connect=DEFAULT_DOWNLOAD_CONNECT_TIMEOUT, sock_connect=DEFAULT_DOWNLOAD_CONNECT_TIMEOUT,
            sock_read=self.timeout)
        # Each file is saved byte for byte as Amazon S3 stores it, as `aws s3 cp` saves it: a body
        # stored with a Content-Encoding (a gzip-compressed glTF, for example) is not decoded, so
        # the bytes written match the response's Content-Length and the size VAMS lists for the
        # file. `identity` asks every hop not to add an encoding the session would leave in place.
        self.session = aiohttp.ClientSession(
            connector=connector,
            timeout=timeout,
            auto_decompress=False,
            headers={'Accept-Encoding': 'identity'},
        )
        return self
    
    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Async context manager exit."""
        if self.session:
            await self.session.close()
    
    async def download_files(self, files: List[DownloadFileInfo]) -> Dict[str, Any]:
        """Download all files and return comprehensive results."""
        progress = DownloadProgress(files)
        
        if self.progress_callback:
            self.progress_callback(progress)
        
        # Create download tasks with concurrency control
        semaphore = asyncio.Semaphore(self.max_parallel)
        tasks = [self._download_file_with_retry(file_info, semaphore, progress) 
                for file_info in files]
        
        # Execute downloads
        results = await asyncio.gather(*tasks, return_exceptions=True)
        
        # Process results
        successful_files = []
        failed_files = []
        
        for i, result in enumerate(results):
            file_info = files[i]
            if isinstance(result, Exception):
                failed_files.append({
                    "relative_key": file_info.relative_key,
                    "local_path": str(file_info.local_path),
                    "error": _download_failure_reason(result)
                })
            elif result.get("success"):
                successful_files.append({
                    "relative_key": file_info.relative_key,
                    "local_path": str(file_info.local_path),
                    **_success_fields(result)
                })
            else:
                failed_files.append({
                    "relative_key": file_info.relative_key,
                    "local_path": str(file_info.local_path),
                    "error": result.get("error", "Unknown error")
                })
        
        bytes_written = _bytes_written(successful_files)
        return {**_resume_summary(successful_files, self.resume), **{
            "overall_success": len(failed_files) == 0,
            "total_files": len(files),
            "successful_files": len(successful_files),
            "failed_files": len(failed_files),
            "total_size": bytes_written,
            "total_size_formatted": format_file_size(bytes_written),
            "download_duration": progress.elapsed_time,
            "average_speed": progress.download_speed,
            "average_speed_formatted": format_file_size(int(progress.download_speed)) + "/s",
            "successful_downloads": successful_files,
            "failed_downloads": failed_files
        }}

    async def _download_file_with_retry(self, file_info: DownloadFileInfo, 
                                      semaphore: asyncio.Semaphore, 
                                      progress: DownloadProgress) -> Dict[str, Any]:
        """Download a single file with retry logic."""
        async with semaphore:
            progress.active_downloads += 1
            
            try:
                for attempt in range(self.max_retries + 1):
                    try:
                        progress.update_file_progress(file_info.relative_key, 0, "downloading")
                        
                        if self.progress_callback:
                            self.progress_callback(progress)
                        
                        result = await self._download_single_file(file_info, progress)
                        
                        progress.update_file_progress(
                            file_info.relative_key, 
                            result.get("size", 0), 
                            "completed"
                        )
                        
                        if self.progress_callback:
                            self.progress_callback(progress)

                        return {"success": True, **_success_fields(result)}

                    except Exception as e:
                        if attempt < self.max_retries:
                            # Wait before retry with exponential backoff
                            wait_time = min(2 ** attempt, 30)  # Max 30 seconds
                            await asyncio.sleep(wait_time)
                        else:
                            # Final attempt failed
                            progress.update_file_progress(file_info.relative_key, 0, "failed")
                            
                            if self.progress_callback:
                                self.progress_callback(progress)
                            
                            return {"success": False, "error": _download_failure_reason(e)}
                            
            finally:
                progress.active_downloads -= 1
    
    async def _download_single_file(self, file_info: DownloadFileInfo, progress) -> Dict[str, Any]:
        """Download a single file from S3."""
        # Ensure local directory exists
        file_info.local_path.parent.mkdir(parents=True, exist_ok=True)

        # A name over the file-system limit cannot be saved, so refuse it before any transfer
        if file_name_length(file_info.local_path.name) > MAX_FILE_NAME_BYTES:
            raise DownloadError(
                f"File name too long ({MAX_FILE_NAME_BYTES} bytes at most, 255 UTF-16 units on Windows): {file_info.relative_key}"
            )

        # Download to a temporary file so failed transfers never leave a
        # partial file at the final path, then atomically replace
        temp_path = temp_download_path(file_info.local_path)
        state_path = resume_state_path(file_info.local_path)
        # With resume, a failed transfer keeps its partial file and sidecar for the next attempt or run
        keep_partial = False
        restarted_reason = None
        resumed_from = 0

        try:
            for _pass in range(2):
                offset, state = 0, None
                if self.resume:
                    state = read_resume_state(state_path)
                    try:
                        have = temp_path.stat().st_size if temp_path.exists() else 0
                    except OSError:
                        have = 0
                    if state and 0 < have < state['size'] and have >= state['bytesWritten']:
                        offset = have
                    elif state or have:
                        restarted_reason = restarted_reason or "the saved partial file could not be continued"
                        state = None
                else:
                    if state_path.exists() and not self._hint_given:
                        # An earlier --resume run left a partial file. Say so once instead of silently starting over.
                        self._hint_given = True
                        click.echo("A partial download from an earlier run was found and is being discarded "
                                   "because --resume was not given. Add --resume to continue it.", err=True)
                    _remove_quietly(state_path)

                headers = {'Range': f'bytes={offset}-', 'If-Match': state['etag']} if offset else None
                async with self.session.get(file_info.download_url, **({'headers': headers} if headers else {})) as response:
                    if offset and response.status in (412, 416):
                        # The object changed since the partial file was saved (or the range no longer fits it)
                        _remove_quietly(temp_path)
                        _remove_quietly(state_path)
                        restarted_reason = "the file changed in VAMS since the partial download was saved"
                        continue
                    if response.status not in (200, 206):
                        # As for a refused part upload, neither the reason nor the log carries the body:
                        # an Amazon S3 error response to a presigned request can repeat the request's
                        # signed parts. The status, the S3 error code and the request id are kept.
                        body = await response.text()
                        code = _s3_error_field(body, "Code")
                        request_id = _s3_error_field(body, "RequestId")
                        log_debug(f"Download of {file_info.relative_key} answered HTTP {response.status}"
                                  + (f" ({code})" if code else "")
                                  + (f", S3 request id {request_id}" if request_id else ""))
                        raise DownloadError(
                            f"Download of {file_info.relative_key} failed: Amazon S3 answered HTTP "
                            f"{response.status}" + (f" ({code})" if code else "")
                        )

                    etag = response.headers.get('ETag')
                    version_header = response.headers.get('x-amz-version-id')
                    if offset and response.status == 206:
                        total = _content_range_total(response.headers.get('Content-Range'), offset)
                        if (total is None or total != state['size'] or (etag and etag != state['etag'])
                                or (version_header and state.get('versionId') and version_header != state['versionId'])):
                            # A different object, or an answer that does not continue where the partial file ends
                            _remove_quietly(temp_path)
                            _remove_quietly(state_path)
                            restarted_reason = "the file changed in VAMS since the partial download was saved"
                            continue
                        expected_size = total
                        resumed_from = offset
                    else:
                        if offset:
                            # The server ignored the Range header: take the whole body
                            restarted_reason = restarted_reason or "the server did not honour the range request"
                        offset = 0
                        content_length = response.headers.get('Content-Length')
                        expected_size = int(content_length) if content_length else file_info.file_size

                    if self.resume and etag and expected_size is not None:
                        keep_partial = True
                        write_resume_state(state_path, etag, expected_size, offset, version_header)
                    last_state_write = offset

                    # Write file with progress updates
                    downloaded_size = offset
                    async with aiofiles.open(temp_path, 'ab' if offset else 'wb') as f:
                        try:
                            async for chunk in response.content.iter_chunked(8192):  # 8KB chunks
                                await f.write(chunk)
                                downloaded_size += len(chunk)

                                # Update progress periodically
                                progress.update_file_progress(file_info.relative_key, downloaded_size, "downloading")

                                if self.progress_callback:
                                    self.progress_callback(progress)

                                if (keep_partial and etag
                                        and downloaded_size - last_state_write >= RESUME_STATE_INTERVAL_BYTES):
                                    await f.flush()
                                    write_resume_state(state_path, etag, expected_size, downloaded_size, version_header)
                                    last_state_write = downloaded_size
                        finally:
                            if keep_partial and etag:
                                # Record what reached the disk, so a retry or a later run continues from it
                                try:
                                    await f.flush()
                                    write_resume_state(state_path, etag, expected_size, downloaded_size, version_header)
                                except OSError:
                                    pass
                break

            if expected_size is not None and downloaded_size != expected_size:
                raise DownloadError(
                    f"Size mismatch for {file_info.relative_key}: "
                    f"expected {expected_size} bytes, received {downloaded_size} bytes"
                )

            os.replace(temp_path, file_info.local_path)
            keep_partial = False
            _remove_quietly(state_path)
        except BaseException as error:
            # Clean up the temporary file on any failure or cancellation, unless the download can resume
            # from it. A size mismatch is not resumable: the bytes are not the object's.
            if not keep_partial or isinstance(error, DownloadError) and 'Size mismatch' in str(error):
                _remove_quietly(temp_path)
                _remove_quietly(state_path)
            raise

        # Preserve the remote timestamp so change detection can compare mtimes
        if file_info.last_modified is not None:
            try:
                os.utime(file_info.local_path, (file_info.last_modified, file_info.last_modified))
            except OSError:
                pass

        result = {"size": downloaded_size}
        if self.resume:
            result["resumed_from"] = resumed_from
            result["restarted_reason"] = restarted_reason
        return result


    async def download_files_streamed(self, queue: 'asyncio.Queue[Optional[DownloadFileInfo]]',
                                      progress: StreamingDownloadProgress) -> Dict[str, Any]:
        """Download files as they are added to the queue by a producer.

        The producer puts DownloadFileInfo items into the queue, then puts None
        to signal completion.  Consumer workers pull items and download them
        concurrently, bounded by max_parallel.
        """
        semaphore = asyncio.Semaphore(self.max_parallel)
        all_files: List[DownloadFileInfo] = []
        successful_files: List[Dict] = []
        failed_files: List[Dict] = []
        pending_tasks: List[asyncio.Task] = []

        async def _consume():
            while True:
                file_info = await queue.get()
                if file_info is None:
                    queue.task_done()
                    break
                progress.add_file(file_info)
                all_files.append(file_info)
                task = asyncio.create_task(
                    self._download_file_with_retry_streaming(file_info, semaphore, progress)
                )
                pending_tasks.append(task)
                queue.task_done()

        await _consume()
        progress.mark_producing_done()

        if pending_tasks:
            results = await asyncio.gather(*pending_tasks, return_exceptions=True)
            for i, result in enumerate(results):
                fi = all_files[i]
                if isinstance(result, Exception):
                    failed_files.append({"relative_key": fi.relative_key, "local_path": str(fi.local_path), "error": _download_failure_reason(result)})
                elif result.get("success"):
                    successful_files.append({"relative_key": fi.relative_key, "local_path": str(fi.local_path), **_success_fields(result)})
                else:
                    failed_files.append({"relative_key": fi.relative_key, "local_path": str(fi.local_path), "error": result.get("error", "Unknown error")})

        bytes_written = _bytes_written(successful_files)
        return {**_resume_summary(successful_files, self.resume), **{
            "overall_success": len(failed_files) == 0,
            "total_files": len(all_files),
            "successful_files": len(successful_files),
            "failed_files": len(failed_files),
            "total_size": bytes_written,
            "total_size_formatted": format_file_size(bytes_written),
            "download_duration": progress.elapsed_time,
            "average_speed": progress.download_speed,
            "average_speed_formatted": format_file_size(int(progress.download_speed)) + "/s",
            "successful_downloads": successful_files,
            "failed_downloads": failed_files,
        }}

    async def _download_file_with_retry_streaming(self, file_info: DownloadFileInfo,
                                                   semaphore: asyncio.Semaphore,
                                                   progress: StreamingDownloadProgress) -> Dict[str, Any]:
        """Download a single file with retry logic (streaming progress variant)."""
        async with semaphore:
            progress.active_downloads += 1
            try:
                for attempt in range(self.max_retries + 1):
                    try:
                        progress.update_file_progress(file_info.relative_key, 0, "downloading")
                        if self.progress_callback:
                            self.progress_callback(progress)

                        result = await self._download_single_file(file_info, progress)
                        downloaded_size = result.get("size", 0)

                        progress.update_file_progress(file_info.relative_key, downloaded_size, "completed")
                        if self.progress_callback:
                            self.progress_callback(progress)
                        return {"success": True, **_success_fields(result)}

                    except Exception as e:
                        if attempt < self.max_retries:
                            await asyncio.sleep(min(2 ** attempt, 30))
                        else:
                            progress.update_file_progress(file_info.relative_key, 0, "failed")
                            if self.progress_callback:
                                self.progress_callback(progress)
                            return {"success": False, "error": _download_failure_reason(e)}
            finally:
                progress.active_downloads -= 1


def _success_fields(result: Dict[str, Any]) -> Dict[str, Any]:
    """The per-file fields of a finished download: its size, plus (resume mode only) where it continued from
    and why it started over, when it did."""
    size = result.get("size", 0)
    resumed_from = result.get("resumed_from") or 0
    # `size` stays the file's size; `bytes_downloaded` is what this run fetched (less when it continued a partial file)
    fields = {"size": size, "bytes_downloaded": max(size - resumed_from, 0)}
    if "resumed_from" in result:
        fields["resumed_from"] = result.get("resumed_from") or 0
        if result.get("restarted_reason"):
            fields["restarted_reason"] = result["restarted_reason"]
    return fields


def _resume_summary(successful_files: List[Dict[str, Any]], resume: bool) -> Dict[str, Any]:
    """Top-level resume counters, present only when the download ran with resume (additive to the result)."""
    base = {"bytes_downloaded": sum(f.get("bytes_downloaded", f.get("size") or 0) for f in successful_files)}
    if not resume:
        return base
    return {
        **base,
        "resumed_files": sum(1 for f in successful_files if f.get("resumed_from")),
        "restarted_files": [
            {"relative_key": f["relative_key"], "reason": f["restarted_reason"]}
            for f in successful_files if f.get("restarted_reason")
        ],
    }


def _bytes_written(successful_files: List[Dict[str, Any]]) -> int:
    """Sum the bytes written to disk by the downloads that completed.

    A result's ``total_size`` reports this rather than the planned size: the planned size is the sum of
    the sizes the caller passed in, which is 0 for a file whose size the listing did not supply (a
    single-file or preview download), and it also counts files that then failed.
    """
    return sum(f.get("size") or 0 for f in successful_files)


def format_file_size(size_bytes: int) -> str:
    """Format file size in human readable format."""
    if size_bytes == 0:
        return "0 B"
    
    size_names = ["B", "KB", "MB", "GB", "TB"]
    i = 0
    size = float(size_bytes)
    
    while size >= 1024.0 and i < len(size_names) - 1:
        size /= 1024.0
        i += 1
    
    return f"{size:.1f} {size_names[i]}"


def format_duration(seconds: float) -> str:
    """Format duration in human readable format."""
    if seconds < 60:
        return f"{seconds:.1f}s"
    elif seconds < 3600:
        minutes = int(seconds // 60)
        secs = int(seconds % 60)
        return f"{minutes}m {secs}s"
    else:
        hours = int(seconds // 3600)
        minutes = int((seconds % 3600) // 60)
        return f"{hours}h {minutes}m"


class FileTreeBuilder:
    """Build file tree structures from API responses."""
    
    @staticmethod
    def build_file_tree(files: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Build a hierarchical tree structure from flat file list."""
        tree = {}
        
        for file_item in files:
            relative_path = file_item.get('relativePath', '')
            if not relative_path:
                continue
                
            # Split path into components
            path_parts = relative_path.strip('/').split('/')
            current_level = tree
            
            # Navigate/create tree structure
            for i, part in enumerate(path_parts):
                if part not in current_level:
                    current_level[part] = {
                        'is_folder': i < len(path_parts) - 1 or file_item.get('isFolder', False),
                        'file_info': file_item if i == len(path_parts) - 1 else None,
                        'children': {}
                    }
                current_level = current_level[part]['children']
        
        return tree
    
    @staticmethod
    def get_files_under_prefix(files: List[Dict[str, Any]], prefix: str, recursive: bool = False) -> List[Dict[str, Any]]:
        """Get all files under a specific prefix, excluding folder objects."""
        if not prefix.endswith('/'):
            prefix += '/'
        
        matching_files = []
        for file_item in files:
            # Skip folder objects - only download actual files
            if file_item.get('isFolder'):
                continue
                
            relative_path = file_item.get('relativePath', '')
            
            if relative_path.startswith(prefix):
                if recursive:
                    # Include all files under the prefix
                    matching_files.append(file_item)
                else:
                    # Only include direct children (no additional slashes after prefix)
                    remaining_path = relative_path[len(prefix):]
                    if '/' not in remaining_path or remaining_path.endswith('/'):
                        matching_files.append(file_item)
        
        return matching_files
    
    @staticmethod
    def flatten_file_list(files: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Flatten file list and detect conflicts."""
        flattened = {}
        conflicts = []
        
        for file_item in files:
            if file_item.get('isFolder'):
                continue  # Skip folders in flattened view
                
            relative_path = file_item.get('relativePath', '')
            filename = Path(relative_path).name
            
            if filename in flattened:
                conflicts.append(filename)
            else:
                flattened[filename] = file_item
        
        if conflicts:
            raise FileDownloadError(f"Filename conflicts detected in flattened download: {', '.join(conflicts)}")
        
        return list(flattened.values())


class AssetTreeTraverser:
    """Traverse asset link trees for multi-asset downloads."""
    
    def __init__(self, api_client: APIClient):
        self.api_client = api_client
    
    async def traverse_asset_tree(self, database_id: str, asset_id: str, max_depth: int) -> List[Dict[str, Any]]:
        """Traverse asset link children tree to specified depth."""
        visited_assets = set()
        assets_to_download = []
        
        await self._traverse_recursive(database_id, asset_id, 0, max_depth, visited_assets, assets_to_download)
        
        return assets_to_download
    
    async def _traverse_recursive(self, database_id: str, asset_id: str, current_depth: int, 
                                max_depth: int, visited_assets: set, assets_to_download: List[Dict[str, Any]]):
        """Recursively traverse asset tree."""
        # Avoid infinite loops
        asset_key = f"{database_id}:{asset_id}"
        if asset_key in visited_assets:
            return
        
        visited_assets.add(asset_key)
        
        # Add current asset to download list
        assets_to_download.append({
            "databaseId": database_id,
            "assetId": asset_id,
            "depth": current_depth
        })
        
        # If we haven't reached max depth, get children
        if current_depth < max_depth:
            try:
                links_response = self.api_client.get_asset_links_for_asset(database_id, asset_id, child_tree_view=True)
                children = links_response.get('children', [])
                
                # Traverse each child
                for child in children:
                    child_database_id = child.get('databaseId')
                    child_asset_id = child.get('assetId')
                    
                    if child_database_id and child_asset_id:
                        await self._traverse_recursive(
                            child_database_id, child_asset_id, current_depth + 1,
                            max_depth, visited_assets, assets_to_download
                        )
                        
                        # Also traverse nested children
                        await self._traverse_children_recursive(
                            child.get('children', []), current_depth + 1,
                            max_depth, visited_assets, assets_to_download
                        )
                        
            except Exception as e:
                # Log error but continue with other assets
                pass
    
    async def _traverse_children_recursive(self, children: List[Dict[str, Any]], current_depth: int,
                                         max_depth: int, visited_assets: set, assets_to_download: List[Dict[str, Any]]):
        """Recursively traverse nested children from tree view."""
        for child in children:
            child_database_id = child.get('databaseId')
            child_asset_id = child.get('assetId')
            
            if child_database_id and child_asset_id:
                await self._traverse_recursive(
                    child_database_id, child_asset_id, current_depth,
                    max_depth, visited_assets, assets_to_download
                )
                
                # Traverse nested children
                await self._traverse_children_recursive(
                    child.get('children', []), current_depth + 1,
                    max_depth, visited_assets, assets_to_download
                )
