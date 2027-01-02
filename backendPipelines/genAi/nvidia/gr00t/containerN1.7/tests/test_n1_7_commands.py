#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The upstream command lines the GR00T N1.7 container runs, the metric it reads back, and the checkpoint check.

The option names are the fields of gr00t/configs/finetune_config.py and gr00t/eval/open_loop_eval.py's ArgsConfig
at the image's commit, as tyro exposes them (`--help` of both scripts in the built image lists every option used
here). The log lines parse_mse reads are the ones open_loop_eval.py writes with the logging module.
"""

import importlib.util
import json
import os
import sys

import pytest

import evaluation
import inference
import n1_7_config

_CONTAINER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class _Log:
    def info(self, message):
        pass


def _config(**extra):
    config = dict(n1_7_config.DEFAULTS, modalityConfig="so100")
    config.update(extra)
    return n1_7_config.normalize(config, _Log())


def _option(cmd, name):
    return cmd[cmd.index(name) + 1]


@pytest.mark.unit
class TestFinetuneCommand:
    def test_the_default_run_is_upstreams_single_gpu_example(self):
        cmd = inference.build_finetune_command(_config(), "/tmp/input/dataset", "/tmp/output")
        assert cmd[:3] == ["python", "-u", "gr00t/experiment/launch_finetune.py"]
        assert _option(cmd, "--base-model-path") == "nvidia/GR00T-N1.7-3B"
        assert _option(cmd, "--dataset-path") == "/tmp/input/dataset"
        assert _option(cmd, "--embodiment-tag") == "new_embodiment"
        assert _option(cmd, "--modality-config-path") == "/workspace/examples/SO100/so100_config.py"
        assert _option(cmd, "--num-gpus") == "1"
        assert _option(cmd, "--output-dir") == "/tmp/output"
        assert _option(cmd, "--max-steps") == "2000"
        assert _option(cmd, "--global-batch-size") == "32"
        assert _option(cmd, "--save-steps") == "1000"
        assert _option(cmd, "--dataloader-num-workers") == "4"
        assert "--no-tune-llm" in cmd and "--no-tune-visual" in cmd
        assert "--tune-projector" in cmd and "--tune-diffusion-model" in cmd

    def test_a_registered_tag_passes_no_modality_config(self):
        cmd = inference.build_finetune_command(
            _config(embodimentTag="LIBERO_PANDA", modalityConfig=""), "/d", "/o")
        assert "--modality-config-path" not in cmd
        assert _option(cmd, "--embodiment-tag") == "libero_sim"

    def test_an_unset_optional_option_is_not_passed(self):
        cmd = inference.build_finetune_command(_config(), "/d", "/o")
        assert "--num-shards-per-epoch" not in cmd
        cmd = inference.build_finetune_command(_config(numShardsPerEpoch="200"), "/d", "/o")
        assert _option(cmd, "--num-shards-per-epoch") == "200"

    def test_every_element_is_a_string_so_no_shell_is_involved(self):
        cmd = inference.build_finetune_command(_config(tuneLlm="true"), "/d", "/o")
        assert all(isinstance(part, str) for part in cmd)
        assert "--tune-llm" in cmd


@pytest.mark.unit
class TestEvalCommand:
    def test_trajectories_and_horizon(self):
        config = _config(evalTrajectories="3", evalStartTrajectory="2", evalSteps="100", executionHorizon="8")
        cmd = evaluation.build_eval_command(config, "/tmp/checkpoint", "/tmp/input/dataset")
        assert cmd[:3] == ["python", "-u", "gr00t/eval/open_loop_eval.py"]
        assert _option(cmd, "--model-path") == "/tmp/checkpoint"
        ids = cmd[cmd.index("--traj-ids") + 1:]
        assert ids[:3] == ["2", "3", "4"]
        assert _option(cmd, "--steps") == "100"
        assert _option(cmd, "--execution-horizon") == "8"
        assert "--save-plot-path" not in cmd

    def test_modality_keys_are_passed_when_set(self):
        config = _config(evalModalityKeys="single_arm, gripper")
        cmd = evaluation.build_eval_command(config, "/c", "/d")
        assert cmd[cmd.index("--modality-keys") + 1:] == ["single_arm", "gripper"]


# Lines as open_loop_eval.py logs them through logging.basicConfig(level=INFO) at the image's commit.
_UPSTREAM_LOG = """INFO:root:Using 150 steps (requested: 150, trajectory length: 812)
INFO:root:inferencing at step: 0
INFO:root:Unnormalized Action MSE across single traj: 4.512
INFO:root:Unnormalized Action MAE across single traj: 1.203
INFO:root:MSE for trajectory 0: 4.512, MAE: 1.203
INFO:root:MSE for trajectory 1: 2.0e-01, MAE: 0.31
INFO:root:Average MSE across all trajs: 2.356
INFO:root:Average MAE across all trajs: 0.7565
INFO:root:Done"""


@pytest.mark.unit
class TestParseMse:
    def test_reads_each_trajectory_once_and_the_upstream_average(self):
        metrics = evaluation.parse_mse(_UPSTREAM_LOG)
        assert metrics["trajectoryIds"] == [0, 1]
        assert metrics["perTrajectoryMse"] == [4.512, 0.2]
        assert metrics["averageMse"] == 2.356
        assert metrics["averageMae"] == 0.7565

    def test_a_repeated_line_is_not_a_second_value(self):
        metrics = evaluation.parse_mse(_UPSTREAM_LOG + "\nINFO:root:MSE for trajectory 1: 9.9, MAE: 9.9")
        assert metrics["perTrajectoryMse"] == [4.512, 0.2]

    def test_no_metric_is_none_not_a_guess(self):
        assert evaluation.parse_mse("INFO:root:No valid trajectories were evaluated.")["averageMse"] is None


@pytest.mark.unit
class TestCheckpointModel:
    def _checkpoint(self, tmp_path, model_type):
        (tmp_path / "config.json").write_text(json.dumps({"model_type": model_type}), encoding="utf-8")
        return str(tmp_path)

    def test_an_n1_7_checkpoint_is_accepted(self, tmp_path):
        assert evaluation.require_n1_7_checkpoint(self._checkpoint(tmp_path, "Gr00tN1d7")) == "Gr00tN1d7"

    def test_an_n1_5_checkpoint_is_refused_with_the_migration_step(self, tmp_path):
        with pytest.raises(RuntimeError, match="GR00T N1.5 model.*Fine-tune GR00T N1.7 on the dataset again"):
            evaluation.require_n1_7_checkpoint(self._checkpoint(tmp_path, "gr00t_n1_5"))

    def test_another_model_is_refused(self, tmp_path):
        with pytest.raises(RuntimeError, match="not a GR00T N1.7 model"):
            evaluation.require_n1_7_checkpoint(self._checkpoint(tmp_path, "llama"))

    def test_no_config_is_refused(self, tmp_path):
        with pytest.raises(RuntimeError, match="config.json"):
            evaluation.require_n1_7_checkpoint(str(tmp_path))


# The base model's own tags as a fine-tuned checkpoint's processor_config.json lists them, plus the fine-tuned one.
_BASE_TAGS = ["real_g1_relative_eef_relative_joints", "xdof_relative_eef_relative_joint"]


def _tagged_checkpoint(path, supported, fine_tuned, layout="run"):
    """A checkpoint folder as launch_finetune.py writes it: ``run`` is a run's root (processor/ beside the
    model), ``step`` a checkpoint-N folder (processor_config.json in the folder itself)."""
    processor_dir = path / "processor" if layout == "run" else path
    processor_dir.mkdir(parents=True, exist_ok=True)
    (processor_dir / "processor_config.json").write_text(json.dumps(
        {"processor_kwargs": {"modality_configs": {tag: {} for tag in supported}}}), encoding="utf-8")
    if fine_tuned is not None:
        (path / "experiment_cfg").mkdir(exist_ok=True)
        (path / "experiment_cfg" / "dataset_statistics.json").write_text(
            json.dumps({tag: {} for tag in fine_tuned}), encoding="utf-8")
    return str(path)


@pytest.mark.unit
class TestEvalEmbodimentTag:
    """The evaluate template sets no embodiment tag, so the run's tag is new_embodiment unless the asset sets one;
    a checkpoint fine-tuned with a tag upstream registers must still evaluate (found on a live run: Gr00tPolicy
    refused new_embodiment after the model load)."""

    def test_the_runs_tag_is_kept_when_the_checkpoint_holds_it(self, tmp_path):
        path = _tagged_checkpoint(tmp_path, _BASE_TAGS + ["new_embodiment"], ["new_embodiment"])
        assert evaluation.resolve_eval_embodiment_tag(path, "new_embodiment") == "new_embodiment"

    @pytest.mark.parametrize("layout", ["run", "step"])
    def test_the_fine_tuned_tag_replaces_one_the_checkpoint_lacks(self, tmp_path, layout):
        tag = "oxe_droid_relative_eef_relative_joint"
        path = _tagged_checkpoint(tmp_path, _BASE_TAGS + [tag], [tag], layout)
        assert evaluation.resolve_eval_embodiment_tag(path, "new_embodiment") == tag

    def test_a_supported_base_tag_the_run_names_is_kept(self, tmp_path):
        path = _tagged_checkpoint(tmp_path, _BASE_TAGS + ["libero_sim"], ["libero_sim"])
        assert evaluation.resolve_eval_embodiment_tag(path, _BASE_TAGS[0]) == _BASE_TAGS[0]

    def test_no_fine_tune_record_fails_before_the_model_load_with_the_choices(self, tmp_path):
        path = _tagged_checkpoint(tmp_path, _BASE_TAGS, None)
        with pytest.raises(RuntimeError, match="GROOT_EMBODIMENT_TAG.*" + _BASE_TAGS[0]):
            evaluation.resolve_eval_embodiment_tag(path, "new_embodiment")

    def test_a_mixture_of_fine_tuned_tags_is_not_guessed(self, tmp_path):
        path = _tagged_checkpoint(tmp_path, _BASE_TAGS + ["libero_sim", "simpler_env_widowx"],
                                  ["libero_sim", "simpler_env_widowx"])
        with pytest.raises(RuntimeError, match="one of libero_sim, simpler_env_widowx"):
            evaluation.resolve_eval_embodiment_tag(path, "new_embodiment")

    def test_an_unreadable_processor_config_is_left_to_upstream(self, tmp_path):
        assert evaluation.resolve_eval_embodiment_tag(str(tmp_path), "new_embodiment") == "new_embodiment"

    def test_the_evaluation_runs_and_records_the_resolved_tag(self, tmp_path, monkeypatch):
        tag = "oxe_droid_relative_eef_relative_joint"
        path = _tagged_checkpoint(tmp_path / "ckpt", _BASE_TAGS + [tag], [tag])
        (tmp_path / "ckpt" / "config.json").write_text(json.dumps({"model_type": "Gr00tN1d7"}), encoding="utf-8")
        seen = {}

        def fake_run(cmd, env):
            seen["cmd"] = cmd
            return 0, _UPSTREAM_LOG

        monkeypatch.setattr(evaluation, "_run_streaming", fake_run)
        monkeypatch.setattr(evaluation, "log_hardware_context", lambda: {})
        monkeypatch.setattr(evaluation, "UPSTREAM_PLOT_DIR", tmp_path / "no-plots")
        (tmp_path / "out").mkdir()
        metrics = evaluation.run_evaluation(_config(), path, "/tmp/input/dataset", str(tmp_path / "out"), "/hf")
        assert _option(seen["cmd"], "--embodiment-tag") == tag
        assert metrics["embodimentTag"] == tag


@pytest.mark.unit
def test_plots_are_copied_into_the_output_folder(tmp_path):
    plots = tmp_path / "upstream"
    plots.mkdir()
    (plots / "traj_0.jpeg").write_bytes(b"\xff\xd8")
    (plots / "other.txt").write_text("x", encoding="utf-8")
    out = tmp_path / "out"
    assert evaluation.collect_plots(str(out), plots) == ["traj_0.jpeg"]
    assert (out / "plots" / "traj_0.jpeg").is_file()
    assert not (out / "plots" / "other.txt").exists()


def _load_main():
    spec = importlib.util.spec_from_file_location(
        "gr00t_n1_7_container_entrypoint_commands", os.path.join(_CONTAINER_DIR, "__main__.py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.unit
class TestModelCache:
    def test_the_cache_prefix_is_not_the_n1_5_pipelines(self):
        import model_manager

        assert model_manager.S3_HF_CACHE_PREFIX.split("/")[0] != "gr00t"
        main = _load_main()
        assert main.HF_CACHE_BASE == f"/mnt/efs/gr00t-models/hf_cache/{model_manager.S3_HF_CACHE_PREFIX.split('/')[0]}"

    def test_both_repositories_are_cached(self):
        main = _load_main()
        assert main.MODEL_REPOS == ("nvidia/GR00T-N1.7-3B", "nvidia/Cosmos-Reason2-2B")
        assert main.DEFAULTS["baseModelPath"] == "nvidia/GR00T-N1.7-3B"


@pytest.mark.unit
class TestBaseModelRefusal:
    @pytest.mark.parametrize("value", ["attacker/evil-model", "/mnt/efs/../evil-model"])
    def test_the_refusal_does_not_repeat_the_value(self, value):
        with pytest.raises(Exception, match="baseModelPath") as raised:
            _load_main().validate_base_model_path(value)
        assert "evil-model" not in str(raised.value)


@pytest.mark.unit
class TestEvalArgumentsAreChecked:
    def test_a_checkpoint_tag_that_is_not_an_n1_7_tag_is_not_used(self, tmp_path):
        path = _tagged_checkpoint(tmp_path, _BASE_TAGS + ["--save-plot-path=/x"], ["--save-plot-path=/x"])
        with pytest.raises(RuntimeError) as raised:
            evaluation.resolve_eval_embodiment_tag(path, "new_embodiment")
        assert "save-plot-path" not in str(raised.value)

    def test_the_command_builder_parses_the_keys_again(self):
        config = dict(_config(), evalModalityKeys=["single_arm", "--save-plot-path=/x"])
        with pytest.raises(n1_7_config.ConfigurationError, match="evalModalityKeys"):
            evaluation.build_eval_command(config, "/c", "/d")


class _Streams:
    """Stands in for evaluation._run_streaming: records each command and returns the given exit code."""

    def __init__(self, returncode=0, writes=None):
        self.calls = []
        self.returncode = returncode
        self.writes = writes

    def __call__(self, cmd, env):
        self.calls.append((cmd, env))
        if self.writes is not None:
            self.writes.parent.mkdir(parents=True, exist_ok=True)
            self.writes.write_text("{}", encoding="utf-8")
        return self.returncode, "generate_stats failed: no parquet file"


@pytest.mark.unit
class TestDatasetStatistics:
    """The evaluation's loader requires meta/stats.json, which the fine-tune computes only in its own job's copy
    (found on a live run: the default fine-tune then evaluate flow failed after the checkpoint download)."""

    def test_the_statistics_are_computed_in_the_jobs_copy(self, tmp_path, monkeypatch):
        streams = _Streams(writes=tmp_path / "meta" / "stats.json")
        monkeypatch.setattr(evaluation, "_run_streaming", streams)
        evaluation.ensure_dataset_statistics(str(tmp_path))
        (cmd, env), = streams.calls
        assert cmd[:3] == ["python", "-u", "-c"] and cmd[-1] == str(tmp_path)
        assert "generate_stats(sys.argv[1])" in cmd[3] and str(tmp_path) not in cmd[3]
        assert env["PYTHONPATH"] == "/workspace"

    def test_a_failed_computation_fails_the_run_naming_the_file(self, tmp_path, monkeypatch):
        monkeypatch.setattr(evaluation, "_run_streaming", _Streams(returncode=1))
        with pytest.raises(RuntimeError, match="meta/stats.json"):
            evaluation.ensure_dataset_statistics(str(tmp_path))

    def test_a_run_that_writes_no_file_fails_too(self, tmp_path, monkeypatch):
        monkeypatch.setattr(evaluation, "_run_streaming", _Streams(returncode=0))
        with pytest.raises(RuntimeError, match="meta/stats.json"):
            evaluation.ensure_dataset_statistics(str(tmp_path))

    def test_relative_statistics_are_computed_for_the_tag_used(self, tmp_path, monkeypatch):
        streams = _Streams()
        monkeypatch.setattr(evaluation, "_run_streaming", streams)
        evaluation.ensure_relative_statistics(str(tmp_path), "oxe_droid_relative_eef_relative_joint")
        (cmd, _), = streams.calls
        assert cmd[-2:] == [str(tmp_path), "oxe_droid_relative_eef_relative_joint"]
        assert "generate_rel_stats(sys.argv[1], tag)" in cmd[3]

    def test_relative_statistics_refuse_a_tag_that_is_not_an_n1_7_tag(self, tmp_path, monkeypatch):
        monkeypatch.setattr(evaluation, "_run_streaming", _Streams())
        with pytest.raises(RuntimeError, match="not a GR00T N1.7 embodiment tag"):
            evaluation.ensure_relative_statistics(str(tmp_path), "gr1")

    def test_a_failed_relative_computation_fails_before_the_model_load(self, tmp_path, monkeypatch):
        monkeypatch.setattr(evaluation, "_run_streaming", _Streams(returncode=1))
        with pytest.raises(RuntimeError, match="relative-action statistics"):
            evaluation.ensure_relative_statistics(str(tmp_path), "libero_sim")

    def test_the_evaluation_computes_relative_statistics_before_the_eval_script(self, tmp_path, monkeypatch):
        tag = "oxe_droid_relative_eef_relative_joint"
        path = _tagged_checkpoint(tmp_path / "ckpt", _BASE_TAGS + [tag], [tag])
        (tmp_path / "ckpt" / "config.json").write_text(json.dumps({"model_type": "Gr00tN1d7"}), encoding="utf-8")
        calls = []

        def fake_run(cmd, env):
            calls.append(cmd)
            return 0, _UPSTREAM_LOG

        monkeypatch.setattr(evaluation, "_run_streaming", fake_run)
        monkeypatch.setattr(evaluation, "log_hardware_context", lambda: {})
        monkeypatch.setattr(evaluation, "UPSTREAM_PLOT_DIR", tmp_path / "no-plots")
        (tmp_path / "out").mkdir()
        evaluation.run_evaluation(_config(), path, "/tmp/input/dataset", str(tmp_path / "out"), "/hf")
        assert [c[3] if c[2] == "-c" else c[2] for c in calls] == [
            evaluation._GENERATE_RELATIVE_STATS, "gr00t/eval/open_loop_eval.py"]


def _main_source():
    import ast
    with open(os.path.join(_CONTAINER_DIR, "__main__.py"), encoding="utf-8") as handle:
        tree = ast.parse(handle.read())
    main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
    return ast.get_source_segment(open(os.path.join(_CONTAINER_DIR, "__main__.py"), encoding="utf-8").read(), main)


@pytest.mark.unit
def test_the_evaluation_checks_the_keys_and_computes_the_statistics_before_the_checkpoint_download():
    source = _main_source()
    download = source.index("download_checkpoint_from_s3(")
    assert source.index("n1_7_config.check_eval_modality_keys(dataset_dir") < download
    assert source.index("ensure_dataset_statistics(dataset_path)") < download
    assert source.index("n1_7_config.check_dataset_layout(dataset_dir)") < source.index("ensure_dataset_statistics(")
