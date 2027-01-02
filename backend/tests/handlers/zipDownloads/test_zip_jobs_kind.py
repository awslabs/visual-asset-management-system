# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Download as Zip as a core job kind (``core.ZipDownload``, #3342).

Covers both directions: a job created on the shipped route also has a job row (and the shipped
response keeps its exact shape), and a job created on ``POST /jobs`` runs the zip service's own
create through its direct-invoke branch, so the selection checks, the per-user cap and the launch are
the shipped ones. The job row follows the zip row (reconcile, cancel, sync). Rows created before the
upgrade have no job row and stay readable on the shipped routes (dual read).
"""

import io
import re
import json
import os
from unittest.mock import patch

import pytest

from backend.tests.handlers.zipDownloads import zipHarness as h

pytestmark = pytest.mark.unit

FILE_SELECTION = {"selection": [{"type": "file", "relativePath": "/a.glb"}]}
JOB_ID = "01KDA1B2C3D4E5F6G7H8J9K0MN"

# The keys of the shipped create response (common.zipDownloads.to_job_item). Pinned here as the golden
# shape: the job row's id and the Jobs framework's state never appear in it.
SHIPPED_CREATE_KEYS = {
    "requestId", "databaseId", "assetId", "assetName", "status", "archiveFormat", "compression",
    "archiveFileName", "archiveSizeBytes", "selectionSummary", "selectionPreview", "assetVersionId",
    "progress", "createdAt", "updatedAt", "expiresAt", "startedAt", "completedAt", "errorMessage",
    "cancelledBy"}


@pytest.fixture
def env():
    h.AUTH.__init__()
    e = h.load_handlers()
    h.put_asset(e)
    e.s3.add("xasset1/a.glb", size=100, version="va1")
    e.zjk = e.svc.zjk
    return e


def _create(e, body=None, user="alice"):
    h.AUTH.user = user
    return e.svc.lambda_handler(h.api_event(
        "POST", h.asset_path(), {"databaseId": "db1", "assetId": "asset1"},
        body=body or FILE_SELECTION), None)


def _internal(e, action, **fields):
    return e.svc.lambda_handler({"action": action, **fields}, None)


def _job_create(e, user="alice", job_id=JOB_ID, params=None):
    params = params or {"databaseId": "db1", "assetId": "asset1", **FILE_SELECTION}
    return _internal(e, "jobCreate", userId=user, jobId=job_id, params=params)


class TestShippedCreateWritesAJobRow:
    def test_the_response_keeps_its_shape_and_names_no_job_id(self, env):
        response = _create(env)
        body = h.body_of(response)
        assert response["statusCode"] == 200
        assert "jobId" not in body and "kind" not in body and "state" not in body
        assert set(body) <= SHIPPED_CREATE_KEYS and {"requestId", "status", "progress"} <= set(body)

    def test_a_job_row_is_written_and_named_by_the_zip_row(self, env):
        request_id = h.body_of(_create(env))["requestId"]
        zip_row = env.zip.items[("alice", request_id)]
        job = env.jobs.items[zip_row["jobId"]]
        assert env.svc.is_valid_job_id(zip_row["jobId"])
        assert (job["kind"], job["ownerUserId"], job["state"]) == ("core.ZipDownload", "alice", "QUEUED")
        assert (job["databaseId"], job["assetId"], job["scopeKey"]) == ("db1", "asset1", "db1#asset1")
        assert job["backendRef"] == {"userId": "alice", "requestId": request_id}
        stored = json.loads(job["paramsJson"])
        assert stored["selectionSummary"] == {"files": 1, "folders": 0, "wholeAsset": False}

    def test_a_failed_job_row_write_does_not_fail_the_create(self, env):
        with patch.object(env.jobs, "put_item", side_effect=RuntimeError("table unavailable")):
            response = _create(env)
        assert response["statusCode"] == 200
        assert len(env.zip.items) == 1 and env.jobs.items == {}

    def test_a_refused_create_writes_no_job_row(self, env):
        env.s3.add("xasset1/bad.exe", size=5, version="vx", content_type="application/x-msdownload")
        response = _create(env, {"selection": [{"type": "file", "relativePath": "/bad.exe"}]})
        assert response["statusCode"] == 400
        assert env.jobs.items == {} and env.zip.items == {}


class TestJobCreateAction:
    def test_creates_the_zip_job_under_the_framework_job_id(self, env):
        result = _job_create(env)
        assert result["result"] == "created"
        row = env.zip.items[("alice", result["requestId"])]
        assert row["jobId"] == JOB_ID and row["status"] == "QUEUED"
        assert row.get("workflowExecutionId"), "the run is launched"
        # The framework writes the job row after launch, so this function writes none.
        assert env.jobs.items == {}

    def test_a_repeated_create_of_the_same_job_starts_nothing(self, env):
        first = _job_create(env)
        launches = [c for c in env.lam.calls if c[0] == "executeFn"]
        again = _job_create(env)
        assert again == first
        assert len(env.zip.items) == 1
        assert [c for c in env.lam.calls if c[0] == "executeFn"] == launches

    def test_a_create_of_another_job_id_is_a_new_job(self, env):
        first = _job_create(env)
        second = _job_create(env, job_id="01KDA1B2C3D4E5F6G7H8J9K0MP")
        assert first["requestId"] != second["requestId"] and len(env.zip.items) == 2

    def test_the_same_job_id_of_another_user_is_not_their_job(self, env):
        first = _job_create(env)
        other = _job_create(env, user="bob")
        assert other["result"] == "created" and other["requestId"] != first["requestId"]

    def test_the_selection_checks_are_the_shipped_ones(self, env):
        env.s3.add("xasset1/bad.exe", size=5, version="vx", content_type="application/x-msdownload")
        result = _job_create(env, params={"databaseId": "db1", "assetId": "asset1",
                                          "selection": [{"type": "file", "relativePath": "/bad.exe"}]})
        assert result["result"] == "refused" and result["status"] == 400
        assert env.zip.items == {}

    def test_the_per_user_cap_is_the_shipped_one(self, env):
        for _ in range(5):
            assert _create(env)["statusCode"] == 200
        result = _job_create(env)
        assert (result["result"], result["status"], result["message"]) == (
            "refused", 429, env.zd.MSG_CAP_REACHED)

    def test_a_launch_the_run_refused_is_a_400_with_the_generic_text(self, env):
        env.lam.responses["executeFn"] = (400, {"message": "Workflow is disabled and cannot be executed."})
        result = _job_create(env)
        assert (result["status"], result["message"]) == (400, env.zd.MSG_LAUNCH_REFUSED)
        assert env.zip.items == {}, "an unlaunched job is removed"

    @pytest.mark.parametrize("fields", [
        {"userId": "", "jobId": JOB_ID}, {"userId": "alice", "jobId": "not-a-job-id"},
        {"userId": "alice", "jobId": JOB_ID, "params": "text"}])
    def test_a_malformed_event_is_refused(self, env, fields):
        fields = {"params": {"databaseId": "db1", "assetId": "asset1", **FILE_SELECTION}, **fields}
        result = _internal(env, "jobCreate", **fields)
        assert result["result"] == "refused" and result["status"] == 400
        assert env.zip.items == {}

    def test_a_missing_asset_is_a_404(self, env):
        result = _job_create(env, params={"databaseId": "db1", "assetId": "missing", **FILE_SELECTION})
        assert (result["result"], result["status"]) == ("refused", 404)

    def test_a_quarantined_asset_is_refused_as_on_the_route(self, env):
        env.svc.check_quarantine_block = lambda *a, **k: (_ for _ in ()).throw(
            env.svc.QuarantineBlockedResponse("db1", "asset1"))
        result = _job_create(env)
        assert result["result"] == "refused" and result["status"] == 400

    def test_off_with_the_feature(self):
        h.AUTH.__init__()
        e = h.load_handlers(enabled=False)
        h.put_asset(e)
        assert _job_create(e) == {"result": "refused", "status": 404, "message": e.zd.MSG_DISABLED}

    def test_an_api_event_cannot_reach_the_job_actions(self, env):
        # The envelope decides: an event with a requestContext is an API request whatever it carries.
        h.AUTH.user = "alice"
        event = h.api_event("POST", h.asset_path(), {"databaseId": "db1", "assetId": "asset1"},
                            body=FILE_SELECTION)
        event["action"] = "jobCancel"
        assert env.svc.lambda_handler(event, None)["statusCode"] == 200
        assert len(env.zip.items) == 1


def _make_job(env, user="alice"):
    """A job created on the shipped route, so both rows exist."""
    request_id = h.body_of(_create(env, user=user))["requestId"]
    row = env.zip.items[(user, request_id)]
    return request_id, row["jobId"], row


class TestReconcileAction:
    def test_reads_the_owners_row_only(self, env):
        request_id, _job_id, _row = _make_job(env)
        found = _internal(env, "jobReconcile", userId="alice", requestId=request_id)
        assert found["found"] is True and found["row"]["status"] == "QUEUED"
        assert _internal(env, "jobReconcile", userId="mallory", requestId=request_id) == {"found": False}
        assert _internal(env, "jobReconcile", userId="alice", requestId="bad") == {"found": False}

    def test_the_answer_is_a_summary_without_keys_or_run_ids(self, env):
        request_id, _job_id, _row = _make_job(env)
        row = _internal(env, "jobReconcile", userId="alice", requestId=request_id)["row"]
        assert set(row) == {"status", "archiveFileName", "cancelledBy", "filesDone", "filesTotal",
                            "bytesDone", "bytesTotal", "archiveSizeBytes"}
        json.dumps(row)

    def test_an_ended_run_finalizes_the_zip_row_and_leaves_the_job_row_to_the_framework(self, env):
        request_id, job_id, row = _make_job(env)
        h.set_run_status(env, row["workflowExecutionId"], "FAILED", "boom")
        answer = _internal(env, "jobReconcile", userId="alice", requestId=request_id)
        assert answer["row"]["status"] == "FAILED"
        assert env.zip.items[("alice", request_id)]["status"] == "FAILED"
        # The framework's conditional write follows this answer; a write here would make it fail.
        assert env.jobs.items[job_id]["state"] == "QUEUED"
        update = env.zjk.job_update_from_row(answer["row"])
        assert (update["state"], update["stateReason"]) == ("FAILED", "failed")
        assert "boom" not in json.dumps(answer)

    def test_a_deleted_or_expired_row_is_not_found(self, env):
        request_id, _job_id, row = _make_job(env)
        env.zip.items[("alice", request_id)]["expiresAt"] = 1
        assert _internal(env, "jobReconcile", userId="alice", requestId=request_id) == {"found": False}


class TestCancelAction:
    def test_cancels_an_active_job_and_leaves_the_job_row_to_the_framework(self, env):
        request_id, job_id, _row = _make_job(env)
        assert _internal(env, "jobCancel", userId="alice", requestId=request_id) == {"result": "cancelled"}
        assert env.zip.items[("alice", request_id)]["status"] == "CANCELLED"
        assert env.jobs.items[job_id]["state"] == "QUEUED"

    def test_it_never_deletes_and_never_cancels_another_users_job(self, env):
        request_id, _job_id, row = _make_job(env)
        assert _internal(env, "jobCancel", userId="mallory", requestId=request_id) == {"result": "notFound"}
        env.zip.items[("alice", request_id)]["status"] = "SUCCEEDED"
        assert _internal(env, "jobCancel", userId="alice", requestId=request_id) == {"result": "ended"}
        assert ("alice", request_id) in env.zip.items

    def test_the_shipped_cancel_route_moves_the_job_row_too(self, env):
        request_id, job_id, _row = _make_job(env)
        h.AUTH.user = "alice"
        response = env.svc.lambda_handler(h.api_event(
            "DELETE", h.asset_path("db1", "asset1", f"/{request_id}"),
            {"databaseId": "db1", "assetId": "asset1", "requestId": request_id},
            query={"intent": "cancel"}), None)
        assert h.body_of(response)["action"] == "cancelled"
        assert env.jobs.items[job_id]["state"] == "CANCELLED"


class TestSyncFromTheShippedRoutes:
    def _finish(self, env, request_id, size=10):
        row = env.zip.items[("alice", request_id)]
        row.update(status="SUCCEEDED", archiveSizeBytes=size, filesDone=1, filesTotal=1,
                   bytesDone=100, bytesTotal=100, completedAt="2027-01-01T00:00:00Z")

    def test_a_read_of_a_finished_job_moves_its_job_row_once(self, env):
        request_id, job_id, _row = _make_job(env)
        self._finish(env, request_id, size=42)
        h.AUTH.user = "alice"
        path = h.asset_path("db1", "asset1", f"/{request_id}")
        ids = {"databaseId": "db1", "assetId": "asset1", "requestId": request_id}
        assert env.svc.lambda_handler(h.api_event("GET", path, ids), None)["statusCode"] == 200
        job = env.jobs.items[job_id]
        assert job["state"] == "SUCCEEDED"
        assert job["outputs"] == [{"id": "archive", "type": "archive",
                                   "fileName": env.zip.items[("alice", request_id)]["archiveFileName"],
                                   "sizeBytes": 42}]
        assert job["progress"] == {"filesDone": 1, "filesTotal": 1, "bytesDone": 100, "bytesTotal": 100}
        assert job["expiresAt"] == job["endedAt"] + 7 * 24 * 3600
        assert env.zip.items[("alice", request_id)]["jobSyncedAt"]
        # Marked, so a later read does not write again.
        before = list(env.jobs.items[job_id].items())
        env.jobs.update_item = None  # any further update would raise
        env.svc.lambda_handler(h.api_event("GET", path, ids), None)
        assert list(env.jobs.items[job_id].items()) == before

    def test_the_list_syncs_finished_jobs(self, env):
        request_id, job_id, _row = _make_job(env)
        self._finish(env, request_id)
        h.AUTH.user = "alice"
        env.svc.lambda_handler(h.api_event("GET", "/download/zip", {}), None)
        assert env.jobs.items[job_id]["state"] == "SUCCEEDED"

    def test_an_ended_job_row_is_left_alone(self, env):
        request_id, job_id, _row = _make_job(env)
        env.jobs.items[job_id]["state"] = "CANCELLED"
        self._finish(env, request_id)
        h.AUTH.user = "alice"
        env.svc.lambda_handler(h.api_event("GET", "/download/zip", {}), None)
        assert env.jobs.items[job_id]["state"] == "CANCELLED"


class TestRowsFromBeforeTheUpgrade:
    """Dual read: a zip row without a job id reads on the shipped routes as it did, and nothing
    writes a job row for it."""

    def _old_row(self, env):
        request_id, _job_id, row = _make_job(env)
        row = env.zip.items[("alice", request_id)]
        row.pop("jobId")
        env.jobs.items.clear()
        row.update(status="SUCCEEDED", archiveSizeBytes=5)
        return request_id

    def test_get_and_list_read_it_and_write_no_job_row(self, env):
        request_id = self._old_row(env)
        h.AUTH.user = "alice"
        got = env.svc.lambda_handler(h.api_event(
            "GET", h.asset_path("db1", "asset1", f"/{request_id}"),
            {"databaseId": "db1", "assetId": "asset1", "requestId": request_id}), None)
        assert got["statusCode"] == 200 and h.body_of(got)["status"] == "SUCCEEDED"
        listed = env.svc.lambda_handler(h.api_event("GET", "/download/zip", {}), None)
        assert [i["requestId"] for i in h.body_of(listed)["Items"]] == [request_id]
        assert env.jobs.items == {}
        assert "jobSyncedAt" not in env.zip.items[("alice", request_id)]

    def test_the_job_actions_read_and_cancel_it_without_a_job_row(self, env):
        request_id, _job_id, _row = _make_job(env)
        env.zip.items[("alice", request_id)].pop("jobId")
        env.jobs.items.clear()
        assert _internal(env, "jobCancel", userId="alice", requestId=request_id) == {"result": "cancelled"}
        assert env.jobs.items == {}


def _framework(env, monkeypatch):
    import sys
    service_module = sys.modules["common.jobs.service"]
    kinds_module = sys.modules["common.jobs.kinds"]
    zjk = env.svc.zjk

    def invoke(event):
        # The zip service's lambda_handler, as the direct invoke reaches it (the JSON round trip
        # of the payload is part of the contract).
        return json.loads(json.dumps(env.svc.lambda_handler(json.loads(json.dumps(event)), None)))

    monkeypatch.setattr(zjk, "_invoke", invoke)
    monkeypatch.setenv("ZIPDOWNLOADS_ENABLED", "true")
    registry = {zjk.KIND_ID: zjk.ZIP_DOWNLOAD_JOB_KIND}

    def load_asset(database_id, asset_id):
        item = env.assets.items.get((database_id, asset_id))
        return dict(item) if item else None

    service = service_module.JobService(env.svc.jobs_store, lambda: registry, asset_loader=load_asset)

    class Enforcer:
        def __init__(self):
            self.allow = True
            self.job_grant = True
            self.checked = []
            # (method, path regex) pairs the caller's roles deny at Tier 1.
            self.denied_routes = set()
            self.routes_checked = []

        def enforce(self, obj, action):
            self.checked.append((obj["object__type"], obj.get("assetId"), action))
            if obj["object__type"] == "api":
                self.routes_checked.append((action, obj["route__path"]))
                return not any(m == action and re.fullmatch(p, obj["route__path"])
                               for m, p in self.denied_routes)
            if obj["object__type"] == "job":
                return self.job_grant
            return self.allow

        def policy_has_object_type(self, name):
            return True

    return types_ns(env=env, service=service, ctx=kinds_module.JobContext, enforcer=Enforcer(), zjk=zjk,
                    errors=service_module.JobError)


class TestTheKindThroughTheFramework:
    """POST /jobs to /jobs/{id}/cancel with the real framework service and the real zip service."""

    @pytest.fixture
    def framework(self, env, monkeypatch):
        return _framework(env, monkeypatch)


    def _ctx(self, f, user="alice"):
        return f.ctx(user_id=user, enforcer=f.enforcer)

    def test_create_get_and_cancel(self, framework):
        f, body = framework, {"databaseId": "db1", "assetId": "asset1", **FILE_SELECTION}
        job, _kind = f.service.create_job(self._ctx(f), "core.ZipDownload", body)
        assert (job["kind"], job["state"], job["databaseId"], job["assetId"]) == (
            "core.ZipDownload", "QUEUED", "db1", "asset1")
        assert "backendRef" not in job and "requestId" not in json.dumps(job)
        # The framework's asset GET, then the kind's Tier 1 check of the shipped create route (S-1).
        assert f.enforcer.checked == [("asset", "asset1", "GET"), ("api", None, "POST")]
        assert f.enforcer.routes_checked == [("POST", "/database/db1/assets/asset1/download/zip")]
        stored = f.env.jobs.items[job["jobId"]]
        request_id = stored["backendRef"]["requestId"]
        assert f.env.zip.items[("alice", request_id)]["jobId"] == job["jobId"]
        assert f.service.get_job(self._ctx(f), job["jobId"])["state"] == "QUEUED"
        cancelled = f.service.cancel_job(self._ctx(f), job["jobId"])
        assert cancelled["state"] == "CANCELLED"
        assert f.env.zip.items[("alice", request_id)]["status"] == "CANCELLED"
        assert f.env.jobs.items[job["jobId"]]["state"] == "CANCELLED"

    def test_an_ended_run_shows_on_the_job_and_its_output_is_a_reference(self, framework):
        f = framework
        job, _ = f.service.create_job(self._ctx(f), "core.ZipDownload",
                                      {"databaseId": "db1", "assetId": "asset1", **FILE_SELECTION})
        request_id = f.env.jobs.items[job["jobId"]]["backendRef"]["requestId"]
        row = f.env.zip.items[("alice", request_id)]
        row.update(status="SUCCEEDED", archiveSizeBytes=9, archiveFileName="a.zip")
        f.env.jobs.items[job["jobId"]]["updatedAt"] = 1
        f.env.jobs.items[job["jobId"]]["reconciledAt"] = 1
        seen = f.service.get_job(self._ctx(f), job["jobId"])
        assert seen["state"] == "SUCCEEDED"
        assert seen["outputs"] == [{"id": "archive", "type": "archive", "fileName": "a.zip", "sizeBytes": 9}]

    def test_the_asset_get_decides_a_create(self, framework):
        f = framework
        f.enforcer.allow = False
        with pytest.raises(f.errors) as denied:
            f.service.create_job(self._ctx(f), "core.ZipDownload",
                                 {"databaseId": "db1", "assetId": "asset1", **FILE_SELECTION})
        assert denied.value.status_code == 403
        with pytest.raises(f.errors) as missing:
            f.service.create_job(self._ctx(f), "core.ZipDownload",
                                 {"databaseId": "db1", "assetId": "nope", **FILE_SELECTION})
        assert missing.value.status_code == 403, "a missing asset answers as a denied one"
        assert f.env.zip.items == {} and f.env.jobs.items == {}, "refused before any row"

    def test_the_caps_and_refusals_come_back_with_their_status(self, framework):
        f = framework
        body = {"databaseId": "db1", "assetId": "asset1", **FILE_SELECTION}
        for _ in range(5):
            f.service.create_job(self._ctx(f), "core.ZipDownload", body)
        with pytest.raises(f.errors) as capped:
            f.service.create_job(self._ctx(f), "core.ZipDownload", body)
        assert (capped.value.status_code, capped.value.message) == (429, f.env.zd.MSG_CAP_REACHED)
        # The framework writes the row first and ends a refused one FAILED (hidden).
        assert [j["state"] for j in f.env.jobs.items.values()].count("QUEUED") == 5

    def test_an_owner_field_and_unknown_fields_are_refused(self, framework):
        f = framework
        for extra in ({"ownerUserId": "mallory"}, {"userId": "mallory"}):
            with pytest.raises(f.errors) as refused:
                f.service.create_job(self._ctx(f), "core.ZipDownload",
                                     {"databaseId": "db1", "assetId": "asset1", **FILE_SELECTION, **extra})
            assert refused.value.status_code == 400

    def test_another_users_job_cannot_be_read_or_cancelled(self, framework):
        f = framework
        job, _ = f.service.create_job(self._ctx(f), "core.ZipDownload",
                                      {"databaseId": "db1", "assetId": "asset1", **FILE_SELECTION})
        for call in (f.service.get_job, f.service.cancel_job):
            with pytest.raises(f.errors) as hidden:
                call(self._ctx(f, "mallory"), job["jobId"])
            assert hidden.value.status_code == 404

    def test_the_kind_is_not_offered_while_the_feature_is_off(self, framework, monkeypatch):
        f = framework
        monkeypatch.setenv("ZIPDOWNLOADS_ENABLED", "false")
        assert f.service.list_kinds(self._ctx(f)) == []
        with pytest.raises(f.errors) as off:
            f.service.create_job(self._ctx(f), "core.ZipDownload",
                                 {"databaseId": "db1", "assetId": "asset1", **FILE_SELECTION})
        assert off.value.status_code == 404


def types_ns(**kwargs):
    import types
    return types.SimpleNamespace(**kwargs)


class TestKindPieces:
    @pytest.fixture
    def zjk(self, env):
        return env.zjk

    def test_the_retention_is_the_zip_retention(self, env, zjk):
        assert zjk.RETENTION_DAYS == env.zd.ZIP_DOWNLOAD_RETENTION_DAYS
        assert zjk.ZIP_DOWNLOAD_JOB_KIND.retention_days == env.zd.ZIP_DOWNLOAD_RETENTION_DAYS

    def test_the_kind_is_core_cancellable_and_scoped_to_the_asset(self, zjk):
        kind = zjk.ZIP_DOWNLOAD_JOB_KIND
        params = kind.params_model.parse_obj({"databaseId": "d", "assetId": "a", **FILE_SELECTION})
        assert (kind.lane, kind.cancellable, kind.scope(params)) == ("core", True, ("d", "a"))

    @pytest.mark.parametrize("row,expected", [
        ({"status": "QUEUED"}, ("QUEUED", None)),
        ({"status": "RUNNING"}, ("RUNNING", None)),
        ({"status": "FAILED", "errorMessage": "secret internal text"}, ("FAILED", "failed")),
        ({"status": "CANCELLED", "cancelledBy": "user"}, ("CANCELLED", "cancelledByUser")),
        ({"status": "CANCELLED", "cancelledBy": "execution"}, ("CANCELLED", "cancelledByRun")),
        ({"status": "SUCCEEDED"}, ("SUCCEEDED", None))])
    def test_the_state_mapping(self, zjk, row, expected):
        update = zjk.job_update_from_row(row)
        assert (update["state"], update.get("stateReason")) == expected
        assert "secret" not in json.dumps(update)

    def test_an_unknown_status_maps_to_nothing(self, zjk):
        assert zjk.job_update_from_row({"status": "PAUSED"}) is None

    def test_the_stored_params_keep_a_preview_not_the_selection(self, zjk):
        selection = [{"type": "file", "relativePath": f"/f{n}.bin" + "x" * 300} for n in range(40)]
        stored = zjk.redact_params({"databaseId": "d", "assetId": "a", "selection": selection})
        assert len(stored["selectionPreview"]) == 10
        assert all(len(e["relativePath"]) <= 200 for e in stored["selectionPreview"])
        assert stored["selectionSummary"]["files"] == 40
        assert len(json.dumps(stored)) < 4096

    def test_reconcile_of_a_gone_row_ends_the_job_expired(self, zjk, monkeypatch):
        monkeypatch.setattr(zjk, "_invoke", lambda event: {"found": False})
        assert zjk.reconcile({"backendRef": {"userId": "u", "requestId": "r"}}) == {
            "state": "EXPIRED", "stateReason": "archiveGone"}

    def test_cancel_outcomes(self, zjk, monkeypatch):
        job = {"backendRef": {"userId": "u", "requestId": "r"}}
        monkeypatch.setattr(zjk, "_invoke", lambda event: {"result": "cancelled"})
        assert zjk.cancel(job) == "cancelled"
        for result in ("ended", "notFound"):
            monkeypatch.setattr(zjk, "_invoke", lambda event, r=result: {"result": r})
            assert zjk.cancel(job) == "not_cancellable"

    @pytest.mark.parametrize("status,allowed", [(400, True), (404, True), (409, True), (429, True),
                                                (503, True), (500, False)])
    def test_launch_statuses(self, zjk, monkeypatch, status, allowed):
        monkeypatch.setattr(zjk, "_invoke", lambda event: {"result": "refused", "status": status,
                                                          "message": "text"})
        job = {"ownerUserId": "u", "jobId": JOB_ID, "params": {}}
        if allowed:
            with pytest.raises(zjk.JobLaunchRejected) as rejected:
                zjk.launch(job, object())
            assert rejected.value.status_code == status
        else:
            with pytest.raises(RuntimeError):
                zjk.launch(job, object())

    def test_a_function_error_is_not_a_result(self, zjk, monkeypatch):
        class Client:
            def invoke(self, **kwargs):
                return {"FunctionError": "Unhandled", "Payload": io.BytesIO(b'{"errorMessage": "x"}')}

        monkeypatch.setattr(zjk, "_lambda_client", lambda: Client())
        monkeypatch.setenv("ZIP_DOWNLOAD_SERVICE_FUNCTION_NAME", "zipFn")
        with pytest.raises(RuntimeError):
            zjk._invoke({"action": "jobReconcile"})

    def test_an_unconfigured_function_name_fails_closed(self, zjk, monkeypatch):
        monkeypatch.delenv("ZIP_DOWNLOAD_SERVICE_FUNCTION_NAME", raising=False)
        with pytest.raises(RuntimeError):
            zjk._invoke({"action": "jobReconcile"})

    def test_the_module_has_no_import_time_aws_dependency(self):
        source = open(os.path.join(h.BACKEND, "common", "zipJobKind.py")).read()
        top = source.split("_clients: Dict")[0]
        assert "import boto3" not in top


class TestTheArchiveLink:
    """outputs / output_url: a /jobs-only client downloads the archive with the download URL route's own
    checks, signing code and audit record."""

    @pytest.fixture
    def framework(self, env, monkeypatch):
        return _framework(env, monkeypatch)

    def _finished(self, f, user="alice"):
        job, _ = f.service.create_job(f.ctx(user_id=user, enforcer=f.enforcer), "core.ZipDownload",
                                      {"databaseId": "db1", "assetId": "asset1", **FILE_SELECTION})
        request_id = f.env.jobs.items[job["jobId"]]["backendRef"]["requestId"]
        row = f.env.zip.items[(user, request_id)]
        row.update(status="SUCCEEDED", archiveSizeBytes=4242, archiveFileName="engine.zip")
        f.env.s3.add(row["archiveKey"], size=4242, bucket=h.AUX)
        h.write_resolved_manifest(f.env, row)
        f.env.jobs.items[job["jobId"]].update(updatedAt=1, reconciledAt=1)
        return job, row

    def _ctx(self, f, user="alice"):
        return f.ctx(user_id=user, enforcer=f.enforcer)

    def test_the_owner_gets_a_link_from_the_zip_signing_code(self, framework):
        f = framework
        job, row = self._finished(f)
        seen = f.service.get_job(self._ctx(f), job["jobId"])
        assert seen["outputs"] == [{"id": "archive", "type": "archive", "fileName": "engine.zip",
                                    "sizeBytes": 4242}]
        f.env.audit.reset_mock()
        link = f.service.output_url(self._ctx(f), job["jobId"], "archive")
        assert link["url"].startswith("https://") and link["outputId"] == "archive"
        assert 1 <= link["expiresInSeconds"] <= 3600 and link["expiresInSeconds"] == 900
        op, params, expires = f.env.s3.presigned[-1]
        assert params["Key"] == row["archiveKey"] and expires == 900
        assert params["ResponseContentDisposition"].startswith("attachment; filename=")
        issued = [c.kwargs for c in f.env.audit.call_args_list if c.args[1] == "zipDownloadUrl"]
        assert len(issued) == 1 and issued[0]["bytes"] == 4242 and issued[0]["on_behalf_of"] == "alice"
        assert issued[0]["details"] == {"via": "jobs"}
        assert "X-Amz-Signature" not in json_dumps(f.env.audit.call_args_list)

    def test_another_reader_needs_the_file_download_route(self, framework):
        f = framework
        job, _row = self._finished(f)
        f.enforcer.denied_routes.add(("POST", "/database/db1/assets/asset1/download"))
        with pytest.raises(f.errors) as hidden:
            f.service.output_url(self._ctx(f, "bob"), job["jobId"], "archive")
        assert hidden.value.status_code == 404
        assert f.enforcer.routes_checked[-1] == ("POST", "/database/db1/assets/asset1/download")
        f.enforcer.denied_routes.clear()
        f.env.audit.reset_mock()
        link = f.service.output_url(self._ctx(f, "bob"), job["jobId"], "archive")
        assert link["url"].startswith("https://")
        issued = [c.kwargs for c in f.env.audit.call_args_list if c.args[1] == "zipDownloadUrl"]
        assert issued[0]["details"] == {"shared": True, "requestedBy": "alice", "downloadedBy": "bob",
                                        "via": "jobs"}

    def test_another_reader_without_the_job_grant_gets_404(self, framework):
        f = framework
        job, _row = self._finished(f)
        f.enforcer.job_grant = False
        with pytest.raises(f.errors) as hidden:
            f.service.output_url(self._ctx(f, "bob"), job["jobId"], "archive")
        assert hidden.value.status_code == 404
        assert f.env.s3.presigned == []

    def test_a_member_no_longer_downloadable_is_refused_as_on_the_route(self, framework):
        f = framework
        job, _row = self._finished(f)
        f.env.s3.objects.pop((h.ASSET_BUCKET, "xasset1/a.glb"))
        with pytest.raises(f.errors) as refused:
            f.service.output_url(self._ctx(f), job["jobId"], "archive")
        assert (refused.value.status_code, refused.value.message) == (400, f.env.zd.MSG_ARCHIVE_FILE_UNAVAILABLE)
        assert f.env.s3.presigned == []

    def test_a_job_not_finished_is_409_and_lists_no_output(self, framework):
        f = framework
        job, _ = f.service.create_job(self._ctx(f), "core.ZipDownload",
                                      {"databaseId": "db1", "assetId": "asset1", **FILE_SELECTION})
        assert f.service.get_job(self._ctx(f), job["jobId"])["outputs"] == []
        with pytest.raises(f.errors) as busy:
            f.service.output_url(self._ctx(f), job["jobId"], "archive")
        assert busy.value.status_code == 409

    def test_a_gone_archive_is_404_not_410(self, framework):
        f = framework
        job, row = self._finished(f)
        f.env.s3.objects.pop((h.AUX, row["archiveKey"]))
        with pytest.raises(f.errors) as gone:
            f.service.output_url(self._ctx(f), job["jobId"], "archive")
        assert gone.value.status_code == 404

    def test_an_unknown_output_is_404(self, framework):
        f = framework
        job, _row = self._finished(f)
        with pytest.raises(f.errors) as missing:
            f.service.output_url(self._ctx(f), job["jobId"], "manifest")
        assert missing.value.status_code == 404

    def test_the_link_lifetime_stays_inside_the_contract(self, env):
        assert 1 <= env.svc.JOB_OUTPUT_LINK_SECONDS <= 3600

    def test_the_action_refuses_another_users_archive_without_the_route_decision(self, env):
        request_id = h.body_of(_create(env))["requestId"]
        answer = _internal(env, "jobOutputUrl", userId="alice", requestId=request_id, callerUserId="bob",
                           mayDownloadFromAsset=False)
        assert answer == {"result": "notFound"}
        assert _internal(env, "jobOutputUrl", userId="alice", requestId=request_id) == {"result": "notFound"}


def json_dumps(calls):
    return json.dumps([c.kwargs for c in calls], default=str)


class TestWave2Fixes:
    """D-H1 (a launch whose answer was lost), D-M2 (a mirror write that failed), D-M3 (the jobs table
    resolved lazily) and S-6 (the zip service writes only its own kind's rows)."""

    @pytest.fixture
    def framework(self, env, monkeypatch):
        return _framework(env, monkeypatch)

    def _ctx(self, f, user="alice"):
        return f.ctx(user_id=user, enforcer=f.enforcer)

    def _lose_launch_answer(self, f, job_id, age=0):
        """The launch answer never reached the row: no backendRef, as when the jobs Lambda was cut
        after the zip service had created the request."""
        row = f.env.jobs.items[job_id]
        row.pop("backendRef", None)
        import time as _time
        now = int(_time.time())
        row.update(createdAt=now - age, updatedAt=1, reconciledAt=1)

    SETTLED = 90  # past the framework's launch settle window (60 s), inside the kind's lost window (120 s)

    def test_the_launch_read_timeout_is_below_the_jobs_lambda_timeout(self, env):
        # The jobs function runs at the API timeout, 29 s by default (infra config.ts).
        assert env.zjk.INVOKE_READ_TIMEOUT_SECONDS < 29
        assert env.zjk.invoke_config.read_timeout == env.zjk.INVOKE_READ_TIMEOUT_SECONDS

    def test_a_lost_launch_answer_is_adopted_by_job_id(self, framework):
        f = framework
        job, _ = f.service.create_job(self._ctx(f), "core.ZipDownload",
                                      {"databaseId": "db1", "assetId": "asset1", **FILE_SELECTION})
        request_id = f.env.jobs.items[job["jobId"]]["backendRef"]["requestId"]
        self._lose_launch_answer(f, job["jobId"], age=self.SETTLED)
        f.env.zip.items[("alice", request_id)].update(status="RUNNING", filesDone=1, filesTotal=2)
        seen = f.service.get_job(self._ctx(f), job["jobId"])
        assert seen["state"] == "RUNNING", "the old code answered EXPIRED archiveGone"
        assert seen["progress"]["filesDone"] == 1
        # The framework adopts the reference the kind found by job id.
        assert f.env.jobs.items[job["jobId"]]["backendRef"] == {"userId": "alice", "requestId": request_id}

    def test_a_lost_launch_answer_can_still_be_cancelled(self, framework):
        f = framework
        job, _ = f.service.create_job(self._ctx(f), "core.ZipDownload",
                                      {"databaseId": "db1", "assetId": "asset1", **FILE_SELECTION})
        request_id = f.env.jobs.items[job["jobId"]]["backendRef"]["requestId"]
        self._lose_launch_answer(f, job["jobId"])
        cancelled = f.service.cancel_job(self._ctx(f), job["jobId"])
        assert cancelled["state"] == "CANCELLED"
        assert f.env.zip.items[("alice", request_id)]["status"] == "CANCELLED"

    def test_no_request_for_the_job_ends_it_failed_after_the_launch_window(self, framework):
        f = framework
        job, _ = f.service.create_job(self._ctx(f), "core.ZipDownload",
                                      {"databaseId": "db1", "assetId": "asset1", **FILE_SELECTION})
        f.env.zip.items.clear()
        self._lose_launch_answer(f, job["jobId"], age=self.SETTLED)
        assert f.service.get_job(self._ctx(f), job["jobId"])["state"] == "QUEUED", "inside the window"
        self._lose_launch_answer(f, job["jobId"], age=f.zjk.LAUNCH_LOST_AFTER_SECONDS + 60)
        seen = f.service.get_job(self._ctx(f), job["jobId"])
        assert (seen["state"], seen["stateReason"]) == ("FAILED", "launchLost"), "never EXPIRED"

    def test_a_gone_zip_row_of_a_recorded_request_is_still_expired(self, framework):
        f = framework
        job, _ = f.service.create_job(self._ctx(f), "core.ZipDownload",
                                      {"databaseId": "db1", "assetId": "asset1", **FILE_SELECTION})
        f.env.zip.items.clear()
        f.env.jobs.items[job["jobId"]].update(updatedAt=1, reconciledAt=1)
        seen = f.service.get_job(self._ctx(f), job["jobId"])
        assert (seen["state"], seen["stateReason"]) == ("EXPIRED", "archiveGone")

    def test_a_failed_mirror_write_is_made_good_when_the_download_ends(self, env):
        with patch.object(env.jobs, "put_item", side_effect=RuntimeError("table unavailable")):
            request_id = h.body_of(_create(env))["requestId"]
        row = env.zip.items[("alice", request_id)]
        assert env.jobs.items == {}
        row.update(status="SUCCEEDED", archiveSizeBytes=7, archiveFileName="a.zip")
        h.AUTH.user = "alice"
        env.svc.lambda_handler(h.api_event("GET", "/download/zip", {}), None)
        job = env.jobs.items[row["jobId"]]
        assert (job["kind"], job["state"], job["ownerUserId"]) == ("core.ZipDownload", "SUCCEEDED", "alice")
        assert job["backendRef"] == {"userId": "alice", "requestId": request_id}
        assert "ownerOpenKey" not in job and job["expiresAt"] == job["endedAt"] + 7 * 24 * 3600
        assert env.zip.items[("alice", request_id)]["jobSyncedAt"]

    def test_the_sync_mark_is_set_only_once_the_job_row_matches(self, env):
        with patch.object(env.jobs, "put_item", side_effect=RuntimeError("table unavailable")):
            request_id = h.body_of(_create(env))["requestId"]
            env.zip.items[("alice", request_id)]["status"] = "FAILED"
            h.AUTH.user = "alice"
            env.svc.lambda_handler(h.api_event("GET", "/download/zip", {}), None)
        assert "jobSyncedAt" not in env.zip.items[("alice", request_id)], "the old code marked it anyway"
        env.svc.lambda_handler(h.api_event("GET", "/download/zip", {}), None)
        assert env.zip.items[("alice", request_id)]["jobSyncedAt"]
        assert next(iter(env.jobs.items.values()))["state"] == "FAILED"

    def test_the_shipped_routes_work_when_the_jobs_table_cannot_be_resolved(self, env, monkeypatch):
        monkeypatch.setattr(env.svc, "jobs_store", None)

        def unresolved(key):
            if key == env.svc.ResourceKeys.JOBS_STORAGE_TABLE:
                raise KeyError("jobsStorage")
            return "resolved"

        monkeypatch.setattr(env.svc, "get_table_name", unresolved)
        response = _create(env)
        assert response["statusCode"] == 200 and env.jobs.items == {}

    def test_the_jobs_table_is_not_resolved_at_import(self):
        import ast
        tree = ast.parse(open(os.path.join(h.BACKEND, "handlers", "assets", "zipDownloadService.py")).read())
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "jobs_store" for t in node.targets):
                assert isinstance(node.value, ast.Constant) and node.value.value is None

    def test_the_sync_never_writes_another_kinds_or_users_row(self, env):
        request_id = h.body_of(_create(env))["requestId"]
        row = env.zip.items[("alice", request_id)]
        job = env.jobs.items[row["jobId"]]
        for field, value in (("kind", "custom.Other"), ("ownerUserId", "mallory")):
            saved = dict(job)
            job[field] = value
            row.update(status="SUCCEEDED")
            row.pop("jobSyncedAt", None)
            before = json.dumps(job, sort_keys=True)
            h.AUTH.user = "alice"
            env.svc.lambda_handler(h.api_event("GET", "/download/zip", {}), None)
            assert json.dumps(env.jobs.items[row["jobId"]], sort_keys=True) == before
            assert len(env.jobs.items) == 1, "no second row either"
            job.clear()
            job.update(saved)


class TestTheShippedRouteChecks:
    """S-1: a role an administrator denied a shipped zip route reaches the same work through /jobs
    neither. Each test denies one route while the asset GET and the job grant still allow."""

    @pytest.fixture
    def framework(self, env, monkeypatch):
        return _framework(env, monkeypatch)

    def _ctx(self, f, user="alice"):
        return f.ctx(user_id=user, enforcer=f.enforcer)

    def _create(self, f, user="alice"):
        return f.service.create_job(self._ctx(f, user), "core.ZipDownload",
                                    {"databaseId": "db1", "assetId": "asset1", **FILE_SELECTION})[0]

    def test_create_needs_the_zip_create_route(self, framework):
        f = framework
        f.enforcer.denied_routes.add(("POST", "/database/db1/assets/asset1/download/zip"))
        with pytest.raises(f.errors) as denied:
            self._create(f)
        assert denied.value.status_code == 403
        assert f.env.zip.items == {} and f.env.jobs.items == {}

    def test_another_users_job_needs_the_all_users_route(self, framework):
        f = framework
        job = self._create(f)
        listed, _ = f.service.list_all_users(self._ctx(f, "bob"), 25, None, "db1", "asset1")
        assert [j["jobId"] for j in listed] == [job["jobId"]]
        f.enforcer.denied_routes.add(("GET", "/database/db1/assets/asset1/download/zip-all-users"))
        listed, _ = f.service.list_all_users(self._ctx(f, "bob"), 25, None, "db1", "asset1")
        assert listed == [], "not listed"
        with pytest.raises(f.errors) as hidden:
            f.service.output_url(self._ctx(f, "bob"), job["jobId"], "archive")
        assert hidden.value.status_code == 404

    def test_the_owner_does_not_need_the_all_users_route(self, framework):
        f = framework
        f.enforcer.denied_routes.add(("GET", "/database/db1/assets/asset1/download/zip-all-users"))
        job = self._create(f)
        assert f.service.get_job(self._ctx(f), job["jobId"])["jobId"] == job["jobId"]

    def _finish(self, f, job):
        request_id = f.env.jobs.items[job["jobId"]]["backendRef"]["requestId"]
        row = f.env.zip.items[("alice", request_id)]
        row.update(status="SUCCEEDED", archiveSizeBytes=5, archiveFileName="a.zip")
        f.env.s3.add(row["archiveKey"], size=5, bucket=h.AUX)
        h.write_resolved_manifest(f.env, row)
        f.env.jobs.items[job["jobId"]].update(updatedAt=1, reconciledAt=1)
        return request_id

    def test_the_link_needs_the_zip_url_route_for_the_owner_and_a_reader(self, framework):
        f = framework
        job = self._create(f)
        request_id = self._finish(f, job)
        url_route = f"/database/db1/assets/asset1/download/zip/{request_id}/url"
        f.enforcer.denied_routes.add(("POST", re.escape(url_route)))
        with pytest.raises(f.errors) as owner:
            f.service.output_url(self._ctx(f), job["jobId"], "archive")
        assert owner.value.status_code == 403
        with pytest.raises(f.errors) as reader:
            f.service.output_url(self._ctx(f, "bob"), job["jobId"], "archive")
        assert reader.value.status_code == 404
        assert f.env.s3.presigned == [], "nothing signed"
        f.enforcer.denied_routes.clear()
        assert f.service.output_url(self._ctx(f), job["jobId"], "archive")["url"].startswith("https://")
        assert ("POST", url_route) in f.enforcer.routes_checked

    def test_a_lost_launch_answer_checks_the_url_route_of_the_adopted_request(self, framework):
        f = framework
        job = self._create(f)
        request_id = self._finish(f, job)
        f.env.jobs.items[job["jobId"]].pop("backendRef")
        link = f.service.output_url(self._ctx(f), job["jobId"], "archive")
        assert link["url"].startswith("https://")
        assert ("POST", f"/database/db1/assets/asset1/download/zip/{request_id}/url") in f.enforcer.routes_checked

