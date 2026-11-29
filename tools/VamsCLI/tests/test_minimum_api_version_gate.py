"""The CLI refuses an API older than MINIMUM_API_VERSION with a clear message (issue #2106).

2.7 moved the comment and subscription routes with no alias, so a 2.6.x API cannot serve this CLI.
"""

from unittest.mock import MagicMock

import pytest

from vamscli.constants import MINIMUM_API_VERSION
from vamscli.utils.api_client import APIClient
from vamscli.utils.exceptions import APIUnavailableError

BASE = "https://api.example.com"


def _client(monkeypatch, version):
    client = APIClient(BASE, profile_manager=MagicMock())
    response = MagicMock(status_code=200)
    response.json.return_value = {"version": version}
    monkeypatch.setattr(client.session, "get", lambda *a, **k: response)
    return client


def test_minimum_is_2_7():
    assert MINIMUM_API_VERSION == "2.7"


@pytest.mark.parametrize("version", ["2.6.7", "2.6.8", "2.2", "2.5.0"])
def test_a_2_6_api_is_refused_with_a_clear_message(monkeypatch, version):
    with pytest.raises(APIUnavailableError) as excinfo:
        _client(monkeypatch, version).check_api_availability()
    message = str(excinfo.value)
    assert f"VAMS API version {version} detected" in message
    assert "requires VAMS version 2.7 or higher" in message
    assert "comment and subscription routes" in message
    assert "matches the deployed VAMS version" in message


@pytest.mark.parametrize("version", ["2.7.0", "2.7", "2.8.1", "3.0.0"])
def test_a_2_7_or_newer_api_is_accepted(monkeypatch, version):
    result = _client(monkeypatch, version).check_api_availability()
    assert result == {"available": True, "version": version, "compatible": True}
