# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""common/uploadSessions: ids, part arithmetic, limits, state rules and conditional writes (#1528)."""

import re

import boto3
import pytest
from moto import mock_aws

from common import uploadSessions as us

MIB = 1024 * 1024
GIB = 1024 * MIB


@pytest.mark.unit
class TestIdsAndParts:
    def test_file_id_is_26_lowercase_base32_characters_and_stable(self):
        file_id = us.derive_file_id("assets/a/b.txt")
        assert re.fullmatch(r"[a-z2-7]{26}", file_id) and file_id == us.derive_file_id("assets/a/b.txt")
        assert file_id != us.derive_file_id("assets/a/c.txt")

    def test_a_file_id_never_collides_with_a_route_word(self):
        assert not us.FILE_ID_REGEX.match("complete") and not us.FILE_ID_REGEX.match("urls")

    def test_session_ids_are_uuids_and_a_client_request_id_makes_them_repeatable(self):
        assert us.SESSION_ID_REGEX.match(us.new_session_id("u", "d", "a"))
        first = us.new_session_id("u", "d", "a", "r1")
        assert first == us.new_session_id("u", "d", "a", "r1")
        assert first != us.new_session_id("v", "d", "a", "r1") != us.new_session_id("u", "d", "b", "r1")

    @pytest.mark.parametrize("size,requested,expected", [
        (0, None, 32 * MIB),
        (10 * MIB, 5 * MIB, 5 * MIB),
        (10 * MIB, 1, 5 * MIB),
        (1000 * GIB, None, None),
    ])
    def test_part_size(self, size, requested, expected):
        got = us.compute_part_size(size, requested, 32 * MIB)
        if size >= 1000 * GIB:
            assert got % MIB == 0 and us.part_count(size, got) <= us.PLANNED_MAX_PARTS
        else:
            assert got == expected

    def test_part_size_never_passes_the_s3_maximum_and_part_count_stays_under_the_limit(self):
        size = 5 * 1024 * GIB
        part = us.compute_part_size(size, None, 32 * MIB)
        assert part <= us.S3_MAX_PART_BYTES and us.part_count(size, part) <= us.S3_MAX_PARTS

    def test_part_table_matches_the_declared_size(self):
        size, part = 12 * MIB, 5 * MIB
        lengths = [us.part_length(size, part, n) for n in range(1, us.part_count(size, part) + 1)]
        assert lengths == [5 * MIB, 5 * MIB, 2 * MIB] and sum(lengths) == size
        assert us.part_count(0, part) == 0 and us.part_count(1, part) == 1
        with pytest.raises(ValueError):
            us.part_length(size, part, 4)


@pytest.mark.unit
class TestLimitsAndTime:
    def test_defaults_match_the_config_defaults(self):
        limits = us.SessionLimits.from_env({})
        assert (limits.expiry_days, limits.max_open_sessions_per_user, limits.default_part_size_mib) == (7, 25, 32)
        assert limits.max_files_per_session == 10000 and limits.max_session_bytes == 10240 * GIB
        assert limits.max_open_bytes_per_user == 51200 * GIB and limits.url_expiry_seconds == 3600

    def test_the_environment_overrides_and_a_bad_value_falls_back(self):
        limits = us.SessionLimits.from_env({"UPLOAD_SESSIONS_EXPIRY_DAYS": "3",
                                            "UPLOAD_SESSIONS_MAX_SESSION_BYTES_GIB": "5",
                                            "UPLOAD_SESSIONS_MAX_FILES_PER_SESSION": "oops"})
        assert limits.expiry_days == 3 and limits.max_session_bytes == 5 * GIB and limits.max_files_per_session == 10000

    def test_the_advertised_limits_hold_the_documented_defaults(self):
        advertised = us.SessionLimits().advertised()
        assert advertised["maxFilesPerRegisterCall"] == 100 and advertised["maxUrlsPerCall"] == 500
        assert advertised["clientRequestsPerSecond"] == 5 and "expiryDays" in advertised

    def test_ttl_is_the_logical_expiry_plus_seven_days(self):
        logical = us.session_expires_at(1000, 7)
        assert logical == 1000 + 7 * 86400 and us.ttl_expires_at(logical) == logical + 7 * 86400

    def test_a_missing_or_unreadable_expiry_counts_as_expired(self):
        assert us.is_expired({}) and us.is_expired({"sessionExpiresAt": "x"})
        assert not us.is_expired({"sessionExpiresAt": us.now_epoch() + 100})

    def test_an_open_session_past_expiry_reads_as_expired(self):
        head = {"status": "OPEN", "sessionExpiresAt": us.now_epoch() - 1}
        assert us.effective_status(head) == "EXPIRED"
        assert us.effective_status({"status": "COMPLETING", "sessionExpiresAt": 1}) == "COMPLETING"

    def test_the_cap_slot_rules(self):
        future = us.now_epoch() + 1000
        assert us.holds_cap_slot({"status": "OPEN", "sessionExpiresAt": future})
        assert not us.holds_cap_slot({"status": "OPEN", "sessionExpiresAt": 1})
        assert us.holds_cap_slot({"status": "COMPLETING", "sessionExpiresAt": future})
        assert not us.holds_cap_slot({"status": "COMPLETED", "sessionExpiresAt": future})
        assert us.holds_cap_slot({"status": "CANCELLED", "cancelledEpoch": us.now_epoch()})
        assert not us.holds_cap_slot({"status": "CANCELLED", "cancelledEpoch": us.now_epoch(),
                                      "cleanupVerifiedAt": "x"})

    def test_views_never_carry_s3_internals(self):
        item = {"fileId": "f" * 26, "relativeKey": "/a", "sizeBytes": 1, "partCount": 1, "partSizeBytes": 5,
                "state": "PENDING", "s3UploadId": "SECRET", "stagedKey": "k", "stagedBucket": "b",
                "error": {"code": "x", "message": "y", "detail": "SECRET"}}
        assert "SECRET" not in str(us.file_view(item)) and "stagedKey" not in us.file_view(item)
        head = us.build_head("s", "alice", "db", "asset", "autoMove", 5, "none", us.SessionLimits(), now=1000)
        view = us.head_view(head, now=1001)
        assert "UserId" not in view and "files" not in view and view["status"] == "OPEN"


def _tables():
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    uploads = ddb.create_table(
        TableName="u", KeySchema=[{"AttributeName": "uploadId", "KeyType": "HASH"},
                                  {"AttributeName": "assetId", "KeyType": "RANGE"}],
        AttributeDefinitions=[{"AttributeName": "uploadId", "AttributeType": "S"},
                              {"AttributeName": "assetId", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST")
    files = ddb.create_table(
        TableName="f", KeySchema=[{"AttributeName": "uploadId", "KeyType": "HASH"},
                                  {"AttributeName": "fileId", "KeyType": "RANGE"}],
        AttributeDefinitions=[{"AttributeName": "uploadId", "AttributeType": "S"},
                              {"AttributeName": "fileId", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST")
    return uploads, files


def _head(session="11111111-2222-4333-8444-555555555555"):
    return us.build_head(session, "alice", "db", "asset", "autoMove", 5 * MIB, "none", us.SessionLimits())


@pytest.mark.unit
class TestConditionalWrites:
    @mock_aws
    def test_put_head_refuses_a_second_head_with_the_same_key(self):
        uploads, _ = _tables()
        head = _head()
        assert us.put_head(uploads, head) and not us.put_head(uploads, head)

    @mock_aws
    def test_get_head_ignores_legacy_records_and_counter_items(self):
        uploads, _ = _tables()
        session = "11111111-2222-4333-8444-555555555555"
        uploads.put_item(Item={"uploadId": session, "assetId": "asset", "files": ["x"]})
        assert us.get_head(uploads, session) is None
        assert us.get_head(uploads, "bad") is None

    @mock_aws
    def test_file_put_is_idempotent_and_reports_a_conflict_with_the_old_item(self):
        uploads, files = _tables()
        head = _head()
        item = us.build_file_item(head, "k/a", "/a", 10, "text/plain", 5 * MIB, "b", "s")
        assert us.put_file_item(files, item) == ("created", None)
        assert us.put_file_item(files, item)[0] == "exists"
        other = dict(item, sizeBytes=11)
        outcome, old = us.put_file_item(files, other)
        assert outcome == "conflict" and us.to_int(old["sizeBytes"]) == 10

    @mock_aws
    def test_reservation_never_exceeds_the_caps_and_release_gives_room_back(self):
        uploads, _ = _tables()
        head = _head()
        us.put_head(uploads, head)
        assert us.reserve_files(uploads, head, 2, 50, 3, 100)[0] == 2
        assert us.reserve_files(uploads, head, 2, 10, 3, 100)[0] == 0
        count, _ = us.reserve_files_fitting(uploads, head, [10, 10, 10], 3, 100)
        assert count == 1
        us.release_reservation(uploads, head, 1, 10)
        stored = us.get_head(uploads, head["uploadId"])
        assert stored["fileCount"] == 2 and stored["totalBytesDeclared"] == 50

    @mock_aws
    def test_reservation_is_refused_on_a_session_that_is_not_open(self):
        uploads, _ = _tables()
        head = _head()
        us.put_head(uploads, head)
        us.set_head_status(uploads, head, "CANCELLED", ("OPEN",))
        assert us.reserve_files(uploads, head, 1, 1, 10, 10)[0] == 0
        assert us.reserve_files_fitting(uploads, head, [1], 10, 10) == (0, "CANCELLED")

    @mock_aws
    def test_state_transitions_never_regress(self):
        uploads, files = _tables()
        head = _head()
        item = us.build_file_item(head, "k/a", "/a", 10, "", 5 * MIB, "b", "s")
        us.put_file_item(files, item)
        assert us.transition_file(files, item["uploadId"], item["fileId"], ("PENDING",), "UPLOADED")
        assert us.transition_file(files, item["uploadId"], item["fileId"], ("PENDING",), "FAILED") is None
        assert us.get_file(files, item["uploadId"], item["fileId"])["state"] == "UPLOADED"

    @mock_aws
    def test_only_one_caller_wins_the_multipart_claim_and_a_stale_claim_is_taken_over(self):
        uploads, files = _tables()
        item = us.build_file_item(_head(), "k/a", "/a", 10, "", 5 * MIB, "b", "s")
        us.put_file_item(files, item)
        first = us.claim_multipart_creation(files, item, now=1000)
        assert first == 1000 and us.claim_multipart_creation(files, item, now=1001) is None
        assert us.claim_multipart_creation(files, item, now=1000 + us.CREATION_CLAIM_STALE_SECONDS + 1)
        assert us.store_multipart_id(files, item, "up", 1000) is False

    @mock_aws
    def test_counting_states_and_paging_the_file_list(self):
        uploads, files = _tables()
        head = _head()
        for index in range(7):
            item = us.build_file_item(head, f"k/{index}", f"/{index}", 1, "", 5 * MIB, "b", "s")
            us.put_file_item(files, item)
            if index < 2:
                us.transition_file(files, item["uploadId"], item["fileId"], ("PENDING",), "UPLOADED")
        counts, complete = us.count_file_states(files, head["uploadId"])
        assert complete and counts == {"UPLOADED": 2, "PENDING": 5}
        seen, start = [], None
        while True:
            page, start = us.query_files_page(files, head["uploadId"], start, 3)
            seen.extend(i["fileId"] for i in page)
            if start is None:
                break
        assert len(seen) == len(set(seen)) == 7
        only, _ = us.query_files_page(files, head["uploadId"], None, 10, state="UPLOADED")
        assert len(only) == 2

    @mock_aws
    def test_rate_counter_allows_the_limit_then_refuses_per_key_and_period(self):
        uploads, _ = _tables()
        results = [us.check_rate(uploads, "api", "alice", 3, 60, now=120) for _ in range(5)]
        assert results == [True, True, True, False, False]
        assert us.check_rate(uploads, "api", "bob", 3, 60, now=120)
        assert us.check_rate(uploads, "api", "alice", 3, 60, now=181)

    def test_a_counter_that_cannot_be_written_raises_so_callers_fail_closed(self):
        class Broken:
            def update_item(self, **kwargs):
                raise RuntimeError("down")
        with pytest.raises(us.RateLimitUnavailable):
            us.check_rate(Broken(), "api", "alice", 3, 60)


@pytest.mark.unit
class TestS3Cleanup:
    @mock_aws
    def test_cleanup_aborts_the_upload_and_deletes_every_version_of_the_staged_object(self):
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="stage-bucket")
        s3.put_bucket_versioning(Bucket="stage-bucket", VersioningConfiguration={"Status": "Enabled"})
        upload = s3.create_multipart_upload(Bucket="stage-bucket", Key="staged/k")["UploadId"]
        s3.put_object(Bucket="stage-bucket", Key="staged/k", Body=b"1")
        s3.put_object(Bucket="stage-bucket", Key="staged/k", Body=b"2")
        s3.put_object(Bucket="stage-bucket", Key="staged/k2", Body=b"keep")
        item = {"stagedBucket": "stage-bucket", "stagedKey": "staged/k", "s3UploadId": upload, "state": "UPLOADED",
                "s3Creation": "created"}
        assert us.cleanup_file_item(s3, item) is True
        assert s3.list_multipart_uploads(Bucket="stage-bucket").get("Uploads", []) == []
        keys = [v["Key"] for v in s3.list_object_versions(Bucket="stage-bucket").get("Versions", [])]
        assert keys == ["staged/k2"]
        assert us.cleanup_file_item(s3, item) is True  # idempotent

    @mock_aws
    def test_cleanup_aborts_an_orphan_upload_a_dead_claimant_left(self):
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="stage-bucket")
        s3.create_multipart_upload(Bucket="stage-bucket", Key="staged/k")
        item = {"stagedBucket": "stage-bucket", "stagedKey": "staged/k", "state": "PENDING", "s3Creation": "creating"}
        assert us.cleanup_file_item(s3, item)
        assert s3.list_multipart_uploads(Bucket="stage-bucket").get("Uploads", []) == []

    def test_nothing_is_called_for_a_file_that_never_reached_s3_or_already_landed(self):
        class Boom:
            def __getattr__(self, name):
                raise AssertionError("no S3 call expected")
        assert us.cleanup_file_item(Boom(), {"stagedBucket": "stage-bucket", "stagedKey": "k", "state": "PENDING",
                                             "s3Creation": "none"})
        assert us.cleanup_file_item(Boom(), {"stagedBucket": "stage-bucket", "stagedKey": "k", "state": "DONE",
                                             "s3UploadId": "x"})
        assert us.cleanup_file_item(Boom(), {"kind": "empty", "stagedBucket": "stage-bucket", "stagedKey": "k"})
        assert us.cleanup_file_item(Boom(), {})
