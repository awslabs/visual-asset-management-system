#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""How the GR00T N1.7 container holds a merged configuration and a dataset to what N1.7 accepts.

The merged configuration comes from the asset (gr00t_config.json, GROOT_* metadata) and the execute screen, so
every value that becomes an argument of upstream's launcher is parsed and bounded here, and the N1.5 fields an
asset may still carry are dropped with a log line rather than failing a migration run.
"""

import json
import logging

import pytest

import n1_7_config
import n1_7_profile


class _Log:
    def __init__(self):
        self.lines = []

    def info(self, message):
        self.lines.append(message)


def _base(**extra):
    config = dict(n1_7_config.DEFAULTS)
    config["modalityConfig"] = "so100"
    config.update(extra)
    return config


@pytest.mark.unit
class TestNormalize:
    def test_the_shipped_template_values_normalize(self):
        out = n1_7_config.normalize(_base(), _Log())
        assert out["embodimentTag"] == "new_embodiment"
        assert out["modalityConfigPath"] == "/workspace/examples/SO100/so100_config.py"
        assert (out["maxSteps"], out["batchSize"], out["saveSteps"]) == (2000, 32, 1000)
        assert out["learningRate"] == pytest.approx(1e-4)
        assert out["tuneLlm"] is False and out["tuneProjector"] is True

    @pytest.mark.parametrize("field", n1_7_config.IGNORED_N1_5_FIELDS)
    def test_each_n1_5_field_is_dropped_with_one_line_naming_it(self, field):
        log = _Log()
        out = n1_7_config.normalize(_base(**{field: "so100_dualcam"}), log)
        assert field not in out
        assert len([line for line in log.lines if field in line]) == 1

    @pytest.mark.parametrize("rank", ["4", 8, "16"])
    def test_lora_above_zero_is_refused(self, rank):
        with pytest.raises(n1_7_config.ConfigurationError, match="loraRank"):
            n1_7_config.normalize(_base(loraRank=rank), _Log())

    @pytest.mark.parametrize("rank", ["0", 0, "", None])
    def test_lora_zero_or_blank_is_accepted_and_dropped(self, rank):
        out = n1_7_config.normalize(_base(loraRank=rank), _Log())
        assert "loraRank" not in out

    def test_more_than_one_gpu_is_refused(self):
        with pytest.raises(n1_7_config.ConfigurationError, match="numGpus"):
            n1_7_config.normalize(_base(numGpus="2"), _Log())

    @pytest.mark.parametrize("given, value", [
        ("NEW_EMBODIMENT", "new_embodiment"),
        ("New_Embodiment", "new_embodiment"),
        ("LIBERO_PANDA", "libero_sim"),
        ("libero_sim", "libero_sim"),
    ])
    def test_tags_resolve_by_name_or_value_case_insensitively(self, given, value):
        config = _base(embodimentTag=given)
        if value != "new_embodiment":
            config["modalityConfig"] = ""
        assert n1_7_config.normalize(config, _Log())["embodimentTag"] == value

    @pytest.mark.parametrize("tag", ["gr1", "oxe_droid", "agibot_genie1", "robot; rm -rf /"])
    def test_an_n1_5_or_unknown_tag_is_refused_naming_the_accepted_set(self, tag):
        with pytest.raises(n1_7_config.ConfigurationError) as raised:
            n1_7_config.normalize(_base(embodimentTag=tag), _Log())
        assert "new_embodiment" in str(raised.value) and "libero_sim" in str(raised.value)

    def test_an_unknown_modality_config_is_refused(self):
        with pytest.raises(n1_7_config.ConfigurationError, match="so100"):
            n1_7_config.normalize(_base(modalityConfig="../../asset/evil_config"), _Log())

    def test_a_modality_config_name_never_becomes_a_path_outside_the_clone(self):
        for name, relative in n1_7_profile.N1_7_MODALITY_CONFIGS.items():
            path = n1_7_config.normalize(_base(modalityConfig=name), _Log())["modalityConfigPath"]
            assert path == f"/workspace/{relative}" and ".." not in path

    def test_new_embodiment_fine_tune_needs_a_modality_config(self):
        with pytest.raises(n1_7_config.ConfigurationError, match="modalityConfig"):
            n1_7_config.normalize(_base(modalityConfig=""), _Log())

    def test_an_evaluation_does_not_need_one(self):
        out = n1_7_config.normalize(_base(modalityConfig=""), _Log(), require_modality=False)
        assert out["modalityConfigPath"] is None

    def test_a_built_in_config_with_a_registered_tag_is_refused(self):
        with pytest.raises(n1_7_config.ConfigurationError, match="libero_sim"):
            n1_7_config.normalize(_base(embodimentTag="LIBERO_PANDA"), _Log())

    def test_a_registered_tag_runs_without_one(self):
        out = n1_7_config.normalize(_base(embodimentTag="LIBERO_PANDA", modalityConfig="none"), _Log())
        assert out["modalityConfigPath"] is None

    @pytest.mark.parametrize("field, value", [
        ("maxSteps", "2000; echo"),
        ("maxSteps", "0"),
        ("batchSize", "1e3"),
        ("learningRate", "fast"),
        ("learningRate", "nan"),
        ("warmupRatio", "2"),
        ("tuneLlm", "maybe"),
        ("dataloaderNumWorkers", "-1"),
    ])
    def test_a_value_that_is_not_a_bounded_number_is_refused_naming_the_field(self, field, value):
        with pytest.raises(n1_7_config.ConfigurationError, match=field):
            n1_7_config.normalize(_base(**{field: value}), _Log())

    def test_a_blank_optional_number_leaves_upstreams_default(self):
        out = n1_7_config.normalize(_base(numShardsPerEpoch=""), _Log())
        assert "numShardsPerEpoch" not in out


def _dataset(tmp_path, version="v2.1", modality=True):
    meta = tmp_path / "meta"
    meta.mkdir()
    (meta / "info.json").write_text(json.dumps({"codebase_version": version}), encoding="utf-8")
    if modality:
        (meta / "modality.json").write_text("{}", encoding="utf-8")
    return tmp_path


@pytest.mark.unit
class TestDatasetLayout:
    def test_a_gr00t_lerobot_v2_dataset_passes(self, tmp_path):
        n1_7_config.check_dataset_layout(_dataset(tmp_path))

    def test_lerobot_v3_is_refused_naming_the_converter(self, tmp_path):
        with pytest.raises(ValueError, match="convert_v3_to_v2.py"):
            n1_7_config.check_dataset_layout(_dataset(tmp_path, version="v3.0"))

    def test_a_missing_modality_file_is_named(self, tmp_path):
        with pytest.raises(ValueError, match="meta/modality.json"):
            n1_7_config.check_dataset_layout(_dataset(tmp_path, modality=False))

    def test_a_missing_info_file_is_named(self, tmp_path):
        with pytest.raises(ValueError, match="meta/info.json"):
            n1_7_config.check_dataset_layout(tmp_path)

    def test_an_unknown_version_is_refused(self, tmp_path):
        with pytest.raises(ValueError, match="codebase_version"):
            n1_7_config.check_dataset_layout(_dataset(tmp_path, version="v1.6"))


@pytest.mark.unit
def test_normalize_logs_through_a_real_logger(caplog):
    with caplog.at_level(logging.INFO):
        n1_7_config.normalize(_base(videoBackend="torchvision_av"), logging.getLogger("t"))
    assert "Ignoring videoBackend" in caplog.text


# A value that does not follow the key contract (an option-shaped item, a path, a space inside a key). The tests
# check the refusal and that the message names the field without repeating the value.
_UNUSABLE_KEY_VALUES = [
    "single_arm,--save-plot-path=/tmp/output/x.jpeg",
    "--model-path",
    "single arm",
    "a/b",
    ".hidden",
    "k" * 65,
    ["single_arm", "-x"],
    ["single_arm", 3],
    {"single_arm": True},
]


@pytest.mark.unit
class TestEvalModalityKeys:
    @pytest.mark.parametrize("value", _UNUSABLE_KEY_VALUES)
    def test_a_value_outside_the_key_contract_is_refused_naming_the_field(self, value):
        with pytest.raises(n1_7_config.ConfigurationError) as raised:
            n1_7_config.normalize(_base(evalModalityKeys=value), _Log(), require_modality=False)
        message = str(raised.value)
        assert message.startswith("evalModalityKeys")
        assert "save-plot-path" not in message and "/tmp" not in message

    def test_more_than_sixteen_keys_are_refused(self):
        keys = ",".join(f"k{i}" for i in range(n1_7_config.MAX_EVAL_MODALITY_KEYS + 1))
        with pytest.raises(n1_7_config.ConfigurationError, match="evalModalityKeys names more than 16"):
            n1_7_config.normalize(_base(evalModalityKeys=keys), _Log(), require_modality=False)

    def test_a_repeated_key_is_refused(self):
        with pytest.raises(n1_7_config.ConfigurationError, match="more than once"):
            n1_7_config.normalize(_base(evalModalityKeys="single_arm, single_arm"), _Log(), require_modality=False)

    @pytest.mark.parametrize("value, keys", [
        ("single_arm, gripper", ["single_arm", "gripper"]),
        ("single_arm,,gripper,", ["single_arm", "gripper"]),
        (["eef_9d", "gripper_position"], ["eef_9d", "gripper_position"]),
        ("arm.left", ["arm.left"]),
        ("k" * 64, ["k" * 64]),
    ])
    def test_usable_keys_normalize_to_a_list(self, value, keys):
        out = n1_7_config.normalize(_base(evalModalityKeys=value), _Log(), require_modality=False)
        assert out["evalModalityKeys"] == keys

    @pytest.mark.parametrize("value", ["", "  ", None, ",", []])
    def test_no_key_drops_the_field(self, value):
        out = n1_7_config.normalize(_base(evalModalityKeys=value), _Log(), require_modality=False)
        assert "evalModalityKeys" not in out

    def _modality(self, tmp_path, action):
        meta = tmp_path / "meta"
        meta.mkdir()
        (meta / "modality.json").write_text(json.dumps({"state": {"single_arm": {}}, "action": action}),
                                            encoding="utf-8")
        return tmp_path

    def test_keys_the_dataset_defines_pass(self, tmp_path):
        n1_7_config.check_eval_modality_keys(
            self._modality(tmp_path, {"single_arm": {}, "gripper": {}}), ["gripper", "single_arm"])

    def test_a_key_the_dataset_does_not_define_is_refused_listing_its_keys(self, tmp_path):
        with pytest.raises(n1_7_config.ConfigurationError) as raised:
            n1_7_config.check_eval_modality_keys(self._modality(tmp_path, {"single_arm": {}}), ["wrist"])
        assert str(raised.value).startswith("evalModalityKeys") and "single_arm" in str(raised.value)
        assert "wrist" not in str(raised.value)

    def test_a_dataset_without_an_action_object_is_refused(self, tmp_path):
        with pytest.raises(n1_7_config.ConfigurationError, match="no action object"):
            n1_7_config.check_eval_modality_keys(self._modality(tmp_path, ["single_arm"]), ["single_arm"])

    def test_no_keys_need_no_dataset_file(self, tmp_path):
        n1_7_config.check_eval_modality_keys(tmp_path, None)


@pytest.mark.unit
class TestRefusalsNameTheFieldNotTheValue:
    @pytest.mark.parametrize("field, value", [
        ("maxSteps", "2000 --save-steps 1"),
        ("learningRate", "fast --x"),
        ("tuneLlm", "maybe --x"),
        ("embodimentTag", "robot --x"),
        ("modalityConfig", "../x --y"),
        ("loraRank", "4 --x"),
    ])
    def test_the_given_value_is_not_repeated(self, field, value):
        with pytest.raises(n1_7_config.ConfigurationError) as raised:
            n1_7_config.normalize(_base(**{field: value}), _Log())
        assert field in str(raised.value) and "--" not in str(raised.value)


@pytest.mark.unit
class TestN17BaseModel:
    @pytest.mark.parametrize("value", ["nvidia/GR00T-N1.5-3B", "nvidia/gr00t-n1.5-3b", "nvidia/GR00T-N1-2B",
                                       "nvidia/GR00T_N1.6-3B", "nvidia/GR00T-N1d5-3B"])
    def test_another_gr00t_release_is_refused_before_the_download(self, value):
        with pytest.raises(n1_7_config.ConfigurationError) as raised:
            n1_7_config.normalize(_base(baseModelPath=value), _Log())
        assert str(raised.value).startswith("baseModelPath") and "N1.5" in str(raised.value)

    @pytest.mark.parametrize("value", ["nvidia/GR00T-N1.7-3B", "nvidia/gr00t-n1.7-3b", "nvidia/GR00T-N1d7-3B",
                                       "my-org/so101-cube-policy"])
    def test_an_n1_7_or_unnamed_repository_passes(self, value):
        assert n1_7_config.normalize(_base(baseModelPath=value), _Log())["baseModelPath"] == value

    def _local(self, tmp_path, model_type):
        if model_type is not None:
            (tmp_path / "config.json").write_text(json.dumps({"model_type": model_type}), encoding="utf-8")
        return str(tmp_path)

    def test_a_local_n1_7_model_passes(self, tmp_path):
        path = self._local(tmp_path, "Gr00tN1d7")
        assert n1_7_config.normalize(_base(baseModelPath=path), _Log())["baseModelPath"] == path

    @pytest.mark.parametrize("model_type", ["gr00t_n1_5", "llama", None])
    def test_a_local_folder_that_is_not_an_n1_7_model_is_refused(self, tmp_path, model_type):
        with pytest.raises(n1_7_config.ConfigurationError, match="^baseModelPath"):
            n1_7_config.normalize(_base(baseModelPath=self._local(tmp_path, model_type)), _Log())

    def test_an_evaluation_does_not_check_the_base_model(self):
        out = n1_7_config.normalize(_base(baseModelPath="nvidia/GR00T-N1.5-3B", modalityConfig=""), _Log(),
                                    require_modality=False)
        assert out["baseModelPath"] == "nvidia/GR00T-N1.5-3B"
