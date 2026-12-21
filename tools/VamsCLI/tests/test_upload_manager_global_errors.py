"""A global infrastructure error from an upload keeps its class (#2924).

An expired sign-in, an AWS WAF web ACL block, a permission denial or an unreachable API is about the
whole run, not about one upload sequence. `UploadManager` used to catch every exception at the
initialize step, the complete step and the per-sequence handler and record it as an ordinary failed
sequence with its message, so the command exited with a generic per-file failure instead of the
heading, exit class and `--json-output` fields every other command reports.

Ordinary per-file errors keep one failure record per sequence; those controls are here too, so the
fix cannot be satisfied by letting everything through.
"""

import asyncio
import json
import warnings
import sys
from unittest.mock import MagicMock

import click

import pytest

import vamscli.main as main_module
from vamscli.main import cli
from vamscli.utils.exceptions import (
    APIError,
    AuthenticationError,
    FileUploadError,
    GlobalInfrastructureError,
    PermissionDeniedError,
    RequestBlockedError,
    TokenExpiredError,
)
from vamscli.utils.file_processor import FileInfo, UploadSequence
from vamscli.utils.upload_manager import PartUploadInfo, SequenceInitResult, UploadManager

_MB = 1024 * 1024


def _sequence(sequence_id, count=2, size=5 * _MB):
    files = [FileInfo(local_path=f"/nonexistent/s{sequence_id}f{i}.glb",
                      relative_key=f"/s{sequence_id}/f{i}.glb", size=size) for i in range(count)]
    sequence = UploadSequence(files, sequence_id)
    sequence.calculate_parts()
    return sequence


def _init_response(sequence, upload_id="upload-1"):
    return {
        "uploadId": upload_id,
        "files": [{
            "relativeKey": f.relative_key,
            "uploadIdS3": f"s3-{f.relative_key}",
            "partUploadUrls": [{"UploadUrl": f"https://s3.invalid/{i}"}
                               for i in range(len(sequence.file_parts[f.relative_key]))],
        } for f in sequence.files],
    }


def _manager():
    api_client = MagicMock()
    manager = UploadManager(api_client)
    manager._api_semaphore = asyncio.Semaphore(2)
    return manager, api_client


def _init_result(sequence):
    """A sequence whose parts all uploaded, ready for the complete step."""
    response = _init_response(sequence)
    parts = []
    for file_response in response["files"]:
        file_info = next(f for f in sequence.files if f.relative_key == file_response["relativeKey"])
        for index, url in enumerate(file_response["partUploadUrls"]):
            part = PartUploadInfo(file_info, sequence.file_parts[file_info.relative_key][index],
                                  url["UploadUrl"], sequence.sequence_id)
            part.status = "completed"
            part.etag = f"etag-{index}"
            parts.append(part)
    return SequenceInitResult(sequence.sequence_id, response["uploadId"], response, sequence, parts)


GLOBAL_ERRORS = [
    pytest.param(lambda: TokenExpiredError("token expired"), id="token-expired"),
    pytest.param(lambda: AuthenticationError("not signed in"), id="authentication"),
    pytest.param(lambda: PermissionDeniedError("denied"), id="permission-denied"),
    pytest.param(lambda: RequestBlockedError("blocked", request_id="req-1"), id="web-acl-block"),
]


class TestInitializeStep:
    @pytest.mark.parametrize("make_error", GLOBAL_ERRORS)
    def test_a_global_error_at_initialize_is_not_wrapped(self, make_error):
        manager, api_client = _manager()
        error = make_error()
        api_client.initialize_upload.side_effect = error
        with pytest.raises(GlobalInfrastructureError) as raised:
            asyncio.run(manager._initialize_sequence(_sequence(0), "db", "asset", "assetFile",
                                                     MagicMock()))
        assert raised.value is error

    def test_an_ordinary_error_at_initialize_is_still_a_file_upload_error(self):
        manager, api_client = _manager()
        api_client.initialize_upload.side_effect = APIError("Failed to initialize upload: File key is too long")
        with pytest.raises(FileUploadError) as raised:
            asyncio.run(manager._initialize_sequence(_sequence(0), "db", "asset", "assetFile",
                                                     MagicMock()))
        assert "Failed to initialize upload for sequence 0: File key is too long" in str(raised.value)

    def test_the_sequence_handler_lets_a_global_error_out(self):
        manager, api_client = _manager()
        api_client.initialize_upload.side_effect = TokenExpiredError("token expired")
        with pytest.raises(TokenExpiredError):
            asyncio.run(manager._process_sequence(_sequence(0), "db", "asset", "assetFile",
                                                  asyncio.Semaphore(2), MagicMock()))

    def test_the_sequence_handler_still_records_an_ordinary_error(self):
        manager, api_client = _manager()
        api_client.initialize_upload.side_effect = APIError("Failed to initialize upload: nope")
        sequence = _sequence(0)
        result = asyncio.run(manager._process_sequence(sequence, "db", "asset", "assetFile",
                                                       asyncio.Semaphore(2), MagicMock()))
        assert result["sequence_id"] == 0
        assert "nope" in result["error"]
        assert result["failed_files"] == [f.relative_key for f in sequence.files]
        assert result["successful_files"] == []
        assert [e["relative_key"] for e in result["failed_file_errors"]] == result["failed_files"]


class TestCompleteStep:
    @pytest.mark.parametrize("make_error", GLOBAL_ERRORS)
    def test_a_global_error_at_complete_is_not_wrapped(self, make_error):
        manager, api_client = _manager()
        error = make_error()
        api_client.complete_upload.side_effect = error
        sequence = _sequence(0)
        with pytest.raises(GlobalInfrastructureError) as raised:
            asyncio.run(manager._complete_sequence(_init_result(sequence), "db", "asset", "assetFile",
                                                   MagicMock()))
        assert raised.value is error

    def test_an_ordinary_error_at_complete_is_still_a_file_upload_error(self):
        manager, api_client = _manager()
        api_client.complete_upload.side_effect = APIError("server said no")
        sequence = _sequence(0)
        with pytest.raises(FileUploadError) as raised:
            asyncio.run(manager._complete_sequence(_init_result(sequence), "db", "asset", "assetFile",
                                                   MagicMock()))
        assert "Failed to complete upload for sequence 0" in str(raised.value)


class TestMultiSequenceRun:
    def test_the_run_stops_at_the_first_global_error_and_reports_what_landed(self):
        manager, _ = _manager()
        sequences = [_sequence(0), _sequence(1), _sequence(2)]
        cancelled = []

        async def _fake_process(seq, *args, **kwargs):
            if seq.sequence_id == 0:
                return {"sequence_id": 0, "successful_files": [f.relative_key for f in seq.files],
                        "failed_files": []}
            if seq.sequence_id == 1:
                await asyncio.sleep(0.05)
                raise TokenExpiredError("token expired")
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                cancelled.append(seq.sequence_id)
                raise

        manager._process_sequence = _fake_process
        with warnings.catch_warnings():
            warnings.simplefilter("error")  # no "never retrieved" / "never awaited" noise
            with pytest.raises(TokenExpiredError) as raised:
                asyncio.run(manager.upload_all_sequences(sequences, "db", "asset", "assetFile"))

        assert cancelled == [2], "the sibling still running must be cancelled, not orphaned"
        assert raised.value.json_fields["files_stored_before_error"] == 2

    def test_a_blocked_request_keeps_its_own_json_fields(self):
        manager, _ = _manager()

        async def _fake_process(seq, *args, **kwargs):
            raise RequestBlockedError("blocked", request_id="req-9")

        manager._process_sequence = _fake_process
        with pytest.raises(RequestBlockedError) as raised:
            asyncio.run(manager.upload_all_sequences([_sequence(0)], "db", "asset", "assetFile"))
        assert raised.value.json_fields["blockedBy"] == "waf"
        assert raised.value.json_fields["requestId"] == "req-9"
        assert raised.value.json_fields["files_stored_before_error"] == 0

    def test_no_preview_sequence_starts_after_a_global_error_in_the_regular_group(self):
        manager, _ = _manager()
        regular = _sequence(0)
        preview = _sequence(1)
        for f in preview.files:
            f.is_preview_file = True
        started = []

        async def _fake_process(seq, *args, **kwargs):
            started.append(seq.sequence_id)
            if seq.sequence_id == 0:
                raise PermissionDeniedError("denied")
            return {"sequence_id": seq.sequence_id, "successful_files": [], "failed_files": []}

        manager._process_sequence = _fake_process
        with pytest.raises(PermissionDeniedError):
            asyncio.run(manager.upload_all_sequences([regular, preview], "db", "asset", "assetFile"))
        assert started == [0]

    def test_ordinary_failures_stay_one_record_per_sequence(self):
        manager, api_client = _manager()
        api_client.initialize_upload.side_effect = APIError("Failed to initialize upload: nope")
        sequences = [_sequence(0), _sequence(1)]
        summary = asyncio.run(manager.upload_all_sequences(sequences, "db", "asset", "assetFile"))
        assert summary["overall_success"] is False
        assert [r["sequence_id"] for r in summary["sequence_results"]] == [0, 1]
        assert all("nope" in r["error"] for r in summary["sequence_results"])
        assert summary["failed_files"] == 4

    def test_an_unexpected_exception_in_one_sequence_does_not_stop_the_others(self):
        manager, _ = _manager()

        async def _fake_process(seq, *args, **kwargs):
            if seq.sequence_id == 0:
                raise RuntimeError("boom")
            return {"sequence_id": seq.sequence_id,
                    "successful_files": [f.relative_key for f in seq.files], "failed_files": []}

        manager._process_sequence = _fake_process
        summary = asyncio.run(manager.upload_all_sequences(
            [_sequence(0), _sequence(1)], "db", "asset", "assetFile"))
        assert summary["overall_success"] is False
        assert summary["successful_files"] == 2
        assert summary["sequence_results"][0]["error"]


def _fail_initialize(api_client, error):
    api_client.get_database.return_value = {"databaseId": "db1", "restrictFileUploadsToExtensions": ""}
    api_client.initialize_upload.side_effect = error


def _run_main(monkeypatch, args):
    """Run the CLI through `main()`, where the global handler is installed; return the ClickException."""
    monkeypatch.setattr(sys, "argv", ["vamscli", *args])
    with pytest.raises(click.ClickException) as raised:
        main_module.main()
    return raised.value


class TestCommands:
    """The commands, with the real UploadManager, a mocked API client and a real temp directory."""

    def test_file_upload_exits_with_the_global_error_json(self, monkeypatch, generic_command_mocks, tmp_path):
        source = tmp_path / "a.txt"
        source.write_text("content")
        with generic_command_mocks("file") as mocks:
            _fail_initialize(mocks["api_client"], RequestBlockedError("blocked", request_id="req-7"))
            error = _run_main(monkeypatch, ["file", "upload", "-d", "db1", "-a", "asset1",
                                            "--json-output", "--hide-progress", str(source)])
        body = json.loads(error.message)
        assert error.exit_code == 1
        assert body["error_type"] == "RequestBlockedError"
        assert body["blockedBy"] == "waf"
        assert body["requestId"] == "req-7"
        assert body["error"].startswith("Request Blocked")
        assert "sequence_results" not in body

    def test_file_upload_prints_the_global_heading(self, monkeypatch, generic_command_mocks, tmp_path):
        source = tmp_path / "a.txt"
        source.write_text("content")
        with generic_command_mocks("file") as mocks:
            _fail_initialize(mocks["api_client"], TokenExpiredError("token expired"))
            error = _run_main(monkeypatch, ["file", "upload", "-d", "db1", "-a", "asset1",
                                            "--hide-progress", str(source)])
        assert error.exit_code == 1
        assert "Token Expired: token expired" in error.message

    def test_file_upload_still_reports_an_ordinary_error_per_file(self, cli_runner, generic_command_mocks,
                                                                  tmp_path):
        source = tmp_path / "a.txt"
        source.write_text("content")
        with generic_command_mocks("file") as mocks:
            _fail_initialize(mocks["api_client"], APIError("Failed to initialize upload: nope"))
            result = cli_runner.invoke(cli, ["file", "upload", "-d", "db1", "-a", "asset1",
                                             "--json-output", "--hide-progress", str(source)])
        assert result.exit_code != 0
        body = json.loads(result.output[result.output.index("{"):result.output.rindex("}") + 1])
        assert body["overall_success"] is False
        assert body["sequence_results"][0]["failed_files"] == ["/a.txt"]
        assert "nope" in body["sequence_results"][0]["error"]
        assert "error_type" not in body

    def test_sync_push_exits_with_the_global_error_json(self, monkeypatch, generic_command_mocks, tmp_path):
        (tmp_path / "new.txt").write_text("new file")
        with generic_command_mocks("sync") as mocks:
            api_client = mocks["api_client"]
            api_client.get_database.return_value = {"databaseId": "db1",
                                                    "restrictFileUploadsToExtensions": ""}
            api_client.list_asset_files.return_value = {"items": [], "NextToken": None}
            api_client.initialize_upload.side_effect = PermissionDeniedError("denied")
            error = _run_main(monkeypatch, ["sync", "file", "push", str(tmp_path), "-d", "db1",
                                            "-a", "asset1", "--hide-progress", "--json-output"])
        body = json.loads(error.message)
        assert error.exit_code == 1
        assert body["error_type"] == "PermissionDeniedError"
        assert body["error"].startswith("Permission Denied")
        assert "execution" not in body


class _InFlightApi:
    """A fake API for a run of several sequences, where the complete call of one is refused.

    The complete calls of the sequences in `succeed` are sent first and held until the refusal has been
    raised, then answered successfully: the server finishes what it was sent, so those files are stored.
    """

    def __init__(self, api_client, refused_upload, wait_for=3):
        import threading
        self._threading = threading
        self.refused_upload = refused_upload
        self.wait_for = wait_for  # other complete calls that must be in flight before the refusal
        self.entered = []
        self.entered_enough = threading.Event()
        self.release = threading.Event()
        self.initialized = []
        self.completed = []
        api_client.initialize_upload.side_effect = self._initialize
        api_client.complete_upload.side_effect = self._complete

    def _initialize(self, database_id, asset_id, upload_type, files):
        self.initialized.append([f["relativeKey"] for f in files])
        return {"uploadId": f"upload-{len(self.initialized)}", "files": [
            {"relativeKey": f["relativeKey"], "uploadIdS3": "s3", "partUploadUrls": []} for f in files]}

    def _complete(self, upload_id, database_id, asset_id, upload_type, files):
        if upload_id == self.refused_upload:
            assert self.entered_enough.wait(10)
            self._threading.Timer(0.3, self.release.set).start()
            raise PermissionDeniedError("denied")
        self.entered.append(upload_id)
        if len(self.entered) >= self.wait_for:
            self.entered_enough.set()
        assert self.release.wait(10)
        self.completed.append(upload_id)
        self.stored = getattr(self, "stored", 0) + len(files)
        return {"overallSuccess": True,
                "fileResults": [{"relativeKey": f["relativeKey"], "success": True} for f in files]}


def _ordered_initialize(manager, late_id=None):
    """Initialize sequences in id order, so upload-N maps to sequence N-1; `late_id` starts late."""
    real_initialize = manager._initialize_sequence
    started_late = []

    async def _initialize(sequence, *args):
        if sequence.sequence_id == late_id:
            await asyncio.sleep(1.5)
            started_late.append(sequence.sequence_id)
        else:
            await asyncio.sleep(0.05 * sequence.sequence_id)
        return await real_initialize(sequence, *args)

    manager._initialize_sequence = _initialize
    return started_late


class TestInFlightCompletes:
    """D1: a complete call already sent when another one fails with a global error still lands (#2924)."""

    def test_the_stored_count_includes_every_complete_call_already_sent(self):
        manager, api_client = _manager()
        manager._api_semaphore = asyncio.Semaphore(8)
        api = _InFlightApi(api_client, refused_upload="upload-2", wait_for=3)
        sequences = [_sequence(i, count=2, size=0) for i in range(5)]
        started_late = _ordered_initialize(manager, late_id=4)
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            with pytest.raises(PermissionDeniedError) as raised:
                asyncio.run(manager.upload_all_sequences(sequences, "db", "asset", "assetFile"))

        assert sorted(api.completed) == ["upload-1", "upload-3", "upload-4"]
        assert raised.value.json_fields["files_stored_before_error"] == 6
        assert started_late == [], "no new initialize may start after the error"
        assert len(api.initialized) == 4

    def test_a_later_global_error_does_not_replace_the_first(self):
        manager, api_client = _manager()
        manager._api_semaphore = asyncio.Semaphore(8)
        api = _InFlightApi(api_client, refused_upload="upload-1", wait_for=1)
        real_complete = api._complete

        def _complete(upload_id, *args):
            result = real_complete(upload_id, *args)
            if upload_id == "upload-2":
                raise TokenExpiredError("token expired")
            return result

        api_client.complete_upload.side_effect = _complete
        _ordered_initialize(manager)
        with pytest.raises(PermissionDeniedError) as raised:
            asyncio.run(manager.upload_all_sequences(
                [_sequence(0, size=0), _sequence(1, size=0)], "db", "asset", "assetFile"))
        assert raised.value.json_fields["files_stored_before_error"] == 0

    def test_file_upload_command_counts_the_completes_already_sent(self, monkeypatch,
                                                                   generic_command_mocks, tmp_path):
        for i in range(200):
            (tmp_path / f"f{i:03d}.txt").write_text("")
        with generic_command_mocks("file") as mocks:
            api_client = mocks["api_client"]
            api_client.get_database.return_value = {"databaseId": "db1", "restrictFileUploadsToExtensions": ""}
            api = _InFlightApi(api_client, refused_upload="upload-2", wait_for=1)
            error = _run_main(monkeypatch, ["file", "upload", "-d", "db1", "-a", "asset1",
                                            "--json-output", "--hide-progress", str(tmp_path)])
        body = json.loads(error.message)
        assert body["error_type"] == "PermissionDeniedError"
        assert api.stored >= 1  # the API semaphore lets one other complete call be in flight
        assert body["files_stored_before_error"] == api.stored

    def test_sync_push_command_counts_the_completes_already_sent(self, monkeypatch,
                                                                 generic_command_mocks, tmp_path):
        for i in range(200):
            (tmp_path / f"f{i:03d}.txt").write_text("")
        with generic_command_mocks("sync") as mocks:
            api_client = mocks["api_client"]
            api_client.get_database.return_value = {"databaseId": "db1", "restrictFileUploadsToExtensions": ""}
            api_client.list_asset_files.return_value = {"items": [], "NextToken": None}
            api = _InFlightApi(api_client, refused_upload="upload-2", wait_for=1)
            error = _run_main(monkeypatch, ["sync", "file", "push", str(tmp_path), "-d", "db1",
                                            "-a", "asset1", "--hide-progress", "--json-output"])
        body = json.loads(error.message)
        assert body["error_type"] == "PermissionDeniedError"
        assert api.stored >= 1  # the API semaphore lets one other complete call be in flight
        assert body["files_stored_before_error"] == api.stored
