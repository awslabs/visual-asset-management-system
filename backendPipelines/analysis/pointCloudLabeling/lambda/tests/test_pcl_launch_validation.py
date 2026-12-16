#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""A launch is validated before any Batch call, and every refusal reaches the task token.

Run options are checked against the allow-list and ranges (vamsExecute, then again in constructPipeline);
a key outside the allow-list, a weights or path-like key, a bad type or a value out of range is refused; no
weights with the non-commercial opt-in off gives the two-remedy message before StartExecution; an edited
template body cannot add a key."""

import json
import os
import sys
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pcl_test_support as support  # noqa: E402

VAMS_EXECUTE = "vamsExecutePointCloudLabelingPipeline.py"
RENDERED = {"definitionVersion": 1, "architecture": "fcaf3d_scannet", "confidence": 0.5, "coordFrame": "z-up",
            "downsampleVoxelM": 0.02, "maxPoints": 20000000, "useColor": True, "useIntensity": False}

BAD_VALUES = [
    ("confidence", -0.01), ("confidence", 1.01), ("confidence", "0.5"), ("confidence", True),
    ("confidence", None), ("confidence", float("nan")), ("confidence", float("inf")),
    ("downsampleVoxelM", 0.009), ("downsampleVoxelM", 1.01), ("downsampleVoxelM", -1), ("downsampleVoxelM", "0.02"),
    ("maxPoints", 999999), ("maxPoints", 50000001), ("maxPoints", 2.5e7), ("maxPoints", "20000000"),
    ("maxPoints", True), ("maxPoints", 0),
    ("coordFrame", "auto"), ("coordFrame", "colmap"), ("coordFrame", "Z-UP"), ("coordFrame", 1),
    ("architecture", "fcaf3d_s3dis"), ("architecture", ""), ("architecture", ["fcaf3d_scannet"]),
    ("useColor", "true"), ("useColor", 1), ("useIntensity", "false"), ("useIntensity", None),
    ("definitionVersion", 2), ("definitionVersion", "1"), ("definitionVersion", True),
]
GOOD_VALUES = [
    ("confidence", 0), ("confidence", 1), ("confidence", 0.25), ("downsampleVoxelM", 0), ("downsampleVoxelM", 0.01),
    ("downsampleVoxelM", 1), ("maxPoints", 1000000), ("maxPoints", 50000000), ("coordFrame", "y-up"),
    ("coordFrame", "x-up"), ("coordFrame", "ros"), ("useColor", False), ("useIntensity", True),
]
FOREIGN_KEYS = ["weights", "weightsKey", "weights_path", "bucket", "key", "path", "s3Uri", "modelPath", "checkpoint",
                "segmentation", "device", "mode", "rawInput", "normalize", "../etc", "inputFile", "extra", "x-note"]


def _run(configuration, **kwargs):
    mod = support.load(VAMS_EXECUTE)
    return support.run_vams_execute(mod, configuration=configuration, **kwargs)


def _refused(result):
    resp, invoke, send_failure, head = result
    assert resp["statusCode"] == 500
    invoke.assert_not_called()
    head.head_object.assert_not_called()
    assert send_failure.call_count == 1
    sent = send_failure.call_args.kwargs
    assert sent["taskToken"] == "tok-123"
    assert sent["error"] == "PointCloudLabelingRefused"
    return sent["cause"]


@pytest.mark.unit
class TestOptionRanges:
    def test_the_rendered_default_template_is_accepted_and_forwarded(self):
        resp, invoke, send_failure, _ = _run(dict(RENDERED))
        assert resp["statusCode"] == 200
        send_failure.assert_not_called()
        options = support.invoked_payload(invoke)["runOptions"]
        assert {k: options[k] for k in RENDERED if k != "definitionVersion"} == {
            k: v for k, v in RENDERED.items() if k != "definitionVersion"}

    def test_an_empty_configuration_runs_on_the_defaults(self):
        resp, invoke, _, _ = _run({})
        assert resp["statusCode"] == 200
        assert support.invoked_payload(invoke)["runOptions"]["confidence"] == 0.5

    @pytest.mark.parametrize("key,value", BAD_VALUES)
    def test_a_bad_value_is_refused_before_any_batch_call(self, key, value):
        cause = _refused(_run(dict(RENDERED, **{key: value})))
        assert key in cause

    @pytest.mark.parametrize("key,value", GOOD_VALUES)
    def test_an_edge_value_is_accepted(self, key, value):
        resp, invoke, _, _ = _run(dict(RENDERED, **{key: value}))
        assert resp["statusCode"] == 200
        assert support.invoked_payload(invoke)["runOptions"][key] == value

    def test_the_options_page_ceiling_is_the_container_contract_constant(self):
        mod = support.load("pclLaunchOptions.py")
        assert mod.MAX_POINTS_CEILING == 50_000_000


@pytest.mark.unit
class TestUnknownKeys:
    @pytest.mark.parametrize("key", FOREIGN_KEYS)
    def test_a_key_outside_the_allow_list_is_refused(self, key):
        _refused(_run(dict(RENDERED, **{key: "x"})))

    @pytest.mark.parametrize("key", ["weights", "weightsKey", "bucket", "s3Uri", "modelPath"])
    def test_a_weights_or_path_key_gets_the_administrator_message(self, key):
        cause = _refused(_run(dict(RENDERED, **{key: "s3://other/model.pth"})))
        assert "deployment administrator" in cause

    def test_an_edited_template_body_cannot_add_a_key_that_reaches_the_container(self):
        edited = dict(RENDERED, weights={"bucket": "evil", "key": "k", "sha256": "0" * 64})
        _refused(_run(edited))

    def test_the_options_are_not_a_json_object(self):
        mod = support.load("pclLaunchOptions.py")
        with pytest.raises(mod.LaunchOptionsError):
            mod.parse_run_options(["confidence"])

    def test_the_allow_list_is_the_templates_placeholders_and_the_version_key(self):
        mod = support.load("pclLaunchOptions.py")
        assert mod.ALLOWED_KEYS == set(RENDERED)


@pytest.mark.unit
class TestWeightsAndLimits:
    def test_no_weights_and_the_opt_in_off_gives_the_two_remedy_message_before_start_execution(self):
        resp, invoke, send_failure, head = _run(dict(RENDERED), env={"PCL_WEIGHTS_JSON": ""})
        assert resp["statusCode"] == 500
        invoke.assert_not_called()
        head.head_object.assert_not_called()
        cause = send_failure.call_args.kwargs["cause"]
        assert send_failure.call_args.kwargs["taskToken"] == "tok-123"
        assert "weights.models" in cause and "allowNonCommercial" in cause and "acceptNonCommercialLicenseTerms" in cause
        assert "fcaf3d_scannet" in cause

    def test_an_entry_with_an_empty_key_and_hash_counts_as_none(self):
        empty = json.dumps({"bucket": "b", "models": {"fcaf3d_scannet": {"key": "", "sha256": "", "versionId": ""}}})
        resp, invoke, _, _ = _run(dict(RENDERED), env={"PCL_WEIGHTS_JSON": empty})
        assert resp["statusCode"] == 500
        invoke.assert_not_called()

    def test_the_opt_in_lets_a_run_start_without_weights(self):
        resp, invoke, send_failure, _ = _run(dict(RENDERED), env={"PCL_WEIGHTS_JSON": "", "PCL_ALLOW_NONCOMMERCIAL": "true"})
        assert resp["statusCode"] == 200
        invoke.assert_called_once()
        send_failure.assert_not_called()

    @pytest.mark.parametrize("flag", ["false", "", "0", "no", "TRUEISH"])
    def test_only_true_or_one_turns_the_opt_in_on(self, flag):
        resp, invoke, _, _ = _run(dict(RENDERED), env={"PCL_WEIGHTS_JSON": "", "PCL_ALLOW_NONCOMMERCIAL": flag})
        assert resp["statusCode"] == 500
        invoke.assert_not_called()

    @pytest.mark.parametrize("weights", [
        "not json", "[]", json.dumps({"models": {"fcaf3d_scannet": "x"}}),
        json.dumps({"bucket": "b", "models": {"fcaf3d_scannet": {"key": "k", "sha256": "short"}}}),
        json.dumps({"bucket": "b", "models": {"fcaf3d_scannet": {"key": "k", "sha256": "A" * 64}}}),
        json.dumps({"bucket": "b", "models": {"fcaf3d_scannet": {"key": "/k", "sha256": "a" * 64}}}),
        json.dumps({"bucket": "b", "models": {"fcaf3d_scannet": {"key": "a/../k", "sha256": "a" * 64}}}),
        json.dumps({"bucket": "b", "models": {"fcaf3d_scannet": {"key": "s3://x/k", "sha256": "a" * 64}}}),
        json.dumps({"bucket": "b", "models": {"fcaf3d_scannet": {"key": "k", "sha256": ""}}}),
        json.dumps({"models": {"fcaf3d_scannet": {"key": "k", "sha256": "a" * 64}}}),
    ])
    def test_a_malformed_weights_setting_is_refused_before_compute(self, weights):
        resp, invoke, send_failure, _ = _run(dict(RENDERED), env={"PCL_WEIGHTS_JSON": weights})
        assert resp["statusCode"] == 500
        invoke.assert_not_called()
        assert send_failure.call_args.kwargs["taskToken"] == "tok-123"

    def test_an_input_over_the_limit_is_refused_before_compute(self):
        limit = str(2 * 1024 ** 3)
        resp, invoke, send_failure, head = _run(dict(RENDERED), env={"PCL_MAX_INPUT_BYTES": limit},
                                                head=support.head_client(size=2 * 1024 ** 3 + 1))
        assert resp["statusCode"] == 500
        invoke.assert_not_called()
        assert "maxInputFileBytes" in send_failure.call_args.kwargs["cause"]

    def test_an_input_at_the_limit_is_accepted(self):
        limit = 2 * 1024 ** 3
        resp, invoke, _, _ = _run(dict(RENDERED), env={"PCL_MAX_INPUT_BYTES": str(limit)},
                                  head=support.head_client(size=limit))
        assert resp["statusCode"] == 200
        invoke.assert_called_once()

    @pytest.mark.parametrize("value", ["abc", "-5", "1", str(200 * 1024 ** 3), "1.5"])
    def test_a_garbled_size_limit_cannot_lift_the_limit(self, value):
        resp, invoke, _, _ = _run(dict(RENDERED), env={"PCL_MAX_INPUT_BYTES": value})
        assert resp["statusCode"] == 500
        invoke.assert_not_called()

    def test_an_unset_size_limit_is_the_configuration_default(self):
        mod = support.load("pclLaunchOptions.py")
        assert mod.max_input_bytes({}) == 17179869184

    def test_the_weights_are_taken_from_the_environment_only(self):
        mod = support.load("pclLaunchOptions.py")
        entry = mod.resolve_weights("fcaf3d_scannet", {"PCL_WEIGHTS_JSON": support.WEIGHTS_JSON})
        assert entry == {"bucket": "weights-bkt", "key": "models/fcaf3d/model.pth",
                         "sha256": support.WEIGHTS_SHA256, "versionId": ""}
        assert mod.resolve_weights("fcaf3d_scannet", {}) is None


@pytest.mark.unit
class TestInputRefusals:
    def test_a_run_with_no_input_file_is_refused_and_reported(self):
        manifest = support.manifest()
        manifest["inputFiles"] = []
        data = support.body()
        resp, invoke, send_failure, _ = _run(dict(RENDERED), manifest_doc=manifest, data=data)
        assert resp["statusCode"] == 500
        invoke.assert_not_called()
        assert send_failure.call_args.kwargs["taskToken"] == "tok-123"

    def test_a_folder_is_refused(self):
        resp, invoke, send_failure, _ = _run(dict(RENDERED), manifest_doc=support.manifest(key="xidM/dir/"))
        assert resp["statusCode"] == 500
        invoke.assert_not_called()
        send_failure.assert_called_once()

    def test_every_refusal_is_within_the_step_functions_limits(self):
        resp, _, send_failure, _ = _run(dict(RENDERED, confidence="x" * 100000))
        sent = send_failure.call_args.kwargs
        assert len(sent["error"]) <= 256 and len(sent["cause"]) <= 32768
