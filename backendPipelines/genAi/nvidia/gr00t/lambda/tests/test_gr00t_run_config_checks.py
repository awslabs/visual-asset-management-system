#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The launch function refuses a configuration value without its accepted form before the job is queued.

The values the evaluation and training scripts read come from the execute-time input configuration and
from the asset's ``GROOT_*`` metadata. The MERGED value of each is held to its field's form
(``configChecks``, byte-identical to the container's ``config_checks.py``) inside the handler's guarded
region, so a refusal fails the task token with a cause that names the field, and nothing is launched. The
container checks again after it merges the asset's ``gr00t_config.json``.

The refusal tests read the same against a launch function without these checks: there the run launches
and ``assert_rejected`` fails.
"""

import pytest

from test_base_model_allowlist import _Harness, _shipped_template_config

OPTION_TEXT = "--model-path=/mnt/efs/other"


def _cause(sfn):
    return sfn.send_task_failure.call_args.kwargs["cause"]


@pytest.mark.unit
class TestRefusedBeforeLaunch(_Harness):

    def _assert_refused(self, field, asset_metadata=None, config=None):
        response, invoke, sfn = self.run(asset_metadata=asset_metadata or {}, config=config or {})
        self.assert_rejected(response, invoke, sfn)
        cause = _cause(sfn)
        assert field in cause, cause
        assert "--model-path" not in cause and "/mnt/efs" not in cause, cause

    def test_a_modality_key_carrying_an_option(self):
        config = _shipped_template_config("gr00t-evaluate-default")
        config["evalModalityKeys"] = f"single_arm,{OPTION_TEXT}"
        self._assert_refused("evalModalityKeys", config=config)

    def test_a_modality_key_carrying_an_option_in_a_list(self):
        self._assert_refused("evalModalityKeys", config={
            "mode": "evaluate", "evalModalityKeys": ["single_arm", "--save-plot-path=/mnt/efs/x"]})

    @pytest.mark.parametrize("key", ["single_arm=1", "single arm", "arm/left"])
    def test_a_modality_key_with_an_equals_sign_space_or_slash(self, key):
        self._assert_refused("evalModalityKeys", config={"mode": "evaluate", "evalModalityKeys": ["gripper", key]})

    def test_seventeen_modality_keys(self):
        self._assert_refused("evalModalityKeys", config={
            "mode": "evaluate", "evalModalityKeys": [f"arm_{i}" for i in range(17)]})

    def test_an_unknown_data_config_from_the_configuration(self):
        self._assert_refused("dataConfig", config={"mode": "finetune", "dataConfig": "my_configs:MyConfig"})

    def test_an_unknown_data_config_from_asset_metadata(self):
        self._assert_refused("dataConfig", asset_metadata={"GROOT_DATA_CONFIG": "unknown_robot"},
                             config={"mode": "finetune", "datasetPath": "dataset"})

    def test_an_evaluation_number_as_text_with_a_trailing_option(self):
        self._assert_refused("evalSteps", config={"mode": "evaluate", "evalSteps": f"150 {OPTION_TEXT}"})

    def test_a_training_number_from_asset_metadata_with_a_trailing_option(self):
        self._assert_refused("maxSteps", asset_metadata={"GROOT_MAX_STEPS": f"6000 {OPTION_TEXT}"},
                             config={"mode": "finetune"})

    def test_an_embodiment_tag_carrying_an_option(self):
        self._assert_refused("embodimentTag", config={"mode": "evaluate", "embodimentTag": OPTION_TEXT})

    def test_a_learning_rate_that_is_not_a_number(self):
        self._assert_refused("learningRate", config={"mode": "finetune", "learningRate": "fast"})

    def test_the_configuration_value_wins_over_metadata_before_the_check(self):
        """Only the MERGED value is checked: a valid metadata value does not cover an invalid configuration
        value."""
        self._assert_refused("videoBackend", asset_metadata={"GROOT_VIDEO_BACKEND": "torchvision_av"},
                             config={"mode": "finetune", "videoBackend": OPTION_TEXT})


@pytest.mark.unit
class TestOrdinaryRunsStillLaunch(_Harness):

    @pytest.mark.parametrize("template_id", ["gr00t-finetune-default", "gr00t-evaluate-default"])
    def test_the_shipped_templates_launch(self, template_id):
        response, invoke, sfn = self.run(config=_shipped_template_config(template_id))
        self.assert_launched(response, invoke, sfn)

    def test_explicit_modality_keys_are_forwarded_as_they_are(self):
        response, invoke, sfn = self.run(config={"mode": "evaluate", "evalModalityKeys": "single_arm, gripper"})
        self.assert_launched(response, invoke, sfn)
        assert self.merged_config(invoke)["evalModalityKeys"] == "single_arm, gripper"

    def test_a_refused_metadata_value_replaced_by_a_valid_configuration_value_launches(self):
        response, invoke, sfn = self.run(asset_metadata={"GROOT_DATA_CONFIG": "unknown_robot"},
                                         config={"mode": "finetune", "dataConfig": "so100"})
        self.assert_launched(response, invoke, sfn)
        assert self.merged_config(invoke)["dataConfig"] == "so100"

    def test_values_are_forwarded_unparsed(self):
        """The container parses the values; the launch function only checks them."""
        response, invoke, sfn = self.run(config={"mode": "finetune", "maxSteps": "500", "learningRate": "1e-4",
                                                 "tuneLlm": "false"})
        self.assert_launched(response, invoke, sfn)
        merged = self.merged_config(invoke)
        assert (merged["maxSteps"], merged["learningRate"], merged["tuneLlm"]) == ("500", "1e-4", "false")

    def test_an_evaluation_does_not_check_a_training_only_metadata_value(self):
        """The evaluation does not read loraRank, so a standing training value on the asset does not stop it."""
        response, invoke, sfn = self.run(asset_metadata={"GROOT_LORA_RANK": "not a number"},
                                         config=_shipped_template_config("gr00t-evaluate-default"))
        self.assert_launched(response, invoke, sfn)

    def test_a_blank_value_launches_and_leaves_the_container_default(self):
        response, invoke, sfn = self.run(config={"mode": "evaluate", "evalModalityKeys": "", "evalSteps": ""})
        self.assert_launched(response, invoke, sfn)
