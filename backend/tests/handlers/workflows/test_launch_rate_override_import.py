# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A deployment's `launchRate` for a shipped (system) workflow reaches the registration as a deploy-time
override: the import applies it to the workflow's systemConfig on every deploy and removes it when the
deployment names none, and the API keeps system workflows read-only."""

import os
import sys
import types

import pytest

for _name, _value in (
        ("PIPELINE_SERVICE_V2_FUNCTION_NAME", "t-pipe-v2"), ("PIPELINE_TEMPLATE_SERVICE_FUNCTION_NAME", "t-tpl"),
        ("WORKFLOW_SERVICE_V2_FUNCTION_NAME", "t-wf-v2"), ("WORKFLOW_TRIGGER_SERVICE_FUNCTION_NAME", "t-trig"),
        ("LAMBDA_PIPELINE_SAMPLE_FUNCTION_BUCKET", "t-artefacts")):
    os.environ.setdefault(_name, _value)
if "common.workflows.stepfunctions_builder" not in sys.modules:
    _stub = types.ModuleType("common.workflows.stepfunctions_builder")
    _stub.get_task_builder = lambda *a, **k: None
    sys.modules["common.workflows.stepfunctions_builder"] = _stub

from backend.backend.common.workflows import systemRecords as sr  # noqa: E402
from backend.backend.common.workflows import vamsSchemaImport as vsi  # noqa: E402
from backend.backend.handlers.workflows import importGlobalPipelineWorkflow as igw  # noqa: E402


def _bundle(system_config=None):
    workflow = {"workflowId": "wf-shipped", "workflowName": "W",
                "triggers": [{"triggerType": "fileUpload", "inputFileFilters": {"allow": [".glb"]}}]}
    if system_config is not None:
        workflow["systemConfig"] = system_config
    return {"pipeline": {"pipelineId": "pipe1", "pipelineName": "P",
                         "executionConfig": {"executionType": "Lambda", "lambda": {}}},
            "workflow": workflow}


def _workflow_request(**kwargs):
    reqs = vsi.build_import_requests(_bundle(kwargs.pop("system_config", None)), **kwargs)
    return next(r for r in reqs if r["kind"] == "workflow")


@pytest.mark.unit
class TestLaunchRateOverride:
    def test_unset_leaves_every_request_as_it_was(self):
        baseline = vsi.build_import_requests(_bundle())
        for override in (None, {}):
            assert vsi.build_import_requests(_bundle(), launch_rate_override=override) == baseline
        assert "launchRate" not in _workflow_request()["createBody"]["systemConfig"]

    def test_both_limits_reach_the_create_and_update_bodies(self):
        request = _workflow_request(launch_rate_override={"perAssetPerMinute": 10, "perWorkflowPerMinute": 120})
        block = {"perAssetPerMinute": 10, "perWorkflowPerMinute": 120}
        assert request["createBody"]["systemConfig"]["launchRate"] == block
        assert request["updateBody"]["systemConfig"]["launchRate"] == block

    def test_a_field_set_to_zero_is_left_out_as_unlimited(self):
        request = _workflow_request(launch_rate_override={"perAssetPerMinute": 0, "perWorkflowPerMinute": 30})
        assert request["updateBody"]["systemConfig"]["launchRate"] == {"perWorkflowPerMinute": 30}

    def test_an_override_with_no_limit_removes_what_the_bundle_declared(self):
        declared = {"launchRate": {"perAssetPerMinute": 5}}
        kept = _workflow_request(system_config=declared)
        assert kept["updateBody"]["systemConfig"]["launchRate"] == {"perAssetPerMinute": 5}
        removed = _workflow_request(system_config=declared,
                                    launch_rate_override={"perAssetPerMinute": 0, "perWorkflowPerMinute": 0})
        assert "launchRate" not in removed["updateBody"]["systemConfig"]
        assert "launchRate" not in removed["createBody"]["systemConfig"]

    def test_the_override_wins_over_the_bundle(self):
        request = _workflow_request(system_config={"launchRate": {"perAssetPerMinute": 5}},
                                    launch_rate_override={"perAssetPerMinute": 7})
        assert request["updateBody"]["systemConfig"]["launchRate"] == {"perAssetPerMinute": 7}

    def test_the_rest_of_the_workflow_and_the_other_requests_are_unchanged(self):
        base = vsi.build_import_requests(_bundle())
        changed = vsi.build_import_requests(_bundle(), launch_rate_override={"perAssetPerMinute": 3})
        assert [r for r in changed if r["kind"] != "workflow"] == [r for r in base if r["kind"] != "workflow"]
        for body in ("createBody", "updateBody"):
            old = dict(next(r for r in base if r["kind"] == "workflow")[body])
            new = dict(next(r for r in changed if r["kind"] == "workflow")[body])
            old_config, new_config = old.pop("systemConfig"), new.pop("systemConfig")
            assert old == new
            new_config.pop("launchRate")
            assert old_config == new_config

    @pytest.mark.parametrize("bad", [{"perMinute": 5}, {"perAssetPerMinute": "5"}, {"perAssetPerMinute": -1},
                                     {"perAssetPerMinute": 100001}, {"perAssetPerMinute": True}, [1], "x"])
    def test_an_invalid_override_fails_before_any_request(self, bad):
        with pytest.raises(vsi.VamsSchemaError):
            vsi.build_import_requests(_bundle(), launch_rate_override=bad)

    def test_the_input_is_not_mutated(self):
        config = {"a": 1, "launchRate": {"perAssetPerMinute": 1}}
        vsi.apply_launch_rate_override(config, {"perAssetPerMinute": 2})
        assert config == {"a": 1, "launchRate": {"perAssetPerMinute": 1}}


@pytest.mark.unit
class TestImporterProperty:
    def test_the_property_is_parsed_like_the_other_overrides(self):
        assert igw._parse_overrides_prop(None, "launchRateOverride") == {}
        assert igw._parse_overrides_prop('{"perAssetPerMinute": 4}', "launchRateOverride") == {
            "perAssetPerMinute": 4}

    def test_register_bundle_passes_it_to_the_request_builder(self):
        from unittest.mock import patch
        properties = {"launchRateOverride": '{"perWorkflowPerMinute": 60}'}
        with patch.object(igw, "assemble_bundle", return_value=_bundle()), \
             patch.object(igw, "_apply_request", return_value={"ok": True}):
            igw.register_bundle(properties)
            with patch.object(igw.vsi, "build_import_requests", wraps=igw.vsi.build_import_requests) as build:
                igw.register_bundle(properties)
        assert build.call_args.kwargs["launch_rate_override"] == {"perWorkflowPerMinute": 60}


@pytest.mark.unit
class TestApiStaysReadOnly:
    def test_only_enabled_is_editable_on_a_system_workflow(self):
        assert sr.SYSTEM_UPDATE_ALLOWED_FIELDS == frozenset({"enabled"})
