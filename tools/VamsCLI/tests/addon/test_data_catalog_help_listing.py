# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""`vamscli --help` names the data-catalog group only for a profile of a deployment that enables the add-on."""

import re
from unittest.mock import MagicMock

import pytest

from vamscli.addon_constants import FEATURE_ASSET_DATA_CATALOG_ADDON
from vamscli.main import cli
from vamscli.utils import addon_group
from vamscli.utils.addon_group import AddonGroup

COMMAND_ROW = re.compile(r"^  ([a-z][a-z0-9-]*)\s", re.MULTILINE)


def _listed(help_output):
    return set(COMMAND_ROW.findall(help_output.split("Commands:", 1)[1]))


@pytest.fixture
def profiles(monkeypatch):
    def _apply(switches_by_profile, active="default", argv=("vamscli", "--help")):
        def _manager(name):
            manager = MagicMock()
            manager.has_feature_switch.side_effect = (
                lambda switch: switch in switches_by_profile.get(name, ()))
            return manager
        monkeypatch.setattr(addon_group, "ProfileManager", _manager)
        monkeypatch.setattr(addon_group, "read_active_profile_name", lambda: active)
        monkeypatch.setattr(addon_group.sys, "argv", list(argv))
    return _apply


def test_the_group_is_an_addon_group_on_the_add_on_switch():
    group = cli.commands["data-catalog"]
    assert isinstance(group, AddonGroup)
    assert group.feature_switch == FEATURE_ASSET_DATA_CATALOG_ADDON


def test_help_with_the_add_on_off_does_not_list_data_catalog(cli_runner, profiles):
    profiles({"default": ["AUTHPROVIDER_COGNITO", "LOCATIONSERVICES"]})
    result = cli_runner.invoke(cli, ["--help"])
    assert result.exit_code == 0
    listed = _listed(result.output)
    assert "database" in listed
    assert "data-catalog" not in listed


def test_help_with_the_add_on_on_lists_data_catalog(cli_runner, profiles):
    profiles({"default": ["AUTHPROVIDER_COGNITO", FEATURE_ASSET_DATA_CATALOG_ADDON]})
    result = cli_runner.invoke(cli, ["--help"])
    assert result.exit_code == 0
    assert "data-catalog" in _listed(result.output)
