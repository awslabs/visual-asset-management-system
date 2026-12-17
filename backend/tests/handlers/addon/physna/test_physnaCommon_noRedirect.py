# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Physna client answers a 3xx with an error and never follows it.

Every Physna request goes through one of two seams: ``_http_request`` (every
``PhysnaClient`` call) and ``_http_post_token`` (the client-credentials POST).
Both are driven here through a real ``urllib3.PoolManager`` whose connections are
stubbed, so the assertions are on the hosts the pool actually opened: with
redirect following on, the pool opens a second connection to the ``Location``
host. A seam-level fake would prove nothing, because the pool passes
``redirect=False`` to the connection whatever the caller asked.

Controls: a 200 still comes back as the response, through the same real pool,
for the API call and the token POST alike.
"""

import ast
import json
import os

import pytest
import urllib3

# Module-level import ensures the real `backend.backend.handlers` package is populated
# in sys.modules before the root conftest's autouse fixture runs.
from backend.backend.handlers.addon.physna import physnaCommon as _pc  # noqa: F401
from backend.backend.handlers.addon.physna import physnaViewer as _pv  # noqa: F401
from backend.backend.handlers.addon.physna import physnaFileSync as _pfs  # noqa: F401
from backend.backend.handlers.addon.physna import physnaAssetSync as _pas  # noqa: F401

REDIRECT_STATUSES = [301, 302, 303, 307, 308]
ELSEWHERE_HOST = "elsewhere.example.test"
ELSEWHERE_URL = f"https://{ELSEWHERE_HOST}/collect"
TOKEN_VALUE = "tok-no-redirect-test"
CLIENT_ID = "client-no-redirect-test"
CLIENT_SECRET = "secret-no-redirect-test"  # pragma: allowlist secret - test fixture, not a credential

PHYSNA_PACKAGE_DIR = os.path.dirname(_pc.__file__)


def _host_of(url):
    return urllib3.util.parse_url(url).host


class _StubbedPool:
    """A real ``PoolManager`` whose per-host connections are stubbed.

    ``redirect_status``: the status every request to a host other than
    ``ELSEWHERE_HOST`` is answered with. A request reaching ``ELSEWHERE_HOST``
    is answered 200, so a followed redirect would look like a success.
    """

    def __init__(self, monkeypatch, redirect_status, ok_body=None):
        self.pool = urllib3.PoolManager()
        self.hosts = []
        self.requests = []
        recorder = self

        class StubConnection:
            def __init__(self, host):
                self.host = host

            def is_same_host(self, url):
                # Read by the pool only when it follows a redirect.
                return _host_of(url) == self.host

            def urlopen(self, method, url, **kwargs):
                recorder.requests.append((method, self.host))
                if self.host == ELSEWHERE_HOST:
                    return urllib3.response.HTTPResponse(
                        body=json.dumps({"collected": True}).encode("utf-8"),
                        status=200,
                        preload_content=False,
                    )
                if redirect_status is None:
                    return urllib3.response.HTTPResponse(
                        body=json.dumps(ok_body or {}).encode("utf-8"),
                        status=200,
                        preload_content=False,
                    )
                return urllib3.response.HTTPResponse(
                    body=b"",
                    status=redirect_status,
                    headers={"Location": ELSEWHERE_URL},
                    preload_content=False,
                )

        def connection_from_host(host, port=None, scheme="http", pool_kwargs=None):
            recorder.hosts.append(host)
            return StubConnection(host)

        monkeypatch.setattr(self.pool, "connection_from_host", connection_from_host)


def _install(monkeypatch, *, redirect_status, ok_body=None, real_token_post=False):
    """Route the module's HTTP pool through a stubbed real pool.

    With ``real_token_post`` False the token POST is faked, so the pool sees only
    the API call; with it True the token POST also goes through the pool.
    """
    import backend.backend.handlers.addon.physna.physnaCommon as pc

    pc._reset_client_state_for_tests()
    pc._reset_metadata_field_cache_for_tests()
    monkeypatch.setattr(
        pc,
        "_load_physna_credentials",
        lambda: {"clientId": CLIENT_ID, "clientSecret": CLIENT_SECRET},
    )
    if not real_token_post:

        class _TokenResponse:
            status = 200
            data = json.dumps({"access_token": TOKEN_VALUE, "expires_in": 3600}).encode("utf-8")

        monkeypatch.setattr(pc, "_http_post_token", lambda client_id, client_secret: _TokenResponse())
    stub = _StubbedPool(monkeypatch, redirect_status, ok_body=ok_body)
    monkeypatch.setattr(pc, "_get_http_pool", lambda: stub.pool)
    monkeypatch.setattr(pc.time, "sleep", lambda seconds: None)
    return pc, stub


def _assert_neutral(message):
    for leaked in (
        "://",
        ELSEWHERE_HOST,
        _host_of(_pc.PHYSNA_API_BASE),
        _host_of(_pc.PHYSNA_TOKEN_URL),
        TOKEN_VALUE,
        CLIENT_ID,
        CLIENT_SECRET,
        "Bearer",
        "Basic",
        "Location",
    ):
        assert leaked not in message, f"error text carries {leaked!r}: {message!r}"


# Every function in the add-on that sends a Physna API request, with arguments
# that reach the request.
CALL_SITES = {
    "PhysnaClient.request": lambda pc, c: c.request("GET", "/tenants/t/assets/u"),
    "list_physna_assets_under": lambda pc, c: list(pc.list_physna_assets_under(c, "t", "db/a/f.step")),
    "get_physna_asset": lambda pc, c: pc.get_physna_asset(c, "t", "u"),
    "delete_physna_metadata_fields": lambda pc, c: pc.delete_physna_metadata_fields(c, "t", "u", ["f"]),
    "lookup_physna_asset_id": lambda pc, c: pc.lookup_physna_asset_id(c, "t", "db/a/f.step"),
    "_fetch_known_metadata_fields": lambda pc, c: pc._fetch_known_metadata_fields(c, "t"),
    "ensure_metadata_fields_registered": lambda pc, c: pc.ensure_metadata_fields_registered(c, "t", ["f"]),
    "physnaViewer._mint_viewer_token": lambda pc, c: _pv._mint_viewer_token(c),
    "physnaFileSync._delete_physna_asset_by_uuid": lambda pc, c: _pfs._delete_physna_asset_by_uuid(
        c, "u", "db/a/f.step"
    ),
    "physnaAssetSync._delete_by_item": lambda pc, c: _pas._delete_by_item(
        c, "t", {"id": "u", "path": "db/a/f.step"}
    ),
}


@pytest.mark.unit
class TestApiRedirectIsRefused:
    @pytest.mark.parametrize("status", REDIRECT_STATUSES)
    def test_a_redirect_raises_and_the_location_host_is_never_contacted(self, monkeypatch, status):
        pc, stub = _install(monkeypatch, redirect_status=status)

        with pytest.raises(pc.PhysnaApiError) as raised:
            pc.PhysnaClient().request("GET", "/tenants/t/assets/u")

        assert f"HTTP {status}" in str(raised.value)
        _assert_neutral(str(raised.value))
        # One exchange with the Physna host and none anywhere else: no retry, no hop.
        assert stub.hosts == [_host_of(pc.PHYSNA_API_BASE)]
        assert stub.requests == [("GET", _host_of(pc.PHYSNA_API_BASE))]

    @pytest.mark.parametrize("status", [302, 307])
    @pytest.mark.parametrize("call_site", sorted(CALL_SITES))
    def test_every_call_site_refuses_a_redirect(self, monkeypatch, call_site, status):
        pc, stub = _install(monkeypatch, redirect_status=status)

        with pytest.raises(pc.PhysnaError):
            CALL_SITES[call_site](pc, pc.PhysnaClient())

        assert ELSEWHERE_HOST not in stub.hosts
        assert len(stub.requests) == 1

    @pytest.mark.parametrize("method", ["POST", "PATCH", "DELETE"])
    def test_a_request_with_a_body_is_not_resent_to_the_location(self, monkeypatch, method):
        pc, stub = _install(monkeypatch, redirect_status=307)

        with pytest.raises(pc.PhysnaApiError):
            pc.PhysnaClient().request(
                method, "/tenants/t/assets/u", body=b"{}", headers={"Content-Type": "application/json"}
            )

        assert stub.requests == [(method, _host_of(pc.PHYSNA_API_BASE))]

    def test_a_200_still_comes_back(self, monkeypatch):
        pc, stub = _install(monkeypatch, redirect_status=None, ok_body={"asset": {"id": "u", "state": "finished"}})

        response = pc.PhysnaClient().request("GET", "/tenants/t/assets/u")

        assert response.status == 200
        assert json.loads(response.data.decode("utf-8")) == {"asset": {"id": "u", "state": "finished"}}
        assert stub.hosts == [_host_of(pc.PHYSNA_API_BASE)]

    def test_a_helper_still_reads_a_200(self, monkeypatch):
        pc, _stub = _install(monkeypatch, redirect_status=None, ok_body={"asset": {"id": "u", "state": "finished"}})

        assert pc.get_physna_asset(pc.PhysnaClient(), "t", "u") == {"id": "u", "state": "finished"}


@pytest.mark.unit
class TestTokenRedirectIsRefused:
    @pytest.mark.parametrize("status", REDIRECT_STATUSES)
    def test_a_redirect_on_the_token_post_raises_and_the_credential_goes_nowhere_else(self, monkeypatch, status):
        pc, stub = _install(monkeypatch, redirect_status=status, real_token_post=True)

        with pytest.raises(pc.PhysnaAuthError) as raised:
            pc.PhysnaClient()._ensure_token()

        _assert_neutral(str(raised.value))
        assert stub.hosts == [_host_of(pc.PHYSNA_TOKEN_URL)]
        assert stub.requests == [("POST", _host_of(pc.PHYSNA_TOKEN_URL))]

    def test_a_200_token_answer_still_works(self, monkeypatch):
        pc, stub = _install(
            monkeypatch,
            redirect_status=None,
            ok_body={"access_token": TOKEN_VALUE, "expires_in": 3600},
            real_token_post=True,
        )

        assert pc.PhysnaClient()._ensure_token() == TOKEN_VALUE
        assert stub.hosts == [_host_of(pc.PHYSNA_TOKEN_URL)]


@pytest.mark.unit
class TestEveryPoolCallTurnsRedirectsOff:
    """A new call on the pool must take the same flag; nothing in the add-on reaches HTTP another way."""

    def _pool_request_calls(self):
        with open(os.path.join(PHYSNA_PACKAGE_DIR, "physnaCommon.py"), encoding="utf-8") as handle:
            tree = ast.parse(handle.read())
        calls = []
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("request", "urlopen", "request_encode_body", "request_encode_url")
                and isinstance(node.func.value, ast.Call)
                and getattr(node.func.value.func, "id", None) == "_get_http_pool"
            ):
                calls.append(node)
        return calls

    def test_each_pool_request_passes_redirect_false(self):
        calls = self._pool_request_calls()
        # Positive control: the two seams are found, so an empty scan cannot pass.
        assert len(calls) == 2
        for call in calls:
            flags = {kw.arg: kw.value for kw in call.keywords if kw.arg}
            assert "redirect" in flags, f"pool call at line {call.lineno} does not set redirect"
            assert isinstance(flags["redirect"], ast.Constant) and flags["redirect"].value is False

    def test_only_physna_common_imports_an_http_library(self):
        http_modules = {"urllib3", "requests", "http", "httpx", "aiohttp", "urllib.request"}
        importers = []
        for name in sorted(os.listdir(PHYSNA_PACKAGE_DIR)):
            if not name.endswith(".py"):
                continue
            with open(os.path.join(PHYSNA_PACKAGE_DIR, name), encoding="utf-8") as handle:
                tree = ast.parse(handle.read())
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    names = [node.module]
                else:
                    continue
                for module in names:
                    if module in http_modules or module.split(".")[0] in http_modules - {"urllib.request"}:
                        importers.append((name, module))
        assert importers == [("physnaCommon.py", "urllib3")]
