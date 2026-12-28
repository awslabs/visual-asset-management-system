"""The asset bucket registration tools (#1735) on the read side: `get_bucket`, `get_bucket_access_policy`,
`list_buckets(show_inactive)`
and the RUNTIMEBUCKETS pre-flight every bucket registration tool opens with."""

from unittest.mock import MagicMock
import types

import pytest

from vams_mcp import client as client_module
from vams_mcp import server

BUCKET_ID = "a1b2c3d4-e5f6-7890-abcd-ef1234567890"


def _client(switches, read=True, reports=True):
    client = MagicMock()
    client.config = server.CONFIG
    client.has_feature.side_effect = lambda name: name in set(switches)
    # Whether the sign-in's /secure-config answer carried the run-time bucket field (VAMS 2.8.0 and later).
    client.reports_runtime_bucket_registration.return_value = reports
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


def test_get_bucket_access_policy_returns_the_generated_access(switched_on):
    answer = {"bucketId": BUCKET_ID, "bucketPolicy": {"Statement": [{"Sid": "VamsReadObjects0a1b2c3d"}]},
              "keyPolicyStatements": [], "eventBridge": {}, "cors": {"corsRule": None}, "notes": []}
    switched_on.api.get_bucket_access_policy.return_value = answer
    assert server.get_bucket_access_policy(BUCKET_ID) == answer
    switched_on.api.get_bucket_access_policy.assert_called_once_with(BUCKET_ID)


def test_the_access_policy_refused_for_a_read_only_role_is_answered_as_data(switched_on):
    from vamscli.utils.exceptions import PermissionDeniedError

    switched_on.api.get_bucket_access_policy.side_effect = PermissionDeniedError("Not Authorized")
    result = server.get_bucket_access_policy(BUCKET_ID)
    assert "Not Authorized" in result["error"]


def test_get_bucket_access_policy_is_in_every_tool_set_that_holds_get_bucket():
    from vams_mcp import toolsets

    holding = [name for name, tools in toolsets.TOOLSETS.items() if "get_bucket" in tools]
    assert holding == ["admin"]
    assert "get_bucket_access_policy" in toolsets.TOOLSETS["admin"]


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
    for tool, api in ((server.get_bucket, client.api.get_bucket),
                      (server.get_bucket_access_policy, client.api.get_bucket_access_policy)):
        result = tool(BUCKET_ID)
        assert result["error"] == RUNTIME_BUCKETS_DISABLED_MESSAGE
        assert result["error_type"] == "FeatureDisabledError"
        api.assert_not_called()


@pytest.mark.parametrize("reports, message_name", [
    (True, "RUNTIME_BUCKETS_DISABLED_MESSAGE"),
    (False, "RUNTIME_BUCKETS_UNSUPPORTED_MESSAGE"),
    (None, "RUNTIME_BUCKETS_DISABLED_OR_UNSUPPORTED_MESSAGE"),
])
def test_without_the_switch_the_answer_says_whether_the_setting_is_off_or_the_version_is_older(
        monkeypatch, reports, message_name):
    """As the CLI: a deployment whose /secure-config does not answer the run-time bucket field runs a VAMS
    version before 2.8.0, so the tools do not tell its user to turn a setting on that it does not have."""
    from vamscli import constants

    client = _client({"AUTHPROVIDER_COGNITO"}, reports=reports)
    monkeypatch.setattr(server, "CLIENT", client)
    result = server.get_bucket(BUCKET_ID)
    assert result["error"] == getattr(constants, message_name)
    assert result["error_type"] == "FeatureDisabledError"
    client.api.get_bucket.assert_not_called()
    if reports is False:
        assert "2.8.0" in result["error"] and "enabled is false" not in result["error"]


def test_with_the_switch_the_version_record_is_not_read(switched_on):
    switched_on.api.get_bucket.return_value = {"bucketId": BUCKET_ID}
    assert server.get_bucket(BUCKET_ID) == {"bucketId": BUCKET_ID}
    switched_on.reports_runtime_bucket_registration.assert_not_called()


@pytest.mark.parametrize("answer, expected", [
    ({"featuresEnabled": "AUTHPROVIDER_COGNITO", "runtimeBucketRegions": []}, True),
    ({"featuresEnabled": "AUTHPROVIDER_COGNITO,RUNTIMEBUCKETS", "runtimeBucketRegions": ["us-east-1"]}, True),
    ({"featuresEnabled": "AUTHPROVIDER_COGNITO"}, False),
])
def test_the_remote_switch_cache_records_whether_the_deployment_answers_the_field(answer, expected):
    api = MagicMock()
    api.get_secure_config.return_value = answer
    cache = client_module.FeatureSwitchCache(ttl=300)
    assert cache.reports_runtime_bucket_registration(api) is expected
    # One read serves the switches and the record until the time to live passes.
    cache.enabled(api)
    assert api.get_secure_config.call_count == 1


def test_a_remote_request_reads_the_record_from_the_shared_cache():
    api = MagicMock()
    api.get_secure_config.return_value = {"featuresEnabled": "AUTHPROVIDER_COGNITO"}
    cache = client_module.FeatureSwitchCache(ttl=300)
    remote = client_module.TokenVamsClient.__new__(client_module.TokenVamsClient)
    remote.api = api
    remote._features = cache
    assert remote.reports_runtime_bucket_registration() is False
    assert remote.has_feature("RUNTIMEBUCKETS") is False


def test_a_local_client_reads_the_record_of_the_profile():
    local = client_module.VamsClient.__new__(client_module.VamsClient)
    local._profile = MagicMock()
    local._profile.reports_runtime_bucket_registration.return_value = False
    assert local.reports_runtime_bucket_registration() is False


def test_an_unread_feature_list_lets_the_api_answer(monkeypatch):
    client = _client(set(), read=False)
    monkeypatch.setattr(server, "CLIENT", client)
    client.api.get_bucket.return_value = {"bucketId": BUCKET_ID}
    assert server.get_bucket(BUCKET_ID) == {"bucketId": BUCKET_ID}


@pytest.mark.parametrize("kwargs, expected", [
    ({}, {}),
    ({"show_inactive": True}, {"showDisconnected": "true", "showInactive": "true"}),
    ({"show_disconnected": True, "show_inactive": True}, {"showDisconnected": "true", "showInactive": "true"}),
])
def test_list_buckets_sends_show_inactive_only_when_asked(switched_on, kwargs, expected):
    switched_on.api.list_buckets.return_value = {"Items": [{"bucketId": BUCKET_ID, "status": "pending"}]}
    result = server.list_buckets(**kwargs)
    params = switched_on.api.list_buckets.call_args.kwargs["params"]
    assert {key: params[key] for key in ("showDisconnected", "showInactive") if key in params} == expected
    assert result["Items"][0]["status"] == "pending"


class _StrictBucketListing:
    """GET /buckets as the API pages it: each table read takes max(pageSize, scan_rows) rows, the page stops at
    the readable row that fills it, and NextToken is the position right after that row (or after the last row
    read when the page does not fill). Three rows in four are readable (each row's own property)."""

    def __init__(self, count, scan_rows=4):
        self.rows = [{"bucketId": f"b{index:03d}", "readable": index % 4 != 3} for index in range(count)]
        self.scan_rows = scan_rows
        self.sizes = []

    def readable(self):
        return [row["bucketId"] for row in self.rows if row["readable"]]

    def __call__(self, params):
        page_size = int(params["pageSize"])
        self.sizes.append(page_size)
        position = int(params.get("startingToken") or 0)
        items = []
        while position < len(self.rows) and len(items) < page_size:
            for row in self.rows[position:position + max(page_size, self.scan_rows)]:
                position += 1
                if row["readable"]:
                    items.append({"bucketId": row["bucketId"]})
                    if len(items) == page_size:
                        break
        assert len(items) <= page_size
        return {"Items": items, "NextToken": str(position) if position < len(self.rows) else None}


@pytest.mark.parametrize("max_items", [1, 2, 5, 7, 20])
def test_list_buckets_with_max_items_lists_every_row_once_when_walked_on(switched_on, max_items):
    """A GET /buckets page holds at most its pageSize, and the walk's last page asks only for the rows still
    wanted, so no page is cut: walking on with the token lists every row once."""
    listing = _StrictBucketListing(count=40)
    switched_on.api.list_buckets.side_effect = lambda params: listing(params)
    listed, token, calls = [], None, 0
    while True:
        calls += 1
        result = server.list_buckets(max_items=max_items, starting_token=token)
        assert len(result["Items"]) <= max_items
        listed.extend(row["bucketId"] for row in result["Items"])
        token = result.get("NextToken")
        if not token or calls > 100:
            break
    assert listed == listing.readable()
    assert all(size <= max_items for size in listing.sizes)


def test_a_bounded_walk_asks_its_last_page_for_only_the_rows_still_wanted(switched_on):
    """With pages of 2, a walk bounded at 5 asks for 2, 2 and then 1 row, so its token resumes right after the
    fifth row and the resumed walk starts at the sixth."""
    listing = _StrictBucketListing(count=40)
    result = client_module.VamsClient.paginate(switched_on, listing, max_items=5, page_size=2)
    assert listing.sizes == [2, 2, 1]
    assert [row["bucketId"] for row in result["Items"]] == listing.readable()[:5] and result["NextToken"]
    resumed = client_module.VamsClient.paginate(switched_on, listing, max_items=40,
                                                starting_token=result["NextToken"])
    assert [row["bucketId"] for row in result["Items"] + resumed["Items"]] == listing.readable()


def test_list_buckets_needs_no_switch(monkeypatch):
    """GET /buckets is on every deployment; only the registration routes need RUNTIMEBUCKETS."""
    client = _client({"AUTHPROVIDER_COGNITO"})
    monkeypatch.setattr(server, "CLIENT", client)
    client.api.list_buckets.return_value = {"Items": []}
    assert server.list_buckets(show_inactive=True)["Items"] == []


def test_a_route_the_deployment_no_longer_has_says_to_sign_in_again(switched_on):
    """The switch turned off after the sign-in: the CLI's typed error reaches the agent with its sentence."""
    from vamscli.constants import RUNTIME_BUCKETS_UNAVAILABLE_MESSAGE
    from vamscli.utils.exceptions import BucketRegistrationUnavailableError

    switched_on.api.get_bucket.side_effect = BucketRegistrationUnavailableError(RUNTIME_BUCKETS_UNAVAILABLE_MESSAGE)
    result = server.get_bucket(BUCKET_ID)
    assert result["error"] == RUNTIME_BUCKETS_UNAVAILABLE_MESSAGE


def test_the_description_says_a_check_that_did_not_run_is_no_failure():
    assert "`notRun` is no failure" in " ".join(server.get_bucket.__doc__.split())


def test_the_description_points_to_the_check_table_of_the_docs():
    # The report is answered as the API answers it; what each check verifies and how to pass it is the check
    # table of the External Amazon S3 bucket setup guide.
    assert "Check fixes: External S3 setup docs." in " ".join(server.get_bucket.__doc__.split())
