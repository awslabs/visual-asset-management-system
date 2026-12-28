#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The vamsExecute function launched for GR00T N1.7 (``GR00T_MODEL_VERSION=N1.7``).

The CDK construct sets the variable on the function of the GR00T N1.7 pipeline, the only GR00T pipeline since
v2.8.0. With it set, the N1.7 fields are read from asset metadata and the input configuration, and what the N1.7
image cannot run (an N1.5 or unknown embodiment tag, a modality configuration VAMS does not ship, LoRA) is refused
through the task token before the GPU job is queued. Without it the function keeps the N1.5 rules it had before.
"""

import pytest

from test_base_model_allowlist import _Harness
import vamsExecuteGr00tFinetunePipeline as lam


@pytest.fixture
def n1_7(monkeypatch):
    monkeypatch.setenv(lam.MODEL_VERSION_ENV, lam.MODEL_VERSION_N1_7)


@pytest.mark.unit
class TestModelVersion:
    def test_unset_is_n1_5(self, monkeypatch):
        monkeypatch.delenv(lam.MODEL_VERSION_ENV, raising=False)
        assert lam.model_version() == lam.MODEL_VERSION_N1_5

    @pytest.mark.parametrize("value", ["", "n1.7", "N1.6", "junk"])
    def test_anything_but_the_exact_value_is_n1_5(self, monkeypatch, value):
        monkeypatch.setenv(lam.MODEL_VERSION_ENV, value)
        assert lam.model_version() == lam.MODEL_VERSION_N1_5

    def test_n1_7(self, n1_7):
        assert lam.model_version() == lam.MODEL_VERSION_N1_7


@pytest.mark.unit
class TestValidateN17Config:
    @pytest.mark.parametrize("given, value", [("NEW_EMBODIMENT", "new_embodiment"), ("Libero_Sim", "libero_sim")])
    def test_tags_are_normalized(self, given, value):
        assert lam.validate_n1_7_config({"embodimentTag": given})["embodimentTag"] == value

    @pytest.mark.parametrize("tag", ["gr1", "oxe_droid", "agibot_genie1"])
    def test_n1_5_tags_are_refused(self, tag):
        with pytest.raises(Exception, match="not a GR00T N1.7 embodiment tag"):
            lam.validate_n1_7_config({"embodimentTag": tag})

    @pytest.mark.parametrize("rank", ["4", 16])
    def test_lora_is_refused(self, rank):
        with pytest.raises(Exception, match="no LoRA option"):
            lam.validate_n1_7_config({"loraRank": rank})

    @pytest.mark.parametrize("rank", ["0", 0, ""])
    def test_lora_zero_passes(self, rank):
        lam.validate_n1_7_config({"loraRank": rank})

    def test_unknown_modality_config_is_refused(self):
        with pytest.raises(Exception, match="so100"):
            lam.validate_n1_7_config({"modalityConfig": "my_robot.py"})

    @pytest.mark.parametrize("name", ["so100", "SO100", "none", ""])
    def test_known_or_empty_modality_config_passes(self, name):
        lam.validate_n1_7_config({"modalityConfig": name})

    # The failure cause the execution record shows is cut at 256 characters: each refusal keeps its guidance inside
    # it, even for a long refused value.
    @pytest.mark.parametrize("config, guidance", [
        ({"embodimentTag": "gr1"}, "Use new_embodiment with a modalityConfig"),
        ({"embodimentTag": "x" * 500}, "Use new_embodiment with a modalityConfig"),
        ({"modalityConfig": "y" * 500}, "rebot_b601_dm, so100, so101_mask."),
        ({"loraRank": "9" * 500}, "Set loraRank to 0 or leave it empty."),
    ])
    def test_the_refusal_fits_the_failure_cause(self, config, guidance):
        with pytest.raises(Exception) as raised:
            lam.validate_n1_7_config(config)
        cause = str(raised.value)
        assert len(cause) <= 256
        assert guidance in cause


@pytest.mark.unit
class TestTheN17RunIsRefusedBeforeLaunch(_Harness):
    def test_an_n1_5_tag_in_asset_metadata_fails_the_task_token(self, n1_7):
        response, invoke, sfn = self.run(asset_metadata={"GROOT_EMBODIMENT_TAG": "gr1"},
                                         config={"mode": "finetune", "datasetPath": "d"})
        self.assert_rejected(response, invoke, sfn)
        assert "embodimentTag" in sfn.send_task_failure.call_args.kwargs["cause"]

    def test_lora_in_the_configuration_fails_the_task_token(self, n1_7):
        response, invoke, sfn = self.run(config={"mode": "finetune", "datasetPath": "d", "loraRank": "4"})
        self.assert_rejected(response, invoke, sfn)
        assert "LoRA" in sfn.send_task_failure.call_args.kwargs["cause"]

    def test_an_unknown_modality_config_fails_the_task_token(self, n1_7):
        response, invoke, sfn = self.run(config={"mode": "finetune", "modalityConfig": "custom"})
        self.assert_rejected(response, invoke, sfn)

    def test_two_gpus_fail_the_task_token(self, n1_7):
        response, invoke, sfn = self.run(config={"mode": "finetune", "numGpus": "2"})
        self.assert_rejected(response, invoke, sfn)

    def test_the_n1_7_fields_reach_the_container(self, n1_7):
        response, invoke, sfn = self.run(
            asset_metadata={"GROOT_MODALITY_CONFIG": "so100", "GROOT_NUM_SHARDS_PER_EPOCH": "100",
                            "GROOT_DATA_CONFIG": "so100_dualcam"},
            config={"mode": "evaluate", "executionHorizon": 8, "embodimentTag": "NEW_EMBODIMENT"})
        self.assert_launched(response, invoke, sfn)
        merged = self.merged_config(invoke)
        assert merged["modalityConfig"] == "so100"
        assert merged["numShardsPerEpoch"] == "100"
        assert merged["executionHorizon"] == 8
        assert merged["embodimentTag"] == "new_embodiment"
        # An N1.5 field still reaches the container, which drops it with a log line.
        assert merged["dataConfig"] == "so100_dualcam"


@pytest.mark.unit
class TestTheN15RunIsUnchanged(_Harness):
    def test_n1_7_fields_are_not_read_without_the_variable(self, monkeypatch):
        monkeypatch.delenv(lam.MODEL_VERSION_ENV, raising=False)
        response, invoke, sfn = self.run(
            asset_metadata={"GROOT_MODALITY_CONFIG": "so100"},
            config={"mode": "finetune", "executionHorizon": 8, "embodimentTag": "gr1", "loraRank": "16"})
        self.assert_launched(response, invoke, sfn)
        merged = self.merged_config(invoke)
        assert "modalityConfig" not in merged and "executionHorizon" not in merged
        assert (merged["embodimentTag"], merged["loraRank"]) == ("gr1", "16")
