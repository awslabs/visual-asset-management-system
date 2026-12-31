"""Ensure the test suite redirects real ProfileManager paths."""

from vamscli.constants import get_config_dir
from vamscli.utils.profile import ProfileManager


def test_profile_paths_use_temporary_configuration(tmp_path):
    manager = ProfileManager("test")
    # Fail before making any writes if the fixture is missing.
    assert manager.base_config_dir == tmp_path / "vamscli-config"
    assert manager.base_config_dir != get_config_dir()
    assert manager.profile_dir == manager.base_config_dir / "profiles" / "test"
    assert manager.auth_profile_file.parent == manager.profile_dir
    assert manager.active_profile_file.parent == manager.base_config_dir
    manager.save_auth_profile({"user_id": "test@example.com", "access_token": "test_token"})
    assert manager.auth_profile_file.is_file()
