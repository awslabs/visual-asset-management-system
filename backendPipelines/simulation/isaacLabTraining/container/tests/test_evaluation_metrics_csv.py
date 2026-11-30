#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""An evaluation run publishes the documented metrics.csv even when Isaac Lab wrote no TensorBoard events
(issue #1316)."""

import csv
import os

import pytest

from test_failure_reporting import RecordingS3, main_module, make_config  # noqa: F401 (fixture)
from utils.training.evaluation_metrics import write_evaluation_summary_csv


def _rows(path):
    with open(path, newline="") as handle:
        return {row["metric"]: row["value"] for row in csv.DictReader(handle)}


@pytest.mark.unit
class TestEvaluationMetricsCsv:
    def test_summary_names_the_evaluation_that_ran(self, tmp_path):
        config = make_config(record_video=True)
        path = write_evaluation_summary_csv(str(tmp_path), config)
        assert os.path.basename(path) == "metrics.csv"
        rows = _rows(path)
        assert rows["source"] == "run-summary"
        assert rows["task"] == config.task and rows["rl_library"] == config.rl_library
        assert rows["steps_requested"] == str(config.num_episodes * config.steps_per_episode)
        assert rows["video_recorded"] == "true"

    def test_the_step_count_is_named_as_requested_not_played(self, tmp_path):
        # Play reports no step count, so the summary names the --video_length it was given, not a measurement.
        rows = _rows(write_evaluation_summary_csv(str(tmp_path), make_config(num_episodes=3, steps_per_episode=7)))
        assert rows["steps_requested"] == "21"
        assert "steps_played" not in rows

    @pytest.mark.parametrize("task", ["=1+1", "+cmd", "-2+3", "@SUM(A1)", "\tIsaac", "\rIsaac"])
    def test_a_task_read_as_a_formula_is_written_as_text(self, tmp_path, task):
        rows = _rows(write_evaluation_summary_csv(str(tmp_path), make_config(task=task)))
        assert rows["task"] == "'" + task

    @pytest.mark.parametrize("task", ['Isaac, "Cartpole"\nDirect', "Isaac-Cartpole-Direct"])
    def test_a_task_with_delimiters_stays_in_one_cell(self, tmp_path, task):
        path = write_evaluation_summary_csv(str(tmp_path), make_config(task=task))
        with open(path, newline="") as handle:
            records = list(csv.reader(handle))
        assert all(len(record) == 2 for record in records)
        assert dict(records[1:])["task"] == task

    def test_numbers_are_not_prefixed(self, tmp_path):
        rows = _rows(write_evaluation_summary_csv(str(tmp_path), make_config(num_envs=4)))
        assert rows["num_envs"] == "4"

    def test_a_run_without_tensorboard_events_uploads_metrics_csv(self, main_module, monkeypatch, tmp_path):
        monkeypatch.setattr(main_module, "LOCAL_LOG_PATH", str(tmp_path))
        monkeypatch.setattr(main_module, "upload_config", lambda *a, **k: None)
        monkeypatch.setattr(main_module, "export_tensorboard_to_csv", lambda log_dir: None)
        s3 = RecordingS3()
        main_module.upload_evaluation_results(s3, make_config(record_video=False), {})
        assert [u for u in s3.uploads if u[1].endswith("/metrics.csv")]

    def test_a_run_with_tensorboard_events_keeps_the_exported_csv(self, main_module, monkeypatch, tmp_path):
        exported = tmp_path / "metrics.csv"
        exported.write_text("step,wall_time,reward\n0,1.0,2.0\n")
        monkeypatch.setattr(main_module, "LOCAL_LOG_PATH", str(tmp_path))
        monkeypatch.setattr(main_module, "upload_config", lambda *a, **k: None)
        monkeypatch.setattr(main_module, "export_tensorboard_to_csv", lambda log_dir: str(exported))
        main_module.upload_evaluation_results(RecordingS3(), make_config(record_video=False), {})
        assert exported.read_text().startswith("step,wall_time,reward")
