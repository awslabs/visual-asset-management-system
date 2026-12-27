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
