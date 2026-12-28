#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""#1840: ``numGpus`` is checked against the GPUs one GR00T job reserves, before the job is launched.

A job reserves ``GPUS_PER_JOB`` GPU from Batch and, without a privileged container, sees only that one.
A larger ``numGpus`` used to be accepted and then either shared cards with other jobs on the instance
(the privileged container saw every card) or failed after the job waited for an instance. It is now
refused up front with the reason, through the task token (a rejection must raise, like the base model
check). The limit is pinned to the Batch job definition's GPU requirement.
"""

import os
import re

import pytest

from test_base_model_allowlist import _Harness
import configChecks
import vamsExecuteGr00tFinetunePipeline as lam

CONSTRUCT = os.path.abspath(os.path.join(
    os.path.dirname(__file__), *[".."] * 6,
    "infra/lib/nestedStacks/pipelines/genAi/nvidia/gr00t/constructs/gr00tFinetune-construct.ts"))


@pytest.mark.unit
class TestValidateNumGpus:
    @pytest.mark.parametrize("value", [1, "1", " 1 "])
    def test_one_gpu_is_accepted(self, value):
        assert lam.validate_num_gpus(value) == 1

    @pytest.mark.parametrize("value", [None, "", "  "])
    def test_a_blank_value_names_none(self, value):
        assert lam.validate_num_gpus(value) is None

    @pytest.mark.parametrize("value", [2, "4", 0, "0", -1, "-1", "1.5", "two", True, [1], {"n": 1}])
    def test_anything_else_is_refused_naming_the_limit(self, value):
        with pytest.raises(Exception) as refused:
            lam.validate_num_gpus(value)
        assert "numGpus must be 1" in str(refused.value)
        assert "from 1 to 1" not in str(refused.value)

    def test_the_limit_is_what_the_job_definition_reserves(self):
        source = open(CONSTRUCT, encoding="utf-8").read()
        match = re.search(r"const GPUS_PER_JOB = (\d+);", source)
        assert match and int(match.group(1)) == lam.GPUS_PER_JOB

    def test_the_run_configuration_check_has_the_same_limit(self):
        # The container checks the asset's gr00t_config.json with the same module (its byte-identical twin),
        # which this launch function cannot see.
        assert configChecks.FINETUNE_WHOLE_NUMBERS["numGpus"] == (1, lam.GPUS_PER_JOB)
        configChecks.check_run_config({"numGpus": lam.GPUS_PER_JOB}, "finetune")
        with pytest.raises(configChecks.ConfigurationError, match="numGpus"):
            configChecks.check_run_config({"numGpus": lam.GPUS_PER_JOB + 1}, "finetune")


@pytest.mark.unit
class TestTheRunIsRefusedBeforeLaunch(_Harness):
    def test_four_gpus_from_the_configuration_fail_the_task_token(self):
        response, invoke, sfn = self.run(config={"mode": "finetune", "datasetPath": "d", "numGpus": "4"})
        self.assert_rejected(response, invoke, sfn)
        assert "numGpus" in sfn.send_task_failure.call_args.kwargs["cause"]

    def test_four_gpus_from_asset_metadata_fail_the_task_token(self):
        response, invoke, sfn = self.run(asset_metadata={"GROOT_NUM_GPUS": "4"},
                                         config={"mode": "finetune", "datasetPath": "d"})
        self.assert_rejected(response, invoke, sfn)

    def test_an_evaluation_run_is_checked_too(self):
        response, invoke, sfn = self.run(config={"mode": "evaluate", "numGpus": 2})
        self.assert_rejected(response, invoke, sfn)

    def test_the_shipped_default_of_one_launches_with_the_value_unchanged(self):
        response, invoke, sfn = self.run(config={"mode": "finetune", "datasetPath": "d", "numGpus": "1"})
        self.assert_launched(response, invoke, sfn)
        assert self.merged_config(invoke)["numGpus"] == "1"

    def test_a_blank_value_is_dropped_so_the_container_default_applies(self):
        response, invoke, sfn = self.run(config={"mode": "finetune", "datasetPath": "d", "numGpus": ""})
        self.assert_launched(response, invoke, sfn)
        assert "numGpus" not in self.merged_config(invoke)

    def test_no_numgpus_launches_as_before(self):
        response, invoke, sfn = self.run(config={"mode": "finetune", "datasetPath": "d"})
        self.assert_launched(response, invoke, sfn)
