"""A feature turned on after sign-in (#3061): `auth refresh` reads the switches again, and the refusal of a
gated command says when they were read. Runs on a real profile folder; only the network calls are replaced."""

import json
from unittest.mock import Mock, patch

import pytest

from vamscli.main import cli
from vamscli.utils.exceptions import APIError
from vamscli.utils.profile import ProfileManager

OFF = "AUTHPROVIDER_COGNITO"
ON = "AUTHPROVIDER_COGNITO,LOCATIONSERVICES,VECTORSEARCH"


@pytest.fixture
def profile():
    """A signed-in profile whose switches were read with LOCATIONSERVICES and VECTORSEARCH off, in the temporary
    configuration folder conftest gives every test."""
    manager = ProfileManager("default")
    manager.save_config({"api_gateway_url": "https://api.example.com", "cli_version": "1.0.0"})
    manager.save_auth_profile({"access_token": "old", "refresh_token": "r", "user_id": "u"})
    manager.save_feature_switches({"featuresEnabled": OFF})
    return manager


def _run(cli_runner, profile, args, secure_config=None):
    """Run a command with `secure_config` as the /secure-config answer (an exception is raised)."""
    client = Mock()
    client.get_secure_config = Mock(
        **({"side_effect": secure_config} if isinstance(secure_config, Exception) else {"return_value": secure_config}))
    client.check_version.return_value = {"match": True, "cli_version": "1", "api_version": "1"}
    authenticator = Mock()
    authenticator.refresh_token.return_value = {"access_token": "new", "expires_in": 3600}
    targets = ("vamscli.commands.auth", "vamscli.commands.features", "vamscli.commands.search",
               "vamscli.utils.decorators")
    patches = [patch(f"{t}.get_profile_manager_from_context", return_value=profile) for t in targets]
    patches += [patch("vamscli.main.ProfileManager", return_value=profile),
                patch("vamscli.commands.auth.APIClient", return_value=client),
                patch("vamscli.utils.decorators.APIClient", return_value=client),
                patch("vamscli.commands.auth.get_authenticator", return_value=authenticator)]
    for p in patches:
        p.start()
    try:
        return cli_runner.invoke(cli, args)
    finally:
        for p in patches:
            p.stop()


def test_refresh_makes_a_feature_turned_on_after_sign_in_available(cli_runner, profile):
    assert _run(cli_runner, profile, ["features", "example-location"]).exit_code != 0
    result = _run(cli_runner, profile, ["auth", "refresh"], {"featuresEnabled": ON})
    assert result.exit_code == 0, result.output
    assert profile.load_auth_profile()["access_token"] == "new"
    assert _run(cli_runner, profile, ["features", "example-location"]).exit_code == 0


def test_refresh_keeps_the_saved_switches_when_they_cannot_be_read(cli_runner, profile):
    before = profile.get_feature_switches_info()
    result = _run(cli_runner, profile, ["auth", "refresh"], APIError("HTTP 500"))
    assert result.exit_code == 0, result.output
    assert "Could not fetch feature switches, keeping the saved ones: HTTP 500" in result.output
    assert profile.get_feature_switches_info() == before
    assert profile.load_auth_profile()["access_token"] == "new"


def test_refresh_json_output_stays_one_document(cli_runner, profile):
    result = _run(cli_runner, profile, ["auth", "refresh", "--json-output"], {"featuresEnabled": ON})
    assert json.loads(result.stdout)["success"] is True


@pytest.mark.parametrize("args,message", [
    (["features", "example-location"], "Location services are not enabled for this environment."),
    (["search", "nlp", "-q", "x"], "Natural-language search is not enabled for this environment"),
])
def test_a_refusal_says_when_the_switches_were_read_and_how_to_read_them_again(cli_runner, profile, args, message):
    output = _run(cli_runner, profile, args).output
    assert message in output
    assert profile.get_feature_switches_info()["fetched_at"] in output
    assert "vamscli auth refresh" in output and "vamscli auth login" in output
