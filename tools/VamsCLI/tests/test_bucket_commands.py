"""The 'vamscli bucket' commands (#1735): what reaches the APIClient, the text and --json-output views,
the feature gate, the destructive confirmation, `validate --wait`, and the registration lifecycle run
end to end through a real APIClient against a local fake of the bucket registration routes."""

import json
import uuid
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import pytest
import requests
import requests.adapters

from vamscli.main import cli
from vamscli.utils import bucket_registrations
from vamscli.utils.api_client import APIClient
from vamscli.utils.exceptions import (
    BucketRegistrationConflictError,
    BucketRegistrationNotFoundError,
    BucketValidationFailedError,
    BucketValidationTimeoutError,
    InvalidBucketRegistrationError,
    PermissionDeniedError,
)

BUCKET_ID = "a1b2c3d4-e5f6-7890-abcd-ef1234567890"
ROW = {
    "bucketId": BUCKET_ID, "bucketName": "site-scans", "baseAssetsPrefix": "projects/", "isDefault": False,
    "bucketRegion": "us-east-1", "bucketAccountId": None, "isAccelerated": False, "source": "runtime",
    "status": "pending", "assetLayout": "{databaseId}/{assetId}", "autoCreateAssets": True,
    "autoCreateDatabases": False, "defaultSyncDatabaseId": "scans", "tagSyncedObjects": True,
    "bucketKmsKeyArn": None, "description": "Site scans", "registeredAt": "2026-12-23T10:00:00+00:00", "activatedAt": None,
    "adoptedAt": None, "retiredAt": None,
    "transitions": [{"at": "2026-12-23T10:00:00+00:00", "from": "none", "to": "runtime:pending", "by": "admin"}],
    "validation": None,
}
# A made-up key ARN (not a credential) and the row a duplicate names, for `bucket get`.
FIXTURE_KMS_KEY_ARN = "arn:aws:kms:us-east-1:123456789012:key/0f1e2d3c-4b5a-4968-8776-655443322110"  # public-text: fixture
DUPLICATE_BUCKET_ID = "11111111-1111-4111-8111-111111111111"
CHECKS_PASSED = [{"check": "ownerAndRegion", "result": "pass", "reason": None},
                 {"check": "accessLogging", "result": "warn", "reason": "Server access logging is off"}]
CHECKS_FAILED = [{"check": "ownerAndRegion", "result": "pass", "reason": None},
                 {"check": "versioning", "result": "fail", "reason": "Versioning is not enabled"}]

# The API's fixed reasons, from the one copy the backend's tests hold to bucketService.py.
from tests.bucket_refusals import (  # noqa: E402
    MSG_ALREADY_REGISTERED,
    MSG_DELETE_ACTIVE,
    MSG_ENABLE_VALIDATION_RUNNING,
    MSG_NOT_FOUND,
    MSG_NOT_VALIDATED,
    MSG_STATIC,
    MSG_VALIDATION_RUNNING,
)


def _invoke(cli_runner, *args):
    return cli_runner.invoke(cli, ["bucket", *args])


# --- A local fake of the bucket registration routes -------------------------------------------------


class _BucketDeployment(requests.adapters.BaseAdapter):
    """The bucket registration routes of one deployment, with the states and refusals of
    handlers/buckets/bucketService.py: a new registration is pending; enabling needs a passed
    validation of the current settings; a validation run ends on the `run_reads`-th read after it
    started with `run_outcome`; delete refuses an active row, removes one that was never active and
    disconnects one that was; ids in `deny_put` answer the handler's 403 to PUT and DELETE."""

    def __init__(self, run_outcome="passed", run_reads=2):
        super().__init__()
        self.rows = {}
        self.sent = []
        self.run_outcome = run_outcome
        self.run_reads = run_reads
        self.deny_put = set()
        self._reads_left = {}

    def _answer(self, request, status, body):
        response = requests.Response()
        response.status_code = status
        response.headers["Content-Type"] = "application/json"
        response._content = json.dumps(body).encode("utf-8")
        response.url = request.url
        response.request = request
        return response

    def send(self, request, stream=False, timeout=None, verify=True, cert=None, proxies=None):
        self.sent.append(request)
        url = urlparse(request.url)
        path, method = url.path, request.method
        body = json.loads(request.body) if request.body else {}
        if path == "/buckets" and method == "GET":
            return self._list(request, parse_qs(url.query))
        if path == "/buckets/register" and method == "POST":
            return self._register(request, body)
        parts = path.strip("/").split("/")
        if len(parts) >= 2 and parts[0] == "buckets":
            row = self.rows.get(parts[1])
            if row is None:
                return self._answer(request, 404, {"message": MSG_NOT_FOUND})
            if len(parts) == 3 and parts[2] == "validate" and method == "POST":
                return self._validate(request, row)
            if len(parts) == 2:
                if method == "GET":
                    return self._get(request, row)
                if method in ("PUT", "DELETE") and row["bucketId"] in self.deny_put:
                    return self._answer(request, 403, {"message": "Not Authorized"})
                if method == "PUT":
                    return self._update(request, row, body)
                if method == "DELETE":
                    return self._delete(request, row)
        return self._answer(request, 404, {"message": "Route not found"})

    def close(self):
        pass

    def _list(self, request, query):
        inactive = query.get("showInactive") == ["true"]
        items = [dict(row, validation=None) for row in self.rows.values()
                 if inactive or row["status"] == "active"]
        for item in items:
            item.pop("validation")
        return self._answer(request, 200, {"Items": items, "NextToken": None})

    def _register(self, request, body):
        location = (body["bucketName"], body.get("baseAssetsPrefix", "/"))
        for row in self.rows.values():
            if (row["bucketName"], row["baseAssetsPrefix"]) == location:
                if row["status"] != "disconnected":
                    return self._answer(request, 409, {"message": MSG_ALREADY_REGISTERED})
                row.update(status="pending", retiredAt=None, validation=None)
                return self._answer(request, 200, {"message": "Bucket registration revived", "revived": True,
                                                   "bucket": row, "nextSteps": ["Validate it.", "Enable it."]})
        row = dict(ROW, bucketId=str(uuid.uuid4()), bucketName=location[0], baseAssetsPrefix=location[1],
                   bucketRegion=body["bucketRegion"], defaultSyncDatabaseId=body["defaultSyncDatabaseId"],
                   description=body.get("description"), validation=None)
        self.rows[row["bucketId"]] = row
        return self._answer(request, 201, {"message": "Bucket registered", "revived": False, "bucket": row,
                                           "nextSteps": ["Allow this deployment's roles on the bucket.",
                                                         "Run POST /buckets/{bucketId}/validate."]})

    def _get(self, request, row):
        validation = row.get("validation")
        if validation and validation["state"] == "running":
            left = self._reads_left[row["bucketId"]] - 1
            self._reads_left[row["bucketId"]] = left
            if left <= 0 and self.run_outcome != "never":
                checks = CHECKS_PASSED if self.run_outcome == "passed" else CHECKS_FAILED
                validation.update(state=self.run_outcome, finishedAt="2026-12-23T10:02:00+00:00",
                                  current=True, checks=checks)
        return self._answer(request, 200, row)

    def _validate(self, request, row):
        if row["status"] == "disconnected":
            return self._answer(request, 409, {"message": "This registration is disconnected"})
        if row.get("validation") and row["validation"]["state"] == "running":
            return self._answer(request, 409, {"message": MSG_VALIDATION_RUNNING})
        run_id = str(uuid.uuid4())
        row["validation"] = {"runId": run_id, "state": "running", "startedAt": "2026-12-23T10:00:30+00:00",
                             "finishedAt": None, "current": True, "checks": []}
        self._reads_left[row["bucketId"]] = self.run_reads
        return self._answer(request, 202, {"message": "Validation started", "bucketId": row["bucketId"],
                                           "runId": run_id})

    def _update(self, request, row, body):
        if row["source"] != "runtime":
            return self._answer(request, 400, {"message": MSG_STATIC})
        target = body.get("status")
        if target == "active":
            validation = row.get("validation") or {}
            # The API refuses an enable while a run is going before it looks at the latest result.
            if validation.get("state") == "running":
                return self._answer(request, 409, {"message": MSG_ENABLE_VALIDATION_RUNNING})
            if validation.get("state") != "passed" or not validation.get("current"):
                return self._answer(request, 409, {"message": MSG_NOT_VALIDATED})
            row["activatedAt"] = row["activatedAt"] or "2026-12-23T10:03:00+00:00"
            row["status"] = "active"
        elif target == "disabled":
            if row["status"] == "pending":
                return self._answer(request, 409, {
                    "message": "This registration cannot change from pending to disabled"})
            row["status"] = "disabled"
        for key in ("defaultSyncDatabaseId", "autoCreateAssets", "autoCreateDatabases", "tagSyncedObjects",
                    "description"):
            if key in body:
                row[key] = body[key]
        return self._answer(request, 200, {"message": "Bucket registration updated", "bucket": row})

    def _delete(self, request, row):
        if row["status"] == "active":
            return self._answer(request, 409, {"message": MSG_DELETE_ACTIVE})
        if row["status"] == "disconnected":
            return self._answer(request, 409, {"message": "This registration is disconnected"})
        if row["activatedAt"] is None:
            del self.rows[row["bucketId"]]
            return self._answer(request, 200, {"message": "Bucket registration removed",
                                               "bucketId": row["bucketId"], "action": "removed"})
        row.update(status="disconnected", retiredAt="2026-12-23T11:00:00+00:00")
        return self._answer(request, 200, {"message": "Bucket registration disconnected",
                                           "bucketId": row["bucketId"], "action": "disconnected"})


def _real_client(deployment):
    profile_manager = MagicMock()
    profile_manager.is_override_token.return_value = False
    profile_manager.is_token_expired.return_value = False
    profile_manager.load_auth_profile.return_value = {"access_token": "t"}
    profile_manager.get_feature_switches_info.return_value = {
        "has_feature_switches": True, "enabled": ["RUNTIMEBUCKETS", "AUTHPROVIDER_COGNITO"]}
    client = APIClient("https://api.example.com", profile_manager=profile_manager)
    client.session.mount("https://", deployment)
    return client


@pytest.fixture
def deployment(generic_command_mocks):
    """The fake deployment behind a real APIClient for every `bucket` command; the waits do not sleep."""
    fake = _BucketDeployment()
    with generic_command_mocks("bucket") as mocks, \
            patch.object(bucket_registrations, "_sleep", lambda seconds: None):
        mocks["patches"]["cmd_api"].side_effect = lambda *a, **k: _real_client(fake)
        fake.mocks = mocks
        yield fake


def _json(result):
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


REGISTER = ["register", "--bucket-name", "site-scans", "--bucket-region", "us-east-1",
            "--default-sync-database-id", "scans", "--base-assets-prefix", "projects/"]


class TestLifecycleAgainstTheFakeApi:
    """The lifecycle of a registration: register, validate --wait, enable; disable, delete (disconnected); a
    registration never enabled is removed; the 409s and the 403 answer with the API's own reason."""

    def test_register_validate_wait_enable_disable_delete_disconnects(self, cli_runner, deployment):
        registered = _json(_invoke(cli_runner, *REGISTER, "--json-output"))
        bucket_id = registered["bucket"]["bucketId"]
        assert registered["revived"] is False and registered["bucket"]["status"] == "pending"
        assert registered["nextSteps"]

        validated = _json(_invoke(cli_runner, "validate", "-b", bucket_id, "--wait", "--json-output"))
        assert validated["bucketId"] == bucket_id and validated["runId"]
        assert validated["validation"]["state"] == "passed"
        assert validated["validation"]["runId"] == validated["runId"]
        # Control: the wait read the registration more than once (the run ended on its second read).
        gets = [r for r in deployment.sent if r.method == "GET" and r.url.endswith(bucket_id)]
        assert len(gets) == deployment.run_reads

        enabled = _json(_invoke(cli_runner, "enable", "-b", bucket_id, "--json-output"))
        assert enabled["bucket"]["status"] == "active"
        assert json.loads(deployment.sent[-1].body) == {"status": "active"}

        disabled = _json(_invoke(cli_runner, "disable", "-b", bucket_id, "--json-output"))
        assert disabled["bucket"]["status"] == "disabled"

        deleted = _json(_invoke(cli_runner, "delete", "-b", bucket_id, "--confirm", "--json-output"))
        assert deleted == {"message": "Bucket registration disconnected", "bucketId": bucket_id,
                           "action": "disconnected"}
        assert deployment.rows[bucket_id]["status"] == "disconnected"

        listed = _json(_invoke(cli_runner, "list", "--show-inactive", "--json-output"))
        assert [row["status"] for row in listed["Items"]] == ["disconnected"]
        # Without --show-inactive the disconnected row is not listed.
        assert _json(_invoke(cli_runner, "list", "--json-output"))["Items"] == []

    def test_the_text_views_say_what_happened(self, cli_runner, deployment):
        result = _invoke(cli_runner, *REGISTER)
        assert result.exit_code == 0, result.output
        bucket_id = next(iter(deployment.rows))
        assert "Bucket registered" in result.output and "Status: Pending" in result.output
        assert f"vamscli bucket validate -b {bucket_id} --wait" in result.output

        result = _invoke(cli_runner, "validate", "-b", bucket_id, "--wait")
        assert result.exit_code == 0, result.output
        assert "passed" in result.output
        assert "✓ Owner and Region (ownerAndRegion): Passed" in result.output
        assert "! Access logging (accessLogging): Warning - Server access logging is off" in result.output

        result = _invoke(cli_runner, "enable", "-b", bucket_id)
        assert result.exit_code == 0
        # [control] Enable says nothing about files written while disabled.
        assert "not added to VAMS" not in result.output
        result = _invoke(cli_runner, "disable", "-b", bucket_id)
        assert result.exit_code == 0
        # Disable says what happens to files written while the registration is disabled.
        assert ("Files written to the bucket while the registration is disabled are not added to VAMS and stay "
                "in the bucket; enabling it again does not add them. A file written into an existing asset's "
                "folder shows in that asset's file list once the registration is enabled again, without "
                "metadata or a search entry.") in result.output
        result = _invoke(cli_runner, "delete", "-b", bucket_id, "--confirm")
        assert result.exit_code == 0, result.output
        assert "Disconnected: the registration was active" in result.output

        result = _invoke(cli_runner, "get", "-b", bucket_id)
        assert result.exit_code == 0, result.output
        assert "Status: Disconnected" in result.output
        assert "History: Registered on 2026-12-23, enabled on 2026-12-23, deleted on 2026-12-23" in result.output
        assert "Run ID:" in result.output

    def test_a_passed_run_says_to_enable_only_a_pending_or_disabled_registration(self, cli_runner, deployment):
        """The enable hint after `validate --wait` follows the registration's status as the wait read it:
        pending and disabled registrations are turned on next, an active one already is."""
        bucket_id = _json(_invoke(cli_runner, *REGISTER, "--json-output"))["bucket"]["bucketId"]
        hint = f"Turn it on with 'vamscli bucket enable -b {bucket_id}'."
        seen = {}
        for status, change in (("pending", None), ("active", "enable"), ("disabled", "disable")):
            if change:
                _json(_invoke(cli_runner, change, "-b", bucket_id, "--json-output"))
            assert deployment.rows[bucket_id]["status"] == status
            result = _invoke(cli_runner, "validate", "-b", bucket_id, "--wait")
            assert result.exit_code == 0, result.output
            # [control] Each run passed and printed its checks.
            assert f"of bucket registration '{bucket_id}' passed." in result.output
            assert "✓ Owner and Region (ownerAndRegion): Passed" in result.output
            seen[status] = hint in result.output
        assert seen == {"pending": True, "active": False, "disabled": True}

        # The JSON answer is the same with every status (the hint is text only).
        validated = _json(_invoke(cli_runner, "validate", "-b", bucket_id, "--wait", "--json-output"))
        assert set(validated) == {"message", "bucketId", "runId", "validation"}

    def test_a_registration_never_enabled_is_removed(self, cli_runner, deployment):
        bucket_id = _json(_invoke(cli_runner, *REGISTER, "--json-output"))["bucket"]["bucketId"]
        deleted = _json(_invoke(cli_runner, "delete", "-b", bucket_id, "--confirm", "--json-output"))
        assert deleted["action"] == "removed" and bucket_id not in deployment.rows

        result = _invoke(cli_runner, *REGISTER)
        bucket_id = next(iter(deployment.rows))
        result = _invoke(cli_runner, "delete", "-b", bucket_id, "--confirm")
        assert result.exit_code == 0, result.output
        assert "Removed: the registration was never active" in result.output

    def test_registering_a_deleted_location_again_revives_it(self, cli_runner, deployment):
        first = _json(_invoke(cli_runner, *REGISTER, "--json-output"))["bucket"]["bucketId"]
        _json(_invoke(cli_runner, "validate", "-b", first, "--wait", "--json-output"))
        _json(_invoke(cli_runner, "enable", "-b", first, "--json-output"))
        _json(_invoke(cli_runner, "disable", "-b", first, "--json-output"))
        _json(_invoke(cli_runner, "delete", "-b", first, "--confirm", "--json-output"))

        result = _invoke(cli_runner, *REGISTER)
        assert result.exit_code == 0, result.output
        assert "This location was registered before; it keeps its ID, layout and assets." in result.output
        assert deployment.rows[first]["status"] == "pending"

    def test_enable_before_validation_is_the_apis_409_with_the_validate_hint(self, cli_runner, deployment):
        bucket_id = _json(_invoke(cli_runner, *REGISTER, "--json-output"))["bucket"]["bucketId"]

        result = _invoke(cli_runner, "enable", "-b", bucket_id)
        assert result.exit_code == 1
        assert MSG_NOT_VALIDATED in result.output
        assert f"vamscli bucket validate -b {bucket_id} --wait" in result.output

        result = _invoke(cli_runner, "enable", "-b", bucket_id, "--json-output")
        assert result.exit_code == 1
        error = json.loads(result.stdout)
        assert error["error"] == f"Bucket registration conflict: {MSG_NOT_VALIDATED}"
        assert error["error_type"] == "APIError"

    def test_enable_while_a_validation_runs_is_the_apis_409_with_the_follow_the_run_hint(self, cli_runner,
                                                                                          deployment):
        bucket_id = _json(_invoke(cli_runner, *REGISTER, "--json-output"))["bucket"]["bucketId"]
        _json(_invoke(cli_runner, "validate", "-b", bucket_id, "--json-output"))

        result = _invoke(cli_runner, "enable", "-b", bucket_id)
        assert result.exit_code == 1
        assert MSG_ENABLE_VALIDATION_RUNNING in result.output
        assert f"vamscli bucket get -b {bucket_id}" in result.output
        assert "vamscli bucket validate" not in result.output
        assert deployment.rows[bucket_id]["status"] == "pending"

        result = _invoke(cli_runner, "enable", "-b", bucket_id, "--json-output")
        assert result.exit_code == 1
        assert json.loads(result.stdout)["error"] == f"Bucket registration conflict: {MSG_ENABLE_VALIDATION_RUNNING}"

    def test_registering_the_same_location_twice_is_the_apis_409(self, cli_runner, deployment):
        _json(_invoke(cli_runner, *REGISTER, "--json-output"))
        result = _invoke(cli_runner, *REGISTER, "--json-output")
        assert result.exit_code == 1
        assert json.loads(result.stdout)["error"] == f"Bucket registration conflict: {MSG_ALREADY_REGISTERED}"

    def test_deleting_an_active_registration_is_the_apis_409_with_the_disable_hint(self, cli_runner, deployment):
        bucket_id = _json(_invoke(cli_runner, *REGISTER, "--json-output"))["bucket"]["bucketId"]
        _json(_invoke(cli_runner, "validate", "-b", bucket_id, "--wait", "--json-output"))
        _json(_invoke(cli_runner, "enable", "-b", bucket_id, "--json-output"))

        result = _invoke(cli_runner, "delete", "-b", bucket_id, "--confirm")
        assert result.exit_code == 1
        assert MSG_DELETE_ACTIVE in result.output
        assert f"vamscli bucket disable -b {bucket_id}" in result.output
        assert deployment.rows[bucket_id]["status"] == "active"

    def test_a_second_validation_while_one_runs_is_the_apis_409(self, cli_runner, deployment):
        bucket_id = _json(_invoke(cli_runner, *REGISTER, "--json-output"))["bucket"]["bucketId"]
        _json(_invoke(cli_runner, "validate", "-b", bucket_id, "--json-output"))
        result = _invoke(cli_runner, "validate", "-b", bucket_id, "--json-output")
        assert result.exit_code == 1
        assert MSG_VALIDATION_RUNNING in json.loads(result.stdout)["error"]

    def test_a_role_the_api_refuses_gets_the_apis_403(self, cli_runner, deployment, monkeypatch):
        bucket_id = _json(_invoke(cli_runner, *REGISTER, "--json-output"))["bucket"]["bucketId"]
        deployment.deny_put.add(bucket_id)

        # A 403 is a global error: the command lets PermissionDeniedError through (CLI Rule 1) and the
        # handler of main() reports it; run it through that handler for the --json-output document.
        from tests.test_api_403_classification import _handled

        for argv in (["disable", "-b", bucket_id, "--json-output"], ["delete", "-b", bucket_id, "--confirm"]):
            result = _invoke(cli_runner, *argv)
            assert result.exit_code == 1
            assert isinstance(result.exception, PermissionDeniedError), repr(result.exception)
            assert str(result.exception) == "Access forbidden. Not Authorized"
        document = json.loads(_handled(monkeypatch, result.exception, json_mode=True))
        assert document["error"] == "Permission Denied: Access forbidden. Not Authorized"
        assert document["error_type"] == "PermissionDeniedError"
        assert deployment.rows[bucket_id]["status"] == "pending"

    def test_a_registration_the_role_cannot_read_is_not_found(self, cli_runner, deployment):
        result = _invoke(cli_runner, "get", "-b", BUCKET_ID)
        assert result.exit_code == 1
        assert f"Bucket not found: '{BUCKET_ID}' (no such registration, or your role may not read it)" \
            in result.output
        assert "vamscli bucket list --show-inactive" in result.output

    def test_a_failed_run_exits_1_with_its_checks(self, cli_runner, deployment):
        deployment.run_outcome = "failed"
        bucket_id = _json(_invoke(cli_runner, *REGISTER, "--json-output"))["bucket"]["bucketId"]

        result = _invoke(cli_runner, "validate", "-b", bucket_id, "--wait", "--json-output")
        assert result.exit_code == 1
        error = json.loads(result.stdout)
        assert error["error"].endswith("failed: Versioning")
        assert error["bucketId"] == bucket_id and error["state"] == "failed"
        assert error["checks"] == CHECKS_FAILED

        deployment.rows[bucket_id]["validation"] = None
        result = _invoke(cli_runner, "validate", "-b", bucket_id, "--wait")
        assert result.exit_code == 1
        assert "✗ Versioning (versioning): Failed - Versioning is not enabled" in result.output
        assert "Fix every failed check" in result.output

    def test_a_wait_that_runs_out_exits_1_and_names_the_run(self, cli_runner, deployment):
        deployment.run_outcome = "never"
        bucket_id = _json(_invoke(cli_runner, *REGISTER, "--json-output"))["bucket"]["bucketId"]
        ticks = iter(range(0, 10000, 30))
        with patch.object(bucket_registrations, "_now", lambda: next(ticks)):
            result = _invoke(cli_runner, "validate", "-b", bucket_id, "--wait", "--timeout", "60", "--json-output")
        assert result.exit_code == 1
        error = json.loads(result.stdout)
        assert "is still running after 60 seconds; it keeps running" in error["error"]
        assert error["bucketId"] == bucket_id and error["state"] == "running" and error["runId"]

    def test_database_list_buckets_keeps_its_shape_and_takes_show_inactive(self, cli_runner, generic_command_mocks):
        fake = _BucketDeployment()
        fake.rows[BUCKET_ID] = dict(ROW)
        with generic_command_mocks("database") as mocks:
            mocks["patches"]["cmd_api"].side_effect = lambda *a, **k: _real_client(fake)
            default = _json(cli_runner.invoke(cli, ["database", "list-buckets", "--json-output"]))
            inactive = _json(cli_runner.invoke(cli, ["database", "list-buckets", "--show-inactive",
                                                     "--json-output"]))
        assert default == {"Items": [], "NextToken": None}
        assert set(inactive) == {"Items", "NextToken"} and inactive["Items"][0]["status"] == "pending"
        assert parse_qs(urlparse(fake.sent[-1].url).query) == {"showInactive": ["true"], "showDisconnected": ["true"]}
        assert "showInactive" not in urlparse(fake.sent[0].url).query


# --- Arguments reaching the APIClient --------------------------------------------------------------


class TestRequestsSent:
    def test_register_sends_only_the_options_given(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("bucket") as mocks:
            mocks["api_client"].register_bucket.return_value = {"message": "ok", "revived": False,
                                                                "bucket": ROW, "nextSteps": []}
            result = _invoke(cli_runner, "register", "--bucket-name", "b", "--bucket-region", "us-east-1",
                             "--default-sync-database-id", "db1", "--json-output")
            assert result.exit_code == 0, result.output
            assert mocks["api_client"].register_bucket.call_args.args[0] == {
                "bucketName": "b", "bucketRegion": "us-east-1", "defaultSyncDatabaseId": "db1"}

    def test_register_maps_every_option(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("bucket") as mocks:
            mocks["api_client"].register_bucket.return_value = {"message": "ok", "bucket": ROW}
            result = _invoke(cli_runner, "register", "--bucket-name", "b", "--bucket-region", "us-west-2",
                             "--default-sync-database-id", "db1", "--base-assets-prefix", "p/",
                             "--bucket-kms-key-arn", "arn:aws:kms:us-west-2:111122223333:key/k",
                             "--asset-layout", "{assetId}", "--no-auto-create-assets",
                             "--auto-create-databases", "--no-tag-synced-objects", "--description", "d")
            assert result.exit_code == 0, result.output
            assert mocks["api_client"].register_bucket.call_args.args[0] == {
                "bucketName": "b", "bucketRegion": "us-west-2", "defaultSyncDatabaseId": "db1",
                "baseAssetsPrefix": "p/", "bucketKmsKeyArn": "arn:aws:kms:us-west-2:111122223333:key/k",
                "assetLayout": "{assetId}", "autoCreateAssets": False, "autoCreateDatabases": True,
                "tagSyncedObjects": False, "description": "d"}

    def test_register_refuses_an_unknown_layout_before_any_request(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("bucket") as mocks:
            result = _invoke(cli_runner, "register", "--bucket-name", "b", "--bucket-region", "us-east-1",
                             "--default-sync-database-id", "db1", "--asset-layout", "{other}")
            assert result.exit_code == 2
            mocks["api_client"].register_bucket.assert_not_called()

    def test_update_maps_every_option(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("bucket") as mocks:
            mocks["api_client"].update_bucket.return_value = {"message": "ok", "bucket": ROW}
            result = _invoke(cli_runner, "update", "-b", BUCKET_ID, "--default-sync-database-id", "db2",
                             "--auto-create-assets", "--no-auto-create-databases", "--tag-synced-objects",
                             "--description", "new", "--bucket-kms-key-arn",
                             "arn:aws:kms:us-east-1:111122223333:key/k", "--json-output")
            assert result.exit_code == 0, result.output
            assert mocks["api_client"].update_bucket.call_args.args == (BUCKET_ID, {
                "defaultSyncDatabaseId": "db2", "autoCreateAssets": True, "autoCreateDatabases": False,
                "tagSyncedObjects": True, "description": "new",
                "bucketKmsKeyArn": "arn:aws:kms:us-east-1:111122223333:key/k"})

    def test_update_remove_kms_key_sends_the_empty_string(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("bucket") as mocks:
            mocks["api_client"].update_bucket.return_value = {"message": "ok", "bucket": ROW}
            result = _invoke(cli_runner, "update", "-b", BUCKET_ID, "--remove-bucket-kms-key")
            assert result.exit_code == 0, result.output
            assert mocks["api_client"].update_bucket.call_args.args == (BUCKET_ID, {"bucketKmsKeyArn": ""})

    @pytest.mark.parametrize("argv", [
        ["update", "-b", BUCKET_ID],
        ["update", "-b", BUCKET_ID, "--remove-bucket-kms-key", "--bucket-kms-key-arn", "arn:x"],
    ])
    def test_update_refuses_nothing_to_change_and_two_key_options(self, cli_runner, generic_command_mocks, argv):
        with generic_command_mocks("bucket") as mocks:
            result = _invoke(cli_runner, *argv)
            assert result.exit_code == 1
            mocks["api_client"].update_bucket.assert_not_called()

    @pytest.mark.parametrize("command, status", [("enable", "active"), ("disable", "disabled")])
    def test_enable_and_disable_send_only_the_status(self, cli_runner, generic_command_mocks, command, status):
        with generic_command_mocks("bucket") as mocks:
            mocks["api_client"].update_bucket.return_value = {"message": "ok", "bucket": dict(ROW, status=status)}
            result = _invoke(cli_runner, command, "-b", BUCKET_ID, "--json-output")
            assert result.exit_code == 0, result.output
            assert mocks["api_client"].update_bucket.call_args.args == (BUCKET_ID, {"status": status})
            assert json.loads(result.stdout)["bucket"]["status"] == status

    def test_validate_without_wait_prints_the_run_and_does_not_read(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("bucket") as mocks:
            started = {"message": "Validation started", "bucketId": BUCKET_ID, "runId": "r1"}
            mocks["api_client"].validate_bucket.return_value = started
            result = _invoke(cli_runner, "validate", "-b", BUCKET_ID, "--json-output")
            assert result.exit_code == 0, result.output
            assert json.loads(result.stdout) == started
            mocks["api_client"].get_bucket.assert_not_called()

            result = _invoke(cli_runner, "validate", "-b", BUCKET_ID)
            assert "Run ID: r1" in result.output and f"vamscli bucket get -b {BUCKET_ID}" in result.output

    def test_validate_timeout_needs_wait(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("bucket") as mocks:
            result = _invoke(cli_runner, "validate", "-b", BUCKET_ID, "--timeout", "30")
            assert result.exit_code == 1 and "--timeout applies with --wait" in result.output
            mocks["api_client"].validate_bucket.assert_not_called()

    @pytest.mark.parametrize("timeout", ["0", "1801"])
    def test_validate_timeout_is_bounded(self, cli_runner, generic_command_mocks, timeout):
        with generic_command_mocks("bucket") as mocks:
            result = _invoke(cli_runner, "validate", "-b", BUCKET_ID, "--wait", "--timeout", timeout)
            assert result.exit_code == 2
            mocks["api_client"].validate_bucket.assert_not_called()

    def test_get_shows_the_registration_and_its_validation(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("bucket") as mocks:
            mocks["api_client"].get_bucket.return_value = dict(ROW, validation={
                "runId": "r1", "state": "passed", "startedAt": "s", "finishedAt": "f", "current": False,
                "checks": CHECKS_PASSED})
            result = _invoke(cli_runner, "get", "-b", BUCKET_ID)
            assert result.exit_code == 0, result.output
            for text in ("Source: Added at run time", "Status: Pending", "Fallback Database: scans",
                         "KMS Key: none (SSE-S3)", "Description: Site scans", "History: Registered on 2026-12-23",
                         "Run ID: r1", "Current: No (the settings changed after this run"):
                assert text in result.output
            mocks["api_client"].get_bucket.assert_called_with(BUCKET_ID)

            result = _invoke(cli_runner, "get", "-b", BUCKET_ID, "--json-output")
            assert json.loads(result.stdout)["validation"]["runId"] == "r1"

    def test_get_shows_the_kms_key_and_the_row_a_duplicate_names(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("bucket") as mocks:
            mocks["api_client"].get_bucket.return_value = dict(
                ROW, bucketKmsKeyArn=FIXTURE_KMS_KEY_ARN, duplicateOfBucketId=DUPLICATE_BUCKET_ID)
            result = _invoke(cli_runner, "get", "-b", BUCKET_ID)
            assert result.exit_code == 0, result.output
            assert f"KMS Key: {FIXTURE_KMS_KEY_ARN}" in result.output
            assert f"Duplicate Of: {DUPLICATE_BUCKET_ID}" in result.output

    def test_list_sends_show_inactive_and_paging(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("bucket") as mocks:
            mocks["api_client"].list_buckets.return_value = {"Items": [ROW], "NextToken": "n2"}
            result = _invoke(cli_runner, "list", "--show-inactive", "--page-size", "5", "--starting-token", "n1")
            assert result.exit_code == 0, result.output
            assert mocks["api_client"].list_buckets.call_args.args[0] == {
                "showDisconnected": "true", "showInactive": "true", "pageSize": 5, "startingToken": "n1"}
            assert "Fallback Database: scans" in result.output and "Next token: n2" in result.output

    def test_list_auto_paginates_to_the_end(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("bucket") as mocks:
            mocks["api_client"].list_buckets.side_effect = [
                {"Items": [ROW], "NextToken": "n2"}, {"Items": [dict(ROW, bucketId="b2")], "NextToken": None}]
            data = _json(_invoke(cli_runner, "list", "--auto-paginate", "--json-output"))
            assert [row["bucketId"] for row in data["Items"]] == [BUCKET_ID, "b2"]
            assert data["autoPaginated"] is True and data["pageCount"] == 2

    def test_list_refuses_auto_paginate_with_a_starting_token(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("bucket") as mocks:
            result = _invoke(cli_runner, "list", "--auto-paginate", "--starting-token", "n1")
            assert result.exit_code == 1
            mocks["api_client"].list_buckets.assert_not_called()

    @pytest.mark.parametrize("error, heading", [
        (BucketRegistrationNotFoundError("Bucket not found: 'x'"), "Bucket Not Found"),
        (InvalidBucketRegistrationError(f"Bucket registration refused: {MSG_STATIC}"), "Bucket Registration Error"),
        (BucketRegistrationConflictError("Bucket registration conflict: c"), "Bucket Registration Conflict"),
    ])
    def test_each_refusal_is_reported_with_its_heading(self, cli_runner, generic_command_mocks, error, heading):
        with generic_command_mocks("bucket") as mocks:
            mocks["api_client"].update_bucket.side_effect = error
            result = _invoke(cli_runner, "disable", "-b", BUCKET_ID)
            assert result.exit_code == 1
            assert heading in result.output and str(error) in result.output


ACCESS_POLICY = {
    "bucketId": BUCKET_ID, "bucketName": "site-scans", "baseAssetsPrefix": "projects/", "bucketRegion": "us-east-1",
    "statementIdPrefix": "Vams",
    "bucketPolicy": {"Version": "2012-10-17", "Statement": [
        {"Sid": "VamsReadObjects0a1b2c3d", "Effect": "Allow", "Principal": "*", "Action": "s3:GetObject",
         "Resource": "arn:aws:s3:::site-scans/projects/*"}]},
    "bucketPolicyStatementIds": ["VamsReadObjects0a1b2c3d"], "bucketPolicySizeBytes": 2944,
    "bucketPolicySizeLimitBytes": 20480, "bucketPolicyFits": True,
    # The steps as the API words them (backend common/bucketAccessPolicy.py).
    "bucketPolicySteps": ["Save the bucket policy as policy.json: aws s3api get-bucket-policy --bucket site-scans "
                          "--expected-bucket-owner 111122223333 --query Policy --output text > policy.json "
                          "(NoSuchBucketPolicy means there is none)."],
    "keyPolicyStatements": [], "keyPolicySteps": [],
    "eventBridge": {"notificationConfigurationEntry": {"EventBridgeConfiguration": {}},
                    "steps": ["Read the bucket's current notification configuration: aws s3api "
                              "get-bucket-notification-configuration --bucket site-scans --expected-bucket-owner "
                              "111122223333 > notification.json"]},
    "cors": {"corsRule": {"ID": "VamsWebApp0a1b2c3d", "AllowedOrigins": ["https://web.example.com"],
                          "AllowedMethods": ["GET", "PUT", "HEAD"]}, "steps": ["Add the rule shown above to the CORSRules list of cors.json and keep the rules it already holds."]},
    "notes": ["Listing in-progress multipart uploads cannot be limited to a prefix"],
}


class TestAccessPolicy:
    def test_prints_every_document_with_its_steps_and_notes(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("bucket") as mocks:
            mocks["api_client"].get_bucket_access_policy.return_value = ACCESS_POLICY
            result = _invoke(cli_runner, "access-policy", "-b", BUCKET_ID)
            assert result.exit_code == 0, result.output
            mocks["api_client"].get_bucket_access_policy.assert_called_with(BUCKET_ID)
            for text in ("Access policy for site-scans/projects/ (us-east-1)", "2944 of 20480 bytes (fits",
                         '"Sid": "VamsReadObjects0a1b2c3d"', "aws s3api get-bucket-policy",
                         "none (the registration names no customer managed key)", '"EventBridgeConfiguration": {}',
                         '"https://web.example.com"', "Listing in-progress multipart uploads"):
                assert text in result.output, text

    def test_json_output_is_the_api_answer(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("bucket") as mocks:
            mocks["api_client"].get_bucket_access_policy.return_value = ACCESS_POLICY
            result = _invoke(cli_runner, "access-policy", "-b", BUCKET_ID, "--json-output")
            assert result.exit_code == 0, result.output
            assert json.loads(result.stdout) == ACCESS_POLICY

    def test_key_policy_statements_and_an_oversized_policy_are_shown(self, cli_runner, generic_command_mocks):
        answer = dict(ACCESS_POLICY, bucketPolicyFits=False, bucketPolicySizeBytes=21000,
                      keyPolicyStatements=[{"Sid": "VamsKeyRead0a1b2c3d", "Action": "kms:Decrypt"}],
                      keyPolicySteps=["Save the key policy as key-policy.json"], cors={"corsRule": None, "steps": ["No web app"]})
        with generic_command_mocks("bucket") as mocks:
            mocks["api_client"].get_bucket_access_policy.return_value = answer
            result = _invoke(cli_runner, "access-policy", "-b", BUCKET_ID)
            assert result.exit_code == 0, result.output
            assert "does NOT fit" in result.output and '"Sid": "VamsKeyRead0a1b2c3d"' in result.output
            assert "Save the key policy as key-policy.json" in result.output and "No web app" in result.output

    def test_not_found_names_the_listing(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("bucket") as mocks:
            mocks["api_client"].get_bucket_access_policy.side_effect = BucketRegistrationNotFoundError(
                f"Bucket not found: '{BUCKET_ID}'")
            result = _invoke(cli_runner, "access-policy", "-b", BUCKET_ID)
            assert result.exit_code == 1
            assert "vamscli bucket list --show-inactive" in result.output


class TestFeatureGate:
    @pytest.mark.parametrize("argv", [
        ["get", "-b", BUCKET_ID], REGISTER, ["update", "-b", BUCKET_ID, "--description", "d"],
        ["enable", "-b", BUCKET_ID], ["disable", "-b", BUCKET_ID], ["validate", "-b", BUCKET_ID],
        ["delete", "-b", BUCKET_ID, "--confirm"], ["access-policy", "-b", BUCKET_ID],
    ])
    def test_the_registration_commands_need_the_switch(self, cli_runner, generic_command_mocks, argv):
        with generic_command_mocks("bucket") as mocks:
            mocks["profile_manager"].has_feature_switch.return_value = False
            mocks["profile_manager"].get_feature_switches_info.return_value = {
                "has_feature_switches": True, "enabled": ["AUTHPROVIDER_COGNITO"]}
            result = _invoke(cli_runner, *argv)
            assert result.exit_code == 1
            assert "Run-time bucket registration is not enabled on this deployment" in result.output
            assert not mocks["api_client"].method_calls

    def test_list_works_without_the_switch(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("bucket") as mocks:
            mocks["profile_manager"].has_feature_switch.return_value = False
            mocks["api_client"].list_buckets.return_value = {"Items": [], "NextToken": None}
            result = _invoke(cli_runner, "list", "--json-output")
            assert result.exit_code == 0, result.output
            mocks["api_client"].list_buckets.assert_called_once()


class TestWaitHelper:
    """wait_for_bucket_validation on its own: the replaced run and the start failure."""

    def _client(self, *validations):
        client = MagicMock()
        client.get_bucket.side_effect = [dict(ROW, validation=v) for v in validations]
        return client

    def test_a_newer_run_is_reported_as_replaced(self):
        client = self._client({"runId": "r2", "state": "running"})
        with pytest.raises(BucketRegistrationConflictError, match="replaced by a newer run 'r2'"):
            bucket_registrations.wait_for_bucket_validation(client, BUCKET_ID, "r1", 60, sleep=lambda s: None)

    def test_a_run_that_could_not_start_is_failed(self):
        client = self._client({"runId": "r1", "state": "failed",
                               "checks": [{"check": "start", "result": "fail", "reason": "not started"}]})
        with pytest.raises(BucketValidationFailedError, match="failed: Run start") as excinfo:
            bucket_registrations.wait_for_bucket_validation(client, BUCKET_ID, "r1", 60, sleep=lambda s: None)
        assert excinfo.value.json_fields["runId"] == "r1"

    def test_the_wait_sleeps_at_most_the_time_left(self):
        client = self._client({"runId": "r1", "state": "running"}, {"runId": "r1", "state": "running"})
        # The deadline is read at 0 (8 seconds), the first read at 3 leaves 5, the second at 100 none.
        clock = iter([0, 3, 100])
        slept = []
        with pytest.raises(BucketValidationTimeoutError):
            bucket_registrations.wait_for_bucket_validation(
                client, BUCKET_ID, "r1", 8, sleep=slept.append, clock=lambda: next(clock))
        assert slept == [5]


class TestCheckNames:
    """The text output names each check as the web report does, with its id; no check is shown by its
    raw id alone."""

    CHECK_IDS = ["ownerAndRegion", "versioning", "encryption", "notPublic", "layout", "probeReadWrite",
                 "prefixScope", "canaryDenied", "events", "cors", "location", "accessLogging", "bucketPolicy"]

    def test_every_check_the_api_runs_has_a_name(self):
        for check_id in self.CHECK_IDS + ["start"]:
            assert check_id in bucket_registrations.CHECK_LABELS, check_id

    def test_the_bucket_policy_check_is_shown_by_its_name(self):
        lines = bucket_registrations.validation_lines({"runId": "r1", "state": "passed", "checks": [
            {"check": "bucketPolicy", "result": "warn", "reason": "The bucket policy could not be read"}]})
        assert "    ! Bucket policy (bucketPolicy): Warning - The bucket policy could not be read" in lines

    def test_an_unknown_check_is_shown_by_its_id(self):
        lines = bucket_registrations.validation_lines({"runId": "r1", "state": "failed", "checks": [
            {"check": "newCheck", "result": "fail"}]})
        assert "    ✗ newCheck: Failed" in lines
