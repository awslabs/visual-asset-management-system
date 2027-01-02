# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""`vamscli data-catalog ros2` commands: both feature guards, the request bodies, --wait, promote's batching,
exit codes, the typed errors and the API client paths; and the constants they share with the backend."""

import ast
import json
import re
from pathlib import Path
from unittest.mock import Mock

import pytest
import requests

from vamscli.addon_constants import (
    ADDON_BUSINESS_REFUSAL_429_MESSAGES,
    API_ADDON_DATA_CATALOG_ROS2_JOB,
    API_ADDON_DATA_CATALOG_ROS2_JOB_PROMOTE,
    API_ADDON_DATA_CATALOG_ROS2_JOBS,
    DATA_CATALOG_ROS2_ACTIVE_JOB_LIMIT_API_MESSAGE,
    DATA_CATALOG_ROS2_ACTIVE_STATES,
    DATA_CATALOG_ROS2_JOB_KINDS,
    DATA_CATALOG_ROS2_JOBS_DISABLED_MESSAGE,
    DATA_CATALOG_ROS2_TERMINAL_STATES,
)
from vamscli.commands.addon.data_catalog import _parse_caps, _wait_for_job
from vamscli.main import cli
from vamscli.utils.addon.data_catalog_api_client import DataCatalogAPIClientMixin
from vamscli.utils.addon.data_catalog_exceptions import (
    DATA_CATALOG_ERROR_CLASSES,
    DataCatalogRos2ActiveJobLimitError,
    DataCatalogRos2KindNotEnabledError,
)

GROUP = "data-catalog"
MOCK_TARGET = "addon.data_catalog"
REPO = Path(__file__).resolve().parents[4]
MODELS = REPO / "backend/backend/models/addon/assetDataCatalogRos2.py"
ROUTES = REPO / "backend/backend/common/addonApiRoutes.py"
IDS = ["-d", "db1", "-a", "a1"]
JOB = {"jobId": "f" * 32, "kind": "camera", "state": "submitted", "relativeFileKey": "/b/r.mcap", "versionId": "v1",
       "createdBy": "u1", "createdAt": "t0", "updatedAt": "t0"}

LEAVES = [
    [GROUP, "ros2", "start", *IDS, "--kind", "camera", "--file", "/b/r.mcap"],
    [GROUP, "ros2", "list", *IDS],
    [GROUP, "ros2", "status", *IDS, "f" * 32],
    [GROUP, "ros2", "cancel", *IDS, "f" * 32],
    [GROUP, "ros2", "promote", *IDS, "f" * 32],
]


def _switches(*present):
    return lambda name: name in present


@pytest.mark.parametrize("argv", LEAVES)
def test_every_ros2_command_refuses_without_the_jobs_switch(cli_runner, generic_command_mocks, argv):
    with generic_command_mocks(MOCK_TARGET) as mocks:
        mocks["profile_manager"].has_feature_switch.side_effect = _switches("ASSET_DATA_CATALOG_ADDON")
        result = cli_runner.invoke(cli, argv)
        assert result.exit_code != 0
        assert DATA_CATALOG_ROS2_JOBS_DISABLED_MESSAGE in " ".join(result.output.split())
        assert mocks["api_client"].method_calls == []


def test_start_builds_the_request_from_options(cli_runner, generic_command_mocks):
    with generic_command_mocks(MOCK_TARGET) as mocks:
        api = mocks["api_client"]
        api.start_data_catalog_ros2_job.return_value = JOB
        result = cli_runner.invoke(cli, [GROUP, "ros2", "start", *IDS, "--kind", "conversion", "--file", "/b/r.db3",
                                         "--operation", "split", "--topic", "/imu", "--topic", "/gps",
                                         "--start-ns", "5", "--segment-seconds", "60", "--cap",
                                         "maxSecondsPerRun=600", "--json-output"])
        assert result.exit_code == 0, result.output
        api.start_data_catalog_ros2_job.assert_called_once_with("db1", "a1", {
            "kind": "conversion", "relativeFileKey": "/b/r.db3", "caps": {"maxSecondsPerRun": 600},
            "params": {"topics": ["/imu", "/gps"], "operation": "split", "startNs": 5, "segmentSeconds": 60}})
        assert json.loads(result.output)["jobId"] == "f" * 32


def test_start_merge_and_point_cloud_options(cli_runner, generic_command_mocks):
    with generic_command_mocks(MOCK_TARGET) as mocks:
        api = mocks["api_client"]
        api.start_data_catalog_ros2_job.return_value = JOB
        assert cli_runner.invoke(cli, [GROUP, "ros2", "start", *IDS, "--kind", "conversion", "--file", "/b/a.mcap",
                                       "--operation", "merge", "--merge-with", "/b/c.mcap"]).exit_code == 0
        assert api.start_data_catalog_ros2_job.call_args.args[2]["params"] == {
            "operation": "merge", "mergeWith": [{"relativeFileKey": "/b/c.mcap"}]}
        assert cli_runner.invoke(cli, [GROUP, "ros2", "start", *IDS, "--kind", "pointCloud", "--file", "/b/a.mcap",
                                       "--interval-seconds", "10"]).exit_code == 0
        assert api.start_data_catalog_ros2_job.call_args.args[2]["params"] == {"intervalSeconds": 10}


@pytest.mark.parametrize("extra", [
    [],
    ["--kind", "camera"],
    ["--kind", "conversion", "--file", "/b/r.db3"],
    ["--kind", "camera", "--file", "/b/r.mcap", "--operation", "split"],
    ["--kind", "camera", "--file", "/b/r.mcap", "--interval-seconds", "3"],
    ["--kind", "camera", "--file", "/b/r.mcap", "--cap", "maxFramesPerRun"],
    ["--kind", "camera", "--file", "/b/r.mcap", "--cap", "maxFramesPerRun=0"],
    ["--kind", "camera", "--file", "/b/r.mcap", "--cap", "maxFramesPerRun=-1"],
    ["--json-input", "{}", "--kind", "camera"],
    ["--kind", "shell", "--file", "/b/r.mcap"],
])
def test_start_refuses_bad_options_before_any_call(cli_runner, generic_command_mocks, extra):
    with generic_command_mocks(MOCK_TARGET) as mocks:
        result = cli_runner.invoke(cli, [GROUP, "ros2", "start", *IDS, *extra])
        assert result.exit_code != 0
        assert mocks["api_client"].method_calls == []


def test_start_json_input_is_sent_as_given(cli_runner, generic_command_mocks):
    with generic_command_mocks(MOCK_TARGET) as mocks:
        api = mocks["api_client"]
        api.start_data_catalog_ros2_job.return_value = JOB
        body = {"kind": "camera", "relativeFileKey": "/b/r.mcap", "params": {"topics": ["/c"]}}
        assert cli_runner.invoke(cli, [GROUP, "ros2", "start", *IDS, "--json-input", json.dumps(body)]).exit_code == 0
        api.start_data_catalog_ros2_job.assert_called_once_with("db1", "a1", body)


@pytest.mark.parametrize("state,code", [("succeeded", 0), ("capped", 0), ("failed", 1), ("cancelled", 1)])
def test_start_wait_ends_with_the_job_state(cli_runner, generic_command_mocks, monkeypatch, state, code):
    monkeypatch.setattr("vamscli.commands.addon.data_catalog.time.sleep", lambda s: None)
    with generic_command_mocks(MOCK_TARGET) as mocks:
        api = mocks["api_client"]
        api.start_data_catalog_ros2_job.return_value = JOB
        api.get_data_catalog_ros2_job.side_effect = [{**JOB, "state": "running"}, {**JOB, "state": state}]
        result = cli_runner.invoke(cli, [GROUP, "ros2", "start", *IDS, "--kind", "camera", "--file", "/b/r.mcap",
                                         "--wait", "--json-output"])
        assert result.exit_code == code, result.output
        assert json.loads(result.output)["state"] == state


def test_wait_gives_up_at_the_timeout():
    api = Mock()
    api.get_data_catalog_ros2_job.return_value = {**JOB, "state": "running"}
    now = iter(range(0, 1000, 7))
    body, timed_out = _wait_for_job(api, "db1", "a1", "j", 20, sleep=lambda s: None, clock=lambda: next(now))
    assert timed_out and body["state"] == "running"


def test_promote_repeats_until_every_output_is_copied_into_the_first_calls_folder(cli_runner, generic_command_mocks):
    with generic_command_mocks(MOCK_TARGET) as mocks:
        api = mocks["api_client"]
        api.promote_data_catalog_ros2_job.side_effect = [
            {"destinationFolder": "/b/r-camera-ffffffff/", "copied": ["a", "b"], "skipped": [], "total": 3,
             "nextStart": 2},
            {"destinationFolder": "/b/r-camera-ffffffff/", "copied": ["c"], "skipped": [], "total": 3},
        ]
        result = cli_runner.invoke(cli, [GROUP, "ros2", "promote", *IDS, "f" * 32, "--json-output"])
        assert result.exit_code == 0, result.output
        calls = api.promote_data_catalog_ros2_job.call_args_list
        assert calls[0].args == ("db1", "a1", "f" * 32, {"destinationFolder": "/b/r-camera-ffffffff/"}, None) or \
            calls[0].args[4] is None
        assert calls[1].args[3] == {"destinationFolder": "/b/r-camera-ffffffff/"} and calls[1].args[4] == 2
        assert json.loads(result.output)["copied"] == ["a", "b", "c"]


def test_promote_exits_1_when_anything_was_skipped(cli_runner, generic_command_mocks):
    with generic_command_mocks(MOCK_TARGET) as mocks:
        mocks["api_client"].promote_data_catalog_ros2_job.return_value = {
            "destinationFolder": "/o/", "copied": [], "skipped": [{"key": "x.exe", "reason": "extensionNotAllowed"}],
            "total": 1}
        result = cli_runner.invoke(cli, [GROUP, "ros2", "promote", *IDS, "f" * 32, "--destination-folder", "/o/",
                                         "--key", "x.exe"])
        assert result.exit_code == 1
        assert "extensionNotAllowed" in result.output
        assert mocks["api_client"].promote_data_catalog_ros2_job.call_args.args[3] == {
            "destinationFolder": "/o/", "keys": ["x.exe"]}


def test_status_list_and_cancel_call_their_routes(cli_runner, generic_command_mocks):
    with generic_command_mocks(MOCK_TARGET) as mocks:
        api = mocks["api_client"]
        api.list_data_catalog_ros2_jobs.return_value = {"jobs": [JOB]}
        api.get_data_catalog_ros2_job.return_value = {**JOB, "state": "succeeded", "outputs": [{"key": "a", "bytes": 1}],
                                                      "outputsNextStart": 100}
        api.cancel_data_catalog_ros2_job.return_value = {**JOB, "state": "cancelled"}
        out = cli_runner.invoke(cli, [GROUP, "ros2", "list", *IDS]).output
        assert "f" * 32 in out and "camera" in out
        result = cli_runner.invoke(cli, [GROUP, "ros2", "status", *IDS, "f" * 32, "--outputs-start", "0",
                                         "--outputs-page-size", "100"])
        assert result.exit_code == 0 and "--outputs-start 100" in result.output
        api.get_data_catalog_ros2_job.assert_called_with("db1", "a1", "f" * 32, 0, 100)
        assert "cancelled" in cli_runner.invoke(cli, [GROUP, "ros2", "cancel", *IDS, "f" * 32]).output


def test_json_output_of_an_error_is_pure_json_with_the_code(cli_runner, generic_command_mocks):
    with generic_command_mocks(MOCK_TARGET) as mocks:
        mocks["api_client"].start_data_catalog_ros2_job.side_effect = DataCatalogRos2KindNotEnabledError("off")
        result = cli_runner.invoke(cli, [GROUP, "ros2", "start", *IDS, "--kind", "camera", "--file", "/b/r.mcap",
                                         "--json-output"])
        assert result.exit_code != 0
        body = json.loads(result.output)
        assert body["code"] == "ROS2_KIND_NOT_ENABLED"


def test_parse_caps():
    assert _parse_caps(("maxFramesPerRun=5", " maxBytesPerRun = 7")) == {"maxFramesPerRun": 5, "maxBytesPerRun": 7}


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
    client.start_data_catalog_ros2_job("db 1", "a/1", {"kind": "camera"})
    client.get_data_catalog_ros2_job("db1", "a1", "j1", 5, 10)
    client.promote_data_catalog_ros2_job("db1", "a1", "j1", {}, 200)
    client.cancel_data_catalog_ros2_job("db1", "a1", "j1")
    assert client.calls[0][1] == "/addon/data-catalog/database/db 1/assets/a%2F1/ros2-jobs"  # one segment each
    assert client.calls[1][2]["params"] == {"outputsStart": 5, "outputsPageSize": 10}
    assert client.calls[2][1].endswith("/ros2-jobs/j1/promote") and client.calls[2][2]["params"] == {"start": 200}
    assert client.calls[3][0] == "delete"


def test_a_429_active_job_limit_maps_to_its_class():
    client = _Client(status=429, body={"message": DATA_CATALOG_ROS2_ACTIVE_JOB_LIMIT_API_MESSAGE,
                                       "code": "ROS2_ACTIVE_JOB_LIMIT"})
    with pytest.raises(DataCatalogRos2ActiveJobLimitError):
        client.start_data_catalog_ros2_job("db1", "a1", {})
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


def test_route_constants_match_the_backend_registry():
    text = ROUTES.read_text()
    for constant in (API_ADDON_DATA_CATALOG_ROS2_JOBS, API_ADDON_DATA_CATALOG_ROS2_JOB,
                     API_ADDON_DATA_CATALOG_ROS2_JOB_PROMOTE):
        assert f'"{constant}"' in text
    assert re.search(r"ros2-jobs/\{jobId\}/promote", text)
