"""The feature list is re-read once per process before a fresh session, so a switch turned off after sign-in costs
no denied POST /uploads/sessions (#2928)."""

from unittest.mock import MagicMock

import pytest

from vamscli.utils import upload_session_manager as manager
from vamscli.utils.exceptions import UploadSessionsRefusedError


def _uploader(tmp_path, secure_config=None, error=None):
    api = MagicMock()
    if error is not None:
        api.get_secure_config.side_effect = error
    else:
        api.get_secure_config.return_value = secure_config
    profile = MagicMock()
    profile.profile_dir = tmp_path
    profile.profile_name = "default"
    uploader = manager.SessionUploader(api, profile)
    return uploader, api, profile


@pytest.fixture(autouse=True)
def _fresh_process_state():
    manager._SWITCH_REFRESHED.clear()
    yield
    manager._SWITCH_REFRESHED.clear()


class TestRefreshSessionSwitch:
    def test_a_list_without_the_switch_refuses_before_any_session_call(self, tmp_path):
        uploader, api, profile = _uploader(tmp_path, {"featuresEnabled": "ZIPDOWNLOADS,WEBAUTH"})
        with pytest.raises(UploadSessionsRefusedError):
            uploader._refresh_session_switch()
        profile.save_feature_switches.assert_called_once()

    def test_a_list_with_the_switch_goes_on(self, tmp_path):
        uploader, api, profile = _uploader(tmp_path, {"featuresEnabled": "ZIPDOWNLOADS,UPLOADSESSIONS"})
        uploader._refresh_session_switch()
        profile.save_feature_switches.assert_called_once()

    def test_the_read_happens_once_per_process_and_profile(self, tmp_path):
        uploader, api, _profile = _uploader(tmp_path, {"featuresEnabled": "UPLOADSESSIONS"})
        uploader._refresh_session_switch()
        uploader._refresh_session_switch()
        assert api.get_secure_config.call_count == 1

    def test_an_unreadable_config_goes_on_and_tries_the_session(self, tmp_path):
        uploader, _api, profile = _uploader(tmp_path, error=RuntimeError("boom"))
        uploader._refresh_session_switch()
        profile.save_feature_switches.assert_not_called()

    def test_a_list_with_no_switches_at_all_goes_on(self, tmp_path):
        uploader, _api, _profile = _uploader(tmp_path, {"featuresEnabled": ""})
        uploader._refresh_session_switch()
