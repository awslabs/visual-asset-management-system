"""Command, journal, API client and constants tests of the resumable upload session support (#1528, S4)."""

import json
import os
import stat
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
import requests

from tests.conftest import CoroutineClosingMock
from vamscli import constants
from vamscli.main import cli
from vamscli.utils.api_client import APIClient
from vamscli.utils.exceptions import (
    UploadJournalError, UploadSessionConflictError, UploadSessionError, UploadSessionExpiredError,
    UploadSessionNetworkError, UploadSessionNotFoundError,
)
from vamscli.utils.upload_journal import UploadJournal, check_binding, resolve_local_path, valid_session_id
from vamscli.utils.upload_session_manager import (
    effective_limits, parse_size, plan_part_count, resume_command_for, session_uploads_available,
    validate_part_size,
)


@pytest.fixture
def file_command_mocks(generic_command_mocks):
    return generic_command_mocks('file')


SESSION_ID = "0f8fad5b-d9cb-469f-a165-70867728950e"

# The keys `file upload --json-output` has always carried (a snapshot: they must never disappear).
LEGACY_UPLOAD_KEYS = {
    "overall_success", "total_files", "successful_files", "failed_files", "total_size", "total_size_formatted",
    "upload_duration", "average_speed", "average_speed_formatted", "sequence_results",
}
LEGACY_SEQUENCE_KEYS = {"sequence_number", "successful_files", "failed_files"}


def _header(**overrides):
    header = {"session_id": SESSION_ID, "profile": "default", "user": "u1", "api_base": "https://api.test/prod",
              "database_id": "db", "asset_id": "a", "root": "/tmp/x", "created_at": "2026-12-21T00:00:00Z"}
    header.update(overrides)
    return header


class TestJournal:
    def test_the_directory_is_private_and_the_file_is_owner_only(self, tmp_path):
        journal = UploadJournal.create(tmp_path, _header())
        journal.close()
        if os.name != "nt":
            assert stat.S_IMODE(os.stat(tmp_path / "upload-sessions").st_mode) == 0o700
            assert stat.S_IMODE(os.stat(journal.path).st_mode) == 0o600

    def test_it_is_append_only_and_a_torn_last_line_is_ignored(self, tmp_path):
        journal = UploadJournal.create(tmp_path, _header())
        journal.record_file("/a.bin", "a.bin", 10, 5, "FILEID")
        journal.close()
        with open(journal.path, "ab") as handle:
            handle.write(b'{"t":"file","relative_key":"/b')            # a crash in the middle of a write
        state = UploadJournal.read(journal.path)
        assert list(state.files) == ["/a.bin"]
        before = journal.path.read_bytes()
        again = UploadJournal.open_existing(tmp_path, SESSION_ID)
        again.record_final("COMPLETED")
        again.close()
        assert journal.path.read_bytes().startswith(before)             # nothing before was rewritten

    def test_a_record_holds_no_url_or_token_even_when_one_is_passed(self, tmp_path):
        journal = UploadJournal.create(tmp_path, _header())
        journal.append("file", {"relative_key": "/a", "local": "a", "size": 1, "mtime_ns": 1,
                                "url": "https://s3.test/x?X-Amz-Signature=abc", "token": "secret"})
        journal.close()
        text = journal.path.read_text()
        assert "X-Amz" not in text and "secret" not in text and "token" not in text

    def test_a_symlink_is_never_followed(self, tmp_path):
        if os.name == "nt":
            pytest.skip("symlinks need privileges on Windows")
        directory = tmp_path / "upload-sessions"
        directory.mkdir()
        target = tmp_path / "elsewhere.jsonl"
        target.write_text("")
        (directory / f"{SESSION_ID}.jsonl").symlink_to(target)
        with pytest.raises(UploadJournalError):
            UploadJournal.create(tmp_path, _header())
        with pytest.raises(UploadJournalError):
            UploadJournal.open_existing(tmp_path, SESSION_ID)
        with pytest.raises(UploadJournalError):
            UploadJournal.load(tmp_path, SESSION_ID)

    @pytest.mark.parametrize("bad", ["../x", "a/b", "", "NOT-A-UUID", SESSION_ID.upper()])
    def test_a_session_id_that_is_not_a_uuid_never_reaches_a_path(self, tmp_path, bad):
        assert not valid_session_id(bad)
        with pytest.raises(UploadJournalError):
            UploadJournal.load(tmp_path, bad)

    def test_the_binding_names_profile_api_and_user(self, tmp_path):
        journal = UploadJournal.create(tmp_path, _header())
        journal.close()
        state = UploadJournal.load(tmp_path, SESSION_ID)
        check_binding(state, "default", "u1", "https://api.test/prod/")
        with pytest.raises(UploadJournalError, match="profile"):
            check_binding(state, "other", "u1", "https://api.test/prod")
        with pytest.raises(UploadJournalError, match="different VAMS API"):
            check_binding(state, "default", "u1", "https://other.test/prod")
        with pytest.raises(UploadJournalError, match="different user"):
            check_binding(state, "default", "u2", "https://api.test/prod")

    @pytest.mark.parametrize("relative", ["../x", "a/../../x", "/etc/passwd", ""])
    def test_a_path_is_checked_against_the_root(self, tmp_path, relative):
        with pytest.raises(UploadJournalError):
            resolve_local_path(tmp_path, relative)

    def test_a_link_that_leaves_the_root_is_refused(self, tmp_path):
        if os.name == "nt":
            pytest.skip("symlinks need privileges on Windows")
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "f.txt").write_text("x")
        root = tmp_path / "root"
        root.mkdir()
        (root / "link").symlink_to(outside)
        with pytest.raises(UploadJournalError):
            resolve_local_path(root, "link/f.txt")


class TestSizesAndLimits:
    @pytest.mark.parametrize("text,expected", [("5242880", 5242880), ("64MiB", 64 * 1024 ** 2), ("64M", 64 * 1024 ** 2),
                                               ("1.5GiB", int(1.5 * 1024 ** 3)), ("16 mb", 16 * 1024 ** 2)])
    def test_parse_size(self, text, expected):
        from vamscli.utils.upload_session_manager import parse_size
        assert parse_size(text) == expected

    @pytest.mark.parametrize("text", ["", "abc", "-5", "0", "1.2.3M"])
    def test_a_bad_size_is_refused(self, text):
        with pytest.raises(ValueError):
            parse_size(text)

    def test_part_size_bounds(self):
        limits = effective_limits({"minPartSizeBytes": 5 * 1024 ** 2})
        validate_part_size(None, limits)
        validate_part_size(5 * 1024 ** 2, limits)
        validate_part_size(5 * 1024 ** 3, limits)
        with pytest.raises(UploadSessionError, match="at least"):
            validate_part_size(5 * 1024 ** 2 - 1, limits)
        with pytest.raises(UploadSessionError, match="at most"):
            validate_part_size(5 * 1024 ** 3 + 1, limits)

    def test_the_ten_thousand_part_ceiling(self):
        assert plan_part_count(10_000 * 5 * 1024 ** 2, 5 * 1024 ** 2) == 10_000
        assert plan_part_count(10_000 * 5 * 1024 ** 2 + 1, 5 * 1024 ** 2) == 10_001      # one over the ceiling
        assert plan_part_count(0, 5 * 1024 ** 2) == 0

    def test_server_limits_replace_the_defaults_and_nonsense_is_ignored(self):
        limits = effective_limits({"maxUrlsPerCall": 100, "clientRequestsPerSecond": "fast", "x": -1})
        assert limits["maxUrlsPerCall"] == 100
        assert limits["clientRequestsPerSecond"] == 5

    def test_the_resume_command_names_a_non_default_profile(self):
        assert resume_command_for("default", SESSION_ID) == f"vamscli upload-session resume {SESSION_ID}"
        assert resume_command_for("prod", SESSION_ID) == f"vamscli --profile prod upload-session resume {SESSION_ID}"

    def test_the_capability_marker_is_read_from_the_stored_switches_only(self):
        assert session_uploads_available(Mock(get_feature_switches=Mock(return_value=["UPLOADSESSIONS"])))
        assert not session_uploads_available(Mock(get_feature_switches=Mock(return_value=["ZIPDOWNLOADS"])))
        assert not session_uploads_available(Mock())                       # a bare mock never turns it on


class TestConstants:
    def test_the_feature_name_mirrors_the_backend_constant(self):
        source = (Path(__file__).resolve().parents[3] / "backend/backend/common/addonFeatures.py").read_text()
        assert f'"{constants.FEATURE_UPLOADSESSIONS}"' in source

    def test_failure_classes_are_constants(self):
        assert constants.UPLOAD_FAILURE_CLASSES == ("auth", "network", "expired", "changed_file")

    def test_every_session_path_is_under_uploads_sessions(self):
        paths = [v for k, v in vars(constants).items() if k.startswith("API_UPLOAD_SESSION")]
        assert all(p.startswith("/uploads/sessions") for p in paths)
        backend = (Path(__file__).resolve().parents[3] / "backend/backend/common/apiRoutes.py").read_text()
        import re
        registered = set(re.findall(r'"(/uploads/sessions[^"]*)"', backend))
        assert set(paths) == registered
        assert not any("DELETE" in k for k in vars(constants) if k.startswith("API_UPLOAD_SESSION"))


def _http_error(status, body=None, headers=None):
    response = Mock()
    response.status_code = status
    response.headers = headers or {}
    response.content = json.dumps(body or {}).encode()
    response.json.return_value = body or {}
    return requests.exceptions.HTTPError(response=response)


class TestApiClientMapping:
    @pytest.fixture
    def client(self):
        pm = Mock()
        pm.get_feature_switches_info.return_value = {"has_feature_switches": True, "enabled": ["UPLOADSESSIONS"]}
        with patch.object(APIClient, "__init__", lambda self, *a, **k: None):
            api = APIClient("https://x", pm)
        api.profile_manager = pm
        return api

    @pytest.mark.parametrize("status,body,klass", [
        (404, {"message": "not found"}, UploadSessionNotFoundError),
        (410, {"code": "SESSION_EXPIRED", "message": "gone"}, UploadSessionExpiredError),
        (409, {"code": "RETRY", "message": "wait"}, UploadSessionConflictError),
        (409, {"status": "incomplete", "missingParts": 2}, UploadSessionConflictError),
        (422, {"status": "mismatch"}, UploadSessionError),
    ])
    def test_statuses_map_to_the_family(self, client, status, body, klass):
        with patch.object(APIClient, "_make_request", side_effect=_http_error(status, body, {"Retry-After": "7"})):
            with pytest.raises(klass) as caught:
                client.get_upload_session(SESSION_ID)
        assert caught.value.status_code == status
        assert caught.value.body == body
        assert caught.value.retry_after == 7

    def test_a_dropped_connection_is_a_network_error(self, client):
        from vamscli.utils.exceptions import APIError
        with patch.object(APIClient, "_make_request", side_effect=APIError("Connection error: Unable to connect")):
            with pytest.raises(UploadSessionNetworkError) as caught:
                client.list_upload_sessions()
        assert caught.value.failure_class == "network"

    def test_no_request_is_sent_when_the_switch_list_omits_the_feature(self, client):
        client.profile_manager.get_feature_switches_info.return_value = {
            "has_feature_switches": True, "enabled": ["ZIPDOWNLOADS"]}
        with patch.object(APIClient, "_make_request") as sent:
            with pytest.raises(UploadSessionError, match="not available"):
                client.create_upload_session("db", "a")
        sent.assert_not_called()

    def test_cancel_and_skip_are_post_actions(self, client):
        with patch.object(APIClient, "_make_request") as sent:
            sent.return_value.content = b"{}"
            sent.return_value.json.return_value = {}
            client.cancel_upload_session(SESSION_ID)
            client.skip_upload_session_file(SESSION_ID, "F" * 26)
        assert [c.args[0] for c in sent.call_args_list] == ["POST", "POST"]
        assert sent.call_args_list[0].args[1] == f"/uploads/sessions/{SESSION_ID}/cancel"
        assert sent.call_args_list[1].args[1] == f"/uploads/sessions/{SESSION_ID}/files/{'F' * 26}/skip"


class TestFileUploadCommand:
    def _file(self, tmp_path):
        path = tmp_path / "a.txt"
        path.write_bytes(b"hello world!")
        return str(path)

    def _result(self):
        return {"overall_success": True, "total_files": 1, "successful_files": 1, "failed_files": 0,
                "total_size": 12, "total_size_formatted": "12B", "upload_duration": 1.0, "average_speed": 12.0,
                "average_speed_formatted": "12B/s",
                "sequence_results": [{"sequence_id": 1, "successful_files": ["/a.txt"], "failed_files": [],
                                      "failed_file_errors": []}],
                "upload_session_id": SESSION_ID, "session_status": "COMPLETED", "resumable": False}

    def test_without_the_switch_the_one_shot_flow_runs(self, cli_runner, file_command_mocks, tmp_path):
        with file_command_mocks as mocks:
            mocks["profile_manager"].get_feature_switches.return_value = ["ZIPDOWNLOADS"]
            mocks["api_client"].get_database.return_value = {"databaseId": "db", "restrictFileUploadsToExtensions": ""}
            with patch("vamscli.commands.file.run_session_new") as session, \
                    patch("vamscli.commands.file.asyncio.run", new_callable=CoroutineClosingMock) as legacy:
                legacy.return_value = {**self._result(), "sequence_results": []}
                result = cli_runner.invoke(cli, ["file", "upload", "-d", "db", "-a", "a", "--json-output",
                                                 self._file(tmp_path)])
        assert result.exit_code == 0, result.output
        session.assert_not_called()
        assert legacy.called

    def test_with_the_switch_a_session_is_used_and_json_only_gains_fields(
            self, cli_runner, file_command_mocks, tmp_path):
        with file_command_mocks as mocks:
            mocks["profile_manager"].get_feature_switches.return_value = ["UPLOADSESSIONS"]
            mocks["profile_manager"].profile_name = "default"
            mocks["api_client"].get_database.return_value = {"databaseId": "db", "restrictFileUploadsToExtensions": ""}
            with patch("vamscli.commands.file.run_session_new", return_value=self._result()) as session, \
                    patch("vamscli.commands.file.asyncio.run", new_callable=CoroutineClosingMock) as legacy:
                result = cli_runner.invoke(cli, ["file", "upload", "-d", "db", "-a", "a", "--json-output",
                                                 self._file(tmp_path)])
        assert result.exit_code == 0, result.output
        legacy.assert_not_called()
        session.assert_called_once()
        document = json.loads(result.output)
        assert LEGACY_UPLOAD_KEYS <= set(document)
        assert LEGACY_SEQUENCE_KEYS <= set(document["sequence_results"][0])
        assert document["upload_session_id"] == SESSION_ID and document["resumable"] is False

    def test_a_failed_session_upload_exits_one_with_the_resume_fields(
            self, cli_runner, file_command_mocks, tmp_path):
        failed = {**self._result(), "overall_success": False, "successful_files": 0, "failed_files": 1,
                  "resumable": True, "failure_class": "network",
                  "resume_command": f"vamscli upload-session resume {SESSION_ID}",
                  "sequence_results": [{"sequence_id": 1, "successful_files": [], "failed_files": ["/a.txt"],
                                        "failed_file_errors": [{"relative_key": "/a.txt", "error": "x"}]}]}
        with file_command_mocks as mocks:
            mocks["profile_manager"].get_feature_switches.return_value = ["UPLOADSESSIONS"]
            mocks["api_client"].get_database.return_value = {"databaseId": "db", "restrictFileUploadsToExtensions": ""}
            with patch("vamscli.commands.file.run_session_new", return_value=failed):
                result = cli_runner.invoke(cli, ["file", "upload", "-d", "db", "-a", "a", "--json-output",
                                                 self._file(tmp_path)])
        assert result.exit_code == 1
        document = json.loads(result.output)
        assert document["failure_class"] == "network" and document["resumable"] is True
        assert document["resume_command"].endswith(SESSION_ID)

    @pytest.mark.parametrize("flag", [["--resume"], ["--session-id", SESSION_ID], ["--part-size", "64MiB"],
                                      ["--slow-network"], ["--verify"]])
    def test_session_options_on_a_deployment_without_sessions_say_so(
            self, cli_runner, file_command_mocks, tmp_path, flag):
        with file_command_mocks as mocks:
            mocks["profile_manager"].get_feature_switches.return_value = []
            result = cli_runner.invoke(cli, ["file", "upload", "-d", "db", "-a", "a", self._file(tmp_path)] + flag)
        assert result.exit_code != 0
        assert "not available" in result.output

    def test_a_bad_part_size_is_a_usage_error(self, cli_runner, file_command_mocks, tmp_path):
        with file_command_mocks as mocks:
            mocks["profile_manager"].get_feature_switches.return_value = ["UPLOADSESSIONS"]
            mocks["api_client"].get_database.return_value = {"databaseId": "db", "restrictFileUploadsToExtensions": ""}
            result = cli_runner.invoke(cli, ["file", "upload", "-d", "db", "-a", "a", "--part-size", "lots",
                                             self._file(tmp_path)])
        assert result.exit_code == 2
        assert "--part-size" in result.output

    def test_restart_changed_needs_resume(self, cli_runner, file_command_mocks, tmp_path):
        with file_command_mocks as mocks:
            mocks["profile_manager"].get_feature_switches.return_value = ["UPLOADSESSIONS"]
            result = cli_runner.invoke(cli, ["file", "upload", "-d", "db", "-a", "a", "--restart-changed",
                                             self._file(tmp_path)])
        assert result.exit_code == 2
        assert "--restart-changed" in result.output


@pytest.fixture
def session_mocks(generic_command_mocks):
    return generic_command_mocks("upload_session")


class TestUploadSessionCommands:
    def test_list_shows_the_api_decisions(self, cli_runner, session_mocks, tmp_path):
        with session_mocks as mocks:
            mocks["profile_manager"].profile_dir = tmp_path
            mocks["api_client"].list_upload_sessions.return_value = {"sessions": [
                {"uploadId": SESSION_ID, "status": "OPEN", "databaseId": "db", "assetId": "a", "fileCount": 3,
                 "expiresAt": "2027-01-01T00:00:00Z", "canResume": True, "canAbort": True}]}
            result = cli_runner.invoke(cli, ["upload-session", "list", "--json-output"])
        assert result.exit_code == 0, result.output
        row = json.loads(result.output)["sessions"][0]
        assert row["canResume"] is True and row["canAbort"] is True and row["localState"] is False

    def test_get_with_files(self, cli_runner, session_mocks, tmp_path):
        with session_mocks as mocks:
            mocks["profile_manager"].profile_dir = tmp_path
            mocks["api_client"].get_upload_session.return_value = {
                "uploadId": SESSION_ID, "status": "OPEN", "databaseId": "db", "assetId": "a", "canResume": True,
                "canAbort": True}
            mocks["api_client"].list_upload_session_files.return_value = {
                "files": [{"fileId": "F" * 26, "relativeKey": "/a", "state": "PENDING"}]}
            result = cli_runner.invoke(cli, ["upload-session", "get", SESSION_ID, "--files", "--json-output"])
        assert result.exit_code == 0, result.output
        assert json.loads(result.output)["files"][0]["state"] == "PENDING"

    GAPS = {"totalFiles": 1500, "otherWorkflows": 1,
            "workflows": [{"databaseId": "db1", "workflowId": "convert-each", "filesNotLaunched": 1200}]}

    def _get_completed(self, cli_runner, session_mocks, tmp_path, extra, args):
        with session_mocks as mocks:
            mocks["profile_manager"].profile_dir = tmp_path
            mocks["api_client"].get_upload_session.return_value = {
                "uploadId": SESSION_ID, "status": "COMPLETED", "databaseId": "db", "assetId": "a",
                "canResume": False, "canAbort": False, **extra}
            return cli_runner.invoke(cli, ["upload-session", "get", SESSION_ID] + args)

    def test_get_shows_the_files_triggers_did_not_launch(self, cli_runner, session_mocks, tmp_path):
        result = self._get_completed(cli_runner, session_mocks, tmp_path,
                                     {"filesNotLaunchedByTriggers": self.GAPS}, [])
        assert result.exit_code == 0, result.output
        assert "Workflow triggers did not launch 1500 files" in result.output
        assert "db1/convert-each: 1200 files" in result.output
        assert "1 other workflow you cannot read" in result.output

    def test_get_json_carries_the_field_unchanged(self, cli_runner, session_mocks, tmp_path):
        result = self._get_completed(cli_runner, session_mocks, tmp_path,
                                     {"filesNotLaunchedByTriggers": self.GAPS}, ["--json-output"])
        assert result.exit_code == 0, result.output
        assert json.loads(result.output)["filesNotLaunchedByTriggers"] == self.GAPS

    def test_get_without_the_field_shows_no_trigger_line(self, cli_runner, session_mocks, tmp_path):
        result = self._get_completed(cli_runner, session_mocks, tmp_path, {}, [])
        assert result.exit_code == 0, result.output
        assert "did not launch" not in result.output

    def test_get_of_a_missing_session_says_not_found(self, cli_runner, session_mocks, tmp_path):
        with session_mocks as mocks:
            mocks["profile_manager"].profile_dir = tmp_path
            mocks["api_client"].get_upload_session.side_effect = UploadSessionNotFoundError(
                "Upload session not found", status_code=404)
            result = cli_runner.invoke(cli, ["upload-session", "get", SESSION_ID])
        assert result.exit_code == 1
        assert "Upload Session Not Found" in result.output
        assert "Upload Session Error" not in result.output

    def test_a_bad_id_is_a_usage_error_before_any_request(self, cli_runner, session_mocks):
        with session_mocks as mocks:
            result = cli_runner.invoke(cli, ["upload-session", "get", "../../x"])
        assert result.exit_code == 2
        mocks["api_client"].get_upload_session.assert_not_called()

    def test_cancel_is_driven_by_can_abort(self, cli_runner, session_mocks, tmp_path):
        with session_mocks as mocks:
            mocks["profile_manager"].profile_dir = tmp_path
            mocks["api_client"].get_upload_session.return_value = {"uploadId": SESSION_ID, "status": "OPEN",
                                                                   "canAbort": False}
            result = cli_runner.invoke(cli, ["upload-session", "cancel", SESSION_ID, "--json-output"])
        assert result.exit_code == 1
        assert "does not include the grant" in result.output
        mocks["api_client"].cancel_upload_session.assert_not_called()

    def test_cancel_403_means_the_role_lacks_the_grant(self, cli_runner, session_mocks, tmp_path):
        from vamscli.utils.exceptions import PermissionDeniedError
        with session_mocks as mocks:
            mocks["profile_manager"].profile_dir = tmp_path
            mocks["api_client"].get_upload_session.return_value = {"uploadId": SESSION_ID, "status": "OPEN",
                                                                   "canAbort": True}
            mocks["api_client"].cancel_upload_session.side_effect = PermissionDeniedError("Access forbidden")
            result = cli_runner.invoke(cli, ["upload-session", "cancel", SESSION_ID, "--json-output"])
        assert result.exit_code == 1
        assert "does not include the grant" in result.output

    def test_cancel_removes_the_saved_state(self, cli_runner, session_mocks, tmp_path):
        UploadJournal.create(tmp_path, _header()).close()
        with session_mocks as mocks:
            mocks["profile_manager"].profile_dir = tmp_path
            mocks["api_client"].get_upload_session.return_value = {"uploadId": SESSION_ID, "status": "OPEN",
                                                                   "canAbort": True}
            mocks["api_client"].cancel_upload_session.return_value = {"uploadId": SESSION_ID, "status": "CANCELLED"}
            result = cli_runner.invoke(cli, ["upload-session", "cancel", SESSION_ID, "--json-output"])
        assert result.exit_code == 0, result.output
        assert UploadJournal.list_states(tmp_path) == []

    def test_resume_without_saved_state_explains_it(self, cli_runner, session_mocks, tmp_path):
        with session_mocks as mocks:
            mocks["profile_manager"].profile_dir = tmp_path
            result = cli_runner.invoke(cli, ["upload-session", "resume", SESSION_ID, "--json-output"])
        assert result.exit_code == 1
        assert "no saved local state" in result.output


class TestExpiredCancelAndAdoptHints:
    def test_cancel_of_an_expired_session_calls_the_route_and_removes_the_saved_state(
            self, cli_runner, session_mocks, tmp_path):
        UploadJournal.create(tmp_path, _header()).close()
        with session_mocks as mocks:
            mocks["profile_manager"].profile_dir = tmp_path
            mocks["api_client"].get_upload_session.side_effect = UploadSessionExpiredError(
                "expired", status_code=410, code="SESSION_EXPIRED")
            mocks["api_client"].cancel_upload_session.return_value = {"uploadId": SESSION_ID, "status": "EXPIRED"}
            result = cli_runner.invoke(cli, ["upload-session", "cancel", SESSION_ID, "--json-output"])
        assert result.exit_code == 0, result.output
        document = json.loads(result.output)
        assert document["status"] == "EXPIRED" and "had expired" in document["message"]
        mocks["api_client"].cancel_upload_session.assert_called_once()
        assert UploadJournal.list_states(tmp_path) == []

    def test_cancel_text_does_not_claim_removal_while_the_api_says_cleanup_continues(
            self, cli_runner, session_mocks, tmp_path):
        with session_mocks as mocks:
            mocks["profile_manager"].profile_dir = tmp_path
            mocks["api_client"].get_upload_session.return_value = {"uploadId": SESSION_ID, "status": "OPEN",
                                                                   "canAbort": True}
            mocks["api_client"].cancel_upload_session.return_value = {
                "uploadId": SESSION_ID, "status": "CANCELLED", "cleanup": "continuing"}
            result = cli_runner.invoke(cli, ["upload-session", "cancel", SESSION_ID])
        assert result.exit_code == 0, result.output
        assert "still being removed" in result.output

    def test_cancel_text_of_a_clean_cancel_adds_nothing(self, cli_runner, session_mocks, tmp_path):
        with session_mocks as mocks:
            mocks["profile_manager"].profile_dir = tmp_path
            mocks["api_client"].get_upload_session.return_value = {"uploadId": SESSION_ID, "status": "OPEN",
                                                                   "canAbort": True}
            mocks["api_client"].cancel_upload_session.return_value = {
                "uploadId": SESSION_ID, "status": "CANCELLED", "cleanup": "complete"}
            result = cli_runner.invoke(cli, ["upload-session", "cancel", SESSION_ID])
        assert result.exit_code == 0, result.output
        assert "still being removed" not in result.output

    def test_expired_cancel_message_follows_the_cleanup_field(self, cli_runner, session_mocks, tmp_path):
        with session_mocks as mocks:
            mocks["profile_manager"].profile_dir = tmp_path
            mocks["api_client"].get_upload_session.side_effect = UploadSessionExpiredError(
                "expired", status_code=410, code="SESSION_EXPIRED")
            mocks["api_client"].cancel_upload_session.return_value = {
                "uploadId": SESSION_ID, "status": "EXPIRED", "cleanup": "continuing"}
            result = cli_runner.invoke(cli, ["upload-session", "cancel", SESSION_ID, "--json-output"])
        assert result.exit_code == 0, result.output
        message = json.loads(result.output)["message"]
        assert "still being removed" in message and "were removed" not in message

    def test_cancel_during_finalisation_is_a_stable_busy_error(self, cli_runner, session_mocks, tmp_path):
        from vamscli.utils.exceptions import UploadSessionBusyError
        with session_mocks as mocks:
            mocks["profile_manager"].profile_dir = tmp_path
            mocks["api_client"].get_upload_session.return_value = {"uploadId": SESSION_ID, "status": "OPEN",
                                                                   "canAbort": True}
            mocks["api_client"].cancel_upload_session.side_effect = UploadSessionBusyError(
                "busy", status_code=409, code="SESSION_COMPLETING")
            result = cli_runner.invoke(cli, ["upload-session", "cancel", SESSION_ID, "--json-output"])
        assert result.exit_code == 1
        document = json.loads(result.output)
        assert document["error_type"] == "UploadSessionBusyError"
        assert "being finalised" in document["error"]

    def test_get_says_how_to_continue_without_saved_state(self, cli_runner, session_mocks, tmp_path):
        with session_mocks as mocks:
            mocks["profile_manager"].profile_dir = tmp_path
            mocks["api_client"].get_upload_session.return_value = {
                "uploadId": SESSION_ID, "status": "OPEN", "databaseId": "db", "assetId": "a", "canResume": True,
                "canAbort": True}
            result = cli_runner.invoke(cli, ["upload-session", "get", SESSION_ID])
        assert result.exit_code == 0, result.output
        assert f"continue from this machine with: vamscli upload-session resume {SESSION_ID} --root <dir>" in result.output

    def test_list_marks_sessions_without_saved_state(self, cli_runner, session_mocks, tmp_path):
        with session_mocks as mocks:
            mocks["profile_manager"].profile_dir = tmp_path
            mocks["api_client"].list_upload_sessions.return_value = {"sessions": [
                {"uploadId": SESSION_ID, "status": "OPEN", "databaseId": "db", "assetId": "a", "fileCount": 3,
                 "expiresAt": "2027-01-01T00:00:00Z", "canResume": True, "canAbort": True}]}
            result = cli_runner.invoke(cli, ["upload-session", "list"])
        assert "no saved state here" in result.output

    def test_resume_without_saved_state_and_without_root_says_how_to_continue(
            self, cli_runner, session_mocks, tmp_path):
        with session_mocks as mocks:
            mocks["profile_manager"].profile_dir = tmp_path
            result = cli_runner.invoke(cli, ["upload-session", "resume", SESSION_ID, "--json-output"])
        assert result.exit_code == 1
        assert "--root <dir>" in result.output

    def test_resume_with_a_root_continues_a_session_started_elsewhere(self, cli_runner, session_mocks, tmp_path):
        with session_mocks as mocks, patch("vamscli.commands.upload_session.run_session_adopt") as adopt:
            adopt.return_value = {"overall_success": True, "total_files": 1, "successful_files": 1,
                                  "failed_files": 0, "upload_duration": 1.0, "session_status": "COMPLETED",
                                  "adopted_session": True, "sequence_results": []}
            mocks["profile_manager"].profile_dir = tmp_path
            result = cli_runner.invoke(cli, ["upload-session", "resume", SESSION_ID, "--root", str(tmp_path),
                                             "--skip-missing", "--json-output"])
        assert result.exit_code == 0, result.output
        assert adopt.call_args.args[-1] is True  # --skip-missing reached the engine
        assert json.loads(result.output)["adopted_session"] is True
