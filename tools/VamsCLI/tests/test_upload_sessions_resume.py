"""End-to-end tests of the resumable upload engine against a fake API and a fake S3 endpoint (#1528, S4).

The kill-and-resume cases stop an upload by making the part endpoint fail, then resume the session from
its journal with a new uploader, as a new process would. Every part that was stored once must never be
sent again.
"""

import sys
from unittest.mock import patch

import pytest

from vamscli.constants import (
    FAILURE_CLASS_AUTH, FAILURE_CLASS_CHANGED_FILE, FAILURE_CLASS_EXPIRED, FAILURE_CLASS_NETWORK,
)
from vamscli.utils.exceptions import (
    AuthenticationError, UploadJournalError, UploadSessionError, UploadSessionExpiredError,
    UploadSessionNotFoundError,
)
from vamscli.utils.file_processor import FileInfo
from vamscli.utils.upload_journal import UploadJournal
from vamscli.utils.upload_session_manager import SessionUploader, UploadSessionOptions
from tests.upload_session_fakes import FakeProfileManager, FakeS3, FakeSessionApi


@pytest.fixture
def s3():
    server = FakeS3()
    server.start()
    yield server
    server.stop()


@pytest.fixture
def env(tmp_path, s3):
    api = FakeSessionApi(s3)
    profile = FakeProfileManager(tmp_path / "profile")
    root = tmp_path / "data"
    root.mkdir()
    return api, profile, root


def _write(root, name, size, seed=1):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    data = bytes((i * 7 + seed) % 251 for i in range(size))
    path.write_bytes(data)
    return data


def _uploader(api, profile, **kwargs):
    options = UploadSessionOptions(parallel_uploads=4, retry_attempts=0, **kwargs)
    return SessionUploader(api, profile, options)


def _infos(root, names):
    return [FileInfo(str(root / n), "/" + n) for n in names]


def test_a_new_upload_stores_every_file_and_completes_the_session(env):
    api, profile, root = env
    expected = {"a.bin": _write(root, "a.bin", 4500), "dir/b.bin": _write(root, "dir/b.bin", 1000, 2),
                "empty.txt": _write(root, "empty.txt", 0)}
    result = _uploader(api, profile).upload_new(_infos(root, expected), "db1", "a1", root)
    assert result["overall_success"] is True
    assert result["successful_files"] == 3 and result["failed_files"] == 0
    assert result["upload_session_id"] == api.session_id
    assert result["resumable"] is False
    assert api.status == "COMPLETED"
    assert api.assembled("/a.bin") == expected["a.bin"]
    assert api.assembled("/dir/b.bin") == expected["dir/b.bin"]
    # The journal of a finished session is removed.
    assert UploadJournal.list_states(profile.profile_dir) == []


def test_many_small_files_use_one_url_call_and_one_complete_call_per_group(env):
    api, profile, root = env
    names = [f"small/f{i:03}.bin" for i in range(150)]
    for i, name in enumerate(names):
        _write(root, name, 300, i)
    result = _uploader(api, profile).upload_new(_infos(root, names), "db1", "a1", root)
    assert result["overall_success"] is True and result["successful_files"] == 150
    assert api.calls.count("register") == 2          # 100 files a call
    assert api.calls.count("urls-many") == 2         # one call per group of 100
    assert api.calls.count("complete-files") == 2
    assert "urls" not in api.calls and "complete-file" not in api.calls


def test_kill_and_resume_three_times_sends_each_part_once(env, s3):
    api, profile, root = env
    data = _write(root, "big.bin", 20 * 1000)          # 20 parts
    small = _write(root, "small.bin", 1500, 5)
    names = ["big.bin", "small.bin"]

    # Run 1: the connection dies after 5 parts.
    s3.fail_after = 5
    first = _uploader(api, profile).upload_new(_infos(root, names), "db1", "a1", root)
    assert first["overall_success"] is False and first["resumable"] is True
    assert first["failure_class"] == FAILURE_CLASS_NETWORK
    assert "upload-session resume " + api.session_id in first["resume_command"]
    assert api.status == "OPEN"
    stored_after_first = sum(len(p) for p in s3.parts.values())

    # Runs 2 and 3: each is a new uploader reading the journal, and each is killed again.
    for allowed in (stored_after_first + 6, stored_after_first + 12):
        s3._success = 0
        s3.fail_after = allowed - sum(len(p) for p in s3.parts.values())
        state = UploadJournal.load(profile.profile_dir, api.session_id)
        again = _uploader(api, profile).resume(state, root)
        assert again["overall_success"] is False and again["resumable"] is True

    # Run 4: the network is back.
    s3.fail_after = None
    state = UploadJournal.load(profile.profile_dir, api.session_id)
    final = _uploader(api, profile).resume(state, root)
    assert final["overall_success"] is True, final
    assert api.status == "COMPLETED"
    assert api.assembled("/big.bin") == data
    assert api.assembled("/small.bin") == small
    # A part that was stored was never stored (sent successfully) twice.
    assert max(s3.stored.values()) == 1
    assert len(s3.stored) == 22  # 20 parts of big.bin and 2 of small.bin
    assert UploadJournal.list_states(profile.profile_dir) == []


def test_resume_asks_the_server_which_parts_are_missing(env, s3):
    api, profile, root = env
    _write(root, "big.bin", 10 * 1000)
    s3.fail_after = 4
    _uploader(api, profile).upload_new(_infos(root, ["big.bin"]), "db1", "a1", root)
    s3.fail_after = None
    state = UploadJournal.load(profile.profile_dir, api.session_id)
    present = len(s3.parts["F" + __import__("uuid").uuid5(__import__("uuid").NAMESPACE_URL, "/big.bin").hex[:25].upper()])
    s3.attempts.clear()
    api.calls.clear()
    _uploader(api, profile).resume(state, root)
    assert len(s3.attempts) == 10 - present
    assert "urls-many" in api.calls and "urls" not in api.calls and api.calls.count("register") == 0


def _queue_one_part_files(api, profile):
    """Files over 500 bytes complete through the server's queue, as files over 1 GiB do on a real stack
    (the limit a resume reads is the one the profile stored from the server)."""
    api.sync_max_bytes = 500
    api.limits["syncFileCompleteMaxBytes"] = 500
    profile.limits = dict(api.limits)


def test_a_resumed_one_part_file_completed_by_the_queue_resends_its_missing_part(env, s3):
    # ST-1: a one-part file over the synchronous completion size whose part never reached S3. The queue
    # answers 202 before it lists the parts and then leaves the file PENDING, so completing it blind loops on
    # every resume. The resume must ask which part is missing and send it first.
    api, profile, root = env
    _queue_one_part_files(api, profile)
    data = _write(root, "one/big.bin", 900)
    s3.fail_after = 0
    first = _uploader(api, profile, completion_timeout=3).upload_new(_infos(root, ["one/big.bin"]), "db1", "a1", root)
    assert first["resumable"] is True
    s3.fail_after = None
    state = UploadJournal.load(profile.profile_dir, api.session_id)
    api.calls.clear()
    s3.attempts.clear()
    result = _uploader(api, profile, completion_timeout=3).resume(state, root)
    assert result["overall_success"] is True, result
    assert len(s3.attempts) == 1                          # the missing part was sent
    assert api.calls.index("urls-many") < api.calls.index("queued-complete")
    assert api.assembled("/one/big.bin") == data
    assert api.status == "COMPLETED"


def test_a_resumed_one_part_file_whose_part_is_stored_is_completed_without_sending_it(env, s3):
    api, profile, root = env
    _queue_one_part_files(api, profile)
    _write(root, "one/big.bin", 900)
    api.raise_on["complete-files"] = UploadSessionError("stopped", status_code=503)
    first = _uploader(api, profile, completion_timeout=3).upload_new(_infos(root, ["one/big.bin"]), "db1", "a1", root)
    assert first["overall_success"] is False
    del api.raise_on["complete-files"]
    state = UploadJournal.load(profile.profile_dir, api.session_id)
    s3.attempts.clear()
    result = _uploader(api, profile, completion_timeout=3).resume(state, root)
    assert result["overall_success"] is True, result
    assert s3.attempts == []                              # the stored part is not sent again
    assert api.status == "COMPLETED"


def test_a_file_the_killed_run_stored_after_the_resume_listed_it_counts_as_uploaded(env, s3):
    # ST-4: the killed run's last file complete lands on the server after the resume read the file list. The
    # several-files part request answers the file with error "state" and the one-file route with 409 and the
    # file's state (DONE). The file is stored: the resume counts it as uploaded and completes the session.
    api, profile, root = env
    names = ["race/m1.bin", "race/m2.bin"]
    for i, name in enumerate(names):
        _write(root, name, 3500, i)                       # 4 parts each
    s3.fail_after = 6                                     # 2 parts of one file are missing
    first = _uploader(api, profile).upload_new(_infos(root, names), "db1", "a1", root)
    assert first["resumable"] is True
    s3.fail_after = None
    raced = next(fid for fid, f in api.files.items() if len(s3.parts.get(fid, {})) < f["partCount"])
    for n in range(1, 5):                                 # the other run stored the rest of the file
        s3.parts.setdefault(raced, {})[n] = b"x"
    api.stored_by_other_run.add(raced)
    state = UploadJournal.load(profile.profile_dir, api.session_id)
    result = _uploader(api, profile).resume(state, root)
    assert result["overall_success"] is True, result
    assert result["failed_files"] == 0
    assert api.status == "COMPLETED"


def test_skip_missing_applies_to_a_resume_with_saved_state(env, s3):
    # ST-2: with saved state, a file deleted from this machine was failed as changed and the session stayed
    # OPEN whatever --skip-missing said. With the flag it is skipped in the session, which then completes.
    api, profile, root = env
    _write(root, "keep.bin", 3500, 1)
    _write(root, "gone.bin", 3500, 2)
    s3.fail_after = 0
    first = _uploader(api, profile).upload_new(_infos(root, ["keep.bin", "gone.bin"]), "db1", "a1", root)
    assert first["resumable"] is True
    s3.fail_after = None
    (root / "gone.bin").unlink()
    state = UploadJournal.load(profile.profile_dir, api.session_id)
    without = _uploader(api, profile).resume(state, root)
    assert without["session_status"] == "OPEN" and "skip" not in api.calls
    state = UploadJournal.load(profile.profile_dir, api.session_id)
    result = _uploader(api, profile).resume(state, root, skip_missing=True)
    assert api.calls.count("skip") == 1
    assert api.status == "COMPLETED"
    assert result["session_status"] != "OPEN"
    assert api.assembled("/keep.bin") == (root / "keep.bin").read_bytes()


def test_an_expired_sign_in_saves_state_and_carries_the_auth_failure_class(env):
    api, profile, root = env
    _write(root, "a.bin", 2500)
    api.raise_on["urls"] = AuthenticationError("Authentication failed. Please run 'vamscli auth login'.")
    with pytest.raises(AuthenticationError) as caught:
        _uploader(api, profile).upload_new(_infos(root, ["a.bin"]), "db1", "a1", root)
    fields = caught.value.json_fields
    assert fields["failure_class"] == FAILURE_CLASS_AUTH
    assert fields["resumable"] is True and fields["upload_session_id"] == api.session_id
    assert fields["resume_command"] == f"vamscli upload-session resume {api.session_id}"
    state = UploadJournal.load(profile.profile_dir, api.session_id)
    assert state.is_open and state.interrupted["failure_class"] == FAILURE_CLASS_AUTH
    # After signing in again the same session resumes and completes.
    del api.raise_on["urls"]
    result = _uploader(api, profile).resume(state, root)
    assert result["overall_success"] is True


def test_an_expired_session_raises_and_is_not_resumable(env):
    api, profile, root = env
    _write(root, "a.bin", 2500)
    api.raise_on["urls"] = UploadSessionExpiredError("expired", status_code=410, code="SESSION_EXPIRED")
    with pytest.raises(UploadSessionExpiredError) as caught:
        _uploader(api, profile).upload_new(_infos(root, ["a.bin"]), "db1", "a1", root)
    assert caught.value.json_fields["failure_class"] == FAILURE_CLASS_EXPIRED
    assert caught.value.json_fields["resumable"] is False
    assert "resume_command" not in caught.value.json_fields


def test_a_changed_file_fails_with_its_class_and_leaves_the_session_open(env, s3):
    api, profile, root = env
    _write(root, "a.bin", 5000)
    _write(root, "b.bin", 1000, 3)
    s3.fail_after = 0
    first = _uploader(api, profile).upload_new(_infos(root, ["a.bin", "b.bin"]), "db1", "a1", root)
    assert first["resumable"] is True
    _write(root, "a.bin", 5200)                         # a changed after registration
    s3.fail_after = None
    state = UploadJournal.load(profile.profile_dir, api.session_id)
    result = _uploader(api, profile).resume(state, root)
    assert result["overall_success"] is False
    assert result["failure_class"] == FAILURE_CLASS_CHANGED_FILE
    assert result["resumable"] is True
    errors = {e["relative_key"]: e["error"] for e in result["sequence_results"][0]["failed_file_errors"]}
    assert "changed" in errors["/a.bin"]
    assert result["successful_files"] == 1              # b.bin went through


def test_restart_changed_uploads_the_new_content_in_a_new_session(env, s3):
    api, profile, root = env
    _write(root, "a.bin", 5000)
    s3.fail_after = 0
    _uploader(api, profile).upload_new(_infos(root, ["a.bin"]), "db1", "a1", root)
    first_id = api.session_id
    new_data = _write(root, "a.bin", 3000, 9)
    s3.fail_after = None
    state = UploadJournal.load(profile.profile_dir, first_id)
    # The fake API serves one session id; the restart creates "another" with the same fake.
    result = _uploader(api, profile, restart_changed=True).resume(state, root)
    assert "skip" in api.calls
    assert result["successful_files"] == 1 and result["overall_success"] is True
    assert api.assembled("/a.bin") == new_data


def test_an_expired_part_url_is_fetched_again(env, s3):
    api, profile, root = env
    data = _write(root, "a.bin", 3000)
    s3.expire_first_n = 1
    result = _uploader(api, profile).upload_new(_infos(root, ["a.bin"]), "db1", "a1", root)
    assert result["overall_success"] is True
    assert api.assembled("/a.bin") == data
    assert api.calls.count("urls") >= 2                 # the refresh asked for the part again


def test_a_file_the_session_cannot_hold_is_reported_and_the_rest_complete(env):
    api, profile, root = env
    _write(root, "ok.bin", 1200)
    _write(root, "huge.bin", 2500)
    api.limits["maxPartsPerFile"] = 2                   # huge.bin needs 3 parts
    result = _uploader(api, profile).upload_new(_infos(root, ["ok.bin", "huge.bin"]), "db1", "a1", root)
    assert result["successful_files"] == 1 and result["failed_files"] == 1
    reasons = {e["relative_key"]: e["error"] for e in result["sequence_results"][0]["failed_file_errors"]}
    assert "3 parts" in reasons["/huge.bin"]
    assert api.status == "COMPLETED"                    # nothing resumable remains for a refused file


def _sha256_b64(data):
    import base64
    import hashlib
    return base64.b64encode(hashlib.sha256(data).digest()).decode()


def test_a_checksum_session_hashes_each_part_before_its_url_and_sends_the_exact_header(env, s3):
    api, profile, root = env
    data = _write(root, "a.bin", 12 * 1000)               # 12 parts
    api.limits["maxUrlsPerCall"] = 5
    result = _uploader(api, profile, verify=True).upload_new(_infos(root, ["a.bin"]), "db1", "a1", root)
    assert result["overall_success"] is True
    assert api.create_args["checksum_algorithm"] == "SHA-256"
    assert api.assembled("/a.bin") == data
    # Hashed lazily, a batch at a time: three URL calls of 5, 5 and 2 checksums.
    sizes = [len(s["partChecksums"]) for s in api.selections]
    assert sizes == [5, 5, 2]
    first = api.selections[0]["partChecksums"]
    assert first["1"] == _sha256_b64(data[:1000])
    # Every PUT carries the matching header with exactly that value and no SDK algorithm header.
    assert len(s3.headers_seen) == 12
    for headers, (_file, number) in zip(s3.headers_seen, s3.attempts):
        lower = {k.lower(): v for k, v in headers.items()}
        assert lower["x-amz-checksum-sha256"] == _sha256_b64(data[(number - 1) * 1000:number * 1000])
        assert "x-amz-sdk-checksum-algorithm" not in lower


def test_a_wrong_checksum_is_refused_and_the_file_fails(env, s3):
    api, profile, root = env
    _write(root, "a.bin", 2500)
    with patch("vamscli.utils.upload_session_manager.hash_part_sync", return_value=_sha256_b64(b"other")):
        result = _uploader(api, profile, verify=True).upload_new(_infos(root, ["a.bin"]), "db1", "a1", root)
    assert result["overall_success"] is False
    assert not s3.parts                                    # S3 stored nothing: BadDigest on every part


def test_a_session_request_without_checksums_is_refused_by_the_api(env):
    api, profile, root = env
    api.checksum = "SHA-256"
    api.files["F" * 26] = {"fileId": "F" * 26, "relativeKey": "/x", "sizeBytes": 10, "partCount": 1,
                           "partSizeBytes": 1000, "state": "PENDING"}
    with pytest.raises(UploadSessionError) as caught:
        api.get_upload_session_part_urls(api.session_id, "F" * 26, {"fromPart": 1, "count": 1})
    assert caught.value.code == "PART_CHECKSUM_REQUIRED"


def test_resume_hashes_the_missing_parts_again_from_the_local_file(env, s3):
    api, profile, root = env
    data = _write(root, "a.bin", 10 * 1000)
    s3.fail_after = 4
    first = _uploader(api, profile, verify=True).upload_new(_infos(root, ["a.bin"]), "db1", "a1", root)
    assert first["resumable"] is True
    s3.fail_after = None
    s3.headers_seen.clear()
    api.selections.clear()
    state = UploadJournal.load(profile.profile_dir, api.session_id)
    final = _uploader(api, profile).resume(state, root)
    assert final["overall_success"] is True
    assert api.assembled("/a.bin") == data
    # Missing mode answered checksumNeeded, so the next request names the parts and carries their checksums.
    assert api.selections[0]["files"][0].get("missing") is True
    asked = [e for sel in api.selections for e in sel.get("files", []) if "partNumbers" in e]
    assert asked and all(set(s["partChecksums"]) == {str(n) for n in s["partNumbers"]} for s in asked)
    for number_text, value in asked[0]["partChecksums"].items():
        number = int(number_text)
        assert value == _sha256_b64(data[(number - 1) * 1000:number * 1000])


def test_many_small_files_send_their_checksums_in_the_group_request(env, s3):
    api, profile, root = env
    names = [f"s/f{i}.bin" for i in range(5)]
    for i, name in enumerate(names):
        _write(root, name, 300, i)
    result = _uploader(api, profile, verify=True).upload_new(_infos(root, names), "db1", "a1", root)
    assert result["overall_success"] is True
    group = api.selections[0]["files"]
    assert len(group) == 5 and all(set(e["partChecksums"]) == {"1"} for e in group)


def test_crc32c_needs_the_optional_package_and_says_so(env):
    api, profile, root = env
    _write(root, "a.bin", 1500)
    with patch.dict(sys.modules, {"crc32c": None}):
        with pytest.raises(UploadSessionError, match="crc32c"):
            _uploader(api, profile, verify_algorithm="CRC32C").upload_new(
                _infos(root, ["a.bin"]), "db1", "a1", root)
    assert api.calls == []                                 # refused before any session was created


def test_crc32c_session_sends_the_crc32c_header(env, s3):
    import types
    import zlib
    api, profile, root = env
    data = _write(root, "a.bin", 2500)
    fake = types.SimpleNamespace(crc32c=lambda chunk, value=0: zlib.crc32(chunk, value))
    with patch.dict(sys.modules, {"crc32c": fake}):
        result = _uploader(api, profile, verify_algorithm="CRC32C").upload_new(
            _infos(root, ["a.bin"]), "db1", "a1", root)
    assert result["overall_success"] is True
    assert api.create_args["checksum_algorithm"] == "CRC32C"
    assert api.assembled("/a.bin") == data
    assert all("x-amz-checksum-crc32c" in {k.lower() for k in h} for h in s3.headers_seen)


def test_verify_on_a_session_without_checksums_is_refused_on_resume(env, s3):
    api, profile, root = env
    _write(root, "a.bin", 3000)
    s3.fail_after = 0
    _uploader(api, profile).upload_new(_infos(root, ["a.bin"]), "db1", "a1", root)
    state = UploadJournal.load(profile.profile_dir, api.session_id)
    with pytest.raises(UploadSessionError, match="--verify"):
        _uploader(api, profile, verify=True).resume(state, root)


def test_a_journal_of_another_profile_is_refused(env, s3, tmp_path):
    api, profile, root = env
    _write(root, "a.bin", 3000)
    s3.fail_after = 0
    _uploader(api, profile).upload_new(_infos(root, ["a.bin"]), "db1", "a1", root)
    state = UploadJournal.load(profile.profile_dir, api.session_id)
    other = FakeProfileManager(profile.profile_dir, name="other")
    with pytest.raises(UploadJournalError, match="profile"):
        _uploader(api, other).resume(state, root)


def test_a_path_in_the_journal_cannot_leave_the_root(env, s3, tmp_path):
    api, profile, root = env
    _write(root, "a.bin", 3000)
    s3.fail_after = 0
    _uploader(api, profile).upload_new(_infos(root, ["a.bin"]), "db1", "a1", root)
    outside = tmp_path / "secret.txt"
    outside.write_text("do not upload")
    path = UploadJournal.load(profile.profile_dir, api.session_id).path
    text = path.read_text().replace('"local":"a.bin"', '"local":"../secret.txt"')
    path.write_text(text)
    s3.fail_after = None
    state = UploadJournal.load(profile.profile_dir, api.session_id)
    result = _uploader(api, profile).resume(state, root)
    assert result["overall_success"] is False
    assert not any(b"do not upload" in part for parts in s3.parts.values() for part in parts.values())


def test_resuming_2000_small_files_uses_batched_calls_not_one_call_per_file(env, s3):
    api, profile, root = env
    names = [f"many/f{i:04}.bin" for i in range(2000)]
    for i, name in enumerate(names):
        _write(root, name, 100, i % 200)
    # First run is stopped before any part goes out, so every file is registered and nothing is stored.
    s3.fail_after = 0
    first = _uploader(api, profile).upload_new(_infos(root, names), "db1", "a1", root)
    assert first["resumable"] is True
    s3.fail_after = None
    state = UploadJournal.load(profile.profile_dir, api.session_id)
    api.calls.clear()
    result = _uploader(api, profile).resume(state, root)
    assert result["overall_success"] is True, result
    assert "urls" not in api.calls and "complete-file" not in api.calls
    # One 100-file call per group for the completion check, the URLs and the final completion.
    assert api.calls.count("urls-many") <= 20
    assert api.calls.count("complete-files") <= 40
    assert len(api.calls) < 100


def test_a_transient_500_from_the_session_api_is_retried_with_backoff(env):
    from vamscli.utils.exceptions import UploadSessionError
    api, profile, root = env
    _write(root, "a.bin", 500)
    real = api.register_upload_session_files
    seen = {"n": 0}

    def flaky(session_id, files):
        seen["n"] += 1
        if seen["n"] <= 2:
            raise UploadSessionError("Server error (500)", status_code=500)
        return real(session_id, files)

    api.register_upload_session_files = flaky
    with patch("vamscli.utils.upload_session_manager.asyncio.sleep", new=_instant_sleep):
        result = _uploader(api, profile).upload_new(_infos(root, ["a.bin"]), "db1", "a1", root)
    assert result["overall_success"] is True and seen["n"] == 3


def test_a_final_4xx_from_the_session_api_is_not_retried(env):
    from vamscli.utils.exceptions import UploadSessionError
    api, profile, root = env
    _write(root, "a.bin", 500)
    seen = {"n": 0}

    def refuse(session_id, files):
        seen["n"] += 1
        raise UploadSessionError("Invalid request (400)", status_code=400)

    api.register_upload_session_files = refuse
    try:
        _uploader(api, profile).upload_new(_infos(root, ["a.bin"]), "db1", "a1", root)
    except Exception:
        pass
    assert seen["n"] == 1


async def _instant_sleep(_seconds):
    return None


def test_resuming_multi_part_files_uses_the_several_files_missing_route(env, s3):
    api, profile, root = env
    names = [f"mix/m{i:04}.bin" for i in range(400)] + [f"mix/s{i:04}.bin" for i in range(1600)]
    for i, name in enumerate(names):
        _write(root, name, 3500 if name.startswith("mix/m") else 100, i % 200)   # 4 parts vs 1 part
    s3.fail_after = 0
    first = _uploader(api, profile).upload_new(_infos(root, names), "db1", "a1", root)
    assert first["resumable"] is True
    s3.fail_after = None
    state = UploadJournal.load(profile.profile_dir, api.session_id)
    api.calls.clear()
    result = _uploader(api, profile).resume(state, root)
    assert result["overall_success"] is True, result
    assert "urls" not in api.calls                       # no single-file missing-mode calls
    assert api.calls.count("urls-many") <= 20
    assert api.calls.count("complete-file") == 400       # one completion per multi-part file
    assert len(api.calls) < 600


def test_resume_follows_the_per_file_next_token_when_over_25_parts_are_missing(env, s3):
    api, profile, root = env
    data = _write(root, "wide.bin", 60 * 1000)           # 60 parts
    s3.fail_after = 0
    _uploader(api, profile).upload_new(_infos(root, ["wide.bin"]), "db1", "a1", root)
    s3.fail_after = None
    state = UploadJournal.load(profile.profile_dir, api.session_id)
    api.calls.clear()
    api.selections.clear()
    result = _uploader(api, profile).resume(state, root)
    assert result["overall_success"] is True
    assert api.assembled("/wide.bin") == data
    assert "urls" not in api.calls
    entries = [e for sel in api.selections for e in sel["files"]]
    assert len(entries) == 3 and entries[0].get("nextToken") is None and entries[1]["nextToken"] and entries[2]["nextToken"]


# SYNC-L2: the summary reports the server's real session status, not OPEN, after the asset was removed.

def _not_open_error():
    return UploadSessionError("The upload session is not open", status_code=409, code="SESSION_NOT_OPEN")


def test_a_session_cancelled_by_cancellation_is_reported_with_its_status_and_reason(env):
    api, profile, root = env
    _write(root, "a.bin", 2500)
    api.status = "CANCELLED"
    api.cancelled_reason = "userCancelled"
    api.raise_on["urls"] = _not_open_error()
    result = _uploader(api, profile).upload_new(_infos(root, ["a.bin"]), "db1", "a1", root)
    assert result["session_status"] == "CANCELLED"
    assert result["session_status_reason"] == "userCancelled"
    assert result["resumable"] is False and "resume_command" not in result
    assert result["overall_success"] is False and result["failed_files"] == 1
    assert api.calls.count("get") == 1                  # the session is read once
    assert UploadJournal.list_states(profile.profile_dir) == []


def test_a_session_that_can_no_longer_be_found_reads_not_found(env):
    api, profile, root = env
    _write(root, "a.bin", 2500)
    api.raise_on["urls"] = UploadSessionNotFoundError("gone", status_code=404)
    api.raise_on["get"] = UploadSessionNotFoundError("gone", status_code=404)  # the head reads 404 as well
    result = _uploader(api, profile).upload_new(_infos(root, ["a.bin"]), "db1", "a1", root)
    assert result["session_status"] == "NOT_FOUND"
    assert result["session_status_reason"] == "sessionNotFound"
    assert result["resumable"] is False


def test_an_open_session_with_a_failed_file_still_reads_open(env, s3):
    api, profile, root = env
    _write(root, "a.bin", 5000)
    s3.fail_after = 0
    result = _uploader(api, profile).upload_new(_infos(root, ["a.bin"]), "db1", "a1", root)
    assert result["session_status"] == "OPEN" and result["resumable"] is True
    assert "session_status_reason" not in result


def test_the_summary_text_names_the_status_and_reason():
    from vamscli.utils.upload_session_cli import format_resume_lines
    lines = format_resume_lines({"upload_session_id": "s1", "session_status": "CANCELLED",
                                 "session_status_reason": "userCancelled", "resumable": False})
    assert any("s1 is CANCELLED (reason: userCancelled)" in line for line in lines)
    gone = format_resume_lines({"upload_session_id": "s1", "session_status": "NOT_FOUND",
                                "session_status_reason": "sessionNotFound", "resumable": False})
    assert any("s1 was not found" in line and "archived or deleted" in line for line in gone)
    assert format_resume_lines({"upload_session_id": "s1", "session_status": "COMPLETED"}) == []


def test_a_file_in_a_folder_named_like_system_data_is_an_ordinary_file(env):
    """#1528: inside an asset any folder name is asset data; the result carries no notices."""
    api, profile, root = env
    _write(root, "src/pipeline/run.py", 100)
    _write(root, "src/main.py", 100, 2)
    result = _uploader(api, profile).upload_new(_infos(root, ["src/pipeline/run.py", "src/main.py"]), "db1", "a1", root)
    assert result["overall_success"] is True
    assert "notices" not in result
