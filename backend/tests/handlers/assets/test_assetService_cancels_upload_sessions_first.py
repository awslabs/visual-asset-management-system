# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""An archive or a permanent delete cancels the asset's open upload sessions before anything else (#2926, S2-D9).

While a session is open the finaliser keeps moving completed files into the asset, so a cancel that runs
after the objects and the record are gone lets files land in a deleted asset (and re-create it).
"""

import os
import time
from unittest.mock import MagicMock

import pytest
from moto import mock_aws

os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "test-s3-buckets-table")
os.environ.setdefault("ASSET_UPLOAD_TABLE_NAME", "test-asset-upload-table")

from common import uploadSessions as us  # noqa: E402
from backend.backend.handlers.assets import uploadSessionService as svc  # noqa: E402
from backend.tests.uploadSessionHarness import ASSET_ID, DATABASE_ID, SessionEnv  # noqa: E402
from tests.handlers.assets.test_assetService_history import _asset, _load  # noqa: E402
from tests.handlers.assets.test_assetService_permanent_delete_notification import (  # noqa: E402
    _delete_permanently, _prepare)


def _record(m, monkeypatch, order):
    monkeypatch.setattr(m, "cancel_upload_sessions_for_asset", lambda *a: order.append("cancel"))


@pytest.mark.unit
class TestCancelComesFirst:
    def test_a_permanent_delete_cancels_before_objects_records_and_zip_jobs(self, monkeypatch):
        m = _load()
        _prepare(m, monkeypatch, _asset(db="db1#deleted", status="archived"))
        order = []
        _record(m, monkeypatch, order)
        monkeypatch.setattr(m, "_delete_asset_objects_for_permanent_deletion", lambda *a, **k: order.append("objects"))
        monkeypatch.setattr(m, "_delete_zip_downloads_for_permanent_deletion", lambda *a, **k: order.append("zips"))
        m.asset_table.delete_item.side_effect = lambda **k: order.append("record")
        assert _delete_permanently(m).success is True
        assert order[0] == "cancel" and order.count("cancel") == 1
        assert order.index("cancel") < order.index("objects") < order.index("record")

    def test_a_permanent_delete_names_the_original_database(self, monkeypatch):
        m = _load()
        _prepare(m, monkeypatch, _asset(db="db1#deleted", status="archived"))
        seen = []
        monkeypatch.setattr(m, "cancel_upload_sessions_for_asset", lambda *a: seen.append(a))
        _delete_permanently(m)
        assert seen == [("db1", "a1")]

    def test_an_archive_cancels_before_any_file_or_record_is_touched(self, monkeypatch):
        m = _load()
        _prepare(m, monkeypatch, _asset(db="db1", status="active"))
        order = []
        _record(m, monkeypatch, order)
        monkeypatch.setattr(m, "archive_multi_assetFiles", lambda *a, **k: order.append("files"))
        monkeypatch.setattr(m, "archive_file_preview", lambda *a, **k: order.append("preview"))
        m.asset_table.put_item.side_effect = lambda **k: order.append("record")
        request = MagicMock()
        request.reason = "r"
        assert m.archive_asset("db1", "a1", request, {"tokens": ["u1"]}).success is True
        assert order[0] == "cancel" and order.count("cancel") == 1
        assert order.index("cancel") < order.index("files") < order.index("record")

    def test_a_refused_archive_cancels_nothing(self, monkeypatch):
        m = _load()
        _prepare(m, monkeypatch, _asset(db="db1", status="active"))
        m.CasbinEnforcer.return_value.enforce.return_value = False
        order = []
        _record(m, monkeypatch, order)
        with pytest.raises(Exception):
            m.archive_asset("db1", "a1", MagicMock(), {"tokens": ["u1"]})
        assert order == []

    def test_a_delete_that_fails_in_the_hook_still_runs(self, monkeypatch):
        m = _load()
        _prepare(m, monkeypatch, _asset(db="db1#deleted", status="archived"))
        monkeypatch.setenv("UPLOAD_SESSIONS_ENABLED", "true")
        monkeypatch.setattr(m, "asset_upload_table", MagicMock(query=MagicMock(side_effect=RuntimeError("down"))))
        assert _delete_permanently(m).success is True


@pytest.mark.unit
class TestAFailedOperationSaysItsSessionsWereCancelled:
    NOTE = "open upload sessions of this asset were cancelled"

    def _archive(self, m, monkeypatch, cancelled, failure):
        _prepare(m, monkeypatch, _asset(db="db1", status="active"))
        monkeypatch.setattr(m, "cancel_upload_sessions_for_asset", lambda *a: cancelled)
        monkeypatch.setattr(m, "archive_multi_assetFiles", MagicMock(side_effect=failure))
        request = MagicMock()
        request.reason = "r"
        return m.archive_asset("db1", "a1", request, {"tokens": ["u1"]})

    def test_a_failed_archive_says_so(self, monkeypatch):
        m = _load()
        with pytest.raises(m.VAMSGeneralErrorResponse) as raised:
            self._archive(m, monkeypatch, 2, RuntimeError("boom"))
        assert self.NOTE in str(raised.value) and self.NOTE in raised.value.user_message
        assert "boom" not in str(raised.value)

    def test_a_partly_archived_asset_keeps_its_counts_and_gains_the_note(self, monkeypatch):
        m = _load()
        with pytest.raises(m.VAMSGeneralErrorResponse) as raised:
            self._archive(m, monkeypatch, 1, m.AssetFilesNotArchivedError("2 of 5 files were not archived"))
        assert "2 of 5 files" in str(raised.value) and self.NOTE in str(raised.value)

    def test_a_failed_archive_with_no_open_session_adds_nothing(self, monkeypatch):
        m = _load()
        with pytest.raises(m.VAMSGeneralErrorResponse) as raised:
            self._archive(m, monkeypatch, 0, RuntimeError("boom"))
        assert self.NOTE not in str(raised.value)

    def test_a_failed_permanent_delete_says_so_and_keeps_the_error_class(self, monkeypatch):
        m = _load()
        _prepare(m, monkeypatch, _asset(db="db1#deleted", status="archived"))
        monkeypatch.setattr(m, "cancel_upload_sessions_for_asset", lambda *a: 3)
        refusal = m.VAMSGeneralErrorResponse(m.ASSET_DELETE_INCOMPLETE_MESSAGE)
        monkeypatch.setattr(m, "_delete_asset_objects_for_permanent_deletion", MagicMock(side_effect=refusal))
        with pytest.raises(m.VAMSGeneralErrorResponse) as raised:
            _delete_permanently(m)
        assert m.ASSET_DELETE_INCOMPLETE_MESSAGE in str(raised.value) and self.NOTE in str(raised.value)

    def test_an_unexpected_delete_failure_says_so_too(self, monkeypatch):
        m = _load()
        _prepare(m, monkeypatch, _asset(db="db1#deleted", status="archived"))
        monkeypatch.setattr(m, "cancel_upload_sessions_for_asset", lambda *a: 1)
        monkeypatch.setattr(m, "_delete_asset_objects_for_permanent_deletion", MagicMock(side_effect=KeyError("k")))
        with pytest.raises(m.VAMSGeneralErrorResponse) as raised:
            _delete_permanently(m)
        assert self.NOTE in str(raised.value) and "'k'" not in str(raised.value)

    def test_a_failed_delete_with_no_open_session_adds_nothing(self, monkeypatch):
        m = _load()
        _prepare(m, monkeypatch, _asset(db="db1#deleted", status="archived"))
        monkeypatch.setattr(m, "cancel_upload_sessions_for_asset", lambda *a: 0)
        monkeypatch.setattr(m, "_delete_asset_objects_for_permanent_deletion", MagicMock(side_effect=KeyError("k")))
        with pytest.raises(m.VAMSGeneralErrorResponse) as raised:
            _delete_permanently(m)
        assert self.NOTE not in str(raised.value)

    def test_the_note_is_a_new_sentence(self, monkeypatch):
        m = _load()
        with pytest.raises(m.VAMSGeneralErrorResponse) as raised:
            self._archive(m, monkeypatch, 1, m.AssetFilesNotArchivedError("253 of 253 file(s) could not be archived"))
        assert "archived. The open upload sessions" in str(raised.value)
        assert "archived. The open upload sessions" in raised.value.user_message

    def test_a_message_that_ends_in_a_period_gets_no_second_one(self):
        m = _load()
        error = m._note_sessions_cancelled(m.VAMSGeneralErrorResponse("The asset could not be deleted."), 1)
        assert "deleted. The open upload sessions" in str(error) and ".." not in str(error)
        for ending in ("?", "!"):
            joined = m._with_sessions_note(f"Why{ending}")
            assert joined.startswith(f"Why{ending} The open") and ".." not in joined

    def test_a_delete_message_without_a_period_gets_one(self, monkeypatch):
        m = _load()
        _prepare(m, monkeypatch, _asset(db="db1#deleted", status="archived"))
        monkeypatch.setattr(m, "cancel_upload_sessions_for_asset", lambda *a: 1)
        monkeypatch.setattr(m, "_delete_asset_objects_for_permanent_deletion",
                            MagicMock(side_effect=m.VAMSGeneralErrorResponse("3 files were kept")))
        with pytest.raises(m.VAMSGeneralErrorResponse) as raised:
            _delete_permanently(m)
        assert "3 files were kept. The open upload sessions" in str(raised.value)

    def test_the_hook_returns_the_number_of_sessions_it_cancelled(self, monkeypatch):
        m = _load()
        monkeypatch.delenv("UPLOAD_SESSIONS_ENABLED", raising=False)
        assert m.cancel_upload_sessions_for_asset("db1", "a1") == 0
        monkeypatch.setenv("UPLOAD_SESSIONS_ENABLED", "true")
        monkeypatch.setattr(m, "asset_upload_table", MagicMock(query=MagicMock(side_effect=RuntimeError("down"))))
        assert m.cancel_upload_sessions_for_asset("db1", "a1") == 0


@pytest.fixture
def env(monkeypatch):
    with mock_aws():
        yield SessionEnv(svc, monkeypatch)


@pytest.mark.unit
class TestMarkingIsConditionalAndBounded:
    def test_every_open_session_is_cancelled_with_the_asset_removed_reason(self, env):
        ids = [env.create() for _ in range(3)]
        sent = []
        result = us.cancel_sessions_for_asset(env.uploads, env.files, env.s3, DATABASE_ID, ASSET_ID,
                                              time.monotonic() + 5, enqueue=lambda m: sent.append(m) or True,
                                              fallback_cleanup=False)
        assert result["cancelled"] == 3 and len(sent) == 3
        assert {env.head(i)["status"] for i in ids} == {"CANCELLED"}
        assert {env.head(i)["cancelledReason"] for i in ids} == {"assetRemoved"}

    def test_a_session_that_finished_meanwhile_is_not_overwritten(self, env):
        sid = env.create()
        env.uploads.update_item(Key={"uploadId": sid, "assetId": ASSET_ID}, UpdateExpression="SET #s = :c",
                                ExpressionAttributeNames={"#s": "status"}, ExpressionAttributeValues={":c": "COMPLETED"})
        us.cancel_sessions_for_asset(env.uploads, env.files, env.s3, DATABASE_ID, ASSET_ID, time.monotonic() + 5,
                                     enqueue=lambda m: True, fallback_cleanup=False)
        assert env.head(sid)["status"] == "COMPLETED"

    def test_the_marking_stops_at_the_deadline(self, env):
        ids = [env.create() for _ in range(3)]
        result = us.cancel_sessions_for_asset(env.uploads, env.files, env.s3, DATABASE_ID, ASSET_ID,
                                              time.monotonic() - 1, enqueue=lambda m: True, fallback_cleanup=False)
        assert result["cancelled"] == 0
        assert {env.head(i)["status"] for i in ids} == {"OPEN"}
