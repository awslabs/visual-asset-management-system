"""Wave-3 review fixes for the CLI upload sessions: legacy fallback when session create is refused (S4-D2) and
proxy and CA bundle handling of the part uploads (S4-D3)."""

import json
from unittest.mock import patch

import aiohttp
import pytest

from tests.conftest import CoroutineClosingMock
from tests.upload_session_fakes import FakeProfileManager, FakeS3, FakeSessionApi
from vamscli.main import cli
from vamscli.utils.exceptions import (
    PermissionDeniedError, UploadSessionNotFoundError, UploadSessionsRefusedError,
)
from vamscli.utils.file_processor import FileInfo
from vamscli.utils.upload_journal import UploadJournal
from vamscli.utils.upload_session_manager import SessionUploader, UploadSessionOptions, tls_context


@pytest.fixture
def file_command_mocks(generic_command_mocks):
    return generic_command_mocks('file')


@pytest.mark.parametrize("error", [PermissionDeniedError("Access forbidden"),
                                   UploadSessionNotFoundError("no route", status_code=404)])
def test_a_refused_create_raises_the_refusal_and_saves_nothing(tmp_path, error):
    s3 = FakeS3()
    api = FakeSessionApi(s3)
    api.raise_on["create"] = error
    profile = FakeProfileManager(tmp_path / "profile")
    path = tmp_path / "a.bin"
    path.write_bytes(b"x" * 10)
    uploader = SessionUploader(api, profile, UploadSessionOptions(retry_attempts=0))
    with pytest.raises(UploadSessionsRefusedError):
        uploader.upload_new([FileInfo(str(path), "/a.bin")], "db", "a", tmp_path)
    assert UploadJournal.list_states(profile.profile_dir) == []


def _legacy_result():
    return {"overall_success": True, "total_files": 1, "successful_files": 1, "failed_files": 0, "total_size": 3,
            "total_size_formatted": "3B", "upload_duration": 1.0, "average_speed": 3.0,
            "average_speed_formatted": "3B/s", "sequence_results": []}


def test_the_upload_command_falls_back_to_the_one_shot_flow(cli_runner, file_command_mocks, tmp_path):
    path = tmp_path / "a.txt"
    path.write_bytes(b"abc")
    with file_command_mocks as mocks:
        mocks["profile_manager"].get_feature_switches.return_value = ["UPLOADSESSIONS"]
        mocks["api_client"].get_database.return_value = {"databaseId": "db", "restrictFileUploadsToExtensions": ""}
        with patch("vamscli.commands.file.run_session_new", side_effect=UploadSessionsRefusedError("refused")), \
                patch("vamscli.commands.file.asyncio.run", new_callable=CoroutineClosingMock) as legacy:
            legacy.return_value = _legacy_result()
            result = cli_runner.invoke(cli, ["file", "upload", "-d", "db", "-a", "a", "--json-output", str(path)])
    assert result.exit_code == 0, result.output
    assert legacy.called
    document = json.loads(result.output)
    assert document["upload_session_fallback"] == "one-shot"
    assert "refused" in document["upload_session_fallback_reason"]
    assert document["overall_success"] is True


def test_the_fallback_is_announced_once_in_text_mode(cli_runner, file_command_mocks, tmp_path):
    path = tmp_path / "a.txt"
    path.write_bytes(b"abc")
    with file_command_mocks as mocks:
        mocks["profile_manager"].get_feature_switches.return_value = ["UPLOADSESSIONS"]
        mocks["api_client"].get_database.return_value = {"databaseId": "db", "restrictFileUploadsToExtensions": ""}
        with patch("vamscli.commands.file.run_session_new", side_effect=UploadSessionsRefusedError("refused")), \
                patch("vamscli.commands.file.asyncio.run", new_callable=CoroutineClosingMock) as legacy:
            legacy.return_value = _legacy_result()
            result = cli_runner.invoke(cli, ["file", "upload", "-d", "db", "-a", "a", str(path)])
    assert result.exit_code == 0, result.output
    assert result.output.count("one-shot flow") == 1


def test_a_session_only_option_is_not_silently_dropped_by_the_fallback(cli_runner, file_command_mocks, tmp_path):
    path = tmp_path / "a.txt"
    path.write_bytes(b"abc")
    with file_command_mocks as mocks:
        mocks["profile_manager"].get_feature_switches.return_value = ["UPLOADSESSIONS"]
        mocks["api_client"].get_database.return_value = {"databaseId": "db", "restrictFileUploadsToExtensions": ""}
        with patch("vamscli.commands.file.run_session_new", side_effect=UploadSessionsRefusedError("refused")):
            result = cli_runner.invoke(cli, ["file", "upload", "-d", "db", "-a", "a", "--verify", str(path)])
    assert result.exit_code != 0


def test_part_uploads_honour_the_proxy_environment(tmp_path):
    seen = {}
    real = aiohttp.ClientSession

    def spy(*args, **kwargs):
        seen.update(kwargs)
        return real(*args, **kwargs)

    s3 = FakeS3()
    s3.start()
    try:
        api = FakeSessionApi(s3)
        profile = FakeProfileManager(tmp_path / "profile")
        path = tmp_path / "a.bin"
        path.write_bytes(b"x" * 500)
        with patch("vamscli.utils.upload_session_manager.aiohttp.ClientSession", side_effect=spy):
            SessionUploader(api, profile, UploadSessionOptions(retry_attempts=0)).upload_new(
                [FileInfo(str(path), "/a.bin")], "db", "a", tmp_path)
    finally:
        s3.stop()
    assert seen["trust_env"] is True


def test_the_ca_bundle_of_the_environment_is_used_for_tls(monkeypatch):
    import certifi
    monkeypatch.delenv("REQUESTS_CA_BUNDLE", raising=False)
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    assert tls_context() is None
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", certifi.where())
    assert tls_context() is not None
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", "/nonexistent/ca.pem")
    with pytest.raises(Exception):
        tls_context()
