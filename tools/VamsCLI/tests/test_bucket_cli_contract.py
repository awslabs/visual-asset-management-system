"""The `bucket` commands against what a server answers (#1735): a server from before run-time registration
(VAMS 2.7.x), a deployment whose switch was turned off after the sign-in, a validation run with checks that did
not run, and the text the commands print for each (the web page's labels, one time format, the CLI's own next
steps). Raw values stay in --json-output."""

import json
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import pytest
import requests
import requests.adapters

from vamscli.constants import (
    BUCKET_CHECK_NOT_RUN_REASON,
    BUCKET_CHECK_TO_PASS,
    RUNTIME_BUCKETS_DISABLED_MESSAGE,
    RUNTIME_BUCKETS_DISABLED_OR_UNSUPPORTED_MESSAGE,
    RUNTIME_BUCKETS_UNAVAILABLE_MESSAGE,
    RUNTIME_BUCKETS_UNSUPPORTED_MESSAGE,
)
from vamscli.main import cli
from vamscli.utils import bucket_registrations
from vamscli.utils.api_client import APIClient
from vamscli.utils.exceptions import BucketRegistrationUnavailableError, BucketValidationFailedError

BUCKET_ID = "a1b2c3d4-e5f6-7890-abcd-ef1234567890"
BASE = "https://api.example.com"

# GET /buckets rows as a v2.7.0 server answers them (its BucketModel has none of the fields this version adds).
V270_ROWS = [
    {"bucketId": "11111111-1111-4111-8111-111111111111", "bucketName": "vams-assets", "baseAssetsPrefix": "/",
     "isDefault": True, "bucketRegion": "us-east-1", "bucketAccountId": None, "isAccelerated": False,
     "source": "static", "status": "active", "assetLayout": "{assetId}", "autoCreateAssets": True,
     "autoCreateDatabases": False},
    {"bucketId": "33333333-3333-4333-8333-333333333333", "bucketName": "old", "baseAssetsPrefix": "/",
     "isDefault": False, "bucketRegion": None, "bucketAccountId": None, "isAccelerated": False,
     "source": "static", "status": "disconnected", "assetLayout": "{assetId}", "autoCreateAssets": True,
     "autoCreateDatabases": False},
]


def _invoke(cli_runner, *args):
    return cli_runner.invoke(cli, ["bucket", *args])


class _V270Buckets(requests.adapters.BaseAdapter):
    """GET /buckets of a v2.7.0 server: active rows, the disconnected ones only with showDisconnected=true; any
    other query parameter (showInactive) is dropped, as its request model drops it. Every other path is
    answered as API Gateway answers a route the deployment does not have."""

    def __init__(self):
        super().__init__()
        self.sent = []

    def _answer(self, request, status, body, headers=None):
        response = requests.Response()
        response.status_code = status
        response.headers["Content-Type"] = "application/json"
        response.headers.update(headers or {})
        response._content = json.dumps(body).encode("utf-8")
        response.url = request.url
        response.request = request
        return response

    def send(self, request, stream=False, timeout=None, verify=True, cert=None, proxies=None):
        self.sent.append(request)
        url = urlparse(request.url)
        if url.path == "/buckets" and request.method == "GET":
            disconnected = parse_qs(url.query).get("showDisconnected") == ["true"]
            rows = [row for row in V270_ROWS if row["status"] == "active" or disconnected]
            return self._answer(request, 200, {"Items": rows, "NextToken": None})
        return self._answer(request, 403, {"message": "Missing Authentication Token"},
                            {"x-amzn-ErrorType": "MissingAuthenticationTokenException"})

    def close(self):
        pass


def _client(adapter):
    profile_manager = MagicMock()
    profile_manager.is_override_token.return_value = False
    profile_manager.is_token_expired.return_value = False
    profile_manager.load_auth_profile.return_value = {"access_token": "t"}
    client = APIClient(BASE, profile_manager=profile_manager)
    client.session.mount("https://", adapter)
    return client


@pytest.fixture
def v270(generic_command_mocks):
    fake = _V270Buckets()
    with generic_command_mocks("bucket") as mocks:
        mocks["patches"]["cmd_api"].side_effect = lambda *a, **k: _client(fake)
        fake.mocks = mocks
        yield fake


class TestAgainstAnEarlierServer:
    def test_show_inactive_also_asks_for_the_disconnected_rows(self, cli_runner, v270):
        listed = json.loads(_invoke(cli_runner, "list", "--show-inactive", "--json-output").stdout)
        # A v2.7.0 server ignores showInactive; showDisconnected still lists the disconnected registration.
        assert [row["status"] for row in listed["Items"]] == ["active", "disconnected"]
        assert parse_qs(urlparse(v270.sent[-1].url).query) == {
            "showDisconnected": ["true"], "showInactive": ["true"]}

    def test_database_list_buckets_show_inactive_lists_them_too(self, cli_runner, generic_command_mocks):
        fake = _V270Buckets()
        with generic_command_mocks("database") as mocks:
            mocks["patches"]["cmd_api"].side_effect = lambda *a, **k: _client(fake)
            result = cli_runner.invoke(cli, ["database", "list-buckets", "--show-inactive", "--json-output"])
        assert result.exit_code == 0, result.output
        assert [row["status"] for row in json.loads(result.stdout)["Items"]] == ["active", "disconnected"]

    def test_the_text_reports_no_value_the_server_did_not_send(self, cli_runner, v270):
        result = _invoke(cli_runner, "list", "--show-inactive")
        assert result.exit_code == 0, result.output
        # v2.7.0 tags synced objects unless configured not to; a missing field is not "No".
        assert "Tag Synced Objects: No" not in result.output
        assert result.output.count("Tag Synced Objects: Yes") == 2
        # No key field is not the same as no key.
        assert "none (SSE-S3)" not in result.output
        assert result.output.count("KMS Key: not reported") == 2

    def test_an_explicit_false_and_an_explicit_null_key_are_still_reported(self):
        lines = bucket_registrations.bucket_lines(dict(V270_ROWS[0], tagSyncedObjects=False, bucketKmsKeyArn=None),
                                                  detailed=True)
        assert "Tag Synced Objects: No" in lines and "KMS Key: none (SSE-S3)" in lines

    def test_database_list_buckets_keeps_the_values_it_has_always_printed(self):
        lines = bucket_registrations.bucket_lines(V270_ROWS[0])
        assert "Source: static" in lines and "Status: active" in lines


class TestTheSwitchMessage:
    """Without RUNTIMEBUCKETS in the profile's feature list a registration command says why, from what the
    sign-in recorded of the deployment's /secure-config answer."""

    @pytest.mark.parametrize("reported, message", [
        (True, RUNTIME_BUCKETS_DISABLED_MESSAGE),
        (False, RUNTIME_BUCKETS_UNSUPPORTED_MESSAGE),
        (None, RUNTIME_BUCKETS_DISABLED_OR_UNSUPPORTED_MESSAGE),
    ])
    def test_each_record_gets_its_message(self, cli_runner, generic_command_mocks, reported, message):
        with generic_command_mocks("bucket") as mocks:
            mocks["profile_manager"].has_feature_switch.return_value = False
            mocks["profile_manager"].get_feature_switches_info.return_value = {
                "has_feature_switches": True, "enabled": ["AUTHPROVIDER_COGNITO"]}
            mocks["profile_manager"].reports_runtime_bucket_registration.return_value = reported
            result = _invoke(cli_runner, "get", "-b", BUCKET_ID)
        assert result.exit_code == 1
        assert message in result.output
        assert not mocks["api_client"].method_calls

    def test_an_earlier_version_is_not_told_to_change_a_setting_it_does_not_have(self):
        assert "app.assetBuckets" not in RUNTIME_BUCKETS_UNSUPPORTED_MESSAGE
        assert "2.8.0" in RUNTIME_BUCKETS_UNSUPPORTED_MESSAGE

    @pytest.mark.parametrize("answer, recorded", [
        ({"featuresEnabled": "AUTHPROVIDER_COGNITO", "runtimeBucketRegions": []}, True),
        ({"featuresEnabled": "AUTHPROVIDER_COGNITO,RUNTIMEBUCKETS", "runtimeBucketRegions": ["us-east-1"]}, True),
        ({"featuresEnabled": "AUTHPROVIDER_COGNITO"}, False),
    ])
    def test_the_sign_in_records_whether_the_answer_had_the_field(self, monkeypatch, tmp_path, answer, recorded):
        from vamscli.utils.profile import ProfileManager

        # The profile lives under a home of its own, never the user's.
        monkeypatch.setenv("HOME", str(tmp_path))
        profile_manager = ProfileManager('bucket-contract')
        assert str(tmp_path) in str(profile_manager.profile_dir)
        assert profile_manager.reports_runtime_bucket_registration() is None
        profile_manager.save_auth_profile({'user_id': 'u', 'access_token': 't'})
        # A profile signed in by a CLI that did not record it.
        assert profile_manager.reports_runtime_bucket_registration() is None
        profile_manager.save_feature_switches(answer)
        assert profile_manager.reports_runtime_bucket_registration() is recorded
        assert bucket_registrations.runtime_buckets_off_message(profile_manager) == (
            RUNTIME_BUCKETS_DISABLED_MESSAGE if recorded else RUNTIME_BUCKETS_UNSUPPORTED_MESSAGE)


# Every registration method (method, args). A route the deployment does not have is answered with API
# Gateway's "Missing Authentication Token" 403.
METHODS = [
    ("get_bucket", (BUCKET_ID,)),
    ("register_bucket", ({"bucketName": "b", "bucketRegion": "us-east-1", "defaultSyncDatabaseId": "d"},)),
    ("update_bucket", (BUCKET_ID, {"status": "active"})),
    ("validate_bucket", (BUCKET_ID,)),
    ("get_bucket_access_policy", (BUCKET_ID,)),
    ("delete_bucket", (BUCKET_ID,)),
]


class TestARouteTheDeploymentDoesNotHave:
    @pytest.mark.parametrize("name, args", METHODS, ids=[m[0] for m in METHODS])
    def test_each_method_says_to_sign_in_again(self, name, args):
        client = _client(_V270Buckets())
        with pytest.raises(BucketRegistrationUnavailableError) as excinfo:
            getattr(client, name)(*args)
        assert str(excinfo.value) == RUNTIME_BUCKETS_UNAVAILABLE_MESSAGE
        assert "add-on" not in str(excinfo.value)

    def test_the_command_reports_it(self, cli_runner, v270):
        result = _invoke(cli_runner, "validate", "-b", BUCKET_ID)
        assert result.exit_code == 1
        assert RUNTIME_BUCKETS_UNAVAILABLE_MESSAGE in result.output

        result = _invoke(cli_runner, "delete", "-b", BUCKET_ID, "--confirm", "--json-output")
        assert result.exit_code == 1
        assert json.loads(result.stdout)["error"] == RUNTIME_BUCKETS_UNAVAILABLE_MESSAGE


# ----- The validation report -----

LAYOUT_FAILED = [
    {"check": "ownerAndRegion", "result": "pass", "reason": "The bucket belongs to this account"},
    {"check": "layout", "result": "fail", "reason": "The bucket policy does not let this deployment list"},
    {"check": "probeReadWrite", "result": "notRun", "reason": BUCKET_CHECK_NOT_RUN_REASON},
    {"check": "canaryDenied", "result": "notRun", "reason": BUCKET_CHECK_NOT_RUN_REASON},
    {"check": "accessLogging", "result": "warn", "reason": "Server access logging is off"},
]
# The same run as a server from before `notRun` answers it.
LAYOUT_FAILED_OLD = [dict(check, result="fail") if check["result"] == "notRun" else check for check in LAYOUT_FAILED]


class TestChecksThatDidNotRun:
    @pytest.mark.parametrize("checks", [LAYOUT_FAILED, LAYOUT_FAILED_OLD], ids=["notRun", "fail with the reason"])
    def test_a_check_that_did_not_run_is_shown_and_counted_as_not_run(self, checks):
        lines = bucket_registrations.validation_lines({"runId": "r1", "state": "failed", "checks": checks})
        assert "  Summary: 1 check failed: Layout. 2 checks did not run because of it." in lines
        assert ("    – Read and write test (probeReadWrite): Not run - "
                f"{BUCKET_CHECK_NOT_RUN_REASON}") in lines
        assert "    ✗ Layout (layout): Failed - The bucket policy does not let this deployment list" in lines
        assert not [line for line in lines if "probeReadWrite" in line and "Failed" in line]

    @pytest.mark.parametrize("checks", [LAYOUT_FAILED, LAYOUT_FAILED_OLD], ids=["notRun", "fail with the reason"])
    def test_the_wait_names_only_the_failed_checks_by_label(self, checks):
        client = MagicMock()
        client.get_bucket.return_value = {"bucketId": BUCKET_ID,
                                          "validation": {"runId": "r1", "state": "failed", "checks": checks}}
        with pytest.raises(BucketValidationFailedError) as excinfo:
            bucket_registrations.wait_for_bucket_validation(client, BUCKET_ID, "r1", 60, sleep=lambda s: None)
        assert str(excinfo.value) == f"Validation run 'r1' of bucket '{BUCKET_ID}' failed: Layout"
        # --json-output keeps the API's checks as answered.
        assert excinfo.value.json_fields["checks"] == checks

    def test_a_reason_that_only_looks_alike_is_a_failure(self):
        check = {"check": "events", "result": "fail", "reason": BUCKET_CHECK_NOT_RUN_REASON + " (no)"}
        assert bucket_registrations.check_result(check) == "fail"

    def test_a_run_that_stopped_on_an_error_names_its_check(self):
        lines = bucket_registrations.validation_lines({"runId": "r1", "state": "failed", "checks": [
            {"check": "run", "result": "fail", "reason": "The validation stopped on an unexpected error; try again"}]})
        assert ("    ✗ Validation run (run): Failed - The validation stopped on an unexpected error; try again"
                in lines)
        assert "  Summary: 1 check failed: Validation run." in lines

    def test_a_passed_run_has_no_summary(self):
        lines = bucket_registrations.validation_lines({"runId": "r1", "state": "passed", "checks": LAYOUT_FAILED[:1]})
        assert not [line for line in lines if "Summary" in line]


class TestToPassLines:
    """Under a failed or warned check the text output says what the bucket needs to pass it (the web report's
    "To pass:" text, BUCKET_CHECK_TO_PASS); a passed check and one that did not run get none. --json-output keeps
    the API's checks as answered."""

    @pytest.mark.parametrize("checks", [LAYOUT_FAILED, LAYOUT_FAILED_OLD], ids=["notRun", "fail with the reason"])
    def test_a_failed_and_a_warned_check_get_their_to_pass_line(self, checks):
        lines = bucket_registrations.validation_lines({"runId": "r1", "state": "failed", "checks": checks})
        layout = lines.index("    ✗ Layout (layout): Failed - The bucket policy does not let this deployment list")
        assert lines[layout + 1] == f"      To pass: {BUCKET_CHECK_TO_PASS['layout']}"
        logging = next(i for i, line in enumerate(lines) if line.startswith("    ! Access logging"))
        assert lines[logging + 1] == f"      To pass: {BUCKET_CHECK_TO_PASS['accessLogging']}"
        to_pass = [line for line in lines if "To pass:" in line]
        assert len(to_pass) == 2, to_pass

    def test_a_passed_run_prints_no_to_pass_line(self):
        lines = bucket_registrations.validation_lines({"runId": "r1", "state": "passed", "checks": LAYOUT_FAILED[:1]})
        assert not [line for line in lines if "To pass:" in line]

    def test_an_unknown_check_gets_no_to_pass_line(self):
        lines = bucket_registrations.validation_lines({"runId": "r1", "state": "failed", "checks": [
            {"check": "newCheck", "result": "fail", "reason": "x"}]})
        assert not [line for line in lines if "To pass:" in line]

    def test_every_named_check_has_a_to_pass_text(self):
        assert set(BUCKET_CHECK_TO_PASS) == set(bucket_registrations.CHECK_LABELS)
        for check_id, text in BUCKET_CHECK_TO_PASS.items():
            assert text.endswith(".") and "  " not in text, check_id

    def test_validate_wait_prints_the_to_pass_line_of_a_failed_run(self, cli_runner, generic_command_mocks):
        failed = {"bucketId": BUCKET_ID, "validation": {"runId": "r1", "state": "failed", "checks": LAYOUT_FAILED}}
        with generic_command_mocks("bucket") as mocks, \
                patch.object(bucket_registrations, "_sleep", lambda seconds: None):
            mocks["api_client"].validate_bucket.return_value = {"message": "Validation started",
                                                                "bucketId": BUCKET_ID, "runId": "r1"}
            mocks["api_client"].get_bucket.return_value = failed
            result = _invoke(cli_runner, "validate", "-b", BUCKET_ID, "--wait")
            assert result.exit_code == 1, result.output
            assert f"To pass: {BUCKET_CHECK_TO_PASS['layout']}" in result.output

            result = _invoke(cli_runner, "validate", "-b", BUCKET_ID, "--wait", "--json-output")
            assert "To pass:" not in result.output

    def test_get_prints_the_to_pass_line_of_the_stored_run(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("bucket") as mocks:
            mocks["api_client"].get_bucket.return_value = {
                "bucketId": BUCKET_ID, "bucketName": "b", "baseAssetsPrefix": "p/", "source": "runtime",
                "status": "pending", "validation": {"runId": "r1", "state": "failed", "checks": LAYOUT_FAILED}}
            result = _invoke(cli_runner, "get", "-b", BUCKET_ID)
            assert result.exit_code == 0, result.output
            assert f"To pass: {BUCKET_CHECK_TO_PASS['accessLogging']}" in result.output


class TestTheSettingsHelp:
    """The direct-write options read as the web's labels and say what bucket sync does with the setting on and off."""

    @pytest.mark.parametrize("command", ["register", "update"])
    def test_the_options_say_what_bucket_sync_does(self, cli_runner, command):
        result = _invoke(cli_runner, command, "--help")
        assert result.exit_code == 0, result.output
        text = " ".join(result.output.split())
        for phrase in ("Create assets for new folders", "off, such a file is not added to VAMS",
                       "Create a database when a folder names one that does not exist",
                       "off, the new asset goes in the fallback database",
                       "Tag each synced file version with its database and asset", "off, no tags are written"):
            assert phrase in text, phrase


class TestTheText:
    def test_the_times_have_one_format(self):
        lines = bucket_registrations.validation_lines({
            "runId": "r1", "state": "passed", "startedAt": "2026-12-25T04:17:24.793670+00:00",
            "finishedAt": "2026-12-25T04:19:11Z", "checks": []})
        assert "  Started: 2026-12-25 04:17:24 UTC" in lines and "  Finished: 2026-12-25 04:19:11 UTC" in lines
        assert "  State: Passed" in lines

    def test_a_registration_shows_the_web_pages_labels_and_history(self):
        row = {"bucketId": BUCKET_ID, "bucketName": "b", "baseAssetsPrefix": "p/", "source": "runtime",
               "status": "active", "registeredAt": "2026-12-25T04:10:14Z", "activatedAt": "2026-12-25T04:19:11Z",
               "transitions": [
                   {"at": "2026-12-25T04:19:11Z", "from": "runtime:pending", "to": "runtime:active", "by": "u1"},
                   {"at": "2026-12-25T04:10:14Z", "from": "none", "to": "runtime:pending", "by": "u1"}]}
        lines = bucket_registrations.bucket_lines(row, detailed=True)
        assert "Source: Added at run time" in lines and "Status: Active" in lines
        assert "History: Registered on 2026-12-25, enabled on 2026-12-25" in lines
        assert not [line for line in lines if "runtime:" in line or "u1" in line]

    def test_the_history_line_is_the_web_pages_for_every_shared_case(self):
        # The web's jest suite asserts the same cases (web/src/features/buckets/bucketRegistrations.test.ts).
        fixture = Path(__file__).resolve().parents[3] / "backend" / "tests" / "fixtures" / "bucketHistoryLines.json"
        cases = json.loads(fixture.read_text(encoding="utf-8"))["cases"]
        assert len(cases) >= 10
        for case in cases:
            assert bucket_registrations.history_line(case["row"]) == case["line"], case["name"]

    def test_the_wait_prints_a_line_for_each_read_of_a_running_run(self, cli_runner, generic_command_mocks):
        running = {"bucketId": BUCKET_ID, "validation": {"runId": "r1", "state": "running", "checks": []}}
        passed = {"bucketId": BUCKET_ID, "validation": {"runId": "r1", "state": "passed", "checks": []}}
        ticks = iter([0, 5, 10, 15])
        with generic_command_mocks("bucket") as mocks, \
                patch.object(bucket_registrations, "_sleep", lambda seconds: None), \
                patch.object(bucket_registrations, "_now", lambda: next(ticks)):
            mocks["api_client"].validate_bucket.return_value = {"message": "Validation started",
                                                                "bucketId": BUCKET_ID, "runId": "r1"}
            mocks["api_client"].get_bucket.side_effect = [running, running, passed]
            result = _invoke(cli_runner, "validate", "-b", BUCKET_ID, "--wait")
            assert result.exit_code == 0, result.output
            assert "Still running after 5 seconds" in result.output
            assert "Still running after 10 seconds" in result.output

            mocks["api_client"].get_bucket.side_effect = [running, passed]
            ticks = iter([0, 5, 10])
            with patch.object(bucket_registrations, "_now", lambda: next(ticks)):
                result = _invoke(cli_runner, "validate", "-b", BUCKET_ID, "--wait", "--json-output")
            assert result.exit_code == 0, result.output
            assert "Still running" not in result.output
            json.loads(result.stdout)

    def test_register_prints_the_clis_steps_and_json_keeps_the_apis(self, cli_runner, generic_command_mocks):
        answer = {"message": "Bucket registered", "revived": False,
                  "bucket": {"bucketId": BUCKET_ID, "bucketName": "b", "baseAssetsPrefix": "/", "status": "pending"},
                  "nextSteps": ["Run POST /buckets/{bucketId}/validate and fix every failed check."]}
        with generic_command_mocks("bucket") as mocks:
            mocks["api_client"].register_bucket.return_value = answer
            argv = ["register", "--bucket-name", "b", "--bucket-region", "us-east-1",
                    "--default-sync-database-id", "db1"]
            result = _invoke(cli_runner, *argv)
            assert result.exit_code == 0, result.output
            steps = result.output[result.output.index("Next steps:"):]
            assert "POST /buckets" not in result.output and "accessPolicy." not in result.output
            assert steps.index(f"vamscli bucket access-policy -b {BUCKET_ID}") < \
                steps.index(f"vamscli bucket validate -b {BUCKET_ID} --wait") < \
                steps.index(f"vamscli bucket enable -b {BUCKET_ID}")

            result = _invoke(cli_runner, *argv, "--json-output")
            assert json.loads(result.stdout)["nextSteps"] == answer["nextSteps"]

    @pytest.mark.parametrize("command", ["register", "update"])
    def test_the_fallback_database_help_states_the_rule(self, cli_runner, command):
        result = _invoke(cli_runner, command, "--help")
        text = " ".join(result.output.split())
        assert "a database on this registration" in text
        assert "<name>-<8 hex characters>" in text
        assert "a database on another bucket is refused" in text
