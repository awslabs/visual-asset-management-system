# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""`vamscli data-catalog job` commands (a ROS 2 job's outputs and its promotion): both feature guards, promote's
batching, exit codes, the typed errors and the API client paths; and the constants they share with the backend.
Start, list, read and cancel are `vamscli job` (tests/commands/test_job.py)."""

import ast
import json
import re
from pathlib import Path
from unittest.mock import Mock

import pytest
import requests

from vamscli.addon_constants import (
    ADDON_BUSINESS_REFUSAL_429_MESSAGES,
    API_ADDON_DATA_CATALOG_JOB_OUTPUTS,
    API_ADDON_DATA_CATALOG_JOB_PROMOTE,
    DATA_CATALOG_ROS2_ACTIVE_JOB_LIMIT_API_MESSAGE,
    DATA_CATALOG_ROS2_ACTIVE_STATES,
    DATA_CATALOG_ROS2_JOB_KIND_IDS,
    DATA_CATALOG_ROS2_JOB_KINDS,
    DATA_CATALOG_ROS2_JOBS_DISABLED_MESSAGE,
    DATA_CATALOG_ROS2_TERMINAL_STATES,
)
from vamscli.main import cli
from vamscli.utils.addon.data_catalog_api_client import DataCatalogAPIClientMixin
from vamscli.utils.addon.data_catalog_exceptions import (
    DATA_CATALOG_ERROR_CLASSES,
    DataCatalogRos2ActiveJobLimitError,
)

GROUP = "data-catalog"
MOCK_TARGET = "addon.data_catalog"
REPO = Path(__file__).resolve().parents[4]
MODELS = REPO / "backend/backend/models/addon/assetDataCatalogRos2.py"
ROUTES = REPO / "backend/backend/common/addonApiRoutes.py"
KINDS = REPO / "backend/backend/handlers/addon/assetDataCatalog/dataCatalogJobKinds.py"
IDS = ["-d", "db1", "-a", "a1"]
JOB_ID = "01KDA1B2C3D4E5F6G7H8J9K0MN"
JOB = {"jobId": JOB_ID, "kind": "camera", "state": "submitted", "relativeFileKey": "/b/r.mcap", "versionId": "v1",
       "createdBy": "u1", "createdAt": "t0", "updatedAt": "t0"}

LEAVES = [
    [GROUP, "job", "outputs", *IDS, JOB_ID],
    [GROUP, "job", "promote", *IDS, JOB_ID],
]


def _switches(*present):
    return lambda name: name in present


@pytest.mark.parametrize("argv", LEAVES)
def test_every_job_command_refuses_without_the_jobs_switch(cli_runner, generic_command_mocks, argv):
    with generic_command_mocks(MOCK_TARGET) as mocks:
        mocks["profile_manager"].has_feature_switch.side_effect = _switches("ASSET_DATA_CATALOG_ADDON")
        result = cli_runner.invoke(cli, argv)
        assert result.exit_code != 0
        assert DATA_CATALOG_ROS2_JOBS_DISABLED_MESSAGE in " ".join(result.output.split())
        assert mocks["api_client"].method_calls == []


def test_the_ros2_subgroup_is_gone_and_the_job_group_points_to_vamscli_job(cli_runner):
    result = cli_runner.invoke(cli, [GROUP, "ros2", "--help"])
    assert result.exit_code != 0
    help_text = cli_runner.invoke(cli, [GROUP, "job", "--help"]).output
    assert "vamscli job create --kind addon.assetDataCatalog.ros2.camera" in " ".join(help_text.split())


@pytest.mark.parametrize("state,code", [("succeeded", 0), ("capped", 0), ("failed", 1), ("cancelled", 1)])
def test_outputs_shows_the_report_and_ends_with_the_job_state(cli_runner, generic_command_mocks, state, code):
    with generic_command_mocks(MOCK_TARGET) as mocks:
        api = mocks["api_client"]
        api.get_data_catalog_job_outputs.return_value = {**JOB, "state": state,
                                                         "outputs": [{"key": "a", "bytes": 1}],
                                                         "outputsNextStart": 100}
        result = cli_runner.invoke(cli, [GROUP, "job", "outputs", *IDS, JOB_ID, "--outputs-start", "0",
                                         "--outputs-page-size", "100"])
        assert result.exit_code == code, result.output
        assert "--outputs-start 100" in result.output
        api.get_data_catalog_job_outputs.assert_called_once_with("db1", "a1", JOB_ID, 0, 100)


def test_outputs_json_is_the_report_as_sent(cli_runner, generic_command_mocks):
    with generic_command_mocks(MOCK_TARGET) as mocks:
        mocks["api_client"].get_data_catalog_job_outputs.return_value = {**JOB, "state": "succeeded"}
        result = cli_runner.invoke(cli, [GROUP, "job", "outputs", *IDS, JOB_ID, "--json-output"])
        assert result.exit_code == 0
        assert json.loads(result.output)["jobId"] == JOB_ID


def test_promote_repeats_until_every_output_is_copied_into_the_first_calls_folder(cli_runner, generic_command_mocks):
    with generic_command_mocks(MOCK_TARGET) as mocks:
        api = mocks["api_client"]
        api.promote_data_catalog_job.side_effect = [
            {"destinationFolder": "/b/r-camera-h8j9k0mn/", "copied": ["a", "b"], "skipped": [], "total": 3,
             "nextStart": 2},
            {"destinationFolder": "/b/r-camera-h8j9k0mn/", "copied": ["c"], "skipped": [], "total": 3},
        ]
        result = cli_runner.invoke(cli, [GROUP, "job", "promote", *IDS, JOB_ID, "--json-output"])
        assert result.exit_code == 0, result.output
        calls = api.promote_data_catalog_job.call_args_list
        assert calls[0].args[4] is None
        assert calls[1].args[3] == {"destinationFolder": "/b/r-camera-h8j9k0mn/"} and calls[1].args[4] == 2
        assert json.loads(result.output)["copied"] == ["a", "b", "c"]


def test_promote_exits_1_when_anything_was_skipped(cli_runner, generic_command_mocks):
    with generic_command_mocks(MOCK_TARGET) as mocks:
        mocks["api_client"].promote_data_catalog_job.return_value = {
            "destinationFolder": "/o/", "copied": [], "skipped": [{"key": "x.exe", "reason": "extensionNotAllowed"}],
            "total": 1}
        result = cli_runner.invoke(cli, [GROUP, "job", "promote", *IDS, JOB_ID, "--destination-folder", "/o/",
                                         "--key", "x.exe"])
        assert result.exit_code == 1
        assert "extensionNotAllowed" in result.output
        assert mocks["api_client"].promote_data_catalog_job.call_args.args[3] == {
            "destinationFolder": "/o/", "keys": ["x.exe"]}


def test_json_output_of_an_error_is_pure_json_with_the_code(cli_runner, generic_command_mocks):
    with generic_command_mocks(MOCK_TARGET) as mocks:
        mocks["api_client"].promote_data_catalog_job.side_effect = DataCatalogRos2ActiveJobLimitError("busy")
        result = cli_runner.invoke(cli, [GROUP, "job", "promote", *IDS, JOB_ID, "--json-output"])
        assert result.exit_code != 0
        assert json.loads(result.output)["code"] == "ROS2_ACTIVE_JOB_LIMIT"


# ---------------------------------------------------------------------------
# API client
# ---------------------------------------------------------------------------

class _Client(DataCatalogAPIClientMixin):
    def __init__(self, status=200, body=None):
        self.calls = []
        self.status, self.body = status, body or {}

    def _answer(self, verb, endpoint, **kwargs):
        self.calls.append((verb, endpoint, kwargs))
        response = Mock(status_code=self.status, content=b"x", headers={})
        response.json.return_value = self.body
        if self.status >= 400:
            raise requests.exceptions.HTTPError(response=response)
        return response

    def get(self, endpoint, **kwargs):
        return self._answer("get", endpoint, **kwargs)

    def post(self, endpoint, **kwargs):
        return self._answer("post", endpoint, **kwargs)

    def delete(self, endpoint, **kwargs):
        return self._answer("delete", endpoint, **kwargs)


def test_client_paths_and_parameters():
    client = _Client(body={"ok": 1})
    client.get_data_catalog_job_outputs("db 1", "a/1", "j1", 5, 10)
    client.promote_data_catalog_job("db1", "a1", "j1", {}, 200)
    assert client.calls[0][1] == "/addon/data-catalog/database/db 1/assets/a%2F1/jobs/j1/outputs"  # one segment each
    assert client.calls[0][2]["params"] == {"outputsStart": 5, "outputsPageSize": 10}
    assert client.calls[1][1].endswith("/jobs/j1/promote") and client.calls[1][2]["params"] == {"start": 200}
    assert not any(name.endswith("ros2_job") or name.endswith("ros2_jobs") for name in dir(DataCatalogAPIClientMixin))


def test_a_429_active_job_limit_maps_to_its_class():
    client = _Client(status=429, body={"message": DATA_CATALOG_ROS2_ACTIVE_JOB_LIMIT_API_MESSAGE,
                                       "code": "ROS2_ACTIVE_JOB_LIMIT"})
    with pytest.raises(DataCatalogRos2ActiveJobLimitError):
        client.promote_data_catalog_job("db1", "a1", "j1", {})
    assert DATA_CATALOG_ERROR_CLASSES["ROS2_ACTIVE_JOB_LIMIT"] is DataCatalogRos2ActiveJobLimitError
    assert DATA_CATALOG_ROS2_ACTIVE_JOB_LIMIT_API_MESSAGE in ADDON_BUSINESS_REFUSAL_429_MESSAGES


# ---------------------------------------------------------------------------
# Constants shared with the backend
# ---------------------------------------------------------------------------

def _module_constants(path):
    values = {}
    for node in ast.parse(path.read_text()).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            try:
                values[node.targets[0].id] = ast.literal_eval(node.value)
            except ValueError:
                pass
    return values


def test_kinds_states_and_messages_match_the_backend_models():
    backend = _module_constants(MODELS)
    assert tuple(backend["ROS2_JOB_KINDS"]) == DATA_CATALOG_ROS2_JOB_KINDS
    assert backend["MESSAGE_TOO_MANY_ACTIVE"] == DATA_CATALOG_ROS2_ACTIVE_JOB_LIMIT_API_MESSAGE
    assert (backend["STATE_SUBMITTED"], backend["STATE_RUNNING"]) == DATA_CATALOG_ROS2_ACTIVE_STATES
    assert tuple(backend[name] for name in ("STATE_SUCCEEDED", "STATE_CAPPED", "STATE_FAILED", "STATE_CANCELLED")) \
        == DATA_CATALOG_ROS2_TERMINAL_STATES


def test_route_constants_and_kind_ids_match_the_backend():
    text = ROUTES.read_text()
    for constant in (API_ADDON_DATA_CATALOG_JOB_OUTPUTS, API_ADDON_DATA_CATALOG_JOB_PROMOTE):
        assert f'"{constant}"' in text
    assert "ros2-jobs" not in text
    kinds = KINDS.read_text()
    assert 'KIND_PREFIX = "addon.assetDataCatalog.ros2."' in kinds
    assert DATA_CATALOG_ROS2_JOB_KIND_IDS == {k: "addon.assetDataCatalog.ros2." + k for k in DATA_CATALOG_ROS2_JOB_KINDS}
    assert re.search(r"jobs/\{jobId\}/promote", text)
