#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""A run with both steps off is refused on the settings that make `main.py` loop.

Upstream `main.py` creates its `VideoToImages` step when the blur filter is on and neither pose prior
is used. With camera reconstruction and splat training both off, that step's branch continues without
advancing the component loop, so the job never ends. The entry point refuses that combination of
settings before it starts `main.py`, whatever the input holds.
"""

import json
import os
from unittest.mock import MagicMock

import pytest

# The defaults of the pinned upstream config.json for the settings the check reads.
_UPSTREAM_DEFAULTS = {
    "RUN_RECON": "True",
    "RUN_TRAIN": "True",
    "FILTER_BLURRY_IMAGES": "True",
    "USE_POSE_PRIOR_TRANSFORM_JSON": "False",
    "USE_POSE_PRIOR_COLMAP_MODEL_FILES": "False",
}


def _settings(container_main, **environ):
    return container_main.loop_settings(environ, _UPSTREAM_DEFAULTS)


@pytest.mark.unit
class TestLoopSettings:
    def test_an_unset_key_takes_the_config_default(self, container_main):
        assert container_main.loop_settings({}, _UPSTREAM_DEFAULTS) == {
            "RUN_RECON": "true",
            "RUN_TRAIN": "true",
            "FILTER_BLURRY_IMAGES": "true",
            "USE_POSE_PRIOR_TRANSFORM_JSON": "false",
            "USE_POSE_PRIOR_COLMAP_MODEL_FILES": "false",
        }

    def test_a_key_the_config_file_lacks_takes_the_pinned_default(self, container_main):
        assert container_main.loop_settings({}, {}) == container_main.loop_settings({}, _UPSTREAM_DEFAULTS)
        assert container_main.loop_settings({}, None)["FILTER_BLURRY_IMAGES"] == "true"

    def test_the_config_file_default_is_used_over_the_pinned_one(self, container_main):
        settings = container_main.loop_settings({}, {"FILTER_BLURRY_IMAGES": "False"})

        assert settings["FILTER_BLURRY_IMAGES"] == "false"

    @pytest.mark.parametrize("value,read", [("False", "false"), (" FALSE ", "false"), ("True", "true"),
                                            ("", ""), ("0", "0")])
    def test_a_set_key_is_lower_cased_and_stripped(self, container_main, value, read):
        assert _settings(container_main, RUN_RECON=value)["RUN_RECON"] == read

    def test_the_pinned_defaults_cover_the_five_settings(self, container_main):
        assert container_main.LOOP_SETTING_DEFAULTS == _UPSTREAM_DEFAULTS


@pytest.mark.unit
class TestBothStepsOffCause:
    def test_both_off_with_the_blur_filter_on_by_default_is_refused(self, container_main):
        cause = container_main.both_steps_off_cause(
            _settings(container_main, RUN_RECON="False", RUN_TRAIN="False"))

        assert "RUN_RECON" in cause and "RUN_TRAIN" in cause and "FILTER_BLURRY_IMAGES" in cause
        assert len(cause) <= container_main.FAILURE_CAUSE_MAX_LENGTH

    @pytest.mark.parametrize("blur", ["True", "true", " TRUE "])
    def test_both_off_with_the_blur_filter_set_on_is_refused(self, container_main, blur):
        cause = container_main.both_steps_off_cause(
            _settings(container_main, RUN_RECON="false", RUN_TRAIN="false", FILTER_BLURRY_IMAGES=blur))

        assert cause is not None

    def test_both_off_with_both_pose_priors_set_off_is_refused(self, container_main):
        cause = container_main.both_steps_off_cause(_settings(
            container_main, RUN_RECON="false", RUN_TRAIN="false",
            USE_POSE_PRIOR_TRANSFORM_JSON="False", USE_POSE_PRIOR_COLMAP_MODEL_FILES="False"))

        assert cause is not None

    @pytest.mark.parametrize("blur", ["False", "false", " FALSE "])
    def test_both_off_with_the_blur_filter_off_is_not(self, container_main, blur):
        assert container_main.both_steps_off_cause(
            _settings(container_main, RUN_RECON="false", RUN_TRAIN="false", FILTER_BLURRY_IMAGES=blur)) is None

    @pytest.mark.parametrize("prior", ["USE_POSE_PRIOR_TRANSFORM_JSON", "USE_POSE_PRIOR_COLMAP_MODEL_FILES"])
    def test_both_off_with_either_pose_prior_on_is_not(self, container_main, prior):
        assert container_main.both_steps_off_cause(
            _settings(container_main, RUN_RECON="false", RUN_TRAIN="false", **{prior: "True"})) is None

    @pytest.mark.parametrize("recon,train", [("True", "True"), ("False", "True"), ("True", "False")])
    def test_a_run_with_either_step_on_is_not(self, container_main, recon, train):
        assert container_main.both_steps_off_cause(
            _settings(container_main, RUN_RECON=recon, RUN_TRAIN=train)) is None

    @pytest.mark.parametrize("unset", ["RUN_RECON", "RUN_TRAIN"])
    def test_a_step_left_at_its_default_is_on(self, container_main, unset):
        environ = {"RUN_RECON": "False", "RUN_TRAIN": "False"}
        del environ[unset]

        assert container_main.both_steps_off_cause(_settings(container_main, **environ)) is None

    # `main.py` compares each setting with the exact words 'true' and 'false' after lower-casing and
    # stripping, so any other value (`1`, `yes`, `0`, `no`, an empty string) matches neither branch the
    # refusal is built on. Such a run is not refused and goes ahead as it does on `development`.
    @pytest.mark.parametrize("key,value", [
        ("FILTER_BLURRY_IMAGES", "1"), ("FILTER_BLURRY_IMAGES", "yes"), ("FILTER_BLURRY_IMAGES", ""),
        ("USE_POSE_PRIOR_TRANSFORM_JSON", "0"), ("USE_POSE_PRIOR_TRANSFORM_JSON", "no"),
        ("USE_POSE_PRIOR_TRANSFORM_JSON", ""),
        ("USE_POSE_PRIOR_COLMAP_MODEL_FILES", "0"), ("USE_POSE_PRIOR_COLMAP_MODEL_FILES", ""),
        ("RUN_RECON", "0"), ("RUN_TRAIN", "no"), ("RUN_TRAIN", ""),
    ])
    def test_a_value_other_than_true_or_false_is_not_refused(self, container_main, key, value):
        environ = {"RUN_RECON": "false", "RUN_TRAIN": "false", key: value}

        assert container_main.both_steps_off_cause(_settings(container_main, **environ)) is None


def _definition(object_key):
    return json.dumps({
        "jobName": "job-1",
        "externalSfnTaskToken": "token-1",
        "stages": [{
            "inputFile": {"bucketName": "assets", "objectKey": object_key, "versionId": ""},
            "outputFiles": {"bucketName": "assets", "objectDir": "out/"},
        }],
    })


@pytest.mark.unit
class TestMainRefusesBeforeMainPyStarts:
    _EXPORTED = tuple(_UPSTREAM_DEFAULTS) + ("MODEL", "NUM_GAUSSIANS", "S3_INPUT", "FILENAME",
                                             "VAMS_INPUT_PARAMETERS", "VAMS_INPUT_METADATA")

    def _run_main(self, container_main, monkeypatch, tmp_path, config, object_key="a1/capture.zip"):
        (tmp_path / "config.json").write_text(json.dumps(dict(_UPSTREAM_DEFAULTS, MODEL="splatfacto")))
        monkeypatch.chdir(tmp_path)
        # Registered with monkeypatch first, so whatever main() exports is removed after the test.
        for key in self._EXPORTED + (container_main.BUCKET_REGIONS_ENV, container_main.INPUT_VERSION_ENV):
            monkeypatch.setenv(key, "")
            os.environ.pop(key)
        monkeypatch.setattr(container_main.sys, "argv", ["__main__.py", _definition(object_key)])
        monkeypatch.setattr(container_main, "resolve_asset_metadata", lambda metadata: {})
        sfn = MagicMock()
        started = []

        def reached_main_py(*args, **kwargs):
            started.append(True)
            raise SystemExit(99)

        monkeypatch.setattr(container_main, "resolve_output_env", reached_main_py)
        # The entry module's manifest_io and vams_s3 are stand-ins shared by the module's tests, so they
        # are replaced whole for the call rather than attribute by attribute.
        manifest_io = MagicMock()
        manifest_io.fetch_metadata.return_value = {}
        manifest_io.fetch_input_configuration.return_value = config
        vams_s3 = MagicMock()
        vams_s3.input_version_missing_cause.return_value = ""
        boto3 = MagicMock()
        boto3.client.return_value = sfn
        monkeypatch.setattr(container_main, "manifest_io", manifest_io)
        monkeypatch.setattr(container_main, "vams_s3", vams_s3)
        monkeypatch.setattr(container_main, "boto3", boto3)
        with pytest.raises(SystemExit) as exit_info:
            container_main.main()
        return exit_info.value.code, sfn, started, vams_s3

    def _assert_refused(self, result):
        code, sfn, started, _ = result
        assert code == 1
        assert started == []
        failure = sfn.send_task_failure.call_args.kwargs
        assert failure["taskToken"] == "token-1"
        assert "RUN_RECON and RUN_TRAIN are both off" in failure["cause"]
        assert "FILTER_BLURRY_IMAGES" in failure["cause"]

    def _assert_started(self, result):
        code, sfn, started, _ = result
        assert code == 99
        assert started == [True]
        sfn.send_task_failure.assert_not_called()

    def test_both_off_with_the_blur_filter_on_by_default_fails(self, container_main, monkeypatch, tmp_path):
        self._assert_refused(self._run_main(
            container_main, monkeypatch, tmp_path, {"RUN_RECON": False, "RUN_TRAIN": False}))

    def test_both_off_with_the_blur_filter_set_on_fails_at_once(self, container_main, monkeypatch, tmp_path):
        self._assert_refused(self._run_main(
            container_main, monkeypatch, tmp_path,
            {"RUN_RECON": False, "RUN_TRAIN": False, "FILTER_BLURRY_IMAGES": True}))

    def test_the_input_plays_no_part_in_the_refusal(self, container_main, monkeypatch, tmp_path):
        result = self._run_main(
            container_main, monkeypatch, tmp_path, {"RUN_RECON": False, "RUN_TRAIN": False},
            object_key="a1/model.tar.gz")

        self._assert_refused(result)
        # The input object is not read to decide.
        result[3].client_for_bucket.assert_not_called()

    def test_both_off_with_the_blur_filter_off_starts(self, container_main, monkeypatch, tmp_path):
        self._assert_started(self._run_main(
            container_main, monkeypatch, tmp_path,
            {"RUN_RECON": False, "RUN_TRAIN": False, "FILTER_BLURRY_IMAGES": False}))

    @pytest.mark.parametrize("prior", ["USE_POSE_PRIOR_TRANSFORM_JSON", "USE_POSE_PRIOR_COLMAP_MODEL_FILES"])
    def test_both_off_with_either_pose_prior_on_starts(self, container_main, monkeypatch, tmp_path, prior):
        self._assert_started(self._run_main(
            container_main, monkeypatch, tmp_path, {"RUN_RECON": False, "RUN_TRAIN": False, prior: True}))

    @pytest.mark.parametrize("config", [{"RUN_RECON": True, "RUN_TRAIN": False},
                                        {"RUN_RECON": False, "RUN_TRAIN": True},
                                        {"RUN_RECON": True, "RUN_TRAIN": True},
                                        {}])
    def test_a_run_with_either_step_on_starts(self, container_main, monkeypatch, tmp_path, config):
        self._assert_started(self._run_main(container_main, monkeypatch, tmp_path, config))
