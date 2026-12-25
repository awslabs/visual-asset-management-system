"""APIClient methods of the asset bucket registration routes (#1735): the request each one sends, and
the API's 400, 404 and 409 mapped to the bucket registration errors with the API's own reason."""

import json
from unittest.mock import MagicMock

import pytest
import requests

from vamscli import constants
from vamscli.utils.api_client import APIClient
from vamscli.utils.exceptions import (
    APIError,
    BucketRegistrationConflictError,
    BucketRegistrationNotFoundError,
    InvalidBucketRegistrationError,
    PermissionDeniedError,
)

BASE = "https://api.example.com"
BUCKET_ID = "a1b2c3d4-e5f6-7890-abcd-ef1234567890"


def _response(body=None, status=200):
    response = requests.Response()
    response.status_code = status
    response.url = BASE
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
    """Records every send and answers each with `response`."""

    def __init__(self, monkeypatch, client, response):
        self.sends = []

        def request(method, url, **kwargs):
            self.sends.append((method, url, kwargs))
            return response

        monkeypatch.setattr(client.session, "request", request)


# (method, args, HTTP method, path, body)
CALLS = [
    ("get_bucket", (BUCKET_ID,), "GET", f"/buckets/{BUCKET_ID}", None),
    ("register_bucket", ({"bucketName": "b", "bucketRegion": "us-east-1", "defaultSyncDatabaseId": "d"},),
     "POST", "/buckets/register", {"bucketName": "b", "bucketRegion": "us-east-1", "defaultSyncDatabaseId": "d"}),
    ("update_bucket", (BUCKET_ID, {"status": "active"}), "PUT", f"/buckets/{BUCKET_ID}", {"status": "active"}),
    ("validate_bucket", (BUCKET_ID,), "POST", f"/buckets/{BUCKET_ID}/validate", None),
    ("delete_bucket", (BUCKET_ID,), "DELETE", f"/buckets/{BUCKET_ID}", None),
    ("get_bucket_access_policy", (BUCKET_ID,), "GET", f"/buckets/{BUCKET_ID}/accessPolicy", None),
]
IDS = [c[0] for c in CALLS]


@pytest.mark.parametrize("name, args, method, path, body", CALLS, ids=IDS)
def test_each_method_sends_its_route_and_returns_the_body(monkeypatch, name, args, method, path, body):
    client = _client()
    answer = {"message": "ok", "bucketId": BUCKET_ID}
    wire = _Wire(monkeypatch, client, _response(answer, 202 if name == "validate_bucket" else 200))

    assert getattr(client, name)(*args) == answer

    sent_method, url, kwargs = wire.sends[0]
    assert (sent_method, url) == (method, BASE + path)
    assert kwargs.get("json") == body


def test_the_paths_are_the_constants_of_the_registered_routes():
    assert constants.API_BUCKETS_REGISTER == "/buckets/register"
    assert constants.API_BUCKET_BY_ID == "/buckets/{bucketId}"
    assert constants.API_BUCKET_VALIDATE == "/buckets/{bucketId}/validate"
    assert constants.API_BUCKET_ACCESS_POLICY == "/buckets/{bucketId}/accessPolicy"


def test_a_bucket_id_stays_one_path_segment(monkeypatch):
    client = _client()
    wire = _Wire(monkeypatch, client, _response({}))
    client.get_bucket("a/validate")
    assert wire.sends[0][1] == BASE + "/buckets/a%2Fvalidate"


MESSAGES = {
    400: "This bucket and prefix are defined in the deployment configuration and cannot be changed here",
    404: "Bucket not found",
    409: "Disable this registration before deleting it",
}


@pytest.mark.parametrize("name, args", [(c[0], c[1]) for c in CALLS if c[0] != "register_bucket"],
                         ids=[c for c in IDS if c != "register_bucket"])
@pytest.mark.parametrize("status, error_class, text", [
    (400, InvalidBucketRegistrationError, f"Bucket registration refused: {MESSAGES[400]}"),
    (404, BucketRegistrationNotFoundError,
     f"Bucket not found: '{BUCKET_ID}' (no such registration, or your role may not read it)"),
    (409, BucketRegistrationConflictError, f"Bucket registration conflict: {MESSAGES[409]}"),
])
def test_a_refusal_is_its_typed_error_with_the_apis_reason(monkeypatch, name, args, status, error_class, text):
    client = _client()
    _Wire(monkeypatch, client, _response({"message": MESSAGES[status]}, status))
    with pytest.raises(error_class) as excinfo:
        getattr(client, name)(*args)
    assert str(excinfo.value) == text
    # The class stays typed for the commands; --json-output and the MCP tools report APIError.
    assert excinfo.value.json_error_type == "APIError"


@pytest.mark.parametrize("status, error_class", [
    (400, InvalidBucketRegistrationError), (409, BucketRegistrationConflictError)])
def test_register_maps_its_400_and_409(monkeypatch, status, error_class):
    client = _client()
    _Wire(monkeypatch, client, _response({"message": "This bucket and prefix are already registered"}, status))
    with pytest.raises(error_class, match="This bucket and prefix are already registered"):
        client.register_bucket({"bucketName": "b"})


def test_register_leaves_a_404_to_the_generic_error(monkeypatch):
    """POST /buckets/register names no registration, so its 404 is not `Bucket not found`."""
    client = _client()
    _Wire(monkeypatch, client, _response({"message": "Route not found"}, 404))
    with pytest.raises(APIError) as excinfo:
        client.register_bucket({"bucketName": "b"})
    assert not isinstance(excinfo.value, BucketRegistrationNotFoundError)
    assert "Route not found" in str(excinfo.value)


def test_a_handler_403_is_the_permission_refusal_with_the_apis_reason(monkeypatch):
    client = _client()
    _Wire(monkeypatch, client, _response({"message": "Not Authorized"}, 403))
    with pytest.raises(PermissionDeniedError, match="Access forbidden. Not Authorized"):
        client.update_bucket(BUCKET_ID, {"status": "disabled"})


def test_a_500_is_the_generic_server_error(monkeypatch):
    client = _client()
    _Wire(monkeypatch, client, _response({"message": "boom"}, 500))
    with pytest.raises(APIError) as excinfo:
        client.delete_bucket(BUCKET_ID)
    assert not isinstance(excinfo.value, (BucketRegistrationConflictError, BucketRegistrationNotFoundError))
    assert "Server error (500): boom" in str(excinfo.value)
    assert "for url" not in str(excinfo.value)
