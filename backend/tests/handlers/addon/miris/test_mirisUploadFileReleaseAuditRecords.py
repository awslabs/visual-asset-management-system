# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The file-download records a Miris upload release writes, under the REAL audit module.

The release suite replaces `log_file_download_bulk` with a MagicMock, and the backend test tree
loads a stand-in `customLogging.auditLogging`, so neither can see a record. Here a private copy of
the release module is imported with the production audit module in its place, the claims lookup is
the production one, and every record the audit module hands a CloudWatch Logs client is read back
with the documented parsing rule: each released file has one record in the record format the request
audit context gives (the contract keys and the request), naming the user the run's execution records.
"""

import importlib.util
import sys

import pytest

from backend.backend.customLogging import auditLogging as real_audit
from backend.backend.customLogging.logger import mask_sensitive_data
from backend.backend.handlers.addon.miris import uploadFileRelease
from backend.backend.common.auth.apiEvent import normalize_event
from backend.backend.common.auth.viewerAddress import origin_verify_digest
from tests.common.test_audit_action_records import RecordingClient, parse

from .test_mirisUploadFileRelease import ASSET_ID, DATABASE_ID, TREE, USER, _event, _execution, _run

try:  # The production claims lookup, under the package path the real audit module uses.
    from backend.backend.handlers.auth import request_to_claims as real_request_to_claims
except Exception:  # pragma: no cover - the directory's import stubs differ by run
    real_request_to_claims = None

pytestmark = pytest.mark.unit

FILE_DOWNLOAD_GROUP = "test-auditFileDownload"
# The keys every record written through the request's audit context carries.
CONTRACT_KEYS = {"action", "outcome", "actor", "auditVersion", "entity", "eventTime", "recordId", "request"}


def _claims_lookup(event):
    """The production lookup when it imports here; otherwise its cross-call branch, which is the
    only one a release reaches."""
    if real_request_to_claims is not None:
        return real_request_to_claims(event)
    normalize_event(event)
    cross_call = event["lambdaCrossCall"]
    return {"tokens": [cross_call.get("userName", "SYSTEM_USER")], "roles": [], "externalAttributes": [],
            "mfaEnabled": bool(cross_call.get("mfaEnabled", True)), "authMethod": "jwt", "apiKeyId": None}


@pytest.fixture
def release(monkeypatch):
    """(the release module imported with the real audit module, the recording logs clients)."""
    module_client, flush_client = RecordingClient(), RecordingClient()
    monkeypatch.setattr(real_audit, "request_to_claims", _claims_lookup)
    monkeypatch.setattr(real_audit, "mask_sensitive_data", mask_sensitive_data)
    monkeypatch.setattr(real_audit, "cloudwatch_logs", module_client)
    monkeypatch.setattr(real_audit, "audit_flush_client", flush_client)
    monkeypatch.setattr(real_audit, "_created_log_streams", {})
    monkeypatch.setitem(real_audit._audit_log_group_names,
                        real_audit.ResourceKeys.AUDIT_LOG_FILEDOWNLOAD.param_key, FILE_DOWNLOAD_GROUP)

    monkeypatch.setitem(sys.modules, "customLogging.auditLogging", real_audit)
    name = f"{uploadFileRelease.__package__}._upload_file_release_real_audit"
    spec = importlib.util.spec_from_file_location(name, uploadFileRelease.__file__)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module, (module_client, flush_client)


def _download_records(clients):
    """The parsed records the audit module wrote to the file-download group, by either client."""
    return [parse(message) for client in clients for message in client.messages(FILE_DOWNLOAD_GROUP)]


def test_the_copy_runs_on_the_real_audit_module(release):
    """[control] Without this the cases below would prove nothing."""
    module, _ = release
    assert module.log_file_download_bulk is real_audit.log_file_download_bulk


@pytest.mark.parametrize("user", [USER, None], ids=["user-named", "no-user-name"])
def test_each_released_file_is_one_record_in_the_request_record_format(release, user):
    module, clients = release
    answer, _, _ = _run(_event(TREE, user=user), module=module, audit=None, execution=_execution(user=USER))

    assert answer == {"released": True, "fileCount": 2}
    records = _download_records(clients)
    assert len(records) == 2
    for prefix, payload, _ in records:
        assert prefix.group("group") == "FILEDOWNLOAD"
        assert CONTRACT_KEYS <= set(payload), sorted(CONTRACT_KEYS - set(payload))
        assert (payload["action"], payload["outcome"]) == ("fileDownload", "success")
        # The prefix user and the actor are the user the run's execution records.
        assert prefix.group("user") == USER
        assert payload["actor"]["userId"] == USER
        assert payload["actor"]["onBehalfOf"] == USER
        assert payload["actor"]["crossCall"] is True
        assert (payload["databaseId"], payload["assetId"]) == (DATABASE_ID, ASSET_ID)
        assert payload["customData"]["downloadType"] == "mirisUpload"
    assert sorted((p["filePath"], p["customData"]["versionId"]) for _, p, _ in records) == [
        ("/scene.usda", "v-scene"), ("/tex/albedo.png", "v-tex")]


def test_a_system_run_is_recorded_as_the_system_user(release):
    module, clients = release
    answer, _, _ = _run(_event(TREE, user=None), module=module, audit=None,
                        execution=_execution(user="SYSTEM_USER"))

    assert answer["released"] is True
    records = _download_records(clients)
    assert len(records) == 2
    for prefix, payload, _ in records:
        assert CONTRACT_KEYS <= set(payload), sorted(CONTRACT_KEYS - set(payload))
        assert prefix.group("user") == payload["actor"]["userId"] == "SYSTEM_USER"
        assert "onBehalfOf" not in payload["actor"]


def test_a_run_on_behalf_of_another_user_writes_no_record(release):
    module, clients = release
    answer, _, _ = _run(_event(TREE, on_behalf_of="mallory@example.com"), module=module, audit=None)

    assert (answer["released"], answer["message"]) == (False, module.MSG_USER_MISMATCH)
    assert _download_records(clients) == []
    assert not any("mallory" in m for client in clients for m in client.messages())


@pytest.mark.parametrize("user, marker", [
    (None, {}),
    (USER, {"requestId": "req-from-caller"}),
    (USER, {"onBehalfOf": "mallory@example.com", "requestId": "req-from-caller"}),
], ids=["marker-alone", "marker-with-the-recorded-user", "marker-on-behalf-of-another-user"])
def test_a_run_carrying_a_forwarded_request_marker_is_refused_and_writes_no_record(release, user, marker):
    """The audit record reads a forwarded request's marker for its actor and request id; the upload
    job never sends one, so a request carrying it is refused before anything is checked or recorded."""
    module, clients = release
    event = _event(TREE, user=user)
    event[real_audit.AUDIT_INTERNAL_CALL_KEY] = marker
    answer, s3, _ = _run(event, module=module, audit=None)

    _assert_refused_before_any_read(module, answer, s3, clients)


def _origin_verified_headers():
    """Forwarding headers with an origin verification value, and the digest of it an authorizer
    context would carry, so the audit module would read the forwarded address."""
    value = "origin-verify-from-caller"
    digest = origin_verify_digest(value)
    return {
        "headers": {"x-vams-origin-verify": value, "X-Forwarded-For": "203.0.113.9",
                    "CloudFront-Viewer-Address": "203.0.113.9:443"},
        "requestContext": {"authorizer": {"vams:originVerifyDigest": digest},
                           "identity": {"sourceIp": "198.51.100.7"}},
    }


@pytest.mark.parametrize("extra", [
    {"requestContext": {"requestId": "req-from-caller"}},
    _origin_verified_headers(),
    {"httpMethod": "GET", "path": "/database/db-1/assets/asset-1/download", "resource": "/{proxy+}"},
], ids=["request-context-request-id", "origin-verified-headers", "method-and-path"])
def test_a_run_carrying_another_top_level_key_is_refused_and_writes_no_record(release, extra):
    """The audit record reads the request id, method, route and source address from the event; the
    upload job sends only `lambdaCrossCall` and `body`, so a request with any other top-level key is
    refused before anything is read, checked or recorded."""
    module, clients = release
    event = _event(TREE)
    event.update(extra)
    answer, s3, _ = _run(event, module=module, audit=None)

    _assert_refused_before_any_read(module, answer, s3, clients)


def _assert_refused_before_any_read(module, answer, s3, clients):
    assert (answer["released"], answer.get("message")) == (False, module.MSG_USER_MISMATCH)
    assert answer["refusedCount"] == len(TREE)
    # No execution, input or S3 read, and nothing written to any audit log group.
    _run.last_executions.query.assert_not_called()
    _run.last_inputs.query.assert_not_called()
    assert s3.heads == []
    assert _download_records(clients) == []
    assert not any(client.messages() for client in clients)


def test_the_records_name_no_user_the_container_sent_but_the_execution_does_not_record(release):
    """[control] The user the execution records is what reaches the record: a different one the
    container sends is refused, so no record ever names it."""
    module, clients = release
    answer, _, _ = _run(_event(TREE, user="mallory@example.com"), module=module, audit=None)

    assert answer["released"] is False
    assert _download_records(clients) == []
