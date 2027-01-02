"""
VAMS CLI Service - Python wrapper around the VAMS CLI tool (vamscli).

Provides typed Python methods for VAMS operations by executing CLI commands
via subprocess and parsing their JSON output.

Prerequisites:
    - VAMS CLI installed from the VAMS repository and on PATH
      (pip install -e <path-to-VAMS>/tools/VamsCLI; VamsCLI is not published on PyPI)
    - Profile configured via: vamscli --profile <profile> setup <api-gateway-url>
"""

import fnmatch
import json
import logging
import os
import re
import subprocess
import shutil
import tempfile
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .storage_adapter.cli_version import MIN_CLI_VERSION, parse_version, version_problem

logger = logging.getLogger(__name__)

# An allow list made up only of these places no restriction, so it is treated exactly like an
# absent one rather than as a pattern to match against.
_MATCH_EVERYTHING_PATTERNS = ("*", "**", "*.*", "/*", "/**")

# How many failed file keys a transfer-failure message names before it summarizes the rest.
_MAX_NAMED_TRANSFER_FAILURES = 5
# The longest failure reason a transfer-failure message carries for one file.
_MAX_TRANSFER_REASON_CHARS = 200
# The start of an Amazon S3 error response: XML (also HTML-escaped), a JSON body, or the plain
# ``Code: ... Message: ...`` / ``Token-<n>:`` text form. And a URL with its query string (group 1 is
# the URL without it), and a bare ``x-amz-*`` or token ``key=value`` pair outside a URL.
_S3_ERROR_RESPONSE = re.compile(
    r"(?:<|&lt;)(?:\?xml|Error\b)"
    r"|\{\s*\"(?:Code|Token-\d+|__type)\"\s*:"
    r"|\"Error\"\s*:\s*\{"
    r"|\bCode:\s*\w+\s+Message:"
    r"|\bToken-\d+\s*:",
    re.IGNORECASE)
_URL_QUERY = re.compile(r"(https?://[^\s?#]*)[?#]\S*")
_SECRET_PAIR = re.compile(
    r"\b(x-amz-[a-z0-9-]+|(?:session|security)[_-]?token)(\s*[=:]\s*)[^\s&\"',;]+", re.IGNORECASE)
# How much of a command's stdout and of its stderr the DEBUG log carries.
_MAX_DEBUG_OUTPUT_CHARS = 500
# How much of a command's stderr or of a CLI error document an error message carries.
_MAX_ERROR_OUTPUT_CHARS = 500

# The Amazon CA bundle an operator may place in the extension's certs directory (see certs/README.md).
_BUNDLED_CA_FILE = os.path.normpath(
    os.path.join(os.path.dirname(__file__), "..", "..", "..", "certs", "amazon-ca-bundle.pem"))
# The operating system's CA bundle: Debian and Ubuntu, then Amazon Linux, RHEL and Fedora.
_SYSTEM_CA_FILES = ("/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt")
_CA_ENV_KEYS = ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE")
_merged_ca_file: Optional[str] = None


def _merged_ca_bundle(system_file: str, bundled_file: str) -> str:
    """The system bundle followed by the bundled Amazon certificates, written once per process into a
    private directory so no other local user can supply or alter the trust store."""
    global _merged_ca_file
    if _merged_ca_file is None or not os.path.isfile(_merged_ca_file):
        path = os.path.join(tempfile.mkdtemp(prefix="vams_ca_"), "ca-bundle.pem")
        with open(path, "wb") as merged:
            for source in (system_file, bundled_file):
                with open(source, "rb") as src:
                    merged.write(src.read())
                    merged.write(b"\n")
        _merged_ca_file = path
    return _merged_ca_file


def _ca_environment(env: Dict[str, str], *, bundled_file: str = _BUNDLED_CA_FILE,
                    system_files=_SYSTEM_CA_FILES) -> Dict[str, str]:
    """``env`` with the CA bundle the CLI subprocess verifies TLS against. Isaac Sim sets its own
    ``SSL_CERT_FILE``, which Amazon S3 certificate verification fails against, so an inherited value is
    never passed on: the system bundle (merged with a bundled Amazon bundle when one is present) is
    named instead, or, with no system bundle, the bundled one alone; with neither the inherited value
    is dropped and the CLI falls back to its own default trust store."""
    system_file = next((path for path in system_files if os.path.isfile(path)), None)
    has_bundled = os.path.isfile(bundled_file)
    if system_file and has_bundled:
        ca_file = _merged_ca_bundle(system_file, bundled_file)
    else:
        ca_file = system_file or (bundled_file if has_bundled else None)
    for key in _CA_ENV_KEYS:
        if ca_file:
            env[key] = ca_file
        else:
            env.pop(key, None)
    return env


def _is_extension_pattern(pattern: str) -> bool:
    """True for the two equivalent extension forms, '*.ext' and '.ext', where ext is alphanumeric
    with no path separator. A general glob ('*skip*', '/models/*') or an exact path is not one."""
    if "/" in pattern:
        return False
    if pattern.startswith("*."):
        ext = pattern[1:]
    elif pattern.startswith("."):
        ext = pattern
    else:
        return False
    body = ext[1:]
    return bool(body) and body.isalnum()


def _matches_any(relative_key: str, patterns: Optional[List[str]]) -> bool:
    """True when a relative file key matches any pattern. Case-insensitive and OS-independent.

    A pattern matches by extension ('*.glb' or '.glb'), by glob against either the full relative key
    or the file name, or as an exact key. ``fnmatchcase`` on already-lowered strings rather than
    ``fnmatch``, which applies OS-specific case folding and would differ between Windows and Linux.
    """
    fk = (relative_key or "").lower()
    name = fk.rstrip("/").split("/")[-1]
    for pattern in patterns or []:
        if not pattern:
            continue
        pat = pattern.lower()
        if _is_extension_pattern(pattern):
            ext = pat[1:] if pat.startswith("*.") else pat
            if name.endswith(ext):
                return True
        elif fnmatch.fnmatchcase(fk, pat) or fnmatch.fnmatchcase(name, pat):
            return True
        elif pat == fk:
            return True
    return False


def _passes_input_file_filters(relative_key: str,
                               filters: Optional[Dict[str, List[str]]]) -> bool:
    """Whether one concrete input file passes an inputFileFilters ``{allow, exclude}`` map.

    Mirrors the service's allow-then-exclude evaluation for a single file: an open allow list
    (absent, empty, or only match-everything patterns) admits everything, and exclude is applied
    after allow. The key is normalized to the leading-slash form the execute request carries, so a
    filter written as a path glob ('/models/*') is evaluated against the same string the service
    sees.
    """
    filters = filters or {}
    key = relative_key or ""
    if not key.startswith("/"):
        key = f"/{key}"
    allow = [] if _is_open_allow_list(filters.get("allow")) else (filters.get("allow") or [])
    exclude = filters.get("exclude") or []
    if allow and not _matches_any(key, allow):
        return False
    if exclude and _matches_any(key, exclude):
        return False
    return True


def _is_open_allow_list(allow: Optional[List[str]]) -> bool:
    """True when an allow list places no restriction: absent, empty, or only match-everything."""
    patterns = [p.strip() for p in (allow or []) if p and p.strip()]
    return not patterns or all(p in _MATCH_EVERYTHING_PATTERNS for p in patterns)


def _transfer_reason(value: Any) -> Optional[str]:
    """A reported failure reason as one bounded line, or None when the report gives none.

    vamscli releases before 2.7.1 report a refused download as ``Download failed with status <n>: <S3
    error response>``, and the S3 response of an ``ExpiredToken`` refusal quotes the session token. The
    reason keeps what comes before the response (``<?xml`` or ``<Error``) and drops the query string of
    any URL, so neither a token nor a URL signature reaches the message, which the callers show and log.
    The DEBUG lines of ``_execute_command`` make the same cut (``_debug_output``)."""
    if not isinstance(value, str):
        return None
    text = _scrub_output(" ".join(value.split()), _MAX_TRANSFER_REASON_CHARS + 1).rstrip(" :")
    if not text:
        return None
    if len(text) > _MAX_TRANSFER_REASON_CHARS:
        text = text[:_MAX_TRANSFER_REASON_CHARS - 3] + "..."
    return text


def _scrub_output(text: Optional[str], limit: int) -> str:
    """A command's output or error text as a log line or message carries it: cut at the start of an
    Amazon S3 error response, with the query string of every URL and any bare ``x-amz-*`` or token
    value dropped, then bounded to ``limit`` characters. The cut runs on the whole text before it is
    bounded, so a response that starts within the bound is removed too. Every place that shows or logs
    command output goes through here."""
    if not text:
        return ""
    text = _S3_ERROR_RESPONSE.split(text, 1)[0]
    text = _SECRET_PAIR.sub(r"\1\2<redacted>", _URL_QUERY.sub(r"\1", text))
    if len(text) > limit:
        text = text[:limit]
    return text


def _debug_output(text: Optional[str]) -> str:
    """A command's stdout or stderr as the DEBUG log carries it."""
    return _scrub_output(text, _MAX_DEBUG_OUTPUT_CHARS)


def _failed_transfer_entries(payload: Dict[str, Any]) -> List[Tuple[str, Optional[str]]]:
    """The relative keys a transfer report says failed, each with the reason it gives.

    ``assets download`` reports them as ``failed_downloads`` entries carrying ``relative_key`` and
    ``error``; ``file upload`` reports them as a per-sequence ``failed_files`` list of relative keys
    under ``sequence_results`` (its top-level ``failed_files`` is a count, not a list), with each
    file's reason in the sequence's ``failed_file_errors`` and the whole sequence's in its ``error``.
    """
    entries: List[Tuple[str, Optional[str]]] = []
    for entry in payload.get("failed_downloads") or []:
        if isinstance(entry, dict):
            entries.append((entry.get("relative_key") or entry.get("local_path") or "?",
                            _transfer_reason(entry.get("error"))))
        else:
            entries.append((str(entry), None))
    for sequence in payload.get("sequence_results") or []:
        if not isinstance(sequence, dict):
            continue
        recorded = {entry.get("relative_key"): entry.get("error")
                    for entry in sequence.get("failed_file_errors") or []
                    if isinstance(entry, dict)}
        for entry in sequence.get("failed_files") or []:
            key = entry if isinstance(entry, str) else str(entry)
            entries.append((key, _transfer_reason(recorded.get(key))
                            or _transfer_reason(sequence.get("error"))))
    return entries


def _describe_transfer_failure(payload: Dict[str, Any]) -> str:
    """A one-line summary of a transfer report, distinguishing a partial from a total failure."""
    total = payload.get("total_files") or 0
    successful = payload.get("successful_files") or 0
    entries = _failed_transfer_entries(payload)
    keys = [f"{key}: {reason}" if reason else key for key, reason in entries]
    failed_count = payload.get("failed_files")
    if not isinstance(failed_count, int):
        failed_count = len(keys)

    if successful and total and successful < total:
        summary = (f"Transfer partially failed: {successful} of {total} file(s) succeeded, "
                   f"{failed_count} failed")
    else:
        summary = f"Transfer failed: {failed_count} of {total} file(s) failed"

    if keys:
        named = ", ".join(keys[:_MAX_NAMED_TRANSFER_FAILURES])
        if len(keys) > _MAX_NAMED_TRANSFER_FAILURES:
            named += f", ... (+{len(keys) - _MAX_NAMED_TRANSFER_FAILURES} more)"
        summary = f"{summary} ({named})"
    return summary


class VamsCliError(Exception):
    """Raised when a VAMS CLI command fails."""

    def __init__(self, message: str, error_type: str = "Error", exit_code: int = 1):
        self.error_type = error_type
        self.exit_code = exit_code
        super().__init__(message)


class VamsAuthenticationError(VamsCliError):
    """Raised when authentication fails or token is expired."""
    pass


class VamsAccessDeniedError(VamsCliError):
    """Raised when VAMS did not accept the credential a call was made with (HTTP 401)."""
    pass


class VamsNotInstalledError(VamsCliError):
    """Raised when the vamscli executable is not found."""
    pass


class VamsCliVersionError(VamsCliError):
    """Raised when the installed vamscli is older than the connector needs."""
    pass


class VamsProfileNotSetupError(VamsCliError):
    """Raised when the VAMS CLI profile is not configured."""
    pass


class VamsTransferError(VamsCliError):
    """Raised when a file-transfer command reports failed files.

    A transfer command writes its full report to stdout and THEN exits non-zero when
    ``overall_success`` is false, so a partial transfer stays distinguishable from a total one.
    ``payload`` carries that report — ``total_files``, ``successful_files``, ``failed_files``, and
    the per-file ``failed_downloads`` / ``sequence_results[].failed_files`` lists.
    """

    def __init__(self, message: str, payload: Optional[Dict[str, Any]] = None,
                 exit_code: int = 1):
        self.payload: Dict[str, Any] = payload or {}
        super().__init__(message, error_type="Transfer Failure", exit_code=exit_code)


# The CLI exits with the same status for a refused credential as for any other failure, so a refusal
# is recognised from the error it prints: the exception class a command names as the error type, the
# heading the CLI's global handler puts on the message, or the CLI's own wording, which a command that
# wraps the exception in a message of its own keeps. The API answers a key or token it does not accept
# with 401, which the CLI raises as one of these. A 403 (PermissionDeniedError, "Access
# forbidden.") is a denial of the call itself, on an entity, a role or the network path, which signing
# in again does not change, so it is an ordinary error.
_ACCESS_DENIED_ERROR_TYPES = frozenset(("AuthenticationError", "OverrideTokenError", "TokenExpiredError"))
_ACCESS_DENIED_HEADINGS = ("Authentication Error:", "Override Token Error:", "Token Expired:")
_ACCESS_DENIED_WORDING = ("Authentication failed", "Override token authentication failed")


def _cli_error(message: str, error_type: str, exit_code: int = 1) -> VamsCliError:
    """The exception for an error document the CLI printed."""
    text = str(message)
    message = _scrub_output(text, _MAX_ERROR_OUTPUT_CHARS)
    refused = (error_type in _ACCESS_DENIED_ERROR_TYPES
               or text.startswith(_ACCESS_DENIED_HEADINGS)
               or any(wording in text for wording in _ACCESS_DENIED_WORDING))
    error_class = VamsAccessDeniedError if refused else VamsCliError
    return error_class(message, error_type=error_type, exit_code=exit_code)


@dataclass
class AuthStatus:
    """Parsed authentication status from vamscli auth status."""
    authenticated: bool = False
    authentication_type: str = ""
    user_id: str = ""
    is_expired: bool = True
    expires_at: str = ""
    web_deployed_url: str = ""
    success: bool = False
    refresh_supported: bool = False


@dataclass
class Database:
    """Parsed database entry from vamscli database list."""
    database_id: str = ""
    description: str = ""
    date_created: str = ""
    asset_count: int = 0


@dataclass
class Asset:
    """Parsed asset entry from vamscli assets list."""
    asset_id: str = ""
    asset_name: str = ""
    database_id: str = ""
    description: str = ""
    is_distributable: bool = False
    status: str = ""
    tags: List[str] = field(default_factory=list)
    current_version: Optional[Dict[str, Any]] = None


@dataclass
class AssetFile:
    """Parsed file entry from vamscli file list.

    Several fields cannot be populated by the commands this connector runs, and stay at their
    defaults. They remain on the dataclass so a caller that enriches a listing entry from
    ``get_file_info`` has somewhere to put them:

    - ``content_type`` is file-info-only: a listing does not return it.
    - ``primary_type`` and ``preview_file`` are file-info-only *for this connector*, because
      ``list_files`` lists with ``--basic``. Basic mode skips the per-object ``head_object`` calls
      that supply them, so the listing returns ``primaryType: null`` and ``previewFile: ""``.
    - ``version_id`` is returned by NEITHER command: it is a full-mode listing field, and the
      file-info response carries version ids only inside its ``versions[]`` history, not at the top
      level. It is always empty here.
    """
    file_name: str = ""
    relative_path: str = ""
    key: str = ""
    size: int = 0
    is_folder: bool = False
    is_archived: bool = False
    primary_type: str = ""
    content_type: str = ""
    # Creation date of the file's current version, from the listing's
    # dateCreatedCurrentVersion field.
    date_created_current_version: str = ""
    version_id: str = ""
    etag: str = ""
    preview_file: str = ""


@dataclass
class DownloadResult:
    """Parsed download response from vamscli assets download."""
    overall_success: bool = False
    total_files: int = 0
    successful_files: int = 0
    failed_files: int = 0
    total_size: int = 0
    total_size_formatted: str = ""
    successful_downloads: List[Dict[str, Any]] = field(default_factory=list)
    failed_downloads: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class Workflow:
    """Parsed workflow entry from vamscli workflow list."""
    workflow_id: str = ""
    workflow_name: str = ""
    database_id: str = ""
    category: str = ""
    description: str = ""
    workflow_arn: str = ""
    enabled: bool = True
    archived: bool = False
    # The workflow's stored systemConfig, which carries the input gates (inputFileArity, assetScope)
    # the service validates an execute request against.
    system_config: Dict[str, Any] = field(default_factory=dict)
    specified_pipelines: List[Dict[str, Any]] = field(default_factory=list)
    trigger_count: int = 0
    triggers_enabled_count: int = 0

    @property
    def is_runnable(self) -> bool:
        """A disabled or archived workflow is rejected at execute time."""
        return self.enabled and not self.archived

    @property
    def input_file_arity(self) -> str:
        """The declared inputFileArity — 'none', 'one' or 'multi'; 'one' when absent."""
        return self.system_config.get("inputFileArity") or "one"

    @property
    def allows_whole_asset(self) -> bool:
        """Whether a whole-asset ('/') selection passes this workflow's assetScope gate.

        Deny by default. The workflow-level gate reads ``wholeAssetAllowed`` with a default of False,
        so a scope declaring neither spelling rejects a '/' selection; the declared-keys-only reading
        applies to a PIPELINE's scope, which may be a partial declaration layered under the workflow
        gate. The pipeline registration schemas spell the key ``wholeAsset`` while the canonical
        record vocabulary uses ``wholeAssetAllowed``; both are accepted and evaluate identically. An
        arity of 'none' takes no input file at all, so no selection is offered for it.
        """
        if self.input_file_arity == "none":
            return False
        scope = self.system_config.get("assetScope") or {}
        for key in ("wholeAssetAllowed", "wholeAsset"):
            if key in scope:
                return bool(scope[key])
        return False

    @property
    def input_file_filters(self) -> Dict[str, List[str]]:
        """The declared inputFileFilters ``{allow, exclude}``; an empty map when absent."""
        return self.system_config.get("inputFileFilters") or {}

    def allows_file(self, relative_key: str) -> bool:
        """Whether one concrete input file passes this workflow's inputFileFilters.

        A file the filters reject is a hard execute error, so no run control is offered for it. Only
        a concrete file key is meaningful here — a container selection ('/' or a folder) is gated by
        :attr:`allows_whole_asset` instead. The aggregate
        ``aggregateWorkflowPipelineInputFileFilters`` field must not be used for this: it describes
        the union across pipelines, not what a concrete selection may be; a pipeline's own filters
        are :meth:`Pipeline.allows_file`.
        """
        return _passes_input_file_filters(relative_key, self.input_file_filters)


@dataclass
class PipelineTemplate:
    """Parsed template entry from vamscli pipeline template list."""
    template_id: str = ""
    template_name: str = ""
    is_default: bool = False
    # Replaces, per key, the pipeline systemConfig a run using this template is validated against.
    overrides: Dict[str, Any] = field(default_factory=dict)


@dataclass
class Pipeline:
    """Parsed pipeline record from vamscli pipeline get."""
    pipeline_id: str = ""
    database_id: str = ""
    pipeline_name: str = ""
    system_config: Dict[str, Any] = field(default_factory=dict)

    @property
    def requires_template(self) -> bool:
        """A run is refused unless it names a template, or one is named for it (the workflow
        reference's defaultTemplateId, or the pipeline's isDefault template)."""
        return bool(self.system_config.get("requireTemplate"))

    def _effective(self, key: str, template: Optional[PipelineTemplate]) -> Any:
        overrides = template.overrides if template else {}
        if overrides.get(key) is not None:
            return overrides[key]
        return self.system_config.get(key)

    def allows_file(self, relative_key: str,
                    template: Optional[PipelineTemplate] = None) -> bool:
        """Whether one concrete input file passes this pipeline's inputFileFilters, as a run using
        ``template`` has them (the template's override replaces the pipeline's own).

        The service gives a pipeline only the inputs its filters admit, and refuses a run that
        leaves the workflow's FIRST pipeline, when it takes files, with none; a later pipeline also
        receives the files the earlier ones wrote and is checked when the run reaches it. A pipeline
        of arity 'none' receives no files, so it refuses none.
        """
        if (self._effective("inputFileArity", template) or "one") == "none":
            return True
        return _passes_input_file_filters(relative_key,
                                          self._effective("inputFileFilters", template))


@dataclass
class WorkflowExecution:
    """Parsed workflow execution entry from vamscli workflow list-executions."""
    execution_id: str = ""
    workflow_id: str = ""
    workflow_database_id: str = ""
    execution_status: str = ""
    trigger_type: str = ""
    execution_group_id: str = ""
    start_date: str = ""
    stop_date: str = ""
    input_file_key: str = ""
    # Additive (#858): the output kinds the run produced, a subset of ["File","Metadata","Result"].
    # Empty for a legacy run whose config row predates the attribute; no behavior change.
    output_types: List[str] = field(default_factory=list)


class VamsCliService:
    """
    Service wrapper around the VAMS CLI tool (vamscli).

    Executes CLI commands via subprocess, parses JSON output, and provides
    typed Python methods for all VAMS operations.
    """

    def __init__(self, profile: str = "default", vamscli_path: Optional[str] = None):
        """
        Initialize the VAMS CLI service.

        Args:
            profile: VAMS CLI profile name (default: "default"). Named explicitly on every
                     command, so a `vamscli profile switch` elsewhere cannot redirect the
                     connector at another deployment.
            vamscli_path: Optional explicit path to the vamscli executable.
                          If not provided, expects 'vamscli' to be on PATH.
        """
        self._profile = profile
        self._vamscli = vamscli_path or "vamscli"
        self._cached_username: Optional[str] = None
        self._cached_credential: Optional[str] = None
        self._cached_is_token_auth: bool = False
        self._cached_auth_type: Optional[str] = None
        self._web_deployed_url: Optional[str] = None

        self._cli_version: Optional[tuple] = None
        self._cli_version_read = False

        self._verify_cli_installed()

    def get_cli_version(self) -> Optional[tuple]:
        """The installed vamscli version as (major, minor, patch), read once with ``vamscli --version``.

        None when the output carries no version (the check then never blocks). The probe sets no ``--profile``:
        ``--version`` needs no configured profile.
        """
        if self._cli_version_read:
            return self._cli_version
        try:
            # nosemgrep: dangerous-subprocess-use-audit
            result = subprocess.run(  # nosemgrep: dangerous-subprocess-use-audit
                [self._vamscli, "--version"], capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=30, env=_ca_environment(os.environ.copy()),
            )
        except FileNotFoundError:
            raise VamsNotInstalledError(
                f"VAMS CLI not found: '{self._vamscli}'. "
                "Install it from the VAMS repository with: pip install -e <path-to-VAMS>/tools/VamsCLI "
                "(VamsCLI is not published on PyPI)"
            )
        except (subprocess.SubprocessError, OSError) as error:
            logger.warning("Could not read the VAMS CLI version: %s", type(error).__name__)
            return None
        self._cli_version = parse_version(result.stdout) if result.returncode == 0 else None
        self._cli_version_read = True
        return self._cli_version

    def check_cli_version(self, minimum: tuple = MIN_CLI_VERSION) -> None:
        """Raise VamsCliVersionError, with a message that names both versions, when the installed vamscli is
        older than ``minimum``. An unreadable version passes."""
        problem = version_problem(self.get_cli_version(), minimum, "The VAMS Connector")
        if problem:
            raise VamsCliVersionError(problem, error_type="CliVersion")

    def _verify_cli_installed(self) -> None:
        """Verify that the vamscli executable is available."""
        if shutil.which(self._vamscli) is None and not os.path.isfile(self._vamscli):
            raise VamsNotInstalledError(
                f"VAMS CLI not found at '{self._vamscli}'. "
                "Install it from the VAMS repository with: pip install -e <path-to-VAMS>/tools/VamsCLI "
                "(VamsCLI is not published on PyPI)"
            )

    def _execute_command(self, args: List[str], stdin_payload: Optional[str] = None) -> str:
        """
        Execute a vamscli command and return its stdout.

        Args:
            args: List of command arguments (e.g., ["auth", "status", "--json-output"]).
                  No shell escaping needed — arguments are passed directly to the process.
            stdin_payload: Text written to the command's stdin, UTF-8 encoded. Credentials travel
                           this way rather than as arguments, which are readable from the OS
                           process table by any other local account.

        Returns:
            The stdout output of the command.

        Raises:
            VamsCliError: If the command exits with a non-zero code.
            VamsAccessDeniedError: If VAMS refused the profile's credential.
            VamsTransferError: If a transfer command exited non-zero but still reported which
                               files failed.
        """
        # --profile is a group-level option, so it has to precede the subcommand; it names the
        # configured profile on every invocation, because an omitted flag resolves to whatever
        # profile `vamscli profile switch` last recorded.
        cmd = [self._vamscli, "--profile", self._profile] + args

        logger.debug("Executing: %s", cmd)

        # The parent process (Isaac Sim) sets its own SSL_CERT_FILE, which S3 downloads fail against.
        env = _ca_environment(os.environ.copy())

        try:
            # nosemgrep: dangerous-subprocess-use-audit
            result = subprocess.run(  # nosemgrep: dangerous-subprocess-use-audit
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=600,
                env=env,
                input=stdin_payload,
            )
        except subprocess.TimeoutExpired:
            raise VamsCliError("Command timed out after 600 seconds")
        except FileNotFoundError:
            raise VamsNotInstalledError(
                f"VAMS CLI not found: '{self._vamscli}'. "
                "Install it from the VAMS repository with: pip install -e <path-to-VAMS>/tools/VamsCLI "
                "(VamsCLI is not published on PyPI)"
            )

        logger.debug("Exit code: %d", result.returncode)
        logger.debug("stdout: %s", _debug_output(result.stdout))
        logger.debug("stderr: %s", _debug_output(result.stderr))

        if result.returncode != 0:
            error_msg, error_type = self._try_parse_error(result.stdout)
            if error_msg:
                raise _cli_error(error_msg, error_type, exit_code=result.returncode)
            # A transfer command emits its report on stdout and THEN exits non-zero when
            # overall_success is false. Falling straight through to stderr would discard that
            # report and turn a 900-of-1000-file download into an undiagnosable total failure;
            # under --json-output stderr is empty, so the message would carry nothing at all.
            payload = self._try_parse_transfer_report(result.stdout)
            if payload is not None:
                raise VamsTransferError(
                    _describe_transfer_failure(payload),
                    payload=payload,
                    exit_code=result.returncode,
                )
            raise VamsCliError(
                f"Command failed (exit {result.returncode}): "
                f"{_scrub_output(result.stderr.strip(), _MAX_ERROR_OUTPUT_CHARS)}",
                exit_code=result.returncode,
            )

        # Check successful output for embedded error fields
        error_msg, error_type = self._try_parse_error(result.stdout)
        if error_msg:
            raise _cli_error(error_msg, error_type)

        return result.stdout

    def _try_parse_error(self, output: str) -> tuple:
        """
        Try to parse a JSON error response from CLI output.

        Returns:
            Tuple of (error_message, error_type) or (None, None) if no error found.
        """
        if not output or not output.strip():
            return None, None

        try:
            data = json.loads(output)
            if isinstance(data, dict) and "error" in data and data["error"]:
                return data["error"], data.get("error_type", "Error")
        except (json.JSONDecodeError, KeyError):
            pass

        return None, None

    @staticmethod
    def _try_parse_transfer_report(output: str) -> Optional[Dict[str, Any]]:
        """The transfer report on the stdout of a command that exited non-zero, else None.

        Keyed on ``overall_success`` being present and exactly False. Testing for presence keeps
        every other response shape — an error document, a listing, a single-entity get — out of this
        path, and testing for False rather than falsiness keeps a successful transfer out of it.
        """
        if not output or not output.strip():
            return None
        try:
            data = json.loads(output)
        except json.JSONDecodeError:
            return None
        if isinstance(data, dict) and data.get("overall_success") is False:
            return data
        return None

    def _parse_json(self, output: str) -> Any:
        """Parse JSON output from a CLI command."""
        try:
            return json.loads(output.strip())
        except json.JSONDecodeError as e:
            raise VamsCliError(f"Failed to parse CLI JSON output: {e}\nOutput: {output[:200]}")

    # -------------------------------------------------------------------------
    # Authentication
    # -------------------------------------------------------------------------

    def get_auth_type(self) -> str:
        """
        Get the authentication type from the active profile.

        Returns:
            "Cognito" or "External".

        Raises:
            VamsProfileNotSetupError: If the profile is not configured.
        """
        if self._cached_auth_type:
            return self._cached_auth_type

        try:
            output = self._execute_command(
                ["profile", "info", self._profile, "--json-output"]
            )
            data = self._parse_json(output)
            profile_info = data.get("profile_info", {})
            self._cached_auth_type = profile_info.get("auth_type", "Cognito")

            web_url = profile_info.get("web_deployed_url")
            if web_url:
                self._web_deployed_url = web_url

            return self._cached_auth_type

        except VamsCliError:
            raise VamsProfileNotSetupError(
                "VAMS CLI profile may not be configured. "
                f"Run 'vamscli --profile {self._profile} setup <api-gateway-url>' to configure the '{self._profile}' profile."
            )

    def login(self, username: str, credential: str) -> str:
        """
        Authenticate with VAMS using Cognito (username/password).

        Args:
            username: VAMS username (email).
            credential: Password for Cognito authentication.

        Returns:
            The authenticated user ID.
        """
        # --password-stdin keeps the password out of the argument vector, which the OS process
        # table exposes to every other local account for the lifetime of the login.
        output = self._execute_command(
            ["auth", "login", "--json-output", "-u", username, "--password-stdin"],
            stdin_payload=credential,
        )

        data = self._parse_json(output)

        if data.get("success") or data.get("authenticated") or "successful" in output.lower():
            self._cached_username = username
            self._cached_credential = credential
            self._cached_is_token_auth = False

            web_url = data.get("web_deployed_url")
            if web_url:
                self._web_deployed_url = web_url

            if not self._web_deployed_url:
                try:
                    self.check_authentication()
                except VamsCliError:
                    pass

            return data.get("user_id", username)

        raise VamsAuthenticationError("Authentication failed")

    def login_with_token(self, user_id: str, token: str, expires_at: Optional[str] = None) -> str:
        """
        Authenticate with a token override via ``auth login --token-override-stdin``.

        Use this for external IDP JWT tokens or VAMS API keys (prefixed ``vams_``).
        The token is validated against the VAMS API during login.

        Args:
            user_id: User ID associated with the token.
            token: IDP JWT token or VAMS API key (starts with ``vams_``).
            expires_at: Optional expiration (Unix timestamp, ISO 8601, or +seconds).

        Returns:
            The authenticated user ID.
        """
        # The token goes to stdin for the same reason the password does: an argument is readable
        # from the OS process table.
        cmd = ["auth", "login", "--user-id", user_id,
               "--token-override-stdin", "--json-output"]
        if expires_at:
            cmd += ["--expires-at", expires_at]

        output = self._execute_command(cmd, stdin_payload=token)
        data = self._parse_json(output)

        self._cached_username = user_id
        self._cached_credential = token
        self._cached_is_token_auth = True

        web_url = data.get("web_deployed_url")
        if web_url:
            self._web_deployed_url = web_url

        return data.get("user_id", user_id)

    def check_authentication(self) -> AuthStatus:
        """
        Check current authentication status. A Cognito sign-in whose access token has expired is
        renewed once with the CLI's refresh token, so a session the extension took over keeps
        working past the token's lifetime; when the renewal fails the expired status is returned.

        Returns:
            AuthStatus dataclass with current auth state.
        """
        status = self._read_auth_status()
        if status.authenticated and status.is_expired and status.refresh_supported:
            try:
                self._execute_command(["auth", "refresh", "--json-output"])
            except VamsCliError:
                return status
            return self._read_auth_status()
        return status

    def _read_auth_status(self) -> AuthStatus:
        try:
            output = self._execute_command(["auth", "status", "--json-output"])
            data = self._parse_json(output)

            # If the token has no expiration (e.g. override tokens without
            # --expires-at), is_expired will be absent from the response.
            # Treat that as not expired when the session is authenticated.
            is_authenticated = data.get("authenticated", False)
            is_expired = data.get("is_expired", not is_authenticated)

            status = AuthStatus(
                authenticated=is_authenticated,
                authentication_type=data.get("authentication_type", ""),
                user_id=data.get("user_id", ""),
                is_expired=is_expired,
                expires_at=data.get("expires_at", ""),
                web_deployed_url=data.get("web_deployed_url", ""),
                success=data.get("success", False),
                refresh_supported=data.get("refresh_supported", False) is True,
            )

            if status.web_deployed_url:
                self._web_deployed_url = status.web_deployed_url

            return status

        except VamsCliError:
            return AuthStatus()

    def is_authenticated(self) -> bool:
        """Check if currently authenticated and token is not expired."""
        status = self.check_authentication()
        return status.authenticated and not status.is_expired

    def ensure_authenticated(self) -> None:
        """
        Ensure the session is authenticated, attempting auto-reauthentication
        with cached credentials if the token has expired.

        Raises:
            VamsAuthenticationError: If not authenticated and cannot auto-reauth.
        """
        if self.is_authenticated():
            return

        if self._cached_username and self._cached_credential:
            try:
                if self._cached_is_token_auth:
                    self.login_with_token(self._cached_username, self._cached_credential)
                else:
                    self.login(self._cached_username, self._cached_credential)
                return
            except VamsCliError:
                raise VamsAuthenticationError(
                    "Authentication token expired and auto-reauthentication failed. "
                    "Please login again."
                )

        raise VamsAuthenticationError("Not authenticated. Please login first.")

    def logout(self) -> None:
        """Log out and clear cached credentials."""
        try:
            self._execute_command(["auth", "logout"])
        except VamsCliError:
            pass
        self._cached_username = None
        self._cached_credential = None
        self._cached_is_token_auth = False

    @property
    def web_deployed_url(self) -> Optional[str]:
        """The VAMS web UI URL, if available."""
        return self._web_deployed_url

    # -------------------------------------------------------------------------
    # Database Operations
    # -------------------------------------------------------------------------

    def list_databases(self) -> List[Database]:
        """
        List all accessible databases.

        Returns:
            List of Database objects.
        """
        self.ensure_authenticated()

        output = self._execute_command(
            ["database", "list", "--auto-paginate", "--json-output"]
        )
        data = self._parse_json(output)

        items = data.get("Items", [])
        return [
            Database(
                database_id=item.get("databaseId", ""),
                description=item.get("description", ""),
                date_created=item.get("dateCreated", ""),
                asset_count=item.get("assetCount", 0),
            )
            for item in items
        ]

    def get_database(self, database_id: str) -> Dict[str, Any]:
        """
        Get details for a specific database.

        Args:
            database_id: The database ID.

        Returns:
            Raw JSON dict with database details.
        """
        self.ensure_authenticated()

        output = self._execute_command(
            ["database", "get", "-d", database_id, "--json-output"]
        )
        return self._parse_json(output)

    # -------------------------------------------------------------------------
    # Asset Operations
    # -------------------------------------------------------------------------

    def list_assets(self, database_id: str) -> List[Asset]:
        """
        List all assets in a database.

        Args:
            database_id: The database ID.

        Returns:
            List of Asset objects.
        """
        self.ensure_authenticated()

        output = self._execute_command(
            ["assets", "list", "--database-id", database_id, "--auto-paginate", "--json-output"]
        )
        data = self._parse_json(output)

        items = data.get("Items", [])
        return [
            Asset(
                asset_id=item.get("assetId", ""),
                asset_name=item.get("assetName", ""),
                database_id=item.get("databaseId", ""),
                description=item.get("description", ""),
                is_distributable=item.get("isDistributable", False),
                status=item.get("status", ""),
                tags=item.get("tags", []),
                current_version=item.get("currentVersion"),
            )
            for item in items
        ]

    def get_asset(self, database_id: str, asset_id: str) -> Dict[str, Any]:
        """
        Get details for a specific asset.

        Args:
            database_id: The database ID.
            asset_id: The asset ID.

        Returns:
            Raw JSON dict with asset details.
        """
        self.ensure_authenticated()

        # assets get: asset_id is a positional argument, -d is the database option
        output = self._execute_command(
            ["assets", "get", asset_id, "-d", database_id, "--json-output"]
        )
        return self._parse_json(output)

    def create_asset(self, database_id: str, asset_name: str,
                     description: str = "", is_distributable: bool = True) -> Dict[str, Any]:
        """
        Create a new asset in a database.

        Args:
            database_id: The database ID.
            asset_name: Name for the new asset.
            description: Optional asset description.
            is_distributable: Whether the asset is distributable.

        Returns:
            Raw JSON dict with created asset details (includes assetId).
        """
        self.ensure_authenticated()

        json_input = json.dumps({
            "assetName": asset_name,
            "description": description,
            "isDistributable": is_distributable,
        })

        output = self._execute_command(
            ["assets", "create", "-d", database_id, "--json-input", json_input, "--json-output"]
        )
        return self._parse_json(output)

    # -------------------------------------------------------------------------
    # File Operations
    # -------------------------------------------------------------------------

    def list_files(self, database_id: str, asset_id: str) -> List[AssetFile]:
        """
        List all files in an asset.

        Args:
            database_id: The database ID.
            asset_id: The asset ID.

        Returns:
            List of AssetFile objects.
        """
        self.ensure_authenticated()

        output = self._execute_command(
            ["file", "list", "-d", database_id, "-a", asset_id,
             "--basic", "--auto-paginate", "--json-output"]
        )
        data = self._parse_json(output)

        items = data.get("items", data.get("Items", []))
        return [
            AssetFile(
                file_name=item.get("fileName", ""),
                relative_path=item.get("relativePath", ""),
                key=item.get("key", ""),
                size=item.get("size") or 0,
                is_folder=item.get("isFolder", False),
                is_archived=item.get("isArchived", False),
                primary_type=item.get("primaryType") or "",
                # The listing carries the current version's creation date; contentType and
                # lastModified are file-info-only fields and are not present here.
                date_created_current_version=item.get("dateCreatedCurrentVersion", ""),
                version_id=item.get("versionId") or "",
                etag=item.get("etag") or "",
                preview_file=item.get("previewFile") or "",
            )
            for item in items
        ]

    def get_file_info(self, database_id: str, asset_id: str,
                      file_path: str) -> Dict[str, Any]:
        """
        Get detailed info for a specific file.

        Args:
            database_id: The database ID.
            asset_id: The asset ID.
            file_path: Relative file path within the asset.

        Returns:
            Raw JSON dict with file details.
        """
        self.ensure_authenticated()

        output = self._execute_command(
            ["file", "info", "-d", database_id, "-a", asset_id,
             "-p", file_path, "--json-output"]
        )
        return self._parse_json(output)

    def download_file(self, local_path: str, database_id: str,
                      asset_id: str, file_key: str) -> bool:
        """
        Download a single file from an asset.

        Args:
            local_path: Local directory or file path to save to.
            database_id: The database ID.
            asset_id: The asset ID.
            file_key: The file key (relative path) within the asset.

        Returns:
            True if the download succeeded.

        Raises:
            VamsCliError: If the CLI refused or could not start the download: the file does not
                          exist, the asset is not distributable, no file could be presigned, or the
                          request timed out or failed. ``error_type`` is the CLI's, for example
                          ``DownloadError``. Most failed single-file downloads end here.
            VamsTransferError: (a ``VamsCliError`` subclass) If the transfer ran and its report
                               names the file as failed. A single-file transfer has no partial
                               outcome to report, so the failure is raised with the reported reason
                               rather than returned as False.
        """
        self.ensure_authenticated()

        os.makedirs(local_path, exist_ok=True)

        # local_path is the first positional argument to assets download
        output = self._execute_command(
            ["assets", "download", local_path,
             "-d", database_id, "-a", asset_id,
             "--file-key", file_key, "--json-output"]
        )
        data = self._parse_json(output)
        return data.get("overall_success", data.get("success", True))

    def download_asset(self, local_path: str, database_id: str,
                       asset_id: str) -> DownloadResult:
        """
        Download all files from an asset recursively.

        Args:
            local_path: Local directory to save files to.
            database_id: The database ID.
            asset_id: The asset ID.

        Returns:
            DownloadResult with details about the download. A partial download is reported here
            rather than raised: ``assets download`` exits non-zero once any file fails, but its
            report survives on stdout, and ``overall_success`` plus ``failed_downloads`` is a more
            useful answer to "which files did I get" than an exception.
        """
        self.ensure_authenticated()
        os.makedirs(local_path, exist_ok=True)

        # local_path is the first positional argument to assets download
        try:
            output = self._execute_command(
                ["assets", "download", local_path,
                 "-d", database_id, "-a", asset_id,
                 "--file-key", "/", "--recursive", "--json-output"]
            )
            data = self._parse_json(output)
        except VamsTransferError as e:
            logger.warning("Recursive download of %s reported failures: %s", asset_id, e)
            data = e.payload

        return DownloadResult(
            overall_success=data.get("overall_success", False),
            total_files=data.get("total_files", 0),
            successful_files=data.get("successful_files", 0),
            failed_files=data.get("failed_files", 0),
            total_size=data.get("total_size", 0),
            total_size_formatted=data.get("total_size_formatted", ""),
            successful_downloads=data.get("successful_downloads", []),
            failed_downloads=data.get("failed_downloads", []),
        )

    def upload_file(self, file_path: str, database_id: str,
                    asset_id: str) -> Dict[str, Any]:
        """
        Upload a file to an asset.

        Args:
            file_path: Local path to the file to upload.
            database_id: The database ID.
            asset_id: The asset ID.

        Returns:
            Raw JSON dict with upload result.

        Raises:
            VamsCliError: If the file doesn't exist.
            VamsTransferError: If the upload reported failed files. Raised rather than returned so a
                               caller that ignores the payload — ``create_and_upload`` and
                               ``export_and_upload_scene`` both do — cannot report an incomplete
                               upload as a success.
        """
        if not os.path.isfile(file_path):
            raise VamsCliError(f"File not found: {file_path}")

        self.ensure_authenticated()

        output = self._execute_command(
            ["file", "upload", file_path,
             "-d", database_id, "-a", asset_id,
             "--json-output", "--hide-progress"]
        )
        return self._parse_json(output)

    def upload_directory(self, directory_path: str, database_id: str,
                         asset_id: str, recursive: bool = True) -> Dict[str, Any]:
        """
        Upload all files in a directory to an asset.

        Args:
            directory_path: Local directory path.
            database_id: The database ID.
            asset_id: The asset ID.
            recursive: Whether to include subdirectories.

        Returns:
            Raw JSON dict with upload result.

        Raises:
            VamsCliError: If the directory doesn't exist.
            VamsTransferError: If any file in the directory failed to upload. The message names the
                               failed keys from the report the CLI wrote before exiting non-zero.
        """
        if not os.path.isdir(directory_path):
            raise VamsCliError(f"Directory not found: {directory_path}")

        self.ensure_authenticated()

        cmd = ["file", "upload", "--directory", directory_path,
               "-d", database_id, "-a", asset_id,
               "--json-output", "--hide-progress"]
        if recursive:
            cmd.append("--recursive")

        output = self._execute_command(cmd)
        return self._parse_json(output)

    # -------------------------------------------------------------------------
    # Workflow Operations
    # -------------------------------------------------------------------------

    def list_workflows(self, database_id: Optional[str] = None,
                       include_unrunnable: bool = False) -> List[Workflow]:
        """
        List available workflows, optionally filtered by database.

        Args:
            database_id: Optional database ID to filter workflows.
                         If None, lists all workflows across all databases.
            include_unrunnable: Keep disabled workflows in the result. The listing already omits
                                archived workflows unless ``--include-archived`` is passed, which
                                this wrapper never does; a disabled workflow is still returned by
                                the API and is dropped here because executing one is rejected.

        Returns:
            List of Workflow objects.
        """
        self.ensure_authenticated()

        cmd = ["workflow", "list", "--auto-paginate", "--json-output"]
        if database_id:
            cmd += ["-d", database_id]

        output = self._execute_command(cmd)
        data = self._parse_json(output)

        items = data.get("Items", [])
        workflows = [
            Workflow(
                workflow_id=item.get("workflowId", ""),
                workflow_name=item.get("workflowName", ""),
                database_id=item.get("databaseId", ""),
                category=item.get("category", ""),
                description=item.get("description", ""),
                workflow_arn=item.get("workflow_arn", ""),
                enabled=item.get("enabled", True),
                archived=item.get("archived", False),
                system_config=item.get("systemConfig") or {},
                specified_pipelines=item.get("specifiedPipelines", []) or [],
                trigger_count=item.get("triggerCount") or 0,
                triggers_enabled_count=item.get("triggersEnabledCount") or 0,
            )
            for item in items
        ]
        if include_unrunnable:
            return workflows
        return [wf for wf in workflows if wf.is_runnable]

    def list_workflow_executions(
        self,
        database_id: str,
        asset_id: str,
        workflow_id: Optional[str] = None,
        workflow_database_id: Optional[str] = None,
    ) -> List[WorkflowExecution]:
        """
        List workflow executions for an asset.

        Args:
            database_id: The database ID containing the asset.
            asset_id: The asset ID to list executions for.
            workflow_id: Optional workflow ID to filter by.
            workflow_database_id: Optional workflow's database ID to filter by.

        Returns:
            List of WorkflowExecution objects.
        """
        self.ensure_authenticated()

        cmd = ["workflow", "list-executions",
               "-d", database_id, "-a", asset_id,
               "--auto-paginate", "--json-output"]
        if workflow_id:
            cmd += ["-w", workflow_id]
        if workflow_database_id:
            cmd += ["--workflow-database-id", workflow_database_id]

        output = self._execute_command(cmd)
        data = self._parse_json(output)

        items = data.get("Items", [])
        return [
            WorkflowExecution(
                execution_id=item.get("workflowExecutionId", ""),
                workflow_id=item.get("workflowId", ""),
                workflow_database_id=item.get("workflowDatabaseId", ""),
                execution_status=item.get("executionStatus", ""),
                trigger_type=item.get("triggerType", ""),
                execution_group_id=item.get("executionGroupId", ""),
                start_date=item.get("executionStartDate", item.get("startDate", "")),
                stop_date=item.get("executionStopDate", item.get("stopDate", "")),
                input_file_key=item.get("inputAssetFileKey", ""),
                output_types=item.get("outputTypes", []),
            )
            for item in items
        ]

    def execute_workflow(
        self,
        database_id: str,
        asset_id: str,
        workflow_id: str,
        workflow_database_id: str,
        file_key: Optional[str] = None,
        pipeline_parameters: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """
        Execute a workflow on one input file, or on an entire asset.

        Inputs are addressed as 'databaseId:assetId:relativeFileKey' references rather
        than an asset plus a file key; a relativeFileKey of "/" selects the whole asset.
        This wrapper covers the single-asset case Isaac Sim drives; a workflow can take
        input files spanning several assets.

        Args:
            database_id: The database ID containing the asset.
            asset_id: The asset ID to run the workflow on.
            workflow_id: The workflow ID to execute.
            workflow_database_id: The database ID that owns the workflow.
            file_key: Optional relative file key within the asset. Defaults to "/"
                      (the whole asset) when not specified.
            pipeline_parameters: Optional pipelineExecutionParameters, keyed by pipelineId, such as
                                 ``{"my-pipeline": {"templateId": "my-template"}}``.

        Returns:
            Raw JSON dict with execution result (includes executionId).
        """
        self.ensure_authenticated()

        relative_file_key = file_key or "/"
        if not relative_file_key.startswith("/"):
            relative_file_key = f"/{relative_file_key}"

        cmd = ["workflow", "execute",
               "--workflow-database-id", workflow_database_id,
               "-w", workflow_id,
               "--input-file", f"{database_id}:{asset_id}:{relative_file_key}"]
        if pipeline_parameters:
            cmd += ["--pipeline-parameters", json.dumps(pipeline_parameters)]
        cmd.append("--json-output")

        output = self._execute_command(cmd)
        return self._parse_json(output)

    # -------------------------------------------------------------------------
    # Pipeline Operations
    # -------------------------------------------------------------------------

    def get_pipeline(self, database_id: str, pipeline_id: str) -> Pipeline:
        """
        Get a pipeline record.

        Args:
            database_id: The database ID that owns the pipeline.
            pipeline_id: The pipeline ID.

        Returns:
            A Pipeline. The record's inline template descriptors carry no ``isDefault`` or
            ``overrides``; :meth:`list_pipeline_templates` returns those.
        """
        self.ensure_authenticated()

        output = self._execute_command(
            ["pipeline", "get", "-d", database_id, "-p", pipeline_id, "--json-output"])
        data = self._parse_json(output)
        return Pipeline(
            pipeline_id=data.get("pipelineId", pipeline_id),
            database_id=data.get("databaseId", database_id),
            pipeline_name=data.get("pipelineName", ""),
            system_config=data.get("systemConfig") or {},
        )

    def list_pipeline_templates(self, database_id: str,
                                pipeline_id: str) -> List[PipelineTemplate]:
        """
        List a pipeline's templates.

        Args:
            database_id: The database ID that owns the pipeline.
            pipeline_id: The pipeline ID.

        Returns:
            List of PipelineTemplate objects, every page of them.
        """
        self.ensure_authenticated()

        output = self._execute_command(
            ["pipeline", "template", "list", "-d", database_id, "-p", pipeline_id,
             "--json-output"])
        data = self._parse_json(output)
        return [
            PipelineTemplate(
                template_id=item.get("templateId", ""),
                template_name=item.get("templateName", ""),
                is_default=bool(item.get("isDefault", False)),
                overrides=item.get("overrides") or {},
            )
            for item in data.get("Items", [])
        ]
