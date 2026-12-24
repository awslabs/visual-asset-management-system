"""Tests for the transport layer of the Isaac Sim connector's CLI wrapper.

The shared ``cli_service`` fixture in ``conftest.py`` replaces ``_execute_command`` itself, so every
assertion in ``test_vams_cli_service.py`` covers argument construction and JSON key mapping while
skipping the layer underneath: the exit-code handling, the error-document parsing, the timeout and
missing-executable branches, and ``_parse_json``'s failure. That layer is where a CLI behaviour change
lands, and none of it is observable through the shared fixture. These tests patch ``subprocess.run``
instead, so the real ``_execute_command`` runs.

The behaviour most worth pinning here is the transfer exit code. ``file upload``, ``assets download``
and ``sync file push``/``pull`` write their full report to stdout and THEN exit 1 whenever
``overall_success`` is false, so a 900-of-1000-file download is reported as a failure whose payload
still names the 100 files that failed. A transport that discards stdout on a non-zero exit turns that
into an undiagnosable total failure — and under ``--json-output`` stderr is empty, so the message
would carry nothing at all.
"""

import json
import logging
import os
import re
import subprocess

import pytest

from vams.connector.isaacsim import vams_cli_service as module
from vams.connector.isaacsim.vams_cli_service import (
    VamsCliError,
    VamsNotInstalledError,
    VamsProfileNotSetupError,
    VamsTransferError,
)

# VamsCLI is installed from the VAMS repository. It is not published on PyPI, so a bare
# ``pip install vamscli`` asks a package index for a package VAMS never put there.
INSTALL_FROM_REPOSITORY = "pip install -e <path-to-VAMS>/tools/VamsCLI"
FROM_INDEX = re.compile(r"pip install vamscli(?![\w./-])")


class _CompletedProcess:
    def __init__(self, returncode=0, stdout="{}", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class _Recorder:
    """A ``subprocess.run`` stand-in that returns queued results and can raise instead."""

    def __init__(self):
        self.argvs = []
        self.envs = []
        self.results = []
        self.raises = None

    def run(self, cmd, **kwargs):
        self.argvs.append(list(cmd))
        self.envs.append(kwargs.get("env"))
        if self.raises is not None:
            raise self.raises
        return self.results.pop(0) if self.results else _CompletedProcess()

    @property
    def calls(self):
        return len(self.argvs)


@pytest.fixture
def transport(monkeypatch):
    """A service with the real ``_execute_command`` over a stubbed ``subprocess.run``."""
    monkeypatch.setattr(module.VamsCliService, "_verify_cli_installed", lambda self: None)
    recorder = _Recorder()
    monkeypatch.setattr(module.subprocess, "run", recorder.run)
    service = module.VamsCliService()
    monkeypatch.setattr(service, "ensure_authenticated", lambda: None)
    recorder.service = service
    return recorder


def _download_report(overall_success=False, total=1000, successful=900, failed=100, named=3):
    return json.dumps({
        "overall_success": overall_success,
        "total_files": total,
        "successful_files": successful,
        "failed_files": failed,
        "total_size": 123,
        "total_size_formatted": "123 B",
        "successful_downloads": [],
        "failed_downloads": [
            {"relative_key": f"/models/f{i}.glb", "local_path": f"/tmp/f{i}.glb",
             "error": "403 Forbidden"}
            for i in range(named)
        ],
    })


class TestSuccessPathIsUnchanged:
    """Controls. Without these, every "raises" assertion below could be satisfied by a transport
    that fails on everything."""

    def test_a_zero_exit_returns_stdout(self, transport):
        transport.results = [_CompletedProcess(stdout='{"Items": []}')]
        assert transport.service.list_databases() == []
        assert transport.calls == 1

    def test_a_successful_transfer_is_not_treated_as_a_failure(self, transport, tmp_path):
        transport.results = [_CompletedProcess(stdout=_download_report(
            overall_success=True, failed=0, named=0))]
        result = transport.service.download_asset(str(tmp_path / "out"), "db", "a1")
        assert result.overall_success is True
        assert result.successful_files == 900


class TestTransferFailuresKeepTheirReport:
    """A non-zero exit that still carries a report must not be flattened into "exit 1: ""."""

    def test_a_partial_download_names_the_failed_files(self, transport):
        transport.results = [_CompletedProcess(returncode=1, stdout=_download_report(), stderr="")]
        with pytest.raises(VamsTransferError) as excinfo:
            transport.service._execute_command(["assets", "download", "x", "--json-output"])
        message = str(excinfo.value)
        assert "900 of 1000" in message
        assert "/models/f0.glb" in message
        assert excinfo.value.payload["failed_files"] == 100
        assert excinfo.value.exit_code == 1

    def test_download_asset_reports_a_partial_download_rather_than_raising(self, transport, tmp_path):
        """`DownloadResult` already expresses a partial outcome, and "which files did I get" is a
        more useful answer than an exception for a recursive download."""
        transport.results = [_CompletedProcess(returncode=1, stdout=_download_report())]
        result = transport.service.download_asset(str(tmp_path / "out"), "db", "a1")
        assert result.overall_success is False
        assert (result.total_files, result.successful_files, result.failed_files) == (1000, 900, 100)
        assert [f["relative_key"] for f in result.failed_downloads] == [
            "/models/f0.glb", "/models/f1.glb", "/models/f2.glb"]

    def test_a_partial_upload_raises_and_names_the_failed_keys(self, transport, tmp_path):
        """`create_and_upload` and `export_and_upload_scene` both discard the upload payload, so a
        swallowed partial upload would be reported to the user as a completed export."""
        source = tmp_path / "scene.usd"
        source.write_text("usd")
        transport.results = [_CompletedProcess(returncode=1, stdout=json.dumps({
            "overall_success": False,
            "total_files": 3,
            "successful_files": 2,
            "failed_files": 1,
            "sequence_results": [{"sequence_number": 1, "successful_files": 2,
                                  "failed_files": ["/textures/big.png"]}],
        }))]
        with pytest.raises(VamsTransferError) as excinfo:
            transport.service.upload_file(str(source), "db", "a1")
        assert "/textures/big.png" in str(excinfo.value)
        assert "2 of 3" in str(excinfo.value)

    def test_a_refused_upload_names_the_reason_vamscli_reported(self, transport, tmp_path):
        """vamscli says why each file was not stored; the connector's message carries it (#2609)."""
        source = tmp_path / "scene.usd"
        source.write_text("usd")
        reason = "Failed to initialize upload for sequence 1: Access forbidden. Not Authorized"
        transport.results = [_CompletedProcess(returncode=1, stdout=json.dumps({
            "overall_success": False, "total_files": 1, "successful_files": 0, "failed_files": 1,
            "sequence_results": [{"sequence_number": 1, "successful_files": 0,
                                  "failed_files": ["/scene.usd"], "error": reason,
                                  "failed_file_errors": [{"relative_key": "/scene.usd",
                                                          "error": reason}]}],
        }))]
        with pytest.raises(VamsTransferError) as excinfo:
            transport.service.upload_file(str(source), "db", "a1")
        assert str(excinfo.value) == f"Transfer failed: 1 of 1 file(s) failed (/scene.usd: {reason})"

    def test_an_upload_reason_falls_back_to_the_sequence_error(self, transport, tmp_path):
        """A report without ``failed_file_errors`` still carries the sequence's own error."""
        source = tmp_path / "scene.usd"
        source.write_text("usd")
        transport.results = [_CompletedProcess(returncode=1, stdout=json.dumps({
            "overall_success": False, "total_files": 2, "successful_files": 0, "failed_files": 2,
            "sequence_results": [{"sequence_number": 1, "successful_files": 0,
                                  "failed_files": ["/a.usd", "/b.usd"],
                                  "error": "Upload initialization failed"}],
        }))]
        with pytest.raises(VamsTransferError) as excinfo:
            transport.service.upload_file(str(source), "db", "a1")
        assert ("(/a.usd: Upload initialization failed, /b.usd: Upload initialization failed)"
                in str(excinfo.value))

    def test_a_long_reason_is_cut_to_one_bounded_line(self, transport):
        transport.results = [_CompletedProcess(returncode=1, stdout=json.dumps({
            "overall_success": False, "total_files": 1, "successful_files": 0, "failed_files": 1,
            "failed_downloads": [{"relative_key": "/a.glb", "error": "x\n" * 400}],
        }))]
        with pytest.raises(VamsTransferError) as excinfo:
            transport.service._execute_command(["assets", "download", "x", "--json-output"])
        message = str(excinfo.value)
        assert "\n" not in message
        assert message.endswith("...)")
        assert len(message) < 300

    def test_an_older_vamscli_s3_error_response_is_left_out_of_the_reason(self, transport):
        """vamscli before 2.7.1 reports the S3 error response, which quotes the session token of an
        ExpiredToken refusal; the connector keeps only the text before it."""
        token = "FAKE-SESSION-TOKEN-PREFIX-0123456789"
        error = ('Download failed with status 400: <?xml version="1.0" encoding="UTF-8"?>\n'
                 "<Error><Code>ExpiredToken</Code><Message>The provided token has expired.</Message>"
                 f"<Token-0>{token}</Token-0><RequestId>R1</RequestId></Error>")
        transport.results = [_CompletedProcess(returncode=1, stdout=json.dumps({
            "overall_success": False, "total_files": 1, "successful_files": 0, "failed_files": 1,
            "failed_downloads": [{"relative_key": "/a.glb", "error": error}],
        }))]
        with pytest.raises(VamsTransferError) as excinfo:
            transport.service._execute_command(["assets", "download", "x", "--json-output"])
        assert str(excinfo.value) == "Transfer failed: 1 of 1 file(s) failed (/a.glb: Download failed with status 400)"
        assert token not in str(excinfo.value)

    def test_a_url_in_the_reason_loses_its_query_string(self, transport):
        error = ("Connection timeout to host https://bucket.s3.us-east-1.amazonaws.com/a.glb"
                 "?X-Amz-Credential=EXAMPLE&X-Amz-Signature=abc123 after 30s")
        transport.results = [_CompletedProcess(returncode=1, stdout=json.dumps({
            "overall_success": False, "total_files": 1, "successful_files": 0, "failed_files": 1,
            "failed_downloads": [{"relative_key": "/a.glb", "error": error}],
        }))]
        with pytest.raises(VamsTransferError) as excinfo:
            transport.service._execute_command(["assets", "download", "x", "--json-output"])
        message = str(excinfo.value)
        assert "X-Amz-" not in message and "abc123" not in message
        assert message.endswith("(/a.glb: Connection timeout to host https://bucket.s3.us-east-1.amazonaws.com/a.glb after 30s)")

    def test_the_debug_log_of_the_command_output_carries_no_credential(self, transport, caplog):
        """The DEBUG lines of the command's stdout and stderr make the same cut as the reason: an
        older vamscli's S3 error response and a URL's query string stay out of the log."""
        token = "FAKE-SESSION-TOKEN-PREFIX-0123456789"
        error = ('Download failed with status 400: <?xml version="1.0" encoding="UTF-8"?>\n'
                 "<Error><Code>ExpiredToken</Code><Message>The provided token has expired.</Message>"
                 f"<Token-0>{token}</Token-0><RequestId>R1</RequestId></Error>")
        transport.results = [_CompletedProcess(returncode=1, stdout=json.dumps({
            "failed_downloads": [{"relative_key": "/a.glb", "error": error}],
            "overall_success": False, "total_files": 1, "successful_files": 0, "failed_files": 1,
        }), stderr=("Connection timeout to host https://bucket.s3.us-east-1.amazonaws.com/a.glb"
                    "?X-Amz-Credential=EXAMPLE&X-Amz-Signature=abc123 after 30s"))]
        with caplog.at_level(logging.DEBUG, logger=module.logger.name):
            with pytest.raises(VamsTransferError):
                transport.service._execute_command(["assets", "download", "x", "--json-output"])
        assert "stdout: " in caplog.text and "/a.glb" in caplog.text
        assert "https://bucket.s3.us-east-1.amazonaws.com/a.glb" in caplog.text
        assert token not in caplog.text
        assert "<?xml" not in caplog.text and "<Error" not in caplog.text
        assert "X-Amz-" not in caplog.text and "abc123" not in caplog.text

    def test_a_reason_naming_a_key_with_an_angle_bracket_is_kept(self, transport):
        error = "Download of /a<b.glb failed: Amazon S3 answered HTTP 403 (AccessDenied)"
        transport.results = [_CompletedProcess(returncode=1, stdout=json.dumps({
            "overall_success": False, "total_files": 1, "successful_files": 0, "failed_files": 1,
            "failed_downloads": [{"relative_key": "/a<b.glb", "error": error}],
        }))]
        with pytest.raises(VamsTransferError) as excinfo:
            transport.service._execute_command(["assets", "download", "x", "--json-output"])
        assert str(excinfo.value).endswith(f"(/a<b.glb: {error})")

    def test_a_total_failure_is_worded_as_such(self, transport):
        transport.results = [_CompletedProcess(returncode=1, stdout=_download_report(
            total=2, successful=0, failed=2, named=2))]
        with pytest.raises(VamsTransferError) as excinfo:
            transport.service._execute_command(["assets", "download", "x", "--json-output"])
        assert "Transfer failed: 2 of 2" in str(excinfo.value)

    def test_a_single_file_download_failure_reaches_the_connectors_caller(self, transport,
                                                                         tmp_path, monkeypatch):
        """`IsaacVAMSConnector.download_file` passes the VamsCliError on; its message is what
        reaches the Kit log and the status line, so it has to say which file failed and why.

        This is the rarer path: the transfer ran and its report names the file. A file that does
        not exist never reaches the transfer (see the next test)."""
        from vams.connector.isaacsim.connector import IsaacVAMSConnector

        connector = IsaacVAMSConnector()
        monkeypatch.setattr(connector._cli, "ensure_authenticated", lambda: None)
        transport.results = [_CompletedProcess(returncode=1, stdout=json.dumps({
            "overall_success": False, "total_files": 1, "successful_files": 0, "failed_files": 1,
            "failed_downloads": [{"relative_key": "/a.glb", "error": "403 Forbidden"}],
        }))]
        with pytest.raises(VamsTransferError) as excinfo:
            connector.download_file("db", "a1", "/a.glb", str(tmp_path / "out"))
        assert "/a.glb" in str(excinfo.value)

    def test_a_download_the_cli_refuses_raises_the_generic_error(self, transport, tmp_path,
                                                                 monkeypatch):
        """The common single-file failures (file not found, asset not distributable, nothing
        presigned, a timeout) stop before the transfer: `vamscli assets download` exits 1 with an
        error document, not a transfer report. Pins what `download_file`'s docstring says: the
        generic `VamsCliError` with the CLI's error type, NOT the `VamsTransferError` subclass, and
        the connector passes it through unchanged."""
        from vams.connector.isaacsim.connector import IsaacVAMSConnector

        message = ("Download failed: Failed to download asset file: Invalid request (400): "
                   "VAMS General Error: File not found in S3")
        refused = json.dumps({"error": message, "error_type": "DownloadError"})

        transport.results = [_CompletedProcess(returncode=1, stdout=refused)]
        with pytest.raises(VamsCliError) as excinfo:
            transport.service.download_file(str(tmp_path / "out"), "db", "a1",
                                            "/does-not-exist.txt")
        assert not isinstance(excinfo.value, VamsTransferError)
        assert excinfo.value.error_type == "DownloadError"
        assert str(excinfo.value) == message

        connector = IsaacVAMSConnector()
        monkeypatch.setattr(connector._cli, "ensure_authenticated", lambda: None)
        transport.results = [_CompletedProcess(returncode=1, stdout=refused)]
        with pytest.raises(VamsCliError) as excinfo:
            connector.download_file("db", "a1", "/does-not-exist.txt", str(tmp_path / "out"))
        assert not isinstance(excinfo.value, VamsTransferError)
        assert excinfo.value.error_type == "DownloadError"
        assert str(excinfo.value) == message


class TestErrorDocumentsAndFailureBranches:
    """Every non-success path through ``_execute_command`` and ``_parse_json``."""

    def test_a_non_zero_exit_with_an_error_document(self, transport):
        transport.results = [_CompletedProcess(returncode=1, stdout=json.dumps({
            "error": "Asset 'a1' not found", "error_type": "Resource Not Found"}))]
        with pytest.raises(VamsCliError) as excinfo:
            transport.service._execute_command(["assets", "get", "a1", "--json-output"])
        assert str(excinfo.value) == "Asset 'a1' not found"
        assert excinfo.value.error_type == "Resource Not Found"

    def test_a_non_zero_exit_with_only_stderr(self, transport):
        transport.results = [_CompletedProcess(returncode=2, stdout="", stderr="no such option\n")]
        with pytest.raises(VamsCliError) as excinfo:
            transport.service._execute_command(["database", "list", "--nope"])
        assert "exit 2" in str(excinfo.value)
        assert "no such option" in str(excinfo.value)

    def test_an_error_field_in_a_zero_exit_response(self, transport):
        transport.results = [_CompletedProcess(stdout=json.dumps({
            "error": "Forbidden", "error_type": "Authorization Error"}))]
        with pytest.raises(VamsCliError) as excinfo:
            transport.service._execute_command(["database", "list", "--json-output"])
        assert str(excinfo.value) == "Forbidden"

    def test_a_cancelled_run_reports_the_cancellation(self, transport):
        """Under ``--json-output`` a cancelled command now writes a document where it previously
        wrote nothing, so this reaches the user as the reason rather than as a JSON parse failure."""
        transport.results = [_CompletedProcess(returncode=1, stdout=json.dumps({
            "error": "Operation cancelled by user", "error_type": "Aborted"}))]
        with pytest.raises(VamsCliError) as excinfo:
            transport.service._execute_command(["execution", "abort", "e1", "--json-output"])
        assert str(excinfo.value) == "Operation cancelled by user"
        assert excinfo.value.error_type == "Aborted"

    def test_a_timeout_is_reported(self, transport):
        transport.raises = subprocess.TimeoutExpired(["vamscli"], 600)
        with pytest.raises(VamsCliError) as excinfo:
            transport.service._execute_command(["database", "list", "--json-output"])
        assert "timed out" in str(excinfo.value)

    def test_a_missing_executable_at_spawn_time(self, transport):
        """``_verify_cli_installed`` runs once at construction; the executable can still disappear,
        or be shadowed by a directory entry that is not executable."""
        transport.raises = FileNotFoundError(2, "No such file or directory")
        with pytest.raises(VamsNotInstalledError) as excinfo:
            transport.service._execute_command(["database", "list", "--json-output"])
        assert INSTALL_FROM_REPOSITORY in str(excinfo.value)
        assert not FROM_INDEX.search(str(excinfo.value))

    def test_a_missing_executable_at_construction(self, monkeypatch):
        monkeypatch.setattr(module.shutil, "which", lambda _name: None)
        with pytest.raises(VamsNotInstalledError) as excinfo:
            module.VamsCliService(vamscli_path="definitely-not-on-path-vamscli")
        assert INSTALL_FROM_REPOSITORY in str(excinfo.value)
        assert not FROM_INDEX.search(str(excinfo.value))

    def test_non_json_stdout_is_reported_with_the_output(self, transport):
        transport.results = [_CompletedProcess(stdout="Retrieving files...\n")]
        with pytest.raises(VamsCliError) as excinfo:
            transport.service.list_databases()
        assert "Failed to parse CLI JSON output" in str(excinfo.value)
        assert "Retrieving files" in str(excinfo.value)


class TestProfileLookupFailureIsNamed:
    """`profile info` on a MISSING profile exits 1 with ``{"error", "error_type"}`` and no
    ``profile_info`` key. Reaching for ``profile_info`` on a zero exit would have defaulted the auth
    type to "Cognito" and sent a password to a deployment configured for external OIDC."""

    def test_a_missing_profile_raises_and_names_the_profile(self, monkeypatch):
        monkeypatch.setattr(module.VamsCliService, "_verify_cli_installed", lambda self: None)
        recorder = _Recorder()
        monkeypatch.setattr(module.subprocess, "run", recorder.run)
        recorder.results = [_CompletedProcess(returncode=1, stdout=json.dumps({
            "error": "Profile 'prod' does not exist", "error_type": "ProfileNotFoundError"}))]
        service = module.VamsCliService(profile="prod")
        with pytest.raises(VamsProfileNotSetupError) as excinfo:
            service.get_auth_type()
        assert "'prod'" in str(excinfo.value)
        assert service._cached_auth_type is None

    def test_an_existing_profile_resolves_and_caches(self, transport):
        """Control: the happy path is byte-identical to before, and is only fetched once."""
        transport.results = [_CompletedProcess(stdout=json.dumps({
            "profile_name": "default", "exists": True,
            "profile_info": {"auth_type": "External",
                             "web_deployed_url": "https://vams.example.invalid"}}))]
        assert transport.service.get_auth_type() == "External"
        assert transport.service.get_auth_type() == "External"
        assert transport.calls == 1
        assert transport.service.web_deployed_url == "https://vams.example.invalid"


# `vamscli auth status --json-output` for a Cognito sign-in whose access token has expired.
_COGNITO_STATUS = {"success": True, "authenticated": True, "authentication_type": "cognito_token",
                   "user_id": "u", "has_expiration": True, "is_expired": True,
                   "refresh_supported": True}


def _subcommand(argv):
    """The command words of a recorded argv, without the executable, the root options and flags."""
    words = [word for word in argv[1:] if not word.startswith("--")]
    if "--profile" in argv:
        words.remove(argv[argv.index("--profile") + 1])
    return words


class TestAuthGateFailureModes:
    """`check_authentication` and `logout` deliberately absorb a failure; `ensure_authenticated`
    must not."""

    def test_check_authentication_absorbs_a_failure(self, transport):
        transport.results = [_CompletedProcess(returncode=1, stdout="", stderr="boom")]
        status = transport.service.check_authentication()
        assert status.authenticated is False
        assert status.is_expired is True

    def test_a_token_without_an_expiry_is_not_treated_as_expired(self, transport):
        transport.results = [_CompletedProcess(stdout=json.dumps({
            "authenticated": True, "user_id": "u", "authentication_type": "token_override"}))]
        assert transport.service.is_authenticated() is True

    def test_an_expired_cognito_sign_in_is_renewed_with_its_refresh_token(self, transport):
        # A session taken over from the CLI profile has no cached password, so the CLI's refresh
        # token is the only way it outlives its access token.
        service = module.VamsCliService()
        transport.results = [
            _CompletedProcess(stdout=json.dumps(_COGNITO_STATUS)),
            _CompletedProcess(stdout=json.dumps({"success": True})),
            _CompletedProcess(stdout=json.dumps(dict(_COGNITO_STATUS, is_expired=False))),
        ]
        service.ensure_authenticated()
        assert [_subcommand(argv) for argv in transport.argvs] == [
            ["auth", "status"], ["auth", "refresh"], ["auth", "status"]]

    def test_a_failed_renewal_leaves_the_sign_in_expired(self, transport):
        service = module.VamsCliService()
        transport.results = [
            _CompletedProcess(stdout=json.dumps(_COGNITO_STATUS)),
            _CompletedProcess(returncode=1, stdout=json.dumps({"error": "Refresh token expired"})),
        ]
        status = service.check_authentication()
        assert (status.authenticated, status.is_expired) == (True, True)
        assert transport.calls == 2

    def test_a_token_with_no_refresh_is_not_renewed(self, transport):
        transport.results = [_CompletedProcess(stdout=json.dumps(
            dict(_COGNITO_STATUS, authentication_type="override_token", refresh_supported=False)))]
        assert transport.service.is_authenticated() is False
        assert transport.calls == 1

    def test_ensure_authenticated_raises_without_cached_credentials(self, transport):
        # A second service off the same stubs: the fixture's service has the auth gate stubbed out,
        # so it cannot exercise the gate itself.
        service = module.VamsCliService()
        transport.results = [_CompletedProcess(stdout=json.dumps({"authenticated": False}))]
        with pytest.raises(VamsCliError) as excinfo:
            service.ensure_authenticated()
        assert "login" in str(excinfo.value).lower()

    def test_logout_absorbs_a_failure_and_clears_the_cache(self, transport):
        transport.service._cached_username = "u"
        transport.service._cached_credential = "pw"
        transport.results = [_CompletedProcess(returncode=1, stdout="", stderr="boom")]
        transport.service.logout()
        assert transport.service._cached_username is None
        assert transport.service._cached_credential is None


class TestTheSubprocessTrustStore:
    """Isaac Sim sets ``SSL_CERT_FILE`` in its own process, and Amazon S3 certificate verification
    fails against that bundle, so the CLI subprocess never inherits it."""

    @pytest.fixture
    def pems(self, tmp_path, monkeypatch):
        system = tmp_path / "system.pem"
        system.write_bytes(b"SYSTEM")
        bundled = tmp_path / "amazon-ca-bundle.pem"
        bundled.write_bytes(b"AMAZON")
        monkeypatch.setattr(module, "_merged_ca_file", None)
        monkeypatch.setenv("SSL_CERT_FILE", "/isaac-sim/kit/cert.pem")
        monkeypatch.setenv("REQUESTS_CA_BUNDLE", "/isaac-sim/kit/cert.pem")
        return system, bundled, tmp_path / "absent.pem"

    def _use(self, monkeypatch, *, bundled, system_files):
        monkeypatch.setattr(module, "_BUNDLED_CA_FILE", str(bundled))
        monkeypatch.setattr(module, "_SYSTEM_CA_FILES", tuple(str(p) for p in system_files))
        # The helper's keyword defaults were bound at import, so route the call through the patches.
        real = module._ca_environment
        monkeypatch.setattr(module, "_ca_environment", lambda env: real(
            env, bundled_file=module._BUNDLED_CA_FILE, system_files=module._SYSTEM_CA_FILES))

    def test_the_system_bundle_replaces_an_inherited_one(self, transport, pems, monkeypatch):
        system, _bundled, absent = pems
        self._use(monkeypatch, bundled=absent, system_files=(absent, system))
        transport.service._execute_command(["asset", "list"])
        env = transport.envs[-1]
        assert env["SSL_CERT_FILE"] == str(system)
        assert env["REQUESTS_CA_BUNDLE"] == str(system)

    def test_an_inherited_bundle_is_dropped_when_there_is_nothing_to_name(self, transport, pems,
                                                                          monkeypatch):
        _system, _bundled, absent = pems
        self._use(monkeypatch, bundled=absent, system_files=(absent,))
        transport.service._execute_command(["asset", "list"])
        env = transport.envs[-1]
        assert "SSL_CERT_FILE" not in env
        assert "REQUESTS_CA_BUNDLE" not in env

    def test_a_bundled_bundle_alone_is_named_without_a_system_bundle(self, transport, pems,
                                                                    monkeypatch):
        _system, bundled, absent = pems
        self._use(monkeypatch, bundled=bundled, system_files=(absent,))
        transport.service._execute_command(["asset", "list"])
        assert transport.envs[-1]["SSL_CERT_FILE"] == str(bundled)

    def test_the_merged_bundle_is_private_to_this_process(self, transport, pems, monkeypatch):
        system, bundled, _absent = pems
        # A file another local user planted at the old shared path is never read.
        planted = os.path.join(module.tempfile.gettempdir(), "vams_ca_bundle.pem")
        self._use(monkeypatch, bundled=bundled, system_files=(system,))
        transport.service._execute_command(["asset", "list"])
        merged = transport.envs[-1]["SSL_CERT_FILE"]
        assert merged != planted
        assert transport.envs[-1]["REQUESTS_CA_BUNDLE"] == merged
        with open(merged, "rb") as f:
            content = f.read()
        assert content.startswith(b"SYSTEM") and b"AMAZON" in content
        if os.name == "posix":
            assert os.stat(os.path.dirname(merged)).st_mode & 0o077 == 0

    def test_the_merged_bundle_is_written_once_and_rewritten_if_removed(self, transport, pems,
                                                                       monkeypatch):
        system, bundled, _absent = pems
        self._use(monkeypatch, bundled=bundled, system_files=(system,))
        transport.service._execute_command(["asset", "list"])
        transport.service._execute_command(["asset", "list"])
        first, second = transport.envs[-2]["SSL_CERT_FILE"], transport.envs[-1]["SSL_CERT_FILE"]
        assert first == second
        os.remove(first)
        transport.service._execute_command(["asset", "list"])
        assert os.path.isfile(transport.envs[-1]["SSL_CERT_FILE"])

    def test_the_parent_environment_is_left_as_it_was(self, transport, pems, monkeypatch):
        system, _bundled, absent = pems
        self._use(monkeypatch, bundled=absent, system_files=(system,))
        transport.service._execute_command(["asset", "list"])
        assert os.environ["SSL_CERT_FILE"] == "/isaac-sim/kit/cert.pem"
