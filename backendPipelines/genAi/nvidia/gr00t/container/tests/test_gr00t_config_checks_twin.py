#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""``config_checks``: the rule of each field, and its byte-identical copy in the launch function.

The launch function and the container are separate deployables, so each carries the file
(``lambda/configChecks.py``, ``container/config_checks.py``). Two copies of a check that drift apart leave
one side open, so the copies are compared byte for byte here; propagate an edit with ``cp`` rather than
relaxing this test.

The named values were read from Isaac-GR00T at the commit the image is built from. When the Dockerfile's
``STABLE_COMMIT`` moves, ``test_the_named_values_were_read_at_the_pinned_commit`` fails until
``DATA_CONFIG_MAP``, ``EMBODIMENT_TAG_MAPPING`` and the video readers have been read again at the new
commit and ``NAMED_VALUES_COMMIT`` below is moved with them.
"""

import os
import re
import sys

import pytest

_CONTAINER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _CONTAINER_DIR not in sys.path:
    sys.path.insert(0, _CONTAINER_DIR)

import config_checks as checks  # noqa: E402

_LAMBDA_COPY = os.path.abspath(os.path.join(_CONTAINER_DIR, "..", "lambda", "configChecks.py"))
_CONTAINER_COPY = os.path.join(_CONTAINER_DIR, "config_checks.py")
_DOCKERFILE = os.path.join(_CONTAINER_DIR, "Dockerfile")

# The Isaac-GR00T commit DATA_CONFIGS, EMBODIMENT_TAGS and the video backends were read at.
NAMED_VALUES_COMMIT = "db107f03d165060998df166292578f1d7fb3c79a"

# The launch function reports a refusal as the task failure cause, which Step Functions holds to 256 characters.
TASK_FAILURE_CAUSE_LIMIT = 256


@pytest.mark.unit
class TestTheTwoCopiesAreIdentical:

    def test_the_launch_function_carries_the_same_file(self):
        assert os.path.isfile(_LAMBDA_COPY), f"{_LAMBDA_COPY} is missing"
        with open(_CONTAINER_COPY, "rb") as ours, open(_LAMBDA_COPY, "rb") as theirs:
            assert ours.read() == theirs.read(), (
                "container/config_checks.py and lambda/configChecks.py differ. Copy the edited file over the "
                "other one; both deployables must check the same rules.")

    def test_the_image_copies_the_module(self):
        with open(_DOCKERFILE, encoding="utf-8") as handle:
            copy_lines = [line for line in handle if line.startswith("COPY ") and "/opt/ml/code" in line]
        assert any("config_checks.py" in line.split() for line in copy_lines)

    def test_the_named_values_were_read_at_the_pinned_commit(self):
        with open(_DOCKERFILE, encoding="utf-8") as handle:
            match = re.search(r"^ARG STABLE_COMMIT=([0-9a-f]{40})$", handle.read(), re.MULTILINE)
        assert match, "the Dockerfile no longer pins STABLE_COMMIT"
        assert match.group(1) == NAMED_VALUES_COMMIT, (
            "The image's Isaac-GR00T commit moved. Read DATA_CONFIG_MAP (gr00t/experiment/data_config.py), "
            "EMBODIMENT_TAG_MAPPING (gr00t/data/embodiment_tags.py), the readers of gr00t/utils/video.py and "
            "the video_backend choices of scripts/eval_policy.py at the new commit, update config_checks.py "
            "(both copies) and NAMED_VALUES_COMMIT.")


@pytest.mark.unit
class TestFieldRules:

    @pytest.mark.parametrize("value, expected", [(5, 5), ("5", 5), (" 5 ", 5), (5.0, 5), (0, 0)])
    def test_whole_numbers_accepted(self, value, expected):
        assert checks.whole_number("evalStartTrajectory", value, 0, 10) == expected

    @pytest.mark.parametrize("value", [True, False, "5.0", "1e3", "-1", "+5", "5 6", "0x5", "", None, 11,
                                       float("nan"), float("inf"), [5], "٣"])
    def test_whole_numbers_refused(self, value):
        with pytest.raises(checks.ConfigurationError, match="evalStartTrajectory"):
            checks.whole_number("evalStartTrajectory", value, 0, 10)

    @pytest.mark.parametrize("value, expected", [("1e-4", 1e-4), (0.0001, 1e-4), ("0.05", 0.05), (1, 1.0),
                                                 (".5", 0.5), ("1.", 1.0), (" 2E-3 ", 2e-3)])
    def test_numbers_accepted(self, value, expected):
        assert checks.number("learningRate", value, 0.0, 1.0, False) == pytest.approx(expected)

    @pytest.mark.parametrize("value", [True, "nan", "inf", "1e999", 10 ** 400, "0x10", "1_000", "-0.1", 0,
                                       "0", 1.5, "", "1e-4 --x", [0.1]])
    def test_numbers_refused(self, value):
        with pytest.raises(checks.ConfigurationError, match="learningRate"):
            checks.number("learningRate", value, 0.0, 1.0, False)

    def test_a_single_allowed_whole_number_is_named_as_that_number(self):
        assert checks.whole_number("numGpus", "1", 1, 1) == 1
        with pytest.raises(checks.ConfigurationError) as refused:
            checks.whole_number("numGpus", 2, 1, 1)
        assert str(refused.value) == "Gr00t numGpus must be 1."

    @pytest.mark.parametrize("value", [1, "1", " 1 ", 1.0])
    def test_the_one_gpu_a_job_reserves_is_accepted(self, value):
        assert checks.check_run_config({"numGpus": value}, "finetune") == {"numGpus": 1}

    @pytest.mark.parametrize("value", [2, "2", 8, "8", 0])
    def test_more_gpus_than_a_job_reserves_are_refused(self, value):
        with pytest.raises(checks.ConfigurationError, match="numGpus must be 1"):
            checks.check_run_config({"numGpus": value}, "finetune")

    def test_a_lowest_that_is_included_accepts_it(self):
        assert checks.number("weightDecay", "0", 0.0, 1.0, True) == 0.0

    @pytest.mark.parametrize("value, expected", [(True, True), (False, False), ("true", True), (" FALSE ", False)])
    def test_flags_accepted(self, value, expected):
        assert checks.flag("tuneLlm", value) is expected

    @pytest.mark.parametrize("value", ["yes", "1", 1, 0, "", None, "true --x"])
    def test_flags_refused(self, value):
        with pytest.raises(checks.ConfigurationError, match="tuneLlm"):
            checks.flag("tuneLlm", value)

    @pytest.mark.parametrize("value, expected", [
        ("single_arm,gripper", ["single_arm", "gripper"]),
        (["single_arm", " gripper "], ["single_arm", "gripper"]),
        ("a,,b,", ["a", "b"]),
        ("", []),
        ([], []),
        (None, []),
        (["eef.position", "_x1"], ["eef.position", "_x1"]),
    ])
    def test_modality_keys_accepted(self, value, expected):
        assert checks.modality_keys("evalModalityKeys", value) == expected

    @pytest.mark.parametrize("value", ["a,--b", ["a", "-b"], "a=b", "a b", "a/b", ".a", "a,a", "a" * 65, [1],
                                       ",".join(f"k{i}" for i in range(17)), {"a": 1}, 3])
    def test_modality_keys_refused(self, value):
        with pytest.raises(checks.ConfigurationError, match="evalModalityKeys"):
            checks.modality_keys("evalModalityKeys", value)

    @pytest.mark.parametrize("value", ["so100_dualcam", " so100 ", "agibot_genie1"])
    def test_named_values_accepted(self, value):
        assert checks.named_value("dataConfig", value, checks.DATA_CONFIGS) == value.strip()

    @pytest.mark.parametrize("value", ["SO100_DUALCAM", "mod:Cls", "agibot_genie1_dualcam", "", None, 1])
    def test_named_values_refused(self, value):
        with pytest.raises(checks.ConfigurationError, match="dataConfig"):
            checks.named_value("dataConfig", value, checks.DATA_CONFIGS)

    def test_no_named_value_or_key_can_start_with_a_dash(self):
        for name in checks.DATA_CONFIGS + checks.EMBODIMENT_TAGS + checks.VIDEO_BACKENDS:
            assert not name.startswith("-")
        assert not checks.MODALITY_KEY.fullmatch("-x")


@pytest.mark.unit
class TestCheckRunConfig:

    def test_each_mode_checks_only_the_fields_its_script_reads(self):
        assert checks.check_run_config({"loraRank": "x", "evalSteps": "7"}, "evaluate") == {"evalSteps": 7}
        assert checks.check_run_config({"evalSteps": "x", "loraRank": "8"}, "finetune") == {"loraRank": 8}

    def test_blank_fields_are_left_out(self):
        assert checks.check_run_config({"maxSteps": "", "dataConfig": "  ", "tuneLlm": None}, "finetune") == {}
        assert checks.check_run_config({"evalModalityKeys": ",,"}, "evaluate") == {}

    def test_the_evaluation_accepts_two_video_readers_and_training_three(self):
        with pytest.raises(checks.ConfigurationError, match="videoBackend"):
            checks.check_run_config({"videoBackend": "opencv"}, "evaluate")
        assert checks.check_run_config({"videoBackend": "opencv"}, "finetune") == {"videoBackend": "opencv"}

    def test_an_unknown_mode_is_refused(self):
        with pytest.raises(checks.ConfigurationError, match="mode"):
            checks.check_run_config({}, "train")

    def test_every_message_names_its_field_and_fits_the_task_failure_cause(self):
        cases = [("dataConfig", "x"), ("embodimentTag", "x"), ("videoBackend", "x"), ("evalModalityKeys", "-x")]
        cases += [(field, "x") for field in checks.EVALUATION_WHOLE_NUMBERS]
        evaluation_fields = {field for field, _ in cases}
        cases += [(field, "x") for field in checks.FINETUNE_WHOLE_NUMBERS]
        cases += [(field, "x") for field in checks.FINETUNE_NUMBERS]
        cases += [(field, "x") for field in checks.FINETUNE_FLAGS]
        for field, value in cases:
            mode = "evaluate" if field in evaluation_fields else "finetune"
            with pytest.raises(checks.ConfigurationError) as refused:
                checks.check_run_config({field: value}, mode)
            message = str(refused.value)
            assert message.startswith(f"Gr00t {field} "), message
            assert len(message) <= TASK_FAILURE_CAUSE_LIMIT, (field, len(message))
