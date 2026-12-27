"""Continuing a session this machine has no saved state for, the journal lock, failure-text masking and
the closing-state reading of a session another client finished (#1528)."""

import os

import pytest

from tests.test_upload_sessions_resume import _infos, _uploader, _write, env, s3  # noqa: F401 (fixtures)
from tests.upload_session_fakes import FakeProfileManager
from vamscli.constants import FAILURE_CLASS_CHANGED_FILE
from vamscli.utils.exceptions import UploadJournalError, UploadSessionConflictError, UploadSessionError
from vamscli.utils.upload_journal import SessionLock, UploadJournal


def _start_and_stop(api, profile, root, names, after=3):
    """A first client that is killed after `after` parts."""
    s3 = api.s3
    s3.fail_after = after
    first = _uploader(api, profile).upload_new(_infos(root, names), "db1", "a1", root)
    assert first["resumable"] is True
    s3.fail_after = None
    return first


def _other_machine(tmp_path):
    return FakeProfileManager(tmp_path / "profile-other")


def test_a_session_without_saved_state_continues_from_a_root_and_sends_only_missing_parts(env, s3, tmp_path):
    api, profile, root = env
    data = _write(root, "big.bin", 20 * 1000)
    small = _write(root, "sub/small.bin", 1500, 5)
    _start_and_stop(api, profile, root, ["big.bin", "sub/small.bin"], after=5)
    stored_before = sum(len(p) for p in s3.parts.values())
    other = _other_machine(tmp_path)
    assert UploadJournal.list_states(other.profile_dir) == []

    result = _uploader(api, other).adopt(api.session_id, root)

    assert result["overall_success"] is True and result["adopted_session"] is True
    assert api.status == "COMPLETED"
    assert api.assembled("/big.bin") == data and api.assembled("/sub/small.bin") == small
    assert max(s3.stored.values()) == 1  # no part was sent twice
    assert stored_before < sum(len(p) for p in s3.parts.values())


def test_adopting_writes_a_journal_so_a_later_resume_needs_no_root(env, s3, tmp_path):
    api, profile, root = env
    _write(root, "a.bin", 12 * 1000)
    _start_and_stop(api, profile, root, ["a.bin"], after=2)
    other = _other_machine(tmp_path)
    s3.fail_after = 3  # the adopting client is cut off too
    again = _uploader(api, other).adopt(api.session_id, root)
    assert again["resumable"] is True
    state = UploadJournal.load(other.profile_dir, api.session_id)
    assert state.session["root"] == os.path.realpath(root)
    assert state.session["source"] == "upload-session resume (adopted)"
    s3.fail_after = None
    final = _uploader(api, other).resume(state)
    assert final["overall_success"] is True


def test_a_file_missing_under_the_root_stays_pending_and_is_reported(env, s3, tmp_path):
    api, profile, root = env
    _write(root, "a.bin", 3 * 1000)
    _write(root, "b.bin", 3 * 1000, 2)
    _start_and_stop(api, profile, root, ["a.bin", "b.bin"], after=0)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    _write(elsewhere, "a.bin", 3 * 1000)
    result = _uploader(api, _other_machine(tmp_path)).adopt(api.session_id, elsewhere)
    assert result["successful_files"] == 1 and result["resumable"] is True
    errors = {e["relative_key"]: e["error"] for e in result["sequence_results"][0]["failed_file_errors"]}
    assert "missing" in errors["/b.bin"]
    assert api.status == "OPEN"


def test_skip_missing_marks_the_file_skipped_and_the_session_completes(env, s3, tmp_path):
    api, profile, root = env
    _write(root, "a.bin", 3 * 1000)
    _write(root, "b.bin", 3 * 1000, 2)
    _start_and_stop(api, profile, root, ["a.bin", "b.bin"], after=0)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    _write(elsewhere, "a.bin", 3 * 1000)
    result = _uploader(api, _other_machine(tmp_path)).adopt(api.session_id, elsewhere, skip_missing=True)
    assert "skip" in api.calls
    assert api.status == "COMPLETED"
    assert result["successful_files"] == 1


def test_a_local_file_of_another_size_counts_as_changed_and_is_not_sent(env, s3, tmp_path):
    api, profile, root = env
    _write(root, "a.bin", 6 * 1000)
    _start_and_stop(api, profile, root, ["a.bin"], after=0)
    other_root = tmp_path / "other-root"
    other_root.mkdir()
    _write(other_root, "a.bin", 7 * 1000)
    result = _uploader(api, _other_machine(tmp_path)).adopt(api.session_id, other_root)
    assert result["failure_class"] == FAILURE_CLASS_CHANGED_FILE
    assert result["resumable"] is True
    assert not s3.stored


def test_a_session_of_another_asset_is_refused_before_any_state_is_written(env, s3, tmp_path):
    api, profile, root = env
    _write(root, "a.bin", 3 * 1000)
    _start_and_stop(api, profile, root, ["a.bin"], after=0)
    other = _other_machine(tmp_path)
    with pytest.raises(UploadJournalError):
        _uploader(api, other).adopt(api.session_id, root, expected=("db1", "another-asset"))
    assert UploadJournal.list_states(other.profile_dir) == []


def test_a_cancelled_session_cannot_be_adopted(env, s3, tmp_path):
    api, profile, root = env
    _write(root, "a.bin", 3 * 1000)
    _start_and_stop(api, profile, root, ["a.bin"], after=0)
    api.status = "CANCELLED"
    with pytest.raises(UploadSessionError):
        _uploader(api, _other_machine(tmp_path)).adopt(api.session_id, root)


def test_files_another_client_finished_count_as_uploaded_and_the_note_says_so(env, s3, tmp_path):
    import asyncio
    from vamscli.utils.upload_session_manager import _SessionFile
    from vamscli.utils.file_processor import FileInfo
    api, profile, root = env
    _write(root, "a.bin", 8 * 1000)
    _start_and_stop(api, profile, root, ["a.bin"], after=2)
    winner = _uploader(api, _other_machine(tmp_path)).adopt(api.session_id, root)
    assert winner["overall_success"] is True and api.status == "COMPLETED"
    # The loser's view: its file failed with S3's NoSuchUpload while the server says COMPLETED.
    for f in api.files.values():
        f["state"] = "DONE"
    loser = _uploader(api, profile)
    loser.session_id = api.session_id
    info = FileInfo(str(root / "a.bin"), "/a.bin", size=8 * 1000)
    mine = _SessionFile(info, "a.bin", 0)
    mine.fail("the upload of this file is no longer open")
    loser._session_closed_hint = True
    asyncio.run(loser._guarded(loser._reconcile_closed([mine])))
    assert mine.state == "uploaded" and mine.error is None
    result = loser._result([mine], {}, session_status="COMPLETED", resumable=False)
    assert result["overall_success"] is True
    assert result["session_note"] == "Another client finished this upload session."


def test_a_lock_refuses_a_second_process_and_a_dead_one_is_taken_over(tmp_path):
    first = SessionLock(tmp_path, "0f8fad5b-d9cb-469f-a165-70867728950e").acquire()
    with pytest.raises(UploadJournalError):
        SessionLock(tmp_path, "0f8fad5b-d9cb-469f-a165-70867728950e").acquire()
    first.release()
    SessionLock(tmp_path, "0f8fad5b-d9cb-469f-a165-70867728950e").acquire().release()
    # A lock whose process is gone is stale.
    stale = SessionLock(tmp_path, "0f8fad5b-d9cb-469f-a165-70867728950e")
    stale.path.write_text("99999999")
    stale.acquire().release()


def test_a_presigned_url_never_reaches_the_journal(tmp_path):
    header = {"session_id": "0f8fad5b-d9cb-469f-a165-70867728950e", "profile": "default", "user": "u",
              "api_base": "https://api.test", "database_id": "d", "asset_id": "a", "root": "/tmp",
              "created_at": "2026-12-27T00:00:00Z"}
    journal = UploadJournal.create(tmp_path, header)
    text = ("connection failed for https://bucket.s3.amazonaws.com/key?X-Amz-Signature=SECRETSIG"
            "&X-Amz-Credential=AKIDEXAMPLE%2F2026&X-Amz-Security-Token=TOKENVALUE")
    journal.record_file_state("F" * 26, "/a", "failed", text)
    journal.record_interrupted("network", text)
    journal.close()
    raw = open(journal.path).read()
    for secret in ("SECRETSIG", "AKIDEXAMPLE", "TOKENVALUE", "X-Amz-"):
        assert secret not in raw


def test_the_create_retries_once_with_a_new_request_id_when_the_old_one_is_used(env):
    api, profile, root = env
    _write(root, "a.bin", 1500)
    original = api.create_upload_session
    seen = []

    def create(database_id, asset_id, **kwargs):
        seen.append(kwargs.get("client_request_id"))
        if len(seen) == 1:
            raise UploadSessionConflictError("used", status_code=409, code="CLIENT_REQUEST_ID_USED")
        return original(database_id, asset_id, **kwargs)

    api.create_upload_session = create
    result = _uploader(api, profile).upload_new(_infos(root, ["a.bin"]), "db1", "a1", root)
    assert result["overall_success"] is True
    assert len(seen) == 2 and seen[0] != seen[1]
    assert UploadJournal.list_states(profile.profile_dir) == []


def test_a_request_id_conflict_is_a_clear_error(env):
    api, profile, root = env
    _write(root, "a.bin", 1500)

    def create(database_id, asset_id, **kwargs):
        raise UploadSessionConflictError("conflict", status_code=409, code="CLIENT_REQUEST_ID_CONFLICT")

    api.create_upload_session = create
    with pytest.raises(UploadSessionError) as caught:
        _uploader(api, profile).upload_new(_infos(root, ["a.bin"]), "db1", "a1", root)
    assert caught.value.code == "CLIENT_REQUEST_ID_CONFLICT"


def test_a_sign_in_failure_names_the_session_and_the_resume_command_even_without_progress_output(capsys):
    import click
    from vamscli.utils.exceptions import AuthenticationError
    from vamscli.utils.global_exceptions import _handle_global_error
    error = AuthenticationError("Authentication failed. Please run 'vamscli auth login' to re-authenticate.")
    error.json_fields = {"failure_class": "auth", "upload_session_id": "0f8fad5b-d9cb-469f-a165-70867728950e",
                         "resumable": True,
                         "resume_command": "vamscli upload-session resume 0f8fad5b-d9cb-469f-a165-70867728950e"}
    with pytest.raises(click.ClickException):
        _handle_global_error("Authentication Error", str(error), "Run 'vamscli auth login' to re-authenticate.",
                             exc=error)
    out = capsys.readouterr().out
    assert "0f8fad5b-d9cb-469f-a165-70867728950e is still open" in out
    assert "continue with: vamscli upload-session resume 0f8fad5b" in out
