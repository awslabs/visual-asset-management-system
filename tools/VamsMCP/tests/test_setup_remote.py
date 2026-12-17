"""``vams-mcp setup-remote``: the auth configuration it writes from the deployment's public settings.

The fake deployment of ``tests/remote_support.py`` serves ``/api/amplify-config`` and the issuer's
OpenID Connect discovery document on loopback. The command must write a file the server loads, print
the values a remote MCP client needs, refuse the web application's own client, and handle no token.
"""

import json
import os
import stat

import pytest

from vams_mcp import cli, setup_remote
from vams_mcp.remote_auth import RemoteAuthSettings

from .remote_support import POOL_ID, REMOTE_CLIENT_ID, WEB_CLIENT_ID, FakeDeployment

RESOURCE = "https://mcp.example.com/mcp"


@pytest.fixture
def cognito():
    with FakeDeployment("cognito") as fake:
        yield fake


@pytest.fixture
def external():
    with FakeDeployment("external") as fake:
        yield fake


def _run(fake, tmp_path, *extra, client_id=REMOTE_CLIENT_ID):
    output = tmp_path / "auth.json"
    code = setup_remote.main([
        "--vams-url", fake.base, "--resource-url", RESOURCE, "--client-id", client_id,
        "--output", str(output), "--json", *extra,
    ])
    return code, output


def test_cognito_setup_writes_a_configuration_the_server_loads(cognito, tmp_path, capsys):
    code, output = _run(cognito, tmp_path)
    assert code == 0
    settings = RemoteAuthSettings.load(str(output))
    assert settings.provider == "cognito"
    assert settings.issuer == f"{cognito.base}/{POOL_ID}"
    assert settings.jwks_uri == f"{cognito.base}/{POOL_ID}/.well-known/jwks.json"
    assert settings.api_url == cognito.api_url
    assert settings.audiences == (REMOTE_CLIENT_ID,)
    assert settings.scopes == ("openid", "email", "profile")
    assert stat.S_IMODE(os.stat(output).st_mode) == 0o644

    summary = json.loads(capsys.readouterr().out)
    assert summary["mcpClient"] == {
        "endpoint": RESOURCE,
        "clientId": REMOTE_CLIENT_ID,
        "authorizationUrl": f"{cognito.base}/oauth2/authorize",
        "tokenUrl": f"{cognito.base}/oauth2/token",
        "scopes": "openid email profile",
    }
    assert any("additionalTokenAudiences" in step for step in summary["operatorSteps"])


def test_the_file_holds_no_token_or_secret(cognito, tmp_path):
    _, output = _run(cognito, tmp_path)
    data = json.loads(output.read_text())
    flat = json.dumps(data).lower()
    assert "secret" not in flat and "password" not in flat
    assert set(data) == {"version", "apiUrl", "resourceUrl", "provider", "issuer", "jwksUri", "audiences",
                         "scopes", "client", "webAppClientId"}
    assert data["webAppClientId"] == WEB_CLIENT_ID
    assert set(data["client"]) == {"clientId", "authorizationUrl", "tokenUrl"}


def test_a_cognito_domain_gives_the_managed_login_urls(cognito, tmp_path, capsys):
    code, _ = _run(cognito, tmp_path, "--cognito-domain", "vams-mcp.auth.us-east-1.amazoncognito.com")
    assert code == 0
    client = json.loads(capsys.readouterr().out)["mcpClient"]
    assert client["authorizationUrl"] == "https://vams-mcp.auth.us-east-1.amazoncognito.com/oauth2/authorize"
    assert client["tokenUrl"] == "https://vams-mcp.auth.us-east-1.amazoncognito.com/oauth2/token"


def test_the_web_applications_own_client_is_refused(cognito, tmp_path, capsys):
    code, output = _run(cognito, tmp_path, client_id=WEB_CLIENT_ID)
    assert code == 1 and not output.exists()
    assert "separate app client" in capsys.readouterr().err


def test_a_value_that_is_not_a_cognito_client_id_is_refused(cognito, tmp_path, capsys):
    code, _ = _run(cognito, tmp_path, client_id="not a client/id")
    assert code == 1 and "Cognito app client id" in capsys.readouterr().err


def test_extra_audiences_are_kept_and_bounded(cognito, tmp_path, capsys):
    code, output = _run(cognito, tmp_path, "--audience", "secondclient00000000000000")
    assert code == 0
    assert RemoteAuthSettings.load(str(output)).audiences == (REMOTE_CLIENT_ID, "secondclient00000000000000")
    many = [arg for i in range(10) for arg in ("--audience", f"client{i:020d}")]
    code, _ = _run(cognito, tmp_path, "--force", *many)
    assert code == 1 and "at most 10" in capsys.readouterr().err


def test_an_existing_file_is_replaced_only_with_force(cognito, tmp_path, capsys):
    assert _run(cognito, tmp_path)[0] == 0
    assert _run(cognito, tmp_path)[0] == 1 and "--force" in capsys.readouterr().err
    assert _run(cognito, tmp_path, "--force")[0] == 0


def test_external_idp_setup_reads_the_discovery_document(external, tmp_path, capsys):
    code, output = _run(external, tmp_path, "--audience", "api://vams")
    assert code == 0
    settings = RemoteAuthSettings.load(str(output))
    assert settings.provider == "external"
    assert (settings.issuer, settings.jwks_uri) == (external.issuer, external.jwks_uri)
    assert settings.audiences == (REMOTE_CLIENT_ID, "api://vams")
    assert settings.scopes == ("openid", "profile")
    assert json.loads(capsys.readouterr().out)["mcpClient"]["tokenUrl"] == f"{external.base}/oauth2/token"


def test_an_unreachable_deployment_is_reported(tmp_path, capsys):
    code = setup_remote.main(["--vams-url", "http://127.0.0.1:9", "--resource-url", RESOURCE,
                              "--client-id", REMOTE_CLIENT_ID, "--output", str(tmp_path / "a.json")])
    assert code == 1 and "could not reach" in capsys.readouterr().err


def test_the_vams_mcp_command_dispatches_setup_remote(cognito, tmp_path, capsys):
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["setup-remote", "--vams-url", cognito.base, "--resource-url", RESOURCE,
                  "--client-id", REMOTE_CLIENT_ID, "--output", str(tmp_path / "a.json")])
    assert exit_info.value.code == 0
    out = capsys.readouterr().out
    assert "Values for the remote MCP client" in out and REMOTE_CLIENT_ID in out


def test_the_web_applications_own_client_is_refused_as_an_audience(cognito, tmp_path, capsys):
    code, output = _run(cognito, tmp_path, "--audience", WEB_CLIENT_ID)
    assert code == 1 and not output.exists()
    assert "web application's own client" in capsys.readouterr().err


def test_the_external_idps_web_client_is_refused_as_an_audience(external, tmp_path, capsys):
    external_web = "external-web-client"
    original = external.amplify_config

    def with_web_client():
        return {**original(), "externalOAuthIdpClientId": external_web}

    external.amplify_config = with_web_client
    code, output = _run(external, tmp_path, "--audience", external_web)
    assert code == 1 and not output.exists()
    assert "web application's own client" in capsys.readouterr().err


def test_the_fallback_user_pool_host_follows_the_partition():
    assert setup_remote._dns_suffix("eusc-de-east-1") == "amazonaws.eu"
    assert setup_remote._dns_suffix("us-gov-west-1") == "amazonaws.com"
    assert setup_remote._dns_suffix("us-east-1") == "amazonaws.com"


def test_external_idp_setup_records_the_deployments_user_id_claim_and_the_audience_claims(
    external, tmp_path, capsys
):
    original = external.amplify_config
    external.amplify_config = lambda: {**original(), "externalOAuthIdpUserIdClaim": "email"}
    code, output = _run(external, tmp_path, "--audience-claim", "client_id", "--audience-claim", "aud")
    assert code == 0
    settings = RemoteAuthSettings.load(str(output))
    assert (settings.audience_claims, settings.user_id_claim) == (("client_id", "aud"), "email")
    written = json.loads(output.read_text())
    assert (written["audienceClaims"], written["userIdClaim"]) == (["client_id", "aud"], "email")


def test_external_idp_setup_without_the_claim_settings_writes_neither_key(external, tmp_path, capsys):
    external.amplify_config = lambda: {**FakeDeployment.amplify_config(external), "externalOAuthIdpUserIdClaim": "undefined"}
    code, output = _run(external, tmp_path)
    assert code == 0
    written = json.loads(output.read_text())
    assert "audienceClaims" not in written and "userIdClaim" not in written


def test_the_user_id_claim_flag_overrides_the_deployments(external, tmp_path, capsys):
    original = external.amplify_config
    external.amplify_config = lambda: {**original(), "externalOAuthIdpUserIdClaim": "email"}
    code, output = _run(external, tmp_path, "--user-id-claim", "preferred_username")
    assert code == 0
    assert RemoteAuthSettings.load(str(output)).user_id_claim == "preferred_username"


@pytest.mark.parametrize("flags", [
    ("--audience-claim", "client_id"),
    ("--user-id-claim", "email"),
])
def test_the_claim_flags_are_refused_for_cognito(cognito, tmp_path, capsys, flags):
    code, _ = _run(cognito, tmp_path, *flags)
    assert code == 1
    assert "external IdP" in capsys.readouterr().err


def test_a_reserved_user_id_claim_is_refused(external, tmp_path, capsys):
    code, _ = _run(external, tmp_path, "--user-id-claim", "vams:tokens")
    assert code == 1
    assert "userIdClaim" in capsys.readouterr().err


def test_external_idp_setup_reads_the_published_audience_claims(external, tmp_path, capsys):
    original = external.amplify_config
    external.amplify_config = lambda: {**original(), "externalOAuthIdpAudienceClaims": "client_id,aud"}
    code, output = _run(external, tmp_path)
    assert code == 0
    assert RemoteAuthSettings.load(str(output)).audience_claims == ("client_id", "aud")
    assert "does not publish" not in capsys.readouterr().err


def test_the_audience_claim_flag_overrides_the_published_claims_with_a_note(external, tmp_path, capsys):
    original = external.amplify_config
    external.amplify_config = lambda: {**original(), "externalOAuthIdpAudienceClaims": "client_id"}
    code, output = _run(external, tmp_path, "--audience-claim", "aud")
    assert code == 0
    assert RemoteAuthSettings.load(str(output)).audience_claims == ("aud",)
    assert "overrides the deployment's published audience claims" in capsys.readouterr().err


def test_an_older_deployment_without_the_field_falls_back_to_the_default_with_a_note(external, tmp_path, capsys):
    original = external.amplify_config
    external.amplify_config = lambda: {k: v for k, v in original().items() if k != "externalOAuthIdpAudienceClaims"}
    code, output = _run(external, tmp_path)
    assert code == 0
    assert "audienceClaims" not in json.loads(output.read_text())
    assert "does not publish its audience claims" in capsys.readouterr().err


def test_an_unrecognized_published_audience_claim_value_is_refused(external, tmp_path, capsys):
    original = external.amplify_config
    external.amplify_config = lambda: {**original(), "externalOAuthIdpAudienceClaims": "azp"}
    code, output = _run(external, tmp_path)
    assert code == 1
    assert "externalOAuthIdpAudienceClaims" in capsys.readouterr().err
    assert not output.exists()


def test_the_user_id_claim_flag_that_differs_from_the_published_claim_gives_a_note(external, tmp_path, capsys):
    original = external.amplify_config
    external.amplify_config = lambda: {**original(), "externalOAuthIdpUserIdClaim": "sub"}
    code, output = _run(external, tmp_path, "--user-id-claim", "email")
    assert code == 0
    assert RemoteAuthSettings.load(str(output)).user_id_claim == "email"
    assert "differs from the deployment's published user id claim (sub)" in capsys.readouterr().err


def test_the_user_id_claim_flag_equal_to_the_published_claim_gives_no_note(external, tmp_path, capsys):
    original = external.amplify_config
    external.amplify_config = lambda: {**original(), "externalOAuthIdpUserIdClaim": "sub"}
    code, _ = _run(external, tmp_path, "--user-id-claim", "sub")
    assert code == 0
    assert "published user id claim" not in capsys.readouterr().err


def test_the_user_id_claim_flag_with_no_published_claim_gives_a_note(external, tmp_path, capsys):
    original = external.amplify_config
    external.amplify_config = lambda: {**original(), "externalOAuthIdpUserIdClaim": "undefined"}
    code, output = _run(external, tmp_path, "--user-id-claim", "sub")
    assert code == 0
    assert RemoteAuthSettings.load(str(output)).user_id_claim == "sub"
    err = capsys.readouterr().err
    assert "publishes no user id claim; using --user-id-claim sub" in err
    assert "cognito:username, username and sub" in err


def test_the_audience_claim_flag_with_no_published_claims_gives_a_note(external, tmp_path, capsys):
    original = external.amplify_config
    external.amplify_config = lambda: {**original(), "externalOAuthIdpAudienceClaims": "undefined"}
    code, _ = _run(external, tmp_path, "--audience-claim", "client_id")
    assert code == 0
    assert "publishes no audience claims; using --audience-claim client_id" in capsys.readouterr().err


def test_a_relative_published_discovery_path_is_joined_to_the_provider_url(external, tmp_path, capsys):
    original = external.amplify_config
    external.amplify_config = lambda: {**original(), "externalOAuthIdpDiscoveryEndpoint": "/.well-known/openid-configuration"}
    code, output = _run(external, tmp_path)
    assert code == 0, capsys.readouterr().err
    assert RemoteAuthSettings.load(str(output)).issuer == external.issuer
    # with --issuer too: the issuer only overrides the issuer recorded, discovery still succeeds
    code, _ = _run(external, tmp_path, "--force", "--issuer", external.issuer)
    assert code == 0


def test_an_absolute_published_discovery_url_is_used_as_given(external, tmp_path, capsys):
    original = external.amplify_config
    external.amplify_config = lambda: {
        **original(),
        "externalOAuthIdpDiscoveryEndpoint": f"{external.issuer}/.well-known/openid-configuration",
    }
    code, output = _run(external, tmp_path)
    assert code == 0, capsys.readouterr().err
    assert RemoteAuthSettings.load(str(output)).jwks_uri == external.jwks_uri


def test_the_issuer_flag_is_the_fallback_when_the_published_discovery_path_does_not_resolve(
    external, tmp_path, capsys
):
    original = external.amplify_config
    external.amplify_config = lambda: {**original(), "externalOAuthIdpDiscoveryEndpoint": "/no/such/document"}
    code, _ = _run(external, tmp_path)
    assert code == 1 and "pass --issuer" in capsys.readouterr().err
    code, output = _run(external, tmp_path, "--issuer", external.issuer)
    assert code == 0, capsys.readouterr().err
    assert RemoteAuthSettings.load(str(output)).jwks_uri == external.jwks_uri


# --- The deployment's settings are read over https, or http to loopback only -------------------------


def test_a_plain_http_vams_url_is_refused_before_any_request(tmp_path, capsys, monkeypatch):
    def no_request(*args, **kwargs):
        raise AssertionError("nothing may be read over plain http from another host")

    monkeypatch.setattr(setup_remote.requests, "get", no_request)
    code = setup_remote.main(["--vams-url", "http://vams.example.com", "--resource-url", RESOURCE,
                              "--client-id", REMOTE_CLIENT_ID, "--output", str(tmp_path / "a.json")])
    assert code == 1 and not (tmp_path / "a.json").exists()
    assert "https" in capsys.readouterr().err


@pytest.mark.parametrize("url", [
    "http://idp.example.com/.well-known/openid-configuration", "http://10.0.0.5/api/amplify-config",
])
def test_no_setting_is_read_over_plain_http_from_another_host(monkeypatch, url):
    monkeypatch.setattr(setup_remote.requests, "get", lambda *a, **k: (_ for _ in ()).throw(AssertionError(url)))
    with pytest.raises(setup_remote.SetupError, match="https"):
        setup_remote._get_json(url)


def test_a_published_plain_http_discovery_url_is_refused(external, tmp_path, capsys, monkeypatch):
    """The deployment's published absolute discovery URL is read only over https (or loopback http)."""
    published = "http://idp.example.com/.well-known/openid-configuration"
    original = external.amplify_config

    def amplify_config():
        return {**original(), "externalOAuthIdpDiscoveryEndpoint": published}

    monkeypatch.setattr(external, "amplify_config", amplify_config)
    code, output = _run(external, tmp_path, "--audience", "api://vams")
    assert code == 1 and not output.exists()
    assert published in capsys.readouterr().err


@pytest.mark.parametrize("host", [
    "localhost", "LOCALHOST", "127.0.0.1", "127.8.9.10", "::1", "[::1]", " localhost ",
    "", "0.0.0.0", "10.0.0.1", "192.168.1.1", "localhost.example.com", "example.com", "::ffff:127.0.0.1",
])
def test_the_server_and_the_cli_agree_on_which_hosts_are_loopback(host):
    """`setup-remote` checks URLs with the CLI's rule and the server checks its own bind and resource
    URL with its own copy: the two must answer alike."""
    from vamscli.commands.setup import is_loopback_host as cli_rule
    from vams_mcp.config import is_loopback_host as server_rule

    assert cli_rule(host) == server_rule(host)


# --- Redirects: followed by hand, a bounded number, each hop checked -----------------------------------

EXEC_API = "https://abcdef1234.execute-api.us-east-1.amazonaws.com"
EXEC_AMPLIFY = f"{EXEC_API}/api/api/amplify-config"
ALB_WEB = "https://vams.example.com"
CLOUDFRONT_WEB = "https://d111111abcdef8.cloudfront.net"
API_CUSTOM_DOMAIN = "https://api.vams.example.com"
POOL_ENDPOINT = "https://cognito-idp.us-east-1.amazonaws.com"
COGNITO_DISCOVERY = f"{POOL_ENDPOINT}/{POOL_ID}/.well-known/openid-configuration"
AMPLIFY = {
    "api": f"{EXEC_API}/api/", "region": "us-east-1", "cognitoUserPoolId": POOL_ID,
    "cognitoAppClientId": WEB_CLIENT_ID, "cognitoUserPoolEndpoint": POOL_ENDPOINT, "externalOAuthIdpURL": "undefined",
}


class _Answer:
    """A requests.Response stand-in: a status, an optional Location and an optional JSON body."""

    def __init__(self, status, location=None, body=None):
        from requests.structures import CaseInsensitiveDict

        self.status_code = status
        self.headers = CaseInsensitiveDict({"location": location} if location else {})
        self._body = body

    def json(self):
        if self._body is None:
            raise ValueError("no JSON")
        return self._body


def _ok(body):
    return _Answer(200, body=body)


def _redirect(location, status=302):
    return _Answer(status, location=location)


def _serve(monkeypatch, routes):
    """Answer setup_remote's requests.get from ``routes``; a URL not listed fails the test, so a hop
    that must be refused is shown never to be requested. Returns the (url, kwargs) of every call."""
    calls = []

    def get(url, **kwargs):
        calls.append((url, kwargs))
        if url not in routes:
            raise AssertionError(f"unexpected request to {url}")
        return routes[url]

    monkeypatch.setattr(setup_remote.requests, "get", get)
    return calls


def _deployment_routes():
    discovery = {
        "issuer": f"{POOL_ENDPOINT}/{POOL_ID}", "jwks_uri": f"{POOL_ENDPOINT}/{POOL_ID}/.well-known/jwks.json",
        "authorization_endpoint": "https://vams-mcp.auth.us-east-1.amazoncognito.com/oauth2/authorize",
        "token_endpoint": "https://vams-mcp.auth.us-east-1.amazoncognito.com/oauth2/token",
    }
    return {
        # An Application Load Balancer web URL redirects /api* to the API Gateway stage.
        f"{ALB_WEB}/api/amplify-config": _redirect(EXEC_AMPLIFY),
        EXEC_AMPLIFY: _ok(AMPLIFY),
        f"{CLOUDFRONT_WEB}/api/amplify-config": _ok(AMPLIFY),
        f"{API_CUSTOM_DOMAIN}/api/amplify-config": _ok(AMPLIFY),
        COGNITO_DISCOVERY: _ok(discovery),
    }


@pytest.mark.parametrize("vams_url, reads", [
    (ALB_WEB, [f"{ALB_WEB}/api/amplify-config", EXEC_AMPLIFY]),
    (f"{ALB_WEB}/", [f"{ALB_WEB}/api/amplify-config", EXEC_AMPLIFY]),
    (CLOUDFRONT_WEB, [f"{CLOUDFRONT_WEB}/api/amplify-config"]),
    (EXEC_API, [EXEC_AMPLIFY]),
    (f"{EXEC_API}/api", [EXEC_AMPLIFY]),
    (f"{EXEC_API}/api/", [EXEC_AMPLIFY]),
    (API_CUSTOM_DOMAIN, [f"{API_CUSTOM_DOMAIN}/api/amplify-config"]),
], ids=["alb-web", "alb-web-trailing-slash", "cloudfront-web", "api-host", "api-stage", "api-stage-slash",
        "api-custom-domain"])
def test_setup_works_with_each_kind_of_deployment_url(monkeypatch, tmp_path, capsys, vams_url, reads):
    calls = _serve(monkeypatch, _deployment_routes())
    output = tmp_path / "auth.json"
    code = setup_remote.main(["--vams-url", vams_url, "--resource-url", RESOURCE, "--client-id", REMOTE_CLIENT_ID,
                              "--output", str(output), "--json"])
    assert code == 0, capsys.readouterr().err
    assert RemoteAuthSettings.load(str(output)).api_url == f"{EXEC_API}/api"
    assert [url for url, _ in calls] == [*reads, COGNITO_DISCOVERY]
    # No credentials or extra headers on any hop, and requests never follows a redirect by itself.
    assert all(kwargs == {"timeout": setup_remote.HTTP_TIMEOUT, "allow_redirects": False} for _, kwargs in calls)


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_each_redirect_status_is_followed_to_an_https_host(monkeypatch, status):
    calls = _serve(monkeypatch, {f"{ALB_WEB}/api/amplify-config": _redirect(EXEC_AMPLIFY, status),
                                 EXEC_AMPLIFY: _ok(AMPLIFY)})
    assert setup_remote._get_json(f"{ALB_WEB}/api/amplify-config") == AMPLIFY
    assert [url for url, _ in calls] == [f"{ALB_WEB}/api/amplify-config", EXEC_AMPLIFY]


@pytest.mark.parametrize("location, target", [
    ("/v2/amplify-config", f"{ALB_WEB}/v2/amplify-config"),
    ("amplify-config/", f"{ALB_WEB}/api/amplify-config/"),
    ("//abcdef1234.execute-api.us-east-1.amazonaws.com/api/api/amplify-config", EXEC_AMPLIFY),
], ids=["absolute-path", "relative-path", "scheme-relative"])
def test_a_relative_location_is_resolved_against_the_hop_that_sent_it(monkeypatch, location, target):
    _serve(monkeypatch, {f"{ALB_WEB}/api/amplify-config": _redirect(location), target: _ok(AMPLIFY)})
    assert setup_remote._get_json(f"{ALB_WEB}/api/amplify-config") == AMPLIFY


@pytest.mark.parametrize("start, location", [
    (f"{ALB_WEB}/api/amplify-config", "http://vams.example.com/api/amplify-config"),
    (f"{ALB_WEB}/api/amplify-config", "http://127.0.0.1:8080/api/amplify-config"),
    ("http://127.0.0.1:8080/api/amplify-config", "http://10.0.0.5/api/amplify-config"),
    ("http://127.0.0.1:8080/api/amplify-config", "http://localhost:8080/api/amplify-config"),
], ids=["https-to-http", "https-to-loopback-http", "loopback-to-remote-http", "loopback-to-other-loopback-host"])
def test_a_redirect_to_plain_http_is_refused_unless_it_stays_on_the_loopback_host(monkeypatch, start, location):
    _serve(monkeypatch, {start: _redirect(location)})
    with pytest.raises(setup_remote.SetupError, match="plain http") as refused:
        setup_remote._get_json(start)
    assert start in str(refused.value) and location in str(refused.value)


def test_a_loopback_redirect_on_the_same_host_is_followed(monkeypatch):
    """Plain http stays allowed on the loopback host the operator named, as `vamscli setup` allows it."""
    start, target = "http://127.0.0.1:8080/api/amplify-config", "http://127.0.0.1:9090/api/amplify-config"
    _serve(monkeypatch, {start: _redirect(target), target: _ok(AMPLIFY)})
    assert setup_remote._get_json(start) == AMPLIFY


def test_a_redirect_to_another_scheme_is_refused(monkeypatch):
    _serve(monkeypatch, {f"{ALB_WEB}/api/amplify-config": _redirect("ftp://vams.example.com/amplify-config")})
    with pytest.raises(setup_remote.SetupError, match="cannot be read"):
        setup_remote._get_json(f"{ALB_WEB}/api/amplify-config")


@pytest.mark.parametrize("routes", [
    {f"{ALB_WEB}/a": _redirect(f"{ALB_WEB}/a")},
    {f"{ALB_WEB}/a": _redirect(f"{ALB_WEB}/b"), f"{ALB_WEB}/b": _redirect(f"{ALB_WEB}/a")},
], ids=["to-itself", "back-and-forth"])
def test_a_redirect_loop_is_refused(monkeypatch, routes):
    calls = _serve(monkeypatch, routes)
    with pytest.raises(setup_remote.SetupError, match="redirect loop"):
        setup_remote._get_json(f"{ALB_WEB}/a")
    assert len(calls) == len(routes)


def _chain(hops):
    """``hops`` redirects from /0 to /<hops>, which answers the settings."""
    routes = {f"{ALB_WEB}/{n}": _redirect(f"{ALB_WEB}/{n + 1}") for n in range(hops)}
    routes[f"{ALB_WEB}/{hops}"] = _ok(AMPLIFY)
    return routes


def test_up_to_the_redirect_limit_is_followed(monkeypatch):
    _serve(monkeypatch, _chain(setup_remote.MAX_REDIRECTS))
    assert setup_remote._get_json(f"{ALB_WEB}/0") == AMPLIFY


def test_more_redirects_than_the_limit_are_refused(monkeypatch):
    routes = _chain(setup_remote.MAX_REDIRECTS + 1)
    calls = _serve(monkeypatch, routes)
    with pytest.raises(setup_remote.SetupError, match=f"more than {setup_remote.MAX_REDIRECTS} redirects"):
        setup_remote._get_json(f"{ALB_WEB}/0")
    # The hop past the limit is named and never read.
    assert len(calls) == setup_remote.MAX_REDIRECTS + 1
    assert calls[-1][0] == f"{ALB_WEB}/{setup_remote.MAX_REDIRECTS}"


def test_a_redirect_without_a_location_is_refused(monkeypatch):
    _serve(monkeypatch, {f"{ALB_WEB}/api/amplify-config": _Answer(302)})
    with pytest.raises(setup_remote.SetupError, match="no Location"):
        setup_remote._get_json(f"{ALB_WEB}/api/amplify-config")


def test_a_failure_after_a_redirect_names_the_hop_and_the_url_it_came_from(monkeypatch):
    """A web URL that already ends in /api is read as given; behind an ALB its redirect reaches an API path
    with no such route, and the error names that hop."""
    start, target = f"{ALB_WEB}/api/api/amplify-config", f"{EXEC_API}/api/api/api/amplify-config"
    _serve(monkeypatch, {start: _redirect(target), target: _Answer(403)})
    with pytest.raises(setup_remote.SetupError) as failed:
        setup_remote._amplify_config(setup_remote._normalize_vams_url(f"{ALB_WEB}/api"))
    assert str(failed.value) == f"{target} (redirected from {start}) answered HTTP 403"


def test_the_discovery_document_is_read_through_an_https_redirect(monkeypatch, tmp_path):
    """OpenID Connect discovery follows the same rule: an IdP may move its document to another https URL."""
    provider = "https://idp.example.com/oauth2/default"
    moved = "https://login.idp.example.com/oauth2/default/.well-known/openid-configuration"
    document = {"issuer": provider, "jwks_uri": f"{provider}/v1/keys",
                "authorization_endpoint": f"{provider}/v1/authorize", "token_endpoint": f"{provider}/v1/token"}
    amplify = {"api": f"{EXEC_API}/api/", "region": "us-east-1", "cognitoUserPoolId": "undefined",
               "externalOAuthIdpURL": provider, "externalOAuthIdpScope": "openid profile",
               "externalOAuthIdpAudienceClaims": "aud"}
    _serve(monkeypatch, {f"{ALB_WEB}/api/amplify-config": _redirect(EXEC_AMPLIFY), EXEC_AMPLIFY: _ok(amplify),
                         f"{provider}/.well-known/openid-configuration": _redirect(moved), moved: _ok(document)})
    output = tmp_path / "auth.json"
    code = setup_remote.main(["--vams-url", ALB_WEB, "--resource-url", RESOURCE, "--client-id", REMOTE_CLIENT_ID,
                              "--output", str(output)])
    assert code == 0
    settings = RemoteAuthSettings.load(str(output))
    assert (settings.issuer, settings.jwks_uri) == (provider, f"{provider}/v1/keys")


# --- Discovery documents: a key set and the issuer they are read for ------------------------------------

IDP = "https://idp.example.com/oauth2/default"
IDP_DISCOVERY = f"{IDP}/.well-known/openid-configuration"
EXTERNAL_AMPLIFY = {"api": f"{EXEC_API}/api/", "region": "us-east-1", "cognitoUserPoolId": "undefined",
                    "externalOAuthIdpURL": IDP, "externalOAuthIdpScope": "openid profile",
                    "externalOAuthIdpAudienceClaims": "aud"}


def _discovery_document(issuer, jwks_uri=None):
    return {"issuer": issuer, "jwks_uri": jwks_uri or f"{issuer.rstrip('/')}/v1/keys",
            "authorization_endpoint": f"{issuer.rstrip('/')}/v1/authorize",
            "token_endpoint": f"{issuer.rstrip('/')}/v1/token"}


def _run_external(monkeypatch, tmp_path, routes, *extra, amplify=None):
    _serve(monkeypatch, {f"{CLOUDFRONT_WEB}/api/amplify-config": _ok(amplify or EXTERNAL_AMPLIFY), **routes})
    output = tmp_path / "auth.json"
    code = setup_remote.main(["--vams-url", CLOUDFRONT_WEB, "--resource-url", RESOURCE, "--client-id",
                              REMOTE_CLIENT_ID, "--output", str(output), *extra])
    return code, output


def test_a_redirect_to_json_without_a_key_set_falls_back_to_the_issuer_flag(monkeypatch, tmp_path, capsys):
    """A provider discovery path redirected to a JSON object that is no discovery document is a failed read,
    so the --issuer fallback is still tried."""
    issuer = "https://issuer.example.com/oauth2/default"
    routes = {IDP_DISCOVERY: _redirect("https://idp.example.com/error"),
              "https://idp.example.com/error": _ok({"error": "not_found"}),
              f"{issuer}/.well-known/openid-configuration": _ok(_discovery_document(issuer))}
    code, output = _run_external(monkeypatch, tmp_path, routes)
    assert code == 1 and not output.exists()
    err = capsys.readouterr().err
    assert f"{IDP_DISCOVERY} names no jwks_uri" in err and "pass --issuer" in err
    code, output = _run_external(monkeypatch, tmp_path, routes, "--issuer", issuer)
    assert code == 0, capsys.readouterr().err
    assert RemoteAuthSettings.load(str(output)).jwks_uri == f"{issuer}/v1/keys"


@pytest.mark.parametrize("provider, document_issuer", [
    (IDP, IDP),
    ("https://tenant.example.com/", "https://tenant.example.com/"),
    ("https://tenant.example.com", "https://tenant.example.com/"),
], ids=["same", "trailing-slash-on-both", "trailing-slash-on-the-document"])
def test_a_discovery_document_naming_the_issuer_it_was_read_for_is_accepted(monkeypatch, tmp_path, provider,
                                                                              document_issuer):
    """The issuer is the URL the standard path is appended to; its trailing slash is not significant."""
    discovery = f"{provider.rstrip('/')}/.well-known/openid-configuration"
    code, output = _run_external(monkeypatch, tmp_path, {discovery: _ok(_discovery_document(document_issuer))},
                                 amplify={**EXTERNAL_AMPLIFY, "externalOAuthIdpURL": provider})
    assert code == 0
    assert RemoteAuthSettings.load(str(output)).issuer == document_issuer


def test_a_published_discovery_path_sets_the_issuer_it_is_read_for(monkeypatch, tmp_path):
    """A published path under the provider URL reads the document of the issuer that path names."""
    realm = "https://idp.example.com/realms/vams"
    amplify = {**EXTERNAL_AMPLIFY, "externalOAuthIdpURL": "https://idp.example.com",
               "externalOAuthIdpDiscoveryEndpoint": "/realms/vams/.well-known/openid-configuration"}
    code, output = _run_external(monkeypatch, tmp_path,
                                 {f"{realm}/.well-known/openid-configuration": _ok(_discovery_document(realm))},
                                 amplify=amplify)
    assert code == 0
    assert RemoteAuthSettings.load(str(output)).issuer == realm


@pytest.mark.parametrize("routes", [
    {IDP_DISCOVERY: _ok(_discovery_document("https://other.example.com/oauth2/default"))},
    {IDP_DISCOVERY: _redirect("https://other.example.com/.well-known/openid-configuration"),
     "https://other.example.com/.well-known/openid-configuration": _ok(_discovery_document("https://other.example.com"))},
], ids=["served-at-the-provider-url", "after-a-redirect-to-another-host"])
def test_a_discovery_document_naming_another_issuer_is_refused(monkeypatch, tmp_path, capsys, routes):
    code, output = _run_external(monkeypatch, tmp_path, routes)
    assert code == 1 and not output.exists()
    err = capsys.readouterr().err
    assert "discovery document is refused" in err
    assert f"{IDP_DISCOVERY} names the issuer 'https://other.example.com" in err and f"not '{IDP}'" in err
    assert err.rstrip().endswith(setup_remote._ISSUER_NEXT_STEP)


def test_the_issuer_flag_still_reads_its_own_document_after_a_mismatch(monkeypatch, tmp_path, capsys):
    """The mismatched document is not used; the issuer the operator names is read and checked in its place."""
    issuer = "https://issuer.example.com/oauth2/default"
    routes = {IDP_DISCOVERY: _ok(_discovery_document("https://other.example.com")),
              f"{issuer}/.well-known/openid-configuration": _ok(_discovery_document(issuer))}
    code, output = _run_external(monkeypatch, tmp_path, routes, "--issuer", issuer)
    assert code == 0, capsys.readouterr().err
    assert RemoteAuthSettings.load(str(output)).jwks_uri == f"{issuer}/v1/keys"


def test_a_cognito_discovery_document_naming_another_issuer_is_refused(monkeypatch, tmp_path, capsys):
    routes = {**_deployment_routes(),
              COGNITO_DISCOVERY: _ok(_discovery_document("https://cognito-idp.us-east-1.amazonaws.com/other"))}
    _serve(monkeypatch, routes)
    output = tmp_path / "auth.json"
    code = setup_remote.main(["--vams-url", CLOUDFRONT_WEB, "--resource-url", RESOURCE, "--client-id",
                              REMOTE_CLIENT_ID, "--output", str(output)])
    assert code == 1 and not output.exists()
    err = capsys.readouterr().err
    assert f"not '{POOL_ENDPOINT}/{POOL_ID}'" in err
    # --issuer applies to an external IdP only, so a Cognito refusal does not suggest it.
    assert "--issuer" not in err


# --- An IdP whose issuer URL serves no discovery document (the Azure AD B2C shape) ----------------------

B2C_ISSUER = "https://tenant.b2clogin.example.com/0000aaaa-11bb-22cc-33dd-444444eeeeee/v2.0"


def _b2c_routes(document_issuer, *, redirected=False):
    """The provider's document names ``document_issuer``; the --issuer URL serves no document (400)."""
    routes = {f"{B2C_ISSUER}/.well-known/openid-configuration": _Answer(400)}
    document = _ok(_discovery_document(document_issuer, jwks_uri=f"{IDP}/discovery/v2.0/keys"))
    if redirected:
        moved = "https://cdn.example.net/oauth2/default/.well-known/openid-configuration"
        routes.update({IDP_DISCOVERY: _redirect(moved), moved: document})
    else:
        routes[IDP_DISCOVERY] = document
    return routes


@pytest.mark.parametrize("document_issuer, flag", [
    (B2C_ISSUER, B2C_ISSUER),
    (f"{B2C_ISSUER}/", B2C_ISSUER),
    (B2C_ISSUER, f"{B2C_ISSUER}/"),
], ids=["same", "trailing-slash-on-the-document", "trailing-slash-on-the-flag"])
def test_a_provider_document_naming_the_issuer_flag_is_accepted(monkeypatch, tmp_path, capsys, document_issuer,
                                                                 flag):
    code, output = _run_external(monkeypatch, tmp_path, _b2c_routes(document_issuer), "--issuer", flag)
    assert code == 0, capsys.readouterr().err
    settings = RemoteAuthSettings.load(str(output))
    assert (settings.issuer, settings.jwks_uri) == (flag, f"{IDP}/discovery/v2.0/keys")


def test_a_provider_document_naming_the_issuer_flag_is_accepted_through_a_redirect(monkeypatch, tmp_path,
                                                                                     capsys):
    """A redirect to another host can deliver a document naming the operator's issuer, never choose one."""
    code, output = _run_external(monkeypatch, tmp_path, _b2c_routes(B2C_ISSUER, redirected=True),
                                 "--issuer", B2C_ISSUER)
    assert code == 0, capsys.readouterr().err
    assert RemoteAuthSettings.load(str(output)).jwks_uri == f"{IDP}/discovery/v2.0/keys"


@pytest.mark.parametrize("document_issuer, redirected", [
    (B2C_ISSUER.replace("tenant.b2clogin", "TENANT.b2clogin"), False),
    (B2C_ISSUER.replace(".example.com/", ".example.com:443/"), False),
    (f"{B2C_ISSUER}.example.net", False),
    (B2C_ISSUER[: -len("/v2.0")], False),
    (B2C_ISSUER.replace("0000aaaa", "0000aaab"), False),
    ("https://cdn.example.net/oauth2/default", True),
], ids=["host-case", "explicit-port", "look-alike-suffix", "shorter-path", "look-alike-tenant",
        "redirect-names-its-own-host"])
def test_a_provider_document_naming_neither_issuer_is_refused(monkeypatch, tmp_path, capsys, document_issuer,
                                                              redirected):
    code, output = _run_external(monkeypatch, tmp_path, _b2c_routes(document_issuer, redirected=redirected),
                                 "--issuer", B2C_ISSUER)
    assert code == 1 and not output.exists()
    err = capsys.readouterr().err
    assert f"names the issuer '{document_issuer}', not '{IDP}' or '{B2C_ISSUER}'" in err
    assert err.rstrip().endswith(setup_remote._ISSUER_NEXT_STEP)
