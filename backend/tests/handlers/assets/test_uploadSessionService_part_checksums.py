# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Checksum sessions: the part URL request carries each part's checksum and the URL signs it (#2926, S2-D1)."""

import base64
import hashlib
import os
from urllib.parse import parse_qs, urlparse

import pytest
from moto import mock_aws

os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "test-s3-buckets-table")
os.environ.setdefault("ASSET_UPLOAD_TABLE_NAME", "test-asset-upload-table")

from backend.backend.handlers.assets import uploadSessionService as svc  # noqa: E402
from backend.tests.uploadSessionHarness import SessionEnv, small_file  # noqa: E402

MIB = 1024 * 1024
us = svc.us


@pytest.fixture
def env(monkeypatch):
    with mock_aws():
        yield SessionEnv(svc, monkeypatch)


def _sha(data: bytes) -> str:
    return base64.b64encode(hashlib.sha256(data).digest()).decode()


def _setup(env, algorithm="SHA-256", size=12 * MIB):
    extra = {"checksumAlgorithm": algorithm} if algorithm else {}
    sid = env.create(partSizeBytes=5 * MIB, **extra)
    fid = env.register(sid, [small_file("a.bin", size)])[0]["fileId"]
    return sid, fid


def _urls(env, sid, fid, body):
    return env.call("POST", f"/uploads/sessions/{sid}/files/{fid}/parts/urls", body)


def _signed(url):
    return parse_qs(urlparse(url).query)["X-Amz-SignedHeaders"][0].split(";")


GOOD = _sha(b"part")


@pytest.mark.unit
class TestChecksumPartUrls:
    def test_a_checksum_session_signs_the_checksum_header(self, env):
        sid, fid = _setup(env)
        status, body, _ = _urls(env, sid, fid, {"partNumbers": [1, 2], "partChecksums": {"1": GOOD, "2": GOOD}})
        assert status == 200
        for row in body["urls"]:
            assert "x-amz-checksum-sha256" in _signed(row["url"])

    def test_the_signature_depends_on_the_checksum_value(self, env):
        sid, fid = _setup(env)
        first = _urls(env, sid, fid, {"partNumbers": [1], "partChecksums": {"1": _sha(b"a")}})[1]["urls"][0]["url"]
        second = _urls(env, sid, fid, {"partNumbers": [1], "partChecksums": {"1": _sha(b"b")}})[1]["urls"][0]["url"]
        sig = lambda u: parse_qs(urlparse(u).query)["X-Amz-Signature"][0]  # noqa: E731
        assert sig(first) != sig(second)

    def test_a_crc32c_session_signs_the_crc32c_header(self, env):
        sid, fid = _setup(env, algorithm="CRC32C")
        crc = base64.b64encode(b"\x01\x02\x03\x04").decode()
        status, body, _ = _urls(env, sid, fid, {"partNumbers": [1], "partChecksums": {"1": crc}})
        assert status == 200
        assert "x-amz-checksum-crc32c" in _signed(body["urls"][0]["url"])

    def test_a_plain_session_does_not_sign_a_checksum_header(self, env):
        sid, fid = _setup(env, algorithm=None)
        status, body, _ = _urls(env, sid, fid, {"partNumbers": [1], "partChecksums": {"1": GOOD}})
        assert status == 200
        assert not [h for h in _signed(body["urls"][0]["url"]) if h.startswith("x-amz-checksum")]
        assert "x-amz-sdk-checksum-algorithm" not in _signed(body["urls"][0]["url"])

    def test_a_missing_part_checksum_is_refused_with_400(self, env):
        sid, fid = _setup(env)
        status, body, _ = _urls(env, sid, fid, {"partNumbers": [1, 2], "partChecksums": {"1": GOOD}})
        assert status == 400 and body["code"] == "PART_CHECKSUM_REQUIRED"
        assert _urls(env, sid, fid, {"partNumbers": [1]})[0] == 400
        assert env.multipart_uploads() == []

    @pytest.mark.parametrize("bad", ["", "not base64!", "AAAA", GOOD[:-2], GOOD + "A", GOOD.replace("=", ""),
                                     base64.b64encode(b"x" * 33).decode()])
    def test_a_malformed_checksum_is_refused_with_400(self, env, bad):
        sid, fid = _setup(env)
        status, body, _ = _urls(env, sid, fid, {"partNumbers": [1], "partChecksums": {"1": bad}})
        assert status == 400
        assert env.multipart_uploads() == []

    def test_a_sha256_value_is_refused_in_a_crc32c_session(self, env):
        sid, fid = _setup(env, algorithm="CRC32C")
        assert _urls(env, sid, fid, {"partNumbers": [1], "partChecksums": {"1": GOOD}})[0] == 400

    def test_a_bad_part_number_key_is_refused(self, env):
        sid, fid = _setup(env)
        assert _urls(env, sid, fid, {"partNumbers": [1], "partChecksums": {"x": GOOD}})[0] == 400
        assert _urls(env, sid, fid, {"partNumbers": [1], "partChecksums": {"0": GOOD}})[0] == 400

    def test_from_part_mode_needs_a_checksum_for_each_part_returned(self, env):
        sid, fid = _setup(env)
        assert _urls(env, sid, fid, {"fromPart": 1, "count": 3, "partChecksums": {"1": GOOD}})[0] == 400
        status, body, _ = _urls(env, sid, fid, {"fromPart": 1, "count": 3,
                                                "partChecksums": {"1": GOOD, "2": GOOD, "3": GOOD}})
        assert status == 200 and len(body["urls"]) == 3

    def test_missing_mode_names_the_parts_it_has_no_checksum_for(self, env):
        sid, fid = _setup(env)
        status, body, _ = _urls(env, sid, fid, {"missing": True, "partChecksums": {"1": GOOD, "3": GOOD}})
        assert status == 200
        assert [r["partNumber"] for r in body["urls"]] == [1, 3]
        assert body["checksumNeeded"] == [2]

    def test_the_multi_file_route_signs_and_refuses_the_same_way(self, env):
        sid = env.create(partSizeBytes=5 * MIB, checksumAlgorithm="SHA-256")
        ids = [r["fileId"] for r in env.register(sid, [small_file("a.txt", 10), small_file("b.txt", 20)])]
        path = f"/uploads/sessions/{sid}/parts/urls"
        status, body, _ = env.call("POST", path, {"files": [
            {"fileId": ids[0], "partNumbers": [1], "partChecksums": {"1": GOOD}},
            {"fileId": ids[1], "partNumbers": [1], "partChecksums": {"1": GOOD}}]})
        assert status == 200
        for entry in body["files"]:
            assert "x-amz-checksum-sha256" in _signed(entry["urls"][0]["url"])
        assert env.call("POST", path, {"files": [{"fileId": ids[0], "partNumbers": [1]}]})[0] == 400
        assert env.call("POST", path, {"files": [
            {"fileId": ids[0], "partNumbers": [1], "partChecksums": {"1": "bad"}}]})[0] == 400


@pytest.mark.unit
class TestChecksumComplete:
    def test_file_complete_passes_the_part_checksums_s3_returned(self, env, monkeypatch):
        sid, fid = _setup(env)
        _urls(env, sid, fid, {"fromPart": 1, "partChecksums": {"1": GOOD, "2": GOOD, "3": GOOD}})
        item = env.file_item(sid, fid)
        sums = {}
        count = int(item["partCount"])
        for number in range(1, count + 1):
            length = 5 * MIB if number < count else 12 * MIB - 5 * MIB * (count - 1)
            body = b"x" * length
            env.s3.upload_part(Bucket=item["stagedBucket"], Key=item["stagedKey"],
                               UploadId=item["s3UploadId"], PartNumber=number, Body=body,
                               ChecksumSHA256=_sha(body))
            sums[number] = _sha(body)
        seen = {}
        real = svc.s3.complete_multipart_upload
        real_list = svc.s3.list_parts

        def list_with_checksums(**kwargs):
            # moto does not return part checksums from ListParts; S3 does for a checksum upload.
            result = real_list(**kwargs)
            for part in result.get("Parts", []):
                part["ChecksumSHA256"] = sums[part["PartNumber"]]
            return result

        monkeypatch.setattr(svc.s3, "list_parts", list_with_checksums)

        def spy(**kwargs):
            seen.update(kwargs)
            return real(**kwargs)

        monkeypatch.setattr(svc.s3, "complete_multipart_upload", spy)
        status, body, _ = env.call("POST", f"/uploads/sessions/{sid}/files/{fid}/complete")
        assert status == 200 and body["state"] == "UPLOADED", body
        sent = seen["MultipartUpload"]["Parts"]
        assert [p["PartNumber"] for p in sent] == list(range(1, count + 1))
        assert {p["PartNumber"]: p.get("ChecksumSHA256") for p in sent} == sums
