"""How a resume reconciles with what S3 holds, and two runs of one session (#1528, D2).

A resume never trusts the local journal for parts: the server lists the parts S3 holds and the CLI sends
every part S3 lacks. A new upload holds the session lock from the moment its session exists, so a resume
started while it is still alive is refused instead of sending the same parts at the same time (on an
SSE-KMS bucket each re-sent part gets a new ETag, and the server then answers ``partsChanged``). A
``partsChanged`` answer is completed again after a wait.
"""

import uuid

import pytest

import vamscli.utils.upload_session_manager as manager
from vamscli.utils.exceptions import UploadJournalError, UploadSessionConflictError
from vamscli.utils.file_processor import FileInfo
from vamscli.utils.upload_journal import SessionLock, UploadJournal
from vamscli.utils.upload_session_manager import SessionUploader, UploadSessionOptions
from tests.upload_session_fakes import PART_SIZE, FakeProfileManager, FakeS3, FakeSessionApi


@pytest.fixture
def s3():
    server = FakeS3()
    server.start()
    yield server
    server.stop()


@pytest.fixture
def env(tmp_path, s3, monkeypatch):
    monkeypatch.setattr(manager, "PARTS_CHANGED_WAIT_SECONDS", 0.0)
    api = FakeSessionApi(s3)
    profile = FakeProfileManager(tmp_path / "profile")
    root = tmp_path / "data"
    root.mkdir()
    return api, profile, root


def _write(root, name, size, seed=3):
    path = root / name
    data = bytes((i * 11 + seed) % 251 for i in range(size))
    path.write_bytes(data)
    return data


def _uploader(api, profile):
    return SessionUploader(api, profile, UploadSessionOptions(parallel_uploads=4, retry_attempts=0))


def _file_id(key):
    return "F" + uuid.uuid5(uuid.NAMESPACE_URL, key).hex[:25].upper()


def _started_session(api, profile, root, s3, name, parts):
    """A session whose first run stopped early, as after a kill: returns the file's data."""
    data = _write(root, name, parts * PART_SIZE)
    s3.fail_after = 2
    first = _uploader(api, profile).upload_new([FileInfo(str(root / name), "/" + name)], "db1", "a1", root)
    assert first["resumable"] is True and api.status == "OPEN"
    s3.fail_after = None
    return data


def test_resume_sends_every_part_s3_lacks_even_when_the_journal_says_the_file_is_done(env, s3):
    api, profile, root = env
    data = _started_session(api, profile, root, s3, "big.bin", 144)
    fid = _file_id("/big.bin")
    # S3 holds parts 1..20 only: 21..144 were never acknowledged.
    s3.parts[fid] = {n: data[(n - 1) * PART_SIZE:n * PART_SIZE] for n in range(1, 21)}
    # The journal claims the file is uploaded; the server's part list must win.
    journal = UploadJournal.open_existing(profile.profile_dir, api.session_id)
    journal.record_file_state(fid, "/big.bin", "uploaded")
    journal.close()
    s3.attempts.clear()
    state = UploadJournal.load(profile.profile_dir, api.session_id)
    result = _uploader(api, profile).resume(state, root)
    assert result["overall_success"] is True, result
    assert sorted(n for f, n in s3.attempts if f == fid) == list(range(21, 145))
    assert api.assembled("/big.bin") == data and api.status == "COMPLETED"


def test_a_new_upload_holds_the_session_lock_so_a_second_run_is_refused(env, s3):
    api, profile, root = env
    _write(root, "big.bin", 6 * PART_SIZE)
    seen = []
    original = api.get_upload_session_part_urls

    def urls_while_running(session_id, file_id, selection):
        # A resume started now, from another process on this machine, must find the session locked.
        try:
            SessionLock(profile.profile_dir, session_id).acquire().release()
            seen.append("acquired")
        except UploadJournalError as error:
            seen.append(str(error))
        return original(session_id, file_id, selection)

    api.get_upload_session_part_urls = urls_while_running
    result = _uploader(api, profile).upload_new([FileInfo(str(root / "big.bin"), "/big.bin")], "db1", "a1", root)
    assert result["overall_success"] is True
    assert seen and all("Another vamscli process" in text for text in seen)
    # The lock is gone once the run ends.
    SessionLock(profile.profile_dir, api.session_id).acquire().release()


def test_the_lock_of_a_stopped_new_upload_is_released_so_resume_works(env, s3):
    api, profile, root = env
    data = _started_session(api, profile, root, s3, "big.bin", 8)
    state = UploadJournal.load(profile.profile_dir, api.session_id)
    result = _uploader(api, profile).resume(state, root)
    assert result["overall_success"] is True and api.assembled("/big.bin") == data


def _parts_changed(api, times):
    original = api.complete_upload_session_file
    calls = []

    def complete(session_id, file_id):
        calls.append(file_id)
        if len(calls) <= times:
            raise UploadSessionConflictError("partsChanged", status_code=409, body={
                "fileId": file_id, "state": "PENDING", "status": "partsChanged", "missingParts": 0,
                "message": "The file's parts changed while it was being completed"})
        return original(session_id, file_id)

    api.complete_upload_session_file = complete
    return calls


def test_parts_changed_is_completed_again_after_a_wait(env, s3):
    api, profile, root = env
    data = _write(root, "big.bin", 5 * PART_SIZE)
    calls = _parts_changed(api, 2)
    result = _uploader(api, profile).upload_new([FileInfo(str(root / "big.bin"), "/big.bin")], "db1", "a1", root)
    assert result["overall_success"] is True, result
    assert len(calls) == 3 and api.assembled("/big.bin") == data
    assert max(s3.stored.values()) == 1, "no part was sent again"


def test_parts_that_keep_changing_fail_the_file_and_keep_the_session_resumable(env, s3):
    api, profile, root = env
    _write(root, "big.bin", 5 * PART_SIZE)
    _parts_changed(api, 99)
    result = _uploader(api, profile).upload_new([FileInfo(str(root / "big.bin"), "/big.bin")], "db1", "a1", root)
    assert result["overall_success"] is False and result["resumable"] is True
    text = str(result)
    assert "kept changing" in text and "another upload" in text
    assert api.status == "OPEN"


def test_a_one_part_file_answered_parts_changed_in_a_batch_is_completed_on_its_own(env, s3):
    api, profile, root = env
    data = _write(root, "small.bin", 300)
    original = api.complete_upload_session_files

    def batch(session_id, file_ids):
        return {"files": [{"fileId": i, "state": "PENDING", "status": "partsChanged", "httpStatus": 409}
                          for i in file_ids]}

    api.complete_upload_session_files = batch
    result = _uploader(api, profile).upload_new([FileInfo(str(root / "small.bin"), "/small.bin")], "db1", "a1", root)
    api.complete_upload_session_files = original
    assert result["overall_success"] is True, result
    assert "complete-file" in api.calls and api.assembled("/small.bin") == data
