#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The evaluation and training commands carry configuration values only in their accepted form.

``run_evaluation`` turns ``evalModalityKeys``, ``dataConfig``, ``embodimentTag``, ``videoBackend`` and the
evaluation numbers into arguments of the upstream evaluation script, which reads an argument that starts
with ``--`` as an option of its own wherever it appears. ``run_training`` turns the training values into the
environment the fine-tune script parses, and its ``dataConfig`` names the data configuration the script
loads. Each value can come from the template configuration, asset metadata or the asset's own
``gr00t_config.json``, so each is held to its field's form (``config_checks``) before the command is built,
and ``main()`` checks the merged configuration before the checkpoint download.

These tests drive the real builders and ``main()`` and catch only ``ValueError``, the base of the checks'
own error, so they read the same against code that has no such checks: there a refused value reaches the
command and the test fails. Each group of refusals has a control showing an ordinary run still builds the
same command.
"""

import json
import os
import sys
from unittest.mock import patch

import pytest

_CONTAINER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _CONTAINER_DIR not in sys.path:
    sys.path.insert(0, _CONTAINER_DIR)

import evaluation  # noqa: E402
import inference  # noqa: E402
from test_base_model_allowlist import _shipped_template_config, container  # noqa: E402

# The options the evaluation command may carry. Any other '--' element is a value read as an option.
EVALUATION_OPTIONS = {
    "--model-path", "--dataset-path", "--data-config", "--embodiment-tag", "--video-backend",
    "--trajs", "--steps", "--start-traj", "--modality-keys", "--plot", "--save_plot_path",
}
OPTION_TEXT = "--model-path=/mnt/efs/other"


def _dataset(tmp_path, action_groups=("single_arm", "gripper")):
    dataset = tmp_path / "dataset"
    (dataset / "meta").mkdir(parents=True)
    action = {group: {"start": i, "end": i + 1} for i, group in enumerate(action_groups)}
    (dataset / "meta" / "modality.json").write_text(json.dumps({"action": action}), encoding="utf-8")
    return dataset


def _evaluate(tmp_path, config, action_groups=("single_arm", "gripper")):
    """Run ``run_evaluation`` with the child process stubbed. Returns (argv or None, the stub's calls)."""
    dataset = _dataset(tmp_path, action_groups)
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    calls = []

    def _fake_streaming(cmd, env, cwd=None, echo=None):
        calls.append(cmd)
        return 0, "Average MSE across all trajs: 0.01\n"

    with patch.object(evaluation, "_run_streaming", side_effect=_fake_streaming), \
            patch.object(evaluation, "log_hardware_context", return_value={}):
        evaluation.run_evaluation(config, str(tmp_path / "ckpt"), str(dataset), str(out),
                                  str(tmp_path / "hf"))
    return calls[0], calls


def _refused_evaluation(tmp_path, config, field, action_groups=("single_arm", "gripper")):
    """Assert ``config`` is refused before the evaluation script starts, naming ``field`` and not echoing
    the value."""
    calls = []
    with patch.object(evaluation, "_run_streaming",
                      side_effect=lambda cmd, *a, **k: calls.append(cmd) or (0, "MSE: 0.1\n")), \
            patch.object(evaluation, "log_hardware_context", return_value={}):
        dataset = _dataset(tmp_path, action_groups)
        out = tmp_path / "out"
        out.mkdir(exist_ok=True)
        with pytest.raises(ValueError) as refused:
            evaluation.run_evaluation(config, str(tmp_path / "ckpt"), str(dataset), str(out),
                                      str(tmp_path / "hf"))
    assert calls == [], f"the evaluation script was started with {calls}"
    message = str(refused.value)
    assert field in message
    assert "--model-path" not in message and "/mnt/efs" not in message, message
    return message


def _flag_values(cmd, flag):
    return [cmd[i + 1] for i, part in enumerate(cmd) if part == flag and i + 1 < len(cmd)]


def _options(cmd):
    return {part for part in cmd if part.startswith("-") and part not in ("-u",)}


# ============================ evaluation: refused values ============================

@pytest.mark.unit
class TestEvaluationRefusesModalityKeysThatAreNotPlainNames:

    def test_a_key_carrying_an_option_in_a_comma_string(self, tmp_path):
        _refused_evaluation(tmp_path, {"evalModalityKeys": f"single_arm,{OPTION_TEXT}"}, "evalModalityKeys")

    def test_a_key_carrying_an_option_in_a_list(self, tmp_path):
        _refused_evaluation(
            tmp_path, {"evalModalityKeys": ["single_arm", "--save-plot-path=/mnt/efs/x"]}, "evalModalityKeys")

    @pytest.mark.parametrize("key", [
        "single_arm=1",       # '='
        "single arm",         # a space
        "arm/left",           # '/'
        "-single_arm",        # a leading '-'
        ".single_arm",        # a leading '.'
        "a" * 65,             # longer than 64
        "single\narm",        # a line break inside the name
    ])
    def test_a_key_that_is_not_a_plain_name(self, tmp_path, key):
        _refused_evaluation(tmp_path, {"evalModalityKeys": ["gripper", key]}, "evalModalityKeys")

    def test_seventeen_keys(self, tmp_path):
        keys = ",".join(f"arm_{i}" for i in range(17))
        _refused_evaluation(tmp_path, {"evalModalityKeys": keys}, "evalModalityKeys")

    def test_a_key_listed_twice(self, tmp_path):
        _refused_evaluation(tmp_path, {"evalModalityKeys": "single_arm,gripper,single_arm"}, "evalModalityKeys")

    @pytest.mark.parametrize("value", [[5], [["single_arm"]], {"single_arm": 1}, 7])
    def test_a_value_that_is_not_names(self, tmp_path, value):
        _refused_evaluation(tmp_path, {"evalModalityKeys": value}, "evalModalityKeys")

    def test_the_datasets_own_action_group_names_are_held_to_the_same_form(self, tmp_path):
        """With no explicit value the keys come from the dataset's meta/modality.json, which is asset content
        as well."""
        _refused_evaluation(tmp_path, {}, "modality.json", action_groups=("single_arm", OPTION_TEXT))


@pytest.mark.unit
class TestEvaluationRefusesOtherValues:

    @pytest.mark.parametrize("value", ["my_configs:MyConfig", "gr00t.experiment.data_config:So100DataConfig",
                                       "unknown_robot", OPTION_TEXT, "so100_dualcam " + OPTION_TEXT, 3])
    def test_a_data_config_that_is_not_a_named_one(self, tmp_path, value):
        _refused_evaluation(tmp_path, {"dataConfig": value}, "dataConfig")

    @pytest.mark.parametrize("value", [OPTION_TEXT, "custom_robot", "GR1"])
    def test_an_embodiment_tag_that_is_not_a_known_one(self, tmp_path, value):
        _refused_evaluation(tmp_path, {"embodimentTag": value}, "embodimentTag")

    @pytest.mark.parametrize("value", [OPTION_TEXT, "opencv", "ffmpeg"])
    def test_a_video_backend_the_evaluation_script_does_not_accept(self, tmp_path, value):
        _refused_evaluation(tmp_path, {"videoBackend": value}, "videoBackend")

    @pytest.mark.parametrize("field, value", [
        ("evalSteps", "150 " + OPTION_TEXT),       # a number as text with a trailing option
        ("evalSteps", OPTION_TEXT),
        ("evalTrajectories", "5 --trajs=500"),
        ("evalTrajectories", True),
        ("evalTrajectories", 0),
        ("evalTrajectories", 10_001),
        ("evalTrajectories", "2.5"),
        ("evalStartTrajectory", "-1"),
        ("evalStartTrajectory", -1),
    ])
    def test_a_number_that_is_not_a_whole_number_within_bounds(self, tmp_path, field, value):
        _refused_evaluation(tmp_path, {field: value}, field)


# ============================ evaluation: the command still builds ============================

@pytest.mark.unit
class TestEvaluationCommandStillBuilds:

    def test_the_default_run_derives_the_keys_and_carries_only_known_options(self, tmp_path):
        cmd, _ = _evaluate(tmp_path, {})
        assert _flag_values(cmd, "--modality-keys") == ["single_arm", "gripper"]
        assert _flag_values(cmd, "--data-config") == ["so100_dualcam"]
        assert _flag_values(cmd, "--embodiment-tag") == ["new_embodiment"]
        assert _flag_values(cmd, "--video-backend") == ["torchvision_av"]
        assert _flag_values(cmd, "--trajs") == ["5"]
        assert _flag_values(cmd, "--steps") == ["150"]
        assert _flag_values(cmd, "--start-traj") == ["0"]
        assert _options(cmd) <= EVALUATION_OPTIONS

    @pytest.mark.parametrize("value", [["single_arm", "gripper"], "single_arm, gripper", " single_arm,gripper, "])
    def test_an_explicit_key_list_is_passed_in_order(self, tmp_path, value):
        cmd, _ = _evaluate(tmp_path, {"evalModalityKeys": value})
        assert _flag_values(cmd, "--modality-keys") == ["single_arm", "gripper"]

    def test_sixteen_keys_with_dots_and_digits_are_accepted(self, tmp_path):
        keys = [f"arm.{i}_x" for i in range(16)]
        cmd, _ = _evaluate(tmp_path, {"evalModalityKeys": keys}, action_groups=keys)
        assert _flag_values(cmd, "--modality-keys") == keys

    def test_the_shipped_evaluation_template_builds_its_command(self, tmp_path):
        config = _shipped_template_config("gr00t-evaluate-default")
        cmd, _ = _evaluate(tmp_path, config)
        assert _flag_values(cmd, "--data-config") == ["so100_dualcam"]
        assert _flag_values(cmd, "--trajs") == ["5"]
        assert _flag_values(cmd, "--steps") == ["150"]
        assert _options(cmd) <= EVALUATION_OPTIONS

    @pytest.mark.parametrize("value, expected", [("7", "7"), (7, "7"), (7.0, "7"), (" 7 ", "7")])
    def test_whole_numbers_reach_the_command_as_digits(self, tmp_path, value, expected):
        cmd, _ = _evaluate(tmp_path, {"evalTrajectories": value, "evalSteps": value, "evalStartTrajectory": value})
        assert _flag_values(cmd, "--trajs") == [expected]
        assert _flag_values(cmd, "--steps") == [expected]
        assert _flag_values(cmd, "--start-traj") == [expected]

    @pytest.mark.parametrize("data_config, tag, backend", [
        ("fourier_gr1_arms_only", "gr1", "decord"),
        ("oxe_droid", "oxe_droid", "torchvision_av"),
        ("agibot_genie1", "agibot_genie1", "decord"),
    ])
    def test_named_values_are_passed_through(self, tmp_path, data_config, tag, backend):
        cmd, _ = _evaluate(tmp_path, {"dataConfig": data_config, "embodimentTag": tag, "videoBackend": backend})
        assert _flag_values(cmd, "--data-config") == [data_config]
        assert _flag_values(cmd, "--embodiment-tag") == [tag]
        assert _flag_values(cmd, "--video-backend") == [backend]

    def test_blank_values_leave_the_defaults(self, tmp_path):
        cmd, _ = _evaluate(tmp_path, {"evalSteps": "", "dataConfig": "  ", "evalModalityKeys": ""})
        assert _flag_values(cmd, "--steps") == ["150"]
        assert _flag_values(cmd, "--data-config") == ["so100_dualcam"]
        assert _flag_values(cmd, "--modality-keys") == ["single_arm", "gripper"]

    def test_a_training_only_value_does_not_stop_an_evaluation(self, tmp_path):
        """The evaluation does not read loraRank; a value it does not use is left alone."""
        cmd, _ = _evaluate(tmp_path, {"loraRank": "not used here"})
        assert _flag_values(cmd, "--trajs") == ["5"]

    def test_named_values_reach_the_command_and_the_metrics_in_their_checked_form(self, tmp_path):
        """The check accepts a named value with surrounding whitespace; the command and the metrics file carry the
        checked name, never the value as it was configured."""
        cmd, _ = _evaluate(tmp_path, {"dataConfig": " so100 ", "embodimentTag": "\tgr1 ", "videoBackend": " decord\n"})
        assert _flag_values(cmd, "--data-config") == ["so100"]
        assert _flag_values(cmd, "--embodiment-tag") == ["gr1"]
        assert _flag_values(cmd, "--video-backend") == ["decord"]
        metrics = json.loads((tmp_path / "out" / "gr00tEvalMetrics.json").read_text(encoding="utf-8"))
        assert (metrics["dataConfig"], metrics["embodimentTag"]) == ("so100", "gr1")


# ============================ training ============================

def _train(tmp_path, config):
    """Run ``run_training`` with the child process stubbed. Returns (argv, env) of the training script."""
    captured = {}

    def _fake_streaming(cmd, env=None, cwd=None):
        captured["cmd"], captured["env"] = cmd, env
        return 0, ""

    with patch.object(inference, "_run_streaming", side_effect=_fake_streaming):
        inference.run_training(config, str(tmp_path / "dataset"), str(tmp_path / "out"), str(tmp_path / "hf"))
    return captured["cmd"], captured["env"]


def _refused_training(tmp_path, config, field):
    """Assert ``config`` is refused before the training script starts, naming ``field``."""
    calls = []
    with patch.object(inference, "_run_streaming",
                      side_effect=lambda cmd, *a, **k: calls.append(cmd) or (0, "")):
        with pytest.raises(ValueError) as refused:
            inference.run_training(config, str(tmp_path / "dataset"), str(tmp_path / "out"),
                                   str(tmp_path / "hf"))
    assert calls == [], f"the training script was started with {calls}"
    assert field in str(refused.value)
    assert "--" not in str(refused.value), "the refusal must not echo the value"


@pytest.mark.unit
class TestTrainingRefusesMalformedValues:

    @pytest.mark.parametrize("field, value", [
        ("dataConfig", "my_configs:MyConfig"),
        ("dataConfig", "agibot_genie1_dualcam"),
        ("embodimentTag", "custom_robot"),
        ("videoBackend", "ffmpeg"),
        ("maxSteps", "6000 --max-steps=1"),
        ("maxSteps", 0),
        ("saveSteps", "every"),
        ("batchSize", "0"),
        ("batchSize", 2048),
        ("numGpus", "1 --nnodes=2"),
        ("numGpus", 0),
        ("numGpus", 2),
        ("numGpus", "8"),
        ("loraRank", -1),
        ("loraAlpha", "sixteen"),
        ("learningRate", "fast"),
        ("learningRate", "0"),
        ("learningRate", "nan"),
        ("learningRate", "1e999"),
        ("weightDecay", "-1e-5"),
        ("warmupRatio", "1.5"),
        ("loraDropout", True),
        ("tuneLlm", "yes"),
        ("tuneProjector", 1),
    ])
    def test_the_value_is_refused_before_training_starts(self, tmp_path, field, value):
        _refused_training(tmp_path, {field: value}, field)


@pytest.mark.unit
class TestTrainingCommandStillBuilds:

    def test_the_shipped_fine_tune_template_sets_the_same_environment(self, tmp_path):
        cmd, env = _train(tmp_path, _shipped_template_config("gr00t-finetune-default"))
        assert cmd == ["python", "-u", inference.FINETUNE_SCRIPT]
        assert env["DATA_CONFIG"] == "so100_dualcam"
        assert env["MAX_STEPS"] == "6000"
        assert env["BATCH_SIZE"] == "32"
        assert env["SAVE_STEPS"] == "2000"
        assert env["NUM_GPUS"] == "1"
        assert env["LORA_RANK"] == "0"
        assert env["LORA_ALPHA"] == "16"
        assert float(env["LEARNING_RATE"]) == pytest.approx(1e-4)
        assert float(env["WEIGHT_DECAY"]) == pytest.approx(1e-5)
        assert float(env["WARMUP_RATIO"]) == pytest.approx(0.05)
        assert float(env["LORA_DROPOUT"]) == pytest.approx(0.1)
        assert (env["TUNE_LLM"], env["TUNE_VISUAL"], env["TUNE_PROJECTOR"], env["TUNE_DIFFUSION_MODEL"]) == (
            "false", "false", "true", "true")
        assert env["EMBODIMENT_TAG"] == "new_embodiment"
        assert env["VIDEO_BACKEND"] == "torchvision_av"

    def test_the_container_defaults_build_the_same_environment(self, tmp_path):
        _, from_defaults = _train(tmp_path, dict(container.DEFAULTS))
        _, from_template = _train(tmp_path, _shipped_template_config("gr00t-finetune-default"))
        keys = ("DATA_CONFIG", "MAX_STEPS", "BATCH_SIZE", "LEARNING_RATE", "WEIGHT_DECAY", "WARMUP_RATIO",
                "SAVE_STEPS", "NUM_GPUS", "LORA_RANK", "LORA_ALPHA", "LORA_DROPOUT", "TUNE_LLM", "TUNE_VISUAL",
                "TUNE_PROJECTOR", "TUNE_DIFFUSION_MODEL", "EMBODIMENT_TAG", "VIDEO_BACKEND")
        assert {k: from_defaults[k] for k in keys} == {k: from_template[k] for k in keys}

    def test_json_numbers_and_booleans_are_accepted(self, tmp_path):
        _, env = _train(tmp_path, {"maxSteps": 1000, "saveSteps": 500.0, "loraRank": 32, "loraAlpha": 64,
                                   "learningRate": 0.0002, "tuneLlm": True, "tuneDiffusionModel": "FALSE"})
        assert (env["MAX_STEPS"], env["SAVE_STEPS"], env["LORA_RANK"], env["LORA_ALPHA"]) == (
            "1000", "500", "32", "64")
        assert float(env["LEARNING_RATE"]) == pytest.approx(2e-4)
        assert (env["TUNE_LLM"], env["TUNE_DIFFUSION_MODEL"]) == ("true", "false")

    @pytest.mark.parametrize("backend", ["torchvision_av", "decord", "opencv"])
    def test_every_video_reader_the_training_data_loader_has_is_accepted(self, tmp_path, backend):
        _, env = _train(tmp_path, {"videoBackend": backend})
        assert env["VIDEO_BACKEND"] == backend

    def test_an_evaluation_only_value_does_not_stop_training(self, tmp_path):
        cmd, _ = _train(tmp_path, {"evalSteps": "not used here"})
        assert cmd == ["python", "-u", inference.FINETUNE_SCRIPT]

    def test_named_values_reach_the_environment_in_their_checked_form(self, tmp_path):
        """The check accepts a named value with surrounding whitespace; the training script receives the checked
        name, never the value as it was configured."""
        _, env = _train(tmp_path, {"dataConfig": " so100 ", "embodimentTag": "\tgr1 ", "videoBackend": " decord\n"})
        assert (env["DATA_CONFIG"], env["EMBODIMENT_TAG"], env["VIDEO_BACKEND"]) == ("so100", "gr1", "decord")


# ============================ main(): refused before the checkpoint download ============================

def _prepare_main(monkeypatch, tmp_path, mode, asset_file_config):
    """Stage a full ``main()`` run with AWS and GPU work stubbed out. Returns the record of what it did."""
    input_dir = tmp_path / "input"
    (input_dir / "dataset").mkdir(parents=True)
    (input_dir / "gr00t_config.json").write_text(json.dumps(asset_file_config), encoding="utf-8")
    calls = {"checkpoint": [], "evaluation": [], "training": [], "uploads": []}

    def _write_output(kind, kwargs):
        container.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        (container.OUTPUT_DIR / f"{kind}.json").write_text("{}", encoding="utf-8")
        calls[kind].append(kwargs)

    monkeypatch.setattr(container, "INPUT_DIR", input_dir)
    monkeypatch.setattr(container, "OUTPUT_DIR", tmp_path / "output")
    monkeypatch.setenv("S3_MODEL_BUCKET", "model-cache-bucket")
    monkeypatch.setattr(container, "load_pipeline_definition", lambda: {
        "inputS3AssetPath": "s3://abkt/xidM/",
        "outputS3AssetFilesPath": "s3://abkt/pipelines/p1/MJOB/output/E1/files/",
        "assetId": "xidM",
        "databaseId": "dbM",
        "gr00tConfig": "{}",
        "mode": mode,
        "inputManifestS3Location": "s3://abkt/pipelines/E1/manifest.json",
        "inputAssetRootBucket": "abkt",
        "inputAssetRootS3Key": "xidM/",
    })
    monkeypatch.setattr(container.manifest_io, "_get_json", lambda location: {
        "assetNestedLocations": [{"bucket": "abkt", "assetRootS3Key": "xidM/", "locations": []}]})
    monkeypatch.setattr(container.manifest_io, "fetch_input_configuration", lambda *a, **k: {})
    monkeypatch.setattr(container, "ensure_models_cached", lambda **kwargs: None)
    monkeypatch.setattr(container, "download_asset_from_s3", lambda *a, **k: None)
    monkeypatch.setattr(container, "backup_cache_to_s3", lambda **kwargs: None)
    monkeypatch.setattr(container, "resolve_checkpoint_folder", lambda *a, **k: "gr00tOutput_x")
    monkeypatch.setattr(container, "download_checkpoint_from_s3",
                        lambda *a, **k: calls["checkpoint"].append(a) or str(tmp_path / "ckpt"))
    monkeypatch.setattr(container, "run_evaluation",
                        lambda **kwargs: _write_output("evaluation", kwargs) or {"averageMse": 0.1})
    monkeypatch.setattr(container, "run_training", lambda **kwargs: _write_output("training", kwargs))
    monkeypatch.setattr(container, "upload_output_to_s3",
                        lambda *a, **k: calls["uploads"].append(a) or "s3://out/")
    return calls


@pytest.mark.unit
class TestMainRefusesBeforeTheWorkStarts:

    def test_an_evaluation_is_refused_before_the_checkpoint_download(self, monkeypatch, tmp_path):
        calls = _prepare_main(monkeypatch, tmp_path, "evaluate",
                              {"evalModalityKeys": f"single_arm,{OPTION_TEXT}"})
        with pytest.raises(ValueError, match="evalModalityKeys"):
            container.main()
        assert calls["checkpoint"] == [] and calls["evaluation"] == [] and calls["uploads"] == []

    def test_a_fine_tune_is_refused_before_training(self, monkeypatch, tmp_path):
        calls = _prepare_main(monkeypatch, tmp_path, "finetune", {"dataConfig": "my_configs:MyConfig"})
        with pytest.raises(ValueError, match="dataConfig"):
            container.main()
        assert calls["training"] == [] and calls["uploads"] == []

    @pytest.mark.parametrize("num_gpus", [2, "8"])
    def test_more_gpus_than_the_job_reserves_are_refused_before_training(self, monkeypatch, tmp_path, num_gpus):
        # The launch function cannot see the asset's gr00t_config.json, so this is the only check of its numGpus.
        calls = _prepare_main(monkeypatch, tmp_path, "finetune", {"numGpus": num_gpus})
        with pytest.raises(ValueError, match="Gr00t numGpus must be 1[.]"):
            container.main()
        assert calls["training"] == [] and calls["uploads"] == []

    @pytest.mark.parametrize("num_gpus", [1, "1"])
    def test_the_one_gpu_the_job_reserves_still_trains(self, monkeypatch, tmp_path, num_gpus):
        calls = _prepare_main(monkeypatch, tmp_path, "finetune", {"numGpus": num_gpus})
        container.main()
        assert len(calls["training"]) == 1 and len(calls["uploads"]) == 1

    def test_an_ordinary_evaluation_still_runs(self, monkeypatch, tmp_path):
        calls = _prepare_main(monkeypatch, tmp_path, "evaluate", {"evalModalityKeys": "single_arm,gripper"})
        container.main()
        assert len(calls["checkpoint"]) == 1 and len(calls["evaluation"]) == 1 and len(calls["uploads"]) == 1

    def test_an_ordinary_fine_tune_still_runs(self, monkeypatch, tmp_path):
        calls = _prepare_main(monkeypatch, tmp_path, "finetune", {"maxSteps": 10})
        container.main()
        assert len(calls["training"]) == 1 and len(calls["uploads"]) == 1
