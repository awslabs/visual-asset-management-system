"""APIClient methods of the core jobs routes: requests sent, error mapping, the business 429."""

import json
from unittest.mock import MagicMock

import pytest
import requests

from vamscli import constants
from vamscli.utils.api_client import APIClient, _is_business_refusal_429
from vamscli.utils.exceptions import (
    APIError,
    InvalidJobRequestError,
    JobKindNotFoundError,
    JobLimitError,
    JobNotCancellableError,
    JobNotFoundError,
    PermissionDeniedError,
)

BASE = "https://api.example.com"
JOB = {"jobId": "01KDA1B2C3D4E5F6G7H8J9K0MN", "kind": "core.Example", "state": "QUEUED"}


def _response(body=None, status=200, url=BASE):
    response = requests.Response()
    response.status_code = status
    response.url = url
    response._content = b"" if body is None else json.dumps(body).encode("utf-8")
    response.headers["Content-Type"] = "application/json"
    return response


def _client():
    profile_manager = MagicMock()
    profile_manager.is_override_token.return_value = False
    profile_manager.is_token_expired.return_value = False
    profile_manager.load_auth_profile.return_value = {"access_token": "t"}
    return APIClient(BASE, profile_manager=profile_manager)


class _Wire:
    def __init__(self, monkeypatch, client, *responses):
        self.sends = []
        self._responses = list(responses)

        def request(method, url, **kwargs):
            self.sends.append((method, url, kwargs))
            return self._responses.pop(0) if len(self._responses) > 1 else self._responses[0]

        monkeypatch.setattr(client.session, "request", request)


class TestRequests:
    def test_kinds(self, monkeypatch):
        client = _client()
        wire = _Wire(monkeypatch, client, _response({"Items": []}))
        assert client.list_job_kinds() == {"Items": []}
        assert wire.sends[0][0] == "GET" and wire.sends[0][1] == BASE + "/jobs/kinds"

    def test_list_sends_only_the_given_filters(self, monkeypatch):
        client = _client()
        wire = _Wire(monkeypatch, client, _response({"Items": []}))
        client.list_jobs()
        client.list_jobs(kind="core.Example", state="RUNNING", database_id="db", asset_id="a",
                         page_size=10, starting_token="tok")
        assert wire.sends[0][1] == BASE + "/jobs" and wire.sends[0][2]["params"] == {}
        assert wire.sends[1][2]["params"] == {
            "kind": "core.Example", "state": "RUNNING", "databaseId": "db", "assetId": "a",
            "pageSize": 10, "startingToken": "tok"}

    def test_all_users_uses_the_literal_route(self, monkeypatch):
        client = _client()
        wire = _Wire(monkeypatch, client, _response({"Items": []}))
        client.list_jobs(database_id="db", asset_id="a", all_users=True)
        assert wire.sends[0][1] == BASE + "/jobs/all-users"
        assert wire.sends[0][2]["params"] == {"databaseId": "db", "assetId": "a"}

    def test_a_database_alone_is_a_valid_scope(self, monkeypatch):
        client = _client()
        wire = _Wire(monkeypatch, client, _response({"Items": []}))
        client.list_jobs(database_id="db")
        client.list_jobs(database_id="db", all_users=True)
        assert wire.sends[0][2]["params"] == {"databaseId": "db"}
        assert wire.sends[1][1] == BASE + "/jobs/all-users"
        assert wire.sends[1][2]["params"] == {"databaseId": "db"}

    @pytest.mark.parametrize("kwargs", [{"asset_id": "a"}, {"all_users": True}])
    def test_a_bad_scope_is_refused_before_any_request(self, monkeypatch, kwargs):
        client = _client()
        wire = _Wire(monkeypatch, client, _response({"Items": []}))
        with pytest.raises(InvalidJobRequestError):
            client.list_jobs(**kwargs)
        assert wire.sends == []

    def test_get_encodes_the_job_id_as_one_segment(self, monkeypatch):
        client = _client()
        wire = _Wire(monkeypatch, client, _response(JOB))
        assert client.get_job("a/b") == JOB
        assert wire.sends[0][1] == BASE + "/jobs/a%2Fb"

    def test_create_posts_kind_and_params(self, monkeypatch):
        client = _client()
        wire = _Wire(monkeypatch, client, _response(JOB, 202))
        assert client.create_job("core.Example", {"x": 1}) == JOB
        method, url, kwargs = wire.sends[0]
        assert (method, url) == ("POST", BASE + "/jobs")
        assert kwargs["json"] == {"kind": "core.Example", "params": {"x": 1}}

    def test_create_without_params_sends_an_empty_object(self, monkeypatch):
        client = _client()
        wire = _Wire(monkeypatch, client, _response(JOB, 202))
        client.create_job("core.Example")
        assert wire.sends[0][2]["json"] == {"kind": "core.Example", "params": {}}

    def test_cancel_posts_to_the_cancel_route(self, monkeypatch):
        client = _client()
        wire = _Wire(monkeypatch, client, _response(JOB))
        client.cancel_job("j1")
        assert wire.sends[0][0] == "POST" and wire.sends[0][1] == BASE + "/jobs/j1/cancel"


class TestOutputUrl:
    def test_posts_to_the_output_route(self, monkeypatch):
        client = _client()
        body = {"jobId": "j1", "outputId": "o1", "url": "https://x/y", "expiresInSeconds": 300}
        wire = _Wire(monkeypatch, client, _response(body))
        assert client.get_job_output_url("j1", "o1") == body
        assert wire.sends[0][0] == "POST" and wire.sends[0][1] == BASE + "/jobs/j1/outputs/o1/url"

    def test_404_is_one_not_found(self, monkeypatch):
        client = _client()
        _Wire(monkeypatch, client, _response({"message": "Job not found"}, 404))
        with pytest.raises(JobNotFoundError, match="Job output not found"):
            client.get_job_output_url("j1", "o1")

    def test_409_is_not_a_cancel_refusal(self, monkeypatch):
        client = _client()
        _Wire(monkeypatch, client, _response({"message": "The archive has expired"}, 409))
        with pytest.raises(APIError, match="The archive has expired") as caught:
            client.get_job_output_url("j1", "o1")
        assert not isinstance(caught.value, JobNotCancellableError)

    def test_400_is_an_invalid_request(self, monkeypatch):
        client = _client()
        _Wire(monkeypatch, client, _response({"message": "bad output"}, 400))
        with pytest.raises(InvalidJobRequestError, match="bad output"):
            client.get_job_output_url("j1", "o1")

    def test_a_server_error_is_generic(self, monkeypatch):
        client = _client()
        _Wire(monkeypatch, client, _response({"message": "Internal Server Error"}, 500))
        with pytest.raises(APIError):
            client.get_job_output_url("j1", "o1")


class TestErrors:
    def test_create_400_lists_the_reasons(self, monkeypatch):
        client = _client()
        _Wire(monkeypatch, client, _response({"message": "limit: must be >= 1"}, 400))
        with pytest.raises(InvalidJobRequestError, match="limit: must be >= 1"):
            client.create_job("core.Example", {"limit": 0})

    def test_unknown_kind_is_its_own_error(self, monkeypatch):
        client = _client()
        _Wire(monkeypatch, client, _response({"message": "Job kind not found"}, 404))
        with pytest.raises(JobKindNotFoundError):
            client.create_job("core.Nope")

    @pytest.mark.parametrize("call", [
        lambda c: c.get_job("j1"), lambda c: c.cancel_job("j1")])
    def test_job_404_does_not_say_whose_job_it_is(self, monkeypatch, call):
        client = _client()
        _Wire(monkeypatch, client, _response({"message": "Job not found"}, 404))
        with pytest.raises(JobNotFoundError) as caught:
            call(client)
        assert caught.type is JobNotFoundError

    def test_cancel_409(self, monkeypatch):
        client = _client()
        _Wire(monkeypatch, client, _response({"message": "Job cannot be cancelled"}, 409))
        with pytest.raises(JobNotCancellableError):
            client.cancel_job("j1")

    def test_open_job_cap_429_is_a_business_refusal_without_backoff(self, monkeypatch):
        client = _client()
        wire = _Wire(monkeypatch, client, _response({"message": constants.JOB_LIMIT_API_MESSAGE}, 429))
        assert _is_business_refusal_429(wire._responses[0])
        with pytest.raises(JobLimitError, match="Too many open jobs"):
            client.create_job("core.Example")
        assert len(wire.sends) == 1

    def test_create_409_is_a_request_refusal_not_a_cancel_message(self, monkeypatch):
        client = _client()
        _Wire(monkeypatch, client, _response({"message": "A query is already running"}, 409))
        with pytest.raises(InvalidJobRequestError, match="A query is already running") as caught:
            client.create_job("core.Example")
        assert not isinstance(caught.value, JobNotCancellableError)

    def test_create_404_from_a_kind_is_not_a_missing_job(self, monkeypatch):
        client = _client()
        _Wire(monkeypatch, client, _response({"message": "Asset not found"}, 404))
        with pytest.raises(InvalidJobRequestError, match="Asset not found") as caught:
            client.create_job("core.Example", {"assetId": "a"})
        assert not isinstance(caught.value, JobNotFoundError)

    def test_a_kind_429_carries_code_and_wait_and_is_sent_once(self, monkeypatch):
        client = _client()
        body = {"message": "The queue is full", "code": "QUEUE_FULL", "retryAfterSeconds": 30}
        wire = _Wire(monkeypatch, client, _response(body, 429, url=BASE + "/jobs"))
        with pytest.raises(JobLimitError, match="QUEUE_FULL") as caught:
            client.create_job("core.Example")
        assert "30 seconds" in str(caught.value)
        assert caught.value.json_fields == {"code": "QUEUE_FULL", "retryAfterSeconds": 30}
        assert len(wire.sends) == 1

    def test_a_503_with_a_header_wait_is_a_job_limit_error(self, monkeypatch):
        client = _client()
        response = _response({"message": "Busy", "code": "BUSY"}, 503, url=BASE + "/jobs")
        response.headers["Retry-After"] = "12"
        _Wire(monkeypatch, client, response)
        with pytest.raises(JobLimitError) as caught:
            client.create_job("core.Example")
        assert caught.value.json_fields == {"code": "BUSY", "retryAfterSeconds": 12}

    def test_handler_403_is_a_permission_denial(self, monkeypatch):
        client = _client()
        _Wire(monkeypatch, client, _response({"message": "Not Authorized"}, 403))
        with pytest.raises(PermissionDeniedError):
            client.list_jobs(database_id="db", asset_id="a", all_users=True)

    def test_a_server_error_is_a_generic_api_error(self, monkeypatch):
        client = _client()
        _Wire(monkeypatch, client, _response({"message": "Internal Server Error"}, 500))
        with pytest.raises(APIError) as caught:
            client.get_job("j1")
        assert not isinstance(caught.value, (JobNotFoundError, InvalidJobRequestError))
        assert BASE not in str(caught.value)

    def test_the_typed_errors_report_as_api_error_in_json(self, monkeypatch):
        client = _client()
        _Wire(monkeypatch, client, _response({"message": "Job not found"}, 404))
        with pytest.raises(JobNotFoundError) as caught:
            client.get_job("j1")
        assert caught.value.json_error_type == "APIError"
