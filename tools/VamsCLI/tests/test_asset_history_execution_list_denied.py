"""The asset history and asset execution list clients report a 403 as a permission refusal (issue #2105).

The API decides read access on these routes before it reports whether the asset exists, so a caller
without read access gets 403 {"message": "Not Authorized"} for a missing asset as for an existing one.
The request layer already raises that handler refusal as `PermissionDeniedError`; each method's own
status mapping, which sees a 403 that reaches it as an HTTP error, reports it the same way instead of
as a failed sign-in. A 401 is still a sign-in problem.
"""

import pytest
import requests

from vamscli.utils.exceptions import AuthenticationError, PermissionDeniedError

from tests.test_api_403_classification import HANDLER_DENY, _client, _response, _Wire

DB = "db-a"
ASSET = "xasset-1"

CALLS = [
    pytest.param(lambda c: c.get_asset_history(DB, ASSET), id="asset-history"),
    pytest.param(lambda c: c.list_workflow_executions(DB, ASSET), id="asset-execution-list"),
    pytest.param(lambda c: c.list_workflow_executions(DB, ASSET, "wf-db", "wf1"), id="workflow-execution-list"),
]


def _http_error(status, body):
    response = _response(body, status=status)
    return requests.exceptions.HTTPError(f"{status} Client Error", response=response)


@pytest.mark.parametrize("call", CALLS)
def test_a_refused_asset_on_the_wire_is_a_permission_refusal(monkeypatch, call):
    client = _client()
    wire = _Wire(monkeypatch, client, _response(HANDLER_DENY))

    with pytest.raises(PermissionDeniedError) as excinfo:
        call(client)

    assert str(excinfo.value) == "Access forbidden. Not Authorized"
    assert (len(wire.sends), wire.refreshes) == (1, 0)


@pytest.mark.parametrize("call", CALLS)
def test_a_403_reaching_the_method_is_a_permission_refusal(monkeypatch, call):
    client = _client()

    def refused(*args, **kwargs):
        raise _http_error(403, HANDLER_DENY)

    monkeypatch.setattr(client, "get", refused)

    with pytest.raises(PermissionDeniedError) as excinfo:
        call(client)

    assert not isinstance(excinfo.value, AuthenticationError)
    assert str(excinfo.value) == "Access forbidden. Not Authorized"


@pytest.mark.parametrize("call", CALLS)
def test_a_401_reaching_the_method_is_still_a_sign_in_problem(monkeypatch, call):
    client = _client()

    def unauthenticated(*args, **kwargs):
        raise _http_error(401, {"message": "Unauthorized"})

    monkeypatch.setattr(client, "get", unauthenticated)

    with pytest.raises(AuthenticationError) as excinfo:
        call(client)

    assert str(excinfo.value).startswith("Authentication failed")
