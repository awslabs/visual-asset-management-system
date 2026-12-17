"""`APIClient.list_user_roles` asks again on the 503 the user-role listing answers while it is prepared."""

from unittest.mock import Mock, patch

import pytest
import requests

from vamscli.utils.api_client import APIClient, USER_ROLES_UNAVAILABLE_RETRIES
from vamscli.utils.exceptions import APIError, UserRolesListingNotReadyError


def _http_error(status, retry_after=None):
    response = Mock()
    response.status_code = status
    response.headers = {'Retry-After': retry_after} if retry_after is not None else {}
    return requests.exceptions.HTTPError(response=response)


def _ok(payload):
    response = Mock()
    response.json.return_value = payload
    return response


@pytest.fixture
def client():
    return APIClient('https://api.example.test', Mock())


def test_a_503_is_asked_again_after_retry_after(client):
    page = {'message': {'Items': [{'userId': 'a'}]}}
    with patch.object(client, 'get', side_effect=[_http_error(503, '7'), _ok(page)]) as get, \
            patch('vamscli.utils.api_client.time.sleep') as sleep:
        assert client.list_user_roles({}) == {'Items': [{'userId': 'a'}]}

    assert get.call_count == 2
    waited = sleep.call_args[0][0]
    assert 5 <= waited <= 9, "the wait did not follow Retry-After (7s, with jitter)"


def test_the_retries_are_bounded_and_end_in_a_clear_error(client):
    with patch.object(client, 'get', side_effect=_http_error(503, '1')) as get, \
            patch('vamscli.utils.api_client.time.sleep'):
        with pytest.raises(UserRolesListingNotReadyError, match='still being prepared'):
            client.list_user_roles({})

    assert get.call_count == USER_ROLES_UNAVAILABLE_RETRIES + 1


def test_another_status_is_not_retried(client):
    with patch.object(client, 'get', side_effect=_http_error(500)) as get, \
            patch('vamscli.utils.api_client.time.sleep') as sleep:
        with pytest.raises(APIError):
            client.list_user_roles({})

    assert get.call_count == 1
    sleep.assert_not_called()
