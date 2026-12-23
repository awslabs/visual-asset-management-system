"""The asset bucket registration tools (#1735) on the read side: `get_bucket`, `list_buckets(show_inactive)`
and the RUNTIMEBUCKETS pre-flight every bucket registration tool opens with."""

from unittest.mock import MagicMock
import types

import pytest

from vams_mcp import client as client_module
from vams_mcp import server

BUCKET_ID = "a1b2c3d4-e5f6-7890-abcd-ef1234567890"


def _client(switches, read=True):
    client = MagicMock()
    client.config = server.CONFIG
    client.has_feature.side_effect = lambda name: name in set(switches)
    client.feature_switches.return_value = {"has_feature_switches": read, "enabled": sorted(switches),
                                            "total": len(switches), "fetched_at": None}
    client.require_feature = types.MethodType(client_module.VamsClient.require_feature, client)
    client.unwrap_message = client_module.VamsClient.unwrap_message
    client.paginate = lambda *a, **k: client_module.VamsClient.paginate(client, *a, **k)
    return client


@pytest.fixture
def switched_on(monkeypatch):
    client = _client({"RUNTIMEBUCKETS", "AUTHPROVIDER_COGNITO"})
    monkeypatch.setattr(server, "CLIENT", client)
    return client


def test_get_bucket_returns_the_registration_with_its_validation(switched_on):
    row = {"bucketId": BUCKET_ID, "status": "pending", "validation": {"runId": "r1", "state": "running"}}
    switched_on.api.get_bucket.return_value = row
    assert server.get_bucket(BUCKET_ID) == row
    switched_on.api.get_bucket.assert_called_once_with(BUCKET_ID)


def test_a_bucket_the_role_cannot_read_is_answered_as_data(switched_on):
    from vamscli.utils.exceptions import BucketRegistrationNotFoundError

    switched_on.api.get_bucket.side_effect = BucketRegistrationNotFoundError(
        f"Bucket not found: '{BUCKET_ID}' (no such registration, or your role may not read it)")
    result = server.get_bucket(BUCKET_ID)
    assert result["error"].startswith("Bucket not found:")


def test_without_the_switch_the_tools_answer_the_clis_sentence_and_send_nothing(monkeypatch):
    from vamscli.constants import RUNTIME_BUCKETS_DISABLED_MESSAGE

    client = _client({"AUTHPROVIDER_COGNITO"})
    monkeypatch.setattr(server, "CLIENT", client)
    result = server.get_bucket(BUCKET_ID)
    assert result["error"] == RUNTIME_BUCKETS_DISABLED_MESSAGE
    assert result["error_type"] == "FeatureDisabledError"
    client.api.get_bucket.assert_not_called()


def test_an_unread_feature_list_lets_the_api_answer(monkeypatch):
    client = _client(set(), read=False)
    monkeypatch.setattr(server, "CLIENT", client)
    client.api.get_bucket.return_value = {"bucketId": BUCKET_ID}
    assert server.get_bucket(BUCKET_ID) == {"bucketId": BUCKET_ID}


@pytest.mark.parametrize("kwargs, expected", [
    ({}, {}),
    ({"show_inactive": True}, {"showInactive": "true"}),
    ({"show_disconnected": True, "show_inactive": True}, {"showDisconnected": "true", "showInactive": "true"}),
])
def test_list_buckets_sends_show_inactive_only_when_asked(switched_on, kwargs, expected):
    switched_on.api.list_buckets.return_value = {"Items": [{"bucketId": BUCKET_ID, "status": "pending"}]}
    result = server.list_buckets(**kwargs)
    params = switched_on.api.list_buckets.call_args.kwargs["params"]
    assert {key: params[key] for key in ("showDisconnected", "showInactive") if key in params} == expected
    assert result["Items"][0]["status"] == "pending"


def test_list_buckets_needs_no_switch(monkeypatch):
    """GET /buckets is on every deployment; only the registration routes need RUNTIMEBUCKETS."""
    client = _client({"AUTHPROVIDER_COGNITO"})
    monkeypatch.setattr(server, "CLIENT", client)
    client.api.list_buckets.return_value = {"Items": []}
    assert server.list_buckets(show_inactive=True)["Items"] == []
