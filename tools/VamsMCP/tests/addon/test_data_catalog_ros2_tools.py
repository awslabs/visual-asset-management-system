# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""The ROS 2 job tools of the Asset Data Catalog add-on (`vams_mcp/addon_tools/data_catalog.py`, #3195):
their own switch, tiers, what reaches APIClient, the error fields, hostile arguments and descriptions.

The gates, titles, tool set, README, steering and docs page rows of these tools are held with the other
catalog tools in `tests/addon/test_data_catalog_tools.py`.
"""

import inspect
import types
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from vamscli.addon_constants import (
    DATA_CATALOG_ROS2_ACTIVE_JOB_LIMIT_API_MESSAGE,
    DATA_CATALOG_ROS2_JOBS_DISABLED_MESSAGE,
    FEATURE_ASSET_DATA_CATALOG_ADDON,
    FEATURE_ASSET_DATA_CATALOG_ROS2_JOBS,
)
from vamscli.utils.addon.data_catalog_exceptions import (
    DataCatalogRos2ActiveJobLimitError,
    DataCatalogRos2KindNotEnabledError,
)

from vams_mcp import annotations, server, toolsets
from vams_mcp.addon_tools import data_catalog
from vams_mcp.client import VamsClient
from vams_mcp.config import Config

READS = ("list_data_catalog_ros2_jobs", "get_data_catalog_ros2_job")
COMPUTE_TOOLS = ("start_data_catalog_ros2_job", "cancel_data_catalog_ros2_job")
WRITES = ("promote_data_catalog_ros2_job",)
ROS2_TOOLS = READS + COMPUTE_TOOLS + WRITES
MAX_DESCRIPTION_CHARS = 1200


class RecordingMcp:
    def __init__(self):
        self.tools, self.annotations = {}, {}

    def tool(self, title=None, annotations=None, **_kwargs):
        def record(fn):
            self.tools[fn.__name__] = fn
            self.annotations[fn.__name__] = annotations
            return fn

        return record


@pytest.fixture
def client():
    """A mocked VamsClient whose snapshot holds the switches in `client.switches`."""
    mock = MagicMock()
    mock.switches = {FEATURE_ASSET_DATA_CATALOG_ADDON, FEATURE_ASSET_DATA_CATALOG_ROS2_JOBS}
    mock.has_feature.side_effect = lambda name: name in mock.switches
    mock.require_feature = types.MethodType(VamsClient.require_feature, mock)
    mock.config = SimpleNamespace(page_size=2, max_pages=10)
    mock.unwrap_message = VamsClient.unwrap_message
    return mock


def _recorded(client, **gates):
    mcp = RecordingMcp()
    data_catalog.register(mcp, client, Config(**gates), server.tool_result)
    return mcp


@pytest.fixture
def tools(client):
    return _recorded(client, enable_writes=True).tools


def test_the_tiers(client):
    mcp = _recorded(client, enable_writes=True)
    for name in READS:
        assert mcp.annotations[name] is annotations.READ, name
    for name in COMPUTE_TOOLS:
        assert mcp.annotations[name] is annotations.COMPUTE, name
    assert mcp.annotations["promote_data_catalog_ros2_job"] is annotations.WRITE


def test_the_write_gate_holds_back_start_cancel_and_promote(client):
    registered = set(_recorded(client).tools)
    assert set(READS) <= registered
    assert not registered & set(COMPUTE_TOOLS + WRITES)


def test_the_tools_are_in_the_data_catalog_set():
    assert set(ROS2_TOOLS) <= toolsets.DATA_CATALOG


# --- Requests ---------------------------------------------------------------------------------


def test_list_and_get(client, tools):
    client.api.list_data_catalog_ros2_jobs.return_value = {"jobs": [], "truncated": True}
    assert tools["list_data_catalog_ros2_jobs"]("db", "a1") == {"jobs": [], "truncated": True}
    client.api.list_data_catalog_ros2_jobs.assert_called_once_with("db", "a1")

    client.api.get_data_catalog_ros2_job.return_value = {"jobId": "j", "outputsNextStart": 500}
    assert tools["get_data_catalog_ros2_job"]("db", "a1", "j", outputs_start=250)["outputsNextStart"] == 500
    client.api.get_data_catalog_ros2_job.assert_called_once_with("db", "a1", "j", outputs_start=250)


def test_start_sends_only_the_given_fields(client, tools):
    client.api.start_data_catalog_ros2_job.return_value = {"jobId": "j", "state": "submitted"}
    tools["start_data_catalog_ros2_job"]("db", "a1", "camera", "bags/run.mcap")
    client.api.start_data_catalog_ros2_job.assert_called_once_with(
        "db", "a1", {"kind": "camera", "relativeFileKey": "bags/run.mcap"})


def test_start_passes_params_caps_and_version(client, tools):
    params = {"operation": "split", "segmentSeconds": 60, "topics": ["/cam"]}
    tools["start_data_catalog_ros2_job"]("db", "a1", "conversion", "r.db3", version_id="v1", params=params,
                                         caps={"maxOutputFiles": 10})
    client.api.start_data_catalog_ros2_job.assert_called_once_with(
        "db", "a1", {"kind": "conversion", "relativeFileKey": "r.db3", "versionId": "v1", "params": params,
                     "caps": {"maxOutputFiles": 10}})


def test_cancel(client, tools):
    tools["cancel_data_catalog_ros2_job"]("db", "a1", "j")
    client.api.cancel_data_catalog_ros2_job.assert_called_once_with("db", "a1", "j")


def test_promote_sends_one_batch_and_returns_next_start(client, tools):
    client.api.promote_data_catalog_ros2_job.return_value = {"copied": 200, "skipped": [], "nextStart": 200}
    result = tools["promote_data_catalog_ros2_job"]("db", "a1", "j", destination_folder="bags/run-images")
    assert result["nextStart"] == 200
    client.api.promote_data_catalog_ros2_job.assert_called_once_with(
        "db", "a1", "j", {"destinationFolder": "bags/run-images"}, start=None)


def test_promote_passes_keys_and_start(client, tools):
    tools["promote_data_catalog_ros2_job"]("db", "a1", "j", keys=["images/0001.png"], start=200)
    client.api.promote_data_catalog_ros2_job.assert_called_once_with(
        "db", "a1", "j", {"keys": ["images/0001.png"]}, start=200)


# Hostile arguments reach the API as given: the API validates and refuses them (path traversal,
# a .vams-catalog/ destination, an overwrite, an unknown kind). The tool adds no field of its own.
@pytest.mark.parametrize("folder", ["../other-asset", ".vams-catalog/ros2/x", "/", "a\x00b", "x" * 5000])
def test_a_hostile_destination_is_passed_through_not_rewritten(client, tools, folder):
    tools["promote_data_catalog_ros2_job"]("db", "a1", "j", destination_folder=folder)
    body = client.api.promote_data_catalog_ros2_job.call_args.args[3]
    assert body == {"destinationFolder": folder}
    assert "overwrite" not in body


@pytest.mark.parametrize("kind", ["Camera", "shell", "", "camera; rm -rf /"])
def test_an_unknown_kind_is_left_to_the_api(client, tools, kind):
    tools["start_data_catalog_ros2_job"]("db", "a1", kind, "r.mcap")
    assert client.api.start_data_catalog_ros2_job.call_args.args[2]["kind"] == kind


# --- Refusals and errors ----------------------------------------------------------------------


@pytest.mark.parametrize("name", ROS2_TOOLS)
def test_the_ros2_switch_refusal_sends_nothing(client, tools, name):
    client.switches = {FEATURE_ASSET_DATA_CATALOG_ADDON}
    fn = tools[name]
    params = inspect.signature(fn).parameters.values()
    result = fn(*["x" for p in params if p.default is inspect.Parameter.empty])
    assert result == {"error": DATA_CATALOG_ROS2_JOBS_DISABLED_MESSAGE, "error_type": "FeatureDisabledError"}
    client.has_feature.assert_called_once_with(FEATURE_ASSET_DATA_CATALOG_ROS2_JOBS)
    assert client.api.method_calls == []


def test_the_catalog_tools_still_answer_without_the_ros2_switch(client, tools):
    client.switches = {FEATURE_ASSET_DATA_CATALOG_ADDON}
    client.api.get_asset_data_catalog_status.return_value = {"catalogStatus": "ready"}
    assert tools["get_asset_data_catalog_status"]("db", "a1") == {"catalogStatus": "ready"}


def test_the_error_codes_pass_through(client, tools):
    client.api.start_data_catalog_ros2_job.side_effect = DataCatalogRos2ActiveJobLimitError(
        DATA_CATALOG_ROS2_ACTIVE_JOB_LIMIT_API_MESSAGE)
    result = tools["start_data_catalog_ros2_job"]("db", "a1", "camera", "r.mcap")
    assert result["error_type"] == "DataCatalogRos2ActiveJobLimitError"
    assert result["code"] == "ROS2_ACTIVE_JOB_LIMIT"

    client.api.start_data_catalog_ros2_job.side_effect = DataCatalogRos2KindNotEnabledError("not enabled")
    result = tools["start_data_catalog_ros2_job"]("db", "a1", "pointCloud", "r.mcap")
    assert result["code"] == "ROS2_KIND_NOT_ENABLED"


# --- Descriptions -----------------------------------------------------------------------------


def test_descriptions(tools):
    flat = {name: " ".join(inspect.cleandoc(tools[name].__doc__).split()) for name in ROS2_TOOLS}
    for name, text in flat.items():
        assert text.startswith("Use "), name
        assert len(text) <= MAX_DESCRIPTION_CHARS, (name, len(text))
    for fragment in ("billed", ".vams-catalog/ros2/<jobId>/", "ROS2_KIND_NOT_ENABLED", "ROS2_ACTIVE_JOB_LIMIT",
                     "get_data_catalog_ros2_job", "not auto-approved"):
        assert fragment in flat["start_data_catalog_ros2_job"], fragment
    for fragment in ("nextStart", "`start`", "never overwrites", "`.vams-catalog/`", "new file versions",
                     "list of output keys this call copied, not a count", "`total`"):
        assert fragment in flat["promote_data_catalog_ros2_job"], fragment
    assert "outputsNextStart" in flat["get_data_catalog_ros2_job"]
    # Cancel and promote are creator-bound in the API; the agent is told so, and what anyone else sees.
    for name in ("cancel_data_catalog_ros2_job", "promote_data_catalog_ros2_job"):
        assert "started the job" in flat[name] and "update the asset" in flat[name] and "not found" in flat[name]
    assert "`outputs_start`" in flat["get_data_catalog_ros2_job"]
